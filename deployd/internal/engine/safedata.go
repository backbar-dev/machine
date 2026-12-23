package engine

import (
	"errors"
	"fmt"
	"strings"
	"time"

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
	for i := range p.Services {
		c := &p.Services[i]
		s := e.newProj.Services[c.Name]
		if s == nil || c.Strategy == plan.Remove {
			continue
		}
		if err := e.classify(p, c, s, hooks[c.Name]); err != nil {
			return err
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
		c.DataBlock = ""
		return nil
	}
	var before *plan.Service
	if e.oldProj != nil {
		before = e.oldProj.Services[c.Name]
	}
	if !shared && !writesTo(s) && (before == nil || !writesTo(before)) && (!found || !writable(run.Mounts)) {
		c.ShareData(s, p.FirstSwitch, hook)
		return nil
	}
	led, err := e.Ledgers.Load(c.Name)
	if err != nil {
		return e.holdUpdate("Deploy refused: the data record of "+c.Name+" cannot be read", err.Error())
	}
	// Going back is judged by the two releases' images, not by what runs: a
	// run that finishes an interrupted deploy may find the new version
	// already running.
	if c.DataBlock != "" && c.Image != nil && c.Image.From != "" {
		if fl, err := e.W.Stack.ImageLabels(c.Image.From); err == nil && to.Same(appdata.Read(fl)) {
			e.shareData(p, c, s, before, hook, shared)
		}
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
			case c.DataBlock != "":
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
	if led.AttemptCommit == e.rec.NewHead && led.Attempts >= 2 {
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
		// The brief restart it always has, and a safe way back.
		c.Data, c.SameData, c.DataBlock = plan.DataSame, true, ""
		return
	}
	c.ShareData(s, p.FirstSwitch, hook)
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
	e.logf("%s: the update cannot be tried on a copy of its data first, because %s.", c.Name, why)
}

// ownCheck finds how an image with no fingerprint says that it is ready. A
// version that cannot say so cannot be tried.
func (e *Engine) ownCheck(c *plan.ServiceChange, s *plan.Service, x *journal.Safe) (why string, err error) {
	x.Vendor = true
	if c.Answers != "" {
		x.Asks, x.AsksPort = c.Answers, c.AnswersPort
		return "", nil
	}
	has := s.HealthCheck
	if !has && !s.HealthOff {
		if has, err = e.W.Data.HasHealthCheck(s.Image); err != nil {
			return "", err
		}
	}
	if !has {
		return "it has no health check, so nothing would say whether the new version works", nil
	}
	return "", nil
}

// untestedCaddy says why a Caddy update is not one that Machine has tested
// (docker/tests/test-image-updates.sh), or returns "". That test covers the
// service as Machine ships it, from one release's image to another's.
func (e *Engine) untestedCaddy(s *plan.Service, run Running) string {
	base := func(dir string) *plan.Service {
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
		return p.Services["caddy"]
	}
	now := base(e.rec.Release)
	if now == nil {
		return "this release has no Caddy service from Machine to compare it with"
	}
	if s.Image != now.Image {
		return "its image is not the one that this Machine release has tested"
	}
	if s.User != now.User || strings.Join(s.Entrypoint, "\x00") != strings.Join(now.Entrypoint, "\x00") ||
		strings.Join(s.Command, "\x00") != strings.Join(now.Command, "\x00") || strings.Join(kept(s), "\n") != strings.Join(kept(now), "\n") {
		return "this server changes the Caddy service that Machine has tested"
	}
	for _, dir := range []string{e.rec.OldDir, e.rec.BaseDir} {
		if was := base(dir); was != nil && was.Image == run.Image {
			return ""
		}
	}
	return "the running Caddy is not one that Machine shipped to this server"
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

func writesTo(s *plan.Service) bool {
	for _, m := range s.Mounts {
		if m.Type != "tmpfs" && !m.ReadOnly {
			return true
		}
	}
	return false
}

// unsupported says why a service's data cannot be copied, put back and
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
	if err != nil {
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
			if n == c.Name || e.oneShot(n, o) {
				continue
			}
			for _, m := range o.Mounts {
				if m.Type == "volume" && seen[proj.Volumes[m.Source]] {
					return n + " uses the same volume"
				}
			}
			if n != "caddy" && keepsData(o) && sharesPrivateNetwork(s, o) {
				return "it works with " + n + ", which keeps data of its own"
			}
		}
	}
	for v := range seen {
		users, err := e.W.Data.Users(v)
		if err != nil {
			return "the containers that use its volume could not be listed"
		}
		for _, u := range users {
			if u.Name != run.Container && !e.oneShot(u.Service, e.newProj.Services[u.Service]) {
				return u.Name + " uses the same volume"
			}
		}
	}
	if x != nil {
		x.Port, x.Volumes = port, vols
	}
	return ""
}

func keepsData(s *plan.Service) bool {
	for _, m := range s.Mounts {
		if m.Type == "volume" && !m.ReadOnly {
			return true
		}
	}
	return false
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

// holdUpdate stops the run before anything has changed: it holds the commit,
// sends the one alert and exits 3. No refusal here is ever only in the log.
func (e *Engine) holdUpdate(title, why string) error {
	r := e.rec
	next := fmt.Sprintf("Automatic deploys skip %s until a new commit reaches the branch. To try the same release again, run sudo vps-deploy.", short(r.NewHead))
	if r.Action == "rollback" || r.Converge {
		next = ""
	} else if err := e.W.Releases.Hold(r.NewHead); err != nil {
		next = fmt.Sprintf("The hold on %s could not be recorded, so automatic deploys may try it again.", short(r.NewHead))
	} else {
		r.HoldDone = true
	}
	msg := fmt.Sprintf("The server has not deployed %s, because %s. The running version and its data have not changed.", short(r.NewHead), strings.TrimSuffix(why, "."))
	e.tell(title, strings.TrimSpace(msg+"\n\n"+next))
	return stop(ExitHeld, journal.Skipped, "%s", strings.TrimSpace(msg+" "+next))
}

// acceptance refuses an acceptance that names another release.
func (e *Engine) acceptance() error {
	if e.acceptData == "" || e.acceptData == e.rec.NewHead {
		return nil
	}
	return stop(ExitFailed, journal.Failed, "--accept-data-changes names %s, and this deploy is of %s. A person accepts the changes of one release only. Nothing has changed.", e.acceptData, e.rec.NewHead)
}

// ---- the rehearsal -------------------------------------------------------

// The room an update needs beyond its data's own size: the snapshot, the
// same again for what a migration writes, and this reserve.
const dataReserve = 1 << 30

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

func (e *Engine) roomFor(x *journal.Safe) (size int64, free uint64, err error) {
	if size, _, err = snapshot.Size(volumes(x)); err != nil {
		return 0, 0, fmt.Errorf("the size of %s's data could not be read: %w", x.Service, err)
	}
	if free, _, err = e.W.Host.Disk(e.Snapshots.Root); err != nil {
		return 0, 0, fmt.Errorf("the free space could not be read: %w", err)
	}
	return size, free, nil
}

func (e *Engine) noRoom(x *journal.Safe, size int64, free uint64) error {
	return e.holdUpdate("Deploy stopped: no room to update "+x.Service+" safely",
		fmt.Sprintf("the update changes the data of %s, and there is no room to keep a copy of the data first. The update needs %d MB free, and the server has %d MB", x.Service, (2*size+dataReserve)>>20, free>>20))
}

func (e *Engine) phase(x *journal.Safe, ph journal.Phase) error {
	x.Phase = ph
	e.rec.History = append(e.rec.History, journal.Step{At: e.J.Now(), Name: "data-update", Note: x.Service + " " + string(ph)})
	return e.save("safe:" + x.Service + ":" + string(ph))
}

func (e *Engine) rehearse(svc string) error {
	x := e.rec.Safe[svc]
	size, free, err := e.roomFor(x)
	if err != nil {
		return e.holdUpdate("Deploy stopped: "+svc+" was not updated", err.Error())
	}
	if free < uint64(2*size+dataReserve) {
		return e.noRoom(x, size, free)
	}
	need, avail, err := e.headroom(svc)
	switch {
	case free < uint64(3*size+dataReserve):
		x.NotRehearsed = "there is not enough free space for a second copy of its data"
	case err != nil:
		x.NotRehearsed = "the free memory could not be read"
	case avail < need+e.C.MemoryReserve:
		x.NotRehearsed = "there is not enough free memory to run both versions at once"
	}
	if x.NotRehearsed != "" && x.Vendor {
		return e.untried(x, x.NotRehearsed)
	}
	if x.NotRehearsed != "" {
		e.logf("%s: the new version is not tried on a copy first, because %s. An ordinary start was not tried either. The private check on the live data still runs, after the snapshot.", svc, x.NotRehearsed)
		return e.save("safe:" + svc + ":not-rehearsed")
	}
	led, err := e.Ledgers.Load(svc)
	if err != nil {
		return e.holdUpdate("Deploy stopped: "+svc+" was not updated", err.Error())
	}
	if led.AttemptCommit != e.rec.NewHead {
		led.Attempts, led.AttemptCommit = 0, e.rec.NewHead
	}
	led.Attempts++
	if err := e.Ledgers.Save(led); err != nil {
		return e.holdUpdate("Deploy stopped: "+svc+" was not updated", err.Error())
	}
	if err := e.phase(x, journal.Rehearsing); err != nil {
		return err
	}
	e.logf("%s: trying the new version on a copy of its data. The running version keeps serving.", svc)
	why := e.rehearseOn(x)
	var silent *notReady
	if x.Vendor && errors.As(why, &silent) {
		// It may only need the network, which the copy does not have.
		e.forgetAttempt(svc)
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
	if e.rec.Action == "auto" {
		return e.holdUpdate("Deploy needs you: the update of "+x.Service+" waits for you",
			fmt.Sprintf("the server could not try the new version of %s first: %s. If you know why, and still want the update, run sudo vps-deploy: it closes %s, takes a snapshot of its data and starts the new version", x.Service, strings.TrimSuffix(why, "."), x.Service))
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
	if err := e.judge(x, found); err != nil || x.Vendor {
		return err // a vendor's app has only the one way to start
	}
	if err := e.private(x, on, false); err != nil {
		return fmt.Errorf("the new version of %s passed its check on a copy of the data, and then did not start as usual on that copy: %w", x.Service, err)
	}
	return nil
}

// judge refuses changes to existing data that the image does not declare and
// no person has accepted.
func (e *Engine) judge(x *journal.Safe, found appdata.Comparison) error {
	for _, t := range found.Changes {
		if len(t.LostColumns) > 0 {
			e.logf("%s: the update drops from %s these columns, which hold values: %s.", x.Service, t.Table, strings.Join(t.LostColumns, ", "))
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
	if e.acceptData == e.rec.NewHead {
		e.logf("%s: a person has accepted these changes for %s.", x.Service, short(e.rec.NewHead))
		return nil
	}
	declares := ", and no migration in this update declares that"
	if x.Vendor {
		declares = ""
	}
	return fmt.Errorf("the update of %s would %s%s. If the change is intended, accept it with: sudo vps-deploy --accept-data-changes=%s", x.Service, appdata.DescribeAll(left), declares, e.rec.NewHead)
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
	run := PrivateRun{Dir: e.rec.Release, Service: x.Service, Name: name, Deploy: e.rec.ID, Health: x.Vendor && x.Asks == "", Replace: on}
	if check {
		run.Env = map[string]string{appdata.CheckEnv: "1"}
	}
	err := d.StartPrivate(run)
	if err != nil {
		err = fmt.Errorf("it did not start: %w", err)
	} else if err = e.waitPrivate(x, name); err != nil {
		d.PrivateTail(name)
	}
	if rerr := e.W.Stack.Remove(name, e.C.StopTimeout); rerr != nil && err == nil {
		err = fmt.Errorf("it could not be stopped: %w", rerr)
	}
	return err
}

func (e *Engine) waitPrivate(x *journal.Safe, name string) error {
	deadline := e.W.Host.Now().Add(e.C.CheckTimeout)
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
			return fmt.Errorf("it was not ready within %s (last answer: %s)", e.C.CheckTimeout, describe(last))
		}
		e.W.Host.Sleep(2 * time.Second)
	}
}

// ---- the pause -----------------------------------------------------------

func (e *Engine) prepareSafe(p *plan.Plan) error {
	for _, c := range p.Waiting() {
		if p.FirstSwitch || e.isHeld(c.Name) {
			continue
		}
		if err := e.snapshotFirst(c.Name); err != nil {
			return e.holdUpdate("Deploy stopped: "+c.Name+" was not updated", err.Error())
		}
	}
	for _, svc := range e.rec.SafeNames() {
		if err := e.prepareOne(e.rec.Safe[svc]); err != nil {
			e.returnSafe()
			if aerr := e.safeAttention(); aerr != nil {
				return aerr
			}
			e.forgetAttempt(svc)
			return e.holdUpdate("Deploy stopped: "+svc+" was not updated", err.Error())
		}
	}
	return nil
}

// snapshotFirst keeps a copy of a running service's data before a person's
// deploy updates it without a trial. Where the data cannot be copied from a
// running service, it says so and goes on: the person has decided.
func (e *Engine) snapshotFirst(svc string) error {
	run, found, err := e.W.Data.Running(svc)
	if err != nil {
		return fmt.Errorf("the running container of %s could not be read: %w", svc, err)
	}
	skip := func(why string) error {
		e.logf("%s: no snapshot was taken before this update, because %s. The last backup is the way back.", svc, why)
		return nil
	}
	if !found {
		return skip("it is not running")
	}
	if !e.gateway(svc) && svc != "caddy" {
		if _, err := e.relayPort(svc); err != nil {
			// A database server's files are whole only while it is stopped.
			return skip("Caddy does not route to it, and the files of a database server cannot be copied while it runs")
		}
	}
	points, err := e.W.Data.MountPoints()
	if err != nil {
		return fmt.Errorf("the server's mount points could not be read: %w", err)
	}
	x := &journal.Safe{Service: svc}
	seen := map[string]bool{}
	for _, m := range run.Mounts {
		if m.ReadOnly || m.Type == "tmpfs" || seen[m.Name] && m.Type == "volume" {
			continue
		}
		if m.Type != "volume" || !m.Plain {
			return skip("it writes to " + m.Target + ", which is not an ordinary Docker volume")
		}
		if why := e.Snapshots.Usable(snapshot.Volume{Name: m.Name, Path: m.Source}, points); why != "" {
			return skip("its volume " + m.Name + " cannot be kept: " + why)
		}
		seen[m.Name] = true
		x.Volumes = append(x.Volumes, journal.Volume{Name: m.Name, Path: m.Source})
	}
	if len(x.Volumes) == 0 {
		return skip("it keeps nothing in a volume")
	}
	size, free, err := e.roomFor(x)
	if err != nil {
		return err
	}
	if free < uint64(size+dataReserve) {
		return fmt.Errorf("there is no room to keep a copy of the data of %s first. The copy needs %d MB free, and the server has %d MB", svc, (size+dataReserve)>>20, free>>20)
	}
	x.OldImage = run.Image
	from, _ := e.oldRelease(x)
	m, err := e.Snapshots.TakeLive(snapshot.Meta{Service: svc, Deploy: e.rec.ID, Reason: "before-update",
		Image: run.Image, ImageID: run.ImageID, Data: appdata.Read(run.Labels).String(), Commit: from, Volumes: volumes(x)})
	if err != nil {
		return fmt.Errorf("the data of %s could not be copied before the update: %w", svc, err)
	}
	e.logf("%s: %d files (%d MB) are kept in the snapshot %s.", svc, m.Files, m.Bytes>>20, m.ID)
	return nil
}

// gateway reports whether a service of the new release is a sign-in gateway.
func (e *Engine) gateway(svc string) bool {
	s := e.newProj.Services[svc]
	if s == nil {
		return false
	}
	labels, _ := e.W.Stack.ImageLabels(s.Image)
	return labels[gatewayLabel] != "" || s.Shared() && svc != "caddy"
}

func (e *Engine) prepareOne(x *journal.Safe) error {
	d := e.W.Data
	size, free, err := e.roomFor(x)
	if err != nil {
		return err
	}
	if free < uint64(2*size+dataReserve) {
		return fmt.Errorf("there is no longer room to keep a copy of the data of %s first. The update needs %d MB free, and the server has %d MB", x.Service, (2*size+dataReserve)>>20, free>>20)
	}
	if e.backupLock == nil {
		release, err := d.BackupLock(10 * time.Minute)
		if err != nil {
			return fmt.Errorf("a backup is running, and it must not read the data of %s while the update changes it: %w", x.Service, err)
		}
		e.backupLock = release
	}
	if err := e.phase(x, journal.Closing); err != nil {
		return err
	}
	if err := e.W.Router.Close(x.Service); err != nil {
		return fmt.Errorf("Caddy could not close %s for the update: %w", x.Service, err)
	}
	if err := e.phase(x, journal.Stopping); err != nil {
		return err
	}
	if err := d.Halt(x.Container, e.C.StopTimeout); err != nil {
		return fmt.Errorf("the running version of %s could not be stopped: %w", x.Service, err)
	}
	if err := e.unused(x); err != nil {
		return err
	}
	if err := e.phase(x, journal.Snapshotting); err != nil {
		return err
	}
	from, _ := e.oldRelease(x)
	m, err := e.Snapshots.Take(snapshot.Meta{Service: x.Service, Deploy: e.rec.ID, Reason: "before-update",
		Image: x.OldImage, ImageID: x.OldImageID, Data: x.OldData, Commit: from, Volumes: volumes(x)})
	if err != nil {
		return fmt.Errorf("the data of %s could not be copied before the update: %w", x.Service, err)
	}
	x.Snapshot = m.ID
	e.logf("%s: %d files (%d MB) are kept in the snapshot %s.", x.Service, m.Files, m.Bytes>>20, m.ID)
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
	if x.NotRehearsed != "" {
		found, err := e.Snapshots.Changes(x.Snapshot)
		if err != nil {
			return fmt.Errorf("the data of %s could not be compared before and after the update: %w", x.Service, err)
		}
		if err := e.judge(x, found); err != nil {
			return err
		}
	}
	return e.phase(x, journal.Checked)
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
				return fmt.Errorf("%s is still running and uses the volume %s", u.Name, v.Name)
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
			e.stuck = append(e.stuck, fmt.Sprintf("%s could not be put back as it was before the update: %v", svc, err))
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
	case journal.Checking, journal.Checked, journal.Restoring:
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
		if err := e.startOld(x); err != nil {
			return fmt.Errorf("its previous version could not be started again: %w", err)
		}
		if _, err := e.waitUp(x.Service); err != nil {
			return fmt.Errorf("its previous version was started again and did not come up: %w", err)
		}
		if err := e.W.Router.Open(x.Service); err != nil {
			return fmt.Errorf("its previous version is running, and Caddy could not open it to people again: %w", err)
		}
		e.logf("%s: the previous version is serving again, with its data as it was.", x.Service)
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
		e.logf("%s: the update's leftover files could not be removed: %v", x.Service, err)
	}
	return nil
}

// startOld starts the old version's own container again. Docker's weekly
// prune removes a container that has been stopped, so one that is gone is
// made again from the release it came from, if that names the same image.
func (e *Engine) startOld(x *journal.Safe) error {
	if _, found, err := e.W.Stack.Container(x.Container); err != nil || found {
		if err != nil {
			return err
		}
		return e.W.Data.Resume(x.Container, x.Restart)
	}
	_, dir := e.oldRelease(x)
	if dir == "" {
		return fmt.Errorf("its container is gone, and no release that is still here names its image")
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

// waitUp waits for the service's own container to run and not report itself
// unhealthy. The old version may predate /readyz, so nothing more is asked.
func (e *Engine) waitUp(svc string) (Container, error) {
	deadline := e.W.Host.Now().Add(e.C.ReadyTimeout)
	for {
		c, found, err := e.W.Stack.ServiceContainer(svc)
		if err == nil && found && c.Running && c.Healthy {
			return c, nil
		}
		if !e.W.Host.Now().Before(deadline) {
			return c, fmt.Errorf("it was not running within %s", e.C.ReadyTimeout)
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
	msg := strings.Join(e.stuck, "; ") + ". The page of the service stays closed. The next deploy tries again: run sudo vps-deploy."
	e.stuck = nil
	e.tell("Deploy needs attention", msg)
	return stop(ExitAttention, journal.NeedsAttention, "%s", msg)
}

// ---- opening -------------------------------------------------------------

func opening(e *Engine, x *journal.Safe) appdata.Opening {
	return appdata.Opening{At: e.W.Host.Now().UTC(), Image: x.NewImage, ImageID: x.NewImageID, Data: x.NewData, Commit: e.rec.NewHead}
}

// serves waits for an opened version to say that it is ready. For a vendor's
// app without a path to ask, Compose has already waited for its health check.
func (e *Engine) serves(svc, port string, vendor bool, asks, asksPort string) error {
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
		return e.openFailed(x, err)
	}
	if err := e.up(UpOptions{Services: []string{svc}, ForceRecreate: true, NoDeps: true}); err != nil {
		return e.openFailed(x, err)
	}
	if err := e.serves(svc, x.Port, x.Vendor, x.Asks, x.AsksPort); err != nil {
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
	led.Pending, led.Snapshot = &o, x.Snapshot
	if err := e.Ledgers.Save(led); err != nil {
		return err
	}
	return e.Snapshots.MarkOpened(x.Snapshot)
}

func (e *Engine) opened(x *journal.Safe) error {
	led, err := e.Ledgers.Load(x.Service)
	if err != nil {
		return e.openFailed(x, err)
	}
	led.Settle(opening(e, x))
	if err := e.Ledgers.Save(led); err != nil {
		return e.openFailed(x, err)
	}
	if err := e.W.Router.Open(x.Service); err != nil {
		return e.openFailed(x, fmt.Errorf("Caddy could not open it to people: %w", err))
	}
	e.logf("%s: the new version is open. The data from before the update is kept in the snapshot %s.", x.Service, x.Snapshot)
	return e.phase(x, journal.Opened)
}

func (e *Engine) openFailed(x *journal.Safe, err error) error {
	lead := fmt.Sprintf("The new version of %s passed its checks and then did not come up: %v. The page of %s stays closed. The data has not been put back, because the new version may have saved something since it started. The data from before the update is kept in the snapshot %s until %s.",
		x.Service, err, x.Service, x.Snapshot, e.W.Host.Now().Add(e.C.SnapshotAge).Format("2 January 2006"))
	return &upFailed{msg: fmt.Sprintf("%s did not come up after its data was updated: %v", x.Service, err), lead: lead, closed: x.Service}
}

// tell sends an alert, and then changes the page of each service that stays
// closed to the one that says a person is needed.
func (e *Engine) tell(title, body string) {
	sent := e.W.Host.Notify(title, body, "high", "warning")
	for _, svc := range e.shut {
		if err := e.W.Router.Stop(svc, sent); err != nil {
			e.logf("%s: its page still says that the site is being updated: %v", svc, err)
		}
	}
	e.shut = nil
}

// afterFailedOpening ends a run whose updated service did not come up. No
// rule about rollbacks is asked: the data has moved on, and stays.
func (e *Engine) afterFailedOpening(uf *upFailed) error {
	hold := fmt.Sprintf(" Automatic deploys skip %s until a new commit reaches the branch.", short(e.rec.NewHead))
	if err := e.W.Releases.Hold(e.rec.NewHead); err != nil {
		hold = fmt.Sprintf(" The hold on %s could not be recorded.", short(e.rec.NewHead))
	}
	next := fmt.Sprintf("Publish a corrected version of %s, or, once the cause is fixed on the server, run sudo vps-deploy to start this version again.%s", uf.closed, hold)
	e.shut = append(e.shut, uf.closed)
	e.tell("Deploy needs you: "+uf.closed+" did not open after its update", uf.lead+"\n\n"+next)
	return stop(ExitLiveNotRolledBack, journal.Failed, "%s. %s", strings.TrimSuffix(uf.msg, "."), next)
}

// finishOpening starts again a service whose data an earlier run updated and
// opened, and which has not been seen to serve since.
func (e *Engine) finishOpening(svc string) error {
	failed := func(err error) error {
		msg := fmt.Sprintf("%s has still not come up after its data was updated: %v. The page of %s stays closed, and its data stays as the new version left it.", svc, err, svc)
		return &upFailed{msg: msg, lead: msg, closed: svc}
	}
	led, err := e.Ledgers.Load(svc)
	if err != nil {
		return failed(err)
	}
	port, err := e.relayPort(svc)
	if err != nil {
		return failed(err)
	}
	// Closed again: Caddy may have restarted since, and forgotten.
	if err := e.W.Router.Close(svc); err != nil {
		return failed(err)
	}
	if err := e.up(UpOptions{Services: []string{svc}, ForceRecreate: true, NoDeps: true}); err != nil {
		return failed(err)
	}
	c := e.loadPlan().Service(svc)
	if err := e.serves(svc, port, led.Pending.Value().State != appdata.Valid, c.Answers, c.AnswersPort); err != nil {
		return failed(err)
	}
	image := e.newProj.Services[svc].Image
	led.Settle(appdata.Opening{At: e.W.Host.Now().UTC(), Image: image, ImageID: e.rec.Images[image], Data: led.Pending.Data, Commit: e.rec.NewHead})
	if err := e.Ledgers.Save(led); err != nil {
		return failed(err)
	}
	if err := e.W.Router.Open(svc); err != nil {
		return failed(fmt.Errorf("Caddy could not open it to people: %w", err))
	}
	e.logf("%s: the version that an earlier deploy could not bring up is open.", svc)
	return nil
}

// settleData records, once the stack is up, the data definition each labelled
// service now serves with.
func (e *Engine) settleData(p *plan.Plan) error {
	if e.W.Data == nil {
		return nil
	}
	for _, c := range p.Services {
		s := e.newProj.Services[c.Name]
		if s == nil || e.isHeld(c.Name) || c.Strategy == plan.SafeUpdate || c.Finishing {
			continue
		}
		labels, err := e.W.Stack.ImageLabels(s.Image)
		if err != nil {
			continue
		}
		v := appdata.Read(labels)
		if v.State != appdata.Valid && !writesTo(s) {
			continue
		}
		led, err := e.Ledgers.Load(c.Name)
		if err != nil {
			e.logf("%v", err)
			continue
		}
		if n := len(led.Opened); led.Pending == nil && n > 0 && led.Opened[n-1].Data == v.String() && (v.State == appdata.Valid || led.Opened[n-1].ImageID == e.rec.Images[s.Image]) {
			continue
		}
		led.Settle(appdata.Opening{At: e.W.Host.Now().UTC(), Image: s.Image, ImageID: e.rec.Images[s.Image], Data: v.String(), Commit: e.rec.NewHead})
		if err := e.Ledgers.Save(led); err != nil {
			e.logf("%s: its data record could not be written: %v", c.Name, err)
			continue
		}
	}
	return nil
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
		for _, svc := range rec.SafeNames() {
			x := rec.Safe[svc]
			switch x.Phase {
			case "", journal.Rehearsing, journal.Rehearsed, journal.Returned, journal.Opened:
				continue
			case journal.Opening:
				// People may have used the new version. Going on is the only way.
				led, err := e.Ledgers.Load(svc)
				if err != nil {
					return err
				}
				if n := len(led.Opened); led.Pending == nil && n > 0 && led.Opened[n-1].Data == x.NewData && led.Opened[n-1].Commit == rec.NewHead {
					// Only the record of it is missing.
					if err := e.W.Router.Open(svc); err != nil {
						return fmt.Errorf("Caddy could not open %s to people: %w", svc, err)
					}
				} else if err := e.crossed(x); err != nil {
					e.shut = append(e.shut, svc)
					return err
				}
				*found = append(*found, fmt.Sprintf("%s had begun to open with its data updated, so its data stays as it is", svc))
			default:
				if err := e.returnOne(x); err != nil {
					return fmt.Errorf("%s could not be put back as it was before the update: %w", svc, err)
				}
				*found = append(*found, fmt.Sprintf("%s was put back as it was before its update", svc))
			}
		}
	}
	return e.Snapshots.Sweep()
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
			led.Settle(*led.Pending)
			if err := e.Ledgers.Save(led); err != nil {
				break
			}
			if err := e.W.Router.Open(svc); err != nil {
				e.logf("%s is running, and Caddy could not open it to people: %v", svc, err)
				break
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
	spare := map[string]bool{}
	cur, err := e.J.Current()
	if err != nil {
		e.logf("no snapshot was removed, because the deploy journal cannot be read: %v", err)
		return
	}
	if cur != nil {
		for _, x := range cur.Safe {
			switch x.Phase {
			case journal.Checking, journal.Checked, journal.Restoring:
				spare[x.Snapshot] = true
			}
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
