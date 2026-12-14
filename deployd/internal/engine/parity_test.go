package engine_test

// Parity with the shell wrapper (ansible/roles/deploy-user/templates/
// vps-deploy.j2, "SH" below), for the release candidate's switch to the
// engine. Each test runs a scenario through the engine against the fake host
// and asserts what the shell does in the same scenario, citing the shell's
// lines and, where one exists, the shell harness's own assertion
// (ansible/roles/deploy-user/files/test_vps_deploy.sh, "TSH"). An intended
// difference is asserted as such and named in docs/deploy-engine.md.

import (
	"strings"
	"testing"

	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/fake"
	"github.com/backbar-dev/machine/deployd/internal/journal"
)

// titles lists the notifications sent, in order.
func (r *rig) titles() []string { return append([]string(nil), r.h.S.Notifications...) }

// Parity 2: --auto refuses an image change to a service that declares an
// incompatible migration (SH:467-484; TSH:770-784): exit 3, the commit held,
// one alert "Deploy needs you: S declares an incompatible migration", and
// nothing else changed. A person's sudo vps-deploy then applies it and clears
// the hold.
func TestParityAutoRefusesIncompatibleMigration(t *testing.T) {
	r := newRig(t)
	setMigration(r, "api", "incompatible")
	r.h.Save()
	before := len(r.h.S.Log)
	if code := r.run("auto"); code != engine.ExitHeld {
		t.Fatalf("exit %d, want 3\n%s", code, r.out)
	}
	s := r.h.S
	if s.Link != fake.Dir(A) || s.Hold != B || s.LastDeployed != A || s.HooksRun != 0 || s.CandidateRuns != 0 {
		t.Fatalf("link %s hold %s last %s hooks %d candidates %d", s.Link, s.Hold, s.LastDeployed, s.HooksRun, s.CandidateRuns)
	}
	if s.Containers["deploy-api-1"].Image != "api@sha256:01" || s.Containers["deploy-web-1"].Image != "web@sha256:01" {
		t.Fatalf("containers changed: %+v", s.Containers)
	}
	for _, l := range s.Log[before:] {
		if strings.HasPrefix(l, "switch ") || strings.HasPrefix(l, "up ") || strings.HasPrefix(l, "retarget ") {
			t.Fatalf("the refusal changed the host: %v", s.Log[before:])
		}
	}
	if got := strings.Join(r.titles(), "|"); got != "Deploy needs you: api declares an incompatible migration" {
		t.Fatalf("alerts %q", got)
	}
	if rec := r.last(); rec.State != journal.Skipped || rec.ExitCode != engine.ExitHeld {
		t.Fatalf("record %s %d", rec.State, rec.ExitCode)
	}
	// The next automatic run skips the held tip (SH:440-443).
	if code := r.run("auto"); code != engine.ExitHeld || len(r.h.S.Notifications) != 1 {
		t.Fatalf("second --auto: exit %d alerts %v", code, r.h.S.Notifications)
	}
	// A person applies it: deployed, hold cleared (SH:492).
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("by hand: exit %d\n%s", code, r.out)
	}
	if s.Link != fake.Dir(B) || s.Hold != "" || s.LastDeployed != B {
		t.Fatalf("by hand: link %s hold %s last %s", s.Link, s.Hold, s.LastDeployed)
	}
}

// The refusal reads only image changes (SH:366: a service whose image is the
// same, or that the live release does not have, is not counted), and only
// incompatible declarations.
func TestParityAutoAppliesWhatIsNotAnIncompatibleImageChange(t *testing.T) {
	for _, tc := range []struct {
		name string
		set  func(r *rig)
	}{
		{"declared none", func(r *rig) { setMigration(r, "api", "none") }},
		{"undeclared", func(r *rig) { setMigration(r, "api", "") }},
		{"incompatible but the image is the same", func(r *rig) {
			setMigration(r, "api", "incompatible")
			b := r.h.S.Releases[fake.Dir(B)].Services["api"]
			b.Image = "api@sha256:01"
			r.h.S.Releases[fake.Dir(B)].Services["api"] = b
		}},
		{"incompatible on a service the live release lacks", func(r *rig) {
			b := r.h.S.Releases[fake.Dir(B)]
			b.Services["jobs"] = fake.Svc{Image: "jobs@sha256:01", Labels: map[string]string{"vps-scaffold.deploy.migration": "incompatible"}}
			r.h.AddRelease(b)
		}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			r := newRig(t)
			tc.set(r)
			r.h.Save()
			if code := r.run("auto"); code != engine.ExitOK {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			if r.h.S.Link != fake.Dir(B) || r.h.S.Hold != "" {
				t.Fatalf("link %s hold %s", r.h.S.Link, r.h.S.Hold)
			}
		})
	}
}

