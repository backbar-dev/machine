package engine

import (
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"path"
	"regexp"
	"slices"
	"strings"
	"time"
	"unicode"

	"github.com/backbar-dev/machine/deployd/internal/appdata"
	"github.com/backbar-dev/machine/deployd/internal/journal"
	"github.com/backbar-dev/machine/deployd/internal/plan"
	"github.com/backbar-dev/machine/deployd/internal/snapshot"
)

// gatewayLabel is on every sign-in gateway's image, whatever its service is
// called.
const gatewayLabel = "org.backbar.gateway.build"

// An update that changes an app's data (docs/deploy-engine.md, "Updates that
// change data"). Two images whose data fingerprints are equal share
// their data, and are swapped as before. When the new image's differs from
// that of the image really running:
//
//	rehearsing    the new version runs on a copy, while the old one serves
//	closing       Caddy answers 503 for the service
//	stopping      the old container stops, and is kept
//	snapshotting  its volumes are copied, checked and flushed to disk
//	checking      the new version migrates the live data with no network
//	-- the relays, the /opt/deploy link and the hooks come between --
//	opening       the new version starts on its networks
//	opened        it answers, and Caddy sends people to it
//
// opening is the point of no return, and is on disk before the new version
// can take a request. Before it, any failure or crash ends with the snapshot
// back in place and the old version serving. After it, nothing here restores
// data: a person may have saved something, and only a person may decide to
// lose it.

// classifyData decides how each service this deploy changes is updated, from
// evidence alone. It is the one place that does, and nothing that a person
// wrote about a version's data is asked:
//
//   - a service that can write nothing that outlives it, or a one-shot service
//     that had run to its end, has nothing to protect;
//   - neither has a service on the demonstration side (demo.go);
//   - two versions with equal fingerprints share their data;
//   - any other version is tried on a copy and updated on the safe path;
//   - what cannot be tried first waits for a person.
func (e *Engine) classifyData(p *plan.Plan) error {
	if e.W.Data == nil {
		return nil
	}
	hooks := map[string]bool{}
	for _, a := range e.W.Releases.ExecutableHooks(e.rec.Release) {
		hooks[a] = true
	}
	demo := e.demo()
	for i := range p.Services {
		c := &p.Services[i]
		s := e.newProj.Services[c.Name]
		if s == nil || c.Strategy == plan.Remove {
			continue
		}
		if demo[c.Name] {
			c.DataBlock = ""
			if c.Change != plan.Unchanged {
				c.ShareData(s, p.FirstSwitch, hooks[c.Name])
				c.NoSideBySide("a demonstration needs no second copy")
			}
			continue
		}
		if err := e.classify(p, c, s, hooks[c.Name]); err != nil {
			return err
		}
	}
	for _, w := range p.Waiting() {
		// What starts after a one-shot service must not start beside its old
		// version before that.
		for _, n := range e.newProj.Services[w.Name].AwaitedBy {
			if c := p.Service(n); c != nil && c.Change != plan.Unchanged {
				c.NoSideBySide("it starts only after " + w.Name + " has run")
			}
		}
	}
	return nil
}

func (e *Engine) classify(p *plan.Plan, c *plan.ServiceChange, s *plan.Service, hook bool) error {
	labels, err := e.W.Stack.ImageLabels(s.Image)
	if err != nil {
		return stop(ExitFailed, journal.Failed, "the labels of %s's new image could not be read: %v. Nothing has changed.", c.Name, err)
	}
	// One gateway or Caddy answers for every app, and only one gateway can
	// use its data at a time: it is neither paused nor run beside another.
	shared := s.Shared() || labels[gatewayLabel] != ""
	if shared {
		c.NoSideBySide("other apps depend on this service")
	}
	to := appdata.Read(labels)
	if to.State == appdata.Malformed {
		return e.holdUpdate("Deploy refused: "+c.Name+" has a damaged data label",
			fmt.Sprintf("the new image of %s has a %s label that is not a data fingerprint, so whether the update changes the app's data is not known. Build and publish the image again", c.Name, appdata.LabelData))
	}
	run, found, err := e.W.Data.Running(c.Name)
	if err != nil {
		return stop(ExitFailed, journal.Failed, "the running container of %s could not be read: %v. Nothing has changed.", c.Name, err)
	}
	if e.oneShot(c.Name, s) {
		why := e.unproven(c.Name)
		if why == "" {
			c.DataBlock, c.SameData = "", true
			return nil
		}
		by := slices.Sorted(slices.Values(s.AwaitedBy))
		e.waits(c, "it runs once before "+strings.Join(by, " and ")+" starts and can change the data, and "+why)
		return nil
	}
	if c.Moved, err = e.moved(c.Name); err != nil {
		return stop(ExitFailed, journal.Failed, "where %s keeps its data could not be read: %v. Nothing has changed.", c.Name, err)
	}
	if c.Moved != "" {
		c.DataBlock = c.Moved + ", so the previous version may not find or read its data"
		e.waits(c, c.Moved)
		return nil
	}
	var before *plan.Service
	if e.oldProj != nil {
		before = e.oldProj.Services[c.Name]
	}
	if !shared && e.keepsNothing(c.Name, s) && (before == nil || !writesTo(before)) && (!found || !writable(run.Mounts)) {
		c.ShareData(s, p.FirstSwitch, hook)
		return nil
	}
	led, err := e.Ledgers.Load(c.Name)
	if err != nil {
		return e.holdUpdate("Deploy refused: the data record of "+c.Name+" cannot be read", err.Error())
	}
	// Going back is judged by the images of the live release and of the last
	// one that a deploy completed, not by what runs: a run that finishes an
	// interrupted deploy may find the new version already running.
	earlier := slices.Clone(p.OtherImages[c.Name])
	if c.Image != nil && c.Image.From != "" {
		earlier = append(earlier, c.Image.From)
	}
	same := len(earlier) > 0
	for _, image := range earlier {
		fl, err := e.W.Stack.ImageLabels(image)
		same = same && err == nil && to.Same(appdata.Read(fl))
	}
	if same {
		c.DataBlock = ""
		e.shareData(p, c, s, before, hook, shared)
	}
	newID := e.rec.Images[s.Image]
	if led.Pending != nil {
		// An update has opened and was never seen to serve. The data is in
		// that version's form, whatever container is here.
		if to.Same(led.Pending.Value()) || led.Pending.ImageID == newID {
			c.Data, c.Strategy, c.DefaultBlueGreen, c.Finishing = plan.DataSame, plan.StopFirst, false, true
			c.Reason = "this finishes an update of its data that has already opened"
			e.logf("%s: %s.", c.Name, c.Reason)
			return nil
		}
	} else {
		if !found {
			switch {
			case c.SharesData && c.DataBlock != "":
				e.waits(c, "it is new, and it uses a volume that holds another service's data")
			case c.DataBlock != "" && !(to.State == appdata.Valid && led.Now() == to.Text):
				e.waits(c, "its container is not on the server, so which version last used its data is not known")
			}
			return nil
		}
		if run.ImageID == newID {
			return nil
		}
		if to.Same(appdata.Read(run.Labels)) {
			if c.Change != plan.Unchanged {
				e.shareData(p, c, s, before, hook, shared)
			}
			return nil
		}
	}
	if to.State == appdata.Valid {
		c.Data = plan.DataDiffers
	}
	if c.Name == "caddy" {
		if why := e.untestedCaddy(s, run); why != "" {
			e.waits(c, why)
			return nil
		}
		// Machine's own tests go from the earlier version to this one and back.
		c.SameData, c.DataBlock = true, ""
		return nil
	}
	var x journal.Safe
	why := "other apps depend on this service, so it is not closed for a check"
	if !shared {
		why = e.unsupported(c, s, run, hook, &x)
	}
	if why == "" && to.State != appdata.Valid {
		why, err = e.ownCheck(c, s, &x)
		if err != nil {
			return stop(ExitFailed, journal.Failed, "the health check of %s's new image could not be read: %v. Nothing has changed.", c.Name, err)
		}
	}
	if why != "" {
		e.waits(c, why)
		return nil
	}
	if _, err := appdata.ReadChanges(labels); err != nil {
		return e.holdUpdate("Deploy refused: "+c.Name+" has a damaged data label", err.Error())
	}
	if e.rec.Action == "auto" && led.AttemptCommit == e.rec.NewHead && led.Attempts >= 2 {
		return e.holdUpdate("Deploy stopped: the update of "+c.Name+" was interrupted twice",
			fmt.Sprintf("the update of %s to %s has been cut short twice, for example by a restart or a lack of memory", c.Name, short(e.rec.NewHead)))
	}
	x.Service, x.Container, x.Restart = c.Name, run.Container, run.Restart
	x.StartOld = led.Pending == nil && run.Running
	x.OldImage, x.OldImageID, x.OldData = run.Image, run.ImageID, appdata.Read(run.Labels).String()
	if led.Pending != nil {
		x.OldImage, x.OldImageID, x.OldData = led.Pending.Image, led.Pending.ImageID, led.Pending.Data
	}
	x.NewImage, x.NewImageID, x.NewData = s.Image, newID, to.String()
	e.rec.AddSafe(&x)
	c.Strategy, c.DefaultBlueGreen = plan.SafeUpdate, false
	c.Reason = "nothing shows that the two versions keep their data in the same form"
	if to.State == appdata.Valid {
		c.Reason = "the new version keeps its data in another form"
	}
	if c.Change == plan.Unchanged {
		c.Change = "drift"
	}
	e.logf("%s: %s, so it is updated with a snapshot and a check first.", c.Name, c.Reason)
	return nil
}

// shareData lets two versions that share a data definition be swapped, and a
// failed deploy go back, unless the release also changes what they use.
func (e *Engine) shareData(p *plan.Plan, c *plan.ServiceChange, s, before *plan.Service, hook, shared bool) {
	why := ""
	if c.User != nil {
		why = "the update also changes the account that " + c.Name + " runs as, so the previous version may not be able to read files that the new one has written"
	} else if before != nil && strings.Join(kept(before), "\n") != strings.Join(kept(s), "\n") {
		why = "the update also changes which volumes " + c.Name + " uses, so the previous version would not see what the new one has saved"
	}
	if why != "" {
		c.Data, c.DataBlock = plan.DataSame, why
		c.NoSideBySide(why)
		return
	}
	if shared {
		// The brief restart it always has.
		c.Data, c.SameData = plan.DataSame, true
		return
	}
	// The running version may share its data with the new one when an earlier
	// release does not, so what blocks a rollback stays.
	block := c.DataBlock
	c.ShareData(s, p.FirstSwitch, hook)
	c.DataBlock = block
}

// kept lists the mounts a service can write to.
func kept(s *plan.Service) []string {
	var out []string
	for _, m := range s.Mounts {
		if m.Type != "tmpfs" && !m.ReadOnly {
			out = append(out, m.String())
		}
	}
	return out
}

// waits leaves a service's update to a person, and says why.
func (e *Engine) waits(c *plan.ServiceChange, why string) {
	c.NoSideBySide("nothing shows that the two versions can use the data at the same time")
	c.Waits = why
	if c.DataBlock == "" { // only the running container is older
		c.DataBlock = "nothing shows that the previous version of " + c.Name + " can read the data that the new one has written"
	}
	e.logf("%s: the update cannot be tried on a copy of its data first, because %s.", c.Name, why)
}

// longestStart is the most time that an image's own health check may ask for.
// The deploy lock is held meanwhile.
const longestStart = 30 * time.Minute

// within reports whether a health check gives its verdict in time. Each part is
// compared alone first, because the image chose them and their sum may not fit.
func within(h plan.Health, most time.Duration) bool {
	for _, d := range []time.Duration{h.StartPeriod, h.Interval, h.Timeout} {
		if d < 0 || d > most {
			return false
		}
	}
	each := h.Interval + h.Timeout
	return h.Retries >= 0 && (each == 0 || time.Duration(h.Retries) <= (most-h.StartPeriod)/each)
}

// ownCheck finds how an image with no fingerprint says that it is ready. A
// version that cannot say so cannot be tried.
func (e *Engine) ownCheck(c *plan.ServiceChange, s *plan.Service, x *journal.Safe) (why string, err error) {
	x.Vendor = true
	if c.Answers != "" {
		x.Asks, x.AsksPort = c.Answers, c.AnswersPort
		return "", nil
	}
	var h plan.Health
	if !s.HealthOff {
		own, err := e.W.Data.ImageHealth(s.Image)
		if err != nil {
			return "", err
		}
		h = s.Health.Over(own)
	}
	// It runs more often on the copy, so it may fail more often there before
	// the app has had the time that it allows itself.
	if h.Test && !within(h, longestStart) {
		return fmt.Sprintf("its health check allows it more than %d minutes to get ready, and the engine waits no longer than that", longestStart/time.Minute), nil
	}
	tries := time.Duration(h.Retries) * (h.Interval + h.Timeout)
	x.Retries = int((tries + HealthEvery - 1) / HealthEvery)
	x.StartsWithin = int64((h.StartPeriod + tries) / time.Second)
	if !h.Test {
		return "it has no health check, so nothing would say whether the new version works", nil
	}
	return "", nil
}

