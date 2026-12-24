package engine

import (
	"errors"
	"fmt"
	"slices"
	"strings"
	"time"

	"github.com/backbar-dev/machine/deployd/internal/appdata"
	"github.com/backbar-dev/machine/deployd/internal/journal"
	"github.com/backbar-dev/machine/deployd/internal/plan"
	"github.com/backbar-dev/machine/deployd/internal/snapshot"
)

// A restore (docs/deploy-engine.md, "Restoring an app's data") puts older data
// in place of an app's present data, with the version that is live now. It is an
// update of the app's data in every other way: the page closes, the app stops,
// the present data is kept in a snapshot, and a failure before the app opens
// again puts that snapshot back.

// change is what the run does to an app's data, in the words of its messages.
func (e *Engine) change() string {
	if e.rec != nil && e.rec.Action == "restore" {
		return "restore"
	}
	return "update"
}

// runName is what a person calls the run.
func (e *Engine) runName() string {
	if e.change() == "restore" {
		return "restore"
	}
	return "deploy"
}

// point is one copy that a restore can put in place.
type point struct {
	id                   string
	backup               string // the backup's service, or empty for a snapshot
	taken                time.Time
	image, imageID, data string
	bytes                int64
	before               bool   // it holds the data that a restore replaced
	present              bool   // the version that is live now had saved it
	refused              string // why it cannot be restored
}

// copyOf names the copy that a restore of x puts in place.
func copyOf(x *journal.Safe) string { return (&point{id: x.Point}).short() }

func (p *point) kind() string {
	if p.backup != "" {
		return "backup"
	}
	return "snapshot"
}

// name is what a person types: the start of a backup's long ID, as restic
// shortens it.
func (p *point) name() string {
	if p.backup != "" {
		return p.short()
	}
	return p.id
}

// short shortens a backup's ID alone. A snapshot's name has a sign that no
// backup's has.
func (p *point) short() string {
	if len(p.id) > 8 && !strings.Contains(p.id, "-") {
		return p.id[:8]
	}
	return p.id
}

// cannot is why an app or a copy cannot be restored. Nothing has changed.
type cannot struct{ why string }

func (c *cannot) Error() string { return c.why }

func cannotf(format string, a ...any) error { return &cannot{fmt.Sprintf(format, a...)} }

// readLive loads the live release into the run's record, for a restore changes
// no release.
func (e *Engine) readLive() error {
	r, w := e.rec, e.W
	live, err := w.Releases.LiveDir()
	if err != nil {
		return fmt.Errorf("the live release could not be read: %w", err)
	}
	if live == "" {
		return cannotf("this server has not deployed anything yet")
	}
	head := w.Releases.Field(live, "commit")
	if !shaRe.MatchString(head) {
		return fmt.Errorf("the live release %s names no commit", live)
	}
	r.Release, r.OldDir, r.BaseDir = live, live, live
	r.NewHead, r.OldHead, r.BaseHead = head, head, head
	r.NewScaffold = w.Releases.Field(live, "scaffold")
	r.OldScaffold, r.BaseScaffold = r.NewScaffold, r.NewScaffold
	b, err := w.Stack.Config(live)
	if err != nil {
		return fmt.Errorf("the live release's configuration could not be read: %w", err)
	}
	if e.newProj, err = plan.Parse(b, live+"\x00"+e.C.Link); err != nil {
		return err
	}
	e.oldProj = e.newProj
	e.plan = plan.Build(e.oldProj, e.newProj, plan.Inputs{From: head, To: head})
	return nil
}

