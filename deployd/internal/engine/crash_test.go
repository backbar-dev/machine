package engine_test

import (
	"bytes"
	"errors"
	"fmt"
	"maps"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"testing"

	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/fake"
	"github.com/backbar-dev/machine/deployd/internal/journal"
)

// The crash tests kill a real process at every durable step of a deploy,
// with SIGKILL, so nothing in the process gets to tidy up: no deferred
// call, no signal handler. A fresh run then reconciles from the journal and
// the host as the killed one left them, and must finish safely.

// TestCrashHelper is the process that gets killed. It runs only when the
// parent test starts it.
func TestCrashHelper(t *testing.T) {
	if os.Getenv("DEPLOYD_CRASH_HELPER") != "1" {
		t.Skip("started by the crash tests")
	}
	dir, point := os.Getenv("DEPLOYD_DIR"), os.Getenv("DEPLOYD_CRASH_AT")
	h, err := fake.Load(filepath.Join(dir, "host.json"))
	if err != nil {
		t.Fatal(err)
	}
	j, err := journal.Open(filepath.Join(dir, "journal"))
	if err != nil {
		t.Fatal(err)
	}
	c := engine.DefaultConfig(&bytes.Buffer{})
	e := &engine.Engine{W: h.World(), J: j, C: c, CrashPoint: func(p string) {
		if p == point {
			_ = syscall.Kill(os.Getpid(), syscall.SIGKILL)
			select {} // never returns
		}
	}}
	withData(e, h, dir)
	if id := os.Getenv("DEPLOYD_RESTORE"); id != "" {
		e.Snapshots.Now = e.W.Host.Now
		e.Restore("notes", id)
		os.Exit(0)
	}
	e.Run(engine.Options{Action: "deploy"})
	os.Exit(0)
}

type scenario struct {
	name string
	// then is the second run's action: "deploy" (by hand) or "auto"
	// (auto-deploy and the boot unit), which honours the hold.
	then  string
	setup func(h *fake.Host)
	// check runs after the crash and a complete second run.
	check func(t *testing.T, h *fake.Host, code int, out string)
}

func crashPoints(t *testing.T, s scenario) []string {
	t.Helper()
	r := newRig(t)
	s.setup(r.h)
	r.h.Save()
	var points []string
	e := r.engine()
	e.CrashPoint = func(p string) { points = append(points, p) }
	e.Run(engine.Options{Action: "deploy"})
	return points
}

func runCrashScenario(t *testing.T, s scenario) {
	points := crashPoints(t, s)
	if len(points) < 5 {
		t.Fatalf("%s: only %d crash points: %v", s.name, len(points), points)
	}
	t.Logf("%s: %d crash points: %s", s.name, len(points), strings.Join(points, " "))
	for i, point := range points {
		t.Run(fmt.Sprintf("%02d-%s", i, strings.ReplaceAll(point, ":", "-")), func(t *testing.T) {
			r := newRig(t)
			s.setup(r.h)
			r.h.Save()
			cmd := exec.Command(os.Args[0], "-test.run=^TestCrashHelper$")
			cmd.Env = append(os.Environ(), "DEPLOYD_CRASH_HELPER=1", "DEPLOYD_DIR="+r.dir, "DEPLOYD_CRASH_AT="+point)
			out, err := cmd.CombinedOutput()
			var ee *exec.ExitError
			if !errors.As(err, &ee) || ee.Sys().(syscall.WaitStatus).Signal() != syscall.SIGKILL {
				t.Fatalf("the helper was not killed at %s: %v\n%s", point, err, out)
			}
			h, err := fake.Load(filepath.Join(r.dir, "host.json"))
			if err != nil {
				t.Fatal(err)
			}
			r.h = h
			r.out.Reset()
			then := s.then
			if then == "" {
				then = "deploy"
			}
			code := r.engine().Run(engine.Options{Action: then})
			if cur, _ := r.j.Current(); cur != nil && code != engine.ExitAttention {
				t.Fatalf("a record is still current after the second run: %+v", cur)
			}
			s.check(t, r.h, code, r.out.String())
			if len(r.h.S.Violations) > 0 {
				t.Fatalf("violations: %v\n%s", r.h.S.Violations, r.out)
			}
			for name, c := range r.h.S.Containers {
				if c.CandidateOf != "" {
					t.Fatalf("candidate %s left behind\n%s", name, r.out)
				}
			}
		})
	}
}