// untestedCaddy says why a Caddy update is not one that Machine has tested
// (docker/tests/test-image-updates.sh), or returns "". That test covers the
// service as Machine ships it, from one release's image to another's.
func (e *Engine) untestedCaddy(s *plan.Service, run Running) string {
	now := e.baseCaddy(e.rec.Release, "caddy")
	if now == nil {
		return "this release has no Caddy service from Machine to compare it with"
	}
	if s.Image != now.Image {
		return "its image is not the one that this Machine release has tested"
	}
	if !sameJob(s, now) {
		return "this server changes the Caddy service that Machine has tested"
	}
	for _, dir := range []string{e.rec.OldDir, e.rec.BaseDir} {
		if was := e.baseCaddy(dir, "caddy"); was != nil && was.Image == run.Image {
			return ""
		}
	}
	return "the running Caddy is not one that Machine shipped to this server"
}

// baseCaddy is a service of Machine's own docker/caddy.base.yml in a release.
func (e *Engine) baseCaddy(dir, name string) *plan.Service {
	if dir == "" {
		return nil
	}
	b, err := e.W.Stack.BaseCaddy(dir)
	if err != nil {
		e.logf("Caddy's service could not be read from the Machine release in %s: %v", dir, err)
		return nil
	}
	p, err := plan.Parse(b, dir)
	if err != nil {
		return nil
	}
	return p.Services[name]
}

// sameJob reports whether two definitions run the same thing on the same data.
func sameJob(a, b *plan.Service) bool {
	return a.Image == b.Image && a.User == b.User && slices.Equal(a.Entrypoint, b.Entrypoint) &&
		slices.Equal(a.Command, b.Command) && slices.Equal(kept(a), kept(b))
}

// writable reports whether a container can write to anything that outlives it.
func writable(ms []Mounted) bool {
	for _, m := range ms {
		if m.Type != "tmpfs" && !m.ReadOnly {
			return true
		}
	}
	return false
}

// place is somewhere outside its containers that a service can write to.
type place struct{ typ, source, target string }

func (w place) String() string {
	if w.typ == "volume" {
		return "the volume " + w.source
	}
	return "the folder " + w.source
}

// places lists them, with each volume by the name that Docker knows it by.
func places(p *plan.Project, name string) []place {
	var out []place
	if p == nil || p.Services[name] == nil {
		return nil
	}
	for _, m := range p.Services[name].Mounts {
		if m.ReadOnly || m.Source == "" {
			continue
		}
		switch m.Type {
		case "volume":
			out = append(out, place{m.Type, p.Volumes[m.Source], m.Target})
		case "bind":
			if !strings.HasPrefix(m.Source, "./") { // that belongs to the release
				out = append(out, place{m.Type, m.Source, m.Target})
			}
		}
	}
	return out
}

func holdsPlace(ws []place, w place) bool {
	return slices.ContainsFunc(ws, func(o place) bool { return o.typ == w.typ && o.source == w.source })
}

// moved says why a service would start on data that is not known to be its own,
// or without the data it had, or returns "". A service that was renamed, or
// that takes over a volume or a folder, has no earlier version under its name to
// compare, so its image says nothing about the data.
func (e *Engine) moved(name string) (string, error) {
	base := strings.TrimSuffix(name, "-uid-init")
	if base != name && e.newProj.Services[base] != nil && machineInit(name, e.newProj.Services[name]) {
		return "", nil // it prepares that service's data, and that service is asked
	}
	var earlier []*plan.Project
	for _, p := range append([]*plan.Project{e.oldProj}, e.otherProjs...) {
		if p != nil {
			earlier = append(earlier, p)
		}
	}
	if len(earlier) == 0 {
		return "", nil // the first deploy from a release, which a person makes
	}
	now := places(e.newProj, name)
	// Its own is what every earlier release gave it: one of them may have
	// stopped before it reached this service.
	own := func(w place) bool {
		return !slices.ContainsFunc(earlier, func(p *plan.Project) bool { return !holdsPlace(places(p, name), w) })
	}
	settled := !slices.ContainsFunc(now, func(w place) bool { return !own(w) })
	for _, p := range earlier {
		for _, w := range places(p, name) {
			settled = settled && holdsPlace(now, w)
		}
	}
	if settled {
		return "", nil
	}
	run, found, err := e.W.Data.Running(name)
	if err != nil {
		return "", err
	}
	if found {
		var has []place
		for _, m := range run.Mounts {
			if !m.ReadOnly && (m.Type == "volume" || m.Type == "bind") {
				src := m.Source
				if m.Type == "volume" {
					src = m.Name
				}
				has = append(has, place{m.Type, src, m.Target})
			}
		}
		same := len(has) == len(now)
		for _, w := range now {
			same = same && slices.Contains(has, w)
		}
		if same {
			return "", nil
		}
	}
	for _, p := range earlier {
		for _, w := range places(p, name) {
			if holdsPlace(now, w) {
				continue
			}
			if _, holds, err := e.W.Data.Place(w.typ, w.source); err != nil {
				return "", err
			} else if holds {
				return fmt.Sprintf("%s would no longer use %s, which holds data", name, w), nil
			}
		}
	}
	for _, w := range now {
		if own(w) {
			continue
		}
		for _, p := range earlier {
			for n := range p.Services {
				if n != name && holdsPlace(places(p, n), w) {
					return fmt.Sprintf("%s would start to use %s, which another service, %s, kept its data in", name, w, n), nil
				}
			}
		}
		if _, holds, err := e.W.Data.Place(w.typ, w.source); err != nil {
			return "", err
		} else if holds {
			return fmt.Sprintf("%s would start to use %s, which already holds data", name, w), nil
		}
	}
	return "", nil
}

// keepsNothing reports whether a service has nowhere to keep data: no volume
// or folder of its own, and no database or other service to keep it in.
func (e *Engine) keepsNothing(name string, s *plan.Service) bool {
	return !writesTo(s) && s.NetworkMode == "" && e.worksWith(name, s) == ""
}

// worksWith names a service that keeps data and shares a private network with
// this one, in either release.
func (e *Engine) worksWith(name string, s *plan.Service) string {
	if app, relay := strings.CutPrefix(name, "egress-"); relay && e.newProj.Services[app] != nil {
		return "" // Machine's own relay for an app's outgoing requests
	}
	for _, proj := range []*plan.Project{e.newProj, e.oldProj} {
		if proj == nil {
			continue
		}
		own := s
		if proj.Services[name] != nil {
			own = proj.Services[name]
		}
		for n, o := range proj.Services {
			if n != name && !e.settledOneShot(n, o) && n != "caddy" && writesTo(o) && sharesPrivateNetwork(own, o) {
				return n
			}
		}
	}
	return ""
}

func writesTo(s *plan.Service) bool {
	for _, m := range s.Mounts {
		if m.Type != "tmpfs" && !m.ReadOnly {
			return true
		}
	}
	return false
}

// oneShot reports a service that prepared something and ended before the app
// that waits for it began. Docker may since have removed its container.
func (e *Engine) oneShot(name string, s *plan.Service) bool {
	if s == nil || len(s.AwaitedBy) == 0 {
		return false
	}
	run, found, err := e.W.Data.Running(name)
	switch {
	case err != nil:
		return false
	case found:
		return !run.Running && run.ExitCode == 0
	}
	return e.oldProj != nil && e.oldProj.Services[name] != nil && len(e.oldProj.Services[name].AwaitedBy) > 0
}

// settledOneShot reports a one-shot service that does to the data what it did
// before.
func (e *Engine) settledOneShot(name string, s *plan.Service) bool {
	return e.oneShot(name, s) && e.unproven(name) == ""
}

const (
	otherJob = "its image, settings or mounted files have changed"
	notKnown = "the engine could not compare it with every earlier release"
)

// unproven says why a one-shot service may do something else to the data than
// it last did, or returns "". Its image says nothing about that, so each thing
// that decides it has to be known to be the same: its definition and the
// volumes and networks it names, in every earlier release that it may have run
// from; the files of the release that it mounts; and the image that ran. An
// init that Machine writes only sets the owner of volumes.
func (e *Engine) unproven(name string) string {
	now := e.newProj.Services[name]
	if now == nil {
		return otherJob
	}
	if machineInit(name, now) {
		return ""
	}
	if name == "caddy-init" {
		if base := e.baseCaddy(e.rec.Release, name); base != nil && plan.Same(base, now) {
			return ""
		}
	}
	if k := now.Elsewhere(); k != "" {
		return "the engine does not compare what its Compose setting " + k + " points to, so every automatic deploy of this server waits"
	}
	var files []string
	for _, m := range now.Mounts {
		if rel, ok := strings.CutPrefix(m.Source, "./"); m.Type == "bind" && ok {
			files = append(files, path.Clean(rel))
		} else if m.Type == "bind" && e.holdsReleases(m.Source) {
			return "it mounts " + m.Source + ", which holds more than its own release, so every automatic deploy of this server waits"
		}
	}
	if e.oldProj == nil || e.uncompared || len(files) > 0 && e.filesUnread {
		return notKnown
	}
	for _, p := range append([]*plan.Project{e.oldProj}, e.otherProjs...) {
		if !plan.SameIn(p, e.newProj, name) {
			return otherJob
		}
	}
	if c := e.loadPlan().Service(name); c == nil || len(c.MountedFiles) > 0 {
		return otherJob
	}
	for _, f := range files {
		if why := e.unlike(f); why != "" {
			return why
		}
	}
	run, found, err := e.W.Data.Running(name)
	switch {
	case err != nil:
		return "its last container could not be read"
	case found && run.NeverRan:
		return "it has never run"
	case found && run.ImageID != e.rec.Images[now.Image]:
		return otherJob
	case !found && !strings.Contains(now.Image, "@sha256:"):
		return "its container is not on the server and its image has no digest, so which image last ran is not known"
	}
	return ""
}

// inReleases reports a path in the releases on the server, which hold no data.
func (e *Engine) inReleases(p string) bool {
	p = path.Clean(p) + "/"
	return strings.HasPrefix(p, e.C.Link+"/") || strings.HasPrefix(p, e.C.ReleasesDir+"/")
}

// releaseFile reports a file that a release brought with it. Anything else
// there, such as a folder, may hold what an app has written.
func (e *Engine) releaseFile(p string) bool {
	p = path.Clean(p)
	dir, rel := e.C.Link, strings.TrimPrefix(p, e.C.Link+"/")
	if in, ok := strings.CutPrefix(p, e.C.ReleasesDir+"/"); ok {
		commit, file, _ := strings.Cut(in, "/")
		dir, rel = e.C.ReleasesDir+"/"+commit, file
	} else if rel == p {
		return false
	}
	lines, link, err := e.listed(dir, rel)
	return err == nil && !link && len(lines) == 1 && strings.HasSuffix(lines[0], "\t./"+rel)
}

// holdsReleases reports a path in the releases, or a folder above them.
func (e *Engine) holdsReleases(p string) bool {
	above := strings.TrimSuffix(path.Clean(p), "/") + "/"
	return e.inReleases(p) || strings.HasPrefix(e.C.Link+"/", above) || strings.HasPrefix(e.C.ReleasesDir+"/", above)
}

// unlike says why a file or folder of the release is not known to be what every
// earlier release had there, or returns "". vps-release lists every file of a
// release with its mode and hash, and every link with its target. What a link
// leads to is not followed.
func (e *Engine) unlike(rel string) string {
	now, link, err := e.listed(e.rec.Release, rel)
	if err != nil || len(now) == 0 {
		return notKnown
	}
	if link {
		return "it mounts " + rel + " of the release, which is or contains a symbolic link, and the engine does not follow one, so every automatic deploy of this server waits"
	}
	dirs := []string{e.rec.BaseDir}
	for _, c := range e.rec.OtherBases {
		dirs = append(dirs, e.C.ReleasesDir+"/"+c)
	}
	for _, d := range dirs {
		was, _, err := e.listed(d, rel)
		if err != nil {
			return notKnown
		}
		if !slices.Equal(was, now) {
			return otherJob
		}
	}
	return ""
}

// listed is what a release's manifest says of a path and all below it, and
// whether a link is there or on the way to it.
func (e *Engine) listed(dir, rel string) (lines []string, link bool, err error) {
	b, err := e.W.Releases.ReadFile(dir, ".manifest")
	if err != nil {
		return nil, false, err
	}
	for l := range strings.Lines(string(b)) {
		l = strings.TrimSuffix(l, "\n")
		f := strings.SplitN(l, "\t", 4)
		if len(f) != 4 || !strings.HasPrefix(f[3], "./") {
			return nil, false, errors.New("the manifest has a line that cannot be read")
		}
		p := strings.TrimPrefix(f[3], "./")
		below := rel == "." || p == rel || strings.HasPrefix(p, rel+"/")
		if below {
			lines = append(lines, l)
		}
		link = link || f[0] == "L" && (below || strings.HasPrefix(rel, p+"/"))
	}
	return lines, link, nil
}

