package engine_test

import (
	"fmt"
	"maps"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"github.com/backbar-dev/machine/deployd/internal/appdata"
	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/fake"
	"github.com/backbar-dev/machine/deployd/internal/journal"
)

const notesV3 = "notes@sha256:03"

// nextRelease adds a release after B, and makes it the tip.
func nextRelease(r *rig, edit func(map[string]fake.Svc)) string {
	c := strings.Repeat("c", 40)
	b := r.h.S.Releases[fake.Dir(B)]
	rel := *b
	rel.Commit, rel.Services = c, map[string]fake.Svc{}
	for n, s := range b.Services {
		rel.Services[n] = s
	}
	edit(rel.Services)
	r.h.AddRelease(&rel)
	r.h.S.Ancestors[c] = []string{A, B}
	r.h.S.Tip = c
	return c
}

// neverServed takes B out of the releases a rollback may choose, as
// vps-release does with one that never came up.
func neverServed(r *rig) {
	r.h.S.History = slices.DeleteFunc(r.h.S.History, func(d string) bool { return d == fake.Dir(B) })
}

func (r *rig) ledger() *appdata.Ledger {
	r.t.Helper()
	led, err := r.engine().Ledgers.Load("notes")
	if err != nil {
		r.t.Fatal(err)
	}
	return led
}

// away puts a file in a folder's place, so that nothing can be written there,
// not even by root, and returns what puts the folder back.
func (r *rig) away(dir string) (back func()) {
	r.t.Helper()
	if os.Rename(dir, dir+".away") != nil || os.WriteFile(dir, nil, 0o600) != nil {
		r.t.Fatalf("%s was not taken away", dir)
	}
	return func() {
		if os.Remove(dir) != nil || os.Rename(dir+".away", dir) != nil {
			r.t.Fatalf("%s was not put back", dir)
		}
	}
}

// Whatever ends the deploy, an old version that does not start again needs a
// person, and leaves nothing that a later run must finish first.
func TestAFailedWayBackIsNeverAnOrdinaryFailure(t *testing.T) {
	for _, first := range []string{"hooks", "backup-set", "switch"} {
		r := notesRig(t, fake.App{Migrate: addColumn})
		r.h.S.Fail[first], r.h.S.Fail["resume"], r.h.S.Fail["up:notes"] = true, true, true
		if code := r.run("auto"); code != engine.ExitAttention {
			t.Fatalf("%s: exit %d\n%s", first, code, r.out)
		}
		r.alerted("could not be started again")
		r.alerted(map[string]string{"hooks": "deploy hook failed", "backup-set": "backup set", "switch": "could not switch"}[first])
		cur, err := r.j.Current()
		if err != nil || cur != nil {
			t.Fatalf("%s: the record is %+v %v", first, cur, err)
		}
		if r.h.S.Page["notes"] != "alerted" || len(r.snapshots()) != 1 || r.version() != "1" {
			t.Fatalf("%s: page %v snapshots %v data %s", first, r.h.S.Page, r.snapshots(), r.version())
		}
		delete(r.h.S.Fail, first)
		delete(r.h.S.Fail, "resume")
		delete(r.h.S.Fail, "up:notes")
		if code := r.run("deploy"); code != engine.ExitOK {
			t.Fatalf("%s: the next run: exit %d\n%s", first, code, r.out)
		}
		r.served(notesV2, "2")
	}
}

// Caddy refuses once. The ledger still says that the update is unfinished, so
// the next run opens the page.
func TestAPageThatCaddyDidNotOpenIsOpenedLater(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: addColumn})
	r.h.S.Fail["open"] = true
	if code := r.run("auto"); code != engine.ExitLiveNotRolledBack {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	if !r.h.S.Closed["notes"] || r.ledger().Pending == nil {
		t.Fatalf("closed %v ledger %+v", r.h.S.Closed, r.ledger())
	}
	delete(r.h.S.Fail, "open")
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("the next run: exit %d\n%s", code, r.out)
	}
	r.served(notesV2, "2")
	if r.ledger().Pending != nil {
		t.Fatalf("ledger %+v", r.ledger())
	}
}