// body returns the body of the one notification whose title is t.
func (r *rig) body(t string) string {
	for i, n := range r.h.S.Notifications {
		if n == t && i < len(r.h.S.Bodies) {
			return r.h.S.Bodies[i]
		}
	}
	return ""
}

func (r *rig) logHas(prefix string) bool {
	for _, l := range r.h.S.Log {
		if strings.HasPrefix(l, prefix) {
			return true
		}
	}
	return false
}

// Parity 1: a compose up --wait that fails (the health wait) is rolled back by
// the same rule as failed probes (SH:1253-1262, D15 "Automatic rollback";
// TSH:620-640): with every changed image declared none, the link returns to
// the previous release, the commit is held, last-deployed names the previous
// commit, one alert "Deploy did not become healthy: rolled back to C" lists
// the containers that are not running, and the run exits 7. The shell exits
// before its prunes (SH:1261 comes before SH:1313), and so does the engine.
func TestParityHealthWaitFailureRollsBack(t *testing.T) {
	r := newRig(t)
	setMigration(r, "api", "none")
	r.h.S.Fail["up:api@"+fake.Dir(B)] = true
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitRolledBack {
		t.Fatalf("exit %d, want 7\n%s", code, r.out)
	}
	s := r.h.S
	if s.Link != fake.Dir(A) || s.Hold != B || s.LastDeployed != A {
		t.Fatalf("link %s hold %s last %s", s.Link, s.Hold, s.LastDeployed)
	}
	if s.Containers["deploy-api-1"].Image != "api@sha256:01" {
		t.Fatalf("api was not brought back: %+v", s.Containers["deploy-api-1"])
	}
	want := "Deploy did not become healthy: rolled back to aaaaaaa"
	if got := strings.Join(r.titles(), "|"); got != want {
		t.Fatalf("alerts %q, want %q", got, want)
	}
	b := r.body(want)
	for _, sub := range []string{"compose up did not report the containers healthy. These are not running:\ndeploy-api-1: Restarting", "run sudo vps-release unhold"} {
		if !strings.Contains(b, sub) {
			t.Fatalf("the alert lacks %q:\n%s", sub, b)
		}
	}
	if r.logHas("prune images") {
		t.Fatal("a failed health wait must not prune images: the previous release's images are the way back")
	}
	if rec := r.last(); rec.State != journal.RolledBack {
		t.Fatalf("state %s", rec.State)
	}
}

// Parity 1, the other half (TSH:642-655): the health wait fails after an
// image change whose service declares nothing. No rollback, the commit is
// held, the one alert "Deploy did not become healthy and was not rolled back"
// gives the reason, nothing is recorded as deployed, and the run exits 8
// (already announced, SH:1260; auto-deploy reads 8 as handled).
func TestParityHealthWaitFailureNotRolledBack(t *testing.T) {
	r := newRig(t)
	setMigration(r, "api", "")
	r.h.S.Fail["up:api@"+fake.Dir(B)] = true
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitLiveNotRolledBack {
		t.Fatalf("exit %d, want 8\n%s", code, r.out)
	}
	s := r.h.S
	if s.Link != fake.Dir(B) || s.Hold != B || s.LastDeployed != A {
		t.Fatalf("link %s hold %s last %s", s.Link, s.Hold, s.LastDeployed)
	}
	want := "Deploy did not become healthy and was not rolled back"
	if got := strings.Join(r.titles(), "|"); got != want {
		t.Fatalf("alerts %q, want %q", got, want)
	}
	if !strings.Contains(r.body(want), "does not declare whether its data stays readable") {
		t.Fatalf("the alert does not give the reason:\n%s", r.body(want))
	}
	if r.logHas("prune images") {
		t.Fatal("a failed health wait must not prune images")
	}
}