// The two shapes in which Machine writes an init: docker/render-app-uids.py
// and scripts/server/register-app.py. Each gives an app's volumes to the app's
// account, and changes nothing else.
var (
	initImageRe = regexp.MustCompile(`^busybox:[A-Za-z0-9_.-]+@sha256:[0-9a-f]{64}$`)
	uidInitRe   = regexp.MustCompile(` ! -user ([0-9]+) -o `)
	imageInitRe = regexp.MustCompile(`^\[ "\$\(stat -c %u:%g (/[A-Za-z0-9_./-]+)\)" = "([0-9]+:[0-9]+)" \] \|\| chown -R ([0-9]+:[0-9]+) (/[A-Za-z0-9_./-]+)$`)
	// programsRe are the folders that hold what an init runs.
	programsRe = regexp.MustCompile(`^/(etc|usr|(usr/)?(s?bin|lib[0-9]*)(/.*)?)?$`)
	// initKeys are all the settings that the two scripts write, as in INIT_KEYS
	// of ansible/files/compose-audit/check-compose-hardening.py.
	initKeys = []string{"image", "restart", "user", "cap_drop", "cap_add", "security_opt", "read_only", "network_mode",
		"mem_limit", "pids_limit", "command", "entrypoint", "volumes", "labels"}
)

// machineInit reports an init that has exactly one of those shapes. Anything
// more, such as a file placed over a program that it calls, makes it another.
func machineInit(name string, s *plan.Service) bool {
	for _, k := range s.Settings() {
		if !slices.Contains(initKeys, k) {
			return false
		}
	}
	var raw struct {
		Restart string           `json:"restart"`
		Volumes []map[string]any `json:"volumes"`
	}
	if json.Unmarshal(s.Raw, &raw) != nil || raw.Restart != "no" || !initImageRe.MatchString(s.Image) || s.User != "0:0" ||
		s.NetworkMode != "none" || !slices.Equal(s.CapAdd, []string{"CHOWN", "DAC_OVERRIDE"}) || len(raw.Volumes) == 0 {
		return false
	}
	var volumes, targets []string
	for _, v := range raw.Volumes {
		source, _ := v["source"].(string)
		target, _ := v["target"].(string)
		options, _ := v["volume"].(map[string]any)
		for k := range v {
			if k != "type" && k != "source" && k != "target" && k != "volume" {
				return false
			}
		}
		if v["type"] != "volume" || source == "" || len(options) > 0 || path.Clean(target) != target || programsRe.MatchString(target) {
			return false
		}
		volumes, targets = append(volumes, source), append(targets, target)
	}
	script := func(words, none []string) string {
		if len(none) > 0 || len(words) != 3 || words[0] != "/bin/sh" || words[1] != "-c" {
			return ""
		}
		return strings.ReplaceAll(words[2], "$$", "$") // Compose prints a literal $ as $$
	}
	slices.Sort(targets)
	switch {
	case strings.HasSuffix(name, "-uid-init"):
		got := script(s.Command, s.Entrypoint)
		id := uidInitRe.FindStringSubmatch(got)
		if id == nil {
			return false
		}
		slices.Sort(volumes)
		var roots []string
		for _, v := range volumes {
			roots = append(roots, "/v/"+v)
		}
		return slices.Equal(slices.Sorted(slices.Values(roots)), targets) && got == fmt.Sprintf(
			`c=$(find %s -xdev '(' ! -user %[2]s -o ! -group %[2]s ')' -exec chown -h %[2]s:%[2]s {} + -print) || exit 1; echo %[3]s: gave $(printf '%%s' "$c" | grep -c .) files to uid %[2]s`,
			strings.Join(roots, " "), id[1], name)
	case strings.HasSuffix(name, "--init"):
		var owned []string
		for _, part := range strings.Split(script(s.Entrypoint, s.Command), "; ") {
			m := imageInitRe.FindStringSubmatch(part)
			if m == nil || m[1] != m[4] || m[2] != m[3] {
				return false
			}
			owned = append(owned, m[1])
		}
		slices.Sort(owned)
		return slices.Equal(owned, targets)
	}
	return false
}

// vendor reports an image that has no data fingerprint.
func (e *Engine) vendor(s *plan.Service) bool {
	labels, err := e.W.Stack.ImageLabels(s.Image)
	return err == nil && appdata.Read(labels).State != appdata.Valid
}

// closePage closes a service to people. One that Caddy sends nobody to has no
// page.
func (e *Engine) closePage(svc string) error {
	to, err := e.routed(svc)
	if err != nil || !to {
		return err
	}
	return e.W.Router.Close(svc)
}

// staysClosed says that a service's page stays closed, if it has one.
func (e *Engine) staysClosed(svc string) string {
	if to, err := e.routed(svc); err == nil && !to {
		return ""
	}
	return " The page of " + svc + " stays closed."
}

// unsupported says why a service's data cannot be copied, put back and
// checked in private, or returns "" and fills x in.
func (e *Engine) unsupported(c *plan.ServiceChange, s *plan.Service, run Running, hook bool, x *journal.Safe) string {
	switch {
	case e.plan.FirstSwitch:
		return "this is the first deploy from a release"
	case hook:
		return "the app has a deploy hook, which can change its data in ways the check does not see"
	case c.User != nil:
		return "the update also changes the account the app runs as"
	case s.NetworkMode != "":
		return "the service is not on the stack's own networks"
	}
	port, err := e.relayPort(c.Name)
	// An image with no fingerprint is asked through its own health check, so it
	// needs no port, and no page is closed where Caddy sends nobody to it.
	if none := (unrelayable{}); err != nil && !(errors.As(err, &none) && e.vendor(s)) {
		return "the port it listens on is not known (" + err.Error() + ")"
	}
	points, err := e.W.Data.MountPoints()
	if err != nil {
		return "the server's mount points could not be read"
	}
	have := map[string]string{}
	var vols []journal.Volume
	seen := map[string]bool{}
	for _, m := range run.Mounts {
		if m.ReadOnly || m.Type == "tmpfs" {
			continue
		}
		if m.Type != "volume" {
			return "it writes to a folder of the server, " + m.Target
		}
		if !m.Plain {
			return "its volume " + m.Name + " is not an ordinary Docker volume"
		}
		have[m.Target] = m.Name
		if seen[m.Name] {
			continue
		}
		seen[m.Name] = true
		if why := e.Snapshots.Usable(snapshot.Volume{Name: m.Name, Path: m.Source}, points); why != "" {
			return "its volume " + m.Name + " cannot be kept: " + why
		}
		vols = append(vols, journal.Volume{Name: m.Name, Path: m.Source})
	}
	want := 0
	for _, m := range s.Mounts {
		if m.ReadOnly || m.Type == "tmpfs" {
			continue
		}
		if m.Type != "volume" {
			return "it writes to a folder of the server, " + m.Target
		}
		if have[m.Target] != e.newProj.Volumes[m.Source] {
			return "the update also changes which volumes it uses"
		}
		want++
	}
	if want != len(have) {
		return "the update also changes which volumes it uses"
	}
	for _, proj := range []*plan.Project{e.newProj, e.oldProj} {
		if proj == nil {
			continue
		}
		for n, o := range proj.Services {
			if n == c.Name || e.settledOneShot(n, o) {
				continue
			}
			for _, m := range o.Mounts {
				if m.Type == "volume" && seen[proj.Volumes[m.Source]] {
					return n + " uses the same volume"
				}
			}
		}
	}
	if n := e.worksWith(c.Name, s); n != "" {
		return "it works with " + n + ", which keeps data of its own"
	}
	for v := range seen {
		users, err := e.W.Data.Users(v)
		if err != nil {
			return "the containers that use its volume could not be listed"
		}
		for _, u := range users {
			if u.Name != run.Container && !e.settledOneShot(u.Service, e.newProj.Services[u.Service]) {
				return u.Name + " uses the same volume"
			}
		}
	}
	if x != nil {
		x.Port, x.Volumes = port, vols
	}
	return ""
}

func sharesPrivateNetwork(a, b *plan.Service) bool {
	for _, x := range a.Networks {
		if strings.HasSuffix(x, "_proxy") {
			continue // Caddy's, one for each app
		}
		for _, y := range b.Networks {
			if x == y {
				return true
			}
		}
	}
	return false
}

// longest is the most of one reason that an alert carries. The longest that the
// engine writes itself fits, with the command at its end.
const longest = 2000

// calm makes one line of at most longest characters from a reason. Part of it
// may be the words of an app or of a program that quoted one, and nothing in an
// alert may look like an instruction of its own.
func calm(s string) string {
	s = strings.Join(strings.Fields(strings.Map(func(r rune) rune {
		if !unicode.IsPrint(r) {
			return ' '
		}
		return r
	}, s)), " ")
	if r := []rune(s); len(r) > longest {
		s = string(r[:longest]) + " (the rest is left out)"
	}
	return s
}

// holdUpdate stops the run before anything has changed: it holds the commit,
// sends the one alert and exits 3. No refusal here is ever only in the log.
func (e *Engine) holdUpdate(title, why string) error {
	r := e.rec
	why = calm(why)
	next := e.holdNote()
	msg := fmt.Sprintf("The server has not deployed %s, because %s. %s", short(r.NewHead), strings.TrimSuffix(why, "."), e.unchanged())
	e.tell(title, strings.TrimSpace(msg+"\n\n"+next))
	return stop(ExitHeld, journal.Skipped, "%s", strings.TrimSpace(msg+" "+next))
}

// unchanged says how a deploy that stopped before any change leaves the
// server. A service that was already down is not called running.
func (e *Engine) unchanged() string {
	var down []string
	for _, svc := range slices.Compact(slices.Sorted(slices.Values(append(e.rec.SafeNames(), e.notUp...)))) {
		c, found, err := e.W.Stack.ServiceContainer(svc)
		if err == nil && (!found || !c.Running || c.Restarting || c.Health == "unhealthy") {
			down = append(down, svc)
		}
	}
	if len(down) == 0 {
		return "The running version and its data have not changed."
	}
	return fmt.Sprintf("This deploy has changed nothing. These services were already down before it, and are still down: %s.", strings.Join(down, ", "))
}

// holdNote holds the commit, and says what follows from that.
func (e *Engine) holdNote() string {
	r := e.rec
	next := fmt.Sprintf("Automatic deploys skip %s until a new commit reaches the branch.", short(r.NewHead))
	if !e.refused {
		next += " To try the same release again, run sudo vps-deploy."
	}
	if r.Action == "rollback" || r.Converge {
		next = ""
	} else if err := e.W.Releases.Hold(r.NewHead); err != nil {
		next = fmt.Sprintf("The hold on %s could not be recorded, so automatic deploys may try it again.", short(r.NewHead))
	} else {
		r.HoldDone = true
	}
	if e.refused {
		next = strings.TrimSpace(next + " " + e.withoutSnapshot())
	}
	return next
}

// withoutSnapshot is the one way on for a release that is always refused.
func (e *Engine) withoutSnapshot() string {
	return fmt.Sprintf("The engine cannot take a snapshot of all that data, so sudo vps-deploy refuses this release again. To apply the release without that snapshot, run: %s. The engine then copies what it can. For the rest, your last backup is the only copy from before the update, so check first that the last backup is recent.", e.goWithoutCommand())
}

// goWithoutCommand is the command that gives up the snapshots which this run
// could not take, and those that the person has given up already.
func (e *Engine) goWithoutCommand() string {
	names := slices.Compact(slices.Sorted(slices.Values(append(slices.Clone(e.noSnapshotOf), e.uncopied...))))
	return "sudo vps-deploy --no-snapshot=" + e.rec.NewHead + ":" + strings.Join(names, ",")
}

// acceptance refuses an acceptance that names another release.
func (e *Engine) acceptance() error {
	if e.noSnapshot != "" && e.noSnapshot != e.rec.NewHead {
		return stop(ExitFailed, journal.Failed, "--no-snapshot names %s, and this deploy is of %s. A person gives up the snapshot for one release only. Nothing has changed.", e.noSnapshot, e.rec.NewHead)
	}
	for _, svc := range e.noSnapshotOf {
		if e.newProj.Services[svc] == nil && (e.oldProj == nil || e.oldProj.Services[svc] == nil) {
			return stop(ExitFailed, journal.Failed, "--no-snapshot names %s, which is not a service of this stack. Nothing has changed.", svc)
		}
	}
	if e.acceptData == "" || e.acceptData == e.rec.NewHead {
		return nil
	}
	return stop(ExitFailed, journal.Failed, "--accept-data-changes names %s, and this deploy is of %s. A person accepts the changes of one release only. Nothing has changed.", e.acceptData, e.rec.NewHead)
}

// ---- the rehearsal -------------------------------------------------------

// The room an update needs: the snapshot, the same again for what a migration
// writes, two copies of the largest database to compare, and this reserve. A
// rehearsal needs one more copy of everything.
const dataReserve = 1 << 30

type room struct {
	need, free uint64
	rehearsal  uint64 // what a rehearsal needs
}