// A corrected version without a fingerprint is judged by its health check, and
// no version is taken to read its data afterwards.
func TestAVersionWithNoLabelOpensAClosedPage(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: addColumn, Fails: "live-start"})
	if code := r.run("auto"); code != engine.ExitLiveNotRolledBack {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.h.S.Apps[notesV3] = &fake.App{Version: 2, Labels: map[string]string{}}
	nextRelease(r, func(m map[string]fake.Svc) {
		m["notes"] = fake.Svc{Image: notesV3, Volumes: map[string]string{"/data": "notes"}}
	})
	if code := r.run("auto"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.served(notesV3, "2")
	if led := r.ledger(); led.Pending != nil || led.Now() != "unknown" {
		t.Fatalf("ledger %+v", led)
	}
}

// The alert names a table only by a name that cannot be read as anything else.
func TestAnUnusualNameStaysOutOfTheAlert(t *testing.T) {
	const name = "odd\n\nname `x`"
	r := notesRig(t, fake.App{Migrate: `DROP TABLE "` + name + `"`})
	out, err := exec.Command("/usr/bin/python3", "-I", "-c", `import sqlite3,sys
d=sqlite3.connect(sys.argv[1]); q='"'+sys.argv[2]+'"'; d.execute(f'CREATE TABLE {q}(a)'); d.execute(f'INSERT INTO {q} VALUES (1)'); d.commit()`,
		filepath.Join(r.h.VolumePath("deploy_notes"), "app.db"), name).CombinedOutput()
	if err != nil {
		t.Fatalf("%v %s", err, out)
	}
	if code := r.run("auto"); code != engine.ExitHeld {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.served(notesV1, "1")
	r.alerted("would remove a table with an unusual name, which holds 1 row")
	if all := strings.Join(r.h.S.Bodies, "\n") + r.out.String(); strings.Contains(all, "odd") || strings.Contains(all, "`x`") {
		t.Fatalf("the name was shown:\n%s", all)
	}
}

// The release to go back to is older than an opening that a stopped deploy
// made. The plan of the later deploy does not show it, and the ledger does.
func TestNoRollbackPastAnOpening(t *testing.T) {
	for kind, newRig := range map[string]func(*testing.T, fake.App) *rig{"": notesRig, ", with no fingerprint": vendorRig} {
		t.Run("the update opened in the deploy that fails"+kind, func(t *testing.T) {
			r := newRig(t, fake.App{Migrate: addColumn})
			onlyNotesChanges(r)
			r.h.S.Fail["hooks"] = true
			if code := r.run("auto"); code != engine.ExitFailed {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			delete(r.h.S.Fail, "hooks")
			neverServed(r)
			c := nextRelease(r, func(m map[string]fake.Svc) {
				s := m["api"]
				s.Image = "api@sha256:03"
				m["api"] = s
			})
			r.h.S.Fail["probes:"+fake.Dir(c)] = true
			if code := r.run("auto"); code != engine.ExitLiveNotRolledBack {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			r.served(notesV2, "2")
			if r.h.S.Hold != c {
				t.Fatalf("hold %q", r.h.S.Hold)
			}
		})
		t.Run("the release that opened it is gone"+kind, func(t *testing.T) {
			r := newRig(t, fake.App{Migrate: addColumn})
			onlyNotesChanges(r)
			if code := r.run("auto"); code != engine.ExitOK {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			neverServed(r)
			c := nextRelease(r, func(m map[string]fake.Svc) {
				s := m["api"]
				s.Image = "api@sha256:03"
				m["api"] = s
			})
			r.h.S.Fail["probes:"+fake.Dir(c)] = true
			if code := r.run("auto"); code != engine.ExitLiveNotRolledBack {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			r.served(notesV2, "2")
			if !strings.Contains(r.out.String(), "is not known to read the form") {
				t.Fatalf("%s", r.out)
			}
		})
	}
	t.Run("a corrected version of the same data", func(t *testing.T) {
		r := notesRig(t, fake.App{Migrate: addColumn, Fails: "live-start"})
		onlyNotesChanges(r)
		if code := r.run("auto"); code != engine.ExitLiveNotRolledBack {
			t.Fatalf("exit %d\n%s", code, r.out)
		}
		neverServed(r)
		r.h.S.Apps[notesV3] = &fake.App{Version: 2, Labels: labels()}
		c := nextRelease(r, func(m map[string]fake.Svc) {
			m["notes"] = fake.Svc{Image: notesV3, Volumes: map[string]string{"/data": "notes"}}
		})
		r.h.S.Fail["probes:"+fake.Dir(c)] = true
		if code := r.run("auto"); code != engine.ExitLiveNotRolledBack {
			t.Fatalf("exit %d\n%s", code, r.out)
		}
		r.served(notesV3, "2")
	})
}

// An app that has never said in which form it keeps its data, and cannot be
// tried on a copy, waits for a person.
func TestAFirstLabelWithoutARehearsalWaits(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: addColumn})
	noRehearsal(r)
	r.h.S.Apps[notesV1].Labels = map[string]string{}
	if code := r.run("auto"); code != engine.ExitHeld {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.served(notesV1, "1")
	r.alerted("does not say in which form it keeps its data")
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("by a person: exit %d\n%s", code, r.out)
	}
	r.served(notesV2, "2")
}

// ---- the gateway -----------------------------------------------------------

func gatewayRig(h *fake.Host, dir string, before map[string]string) {
	fake.Notes(h, dir, fake.App{Migrate: addColumn})
	onlyNotesChanges(&rig{h: h})
	h.S.Apps[notesV1].Labels = before
	before["org.backbar.gateway.build"] = "standard"
	h.S.Apps[notesV2].Labels["org.backbar.gateway.build"] = "standard"
}

// The gateway's data changes only when a person deploys it, and a snapshot of
// it is taken first, with the gateway stopped.
func TestAGatewayUpdateWaitsAndKeepsItsData(t *testing.T) {
	for name, before := range map[string]map[string]string{
		"another value": {appdata.LabelData: fake.Value("1")},
		"no label":      {},
	} {
		t.Run(name, func(t *testing.T) {
			r := newRig(t)
			gatewayRig(r.h, r.dir, before)
			if code := r.run("auto"); code != engine.ExitHeld {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			r.served(notesV1, "1")
			if len(r.snapshots()) > 0 {
				t.Fatal("an unattended deploy stopped the gateway")
			}
			if code := r.run("deploy"); code != engine.ExitOK {
				t.Fatalf("by a person: exit %d\n%s", code, r.out)
			}
			r.served(notesV2, "2")
			log := strings.Join(r.h.S.Log, "\n")
			if len(r.snapshots()) != 1 || strings.Contains(log, "close ") || !strings.Contains(log, "halt deploy-notes-1\nresume deploy-notes-1") {
				t.Fatalf("snapshots %v\n%s", r.snapshots(), log)
			}
			kept := filepath.Join(r.dir, "docker", "backbar-snapshots", r.snapshots()[0], "volumes", "deploy_notes", "app.db")
			out, err := exec.Command("/usr/bin/python3", "-I", "-c", `import sqlite3,sys
print(sqlite3.connect(sys.argv[1]).execute("PRAGMA user_version").fetchone()[0])`, kept).CombinedOutput()
			if err != nil || strings.TrimSpace(string(out)) != "1" {
				t.Fatalf("the snapshot holds %s %v", out, err)
			}
		})
	}
}

func TestAGatewayWithNoRoomForASnapshotStays(t *testing.T) {
	r := newRig(t)
	gatewayRig(r.h, r.dir, map[string]string{appdata.LabelData: fake.Value("1")})
	r.h.S.DiskFree = 1<<30 + 1000
	if code := r.run("deploy"); code != engine.ExitHeld {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.served(notesV1, "1")
	r.alerted("no room to keep a copy")
}

// A person's deploy of the gateway stopped after its switch, so the live
// release already names the new image. An unattended one still waits.
func TestAGatewayAfterAStoppedDeployStillWaits(t *testing.T) {
	r := newRig(t)
	gatewayRig(r.h, r.dir, map[string]string{appdata.LabelData: fake.Value("1")})
	r.h.S.Fail["hooks"] = true
	if code := r.run("deploy"); code != engine.ExitFailed {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.served(notesV1, "1")
	delete(r.h.S.Fail, "hooks")
	nextRelease(r, func(m map[string]fake.Svc) {
		s := m["api"]
		s.Image = "api@sha256:03"
		m["api"] = s
	})
	if code := r.run("auto"); code != engine.ExitHeld {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.served(notesV1, "1")
}

// Both releases name the new image, and only the container is older; or there is
// no container, and only the last completed release says what the data is.
func TestAGatewayIsJudgedByWhatRanLast(t *testing.T) {
	for name, setup := range map[string]func(*rig){
		"the container is older": func(r *rig) { r.h.S.LastDeployed = B },
		"it has no container":    func(r *rig) { delete(r.h.S.Containers, "deploy-notes-1") },
	} {
		t.Run(name, func(t *testing.T) {
			r := newRig(t)
			gatewayRig(r.h, r.dir, map[string]string{appdata.LabelData: fake.Value("1")})
			r.h.S.Link = fake.Dir(B)
			r.h.S.History = append(r.h.S.History, fake.Dir(B))
			nextRelease(r, func(m map[string]fake.Svc) {
				s := m["api"]
				s.Image = "api@sha256:03"
				m["api"] = s
			})
			setup(r)
			r.h.Save()
			if code := r.run("auto"); code != engine.ExitHeld {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			word := ""
			if name == "it has no container" { // nothing says where its data is
				word = r.h.S.Tip
			}
			if !r.h.S.HoldMigration || r.version() != "1" {
				t.Fatalf("hold %q for a migration %v, data %s", r.h.S.Hold, r.h.S.HoldMigration, r.version())
			}
			if code := r.engine().Run(engine.Options{Action: "deploy", NoSnapshot: word, NoSnapshotOf: []string{"notes"}}); code != engine.ExitOK {
				t.Fatalf("by a person: exit %d\n%s", code, r.out)
			}
			r.served(notesV2, "2")
		})
	}
}

func TestCrashDuringAGatewayUpdate(t *testing.T) {
	runCrashScenario(t, scenario{
		name: "gateway update",
		setup: func(h *fake.Host) {
			gatewayRig(h, filepath.Dir(h.Path), map[string]string{appdata.LabelData: fake.Value("1")})
		},
		check: func(t *testing.T, h *fake.Host, code int, out string) {
			nothingLost(t, h, out)
			r := &rig{t: t, h: h}
			if c := h.S.Containers["deploy-notes-1"]; code != engine.ExitOK || c.Image != notesV2 || !c.Running || r.version() != "2" {
				t.Fatalf("exit %d %+v data %s\n%s", code, c, r.version(), out)
			}
		},
	})
}

// ---- what cannot be written, and who else uses the data --------------------

// The new version must not start unless the journal says that it is about to.
func TestAnOpeningThatIsNotRecordedDoesNotHappen(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: addColumn})
	var back func()
	e := r.engine()
	e.CrashPoint = func(p string) {
		if p == "hooks" { // the last record before the opening
			back = r.away(filepath.Join(r.dir, "journal"))
		}
	}
	code := e.Run(engine.Options{Action: "auto"})
	back()
	if code != engine.ExitAttention {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	if !r.h.S.Closed["notes"] || slices.Contains(r.h.S.OpenedOn, notesV2) {
		t.Fatalf("closed %v opened on %v\n%s", r.h.S.Closed, r.h.S.OpenedOn, r.out)
	}
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("the next run: exit %d\n%s", code, r.out)
	}
	r.served(notesV2, "2")
}

// The ledger cannot be written, so this run's record is all that says which
// data the app has. It stays the current one until a run writes the ledger.
func TestALedgerThatCannotBeWrittenKeepsTheRecordOpen(t *testing.T) {
	for name, c := range map[string]struct {
		app    fake.App
		data   string
		closed bool
	}{
		"before the new version starts": {fake.App{Migrate: addColumn}, "2", true},
		"after an ordinary swap":        {fake.App{Version: 1, Labels: map[string]string{appdata.LabelData: fake.Value("1")}}, "1", false},
	} {
		t.Run(name, func(t *testing.T) {
			r := notesRig(t, c.app)
			dir := filepath.Join(r.dir, "appdata")
			if err := os.MkdirAll(dir, 0o700); err != nil {
				t.Fatal(err)
			}
			var back func()
			e := r.engine()
			e.CrashPoint = func(p string) {
				if p == "hooks" {
					back = r.away(dir)
				}
			}
			code := e.Run(engine.Options{Action: "auto"})
			back()
			if code != engine.ExitAttention {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			r.alerted("could not write down")
			if cur, err := r.j.Current(); err != nil || cur == nil {
				t.Fatalf("the record was closed: %v", err)
			}
			if r.h.S.Closed["notes"] != c.closed || r.version() != c.data {
				t.Fatalf("closed %v data %s\n%s", r.h.S.Closed, r.version(), r.out)
			}
			if code := r.run("deploy"); code != engine.ExitOK {
				t.Fatalf("the next run: exit %d\n%s", code, r.out)
			}
			r.served(notesV2, c.data)
			if led := r.ledger(); led.Pending != nil || led.Now() != fake.Value(c.data) {
				t.Fatalf("ledger %+v", led)
			}
		})
	}
}

// Something else that uses the volume stops the copy, and the way back.
func TestTheVolumeMustBeUnused(t *testing.T) {
	visitor := func(r *rig, at string) *engine.Engine {
		e := r.engine()
		e.CrashPoint = func(p string) {
			if p == at {
				r.h.S.Containers["visitor"] = &fake.Ctr{Name: "visitor", Service: "visitor", Running: true, Volumes: map[string]string{"/elsewhere": "deploy_notes"}}
			}
		}
		return e
	}
	r := notesRig(t, fake.App{Migrate: addColumn})
	if code := visitor(r, "safe:notes:stopping").Run(engine.Options{Action: "auto"}); code != engine.ExitHeld {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.alerted("visitor is still running and uses the volume")
	r.served(notesV1, "1")
	if len(r.snapshots()) > 0 {
		t.Fatalf("a copy was made: %v", r.snapshots())
	}

	r = notesRig(t, fake.App{Migrate: addColumn, Fails: "live-check"})
	if code := visitor(r, "safe:notes:restoring").Run(engine.Options{Action: "auto"}); code != engine.ExitAttention {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.alerted("visitor is still running and uses the volume")
	if !r.h.S.Closed["notes"] || r.version() != "2" || len(r.snapshots()) != 1 {
		t.Fatalf("closed %v data %s snapshots %v", r.h.S.Closed, r.version(), r.snapshots())
	}
	delete(r.h.S.Containers, "visitor")
	r.run("auto")
	r.served(notesV1, "1")
}

func TestTheTimerRemovesWhatAnInterruptedRunLeft(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: addColumn})
	e := r.engine()
	for _, n := range []string{"work-20261223T000000Z-0123abcd--notes", "20261223T000000Z-0123abcd--notes.partial"} {
		if err := os.MkdirAll(filepath.Join(e.Snapshots.Root, n, "volumes"), 0o700); err != nil {
			t.Fatal(err)
		}
	}
	e.ExpireSnapshots()
	if len(r.snapshots()) > 0 {
		t.Fatalf("left %v", r.snapshots())
	}
}

// onceChecking changes the host while the new version checks the live data.
func onceChecking(r *rig, do func()) *engine.Engine {
	e := r.engine()
	e.CrashPoint = func(p string) {
		if p == "safe:notes:checking" {
			do()
		}
	}
	return e
}

// A container that has only just started has not shown that it runs.
func TestAPreviousVersionThatStopsIsNotServing(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: addColumn, Fails: "live-check"})
	onlyNotesChanges(r)
	e := onceChecking(r, func() { r.h.S.Apps[notesV1].ExitsAfterSec = 3 })
	if code := e.Run(engine.Options{Action: "auto"}); code != engine.ExitAttention {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.alerted("did not come up")
	r.alerted("stays closed")
	if !r.h.S.Closed["notes"] || len(r.snapshots()) != 1 || r.version() != "1" {
		t.Fatalf("closed %v, snapshots %v, data %s", r.h.S.Closed, r.snapshots(), r.version())
	}
	if strings.Contains(r.out.String(), "serving again") {
		t.Fatalf("it was called serving\n%s", r.out)
	}
	if rec, err := r.engine().J.Current(); err != nil || rec != nil {
		t.Fatalf("the run is still unfinished: %v %v", rec, err)
	}
	nothingLost(t, r.h, r.out.String())
}

func TestAPreviousVersionWithNoHealthcheckServesAgain(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: addColumn, Fails: "live-check"})
	onlyNotesChanges(r)
	e := onceChecking(r, func() { r.h.S.Apps[notesV1].ExitsAfterSec = 1 << 40 })
	if code := e.Run(engine.Options{Action: "auto"}); code != engine.ExitHeld {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.served(notesV1, "1")
}

// A healthcheck that has not answered says nothing yet, and may take longer
// than a container without one.
func TestAPreviousVersionIsWaitedForUntilItsHealthcheckAnswers(t *testing.T) {
	for after, want := range map[int64]int{60: engine.ExitHeld, 1 << 40: engine.ExitAttention} {
		r := notesRig(t, fake.App{Migrate: addColumn, Fails: "live-check"})
		onlyNotesChanges(r)
		e := onceChecking(r, func() { r.h.S.Apps[notesV1].HealthAfterSec = after })
		if code := e.Run(engine.Options{Action: "auto"}); code != want {
			t.Fatalf("after %d s: exit %d\n%s", after, code, r.out)
		}
		if closed := r.h.S.Closed["notes"]; closed != (want == engine.ExitAttention) {
			t.Fatalf("after %d s: closed %v\n%s", after, closed, r.out)
		}
	}
}

// One app whose previous version cannot start again blocks nothing else.
func TestAContainerThatCannotStartIsMadeAgain(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: addColumn, Fails: "live-check"})
	onlyNotesChanges(r)
	r.h.S.Fail["resume"] = true
	if code := r.run("auto"); code != engine.ExitHeld {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.served(notesV1, "1")
	nothingLost(t, r.h, r.out.String())
}

func TestAnAppThatStaysDownBlocksNoOther(t *testing.T) {
	for name, next := range map[string]func(*rig) int{
		"a correction": func(r *rig) int {
			r.h.S.Apps[notesV3] = &fake.App{Version: 2, Migrate: addColumn, Labels: labels()}
			nextRelease(r, func(m map[string]fake.Svc) {
				m["notes"] = fake.Svc{Image: notesV3, Volumes: map[string]string{"/data": "notes"}}
			})
			return r.run("auto")
		},
		"the same release, by a person": func(r *rig) int {
			r.h.S.Apps[notesV2].Fails = ""
			return r.run("deploy")
		},
	} {
		t.Run(name, func(t *testing.T) {
			r := notesRig(t, fake.App{Migrate: addColumn, Fails: "live-check"})
			onlyNotesChanges(r)
			r.h.S.Fail["resume"], r.h.S.Fail["up:notes"] = true, true
			if code := r.run("auto"); code != engine.ExitAttention {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			delete(r.h.S.Fail, "resume")
			delete(r.h.S.Fail, "up:notes")
			if code := next(r); code != engine.ExitOK {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			if r.version() != "2" || r.h.S.Closed["notes"] {
				t.Fatalf("data %s, closed %v\n%s", r.version(), r.h.S.Closed, r.out)
			}
		})
	}
}

func TestAPersonMayTryAgainAfterTwoInterruptions(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: addColumn})
	twoInterruptedAttempts(t, r)
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.served(notesV2, "2")
}

func TestDataThatMovesWaitsForAPerson(t *testing.T) {
	for name, c := range map[string]struct {
		setup func(*rig, map[string]fake.Svc)
		says  string
		kept  int // snapshots after a person's deploy, or -1 when it is refused
	}{
		"a service with a new name": {func(_ *rig, m map[string]fake.Svc) {
			m["notebook"] = m["notes"]
			delete(m, "notes")
		}, "another service, notes, kept its data in", 1},
		"a volume given to another service": {func(_ *rig, m map[string]fake.Svc) {
			s := m["api"]
			s.Volumes = map[string]string{"/data": "notes"}
			m["api"] = s
			delete(m, "notes")
		}, "another service, notes, kept its data in", 1},
		"a volume with a new name": {func(r *rig, m map[string]fake.Svc) {
			s := m["notes"]
			s.Volumes = map[string]string{"/data": "other"}
			m["notes"] = s
			fill(r.t, r.h.VolumePath("deploy_other"))
			if out, err := exec.Command("cp", "-R", r.h.VolumePath("deploy_notes")+"/.", r.h.VolumePath("deploy_other")).CombinedOutput(); err != nil {
				r.t.Fatal(string(out))
			}
		}, "no longer use the volume deploy_notes", 1},
		"a volume that has data already": {func(r *rig, m map[string]fake.Svc) {
			fill(r.t, r.h.VolumePath("deploy_old"))
			m["fresh"] = fake.Svc{Image: "fresh@sha256:01", Volumes: map[string]string{"/data": "old"}}
		}, "deploy_old, which already holds data", 2},
		"a folder that has data already": {func(r *rig, m map[string]fake.Svc) {
			dir := filepath.Join(r.dir, "srv")
			fill(r.t, dir)
			s := m["notes"]
			s.Mounts = []string{dir}
			m["notes"] = s
		}, "which already holds data", -1},
	} {
		t.Run(name, func(t *testing.T) {
			r := notesRig(t, fake.App{Migrate: addColumn})
			onlyNotesChanges(r)
			b := r.h.S.Releases[fake.Dir(B)]
			c.setup(r, b.Services)
			r.h.S.Dials = slices.DeleteFunc(r.h.S.Dials, func(d string) bool { return d == "notes:8080" && b.Services["notes"].Image == "" })
			r.h.Save()
			if code := r.run("auto"); code != engine.ExitHeld {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			r.alerted(c.says)
			r.served(notesV1, "1")
			if n := r.snapshots(); len(n) > 0 {
				t.Fatal(n)
			}
			if c.kept < 0 {
				r.alerted("so sudo vps-deploy refuses this release. To apply the release without that snapshot, run: sudo vps-deploy --no-snapshot=" + B + ":notes. The engine then copies what it can. For the rest, your last backup is the only copy from before the update, so check first that the last backup is recent.")
				r.neverSays("apply the update with")
			} else {
				r.alerted("apply the update with: sudo vps-deploy")
				r.neverSays("--no-snapshot")
			}
			code := r.run("deploy")
			if c.kept < 0 {
				if code != engine.ExitHeld {
					t.Fatalf("exit %d\n%s", code, r.out)
				}
				r.alerted("not an ordinary Docker volume")
				r.alerted("so sudo vps-deploy refuses this release again. To apply the release without that snapshot, run: sudo vps-deploy --no-snapshot=" + B + ":notes. The engine then copies what it can. For the rest, your last backup is the only copy from before the update, so check first that the last backup is recent.")
				r.neverSays("To try the same release again")
				r.served(notesV1, "1")
				if code := r.engine().Run(engine.Options{Action: "deploy", NoSnapshot: B, NoSnapshotOf: []string{"notes"}}); code != engine.ExitOK {
					t.Fatalf("without a snapshot: exit %d\n%s", code, r.out)
				}
				return
			}
			if code != engine.ExitOK || len(r.snapshots()) != c.kept {
				t.Fatalf("exit %d, snapshots %v\n%s", code, r.snapshots(), r.out)
			}
			if len(r.h.S.Violations) > 0 {
				t.Fatal(r.h.S.Violations)
			}
		})
	}
}

func fill(t *testing.T, dir string) {
	t.Helper()
	if err := os.MkdirAll(dir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "file"), []byte("x"), 0o644); err != nil {
		t.Fatal(err)
	}
}

// After a failure, the release with the old name does not start on data that
// the service with the new name has changed.
func TestARenamedServiceDoesNotGoBackByItself(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: addColumn})
	onlyNotesChanges(r)
	b := r.h.S.Releases[fake.Dir(B)]
	b.Services["notebook"] = b.Services["notes"]
	delete(b.Services, "notes")
	r.h.S.Fail["probes:"+fake.Dir(B)] = true
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitLiveNotRolledBack {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	if r.version() != "2" || len(r.snapshots()) != 1 || len(r.h.S.Violations) > 0 {
		t.Fatalf("data %s, snapshots %v, violations %v", r.version(), r.snapshots(), r.h.S.Violations)
	}
}

func TestDataGivenToAnUnchangedServiceDoesNotGoBack(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: addColumn})
	onlyNotesChanges(r)
	b := r.h.S.Releases[fake.Dir(B)]
	api := b.Services["api"]
	api.Volumes = map[string]string{"/data": "notes"}
	b.Services["api"] = api
	delete(b.Services, "notes")
	r.h.S.Dials = slices.DeleteFunc(r.h.S.Dials, func(d string) bool { return d == "notes:8080" })
	r.h.S.Fail["probes:"+fake.Dir(B)] = true
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitLiveNotRolledBack {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
}

// Nothing stops when two containers use the data, because a copy made under one
// of them would not be whole.
func TestDataThatTwoContainersUseStaysWhereItIs(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: addColumn})
	onlyNotesChanges(r)
	b := r.h.S.Releases[fake.Dir(B)]
	b.Services["notebook"] = b.Services["notes"]
	delete(b.Services, "notes")
	r.h.S.Containers["deploy-worker-1"] = &fake.Ctr{Name: "deploy-worker-1", Service: "worker", Image: "worker@sha256:01", Running: true, Ready: true, Restart: "unless-stopped", Volumes: map[string]string{"/data": "deploy_notes"}}
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitHeld || len(r.snapshots()) > 0 {
		t.Fatalf("exit %d, snapshots %v\n%s", code, r.snapshots(), r.out)
	}
	r.alerted("are using the volume deploy_notes")
}

func TestAnEmptyVolumeIsNotData(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: addColumn})
	onlyNotesChanges(r)
	r.h.S.Releases[fake.Dir(B)].Services["fresh"] = fake.Svc{Image: "fresh@sha256:01", Volumes: map[string]string{"/data": "new"}}
	r.h.Save()
	if code := r.run("auto"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
}