// restorable describes an app whose data this server can restore, or says in a
// cannot why it is not one.
func (e *Engine) restorable(app string) (*journal.Safe, error) {
	s := e.newProj.Services[app]
	c := e.plan.Service(app)
	if s == nil || c == nil {
		return nil, cannotf("the live release has no app named %s", app)
	}
	labels, err := e.W.Stack.ImageLabels(s.Image)
	if err != nil {
		return nil, fmt.Errorf("the labels of %s's image could not be read: %w", app, err)
	}
	if s.Shared() || labels[gatewayLabel] != "" || app == "caddy" {
		return nil, cannotf("other apps depend on this service")
	}
	run, found, err := e.W.Data.Running(app)
	if err != nil {
		return nil, fmt.Errorf("the container of %s could not be read: %w", app, err)
	}
	ids, err := e.W.Stack.ImageIDs([]string{s.Image})
	if err != nil {
		return nil, fmt.Errorf("the image of %s could not be read: %w", app, err)
	}
	if !found {
		if run, err = e.absent(app, s, ids[s.Image], labels); err != nil {
			return nil, err
		}
	}
	if n := e.worksWith(app, s); n != "" {
		return nil, cannotf("it works with %s, which keeps data of its own", n)
	}
	if !writable(run.Mounts) && !writesTo(s) {
		return nil, cannotf("it keeps no data")
	}
	if run.ImageID != ids[s.Image] {
		return nil, cannotf("the version that runs is not the one in the live release. Run sudo vps-deploy first")
	}
	x := &journal.Safe{Service: app}
	if why := e.unsupported(c, s, run, slices.Contains(e.W.Releases.ExecutableHooks(e.rec.Release), app), x); why != "" {
		return nil, cannotf("%s", why)
	}
	now := appdata.Read(run.Labels)
	if now.State == appdata.Malformed {
		return nil, cannotf("its image has a damaged data label")
	}
	x.Container, x.Restart, x.StartOld = run.Container, run.Restart, run.Running
	x.OldImage, x.OldImageID, x.OldData = run.Image, run.ImageID, now.String()
	x.NewImage, x.NewImageID, x.NewData = s.Image, run.ImageID, now.String()
	x.Vendor, x.Asks, x.AsksPort = now.State != appdata.Valid, c.Answers, c.AnswersPort
	e.rec.Images = ids
	return x, nil
}

// absent stands in for the container of an app that has none, because it did not
// come up after its data had changed. Only then can its data be restored
// without one: the server knows which version the data belongs to.
func (e *Engine) absent(app string, s *plan.Service, id string, labels map[string]string) (Running, error) {
	led, err := e.Ledgers.Load(app)
	if err != nil {
		return Running{}, err
	}
	if led.Pending == nil || led.Pending.ImageID != id {
		return Running{}, cannotf("it has no container on this server")
	}
	run := Running{Image: s.Image, ImageID: id, Labels: labels}
	for _, m := range s.Mounts {
		v := Mounted{Type: m.Type, Source: m.Source}
		if m.Type == "volume" {
			if v, _, err = e.W.Data.Place("volume", e.newProj.Volumes[m.Source]); err != nil {
				return Running{}, fmt.Errorf("the volume %s could not be read: %w", m.Source, err)
			}
		}
		v.Target, v.ReadOnly = m.Target, m.ReadOnly
		run.Mounts = append(run.Mounts, v)
	}
	return run, nil
}

// points lists the copies of an app's data, newest first, and why the backups
// among them are missing.
func (e *Engine) points(x *journal.Safe) (all []*point, noBackups string, err error) {
	e.unread = false
	led, err := e.Ledgers.Load(x.Service)
	if err != nil {
		return nil, "", err
	}
	if p := led.Pending; p != nil && p.ImageID != x.NewImageID {
		return nil, "", cannotf("an update of its data has not finished. Run sudo vps-deploy first")
	}
	add := func(p *point) {
		p.refused = older(led, x, p)
		all = append(all, p)
	}
	var folders []string
	for _, v := range x.Volumes {
		folders = append(folders, v.Path)
	}
	metas, _, err := e.Snapshots.List()
	if err != nil {
		return nil, "", fmt.Errorf("the snapshots could not be listed: %w", err)
	}
	for _, m := range metas {
		if m.Service != x.Service {
			continue
		}
		p := &point{id: m.ID, taken: m.Taken, image: m.Image, imageID: m.ImageID, data: m.Data, bytes: m.Bytes, before: m.Reason == snapshot.BeforeRestore}
		add(p)
		left, err := e.Snapshots.Unrestored(m.ID)
		switch {
		case len(m.Without) > 0:
			p.refused = "it holds only part of the data. These could not be copied: " + strings.Join(m.Without, ", ")
		case !sameVolumes(m.Volumes, x.Volumes):
			p.refused = "it does not hold all the volumes that " + x.Service + " uses now"
		case err != nil || left < len(m.Volumes):
			p.refused = "the server has already put this snapshot back"
		}
	}
	name, backups, noBackups, err := e.W.Backups.List(folders)
	if err != nil {
		// The snapshots are on this server, so a backup store that does not
		// answer does not keep a person from them.
		e.logf("the backups of %s could not be listed: %s", x.Service, calm(err.Error()))
		noBackups, e.unread = "they could not be listed", true
	}
	for _, b := range backups {
		p := &point{id: b.ID, backup: name, taken: b.Taken, image: b.Image, imageID: b.Image, data: b.Data}
		if add(p); b.Other {
			p.refused = "it does not hold exactly the volumes that " + x.Service + " uses now"
		}
	}
	slices.SortStableFunc(all, func(a, b *point) int { return b.taken.Compare(a.taken) })
	return all, noBackups, nil
}