func (e *Engine) rehearseAll(p *plan.Plan) error {
	for _, name := range e.rec.SafeNames() {
		if c := p.Service(name); c == nil || c.Strategy != plan.SafeUpdate {
			delete(e.rec.Safe, name) // a gate held it back
		}
	}
	for _, svc := range e.rec.SafeNames() {
		if err := e.rehearse(svc); err != nil {
			return err
		}
	}
	return nil
}

func volumes(x *journal.Safe) []snapshot.Volume {
	var out []snapshot.Volume
	for _, v := range x.Volumes {
		out = append(out, snapshot.Volume{Name: v.Name, Path: v.Path})
	}
	return out
}

func (e *Engine) roomFor(x *journal.Safe) (r room, err error) {
	size, largest, err := snapshot.Size(volumes(x))
	if err != nil {
		return r, fmt.Errorf("the size of %s's data could not be read: %w", x.Service, err)
	}
	if r.free, _, err = e.W.Host.Disk(e.Snapshots.Root); err != nil {
		return r, fmt.Errorf("the free space could not be read: %w", err)
	}
	r.need = uint64(2*size + 2*largest + dataReserve)
	r.rehearsal = r.need + uint64(size)
	return r, nil
}

func (e *Engine) phase(x *journal.Safe, ph journal.Phase) error {
	x.Phase = ph
	e.rec.History = append(e.rec.History, journal.Step{At: e.J.Now(), Name: "data-update", Note: x.Service + " " + string(ph)})
	return e.save("safe:" + x.Service + ":" + string(ph))
}

func (e *Engine) rehearse(svc string) error {
	x := e.rec.Safe[svc]
	space, err := e.roomFor(x)
	if err != nil {
		return e.holdUpdate("Deploy stopped: "+svc+" was not updated", err.Error())
	}
	if space.free < space.need {
		return e.holdUpdate("Deploy stopped: no room to update "+svc+" safely",
			fmt.Sprintf("the update changes the data of %s, and there is no room to keep a copy of the data first. The update needs %d MB free, and the server has %d MB", svc, space.need>>20, space.free>>20))
	}
	// Every attempt counts, rehearsed or not, so that an update that brings
	// the server down is not tried for ever.
	led, err := e.Ledgers.Load(svc)
	if err != nil {
		return e.holdUpdate("Deploy stopped: "+svc+" was not updated", err.Error())
	}
	if led.AttemptCommit != e.rec.NewHead || e.rec.Action != "auto" { // a person starts the count again
		led.Attempts, led.AttemptCommit = 0, e.rec.NewHead
	}
	led.Attempts++
	if err := e.Ledgers.Save(led); err != nil {
		return e.holdUpdate("Deploy stopped: "+svc+" was not updated", err.Error())
	}
	need, avail, err := e.headroom(svc)
	switch {
	case space.free < space.rehearsal:
		x.NotRehearsed = "there is not enough free space for a second copy of its data"
	case err != nil:
		x.NotRehearsed = "the free memory could not be read"
	case avail < need+e.C.MemoryReserve:
		x.NotRehearsed = "there is not enough free memory to run both versions at once"
	}
	if x.NotRehearsed != "" && x.Vendor {
		return e.untried(x, x.NotRehearsed)
	}
	if x.NotRehearsed != "" && e.rec.Action == "auto" && x.OldData == (appdata.Value{}).String() {
		e.forgetAttempt(svc)
		return e.holdUpdate("Deploy needs you: "+svc+" cannot be tried on a copy first",
			fmt.Sprintf("the running version of %s does not say in which form it keeps its data, and the new version cannot be tried on a copy of the data, because %s", svc, x.NotRehearsed))
	}
	if x.NotRehearsed != "" {
		e.logf("%s: the new version is not tried on a copy first, because %s. An ordinary start was not tried either. The private check on the live data still runs, after the snapshot.", svc, x.NotRehearsed)
		return e.save("safe:" + svc + ":not-rehearsed")
	}
	if err := e.phase(x, journal.Rehearsing); err != nil {
		return err
	}
	e.logf("%s: trying the new version on a copy of its data. The running version keeps serving.", svc)
	why := e.rehearseOn(x)
	var silent *notReady
	if x.Vendor && errors.As(why, &silent) {
		// It may only need the network, which the copy does not have.
		return e.untried(x, "it did not become ready on a copy of its data, without the network: "+silent.Error())
	}
	if why != nil {
		e.forgetAttempt(svc)
		return e.holdUpdate("Deploy stopped: "+svc+" was not updated", why.Error())
	}
	e.logf("%s: the new version passed on the copy, and started there as usual.", svc)
	return e.phase(x, journal.Rehearsed)
}

// notReady is a version that did not say it was ready on the copy.
type notReady struct{ error }

// untried handles a version with no fingerprint that could not be tried on a
// copy. No private check follows on the live data, so only a person may go on.
func (e *Engine) untried(x *journal.Safe, why string) error {
	e.forgetAttempt(x.Service)
	if e.rec.Action == "auto" {
		return e.holdUpdate("Deploy needs you: the update of "+x.Service+" waits for you",
			fmt.Sprintf("the server could not try the new version of %s first: %s. If you know why, and still want the update, run sudo vps-deploy: it stops %s, takes a snapshot of its data and starts the new version", x.Service, strings.TrimSuffix(why, "."), x.Service))
	}
	x.NotRehearsed = why
	e.logf("%s: the new version was not tried on a copy: %s. A person started this deploy, so it goes on, after a snapshot.", x.Service, why)
	return e.save("safe:" + x.Service + ":not-rehearsed")
}

// forgetAttempt clears the count of interrupted attempts, once one has ended
// by itself.
func (e *Engine) forgetAttempt(svc string) {
	led, err := e.Ledgers.Load(svc)
	if err == nil && led.Attempts > 0 {
		led.Attempts, led.AttemptCommit = 0, ""
		err = e.Ledgers.Save(led)
	}
	if err != nil {
		e.logf("%s: the count of interrupted updates could not be cleared: %v", svc, err)
	}
}

func (e *Engine) rehearseOn(x *journal.Safe) error {
	w, err := e.Snapshots.Rehearsal(e.rec.ID, x.Service, volumes(x))
	if w != nil {
		defer func() {
			if err := w.Remove(); err != nil {
				e.logf("%s: the copy could not be removed: %v", x.Service, err)
			}
		}()
	}
	if err != nil {
		return fmt.Errorf("a copy of the data of %s could not be made to try the update on: %w", x.Service, err)
	}
	on := map[string]string{}
	for _, v := range w.Volumes {
		on[v.Name] = v.Path
	}
	if err := e.private(x, on, !x.Vendor); err != nil {
		if x.Vendor {
			return &notReady{err}
		}
		return fmt.Errorf("the new version of %s did not pass its check on a copy of the data: %w", x.Service, err)
	}
	e.crash("safe:" + x.Service + ":copy-checked")
	// Before the ordinary start, whose jobs may change rows as they should.
	found, err := w.Changes()
	if err != nil {
		return fmt.Errorf("the data of %s could not be compared before and after the update: %w", x.Service, err)
	}
	if err := e.judge(x, found, false); err != nil || x.Vendor {
		return err // a vendor's app has only the one way to start
	}
	if err := e.private(x, on, false); err != nil {
		return fmt.Errorf("the new version of %s passed its check on a copy of the data, and then did not start as usual on that copy: %w", x.Service, err)
	}
	return nil
}

// judge refuses changes to existing data that the image does not declare and
// no person has accepted.
//
// On the live data, after a trial on a copy, an acceptance covers only the
// kinds of change that the trial made. How many rows change may differ.
func (e *Engine) judge(x *journal.Safe, found appdata.Comparison, live bool) error {
	for _, t := range found.Changes {
		if len(t.LostColumns) > 0 {
			var cols []string
			for _, c := range t.LostColumns {
				cols = append(cols, appdata.Printable("column", c))
			}
			e.logf("%s", calm(fmt.Sprintf("%s: the update drops from %s these columns, which hold values: %s.", x.Service, appdata.Printable("table", t.Table), strings.Join(cols, ", "))))
		}
	}
	labels, err := e.W.Stack.ImageLabels(x.NewImage)
	if err != nil {
		return fmt.Errorf("the labels of %s's new image could not be read: %w", x.Service, err)
	}
	declared, err := appdata.ReadChanges(labels)
	if err != nil {
		return err
	}
	if s := appdata.DescribeAll(found.Changes); s != "" {
		e.logf("%s: the update would %s.", x.Service, s)
	}
	left := declared.Undeclared(found)
	if x.Vendor {
		// Its own start may rightly change rows: it expires messages, or
		// writes a setting again. Only a table that is lost holds it.
		left = appdata.Lost(found)
	}
	if len(left) == 0 {
		return nil
	}
	for _, t := range left {
		if t.Table == appdata.Damaged {
			return fmt.Errorf("the update of %s would %s", x.Service, appdata.DescribeAll(left))
		}
	}
	again, all := live && x.NotRehearsed == "", left
	if e.acceptData == e.rec.NewHead {
		if again {
			left = appdata.Beyond(left, e.accepted[x.Service])
		} else {
			e.accepted[x.Service] = left
		}
		if len(left) == 0 || !again {
			e.accept(x, all, again)
			return nil
		}
	}
	declares := ", and no migration in this update declares that"
	if x.Vendor {
		declares = ""
	}
	if again {
		return fmt.Errorf("the update of %s would %s%s. The trial on a copy of the data did not show this. An acceptance covers only the changes that the next trial shows. If the next trial shows this change, its alert gives the command that accepts the change. If it does not, the update is refused again, and the app needs a corrected version", x.Service, appdata.DescribeAll(left), declares)
	}
	return fmt.Errorf("the update of %s would %s%s. If the change is intended, accept it with: sudo vps-deploy --accept-data-changes=%s", x.Service, appdata.DescribeAll(left), declares, e.rec.NewHead)
}

// accept records that a person has accepted all these changes. On the live
// data, after a trial, it sends an alert if more rows changed than the trial
// showed, because that is what the person had seen.
func (e *Engine) accept(x *journal.Safe, all []appdata.TableChange, again bool) {
	if !again {
		e.logf("%s: a person has accepted these changes for %s: %s.", x.Service, short(e.rec.NewHead), appdata.DescribeAll(all))
		return
	}
	both, more := appdata.Against(all, e.accepted[x.Service])
	e.logf("%s: a person has accepted these changes for %s: %s.", x.Service, short(e.rec.NewHead), both)
	if more != "" {
		e.owed = append(e.owed, x.Service)
		e.W.Host.Notify("More rows changed than in the trial: "+x.Service,
			calm(fmt.Sprintf("The update of %s to %s changed more rows of the live data than its trial on a copy did: %s. A person has accepted changes of this kind, so the server is going on with the update, and sends another alert if the update fails. If this is more than you intended, the data from before the update is in the snapshot %s.", x.Service, short(e.rec.NewHead), more, x.Snapshot)),
			"high", "warning")
	}
}

func privateName(svc string) string { return "deploy-" + svc + "-private-check" }

// private runs the new version with no network, waits until it says that it
// is ready, and stops it. check asks for the private check; without it the
// version starts as it would for people.
func (e *Engine) private(x *journal.Safe, on map[string]string, check bool) error {
	d, name := e.W.Data, privateName(x.Service)
	if _, found, err := e.W.Stack.Container(name); err != nil || found {
		if err := e.W.Stack.Remove(name, e.C.StopTimeout); err != nil {
			return fmt.Errorf("an earlier check's container could not be removed: %w", err)
		}
	}
	run := PrivateRun{Dir: e.rec.Release, Service: x.Service, Name: name, Deploy: e.rec.ID, Health: x.Vendor && x.Asks == "", Retries: x.Retries, Replace: on}
	if check {
		run.Env = map[string]string{appdata.CheckEnv: "1"}
	}
	err := d.StartPrivate(run)
	if err != nil {
		e.logf("%s: %s", x.Service, calm(err.Error()))
		err = fmt.Errorf("it did not start, and the deploy log has Docker's message")
	} else if err = e.waitPrivate(x, name); err != nil {
		if path, kerr := d.KeepOutput(name, x.Service); kerr != nil {
			e.logf("%s: the output of the check could not be kept: %v", x.Service, kerr)
		} else {
			e.logf("%s: the end of what the new version printed is in %s, which only root can read.", x.Service, path)
		}
	}
	if rerr := e.W.Stack.Remove(name, e.C.StopTimeout); rerr != nil && err == nil {
		err = fmt.Errorf("it could not be stopped: %w", rerr)
	}
	return err
}