func TestCrashAtEveryStepThenReconcile(t *testing.T) {
	runCrashScenario(t, scenario{
		name:  "blue-green deploy",
		setup: func(*fake.Host) {},
		check: func(t *testing.T, h *fake.Host, code int, out string) {
			if code != engine.ExitOK {
				t.Fatalf("second run exit %d\n%s", code, out)
			}
			s := h.S
			if s.Link != fake.Dir(B) || s.LastDeployed != B || strings.Join(s.Dials, ",") != "web:8080,api:9000,auth:9091" {
				t.Fatalf("link %s last %s dials %v\n%s", s.Link, s.LastDeployed, s.Dials, out)
			}
			if s.Containers["deploy-web-1"].Image != "web@sha256:02" || s.Containers["deploy-api-1"].Image != "api@sha256:02" {
				t.Fatalf("containers %+v\n%s", s.Containers, out)
			}
		},
	})
}

func TestCrashWhileACandidateFails(t *testing.T) {
	runCrashScenario(t, scenario{
		name:  "failing candidate",
		setup: func(h *fake.Host) { h.S.Fail["ready:web-candidate"] = true },
		check: func(t *testing.T, h *fake.Host, code int, out string) {
			s := h.S
			if code != engine.ExitFailed || s.Link != fake.Dir(A) || s.Containers["deploy-web-1"].Image != "web@sha256:01" {
				t.Fatalf("exit %d link %s web %s\n%s", code, s.Link, s.Containers["deploy-web-1"].Image, out)
			}
			if strings.Join(s.Dials, ",") != "web:8080,api:9000,auth:9091" {
				t.Fatalf("dials %v", s.Dials)
			}
		},
	})
}

func TestCrashDuringAutomaticRollback(t *testing.T) {
	runCrashScenario(t, scenario{
		name: "automatic rollback",
		setup: func(h *fake.Host) {
			b, a := h.S.Releases[fake.Dir(B)], h.S.Releases[fake.Dir(A)]
			for n, s := range a.Services {
				x := b.Services[n]
				x.Image, x.Env = s.Image, s.Env
				b.Services[n] = x
			}
			h.S.Fail["probes:"+fake.Dir(B)] = true
		},
		check: func(t *testing.T, h *fake.Host, code int, out string) {
			s := h.S
			// A clean automatic rollback exits 7, which auto-deploy reads as
			// alerted already.
			if code != engine.ExitRolledBack || s.Link != fake.Dir(A) || s.Hold != B || s.LastDeployed != A {
				t.Fatalf("exit %d link %s hold %s last %s\n%s", code, s.Link, s.Hold, s.LastDeployed, out)
			}
		},
	})
}

func TestCrashWhileTheCandidateServesTheWrongRelease(t *testing.T) {
	runCrashScenario(t, scenario{
		name:  "wrong release through Caddy",
		setup: func(h *fake.Host) { h.S.Fail["release:web-candidate"] = true },
		check: func(t *testing.T, h *fake.Host, code int, out string) {
			s := h.S
			if code != engine.ExitFailed || s.Link != fake.Dir(A) || strings.Join(s.Dials, ",") != "web:8080,api:9000,auth:9091" {
				t.Fatalf("exit %d link %s dials %v\n%s", code, s.Link, s.Dials, out)
			}
		},
	})
}

// A run killed after vps-release switched the link but before the journal
// said so: the next run must still plan against the release it started from.
func TestKilledBetweenSwitchAndItsRecordResumes(t *testing.T) {
	r := newRig(t)
	e := r.engine()
	e.CrashPoint = func(p string) {
		if p == "relay:web:verified" {
			// What the switch would have done, without the record.
			_ = r.h.World().Releases.Switch(fake.Dir(B))
			panic("killed")
		}
	}
	func() {
		defer func() { _ = recover() }()
		e.Run(engine.Options{Action: "deploy"})
	}()
	r.out.Reset()
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	if !strings.Contains(r.out.String(), "finishes the interrupted deploy") {
		t.Fatalf("the run did not resume:\n%s", r.out)
	}
	r.assertLiveB()
}