func sameVolumes(kept []snapshot.Volume, now []journal.Volume) bool {
	if len(kept) != len(now) {
		return false
	}
	for _, v := range now {
		if !slices.Contains(kept, snapshot.Volume{Name: v.Name, Path: v.Path}) {
			return false
		}
	}
	return true
}

// older says why the present version may not be started on a copy, or "". A copy
// must be in the same form as the present data, or in one that opened here
// before it. The order in which forms opened on this server is the only record
// of which is older.
func older(led *appdata.Ledger, x *journal.Safe, p *point) string {
	now, then := appdata.Opening{Data: x.NewData}, appdata.Opening{Data: p.data}
	for _, image := range []string{p.image, p.imageID} {
		p.present = p.present || image != "" && (digest(image) == digest(x.NewImage) || digest(image) == digest(x.NewImageID))
	}
	if p.present || then.Value().Same(now.Value()) {
		return ""
	}
	if now.Value().State != appdata.Valid || then.Value().State != appdata.Valid {
		return "another version had saved it, and nothing says in which form that version keeps its data"
	}
	first, last := -1, -1
	for i, o := range led.Opened {
		if first < 0 && o.Value().Same(now.Value()) {
			first = i
		}
		if o.Value().Same(then.Value()) {
			last = i
		}
	}
	if last < 0 || first < 0 {
		return "another version had saved it, and this server has no record of which of the two versions is newer"
	}
	if last > first {
		return "a newer version had saved it, and the present version may not be able to read it"
	}
	return ""
}

// digest is what names an image without its tag: the digest of a reference that
// has one, or a local ID. A backup and Docker write the rest in their own ways.
func digest(image string) string {
	if i := strings.LastIndex(image, "sha256:"); i >= 0 {
		return image[i:]
	}
	return image
}

func (e *Engine) find(x *journal.Safe, id string) (chosen, newest *point, err error) {
	all, _, err := e.points(x)
	if err != nil {
		return nil, nil, err
	}
	for _, p := range all {
		if p.id == id || p.name() == id {
			if chosen != nil {
				return nil, nil, cannotf("%s names more than one copy", id)
			}
			chosen = p
		}
	}
	if chosen == nil && e.unread {
		return nil, nil, cannotf("the server has no snapshot named %s, and it could not list the backups of %s", id, x.Service)
	}
	if chosen == nil {
		return nil, nil, cannotf("the server has no copy named %s of the data of %s", id, x.Service)
	}
	if chosen.refused != "" {
		return nil, nil, cannotf("%s", chosen.refused)
	}
	newest = all[slices.IndexFunc(all, func(p *point) bool { return p.refused == "" })]
	return chosen, newest, nil
}

// ---- what a person reads -------------------------------------------------

// look runs a question that changes nothing, against the live release.
func (e *Engine) look(ask func() error) int {
	e.rec = &journal.Record{Action: "restore"}
	rec, err := e.J.Current()
	if err == nil && rec != nil {
		err = cannotf("a deploy or a restore has not finished. If none is running now, run sudo vps-deploy first")
	}
	if err == nil {
		err = e.readLive()
	}
	if err == nil {
		err = ask()
	}
	if err != nil {
		e.logf("%s. Nothing has changed.", strings.TrimSuffix(calm(err.Error()), "."))
		return ExitFailed
	}
	return ExitOK
}

func (e *Engine) printf(format string, a ...any) { fmt.Fprintf(e.C.Out, format+"\n", a...) }

func (e *Engine) at(t time.Time) string { return t.Local().Format("2 January 2006, 15:04 MST") }