func (e *Engine) waitPrivate(x *journal.Safe, name string) error {
	within := max(e.C.CheckTimeout, time.Duration(x.StartsWithin)*time.Second)
	deadline := e.W.Host.Now().Add(within)
	var last Probe
	for {
		c, found, err := e.W.Stack.Container(name)
		if err == nil && (!found || !c.Running) {
			return fmt.Errorf("it stopped before it was ready")
		}
		switch {
		case err != nil:
		case x.Vendor && x.Asks == "":
			last = Probe{Err: fmt.Errorf("its health check says %s", c.Health)}
			if c.Health == "healthy" {
				return nil
			}
		case x.Vendor:
			if last = e.W.Data.AskPrivate(name, x.AsksPort, x.Asks); last.Err == nil && last.Status >= 100 && last.Status < 500 {
				return nil
			}
		default:
			if last = e.W.Data.AskPrivate(name, x.Port, appdata.CheckPath); last.Err == nil && last.Status == 200 {
				return nil
			}
		}
		if !e.W.Host.Now().Before(deadline) {
			return fmt.Errorf("it was not ready within %s (last answer: %s)", within, describe(last))
		}
		e.W.Host.Sleep(2 * time.Second)
	}
}

// ---- the pause -----------------------------------------------------------

func (e *Engine) prepareSafe(p *plan.Plan) error {
	names := e.rec.SafeNames() // before keepFirst adds its own
	type step struct {
		x  *journal.Safe
		do func(*journal.Safe) error
	}
	var steps []step
	first, err := e.keepers(p)
	if err != nil {
		return e.holdUpdate("Deploy stopped: the data could not be kept first", err.Error())
	}
	for _, x := range first {
		steps = append(steps, step{x, e.keepFirst})
	}
	for _, svc := range names {
		steps = append(steps, step{e.rec.Safe[svc], e.prepareOne})
	}
	if len(names) == 0 {
		defer e.freeBackupLock() // no data changes after this
	}
	for _, s := range steps {
		svc := s.x.Service
		if err := s.do(s.x); err != nil {
			e.returnSafe()
			if aerr := e.safeAttention(); aerr != nil {
				return aerr
			}
			e.forgetAttempt(svc)
			if len(e.down) > 0 {
				msg := fmt.Sprintf("The server has not deployed %s, because %s.", short(e.rec.NewHead), strings.TrimSuffix(calm(err.Error()), "."))
				e.tellDown(strings.TrimSpace(msg + " " + e.holdNote()))
				return stop(ExitAttention, journal.Failed, "%s", msg)
			}
			return e.holdUpdate("Deploy stopped: "+svc+" was not updated", err.Error())
		}
	}
	return nil
}

func (e *Engine) lockBackups(svc string) error {
	if e.backupLock == nil {
		release, err := e.W.Data.BackupLock(10 * time.Minute)
		if err != nil {
			return fmt.Errorf("a backup is running, and it must not read the data of %s while the %s changes it: %w", svc, e.change(), err)
		}
		e.backupLock = release
	}
	return nil
}

// noCopy is why some of a service's data cannot be copied first. A lasting
// reason is one that another try does not change.
type noCopy struct {
	svc, data, why string
	lasting        bool
}

func (n *noCopy) Error() string {
	return fmt.Sprintf("no snapshot of all the data of %s can be taken first: %s", n.svc, n.why)
}

// refuse stops an update that a person started, because of data that cannot be
// copied. After a lasting reason, the alert ends with withoutSnapshot.
func (e *Engine) refuse(ns []*noCopy) error {
	var whys []string
	for _, n := range ns {
		whys = append(whys, n.Error())
		e.uncopied = append(e.uncopied, n.svc)
		e.refused = e.refused || n.lasting
	}
	why := strings.Join(whys, "; ")
	if !e.refused {
		why += ". The last backup would be the only way back. If you still want the update, run: " + e.goWithoutCommand()
	}
	return errors.New(why)
}

// goWithout reports whether a person has accepted, for this release and this
// service, that data which cannot be copied is not.
func (e *Engine) goWithout(svc string, why error) bool {
	if e.noSnapshot != e.rec.NewHead || !slices.Contains(e.noSnapshotOf, svc) {
		return false
	}
	e.logf("%s: %s. A person has chosen to update it all the same.", svc, calm(why.Error()))
	return true
}

// goesWithout notes data that has no copy although the update goes on.
func (e *Engine) goesWithout(svc string, data []string) {
	has, its := "has", "its"
	if len(data) > 1 {
		has, its = "have", "their"
	}
	e.logf("%s: %s %s no copy from before this update. The last backup is the only way back for %s data.", svc, strings.Join(data, " and "), has, its)
}

// keepers lists the snapshots to take before a person's deploy replaces what
// keeps data and cannot be tried first: one for each service that runs on the
// data now, which need not be the one that will. A volume that no running
// container uses is copied as it is. Without a snapshot of all its data the
// service is not updated, unless a person has said so for this commit. What can
// be copied is copied then too, of that service and of the others.
func (e *Engine) keepers(p *plan.Plan) ([]*journal.Safe, error) {
	if len(p.Waiting()) == 0 || p.FirstSwitch {
		return nil, nil
	}
	points, err := e.W.Data.MountPoints()
	if err != nil {
		return nil, fmt.Errorf("the server's mount points could not be read: %w", err)
	}
	var out []*journal.Safe
	var not []*noCopy
	type lacking struct {
		svc  string
		data []string
	}
	var lacks []lacking
	by, kept, looked := map[string]*journal.Safe{}, map[string]bool{}, map[string]bool{}
	for _, c := range p.Waiting() {
		if e.isHeld(c.Name) {
			continue
		}
		vols, left, err := e.toKeep(c, points)
		if err != nil {
			return nil, err
		}
		if len(left) > 0 && !e.goWithout(c.Name, left[0]) {
			not = append(not, left[0])
			continue
		}
		var without []string
		for _, n := range left {
			without = append(without, n.data)
		}
		looked[c.Name], lacks = true, append(lacks, lacking{c.Name, without})
		for _, v := range vols {
			if kept[v.Name] {
				continue
			}
			kept[v.Name] = true
			x := by[v.on]
			if x == nil {
				x = &journal.Safe{Service: v.on, Serving: true, Container: v.now.Container, Restart: v.now.Restart, StartOld: v.now.Running,
					OldImage: v.now.Image, OldImageID: v.now.ImageID, OldData: appdata.Read(v.now.Labels).String()}
				by[v.on] = x
				out = append(out, x)
			}
			x.Volumes = append(x.Volumes, v.Volume)
			for _, w := range without {
				if !slices.Contains(x.Without, w) {
					x.Without = append(x.Without, w)
				}
			}
		}
	}
	if len(not) > 0 {
		return nil, e.refuse(not)
	}
	for _, l := range lacks {
		// Another service that this deploy updates gets a snapshot of its own,
		// and says itself what that one lacks.
		data := slices.DeleteFunc(l.data, func(d string) bool {
			svc, other := strings.CutPrefix(d, "the service ")
			return other && looked[svc] && by[svc] != nil
		})
		if len(data) > 0 {
			e.goesWithout(l.svc, data)
		}
	}
	return out, nil
}

// inUse is a volume to copy, and the service that runs on it now.
type inUse struct {
	journal.Volume
	on  string
	now Running
}

// toKeep lists the volumes that one service's update may change and that can be
// copied, and why the rest of that data cannot be.
func (e *Engine) toKeep(c *plan.ServiceChange, points []string) (out []inUse, left []*noCopy, err error) {
	d, svc, s := e.W.Data, c.Name, e.newProj.Services[c.Name]
	run, found, err := d.Running(svc)
	if err != nil {
		return nil, nil, fmt.Errorf("the running container of %s could not be read: %w", svc, err)
	}
	if found && c.Moved == "" && run.ImageID == e.rec.Images[s.Image] && !e.oneShot(svc, s) {
		return nil, nil, nil // an earlier run finished the update
	}
	var ms []Mounted
	for _, m := range run.Mounts {
		// A file of the release is no data: the next release brings its own.
		if !m.ReadOnly && m.Type != "tmpfs" && !(m.Type == "bind" && e.releaseFile(m.Source)) {
			ms = append(ms, m)
		}
	}
	if !found && e.oldProj != nil && e.oldProj.Services[svc] != nil {
		for _, m := range e.oldProj.Services[svc].Mounts {
			rel, in := strings.CutPrefix(m.Source, "./")
			if m.Type != "bind" || m.ReadOnly || !in || e.releaseFile(e.rec.BaseDir+"/"+rel) {
				continue
			}
			left, holds, err := d.Place(m.Type, e.rec.BaseDir+"/"+rel)
			if err != nil {
				return nil, nil, fmt.Errorf("the data of %s could not be looked at: %w", svc, err)
			}
			if left.Target = m.Target; holds {
				ms = append(ms, left)
			}
		}
	}
	if !found || c.Moved != "" || e.oneShot(svc, s) {
		for _, w := range places(e.newProj, svc) {
			m, holds, err := d.Place(w.typ, w.source)
			if err != nil {
				return nil, nil, fmt.Errorf("the data of %s could not be looked at: %w", svc, err)
			}
			if m.Target = w.target; holds {
				ms = append(ms, m)
			}
		}
	}
	not := func(data, why string, lasting bool) { left = append(left, &noCopy{svc, data, why, lasting}) }
	if n := e.worksWith(svc, s); n != "" {
		not("the service "+n, "it works with "+n+", which keeps data of its own", true)
	}
	for _, m := range ms {
		if m.Type != "volume" || !m.Plain {
			not("the folder "+m.Target, "it writes to "+m.Target+", which is not an ordinary Docker volume", true)
			continue
		}
		vol := "the volume " + m.Name
		if why := e.Snapshots.Usable(snapshot.Volume{Name: m.Name, Path: m.Source}, points); why != "" {
			not(vol, "its volume "+m.Name+" cannot be kept: "+why, true)
			continue
		}
		users, err := d.Users(m.Name)
		if err != nil {
			return nil, nil, fmt.Errorf("the containers that use the volume %s could not be listed: %w", m.Name, err)
		}
		users = slices.DeleteFunc(users, func(u Container) bool { return !u.Running })
		if len(users) > 1 {
			not(vol, "both "+users[0].Name+" and "+users[1].Name+" are using the volume "+m.Name, false)
			continue
		}
		v := inUse{journal.Volume{Name: m.Name, Path: m.Source}, svc, run}
		if len(users) == 1 && users[0].Name != run.Container {
			v.on = users[0].Service
			if v.now, _, err = d.Running(v.on); err != nil || v.now.Container != users[0].Name {
				not(vol, users[0].Name+", which uses the volume "+m.Name+", is not a service of this stack", false)
				continue
			}
		}
		out = append(out, v)
	}
	return out, left, nil
}

// keepFirst takes a snapshot before an update that a person has approved. The
// service stops while its volumes are copied, and then serves again until the
// update replaces it. Nothing here ever puts the snapshot back:
// docs/deploy-engine.md tells a person how to.
func (e *Engine) keepFirst(x *journal.Safe) error {
	svc := x.Service
	free, _, err := e.W.Host.Disk(e.Snapshots.Root)
	if err != nil {
		return fmt.Errorf("the free space could not be read: %w", err)
	}
	// What does not fit, or turns out not to be copied, is left out if a person
	// has given up this service's snapshot: the largest volume first.
	for {
		largest, size := -1, int64(0)
		var most int64
		for i, v := range volumes(x) {
			n, _, err := snapshot.Size([]snapshot.Volume{v})
			if err != nil {
				return fmt.Errorf("the size of %s's data could not be read: %w", svc, err)
			}
			if size += n; largest < 0 || n > most {
				largest, most = i, n
			}
		}
		need := uint64(size + dataReserve)
		if free >= need {
			break
		}
		n := &noCopy{svc, "", fmt.Sprintf("there is no room to keep a copy. The copy needs %d MB free, and the server has %d MB", need>>20, free>>20), false}
		if !e.goWithout(svc, n) {
			return e.refuse([]*noCopy{n})
		}
		if e.leaveOut(x, x.Volumes[largest].Name); len(x.Volumes) == 0 {
			return nil
		}
	}
	if err := e.lockBackups(svc); err != nil {
		return err
	}
	e.rec.AddSafe(x)
	if err := e.phase(x, journal.Stopping); err != nil {
		return err
	}
	if x.Container != "" {
		if err := e.W.Data.Halt(x.Container, e.C.StopTimeout); err != nil {
			return fmt.Errorf("the running version of %s could not be stopped: %w", svc, err)
		}
	}
	for len(x.Volumes) > 0 {
		err := e.takeSnapshot(x)
		if err == nil {
			break
		}
		var not *notCopied
		if !errors.As(err, &not) {
			return err
		}
		if n := (&noCopy{svc, "", strings.TrimSuffix(not.why, "."), false}); !e.goWithout(svc, n) {
			return e.refuse([]*noCopy{n})
		}
		var one *snapshot.VolumeError
		if !errors.As(err, &one) { // not the fault of one volume
			for len(x.Volumes) > 0 {
				e.leaveOut(x, x.Volumes[0].Name)
			}
			break
		}
		e.leaveOut(x, one.Volume)
	}
	if len(x.Volumes) == 0 {
		// Nothing was copied in full, so what there is of a copy is no use.
		if err := e.Snapshots.Discard(snapshot.ID(e.rec.ID, svc)); err != nil {
			e.logf("%s: the unfinished copy could not be removed: %v", svc, err)
		}
	}
	if x.StartOld {
		var down error
		why := ""
		if err := e.startOld(x); err != nil {
			down = fmt.Errorf("%s could not be started again after its data was copied: %w", svc, err)
			why = "could not be started again: " + err.Error()
		} else if _, err := e.waitUp(svc); err != nil {
			down = fmt.Errorf("%s was started again after its data was copied, and did not come up: %w", svc, err)
			why = "was started again and did not come up: " + err.Error()
		}
		if down != nil {
			if !e.goWithout(svc, down) {
				return down
			}
			// The new version may be what gets it running again. Until the
			// switch, a failure still tries the old one.
			e.passed = append(e.passed, passedOver{x, why})
			return nil
		}
	}
	return e.phase(x, journal.Returned)
}

