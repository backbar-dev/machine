package engine_test

import (
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/backbar-dev/machine/deployd/internal/appdata"
	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/fake"
	"github.com/backbar-dev/machine/deployd/internal/journal"
	"github.com/backbar-dev/machine/deployd/internal/snapshot"
)

// restoreRig is a server whose app notes was updated from data 1 to data 2, and
// has kept something since. before is the snapshot from before that update.
func restoreRig(t *testing.T) (r *rig, before string) {
	t.Helper()
	r = notesRig(t, fake.App{Migrate: addColumn + records("0002_add.sql", "2"), Upload: "+uploads/new.txt"})
	backup := filepath.Join(r.dir, "backup")
	if out, err := exec.Command("/bin/cp", "-a", r.h.VolumePath("deploy_notes"), backup).CombinedOutput(); err != nil {
		t.Fatalf("%v %s", err, out)
	}
	r.h.S.Backup = backup
	if code := r.restorer().Run(engine.Options{Action: "auto"}); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.served(notesV2, "2")
	r.h.S.Notifications, r.h.S.Bodies = nil, nil
	r.h.S.BackupLock = false // as when that run's process ends
	before = r.snapshots()[0]
	r.h.Save()
	r.out.Reset()
	return r, before
}

func (r *rig) restorer() *engine.Engine {
	e := r.engine()
	e.Snapshots.Now = e.W.Host.Now
	return e
}

// restore stages and restores a copy, as vps-app-restore does.
func (r *rig) restore(id string) int {
	r.t.Helper()
	if code := r.restorer().RestoreStage("notes", id); code != engine.ExitOK {
		return code
	}
	return r.restorer().Restore("notes", id)
}

func (r *rig) saves() []string { return r.h.Rows("deploy_notes", "SELECT what FROM saves ORDER BY id") }

// open checks that notes serves its present version with its restart policy.
func (r *rig) open() {
	r.t.Helper()
	c := r.h.S.Containers["deploy-notes-1"]
	if c == nil || c.Image != notesV2 || !c.Running || c.Restart != "unless-stopped" || r.h.S.Closed["notes"] || r.version() != "2" {
		r.t.Fatalf("container %+v closed %v data %s\nlog %v\n%s", c, r.h.S.Closed, r.version(), r.h.S.Log, r.out)
	}
	r.noViolations()
	if r.h.S.BackupLock {
		r.t.Fatalf("the backup lock is still held\n%s", r.out)
	}
	for _, n := range r.snapshots() {
		if strings.HasPrefix(n, "work-") || strings.HasSuffix(n, ".partial") {
			r.t.Fatalf("%s was left\n%s", n, r.out)
		}
	}
}

func (r *rig) newest() string {
	// Two names from the same second have no order, so the files' own time counts.
	var last string
	var at time.Time
	for _, n := range r.snapshots() {
		if i, err := os.Stat(filepath.Join(r.restorer().Snapshots.Root, n, "meta.json")); err == nil && i.ModTime().After(at) {
			last, at = n, i.ModTime()
		}
	}
	return last
}

func TestRestoreASnapshotAndGoBack(t *testing.T) {
	r, before := restoreRig(t)
	present := r.saves()
	if code := r.restore(before); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.open()
	if now := r.saves(); slices.Contains(now, present[len(present)-1]) {
		t.Fatalf("the older data has the saves %v, and the present data had %v", now, present)
	}
	if n := r.h.Rows("deploy_notes", "SELECT count(*) FROM notes WHERE archived=0"); n[0] != "415" {
		t.Fatalf("the present version has not brought the older data into its form: %s", n)
	}
	undo := r.newest()
	r.says("sudo vps-app-restore notes " + undo)
	e := r.restorer()
	for _, id := range []string{before, undo} {
		if n, err := e.Snapshots.Unrestored(id); err != nil || n != 1 {
			t.Fatalf("the snapshot %s holds %d volumes, %v", id, n, err)
		}
		if ents, _ := os.ReadDir(filepath.Join(e.Snapshots.Root, id, "replaced")); len(ents) > 0 {
			t.Fatalf("%s still has a second copy: %v", id, ents)
		}
	}
	if m, err := e.Snapshots.Load(undo); err != nil || m.Reason != "before-restore" || m.Image != notesV2 {
		t.Fatalf("%+v %v", m, err)
	}
	if rec := r.last(); rec.Action != "restore" || rec.State != journal.Committed || rec.Schema != journal.SchemaRestore {
		t.Fatalf("%+v", rec)
	}
	if code := r.restore(undo); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.open()
	if now := r.saves(); !slices.Equal(now[:len(present)], present) {
		t.Fatalf("after going back the data has %v, want %v", now, present)
	}
	if len(r.h.S.Notifications) > 0 {
		t.Fatalf("alerts: %q", r.h.S.Notifications)
	}
	// The next deploy finds nothing to do for the app's data.
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.open()
}