// ago is how old something is, to the nearest unit that a person counts in.
func (e *Engine) ago(t time.Time) string {
	d := max(e.W.Host.Now().Sub(t), 0)
	n, unit := int(d.Minutes()), "minute"
	switch {
	case d >= 48*time.Hour:
		n, unit = int(d.Hours())/24, "day"
	case d >= 2*time.Hour:
		n, unit = int(d.Hours()), "hour"
	}
	if n != 1 {
		unit += "s"
	}
	return fmt.Sprintf("%d %s", n, unit)
}

// RestoreApps lists the apps that keep data, and which of them this server can
// restore.
func (e *Engine) RestoreApps() int {
	return e.look(func() error {
		var can, not []string
		for _, c := range e.plan.Services {
			app, s := c.Name, e.newProj.Services[c.Name]
			if s == nil || app == "caddy" || !writesTo(s) && e.worksWith(app, s) == "" {
				continue
			}
			if _, err := e.relayPort(app); err != nil {
				continue // part of an app, and not one that people open
			}
			var no *cannot
			_, err := e.restorable(app)
			switch {
			case err == nil:
				can = append(can, "  "+app)
			case errors.As(err, &no):
				not = append(not, "  "+app+": "+calm(no.why)+".")
			default:
				return err
			}
		}
		if len(can) > 0 {
			e.printf("vps-app-restore can restore the data of these apps:\n%s\n\nTo list the copies of one app's data, run: sudo vps-app-restore APP", strings.Join(can, "\n"))
		} else {
			e.printf("vps-app-restore can restore the data of no app on this server.")
		}
		if len(not) > 0 {
			e.printf("\nIt cannot restore these apps:\n%s\n\nFor them, docs/09-recovery.md, \"Restoring one app's data\", gives the steps.", strings.Join(not, "\n"))
		}
		return nil
	})
}

// RestorePoints lists the copies of one app's data.
func (e *Engine) RestorePoints(app string) int {
	return e.look(func() error {
		x, err := e.restorable(app)
		if err != nil {
			return e.byHand(app, err)
		}
		all, noBackups, err := e.points(x)
		if err != nil {
			return e.byHand(app, err)
		}
		if len(all) == 0 {
			e.printf("The server has no copy of the data of %s.", app)
		} else {
			e.printf("Copies of the data of %s, newest first:\n", app)
		}
		for _, p := range all {
			saved := "saved by the present version"
			if !p.present {
				saved = "saved by another version, " + versionOf(p)
			}
			if p.before {
				saved += ", kept before a restore"
			}
			e.printf("  %s\n    %s from %s, %s old, %s", p.name(), p.kind(), e.at(p.taken), e.ago(p.taken), saved)
			if p.refused != "" {
				e.printf("    This copy cannot be restored: %s.", p.refused)
			}
		}
		if noBackups != "" {
			e.printf("\nNo backups are listed, because %s.", noBackups)
		}
		if len(all) > 0 {
			e.printf("\nTo restore one of them, run: sudo vps-app-restore %s COPY", app)
		}
		return nil
	})
}

// versionOf is an image without its registry, and with a short digest.
func versionOf(p *point) string {
	s := p.image[strings.LastIndex(p.image, "/")+1:]
	if name, sum, ok := strings.Cut(s, "sha256:"); ok && len(sum) > 12 {
		s = name + sum[:12]
	}
	return calm(s)
}

// byHand adds where the other steps are, to an app that is not restored here.
func (e *Engine) byHand(app string, err error) error {
	var no *cannot
	if !errors.As(err, &no) {
		return err
	}
	return cannotf("vps-app-restore cannot restore %s, because %s. docs/09-recovery.md, \"Restoring one app's data\", gives the other steps", app, strings.TrimSuffix(no.why, "."))
}

// RestoreCheck says what the restore of one copy will do, before a person
// confirms it.
func (e *Engine) RestoreCheck(app, id string) int {
	return e.look(func() error {
		x, err := e.restorable(app)
		if err != nil {
			return e.byHand(app, err)
		}
		p, newest, err := e.find(x, id)
		if err != nil {
			return err
		}
		e.printf("%s will go back to its data from %s. That copy is the %s %s, and it is %s old.", app, e.at(p.taken), p.kind(), p.name(), e.ago(p.taken))
		e.printf("Everything that people have saved in %s since then will be missing from %s.", app, app)
		if newest.taken.After(p.taken) {
			e.printf("The newest copy that can be restored is the %s from %s, %s old. Nothing that people have saved in %s since then is in a copy that can be restored.", newest.kind(), e.at(newest.taken), e.ago(newest.taken), app)
		}
		if p.backup != "" {
			e.printf("Files that the backup does not hold stay where they are.")
		}
		if !p.present {
			e.printf("Another version of %s had saved this copy, %s. The present version changes the data into its own form when it starts.", app, versionOf(p))
		}
		e.printf("\nThe server first closes the page of %s and keeps the present data in a snapshot, for at most %d days. The page opens again once the present version has started on the data from the copy.", app, int(e.C.SnapshotAge.Hours()/24))
		return nil
	})
}