// passedOver is a service whose old version did not come up again after the
// copy, and why. A person wants its update all the same.
type passedOver struct {
	x   *journal.Safe
	why string
}

// notePassed notes each such service that is not up although the release has
// been switched, for example because an app's deploy hook failed before the
// stack came up. The old version is not started here: the release is another.
func (e *Engine) notePassed() {
	for _, o := range e.passed {
		_, err := e.waitUpFor(o.x.Service, 2*e.C.SteadyFor, 0)
		if err == nil {
			continue
		}
		run, found, rerr := e.W.Data.Running(o.x.Service)
		if rerr != nil || !found || run.ImageID == o.x.OldImageID {
			e.leaveDown(o.x, o.why)
			continue
		}
		e.down = append(e.down, downed{o.x, fmt.Sprintf("The new version of %s is not running: %s.", o.x.Service, calm(err.Error()))})
	}
}

// leaveOut takes a volume out of the snapshot that a person has given up.
func (e *Engine) leaveOut(x *journal.Safe, volume string) {
	x.Volumes = slices.DeleteFunc(x.Volumes, func(v journal.Volume) bool { return v.Name == volume })
	x.Without = append(x.Without, "the volume "+volume)
	e.goesWithout(x.Service, []string{"the volume " + volume})
}

// notCopied is a snapshot that failed, and not the journal beside it.
type notCopied struct {
	error
	why string
}

func (n *notCopied) Unwrap() error { return n.error }

// takeSnapshot copies the volumes of a service that has just been stopped.
func (e *Engine) takeSnapshot(x *journal.Safe) error {
	if err := e.unused(x); err != nil {
		return &notCopied{err, err.Error()}
	}
	if err := e.phase(x, journal.Snapshotting); err != nil {
		return err
	}
	from, _ := e.oldRelease(x)
	m, err := e.Snapshots.Take(snapshot.Meta{Service: x.Service, Deploy: e.rec.ID, Reason: e.reason(),
		Image: x.OldImage, ImageID: x.OldImageID, Data: x.OldData, Commit: from, Volumes: volumes(x), Without: x.Without})
	if err != nil {
		return &notCopied{fmt.Errorf("the data of %s could not be copied before the %s: %w", x.Service, e.change(), err), err.Error()}
	}
	x.Snapshot = m.ID
	e.logf("%s: %d files (%d MB) are kept in the snapshot %s.", x.Service, m.Files, m.Bytes>>20, m.ID)
	return nil
}

func (e *Engine) prepareOne(x *journal.Safe) error {
	space, err := e.roomFor(x)
	if err != nil {
		return err
	}
	if space.free < space.need {
		return fmt.Errorf("there is no longer room to keep a copy of the data of %s first. The update needs %d MB free, and the server has %d MB", x.Service, space.need>>20, space.free>>20)
	}
	if err := e.closeAndCopy(x); err != nil {
		return err
	}
	if x.Vendor {
		// It has no private check. Its first start on the live data is the
		// opening, so the snapshot stands and nothing runs before that.
		return e.phase(x, journal.Checked)
	}
	if err := e.phase(x, journal.Checking); err != nil {
		return err
	}
	if err := e.private(x, nil, true); err != nil {
		return fmt.Errorf("the new version of %s did not pass its check on the data: %w", x.Service, err)
	}
	// Again after a trial on a copy, because people saved more meanwhile.
	found, err := e.Snapshots.Changes(x.Snapshot)
	if err != nil {
		return fmt.Errorf("the data of %s could not be compared before and after the update: %w", x.Service, err)
	}
	if err := e.judge(x, found, true); err != nil {
		return err
	}
	return e.phase(x, journal.Checked)
}

func (e *Engine) reason() string {
	if e.change() == "restore" {
		return snapshot.BeforeRestore
	}
	return "before-update"
}

// closeAndCopy closes a service's page, stops it and takes the snapshot.
func (e *Engine) closeAndCopy(x *journal.Safe) error {
	if err := e.lockBackups(x.Service); err != nil {
		return err
	}
	if err := e.phase(x, journal.Closing); err != nil {
		return err
	}
	if err := e.closePage(x.Service); err != nil {
		return fmt.Errorf("Caddy could not close %s for the %s: %w", x.Service, e.change(), err)
	}
	if err := e.phase(x, journal.Stopping); err != nil {
		return err
	}
	if x.Container == "" {
		return e.takeSnapshot(x) // see absent
	}
	if err := e.W.Data.Halt(x.Container, e.C.StopTimeout); err != nil {
		return fmt.Errorf("the running version of %s could not be stopped: %w", x.Service, err)
	}
	return e.takeSnapshot(x)
}

// unused makes sure no running container has the volumes mounted, before
// they are copied, and before a folder is renamed under one.
func (e *Engine) unused(x *journal.Safe) error {
	for _, v := range x.Volumes {
		users, err := e.W.Data.Users(v.Name)
		if err != nil {
			return fmt.Errorf("the containers that use the volume %s could not be listed: %w", v.Name, err)
		}
		for _, u := range users {
			if u.Running {
				return &snapshot.VolumeError{Volume: v.Name, Err: fmt.Errorf("%s is still running and uses the volume %s", u.Name, v.Name)}
			}
		}
	}
	return nil
}

// ---- the way back --------------------------------------------------------

// returnSafe puts back every service that has not opened: its data, if the
// new version may have touched it, then its old version, then its page. What
// it could not put back keeps its phase, and the next run tries again.
func (e *Engine) returnSafe() {
	for _, svc := range e.rec.SafeNames() {
		x := e.rec.Safe[svc]
		if err := e.returnOne(x); err != nil {
			e.logf("%s: %v", svc, err)
			e.stuck = append(e.stuck, fmt.Sprintf("%s could not be put back as it was before the %s: %v", svc, e.change(), err))
		}
	}
	e.freeBackupLock()
}

func (e *Engine) freeBackupLock() {
	if e.backupLock != nil {
		e.backupLock()
		e.backupLock = nil
	}
}

func (e *Engine) returnOne(x *journal.Safe) (err error) {
	defer func() {
		if err != nil {
			e.shut = append(e.shut, x.Service)
		}
	}()
	switch x.Phase {
	case "", journal.Rehearsing, journal.Rehearsed, journal.Returned, journal.Opening, journal.Opened:
		return nil
	}
	if x.Phase == journal.Restored {
		// restore.sh says that the data is back, and then moves the snapshot away.
		_, lerr := e.Snapshots.Load(x.Snapshot)
		x.Replaced = x.Replaced || errors.Is(lerr, fs.ErrNotExist)
	}
	// A phase that cannot be saved, on a full disk say, does not stop the way
	// back. The record on disk is then still one from before the opening, and
	// going back from there again changes nothing that is already back.
	saved := true
	note := func(ph journal.Phase) {
		if err := e.phase(x, ph); err != nil {
			saved = false
			e.logf("%s: the journal could not record %s: %v", x.Service, ph, err)
		}
	}
	switch x.Phase {
	case journal.Placing, journal.Checking, journal.Checked, journal.Restoring:
		if x.Point != "" && e.W.Backups != nil {
			// A restore.sh that outlived its engine must not move files into
			// place behind the data that goes back here.
			release, err := e.W.Backups.Quiet(5 * time.Minute)
			if err != nil {
				return err
			}
			defer release()
		}
		note(journal.Restoring)
		if err := e.W.Stack.Remove(privateName(x.Service), e.C.StopTimeout); err != nil {
			return fmt.Errorf("the private check's container could not be removed: %w", err)
		}
		left, err := e.Snapshots.Unrestored(x.Snapshot)
		if err != nil {
			return err
		}
		if left > 0 {
			if err := e.unused(x); err != nil {
				return err
			}
			if err := e.Snapshots.Restore(x.Snapshot, false); err != nil {
				return err
			}
		}
		note(journal.Restored)
	}
	if x.StartOld {
		why := ""
		if err := e.startOld(x); err != nil {
			why = "could not be started again: " + err.Error()
		} else if _, err := e.waitUp(x.Service); err != nil {
			why = "was started again and did not come up: " + err.Error()
		}
		if why != "" {
			// The data is back, so a corrected version can be deployed. The
			// record says so once a person has been told (tellDown).
			e.leaveDown(x, why)
			return nil
		}
		if !x.Serving {
			if err := e.W.Router.Open(x.Service); err != nil {
				return fmt.Errorf("%s is running, and Caddy could not open it to people again: %w", e.formerly(x, "its previous version", "it"), err)
			}
		}
		if x.Replaced {
			e.logf("%s: %s is serving again. %s", x.Service, e.formerly(x, "the previous version", "it"), replacedData)
		} else {
			e.logf("%s: %s is serving again, with its data as it was.", x.Service, e.formerly(x, "the previous version", "it"))
		}
	} else if x.Replaced {
		if !x.Serving {
			e.shut = append(e.shut, x.Service)
		}
		e.logf("%s: it was not running, and it has not been started.%s %s", x.Service, e.staysClosed(x.Service), replacedData)
	} else if x.Serving {
		e.logf("%s: it was not running, and its data has not changed.", x.Service)
	} else if x.Point != "" {
		e.shut = append(e.shut, x.Service)
		e.logf("%s: its data is as it was before the restore. The app was not running, and it stays closed.", x.Service)
	} else {
		e.shut = append(e.shut, x.Service)
		e.logf("%s: its data is as it was. The service stays closed, because no version that can read the data was serving.", x.Service)
	}
	note(journal.Returned)
	if !saved {
		return nil // the next run reads the snapshot to see that it is used up
	}
	// Used up, or never needed: what is left holds only the update's data.
	if err := e.Snapshots.Discard(snapshot.ID(e.rec.ID, x.Service)); err != nil {
		e.logf("%s: the leftover files of the %s could not be removed: %v", x.Service, e.change(), err)
	}
	return nil
}

// replacedData is what a person reads of an app whose record is Replaced.
const replacedData = "Its data is what restore.sh has put in place."

// leaveDown notes a service whose data is in place and whose previous version
// is not up. The files of its update stay until their time is up.
func (e *Engine) leaveDown(x *journal.Safe, why string) {
	data := "Its data is in place, as it was before the " + e.change() + "."
	if x.Replaced {
		data = replacedData
	}
	s := fmt.Sprintf("%s %s. %s", e.formerly(x, "The previous version of "+x.Service, x.Service), strings.TrimSuffix(calm(why), "."), data)
	id := snapshot.ID(e.rec.ID, x.Service)
	if n, err := e.Snapshots.Unrestored(id); err == nil && n > 0 {
		s += fmt.Sprintf(" A copy of that data is kept in the snapshot %s.", id)
		if len(x.Without) > 0 {
			s += fmt.Sprintf(" The snapshot does not hold %s.", strings.Join(x.Without, " or "))
		}
	} else if err == nil {
		s += fmt.Sprintf(" The snapshot has become the live data again, and what the %s had made of the data is kept in its folder, %s.", e.change(), id)
	}
	page := e.staysClosed(x.Service) != ""
	if x.Serving && page {
		s += " Its page was not closed."
	} else if page {
		s += " Its page stays closed."
	}
	if !x.Serving {
		e.shut = append(e.shut, x.Service)
	}
	e.logf("%s", s)
	e.down, e.notUp = append(e.down, downed{x, s}), append(e.notUp, x.Service)
	e.crash("down:noted")
}

// formerly picks the words for the version that ran before: an update has a
// previous version, and a restore changes no version.
func (e *Engine) formerly(x *journal.Safe, update, restore string) string {
	if x.Point != "" {
		return restore
	}
	return update
}

// downed is a service that leaveDown noted, and what a person is told of it.
type downed struct {
	x    *journal.Safe
	says string
}

// tellDown sends the alert for the services that leaveDown noted, and only
// then records that they are back. A run killed before that leaves them to the
// next one, which looks again and sends the alert again. An alert that cannot
// be delivered is not waited for: vps-notify keeps it and tries it again.
func (e *Engine) tellDown(rest string) {
	if len(e.down) == 0 {
		return
	}
	var says []string
	for _, d := range e.down {
		says = append(says, d.says)
	}
	title, next := "Deploy needs you: an app is not running", "Publish a corrected version of the app, or fix the cause on the server and run sudo vps-deploy."
	if e.change() == "restore" {
		title, next = "Restore needs you: an app is not running", "Once the cause is fixed on the server, run sudo vps-deploy."
	}
	e.tell(title, strings.Join(says, "\n\n")+"\n\nDeploys go on as usual. "+next+"\n\n"+rest)
	e.crash("down:told")
	for _, d := range e.down {
		if err := e.phase(d.x, journal.Returned); err != nil {
			e.logf("%s: the journal could not record %s: %v", d.x.Service, journal.Returned, err)
		}
	}
	e.down, e.wasDown = nil, true
}

