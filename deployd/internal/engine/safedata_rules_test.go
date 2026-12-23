package engine_test

import (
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
	"github.com/backbar-dev/machine/deployd/internal/plan"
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
// person: the alert, the page, the record and the snapshot all stay.
func TestAFailedWayBackIsNeverAnOrdinaryFailure(t *testing.T) {
	for _, first := range []string{"hooks", "backup-set", "switch"} {
		r := notesRig(t, fake.App{Migrate: addColumn})
		r.h.S.Fail[first], r.h.S.Fail["resume"] = true, true
		if code := r.run("auto"); code != engine.ExitAttention {
			t.Fatalf("%s: exit %d\n%s", first, code, r.out)
		}
		r.alerted("could not be put back")
		cur, err := r.j.Current()
		if err != nil || cur == nil || cur.State != journal.NeedsAttention {
			t.Fatalf("%s: the record is %+v %v", first, cur, err)
		}
		if r.h.S.Page["notes"] != "alerted" || len(r.snapshots()) != 1 || r.version() != "1" {
			t.Fatalf("%s: page %v snapshots %v data %s", first, r.h.S.Page, r.snapshots(), r.version())
		}
		delete(r.h.S.Fail, first)
		delete(r.h.S.Fail, "resume")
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
		m["notes"] = fake.Svc{Image: notesV3, Volumes: map[string]string{"/data": "notes"}, Labels: map[string]string{plan.LabelMigration: "compatible"}}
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
	r.alerted("remove 1 of 1 existing rows of a table with an unusual name")
	if all := strings.Join(r.h.S.Bodies, "\n") + r.out.String(); strings.Contains(all, "odd") || strings.Contains(all, "`x`") {
		t.Fatalf("the name was shown:\n%s", all)
	}
}

// The release to go back to is older than an opening that a stopped deploy
// made. The plan of the later deploy does not show it, and the ledger does.
func TestNoRollbackPastAnOpening(t *testing.T) {
	t.Run("the update opened in the deploy that fails", func(t *testing.T) {
		r := notesRig(t, fake.App{Migrate: addColumn})
		onlyNotesChanges(r)
		r.h.S.Fail["hooks"] = true
		if code := r.run("auto"); code != engine.ExitFailed {
			t.Fatalf("exit %d\n%s", code, r.out)
		}
		delete(r.h.S.Fail, "hooks")
		neverServed(r)
		c := nextRelease(r, func(m map[string]fake.Svc) {
			s := m["api"]
			s.Image, s.Labels = "api@sha256:03", map[string]string{plan.LabelMigration: "none"}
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
	t.Run("the release that opened it is gone", func(t *testing.T) {
		r := notesRig(t, fake.App{Migrate: addColumn})
		onlyNotesChanges(r)
		if code := r.run("auto"); code != engine.ExitOK {
			t.Fatalf("exit %d\n%s", code, r.out)
		}
		neverServed(r)
		c := nextRelease(r, func(m map[string]fake.Svc) {
			s := m["api"]
			s.Image, s.Labels = "api@sha256:03", map[string]string{plan.LabelMigration: "none"}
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
	for _, declared := range []string{"", "compatible"} {
		t.Run("a corrected version of the same data, declared "+declared, func(t *testing.T) {
			r := notesRig(t, fake.App{Migrate: addColumn, Fails: "live-start"})
			onlyNotesChanges(r)
			if code := r.run("auto"); code != engine.ExitLiveNotRolledBack {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			neverServed(r)
			r.h.S.Apps[notesV3] = &fake.App{Version: 2, Labels: labels()}
			c := nextRelease(r, func(m map[string]fake.Svc) {
				s := fake.Svc{Image: notesV3, Volumes: map[string]string{"/data": "notes"}}
				if declared != "" {
					s.Labels = map[string]string{plan.LabelMigration: declared}
				}
				m["notes"] = s
			})
			r.h.S.Fail["probes:"+fake.Dir(c)] = true
			if code := r.run("auto"); code != engine.ExitLiveNotRolledBack {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			r.served(notesV3, "2")
		})
	}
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
				s.Image, s.Labels = "api@sha256:03", map[string]string{plan.LabelMigration: "none"}
				m["api"] = s
			})
			setup(r)
			r.h.Save()
			if code := r.run("auto"); code != engine.ExitHeld {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			if !r.h.S.HoldMigration || r.version() != "1" {
				t.Fatalf("hold %q for a migration %v, data %s", r.h.S.Hold, r.h.S.HoldMigration, r.version())
			}
			if code := r.run("deploy"); code != engine.ExitOK {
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