// ---- the restore ---------------------------------------------------------

// RestoreStage reads a backup from the repository before Restore takes a lock or
// closes a page. A snapshot is on this server already.
func (e *Engine) RestoreStage(app, id string) int {
	return e.look(func() error {
		x, err := e.restorable(app)
		if err != nil {
			return e.byHand(app, err)
		}
		p, _, err := e.find(x, id)
		if err != nil || p.backup == "" {
			return err
		}
		use := ""
		if closed, err := e.W.Router.Closed(); err == nil && x.StartOld && !slices.Contains(closed, app) {
			use = " People can still use " + app + "."
		}
		e.logf("the server reads the backup %s from the repository.%s", p.name(), use)
		if err := e.W.Backups.Stage(p.backup, p.id); err != nil {
			return cannotf("%s has not been restored: %v", app, err)
		}
		return nil
	})
}

// Restore puts one copy of an app's data in place. A person has confirmed it.
func (e *Engine) Restore(app, id string) int {
	if present, held := e.W.Host.HeavyLockHeld(); present && !held {
		e.logf("the heavy-operation lock is not held. Run sudo vps-app-restore, which takes it, rather than vps-deployd directly.")
		return ExitFailed
	}
	// Asked again under the deploy lock: restore.sh may have begun and died while
	// this restore waited. Its files are nothing to put a snapshot over.
	if says, err := e.W.Backups.Unfinished(); err != nil || says != "" {
		if err != nil {
			says = "whether an earlier restore has finished could not be read: " + calm(err.Error())
		}
		e.logf("%s\nNothing has changed.", says)
		return ExitLockTimeout
	}
	if code := e.Reconcile(); code != ExitOK {
		return code
	}
	e.wasDown = false
	e.reopenServing()
	if _, ok := e.J.ConvergeNeeded(); ok {
		e.logf("a deploy that was interrupted has yet to be finished. Run sudo vps-deploy, and then restore %s again. Nothing has changed.", app)
		return ExitFailed
	}
	rec, err := e.J.Begin("restore", false)
	if err != nil {
		e.logf("cannot write the deploy journal: %v. Nothing has changed.", err)
		return ExitFailed
	}
	e.rec = rec
	e.crash("begun")
	err = e.restore(app, id)
	e.openServing()
	return e.ended(err)
}

func (e *Engine) restore(app, id string) error {
	refuse := func(err error) error {
		return stop(ExitFailed, journal.Failed, "%s has not been restored: %s. Nothing has changed.", app, strings.TrimSuffix(calm(err.Error()), "."))
	}
	if err := e.readLive(); err != nil {
		return refuse(err)
	}
	x, err := e.restorable(app)
	if err != nil {
		return refuse(err)
	}
	p, _, err := e.find(x, id)
	if err != nil {
		return refuse(err)
	}
	x.Point = p.id
	if p.backup != "" {
		if !e.W.Backups.Staged(p.backup, p.id) {
			return refuse(fmt.Errorf("the backup %s has not been read from the repository, or its files have been removed since. Run sudo vps-app-restore %s %s again", p.name(), app, p.name()))
		}
		defer func() {
			release, err := e.W.Backups.Quiet(time.Minute)
			if err != nil {
				e.logf("%s: the files from the backup could not be removed: %v", app, err)
				return
			}
			release()
		}()
	}
	if err := e.to(journal.Prepare, ""); err != nil {
		return err
	}
	if err := e.roomToRestore(x, p); err != nil {
		return refuse(err)
	}
	// The copy is made while people still use the app.
	var in *snapshot.Work
	if p.backup == "" {
		in, err = e.Snapshots.Incoming(p.id, e.rec.ID, app)
		if in != nil {
			defer func() {
				if err := in.Remove(); err != nil {
					e.logf("%s: the copy could not be removed: %v", app, err)
				}
			}()
		}
		if err != nil {
			return refuse(fmt.Errorf("the snapshot %s could not be copied: %w", p.id, err))
		}
	}
	if err := e.to(journal.Activate, ""); err != nil {
		return err
	}
	e.rec.AddSafe(x)
	err = e.goBack(x, p, in)
	if err == nil {
		e.freeBackupLock()
		if err = e.openSafe(app); err == nil {
			return e.restored(x, p)
		}
	}
	var stopped *errStop
	if errors.As(err, &stopped) {
		return err // a person has been told already
	}
	e.returnSafe()
	if err := e.safeAttention(); err != nil {
		return err
	}
	e.tellDown("The restore stopped first, for this reason: " + calm(err.Error()))
	var uf *upFailed
	if errors.As(err, &uf) && uf.closed != "" {
		next := fmt.Sprintf("Once the cause is fixed on the server, run sudo vps-deploy to start %s again. To go back to the data from before the restore instead, run: sudo vps-app-restore %s %s", app, app, x.Snapshot)
		e.shut = append(e.shut, app)
		e.tell("Restore needs you: "+app+" did not open", uf.lead+"\n\n"+next)
		return stop(ExitLiveNotRolledBack, journal.Failed, "%s %s", uf.msg, next)
	}
	return stop(ExitFailed, journal.Failed, "%s has not been restored: %s. Its data is as it was before the restore.", app, strings.TrimSuffix(calm(err.Error()), "."))
}