// startOld starts the old version's own container again. One that is gone,
// because Docker's weekly prune removes a container that has been stopped, or
// that does not start, is made again from the release it came from, if that
// names the same image.
func (e *Engine) startOld(x *journal.Safe) error {
	_, found, err := e.W.Stack.Container(x.Container)
	if err != nil {
		return err
	}
	var cause error
	if found {
		if cause = e.W.Data.Resume(x.Container, x.Restart); cause == nil {
			return nil
		}
		e.logf("%s: its container did not start: %s", x.Service, calm(cause.Error()))
	}
	_, dir := e.oldRelease(x)
	if dir == "" {
		if cause != nil {
			return cause
		}
		return fmt.Errorf("its container is gone, and no release that is still here names its image")
	}
	if found {
		if err := e.W.Stack.Remove(x.Container, e.C.StopTimeout); err != nil {
			return fmt.Errorf("%w, and its container could not be removed: %w", cause, err)
		}
	}
	return e.W.Stack.Up(dir, UpOptions{Services: []string{x.Service}, NoDeps: true})
}

// oldRelease finds the release that the version really running came from. It
// is not the live one when a deploy stopped after its switch, and before it
// reached this service. Both are empty when none names its image.
func (e *Engine) oldRelease(x *journal.Safe) (head, dir string) {
	last := e.W.Releases.LastDeployed()
	for _, r := range [][2]string{{e.rec.OldHead, e.rec.OldDir}, {e.rec.BaseHead, e.rec.BaseDir}, {last, e.C.ReleasesDir + "/" + last}} {
		if r[1] == "" || !shaRe.MatchString(r[0]) || e.W.Releases.Field(r[1], "commit") != r[0] {
			continue
		}
		b, err := e.W.Stack.Config(r[1])
		if err != nil {
			continue
		}
		p, err := plan.Parse(b, r[1])
		if err != nil {
			continue
		}
		if s := p.Services[x.Service]; s != nil && s.Image == x.OldImage {
			return r[0], r[1]
		}
	}
	return "", ""
}

// isUp reports whether a container has shown that it runs: by its own
// healthcheck, or, when it has none, by not having stopped for some seconds.
func (e *Engine) isUp(c Container) bool {
	if !c.Running || c.Restarting {
		return false
	}
	if c.Health != "" {
		return c.Health == "healthy"
	}
	return e.W.Host.Now().Sub(c.Started) >= e.C.SteadyFor
}

// waitUp waits for the service's own container to be up. The old version may
// predate /readyz, so nothing more is asked. A container whose healthcheck has
// not answered yet may take as long as a private check.
func (e *Engine) waitUp(svc string) (Container, error) {
	return e.waitUpFor(svc, e.C.ReadyTimeout, e.C.CheckTimeout)
}

// waitUpFor is waitUp with other limits: most for any container, and starting
// for one whose healthcheck has not answered yet.
func (e *Engine) waitUpFor(svc string, most, starting time.Duration) (Container, error) {
	start := e.W.Host.Now()
	for {
		c, found, err := e.W.Stack.ServiceContainer(svc)
		if err == nil && found && e.isUp(c) {
			return c, nil
		}
		limit := most
		if err == nil && c.Running && c.Health == "starting" {
			limit = max(most, starting)
		}
		if e.W.Host.Now().Sub(start) >= limit {
			what := "it was not running"
			if c.Running && !c.Restarting {
				what = "it was not healthy"
			}
			return c, fmt.Errorf("%s within %s", what, limit)
		}
		e.W.Host.Sleep(2 * time.Second)
	}
}

// safeAttention ends the run for a person when a service could not be put
// back. The record stays current, so the next run finishes the way back.
func (e *Engine) safeAttention() error {
	if len(e.stuck) == 0 {
		return nil
	}
	e.tellDown("Another service could not be put back as it was before its update. A second alert names it.")
	msg := calm(strings.Join(e.stuck, "; ")) + "."
	if slices.ContainsFunc(e.rec.SafeNames(), func(svc string) bool {
		return e.rec.Safe[svc].Phase != journal.Returned && e.staysClosed(svc) != ""
	}) {
		msg += " The page of the service stays closed."
	}
	msg += " The next deploy tries again: run sudo vps-deploy."
	e.stuck = nil
	e.tell("Deploy needs attention", msg)
	return stop(ExitAttention, journal.NeedsAttention, "%s", msg)
}

// ---- opening -------------------------------------------------------------

func opening(e *Engine, x *journal.Safe) appdata.Opening {
	return appdata.Opening{At: e.W.Host.Now().UTC(), Image: x.NewImage, ImageID: x.NewImageID, Data: x.NewData, Commit: e.rec.NewHead}
}

// comesUp waits for an opened version to say that it is ready. For a vendor's
// app without a path to ask, Compose has already waited for its health check.
func (e *Engine) comesUp(svc, port string, vendor bool, asks, asksPort string) error {
	switch {
	case !vendor:
		_, err := e.waitReadyAs("", svc, port, appdata.CheckPath)
		return err
	case asks != "":
		return e.waitAnswers(svc, asksPort, asks)
	}
	_, err := e.waitUp(svc)
	return err
}

func (e *Engine) openSafe(svc string) error {
	x := e.rec.Safe[svc]
	if x == nil || x.Phase != journal.Checked {
		return stop(ExitFailed, journal.Failed, "%s was not checked before it was to open; this is a bug", svc)
	}
	// The point of no return, on disk before the new version can be reached.
	if err := e.phase(x, journal.Opening); err != nil {
		// Whether it reached the disk is not known, so neither way is safe to
		// take now. The next run reads the record and takes the one it names.
		e.stuck = append(e.stuck, fmt.Sprintf("the journal could not record that %s was about to open: %v", svc, err))
		e.shut = append(e.shut, svc)
		return e.safeAttention()
	}
	if err := e.crossed(x); err != nil {
		// The new version has not started. Only this run's record says that the
		// data is in its form, so that record stays the current one.
		e.stuck = append(e.stuck, fmt.Sprintf("the server could not write down that the data of %s has been updated: %v", svc, err))
		e.shut = append(e.shut, svc)
		return e.safeAttention()
	}
	if err := e.up(UpOptions{Services: []string{svc}, ForceRecreate: true, NoDeps: true}); err != nil {
		return e.openFailed(x, err)
	}
	if err := e.comesUp(svc, x.Port, x.Vendor, x.Asks, x.AsksPort); err != nil {
		return e.openFailed(x, err)
	}
	return e.opened(x)
}

// crossed writes down, outside this run's record, that the data belongs to
// the new version. It may be repeated.
func (e *Engine) crossed(x *journal.Safe) error {
	led, err := e.Ledgers.Load(x.Service)
	if err != nil {
		return err
	}
	o := opening(e, x)
	// Several updates may open and fail one after the other. The data from
	// before the first of them is the last that is known to have served.
	if led.Pending == nil || led.Snapshot == "" {
		led.Snapshot = x.Snapshot
	}
	// A restore needs to know that the data had this form before the new one.
	if len(led.Opened) == 0 && appdata.Read(map[string]string{appdata.LabelData: x.OldData}).State == appdata.Valid {
		led.Opened = append(led.Opened, appdata.Opening{Image: x.OldImage, ImageID: x.OldImageID, Data: x.OldData})
	}
	led.Pending = &o
	if err := e.Ledgers.Save(led); err != nil {
		return err
	}
	return e.Snapshots.MarkOpened(x.Snapshot)
}

// opened sends people to the new version. Until Caddy has done so the ledger
// says that the opening is unfinished, so a later run opens the page.
func (e *Engine) opened(x *journal.Safe) error {
	if err := e.W.Router.Open(x.Service); err != nil {
		return e.openFailed(x, fmt.Errorf("Caddy could not open it to people: %w", err))
	}
	if x.Point == "" {
		e.logf("%s: the new version is open. The data from before the update is kept in the snapshot %s.", x.Service, x.Snapshot)
	}
	if !e.settle(x.Service, opening(e, x)) {
		return nil // the phase stays at opening, for the next run
	}
	return e.phase(x, journal.Opened)
}

// settle writes down that a version serves. When it cannot, the run goes on and
// ends for a person, with its record still the current one (Run).
func (e *Engine) settle(svc string, o appdata.Opening) bool {
	led, err := e.Ledgers.Load(svc)
	if err == nil {
		led.Settle(o)
		err = e.Ledgers.Save(led)
	}
	if err != nil {
		e.unwritten = append(e.unwritten, fmt.Sprintf("%s (%v)", svc, err))
	}
	return err == nil
}

// recordStays replaces the result of a run that could not write down which
// data an app now has. The next run writes it before anything else can count
// on it.
func (e *Engine) recordStays(s *errStop) *errStop {
	if len(e.unwritten) == 0 {
		return s
	}
	msg := calm("The server could not write down in which form these services keep their data: "+strings.Join(e.unwritten, "; ")) +
		". No service has been closed for this. The next deploy writes it: once the cause is fixed, run sudo vps-deploy."
	if s.outcome != "" {
		msg += "\n\nThe deploy itself ended with: " + calm(s.outcome)
	}
	e.tell("Deploy needs attention", msg)
	return &errStop{code: ExitAttention, state: journal.NeedsAttention, outcome: msg}
}

func (e *Engine) openFailed(x *journal.Safe, cause error) error {
	err := calm(cause.Error())
	kept := x.Snapshot
	if led, lerr := e.Ledgers.Load(x.Service); lerr == nil && led.Snapshot != "" {
		kept = led.Snapshot
	}
	if x.Point != "" {
		lead := fmt.Sprintf("%s has the data from the copy %s, and then did not come up: %s.%s The data from before the restore has not been put back, because %s may have saved something since it started.", x.Service, copyOf(x), err, e.staysClosed(x.Service), x.Service)
		return &upFailed{msg: lead, lead: lead, closed: x.Service}
	}
	tried := "passed its checks and then did not come up"
	if x.Vendor && x.NotRehearsed != "" { // it could not be tried, or did not become ready
		tried = "did not pass a trial on a copy of its data first, and it did not come up"
	}
	lead := fmt.Sprintf("The new version of %s %s: %s.%s The data has not been put back, because the new version may have saved something since it started. The data from when %s last served people is in the snapshot %s, which the server keeps until %s serves again.",
		x.Service, tried, err, e.staysClosed(x.Service), x.Service, kept, x.Service)
	return &upFailed{msg: fmt.Sprintf("%s did not come up after its data was updated: %s", x.Service, err), lead: lead, closed: x.Service}
}

// tell sends an alert, and then changes the page of each service that stays
// closed to the one that says a person is needed.
func (e *Engine) tell(title, body string) {
	sent := e.W.Host.Notify(title, body, "high", "warning")
	e.owed = nil
	for _, svc := range e.shut {
		if to, err := e.routed(svc); err == nil && !to {
			continue
		}
		if err := e.W.Router.Stop(svc, sent); err != nil {
			e.logf("%s: its page still says that the site is being updated: %v", svc, err)
		}
	}
	e.shut = nil
}

// afterFailedOpening ends a run whose updated service did not come up. No
// rule about rollbacks is asked: the data has moved on, and stays.
func (e *Engine) afterFailedOpening(uf *upFailed) error {
	next := fmt.Sprintf("Publish a corrected version of %s, or, once the cause is fixed on the server, run sudo vps-deploy to start this version again.%s", uf.closed, e.holdSentence())
	e.shut = append(e.shut, uf.closed)
	e.tell("Deploy needs you: "+uf.closed+" did not open after its update", uf.lead+"\n\n"+next)
	return stop(ExitLiveNotRolledBack, journal.Failed, "%s. %s", strings.TrimSuffix(uf.msg, "."), next)
}

// finishOpening starts again a service whose data an earlier run updated and
// opened, and which has not been seen to serve since.
func (e *Engine) finishOpening(svc string) error {
	failed := func(err error) error {
		msg := fmt.Sprintf("%s has still not come up after its data was updated: %s.%s Its data stays as the new version left it.", svc, calm(err.Error()), e.staysClosed(svc))
		return &upFailed{msg: msg, lead: msg, closed: svc}
	}
	led, err := e.Ledgers.Load(svc)
	if err != nil {
		return failed(err)
	}
	vendor := led.Pending.Value().State != appdata.Valid
	port, err := e.relayPort(svc)
	if err != nil && !vendor {
		return failed(err)
	}
	// Closed again: Caddy may have restarted since, and forgotten.
	if err := e.closePage(svc); err != nil {
		return failed(err)
	}
	if err := e.up(UpOptions{Services: []string{svc}, ForceRecreate: true, NoDeps: true}); err != nil {
		return failed(err)
	}
	c := e.loadPlan().Service(svc)
	if err := e.comesUp(svc, port, vendor, c.Answers, c.AnswersPort); err != nil {
		return failed(err)
	}
	if err := e.W.Router.Open(svc); err != nil {
		return failed(fmt.Errorf("Caddy could not open it to people: %w", err))
	}
	image := e.newProj.Services[svc].Image
	e.settle(svc, appdata.Opening{At: e.W.Host.Now().UTC(), Image: image, ImageID: e.rec.Images[image], Data: led.Pending.Data, Commit: e.rec.NewHead})
	e.logf("%s: the version that an earlier deploy could not bring up is open.", svc)
	return nil
}