// Parity 3: a rollback brings the restored release up through the shell's
// whole bring_up (SH:1149, SH:948-1018): the pre-deploy check runs with the
// restored commit before any compose up, the services on a network whose
// definition differs from the live one are recreated (the 2026-11-04
// alias-loss fault, SH:877-910), and the services whose mounted files differ
// are recreated, while a held service is left alone.
func TestParityRollbackBringUp(t *testing.T) {
	r := newRig(t)
	setMigration(r, "api", "none")
	a, b := r.h.S.Releases[fake.Dir(A)], r.h.S.Releases[fake.Dir(B)]
	// web is the same in both releases, so only the network change (its
	// network differs from A's definition once B is live) and its mounted
	// file make the rollback recreate it.
	w := a.Services["web"]
	w.Labels = map[string]string{"vps-scaffold.deploy.migration": "none"}
	w.Mounts = []string{"apps/web/docker-compose.yml"}
	a.Services["web"] = w
	b.Services["web"] = w
	r.h.AddRelease(a)
	r.h.AddRelease(b)
	r.h.S.ChangedNets = map[string][]string{fake.Dir(A): {"web_proxy"}}
	r.h.S.Fail["probes:"+fake.Dir(B)] = true
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitRolledBack {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	s := r.h.S
	if s.Link != fake.Dir(A) || s.LastDeployed != A {
		t.Fatalf("link %s last %s", s.Link, s.LastDeployed)
	}
	// The log after the switch back.
	i := -1
	for k, l := range s.Log {
		if l == "switch "+fake.Dir(A) {
			i = k
		}
	}
	if i < 0 {
		t.Fatalf("no switch back: %v", s.Log)
	}
	after := s.Log[i+1:]
	pre, webUp := -1, -1
	for k, l := range after {
		switch {
		case strings.HasPrefix(l, "precheck --commit "+A) && pre < 0:
			pre = k
		case l == "up web web@sha256:01" && webUp < 0:
			webUp = k
		}
	}
	if pre < 0 || webUp < 0 || pre > webUp {
		t.Fatalf("want the pre-deploy check with the restored commit, then web recreated: %v", after)
	}
	if args := strings.Join(s.PrecheckArgs, " "); !strings.Contains(args, "--network-changed web") || !strings.Contains(args, "--commit "+A+" web") {
		t.Fatalf("precheck arguments %q: web must be passed as --force (mounted file) and --network-changed", args)
	}
}

// Parity 3: a service held back keeps its container through the rollback,
// and a pre-deploy check that cannot run on the restored release counts as a
// bring-up that failed (SH:966-969 return 1, so SH:1170-1176).
func TestParityRollbackPrecheckCannotRun(t *testing.T) {
	r := newRig(t)
	setMigration(r, "api", "none")
	r.h.S.Fail["probes:"+fake.Dir(B)] = true
	r.h.Save()
	e := r.engine()
	e.CrashPoint = func(p string) {
		if p == "rollback-switched" {
			r.h.S.Fail["precheck"] = true
			r.h.Save()
		}
	}
	code := e.Run(engine.Options{Action: "deploy"})
	if got := strings.Join(r.titles(), "|"); got != "Deploy checks failed and the rollback did not come up" {
		t.Fatalf("exit %d alerts %q\n%s", code, got, r.out)
	}
	// Switched back, held, and still recorded as the failed commit, which
	// was recorded before the probes (SH:1267) and not replaced (SH:1150).
	if r.h.S.Link != fake.Dir(A) || r.h.S.Hold != B || r.h.S.LastDeployed != B {
		t.Fatalf("link %s hold %s last %s", r.h.S.Link, r.h.S.Hold, r.h.S.LastDeployed)
	}
}