// roomToRestore needs the space for the snapshot of the present data, for the
// older copy beside it, and for what the present version writes when it changes
// the older data into its own form. A backup is taken to be as large as the
// present data. restore.sh has looked at the space for its files.
func (e *Engine) roomToRestore(x *journal.Safe, p *point) error {
	size, _, err := snapshot.Size(volumes(x))
	if err != nil {
		return fmt.Errorf("the size of %s's data could not be read: %w", x.Service, err)
	}
	free, _, err := e.W.Host.Disk(e.Snapshots.Root)
	if err != nil {
		return fmt.Errorf("the free space could not be read: %w", err)
	}
	need := uint64(size + 2*p.bytes + dataReserve)
	if p.backup != "" { // its files are on the disk already
		need = uint64(2*size + dataReserve)
	}
	if free < need {
		return fmt.Errorf("the server has no room to keep the present data. The restore needs %d MB free, and the server has %d MB", need>>20, free>>20)
	}
	return nil
}

// goBack closes the app and puts the older data in place, up to where the app
// can open. The caller puts the present data back when it fails.
func (e *Engine) goBack(x *journal.Safe, p *point, in *snapshot.Work) error {
	if err := e.closeAndCopy(x); err != nil {
		return err
	}
	if err := e.phase(x, journal.Placing); err != nil {
		return err
	}
	if err := e.unused(x); err != nil {
		return err
	}
	var err error
	if p.backup != "" {
		err = e.W.Backups.Place(p.backup, p.id)
	} else {
		err = e.Snapshots.PutInPlace(x.Snapshot, in)
	}
	if err != nil {
		return fmt.Errorf("the data from the copy %s could not be put in place: %w", p.name(), err)
	}
	if err := e.phase(x, journal.Checking); err != nil {
		return err
	}
	// An app with no fingerprint has no private check, and only a copy that this
	// same version had saved is restored to it.
	if !x.Vendor {
		if err := e.private(x, nil, true); err != nil {
			return fmt.Errorf("the present version of %s did not pass its check on the data from the copy %s: %w", x.Service, p.name(), err)
		}
	}
	return e.phase(x, journal.Checked)
}

func (e *Engine) restored(x *journal.Safe, p *point) error {
	if err := e.Snapshots.ForgetReplaced(x.Snapshot); err != nil {
		e.logf("%s: the second copy of the data from before the restore could not be removed: %v", x.Service, err)
	}
	if len(e.unwritten) > 0 {
		return stop(ExitOK, journal.Failed, "%s is open again.", x.Service) // see recordStays
	}
	if err := e.J.Transition(e.rec, journal.Committed, "restored "+p.id); err != nil {
		return err
	}
	e.crash("committed")
	_ = e.J.Prune()
	e.printf("\n%s is open again, with its data from %s.\nTo go back to the data from before this restore, run: sudo vps-app-restore %s %s", x.Service, e.at(p.taken), x.Service, x.Snapshot)
	return nil
}