// settleData records, once the stack is up, the data definition each service
// now serves with. A version with no fingerprint that follows one with a
// fingerprint is recorded as unknown, which no earlier version matches.
func (e *Engine) settleData(p *plan.Plan) error {
	if e.W.Data == nil {
		return nil
	}
	demo := e.demo()
	for _, c := range p.Services {
		s := e.newProj.Services[c.Name]
		if demo[c.Name] {
			continue // its reset changes its version and its data without the engine
		}
		// Machine tests Caddy both ways (untestedCaddy), so it has no record.
		if s == nil || c.Name == "caddy" || e.isHeld(c.Name) || c.Strategy == plan.SafeUpdate || c.Finishing || e.keepsNothing(c.Name, s) {
			continue
		}
		led, err := e.Ledgers.Load(c.Name)
		if err != nil {
			e.unwritten = append(e.unwritten, fmt.Sprintf("%s (%v)", c.Name, err))
			continue
		}
		labels, err := e.W.Stack.ImageLabels(s.Image)
		if err != nil {
			e.unwritten = append(e.unwritten, fmt.Sprintf("%s (its image's labels could not be read)", c.Name))
			continue
		}
		v := appdata.Read(labels)
		n := len(led.Opened)
		// One whose data stays as it was adds nothing to a record that is empty.
		if v.State != appdata.Valid && c.SameData && led.Now() == "" ||
			led.Pending == nil && n > 0 && led.Opened[n-1].Holds(v, e.rec.Images[s.Image]) {
			continue
		}
		e.settle(c.Name, appdata.Opening{At: e.W.Host.Now().UTC(), Image: s.Image, ImageID: e.rec.Images[s.Image], Data: v.String(), Commit: e.rec.NewHead})
	}
	return nil
}

// openedSince says why the release at prev may not be started again on the data
// that is here, or returns "". The plan compares two releases, and an earlier
// deploy may have updated an app's data and then stopped, so the last version
// that opened on the data is what counts.
func (e *Engine) openedSince(prev string) string {
	if e.W.Data == nil {
		return ""
	}
	if len(e.unwritten) > 0 {
		return "the server could not write down in which form each app now keeps its data"
	}
	names, err := e.Ledgers.Services()
	if err != nil {
		return "the records of the apps' data could not be read"
	}
	var p *plan.Project
	demo := e.demo()
	for _, svc := range names {
		if demo[svc] {
			continue // a record from before the engine knew of demonstrations
		}
		led, err := e.Ledgers.Load(svc)
		if err != nil {
			return "the data record of " + svc + " could not be read"
		}
		if led.Now() == "" || e.isHeld(svc) {
			continue
		}
		if p == nil {
			b, err := e.W.Stack.Config(prev)
			if err == nil {
				p, err = plan.Parse(b, prev)
			}
			if err != nil {
				return "the previous release's configuration could not be read, so it is not known that its apps can read their data"
			}
		}
		s := p.Services[svc]
		if s == nil {
			continue // going back does not start it
		}
		if now := e.newProj.Services[svc]; !writesTo(s) && now != nil && e.keepsNothing(svc, now) {
			continue
		}
		labels, err := e.W.Stack.ImageLabels(s.Image)
		last := led.Pending
		if last == nil {
			last = &led.Opened[len(led.Opened)-1]
		}
		id := ""
		if last.Image == s.Image {
			id = last.ImageID
		}
		if err != nil || !last.Holds(appdata.Read(labels), id) {
			return fmt.Sprintf("the previous version of %s is not known to read the form in which the last version that opened keeps its data", svc)
		}
	}
	return ""
}

// openServing opens, at the end of a run, each closed service that serves: a
// refusal by Caddy, or a new version with no fingerprint, must not leave a page
// closed for good. One whose update is unfinished stays closed.
func (e *Engine) openServing() {
	if e.W.Data == nil {
		return
	}
	closed, err := e.W.Router.Closed()
	if err != nil {
		if len(e.shut) > 0 {
			e.logf("Caddy could not be asked which services are closed: %v", err)
		}
		return
	}
	for _, svc := range closed {
		if e.serves(svc) {
			if err := e.W.Router.Open(svc); err != nil {
				e.logf("%s is running, and Caddy could not open it to people: %v", svc, err)
				continue
			}
			e.logf("%s is running and answers, so it is open again.", svc)
		} else if slices.Contains(e.shut, svc) {
			// No alert of this run changed its page.
			if err := e.W.Router.Stop(svc, false); err != nil {
				e.logf("%s: its page still says that the site is being updated: %v", svc, err)
			}
		}
	}
	e.shut = nil
}

func (e *Engine) serves(svc string) bool {
	if x := e.rec.Safe[svc]; x != nil {
		switch x.Phase {
		case "", journal.Rehearsing, journal.Rehearsed, journal.Returned, journal.Opened:
		default:
			return false
		}
	}
	if led, err := e.Ledgers.Load(svc); err != nil || led.Pending != nil {
		return false
	}
	c, found, err := e.W.Stack.ServiceContainer(svc)
	if err != nil || !found || !c.Running || !c.Healthy {
		return false
	}
	// Whatever started it has waited already.
	if _, err := e.waitUpFor(svc, 2*e.C.SteadyFor, 0); err != nil {
		return false
	}
	run, found, err := e.W.Data.Running(svc)
	if err != nil || !found {
		return false
	}
	if appdata.Read(run.Labels).State != appdata.Valid {
		return true
	}
	dials, err := e.W.Router.Dials()
	if err != nil {
		return false
	}
	for _, d := range dials {
		if h, port, _ := strings.Cut(d, ":"); h == svc {
			return e.W.Prober.Ready(svc, port, appdata.CheckPath).Status == 200
		}
	}
	return false
}

// ---- after an interruption -----------------------------------------------

// reconcileSafe finishes what an interrupted data update began, in the
// direction its record allows, and removes what it left.
func (e *Engine) reconcileSafe(rec *journal.Record, found *[]string) error {
	if e.W.Data == nil {
		return nil
	}
	names, err := e.W.Data.Privates()
	if err != nil {
		return fmt.Errorf("the private check's containers could not be listed: %w", err)
	}
	for _, n := range names {
		if err := e.W.Stack.Remove(n, e.C.StopTimeout); err != nil {
			return fmt.Errorf("%s could not be removed: %w", n, err)
		}
	}
	if rec != nil {
		var errs []error // one service's trouble does not keep another closed
		for _, svc := range rec.SafeNames() {
			x := rec.Safe[svc]
			switch x.Phase {
			case "", journal.Rehearsing, journal.Rehearsed, journal.Returned, journal.Opened:
				continue
			case journal.Opening:
				// People may have used the new version. Going on is the only way.
				led, err := e.Ledgers.Load(svc)
				if err != nil {
					errs = append(errs, err)
					continue
				}
				if n := len(led.Opened); led.Pending == nil && n > 0 && led.Opened[n-1].Data == x.NewData && led.Opened[n-1].Commit == rec.NewHead {
					// Only the record of it is missing.
					if err := e.W.Router.Open(svc); err != nil {
						errs = append(errs, fmt.Errorf("Caddy could not open %s to people: %w", svc, err))
						continue
					}
				} else if err := e.crossed(x); err != nil {
					e.shut = append(e.shut, svc)
					errs = append(errs, err)
					continue
				}
				if err := e.freshStart(x); err != nil {
					errs = append(errs, err)
					continue
				}
				*found = append(*found, fmt.Sprintf("%s had begun to open after its %s, so its data stays as it is", svc, e.change()))
			default:
				if err := e.returnOne(x); err != nil {
					errs = append(errs, fmt.Errorf("%s could not be put back as it was before the %s: %w", svc, e.change(), err))
				} else if down := slices.Contains(e.notUp, svc); x.Replaced && down {
					*found = append(*found, fmt.Sprintf("%s has the data that restore.sh has put in place, and %s did not come up", svc, e.formerly(x, "its previous version", "it")))
				} else if x.Replaced {
					*found = append(*found, fmt.Sprintf("%s has the data that restore.sh has put in place", svc))
				} else if down {
					*found = append(*found, fmt.Sprintf("the data of %s is as it was before its %s, and %s did not come up", svc, e.change(), e.formerly(x, "its previous version", "it")))
				} else {
					*found = append(*found, fmt.Sprintf("%s was put back as it was before its %s", svc, e.change()))
				}
			}
		}
		if len(errs) > 0 {
			return joined(errs)
		}
	}
	return e.Snapshots.Sweep()
}

// freshStart removes the container that a restore had stopped and not yet made
// again. The restore changes no version, so Compose would only start it, and it
// would keep the restart policy it was stopped with and stay down at a reboot.
func (e *Engine) freshStart(x *journal.Safe) error {
	if x.Point == "" || x.Restart == "no" {
		return nil
	}
	run, found, err := e.W.Data.Running(x.Service)
	if err != nil {
		return fmt.Errorf("the container of %s could not be read: %w", x.Service, err)
	}
	if !found || run.Restart != "no" {
		return nil
	}
	if err := e.W.Stack.Remove(run.Container, e.C.StopTimeout); err != nil {
		return fmt.Errorf("the stopped container of %s could not be removed: %w", x.Service, err)
	}
	return nil
}

// joined makes one reason of several.
func joined(errs []error) error {
	var says []string
	for _, err := range errs {
		says = append(says, err.Error())
	}
	return errors.New(strings.Join(says, "; "))
}

// reopenServing opens a service whose update had opened and failed, when its
// container has since come up by itself.
func (e *Engine) reopenServing() {
	if e.W.Data == nil {
		return
	}
	for _, svc := range e.Ledgers.Pending() {
		led, err := e.Ledgers.Load(svc)
		if err != nil || led.Pending == nil {
			continue
		}
		run, found, err := e.W.Data.Running(svc)
		if err != nil || !found || !run.Running || run.ImageID != led.Pending.ImageID {
			continue
		}
		dials, err := e.W.Router.Dials()
		if err != nil {
			continue
		}
		for _, d := range dials {
			h, port, _ := strings.Cut(d, ":")
			if h != svc || e.W.Prober.Ready(svc, port, appdata.CheckPath).Status != 200 {
				continue
			}
			if err := e.W.Router.Open(svc); err != nil {
				e.logf("%s is running, and Caddy could not open it to people: %v", svc, err)
				break
			}
			led.Settle(*led.Pending)
			if err := e.Ledgers.Save(led); err != nil {
				e.logf("%s: its data record could not be written: %v", svc, err)
			}
			e.logf("%s has come up since its update, so it is open again.", svc)
			break
		}
	}
}

// ExpireSnapshots deletes the snapshots that have had their time, except
// one that an unfinished deploy may still put back.
func (e *Engine) ExpireSnapshots() {
	if e.Snapshots == nil {
		return
	}
	// What an interrupted run left is never used again, and this run holds the
	// deploy lock.
	if err := e.Snapshots.Sweep(); err != nil {
		e.logf("the copies an interrupted deploy left could not all be removed: %v", err)
	}
	if err := e.W.Data.ExpireOutput(e.C.SnapshotAge); err != nil {
		e.logf("the kept output of old checks could not all be removed: %v", err)
	}
	spare := map[string]bool{}
	cur, err := e.J.Current()
	if err != nil {
		e.logf("no snapshot was removed, because the deploy journal cannot be read: %v", err)
		return
	}
	if cur != nil {
		for _, x := range cur.Safe {
			switch x.Phase {
			case journal.Placing, journal.Checking, journal.Checked, journal.Restoring, journal.Restored:
				spare[x.Snapshot] = true
			}
		}
	}
	// An alert has promised the one from before an opening that is unfinished.
	names, err := e.Ledgers.Services()
	for _, svc := range names {
		led, lerr := e.Ledgers.Load(svc)
		if lerr != nil {
			err = lerr
		} else if led.Pending != nil {
			spare[led.Snapshot] = true
		}
	}
	if err != nil {
		e.logf("no snapshot was removed, because the records of the apps' data cannot be read: %v", err)
		return
	}
	if e.W.Backups != nil {
		if err := e.W.Backups.Expire(24 * time.Hour); err != nil {
			e.logf("the files that a restore had read from a backup could not be removed: %v", err)
		}
	}
	gone, err := e.Snapshots.Expire(e.C.SnapshotAge, e.C.SnapshotKeep, spare)
	if err != nil {
		e.logf("the old snapshots could not all be removed: %v", err)
	}
	for _, id := range gone {
		e.logf("removed the snapshot %s, which had been kept for its time.", id)
	}
}