// Several updates may open and fail. The data from before the first is what
// people last used.
func TestTheSnapshotFromBeforeTheFirstOpeningStays(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: addColumn, Fails: "live-start"})
	onlyNotesChanges(r)
	r.run("auto")
	first := r.snapshots()[0]
	last := B
	for i := 3; i < 7; i++ {
		img, n := fmt.Sprintf("notes@sha256:1%d", i), fmt.Sprint(i)
		r.h.S.Apps[img] = &fake.App{Version: i, Migrate: "CREATE TABLE extra" + n + "(a)", Fails: "live-start", Labels: map[string]string{appdata.LabelData: fake.Value(n)}}
		rel := *r.h.S.Releases[fake.Dir(last)]
		rel.Commit, rel.Services = strings.Repeat(string(rune('a'+i-1)), 40), maps.Clone(rel.Services)
		rel.Services["notes"] = fake.Svc{Image: img, Volumes: map[string]string{"/data": "notes"}}
		r.h.AddRelease(&rel)
		r.h.S.Ancestors[rel.Commit] = append([]string{last}, r.h.S.Ancestors[last]...)
		r.h.S.Tip, last = rel.Commit, rel.Commit
		if code := r.run("auto"); code != engine.ExitLiveNotRolledBack {
			t.Fatalf("exit %d\n%s", code, r.out)
		}
		r.alerted(first)
	}
	e := r.engine()
	e.C.SnapshotAge = 0
	e.ExpireSnapshots()
	if got := r.snapshots(); len(got) != 1 || got[0] != first {
		t.Fatalf("%v, not %s", got, first)
	}
}