// The same when automatic deploys skip the commit that a person was deploying:
// the next automatic run finishes what was started, and the alert says so.
func TestKilledBetweenSwitchAndItsRecordIsFinishedWhileHeld(t *testing.T) {
	r := newRig(t)
	r.h.S.Hold = B
	r.h.Save()
	e := r.engine()
	e.CrashPoint = func(p string) {
		if p == "relay:web:verified" {
			_ = r.h.World().Releases.Switch(fake.Dir(B))
			panic("killed")
		}
	}
	func() {
		defer func() { _ = recover() }()
		e.Run(engine.Options{Action: "deploy"})
	}()
	// A run that fails early does not make the interruption forgotten.
	r.h.S.Fail["prepare"] = true
	r.h.Save()
	if code := r.run("auto"); code != engine.ExitFailed {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.alerted("Automatic deploys skip bbbbbbb, which is the live release. If it is still the newest commit on the branch, the next automatic run starts its containers again.")
	r.neverSays("deploys as usual")
	delete(r.h.S.Fail, "prepare")
	r.h.Save()
	if code := r.run("auto"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.assertLiveB()
}

// Killed before it changed anything, a run leaves nothing to bring up, and the
// alert names only what is skipped.
func TestKilledBeforeActivationWhileHeld(t *testing.T) {
	r := newRig(t)
	r.h.S.Hold = B
	r.h.Save()
	e := r.engine()
	e.CrashPoint = func(p string) {
		if p == string(journal.Validate) {
			panic("killed")
		}
	}
	func() { defer func() { _ = recover() }(); e.Run(engine.Options{Action: "deploy"}) }()
	if code := r.run("auto"); code != engine.ExitHeld || r.h.S.Link != fake.Dir(A) {
		t.Fatalf("exit %d link %s\n%s", code, r.h.S.Link, r.out)
	}
	r.alerted("without finishing. The next run found that the live release is still aaaaaaa. Automatic deploys skip bbbbbbb.")
	r.neverSays("newest commit on the branch")
	r.neverSays("deploys as usual")
}

// Killed before the switch, a run leaves the earlier release live, and the alert
// names that one.
func TestKilledBeforeTheSwitchWhileHeld(t *testing.T) {
	r := newRig(t)
	r.h.S.Hold = B
	r.h.Save()
	e := r.engine()
	e.CrashPoint = func(p string) {
		if p == "relay:web:verified" {
			panic("killed")
		}
	}
	func() { defer func() { _ = recover() }(); e.Run(engine.Options{Action: "deploy"}) }()
	if code := r.run("auto"); code != engine.ExitOK || r.h.S.Link != fake.Dir(A) || r.h.S.Hold != B {
		t.Fatalf("exit %d link %s hold %s\n%s", code, r.h.S.Link, r.h.S.Hold, r.out)
	}
	r.alerted("Automatic deploys skip bbbbbbb. If bbbbbbb is still the newest commit on the branch, the next automatic run starts the containers of aaaaaaa, the live release, again.")
	if _, ok := r.j.ConvergeNeeded(); ok {
		t.Fatal("the marker is still there")
	}
}

// The record stays open until the marker is on disk.
func TestAnInterruptionIsNotClosedWithoutItsMarker(t *testing.T) {
	r := newRig(t)
	e := r.engine()
	e.CrashPoint = func(p string) {
		if p == "switched" {
			panic("killed")
		}
	}
	func() { defer func() { _ = recover() }(); e.Run(engine.Options{Action: "deploy"}) }()
	marker := filepath.Join(r.j.Dir, "converge")
	if err := os.Mkdir(marker, 0o700); err != nil {
		t.Fatal(err)
	}
	if code := r.run("auto"); code != engine.ExitAttention {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	if rec, err := r.j.Current(); err != nil || rec == nil {
		t.Fatalf("the record was closed: %v %v", rec, err)
	}
	if err := os.Remove(marker); err != nil {
		t.Fatal(err)
	}
	if code := r.run("auto"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.assertLiveB()
}

// On a first switch there is no live release to bring up again, so no marker is
// written, and a held commit waits for a person.
func TestKilledOnTheFirstSwitchWhileHeld(t *testing.T) {
	r := newRig(t)
	r.h.S.Hold, r.h.S.Link, r.h.S.LastDeployed = B, "", ""
	r.h.Save()
	e := r.engine()
	e.CrashPoint = func(p string) {
		if p == string(journal.Activate) {
			panic("killed")
		}
	}
	func() { defer func() { _ = recover() }(); e.Run(engine.Options{Action: "deploy"}) }()
	if code := r.run("auto"); code != engine.ExitHeld {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.alerted("Automatic deploys skip bbbbbbb.")
	r.neverSays("newest commit on the branch")
	if _, ok := r.j.ConvergeNeeded(); ok {
		t.Fatal("a marker names a release that is not there")
	}
	if code := r.run("deploy"); code != engine.ExitOK || r.h.S.Link != fake.Dir(B) || r.h.S.Hold != "" {
		t.Fatalf("exit %d link %s hold %s\n%s", code, r.h.S.Link, r.h.S.Hold, r.out)
	}
}

// holdANewerCommit puts C, which is B's release under a new commit, on the branch.
func holdANewerCommit(r *rig) {
	c := *r.h.S.Releases[fake.Dir(B)]
	c.Commit = C
	r.h.AddRelease(&c)
	r.h.S.Tip = C
	r.h.S.Ancestors[C] = []string{A, B}
	r.h.S.Hold = C
	r.h.Save()
}

// A run that brings the live release up again in place of a held commit keeps
// that hold, whatever becomes of the live release.
func TestBringingTheLiveReleaseUpKeepsTheHold(t *testing.T) {
	killed := func(r *rig, o engine.Options, at string) {
		e := r.engine()
		e.CrashPoint = func(p string) {
			if p == at {
				panic("killed")
			}
		}
		func() { defer func() { _ = recover() }(); e.Run(o) }()
	}
	// kept runs automatic deploys, none of which may take C.
	kept := func(t *testing.T, r *rig, want ...int) {
		t.Helper()
		for i, code := range want {
			if got := r.run("auto"); got != code || r.h.S.Hold != C || r.h.S.Link == fake.Dir(C) {
				t.Fatalf("run %d: exit %d, not %d; link %s hold %s\n%s", i, got, code, r.h.S.Link, r.h.S.Hold, r.out)
			}
		}
		r.neverSays("Automatic deploys skip bbbbbbb until")
	}
	// closed is a live release with an app that did not open after its update.
	closed := func(t *testing.T) *rig {
		r := notesRig(t, fake.App{Migrate: addColumn})
		onlyNotesChanges(r)
		r.h.S.Fail["ready:notes"] = true
		r.h.Save()
		if code := r.run("auto"); code != engine.ExitLiveNotRolledBack || r.h.S.Link != fake.Dir(B) {
			t.Fatalf("exit %d\n%s", code, r.out)
		}
		r.h.S.Notifications, r.h.S.Bodies = nil, nil
		r.out.Reset()
		holdANewerCommit(r)
		return r
	}
	t.Run("a closed app, after an interrupted deploy", func(t *testing.T) {
		r := closed(t)
		killed(r, engine.Options{Action: "deploy"}, string(journal.Activate))
		kept(t, r, engine.ExitLiveNotRolledBack, engine.ExitLiveNotRolledBack)
		r.alerted("notes did not open after its update")
		delete(r.h.S.Fail, "ready:notes")
		r.h.Save()
		kept(t, r, engine.ExitOK, engine.ExitHeld)
	})
	t.Run("a closed app, with files that are out of date", func(t *testing.T) {
		r := closed(t)
		for _, c := range []string{B, C} {
			rel := r.h.S.Releases[fake.Dir(c)]
			rel.Files = maps.Clone(rel.Files)
			rel.Files[mountedFile] = "two"
			api := rel.Services["api"]
			api.Mounts = []string{mountedFile}
			rel.Services["api"] = api
		}
		for range 2 {
			r.h.S.Containers["deploy-api-1"].From = fake.Dir(A)
			r.h.Save()
			kept(t, r, engine.ExitLiveNotRolledBack)
		}
	})
	// The live release was never finished, so a failure takes the server back to
	// the one before it.
	interrupted := func(t *testing.T) *rig {
		r := newRig(t)
		killed(r, engine.Options{Action: "deploy"}, "switched")
		r.h.S.Fail["probes:"+fake.Dir(B)] = true
		holdANewerCommit(r)
		return r
	}
	t.Run("a rollback", func(t *testing.T) {
		r := interrupted(t)
		kept(t, r, engine.ExitRolledBack, engine.ExitHeld)
		r.alerted("rolled back to aaaaaaa")
		r.neverSays("unhold")
	})
	t.Run("a rollback that was interrupted", func(t *testing.T) {
		r := interrupted(t)
		killed(r, engine.Options{Action: "auto"}, "rollback-switched")
		kept(t, r, engine.ExitOK, engine.ExitHeld)
		if r.h.S.Link != fake.Dir(A) {
			t.Fatalf("link %s", r.h.S.Link)
		}
	})
}

func TestCrashWithAnAppHeldBack(t *testing.T) {
	runCrashScenario(t, scenario{
		name: "an app held back by a gate",
		setup: func(h *fake.Host) {
			h.S.DeclHolds = []engine.Hold{{App: "api", Services: []string{"api"}, Why: "asks for more"}}
		},
		check: func(t *testing.T, h *fake.Host, code int, out string) {
			s := h.S
			// A declaration hold exits 0, as in the shell.
			if code != engine.ExitOK || s.Link != fake.Dir(B) || s.Containers["deploy-api-1"].Image != "api@sha256:01" || s.Containers["deploy-web-1"].Image != "web@sha256:02" {
				t.Fatalf("exit %d link %s containers %+v\n%s", code, s.Link, s.Containers, out)
			}
		},
	})
}

// Final review F3: the second run is --auto, as auto-deploy and the boot unit
// run it, so the hold is honoured. Whatever step the automatic rollback was
// killed at, the host ends on A with B held, and nothing moves the hold.
func TestCrashDuringAutomaticRollbackThenAuto(t *testing.T) {
	runCrashScenario(t, scenario{
		name: "automatic rollback, then --auto",
		then: "auto",
		setup: func(h *fake.Host) {
			b, a := h.S.Releases[fake.Dir(B)], h.S.Releases[fake.Dir(A)]
			for n, s := range a.Services {
				x := b.Services[n]
				x.Image, x.Env = s.Image, s.Env
				b.Services[n] = x
			}
			h.S.Fail["probes:"+fake.Dir(B)] = true
		},
		check: func(t *testing.T, h *fake.Host, code int, out string) {
			s := h.S
			// 3: killed after the run had finished, the tip is held and
			// skipped, which is right.
			if code != engine.ExitOK && code != engine.ExitRolledBack && code != engine.ExitHeld {
				t.Fatalf("exit %d\n%s", code, out)
			}
			if s.Link != fake.Dir(A) || s.Hold != B {
				t.Fatalf("link %s hold %s exit %d\n%s", s.Link, s.Hold, code, out)
			}
		},
	})
}

// The same with blue/green: a forward deploy that relays web and fails its
// probes is not rolled back (web's migration is declared none, api's is not),
// so it stays live and held; an --auto run after any crash leaves it so.
func TestCrashBlueGreenThenAuto(t *testing.T) {
	runCrashScenario(t, scenario{
		name:  "blue-green deploy, then --auto",
		then:  "auto",
		setup: func(*fake.Host) {},
		check: func(t *testing.T, h *fake.Host, code int, out string) {
			s := h.S
			if code != engine.ExitOK || s.Link != fake.Dir(B) || s.LastDeployed != B {
				t.Fatalf("exit %d link %s last %s\n%s", code, s.Link, s.LastDeployed, out)
			}
		},
	})
}
