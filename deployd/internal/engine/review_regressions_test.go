package engine_test

import (
	"strings"
	"testing"

	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/fake"
	"github.com/backbar-dev/machine/deployd/internal/journal"
)

// Regression tests for the independent review of 2026-12-07, one or more per
// finding, named by its code.

// H1: an image that declares more than the server allows is held back: its
// service keeps its container, no candidate starts, its hook does not run,
// the rest of the deploy goes ahead, one alert is sent, and the exit is 0, as
// the shell's (vps-deploy.j2 exits 4 for a pre-deploy check's hold only).
func TestH1DeclarationHoldsAnApp(t *testing.T) {
	r := newRig(t)
	r.h.S.DeclHolds = []engine.Hold{{App: "web", Services: []string{"web"}, Why: "it asks for outbound mail"}}
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	s := r.h.S
	if s.Containers["deploy-web-1"].Image != "web@sha256:01" || s.Containers["deploy-api-1"].Image != "api@sha256:02" {
		t.Fatalf("web must keep its container and api move on: %+v", s.Containers)
	}
	if s.CandidateRuns != 0 || s.Link != fake.Dir(B) || !r.hasNotification("Deploy did not update web") {
		t.Fatalf("candidates %d link %s notes %v", s.CandidateRuns, s.Link, s.Notifications)
	}
	if strings.Join(s.HooksSkipped, ",") != "web" || strings.Join(r.last().HeldServices, ",") != "web" {
		t.Fatalf("skipped %v held %v", s.HooksSkipped, r.last().HeldServices)
	}
	r.noViolations()
}