func TestAGatewayWithNoContainerKeepsItsData(t *testing.T) {
	r := newRig(t)
	gatewayRig(r.h, r.dir, map[string]string{appdata.LabelData: fake.Value("1")})
	delete(r.h.S.Containers, "deploy-notes-1")
	r.h.Save()
	if code := r.run("auto"); code != engine.ExitHeld {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	if code := r.run("deploy"); code != engine.ExitOK || len(r.snapshots()) != 1 {
		t.Fatalf("exit %d, snapshots %v\n%s", code, r.snapshots(), r.out)
	}
}

func TestAGatewayThatLosesItsLabelWaits(t *testing.T) {
	r := newRig(t)
	gatewayRig(r.h, r.dir, map[string]string{appdata.LabelData: fake.Value("1")})
	delete(r.h.S.Apps[notesV2].Labels, appdata.LabelData)
	if code := r.run("auto"); code != engine.ExitHeld {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	if code := r.run("deploy"); code != engine.ExitOK || len(r.snapshots()) != 1 {
		t.Fatalf("exit %d, snapshots %v\n%s", code, r.snapshots(), r.out)
	}
}

// A keeps the data in one form. B changes it, and stopped before the app
// changed, so no record names it. C is another build in A's form, and does not
// come up: B may not be started in its place.
func TestTheOtherEarlierReleaseCounts(t *testing.T) {
	for _, gateway := range []bool{true, false} {
		for _, skipped := range []bool{true, false} {
			r := newRig(t)
			before := map[string]string{appdata.LabelData: fake.Value("1")}
			if gateway {
				gatewayRig(r.h, r.dir, before)
			} else {
				fake.Notes(r.h, r.dir, fake.App{Migrate: addColumn})
				onlyNotesChanges(r)
			}
			r.h.S.Fail["hooks"] = true
			r.run("deploy")
			delete(r.h.S.Fail, "hooks")
			if skipped {
				neverServed(r)
			}
			r.h.S.Apps[notesV3] = &fake.App{Version: 1, Fails: "live-start", Labels: before}
			nextRelease(r, func(x map[string]fake.Svc) {
				x["notes"] = fake.Svc{Image: notesV3, Volumes: map[string]string{"/data": "notes"}}
			})
			r.run("auto")
			if img := r.h.S.Containers["deploy-notes-1"].Image; img != notesV3 || r.version() != "1" || len(r.h.S.Violations) > 0 {
				t.Fatalf("gateway %v, skipped %v: %s runs on data %s; %v\n%s", gateway, skipped, img, r.version(), r.h.S.Violations, r.out)
			}
		}
	}
}

// B gives the data to a service with a new name, and stops before it gets
// there. C, which says the same, has not been approved by anybody.
func TestARenameThatStoppedStillWaits(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: addColumn})
	onlyNotesChanges(r)
	b := r.h.S.Releases[fake.Dir(B)]
	b.Services["notebook"] = b.Services["notes"]
	delete(b.Services, "notes")
	r.h.S.Fail["hooks"] = true
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitFailed {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	delete(r.h.S.Fail, "hooks")
	nextRelease(r, func(map[string]fake.Svc) {})
	if code := r.run("auto"); code != engine.ExitHeld || r.version() != "1" {
		t.Fatalf("exit %d, data %s\n%s", code, r.version(), r.out)
	}
	r.alerted("another service, notes, kept its data in")
}

// staysDown is an update that is put back, after which the previous version
// does not come up.
func staysDown(h *fake.Host) {
	fake.Notes(h, filepath.Dir(h.Path), fake.App{Migrate: addColumn, Fails: "live-check"})
	onlyNotesChanges(&rig{h: h})
	h.S.Fail["resume"], h.S.Fail["up:notes"] = true, true
}

const notRunning = "Deploy needs you: an app is not running"

func killedAt(r *rig, point string) {
	r.t.Helper()
	hit := false
	e := r.engine()
	e.CrashPoint = func(p string) {
		if p == point {
			hit = true
			panic("killed")
		}
	}
	func() {
		defer func() { _ = recover() }()
		e.Run(engine.Options{Action: "auto"})
	}()
	if !hit {
		r.t.Fatalf("the run never reached %s\n%s", point, r.out)
	}
}

// Wherever a run is killed, a person is told of an app that is down.
func TestCrashWhenThePreviousVersionStaysDown(t *testing.T) {
	for _, then := range []string{"deploy", "auto"} {
		told := 0
		defer func() {
			if told < 5 {
				t.Errorf("only %d runs ended with the app down", told)
			}
		}()
		runCrashScenario(t, scenario{
			name: "stays down, then " + then, then: then, setup: staysDown,
			check: func(t *testing.T, h *fake.Host, _ int, out string) {
				r := &rig{t: t, h: h}
				nothingLost(t, h, out)
				if c := h.S.Containers["deploy-notes-1"]; c == nil || !c.Running || !c.Ready {
					told++
					if !slices.Contains(h.S.Notifications, notRunning) || h.S.Closed["notes"] && h.S.Page["notes"] != "alerted" {
						t.Fatalf("alerts %q, page %q\n%s", h.S.Notifications, h.S.Page["notes"], out)
					}
				}
				for _, b := range h.S.Bodies {
					if strings.Contains(b, "The running version and its data have not changed") {
						t.Fatalf("%q\n%s", b, out)
					}
				}
				if r.version() != "1" {
					t.Fatalf("data %s", r.version())
				}
			},
		})
	}
}

// An update that is refused says that the app was already down, whether its
// container has stopped or runs and does not answer.
func TestAnAlertOfAnAppThatWasDown(t *testing.T) {
	for _, running := range []bool{true, false} {
		r := newRig(t)
		staysDown(r.h)
		if code := r.run("auto"); code != engine.ExitAttention {
			t.Fatalf("exit %d\n%s", code, r.out)
		}
		c := r.h.S.Containers["deploy-notes-1"]
		c.Running, c.Ready = running, false
		r.h.S.Apps[notesV2].Migrate = rewrites
		if code := r.run("deploy"); code != engine.ExitHeld {
			t.Fatalf("exit %d\n%s", code, r.out)
		}
		r.alerted("This deploy has changed nothing. These services were already down before it, and are still down: notes.")
		r.neverSays("The running version and its data have not changed")
	}
}

func TestReconcileTellsOfAnAppThatIsDown(t *testing.T) {
	for _, sent := range []bool{true, false} {
		for _, point := range []string{"safe:notes:restored", "down:noted", "down:told"} {
			r := newRig(t)
			staysDown(r.h)
			killedAt(r, point)
			before := len(r.h.S.Notifications)
			r.h.S.Fail["notify"] = !sent
			// An alert that cannot be sent stops nothing.
			if code := r.engine().Reconcile(); code != engine.ExitOK {
				t.Fatalf("%s: exit %d\n%s", point, code, r.out)
			}
			page := map[bool]string{true: "alerted", false: "stopped"}[sent]
			if !slices.Contains(r.h.S.Notifications[before:], notRunning) || r.h.S.Page["notes"] != page || r.last().Safe["notes"].Phase != journal.Returned {
				t.Fatalf("%s: alerts %q page %q %+v", point, r.h.S.Notifications[before:], r.h.S.Page["notes"], r.last().Safe["notes"])
			}
			r.alerted("the data of notes is as it was before its update, and its previous version did not come up")
			r.alerted("stopped at activate without finishing")
			r.neverSays("stopped at interrupted")
		}
	}
}

// One service that cannot be put back keeps no other from its way back, or
// from its alert.
func TestAStuckServiceHidesNoOther(t *testing.T) {
	for _, up := range []bool{true, false} {
		stuckBesideNotes(t, up)
	}
}

func stuckBesideNotes(t *testing.T, up bool) {
	t.Helper()
	r := newRig(t)
	staysDown(r.h)
	killedAt(r, "safe:notes:restoring")
	if up {
		r.h.S.Fail = map[string]bool{}
	}
	rec, err := r.j.Current()
	if err != nil {
		t.Fatal(err)
	}
	r.h.S.Closed["api"] = true
	rec.AddSafe(&journal.Safe{Service: "api", Phase: journal.Checking, Snapshot: "none"})
	if err := r.j.Save(rec); err != nil {
		t.Fatal(err)
	}
	left := filepath.Join(r.engine().Snapshots.Root, "work-left")
	if err := os.Mkdir(left, 0o700); err != nil {
		t.Fatal(err)
	}
	if code := r.engine().Reconcile(); code != engine.ExitAttention {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	// Nothing is cleared away while a service is stuck.
	if _, err := os.Stat(left); err != nil {
		t.Fatal(err)
	}
	if up {
		r.served(notesV1, "1")
		r.neverSays(notRunning)
	} else {
		r.alerted(notRunning)
		if r.h.S.Page["notes"] != "alerted" {
			t.Fatalf("page %q", r.h.S.Page["notes"])
		}
	}
	r.alerted("api could not be put back as it was before the update")
	if rec, _ = r.j.Current(); rec.Safe["notes"].Phase != journal.Returned || rec.Safe["api"].Phase == journal.Returned {
		t.Fatalf("%+v %+v", rec.Safe["notes"], rec.Safe["api"])
	}
	// The record waits for a person now. The step it stopped at stays known.
	r.out.Reset()
	r.engine().Reconcile()
	if !strings.Contains(r.out.String(), "it stopped at activate.") {
		t.Fatal(r.out)
	}
}

// Without a trial, nothing is said of one, and an acceptance covers all.
func TestARefusalAndAnAcceptanceWithoutATrial(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: rewrites})
	noRehearsal(r)
	if code := r.run("auto"); code != engine.ExitHeld || r.last().Safe["notes"].NotRehearsed == "" {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.served(notesV1, "1")
	r.alerted("If the change is intended, accept it with: sudo vps-deploy --accept-data-changes=" + B)
	if code := r.engine().Run(engine.Options{Action: "deploy", AcceptData: B}); code != engine.ExitOK {
		t.Fatalf("accepted: exit %d\n%s", code, r.out)
	}
	r.served(notesV2, "2")
	r.neverSays("The trial on a copy")
	r.neverSays("in the trial")
}

// onLive is true in the live data and false in a copy.
const onLive = "(SELECT file FROM pragma_database_list WHERE name='main') NOT LIKE '%backbar-snapshots%'"

func TestMoreRowsThanTheTrialShowedAreReported(t *testing.T) {
	const title = "More rows changed than in the trial: notes"
	for name, c := range map[string]struct {
		migrate, says string
	}{
		"values":   {"UPDATE notes SET state='closed' WHERE id=1 OR id<42 AND " + onLive, "change state in 41 of 415 existing rows of notes (1 of 415 in the trial)"},
		"the same": {rewrites, ""},
	} {
		r := notesRig(t, fake.App{Migrate: c.migrate})
		if code := r.engine().Run(engine.Options{Action: "deploy", AcceptData: B}); code != engine.ExitOK {
			t.Fatalf("%s: exit %d\n%s", name, code, r.out)
		}
		r.served(notesV2, "2")
		if got := slices.Contains(r.h.S.Notifications, title); got != (c.says != "") {
			t.Fatalf("%s: %q", name, r.h.S.Notifications)
		}
		if c.says == "" {
			if !strings.Contains(r.out.String(), "accepted these changes for bbbbbbb: change state in 412 of 415 existing rows of notes (412 of 415 in the trial).") {
				t.Fatal(r.out)
			}
			continue
		}
		r.alerted(c.says)
		r.alerted("is in the snapshot " + r.last().Safe["notes"].Snapshot + ".")
		r.alerted("A person has accepted changes of this kind, so the server is going on with the update, and sends another alert if the update fails.")
		if n := len(r.h.S.Notifications); n != 1 {
			t.Fatalf("%q", r.h.S.Notifications)
		}
		if !strings.Contains(r.out.String(), "accepted these changes for bbbbbbb: "+c.says) {
			t.Fatal(r.out)
		}
	}
}

// The alert about more rows promises another one if the update fails, and that
// one comes, once, however the update fails.
func TestAFailureAfterTheAlertAboutMoreRowsIsTold(t *testing.T) {
	for name, set := range map[string]func(*rig){
		"the new version does not open": func(r *rig) { r.h.S.Fail["up:notes@"+fake.Dir(B)] = true },
		"another service does not":      func(r *rig) { r.h.S.Fail["up:api@"+fake.Dir(B)] = true },
		"it cannot be recorded":         func(r *rig) { r.h.S.Fail["record"] = true },
		"the sites do not answer":       func(r *rig) { r.h.S.Fail["probes:"+fake.Dir(B)] = true },
	} {
		t.Run(name, func(t *testing.T) {
			r := notesRig(t, fake.App{Migrate: "UPDATE notes SET state='closed' WHERE id=1 OR id<42 AND " + onLive})
			set(r)
			r.h.Save()
			if code := r.engine().Run(engine.Options{Action: "deploy", AcceptData: B}); code == engine.ExitOK {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			if n := r.h.S.Notifications; len(n) != 2 || n[0] != "More rows changed than in the trial: notes" {
				t.Fatalf("%q\n%s", n, r.out)
			}
		})
	}
}

// A change that no trial shows is refused each time, and no alert offers an
// acceptance that would not help.
func TestAChangeThatNoTrialShows(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: "UPDATE notes SET state='closed' WHERE " + onLive})
	for i, o := range []engine.Options{{Action: "auto"}, {Action: "deploy", AcceptData: B}, {Action: "deploy", AcceptData: B}} {
		if code := r.engine().Run(o); code != engine.ExitHeld || len(r.h.S.Bodies) != i+1 {
			t.Fatalf("run %d: exit %d\n%s", i, code, r.out)
		}
		r.served(notesV1, "1")
	}
	r.alerted("the update is refused again, and the app needs a corrected version")
	r.neverSays("--accept-data-changes")
}