func TestRestoreABackup(t *testing.T) {
	r, _ := restoreRig(t)
	present := r.saves()
	if code := r.restore("cccccccc"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.open()
	if log := strings.Join(r.h.S.Log, "\n"); !strings.Contains(log, "place notes cccccccc") {
		t.Fatal(log)
	}
	if now := r.saves(); slices.Contains(now, present[len(present)-1]) {
		t.Fatalf("the older data has the saves %v, and the present data had %v", now, present)
	}
}

func TestAFailedRestorePutsThePresentDataBack(t *testing.T) {
	for _, c := range []struct {
		name, copy, says string
		fail             func(h *fake.Host)
	}{
		{"the page does not close", "", "could not close notes for the restore", func(h *fake.Host) { h.S.Fail["close"] = true }},
		{"a backup is running", "", "a backup is running", func(h *fake.Host) { h.S.Fail["backup-lock"] = true }},
		{"the app does not stop", "", "could not be stopped", func(h *fake.Host) { h.S.Fail["halt"] = true }},
		{"the backup is placed in part", "cccccccc", "could not be put in place", func(h *fake.Host) { h.S.Fail["place"] = true }},
		{"the check fails on a snapshot", "", "did not pass its check on the data from the copy", func(h *fake.Host) { h.S.Apps[notesV2].Fails = "live-check" }},
		{"the check fails on a backup", "cccccccc", "did not pass its check on the data from the copy", func(h *fake.Host) { h.S.Apps[notesV2].Fails = "check-exits" }},
	} {
		t.Run(c.name, func(t *testing.T) {
			r, id := restoreRig(t)
			present := r.saves()
			c.fail(r.h)
			r.h.Save()
			if c.copy != "" {
				id = c.copy
			}
			if code := r.restore(id); code != engine.ExitFailed {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			r.open()
			r.says(c.says)
			r.says("Its data is as it was before the restore")
			if now := r.saves(); len(now) < len(present) || !slices.Equal(now[:len(present)], present) {
				t.Fatalf("%v, want %v", now, present)
			}
			nothingLost(t, r.h, r.out.String())
			if c.copy == "cccccccc" && !slices.Contains(r.h.S.Log, "quiet") {
				t.Fatalf("what restore.sh had begun is left: %v", r.h.S.Log)
			}
		})
	}
}

func TestARestoreThatDoesNotOpenNamesTheWayBack(t *testing.T) {
	r, before := restoreRig(t)
	present := r.saves()
	r.h.S.Apps[notesV2].Fails = "live-start"
	r.h.Save()
	if code := r.restore(before); code != engine.ExitLiveNotRolledBack {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	if !r.h.S.Closed["notes"] {
		t.Fatal("the page is open")
	}
	undo := r.newest()
	r.alerted("Restore needs you: notes did not open")
	r.alerted("run: sudo vps-app-restore notes " + undo)
	r.neverSays("new version")
	r.h.S.Apps[notesV2].Fails = ""
	r.h.Save()
	if code := r.restore(undo); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.open()
	if now := r.saves(); !slices.Equal(now[:len(present)], present) {
		t.Fatalf("%v, want %v", now, present)
	}
}

func TestWhatARestoreRefuses(t *testing.T) {
	for _, c := range []struct {
		name, app, copy, says string
		change                func(r *rig, id string)
	}{
		{"an app that is not there", "nothing", "", "has no app named nothing", nil},
		{"a copy that is not there", "", "dddddddd", "no copy named dddddddd", nil},
		{"the sign-in gateway", "", "", "other apps depend on this service", func(r *rig, _ string) {
			r.h.S.Apps[notesV2].Labels["org.backbar.gateway.build"] = "fixture"
		}},
		{"a folder of the server", "", "", "writes to a folder of the server", func(r *rig, _ string) {
			r.h.S.Containers["deploy-notes-1"].Binds = map[string]string{"/files": "/srv/files"}
		}},
		{"a version that is not live", "", "", "Run sudo vps-deploy first", func(r *rig, _ string) {
			r.h.S.Containers["deploy-notes-1"].Image = notesV1
		}},
		{"data of a newer version", "", "", "a newer version had saved it", func(r *rig, id string) {
			r.openedHere(appdata.Opening{Data: fake.Value("2")}, appdata.Opening{Data: fake.Value("1")})
		}},
		{"data that went forward and back", "", "", "a newer version had saved it", func(r *rig, id string) {
			r.openedHere(appdata.Opening{Data: fake.Value("2")}, appdata.Opening{Data: fake.Value("1")}, appdata.Opening{Data: fake.Value("2")})
		}},
		{"data of an unknown age", "", "", "no record of which of the two versions is newer", func(r *rig, id string) {
			r.openedHere(appdata.Opening{Data: fake.Value("2")})
		}},
		{"a version without a fingerprint", "", "", "nothing says in which form", func(r *rig, id string) {
			r.h.S.Apps[notesV2].Labels = nil
		}},
		{"no room", "", "", "no room to keep the present data", func(r *rig, _ string) { r.h.S.DiskFree = 1<<30 + 1000 }},
		{"a snapshot of other volumes", "", "", "does not hold all the volumes", func(r *rig, id string) {
			r.meta(id, func(m *snapshot.Meta) { m.Volumes[0].Name = "deploy_other" })
		}},
		{"a snapshot without some of the data", "", "", "only part of the data. These could not be copied: the volume deploy_more", func(r *rig, id string) {
			r.meta(id, func(m *snapshot.Meta) { m.Without = []string{"the volume deploy_more"} })
		}},
	} {
		t.Run(c.name, func(t *testing.T) {
			r, id := restoreRig(t)
			present := r.saves()
			if c.change != nil {
				c.change(r, id)
				r.h.Save()
			}
			app := "notes"
			if c.app != "" {
				app = c.app
			}
			if c.copy != "" {
				id = c.copy
			}
			log := len(r.h.S.Log)
			if code := r.restorer().Restore(app, id); code != engine.ExitFailed {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			r.says(c.says)
			r.says("Nothing has changed.")
			if now := r.saves(); !slices.Equal(now, present) || len(r.snapshots()) != 1 {
				t.Fatalf("%v, want %v; snapshots %v", now, present, r.snapshots())
			}
			for _, l := range r.h.S.Log[log:] {
				if strings.HasPrefix(l, "halt") || strings.HasPrefix(l, "place") || strings.HasPrefix(l, "close") {
					t.Fatalf("it did %s", l)
				}
			}
		})
	}
}

// meta changes what a kept snapshot records of itself.
func (r *rig) meta(id string, change func(m *snapshot.Meta)) {
	r.t.Helper()
	st := r.engine().Snapshots
	m, err := st.Load(id)
	if err != nil {
		r.t.Fatal(err)
	}
	change(m)
	b, err := json.Marshal(m)
	if err != nil {
		r.t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(st.Root, id, "meta.json"), b, 0o600); err != nil {
		r.t.Fatal(err)
	}
}

func (r *rig) openedHere(opened ...appdata.Opening) {
	r.t.Helper()
	if err := r.engine().Ledgers.Save(&appdata.Ledger{Schema: 1, Service: "notes", Opened: opened}); err != nil {
		r.t.Fatal(err)
	}
}

func TestWhatAPersonReadsBeforeARestore(t *testing.T) {
	r, before := restoreRig(t)
	if code := r.restorer().RestoreApps(); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.says("of these apps:\n  notes\n")
	r.out.Reset()
	if code := r.restorer().RestorePoints("notes"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.says("  " + before + "\n    snapshot from ")
	r.says("  cccccccc\n    backup from ")
	r.says("3 days old, saved by another version, notes@sha256:01")
	r.out.Reset()
	if code := r.restorer().RestoreCheck("notes", "cccccccc"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.says("That copy is the backup cccccccc, and it is 3 days old.")
	r.says("Everything that people have saved in notes since then will be missing from notes.")
	r.says("The newest copy that can be restored is the snapshot from ")
	r.says("Files that the backup does not hold stay where they are.")
	t.Log("\n" + r.out.String())
	r.h.S.Fail["backup-list"] = true
	r.h.Save()
	r.out.Reset()
	if code := r.restorer().RestorePoints("notes"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.says(before)
	r.says("No backups are listed, because they could not be listed.")
	r.out.Reset()
	if code := r.restorer().RestorePoints("auth"); code != engine.ExitFailed {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.says("docs/09-recovery.md")
	if cur, err := r.j.Current(); cur != nil || err != nil || r.last().Action == "restore" {
		t.Fatalf("a question left a record: %+v %v", cur, err)
	}
	r.open()
}

// A restore that is killed at any step leaves either the present data, or the
// older data once the app has begun to open with it, and the next run opens the
// page.
func TestARestoreKilledAtEveryStep(t *testing.T) {
	for _, kind := range []string{"snapshot", "backup"} {
		r, id := restoreRig(t)
		if kind == "backup" {
			id = "cccccccc"
		}
		var points []string
		e := r.restorer()
		e.CrashPoint = func(p string) { points = append(points, p) }
		if code := r.restorer().RestoreStage("notes", id); code != engine.ExitOK {
			t.Fatalf("exit %d\n%s", code, r.out)
		}
		if code := e.Restore("notes", id); code != engine.ExitOK {
			t.Fatalf("exit %d\n%s", code, r.out)
		}
		for _, want := range []string{"safe:notes:placing", "safe:notes:checking", "safe:notes:opening", "safe:notes:opened"} {
			if !slices.Contains(points, want) {
				t.Fatalf("no point %s in %v", want, points)
			}
		}
		for _, point := range slices.Compact(points) {
			t.Run(kind+"/"+point, func(t *testing.T) {
				r, id := restoreRig(t)
				if kind == "backup" {
					id = "cccccccc"
				}
				present := r.saves()
				if code := r.restorer().RestoreStage("notes", id); code != engine.ExitOK {
					t.Fatalf("exit %d\n%s", code, r.out)
				}
				cmd := exec.Command(os.Args[0], "-test.run", "^TestCrashHelper$")
				cmd.Env = append(os.Environ(), "DEPLOYD_CRASH_HELPER=1", "DEPLOYD_DIR="+r.dir, "DEPLOYD_CRASH_AT="+point, "DEPLOYD_RESTORE="+id)
				out, err := cmd.CombinedOutput()
				var ee *exec.ExitError
				if !errors.As(err, &ee) || ee.Sys().(syscall.WaitStatus).Signal() != syscall.SIGKILL {
					t.Fatalf("the helper was not killed: %v\n%s", err, out)
				}
				if r.h, err = fake.Load(filepath.Join(r.dir, "host.json")); err != nil {
					t.Fatal(err)
				}
				if code := r.run("auto"); code != engine.ExitOK {
					t.Fatalf("exit %d\n%s", code, r.out)
				}
				r.open()
				now := r.saves()
				back := len(now) >= len(present) && slices.Equal(now[:len(present)], present)
				opening := slices.Index(points, point) >= slices.Index(points, "safe:notes:opening")
				if back == opening {
					t.Fatalf("the data has %v, and had %v", now, present)
				}
				if cur, _ := r.j.Current(); cur != nil {
					t.Fatalf("a record is still current: %+v", cur)
				}
				// A run that touched the app is told of, with the data that is live.
				if i := slices.IndexFunc(r.h.S.Notifications, func(n string) bool { return n == "Restore interrupted: notes" }); i >= 0 {
					want := "notes has its data from before the restore."
					if opening {
						want = "sudo vps-app-restore notes " + r.newest()
					}
					if !strings.Contains(r.h.S.Bodies[i], want) {
						t.Fatalf("the alert does not say %q: %s", want, r.h.S.Bodies[i])
					}
				} else if opening && point != "committed" {
					t.Fatalf("no alert: %q", r.h.S.Notifications)
				}
				r.neverSays("previous version")
				r.neverSays("before its update")
			})
		}
	}
}

// killAt ends a run with SIGKILL at one point, a deploy or the restore of a copy.
func (r *rig) killAt(point, restore string) {
	r.t.Helper()
	cmd := exec.Command(os.Args[0], "-test.run", "^TestCrashHelper$")
	cmd.Env = append(os.Environ(), "DEPLOYD_CRASH_HELPER=1", "DEPLOYD_DIR="+r.dir, "DEPLOYD_CRASH_AT="+point, "DEPLOYD_RESTORE="+restore)
	out, err := cmd.CombinedOutput()
	if err == nil || !strings.Contains(err.Error(), "killed") {
		r.t.Fatalf("the helper was not killed: %v\n%s", err, out)
	}
	if r.h, err = fake.Load(filepath.Join(r.dir, "host.json")); err != nil {
		r.t.Fatal(err)
	}
}

// replace does what restore.sh --replace-unfinished-update does to the record of
// an unfinished run and to its snapshot.
func (r *rig) replace() {
	r.t.Helper()
	rec, err := r.j.Current()
	if err != nil || rec == nil {
		r.t.Fatalf("no unfinished record: %v", err)
	}
	x := rec.Safe["notes"]
	x.Phase = journal.Restored
	if err := r.j.Save(rec); err != nil {
		r.t.Fatal(err)
	}
	own := filepath.Join(r.restorer().Snapshots.Root, x.Snapshot)
	if err := os.Rename(own, own+".before-restore"); err != nil {
		r.t.Fatal(err)
	}
}

// After restore.sh has replaced the data, nothing says that it is as before.
func TestReplacedDataIsNotCalledTheDataFromBefore(t *testing.T) {
	const put = "Its data is what restore.sh has put in place."
	for _, kind := range []string{"update", "restore"} {
		for _, how := range []string{"up", "down", "down, and killed once more", "not running before"} {
			t.Run(kind+", "+how, func(t *testing.T) {
				var r *rig
				var id string
				if kind == "restore" {
					r, id = restoreRig(t)
				} else {
					r = notesRig(t, fake.App{Migrate: addColumn})
					r.h.Save()
				}
				r.killAt("safe:notes:checking", id)
				r.replace()
				down := strings.HasPrefix(how, "down")
				if down {
					r.h.S.Fail["resume"] = true
					for _, a := range r.h.S.Apps {
						a.Fails = "live-start"
					}
				}
				if how == "not running before" {
					rec, err := r.j.Current()
					if err != nil {
						t.Fatal(err)
					}
					rec.Safe["notes"].StartOld = false
					if err := r.j.Save(rec); err != nil {
						t.Fatal(err)
					}
				}
				r.h.Save()
				r.out.Reset()
				if how == "down, and killed once more" {
					r.killAt("safe:notes:returned", "")
				}
				r.run("auto")
				bodies := strings.Join(r.h.S.Bodies, "\n")
				said := bodies + "\n" + r.out.String()
				// The run that follows takes snapshots of its own.
				said, _, _ = strings.Cut(said, " started (auto)")
				for _, no := range []string{"as it was", "data from before the " + kind + ".", "has not changed"} {
					if strings.Contains(said, no) {
						t.Errorf("%q is untrue here:\n%s", no, said)
					}
				}
				if !strings.Contains(said, put) {
					t.Errorf("nothing says %q:\n%s", put, said)
				}
				if down {
					run := map[string]string{"update": "deploy", "restore": "restore"}[kind]
					if want := "This was found while an interrupted " + run + " was put in order."; !strings.Contains(bodies, want) {
						t.Errorf("no alert says %q:\n%s", want, bodies)
					}
				}
				if kind == "restore" {
					i := slices.Index(r.h.S.Notifications, "Restore interrupted: notes")
					if want := "The restore of notes stopped without finishing. To see the copies that can be restored, run: sudo vps-app-restore notes"; i < 0 || r.h.S.Bodies[i] != want {
						t.Errorf("no such alert:\n%s", bodies)
					}
				}
			})
		}
	}
}

// While a backup is read, only an app that is open can be used.
func TestAClosedAppIsNotCalledUsable(t *testing.T) {
	r, before := restoreRig(t)
	if code := r.restorer().RestoreStage("notes", "cccccccc"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.says("the server reads the backup cccccccc from the repository. People can still use notes.")
	r.h.S.Apps[notesV2].Fails = "live-start"
	r.h.Save()
	if code := r.restore(before); code != engine.ExitLiveNotRolledBack {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.out.Reset()
	if code := r.restorer().RestoreStage("notes", "cccccccc"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.says("the server reads the backup cccccccc from the repository.")
	r.neverSays("People can still use")
}

// A backup is read before anything is stopped or closed, and only what was read
// is put in place.
func TestABackupIsReadFirst(t *testing.T) {
	r, _ := restoreRig(t)
	r.h.S.Fail["stage"] = true
	r.h.Save()
	if code := r.restore("cccccccc"); code != engine.ExitFailed {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.says("the repository did not answer. Nothing has changed.")
	if code := r.restorer().Restore("notes", "cccccccc"); code != engine.ExitFailed {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.says("has not been read from the repository")
	r.open()
	for _, l := range r.h.S.Log {
		if strings.HasPrefix(l, "place") {
			t.Fatal(l)
		}
	}
	r.h.S.Fail = map[string]bool{"backup-list": true}
	r.h.Save()
	r.out.Reset()
	if code := r.restore("cccccccc"); code != engine.ExitFailed {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.says("it could not list the backups of notes")
	r.h.S.Fail = map[string]bool{"other-folders": true}
	r.h.Save()
	r.out.Reset()
	if code := r.restore("cccccccc"); code != engine.ExitFailed {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.says("it does not hold exactly the volumes that notes uses now")
	r.out.Reset()
	r.h.S.Fail = map[string]bool{"unfinished": true}
	r.h.Save()
	if code := r.restore("cccccccc"); code != engine.ExitLockTimeout {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.says("The last restore of 'other' did not finish.")
	r.open()
}

// While a restore.sh is still at work nothing is put back behind it.
func TestNothingGoesBackWhileARestoreIsAtWork(t *testing.T) {
	r, _ := restoreRig(t)
	present := r.saves()
	r.h.S.Fail["place"], r.h.S.Fail["quiet"] = true, true
	r.h.Save()
	if code := r.restore("cccccccc"); code != engine.ExitAttention {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	if !r.h.S.Closed["notes"] || r.h.S.Containers["deploy-notes-1"].Running {
		t.Fatal("the app is open")
	}
	r.h.S.Fail = map[string]bool{}
	r.h.S.BackupLock = false
	r.h.Save()
	if code := r.run("auto"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.open()
	if now := r.saves(); len(now) < len(present) || !slices.Equal(now[:len(present)], present) {
		t.Fatalf("%v, want %v", now, present)
	}
}

// The way back works without a container, if the server knows why there is none.
func TestTheWayBackNeedsNoContainer(t *testing.T) {
	r, before := restoreRig(t)
	present := r.saves()
	r.h.S.Apps[notesV2].Fails = "live-start"
	r.h.Save()
	if code := r.restore(before); code != engine.ExitLiveNotRolledBack {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	undo := r.newest()
	delete(r.h.S.Containers, "deploy-notes-1")
	r.h.S.Apps[notesV2].Fails = "live-check"
	r.h.Save()
	r.out.Reset()
	if code := r.restore(undo); code != engine.ExitFailed {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.says("The app was not running, and it stays closed.")
	r.h.S.Apps[notesV2].Fails = ""
	r.h.Save()
	if code := r.restore(undo); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.open()
	if now := r.saves(); !slices.Equal(now[:len(present)], present) {
		t.Fatalf("%v, want %v", now, present)
	}
	delete(r.h.S.Containers, "deploy-notes-1")
	r.h.Save()
	if code := r.restore(before); code != engine.ExitFailed {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.says("it has no container on this server")
}

// More restores do not take the way back of an earlier one.
func TestEveryWayBackIsKept(t *testing.T) {
	r, before := restoreRig(t)
	var undo []string
	for range 4 {
		if code := r.restore(before); code != engine.ExitOK {
			t.Fatalf("exit %d\n%s", code, r.out)
		}
		undo = append(undo, r.newest())
		r.h.S.ClockSec += 120
		r.h.Save()
	}
	e := r.restorer()
	e.ExpireSnapshots()
	for _, id := range append(undo, before) {
		if !slices.Contains(r.snapshots(), id) {
			t.Fatalf("%s is gone: %v", id, r.snapshots())
		}
	}
	r.out.Reset()
	e.RestorePoints("notes")
	r.says("saved by the present version, kept before a restore")
}