// H1: a failed pre-deploy check holds that app back in the same way.
func TestH1PrecheckHoldsAnApp(t *testing.T) {
	r := newRig(t)
	r.h.S.PrecheckHeld = []string{"api"}
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitAppHeld {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	rec := r.last()
	if rec.State != journal.Committed || rec.ExitCode != engine.ExitAppHeld || strings.Join(rec.PrecheckHeld, ",") != "api" {
		t.Fatalf("saved journal: state %s, exit %d, precheck held %v", rec.State, rec.ExitCode, rec.PrecheckHeld)
	}
	s := r.h.S
	if s.Containers["deploy-api-1"].Image != "api@sha256:01" || s.Containers["deploy-web-1"].Image != "web@sha256:02" {
		t.Fatalf("api must keep its container and web move on: %+v", s.Containers)
	}
	if len(s.PrecheckArgs) < 2 || s.PrecheckArgs[1] != B {
		t.Fatalf("the pre-deploy check was not given the commit: %v", s.PrecheckArgs)
	}
}

// H1: a gate that cannot run refuses the deploy before anything changes.
func TestH1GateThatCannotRunRefuses(t *testing.T) {
	for _, f := range []string{"declarations", "precheck"} {
		r := newRig(t)
		r.h.S.Fail[f] = true
		r.h.Save()
		if code := r.run("deploy"); code != engine.ExitFailed || r.h.S.Link != fake.Dir(A) || r.h.S.CandidateRuns != 0 {
			t.Fatalf("%s: exit %d link %s", f, code, r.h.S.Link)
		}
	}
}

// H1: the attention and app-held exits are distinct from each other and
// from the held-commit exit.
func TestH1ExitCodesAreDistinct(t *testing.T) {
	codes := map[int]string{}
	for name, c := range map[string]int{"ok": engine.ExitOK, "failed": engine.ExitFailed, "usage": engine.ExitUsage,
		"held": engine.ExitHeld, "app-held": engine.ExitAppHeld, "attention": engine.ExitAttention} {
		if other, ok := codes[c]; ok {
			t.Fatalf("%s and %s share exit %d", name, other, c)
		}
		codes[c] = name
	}
	if engine.ExitAppHeld != 4 {
		t.Fatalf("exit 4 means live with an app held back, as the shell's auto-deploy reads it")
	}
}

// H2: a hold is replayed for an automatic rollback killed after its switch,
// and the held tip still brings the live release up.
func TestH2HoldReplayAfterRollbackSwitch(t *testing.T) {
	r := newRig(t)
	b, a := r.h.S.Releases[fake.Dir(B)], r.h.S.Releases[fake.Dir(A)]
	for n, sv := range a.Services {
		x := b.Services[n]
		x.Image, x.Env = sv.Image, sv.Env
		b.Services[n] = x
	}
	r.h.S.Fail["probes:"+fake.Dir(B)] = true
	r.h.Save()
	e := r.engine()
	e.CrashPoint = func(p string) {
		if p == "rollback-switched" {
			panic("killed")
		}
	}
	func() { defer func() { _ = recover() }(); e.Run(engine.Options{Action: "deploy"}) }()
	if r.h.S.Hold != "" {
		t.Fatal("the test needs the kill before the hold")
	}
	r.out.Reset()
	code := r.run("auto")
	if r.h.S.Hold != B {
		t.Fatalf("the hold was not replayed: %q\n%s", r.h.S.Hold, r.out)
	}
	if code != engine.ExitOK || r.h.S.Link != fake.Dir(A) || !strings.Contains(r.out.String(), "brought up again in its place") {
		t.Fatalf("exit %d link %s\n%s", code, r.h.S.Link, r.out)
	}
}

// M2: names that could answer for another container are refused.
func TestM2NamesThatCouldStandInAreRefused(t *testing.T) {
	for name, mut := range map[string]func(s *fake.Svc){
		"service name ends -candidate": nil,
	} {
		_ = mut
		r := newRig(t)
		b := r.h.S.Releases[fake.Dir(B)]
		b.Services["pay-candidate"] = fake.Svc{Image: "pay@1"}
		r.h.Save()
		if code := r.run("deploy"); code != engine.ExitFailed || !strings.Contains(r.out.String(), "may not end in -candidate") {
			t.Fatalf("%s: exit %d\n%s", name, code, r.out)
		}
	}
}

// M3: two blue/green candidates share the memory: the second that does not
// fit is brought up stop-first.
func TestM3CandidatesShareTheMemory(t *testing.T) {
	r := newRig(t)
	bg := map[string]string{"vps-scaffold.deploy.strategy": "blue-green", "vps-scaffold.deploy.migration": "none"}
	for _, d := range []string{fake.Dir(A), fake.Dir(B)} {
		x := r.h.S.Releases[d].Services["api"]
		x.Labels = bg
		r.h.S.Releases[d].Services["api"] = x
	}
	// Each candidate needs 60 MiB (40 MiB in use, half again); 128 MiB is
	// kept free. 200 MiB fits one candidate, not two.
	r.h.S.MemAvailable = 200 << 20
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	if r.h.S.CandidateRuns != 1 || !strings.Contains(r.out.String(), "brought up stop-first") {
		t.Fatalf("expected one relay and one stop-first: runs %d\n%s", r.h.S.CandidateRuns, r.out)
	}
}

// M4: an app with a deploy hook is not relayed: its hook runs after the
// switch, which would be after a candidate took traffic.
func TestM4AppWithAHookIsStopFirst(t *testing.T) {
	r := newRig(t)
	r.h.S.Releases[fake.Dir(B)].Hooks = []string{"web"}
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	if r.h.S.CandidateRuns != 0 || !strings.Contains(r.out.String(), "has a deploy hook") {
		t.Fatalf("runs %d\n%s", r.h.S.CandidateRuns, r.out)
	}
}

// M8: blue/green needs the migration declared.
func TestM8UndeclaredMigrationIsStopFirst(t *testing.T) {
	r := newRig(t)
	x := r.h.S.Releases[fake.Dir(B)].Services["web"]
	x.Labels = map[string]string{"vps-scaffold.deploy.strategy": "blue-green"}
	r.h.S.Releases[fake.Dir(B)].Services["web"] = x
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitOK || r.h.S.CandidateRuns != 0 || !strings.Contains(r.out.String(), "needs vps-scaffold.deploy.migration set") {
		t.Fatalf("exit %d runs %d\n%s", code, r.h.S.CandidateRuns, r.out)
	}
}

// M9: the containers' log lines are saved before compose replaces them.
func TestM9LogsSavedBeforeTheStackComesUp(t *testing.T) {
	r := newRig(t)
	r.run("deploy")
	if r.h.S.LogSaves != 1 {
		t.Fatalf("log saves %d", r.h.S.LogSaves)
	}
}

// L6: Caddy unreadable after a candidate was ready is a case for a person:
// the switch may have reached Caddy before the journal said so.
func TestL6UnreadableCaddyAfterCandidateReady(t *testing.T) {
	r := newRig(t)
	e := r.engine()
	e.CrashPoint = func(p string) {
		if p == "relay:web:candidate-ready" {
			r.h.S.Fail["caddy"] = true
			r.h.Save()
			panic("killed")
		}
	}
	func() { defer func() { _ = recover() }(); e.Run(engine.Options{Action: "deploy"}) }()
	if code := r.run("deploy"); code != engine.ExitAttention {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
}

// L7: a candidate that sends no X-Release cannot be relayed.
func TestL7CandidateWithoutReleaseID(t *testing.T) {
	r := newRig(t)
	r.h.S.ImageRelease["web@sha256:02"] = ""
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitFailed || !strings.Contains(r.out.String(), "without an X-Release header") || r.h.S.Link != fake.Dir(A) {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
}

// L10: the gateway is shared: it takes no per-app strategy.
func TestL10GatewayIsShared(t *testing.T) {
	r := newRig(t)
	for _, d := range []string{fake.Dir(A), fake.Dir(B)} {
		r.h.S.Releases[d].Services["auth"] = fake.Svc{Image: "auth@1", Labels: map[string]string{"vps-scaffold.deploy.strategy": "blue-green", "vps-scaffold.deploy.migration": "none"}}
	}
	r.h.S.Releases[fake.Dir(B)].Services["auth"] = fake.Svc{Image: "auth@2", Labels: map[string]string{"vps-scaffold.deploy.strategy": "blue-green", "vps-scaffold.deploy.migration": "none"}}
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitFailed || !strings.Contains(r.out.String(), "shared auth service") {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
}

// The backup set (vps-release backup-set) is installed after the gates and
// before the switch, and names the copies the gates held, so that a held copy
// keeps the backup plan of the containers it still runs.
func TestBackupSetFollowsTheGates(t *testing.T) {
	r := newRig(t)
	r.h.S.DeclHolds = []engine.Hold{{App: "web", Services: []string{"web"}, Why: "its label differs"}}
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	set, sw := -1, -1
	for i, l := range r.h.S.Log {
		if strings.HasPrefix(l, "backup-set ") && set < 0 {
			set = i
			if !strings.HasSuffix(l, " web") {
				t.Fatalf("the backup set does not name the held copy: %q", l)
			}
		}
		if strings.HasPrefix(l, "switch ") && sw < 0 {
			sw = i
		}
	}
	if set < 0 || sw < 0 || set > sw {
		t.Fatalf("backup-set %d must come before switch %d: %v", set, sw, r.h.S.Log)
	}
}

// A backup set that cannot be installed stops the deploy before the switch.
func TestBackupSetFailureStopsBeforeTheSwitch(t *testing.T) {
	r := newRig(t)
	r.h.S.Fail["backup-set"] = true
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitFailed {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	if r.h.S.Link == fake.Dir(B) {
		t.Fatalf("the release was switched although its backup set failed")
	}
}

// N3: an automatic rollback installs the backup set of the release it goes
// back to, after the switch back.
func TestRollbackInstallsThePreviousBackupSet(t *testing.T) {
	r := newRig(t)
	b := r.h.S.Releases[fake.Dir(B)]
	a := r.h.S.Releases[fake.Dir(A)]
	for n, s := range a.Services {
		x := b.Services[n]
		x.Image, x.Env = s.Image, s.Env
		b.Services[n] = x
	}
	r.h.S.Fail["probes:"+fake.Dir(B)] = true
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitRolledBack {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	back, set := -1, -1
	for i, l := range r.h.S.Log {
		if l == "switch "+fake.Dir(A) {
			back = i
		}
		if strings.HasPrefix(l, "backup-set "+fake.Dir(A)) {
			set = i
		}
	}
	if back < 0 || set < back {
		t.Fatalf("the rollback must install A's backup set after switching back: %v", r.h.S.Log)
	}
}
