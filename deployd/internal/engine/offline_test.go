package engine_test

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/fake"
)

// A run is killed at each step, and neither the repository nor the registry
// answers the run that follows. No app stays closed or stopped for that, and the run after it, with
// contact, ends as if nothing had happened.
func TestAnInterruptedDeployIsFinishedWithoutTheRepository(t *testing.T) {
	for name, app := range map[string]fake.App{
		"data update":         {Migrate: addColumn},
		"live check fails":    {Migrate: addColumn, Fails: "live-check"},
		"new version is down": {Migrate: addColumn, Fails: "live-start"},
	} {
		setup := func(h *fake.Host) { fake.Notes(h, filepath.Dir(h.Path), app) }
		seen := map[string]bool{}
		for _, point := range crashPoints(t, scenario{setup: setup}) {
			if seen[point] {
				continue
			}
			seen[point] = true
			t.Run(name+"/"+strings.ReplaceAll(point, ":", "-"), func(t *testing.T) {
				r := newRig(t)
				setup(r.h)
				r.h.Save()
				cmd := exec.Command(os.Args[0], "-test.run=^TestCrashHelper$")
				cmd.Env = append(os.Environ(), "DEPLOYD_CRASH_HELPER=1", "DEPLOYD_DIR="+r.dir, "DEPLOYD_CRASH_AT="+point)
				_, _ = cmd.CombinedOutput()
				h, err := fake.Load(filepath.Join(r.dir, "host.json"))
				if err != nil {
					t.Fatal(err)
				}
				r.h = h
				link := h.S.Link
				r.h.S.Fail["release-offline"], r.h.S.Fail["pull"] = true, true
				code := r.engine().Run(engine.Options{Action: "auto"})
				nothingLost(t, r.h, r.out.String())
				_, unfinished := r.j.ConvergeNeeded()
				needsYou := false
				for _, title := range r.titles() {
					needsYou = needsYou || strings.HasPrefix(title, "Deploy needs you: notes did not open")
				}
				if r.h.S.Closed["notes"] && !needsYou {
					t.Fatalf("exit %d: notes is closed, and nobody was told\n%s", code, r.out)
				}
				if !r.h.S.Containers["deploy-notes-1"].Running && !needsYou {
					t.Fatalf("exit %d: notes is stopped, and nobody was told\n%s", code, r.out)
				}
				if code == engine.ExitNoContact && unfinished {
					t.Fatalf("the run left the deploy unfinished\n%s", r.out)
				}
				if r.h.S.Link != link {
					t.Fatalf("the run moved the link from %s to %s\n%s", link, r.h.S.Link, r.out)
				}
				if name != "data update" {
					return
				}
				delete(r.h.S.Fail, "release-offline")
				delete(r.h.S.Fail, "pull")
				if code := r.engine().Run(engine.Options{Action: "auto"}); code != engine.ExitOK {
					t.Fatalf("with contact: exit %d\n%s", code, r.out)
				}
				r.served(notesV2, "2")
			})
		}
	}
}

// A live release that no longer verifies is not brought up without contact.
func TestALiveReleaseThatDoesNotVerifyStaysAsItIs(t *testing.T) {
	r := newRig(t)
	fake.Notes(r.h, r.dir, fake.App{Migrate: addColumn})
	killedAt(r, "safe:notes:opening")
	r.h.S.Fail["release-offline"], r.h.S.Fail["recheck"] = true, true
	r.h.Save()
	if code := r.run("auto"); code != engine.ExitFailed || !strings.Contains(r.out.String(), "no longer verifies") {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
}

// A release that is rolled back without contact is held, so the next run with
// contact does not deploy it again, also when the rollback itself was killed.
func TestARollbackWithoutTheRepositoryHoldsTheCommit(t *testing.T) {
	for _, killed := range []bool{false, true} {
		for _, point := range []string{"switched", "hold", "hooks"} {
			r := newRig(t)
			killedAt(r, point)
			for _, k := range []string{"release-offline", "pull", "probes:" + fake.Dir(B)} {
				r.h.S.Fail[k] = true
			}
			r.h.Save()
			if killed {
				e := r.engine()
				e.CrashPoint = func(p string) {
					if p == "rollback-switched" {
						panic("killed")
					}
				}
				func() {
					defer func() {
						if recover() == nil {
							t.Fatalf("%s: the run did not reach the rollback\n%s", point, r.out)
						}
					}()
					e.Run(engine.Options{Action: "auto"})
				}()
			}
			want := engine.ExitRolledBack
			if killed {
				want = engine.ExitOK
			}
			if code := r.run("auto"); code != want || r.h.S.Link != fake.Dir(A) || r.h.S.Hold != B {
				t.Fatalf("%s, killed %v: exit %d link %s hold %q\n%s", point, killed, code, r.h.S.Link, r.h.S.Hold, r.out)
			}
			delete(r.h.S.Fail, "release-offline")
			delete(r.h.S.Fail, "pull")
			if code := r.run("auto"); code != engine.ExitHeld || r.h.S.Link != fake.Dir(A) || r.h.S.Hold != B {
				t.Fatalf("%s, killed %v, with contact: exit %d link %s hold %q\n%s", point, killed, code, r.h.S.Link, r.h.S.Hold, r.out)
			}
		}
	}
}

// The hold of another commit stays: there is only one.
func TestABringUpWithoutTheRepositoryKeepsAHold(t *testing.T) {
	r := newRig(t)
	killedAt(r, "switched")
	other := strings.Repeat("c", 40)
	r.h.S.Hold = other
	r.h.S.Fail["release-offline"], r.h.S.Fail["pull"] = true, true
	r.h.Save()
	if code := r.run("auto"); code != engine.ExitOK || r.h.S.Hold != other {
		t.Fatalf("exit %d hold %q\n%s", code, r.h.S.Hold, r.out)
	}
	r.assertLiveB()
}
