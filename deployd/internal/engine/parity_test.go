package engine_test

// Parity with the shell wrapper (ansible/roles/deploy-user/templates/
// vps-deploy.j2, "SH" below), for the release candidate's switch to the
// engine. Each test runs a scenario through the engine against the fake host
// and asserts what the shell does in the same scenario, citing the shell's
// lines and, where one exists, the shell harness's own assertion
// (ansible/roles/deploy-user/files/test_vps_deploy.sh, "TSH"). An intended
// difference is asserted as such and named in docs/deploy-engine.md.

import (
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"testing"

	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/fake"
	"github.com/backbar-dev/machine/deployd/internal/journal"
)

// titles lists the notifications sent, in order.
func (r *rig) titles() []string { return append([]string(nil), r.h.S.Notifications...) }

// Parity 2: --auto refuses an image change that nothing shows to be safe, as
// the shell refuses one declared incompatible (SH:467-484; TSH:761-787,
// scenario 17h): exit 3, the commit held, one alert, and
// nothing else changed. A person's sudo vps-deploy then applies it and clears
// the hold.
func TestParityAutoRefusesAnUnknownImageChange(t *testing.T) {
	r := newRig(t)
	keepsData(r, "api")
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
	if got := strings.Join(r.titles(), "|"); got != "Deploy needs you: the update of api waits for you" {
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
// those of services that keep data.
func TestParityAutoAppliesWhatCannotHarmData(t *testing.T) {
	for _, tc := range []struct {
		name string
		set  func(r *rig)
	}{
		{"it keeps nothing", func(*rig) {}},
		{"the image is the same", func(r *rig) {
			keepsData(r, "api")
			b := r.h.S.Releases[fake.Dir(B)].Services["api"]
			b.Image = "api@sha256:01"
			r.h.S.Releases[fake.Dir(B)].Services["api"] = b
		}},
		{"a service the live release lacks", func(r *rig) {
			b := r.h.S.Releases[fake.Dir(B)]
			b.Services["jobs"] = fake.Svc{Image: "jobs@sha256:01", Volumes: map[string]string{"/data": "jobs_data"}}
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
// TSH:616-639, scenario 17a): when no changed image keeps data, the link returns to
// the previous release, the commit is held, last-deployed names the previous
// commit, one alert "Deploy did not become healthy: rolled back to C" lists
// the containers that are not running, and the run exits 7. The shell exits
// before its prunes (SH:1261 comes before SH:1313), and so does the engine.
func TestParityHealthWaitFailureRollsBack(t *testing.T) {
	r := newRig(t)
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
	rec := r.last()
	if rec.State != journal.RolledBack {
		t.Fatalf("state %s", rec.State)
	}
	// The outcome line names the failure as the new release's, so that it
	// does not read as though the rollback had failed (engine drill D2).
	if !strings.HasPrefix(rec.Outcome, "the new release bbbbbbb failed its health wait (") ||
		!strings.HasSuffix(rec.Outcome, "), so vps-deploy rolled it back and the previous release aaaaaaa is live again.") {
		t.Fatalf("outcome %q", rec.Outcome)
	}
}

// A Caddy update that never becomes healthy goes back, because Machine's tests
// cover going from one shipped Caddy to the next and back. Any other Caddy, or
// a changed one, waits for a person. The one-shot service that sets its
// volumes' owner is passed over in the same way, only as Machine ships it.
func TestCaddyGoesBackOnlyWhereMachineTestedIt(t *testing.T) {
	for name, set := range map[string]func(a, b *fake.Release){
		"": func(_, _ *fake.Release) {},
		"another image": func(_, b *fake.Release) {
			b.BaseCaddy = &fake.Svc{Image: "caddy@sha256:09", Volumes: b.Services["caddy"].Volumes}
		},
		"another image before": func(a, _ *fake.Release) { a.BaseCaddy = &fake.Svc{Image: "caddy@sha256:09"} },
		"another command": func(_, b *fake.Release) {
			c := b.Services["caddy"]
			b.BaseCaddy = &fake.Svc{Image: c.Image, Volumes: c.Volumes, Command: []string{"run"}}
		},
		"another volume": func(_, b *fake.Release) { b.BaseCaddy = &fake.Svc{Image: b.Services["caddy"].Image} },
		"a label that claims so": func(_, b *fake.Release) {
			c := b.Services["caddy"]
			b.BaseCaddy = &fake.Svc{Image: "caddy@sha256:09", Volumes: c.Volumes}
			c.Labels = map[string]string{"vps-scaffold.deploy.migration": "compatible"}
			b.Services["caddy"] = c
		},
		"another init": func(_, b *fake.Release) {
			i := b.Services["caddy-init"]
			b.BaseInit = &fake.Svc{Image: i.Image, Volumes: i.Volumes, Command: []string{"chown"}}
		},
	} {
		r := newRig(t)
		vols := map[string]string{"/data": "caddy_data"}
		for i, d := range []string{fake.Dir(A), fake.Dir(B)} {
			image := fmt.Sprintf("caddy@sha256:0%d", i+1)
			r.h.S.Releases[d].Services["caddy"] = fake.Svc{Image: image, Volumes: vols, Awaits: []string{"caddy-init"}}
			r.h.S.Releases[d].Services["caddy-init"] = fake.Svc{Image: image, Volumes: vols}
			r.h.S.ImageIDs[image] = "sha256:caddy" + image[len(image)-1:]
		}
		live := map[string]string{"/data": "deploy_caddy_data"}
		r.h.S.Containers["deploy-caddy-1"] = &fake.Ctr{Name: "deploy-caddy-1", Service: "caddy", Image: "caddy@sha256:01", Running: true, Ready: true, Volumes: live}
		r.h.S.Containers["deploy-caddy-init-1"] = &fake.Ctr{Name: "deploy-caddy-init-1", Service: "caddy-init", Image: "caddy@sha256:01", Volumes: live}
		set(r.h.S.Releases[fake.Dir(A)], r.h.S.Releases[fake.Dir(B)])
		r.h.S.Fail["up:caddy@"+fake.Dir(B)] = true
		r.h.Save()
		code := r.run("auto")
		s := r.h.S
		want := engine.ExitHeld
		if name == "" {
			want = engine.ExitRolledBack
		}
		if code != want || s.Link != fake.Dir(A) || s.Hold != B || s.Containers["deploy-caddy-1"].Image != "caddy@sha256:01" {
			t.Fatalf("%q: exit %d link %s hold %s\n%s", name, code, s.Link, s.Hold, r.out)
		}
	}
}

// Parity 1, the other half (TSH:641-655, scenario 17b): the health wait fails after an
// image change that nothing shows to be safe for its data. No rollback, the commit is
// held, the one alert "Deploy did not become healthy and was not rolled back"
// gives the reason, nothing is recorded as deployed, and the run exits 8
// (already announced, SH:1260; auto-deploy reads 8 as handled).
func TestParityHealthWaitFailureNotRolledBack(t *testing.T) {
	r := newRig(t)
	keepsData(r, "api")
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
	if !strings.Contains(r.body(want), "nothing shows that the previous version of api can read the data") {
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
	if code != engine.ExitFailed {
		t.Fatalf("exit %d, want 1 (SH:1176)", code)
	}
	if got := strings.Join(r.titles(), "|"); got != "Deploy probes failed and the rollback did not come up" {
		t.Fatalf("exit %d alerts %q\n%s", code, got, r.out)
	}
	// Switched back, held, and still recorded as the failed commit, which
	// was recorded before the probes (SH:1267) and not replaced (SH:1150).
	if r.h.S.Link != fake.Dir(A) || r.h.S.Hold != B || r.h.S.LastDeployed != B {
		t.Fatalf("link %s hold %s last %s", r.h.S.Link, r.h.S.Hold, r.h.S.LastDeployed)
	}
}

// repoFile reads a file of the Machine repository, which holds this module.
func repoFile(t *testing.T, rel string) string {
	t.Helper()
	b, err := os.ReadFile(filepath.Join("..", "..", "..", rel))
	if err != nil {
		t.Fatalf("read %s: %v", rel, err)
	}
	return string(b)
}

// autoDeployHandled reads auto-deploy's release-tree half and returns the
// exit codes it treats as handled: it exits 0 on them, or passes them on as
// a success with a note, so the unit does not fail into a second alert.
func autoDeployHandled(t *testing.T) map[int]bool {
	t.Helper()
	src := repoFile(t, "ansible/roles/deploy-user/files/auto-deploy")
	tree, _, ok := strings.Cut(src, `cd "$REPO"`)
	if !ok {
		t.Fatal("auto-deploy no longer has its release-tree half before cd \"$REPO\"")
	}
	out := map[int]bool{}
	for _, m := range regexp.MustCompile(`\[\[ \$rc -eq (\d+) \]\] && (exit 0|held_note=)`).FindAllStringSubmatch(tree, -1) {
		n, _ := strconv.Atoi(m[1])
		out[n] = true
	}
	return out
}

// Parity 5 and 6: for each failure scenario, the engine's exit code, its
// alerts in order, and what auto-deploy then does, against the shell's. The
// shell's count includes the unit's OnFailure alert that auto-deploy causes by
// failing on a code it does not read as handled (auto-deploy lines 55-86).
// Each title is the shell's; where the shell's text is a template, the test
// checks the template is still in the shell's source, so a change to either
// side breaks this test.
func TestParityExitCodesAndAlerts(t *testing.T) {
	handled := autoDeployHandled(t)
	// 69 is handled once vps-release confirms that a repository did not answer.
	if !strings.Contains(repoFile(t, "ansible/roles/deploy-user/files/auto-deploy"), `if [[ $rc -eq 0 || $rc -eq 4 || $rc -eq 6 || $rc -eq 69 ]]; then`) {
		t.Fatal("auto-deploy no longer asks vps-release about a deploy that ended with 69")
	}
	handled[engine.ExitNoContact] = true
	for _, c := range []int{3, 4, 6, 7, 8, 75} {
		if !handled[c] {
			t.Fatalf("auto-deploy no longer reads %d as handled: %v", c, handled)
		}
	}
	shell := repoFile(t, "ansible/roles/deploy-user/templates/vps-deploy.j2")
	probes := repoFile(t, "ansible/roles/deploy-user/files/vps-deploy-probes")
	unsure := func(r *rig) { r.h.S.Releases[fake.Dir(B)].Files["apps/api/deploy.sh"] = "#!/bin/sh\n" }
	healthFail := func(r *rig) { r.h.S.Fail["up:api@"+fake.Dir(B)] = true }
	probesFail := func(r *rig) { r.h.S.Fail["probes:"+fake.Dir(B)] = true }
	for _, tc := range []struct {
		name   string
		action string
		setup  func(r *rig)
		// crash runs at a crash point, to fail a step only after it.
		crash  func(r *rig, point string)
		code   int
		titles []string
		// total is the shell's alert count, the unit's included.
		total int
		// shellText are the shell's own lines for these titles and codes.
		shellText []string
	}{
		{name: "clean", action: "deploy", code: engine.ExitOK, total: 0},
		{name: "declaration hold", action: "deploy", code: engine.ExitOK, total: 1,
			setup: func(r *rig) {
				r.h.S.DeclHolds = []engine.Hold{{App: "api", Services: []string{"api"}, Why: "it asks for more"}}
			},
			titles:    []string{"Deploy did not update api"},
			shellText: []string{`/usr/local/bin/vps-notify "Deploy did not update ${listed%, }"`}},
		// The pre-deploy check helper sends its own alert (the fake does not).
		{name: "pre-deploy check hold", action: "deploy", code: engine.ExitAppHeld, total: 0,
			setup:     func(r *rig) { r.h.S.PrecheckHeld = []string{"api"} },
			shellText: []string{"  exit 4\n"}},
		{name: "probes fail, rolled back", action: "deploy", code: engine.ExitRolledBack, total: 1,
			setup:     func(r *rig) { probesFail(r) },
			titles:    []string{"Deploy probes failed: rolled back to aaaaaaa"},
			shellText: []string{`perform_rollback "Deploy probes failed"`, `"$1: rolled back to ${rollback_head:0:7}"`, "    exit 7\n"}},
		{name: "probes fail, the rollback's probes fail too", action: "deploy", code: engine.ExitRolledBack, total: 1,
			setup:  func(r *rig) { probesFail(r); r.h.S.Fail["probes:"+fake.Dir(A)] = true },
			titles: []string{"Deploy probes failed: rolled back to aaaaaaa"}},
		{name: "probes fail, the rollback's hold fails", action: "deploy", code: engine.ExitRolledBack, total: 1,
			setup:  func(r *rig) { probesFail(r); r.h.S.Fail["hold"] = true },
			titles: []string{"Deploy probes failed: rolled back to aaaaaaa"}},
		{name: "probes fail, not rolled back", action: "deploy", code: engine.ExitLiveNotRolledBack, total: 1,
			setup:     func(r *rig) { unsure(r); probesFail(r) },
			titles:    []string{"Deploy probes failed on 1 site(s)"},
			shellText: []string{"  exit 8\n"}},
		{name: "probes fail, the rollback does not start", action: "deploy", code: engine.ExitFailed, total: 2,
			setup:     func(r *rig) { probesFail(r) },
			crash:     func(r *rig, p string) { r.h.S.Fail["switch"] = p == "verify" || r.h.S.Fail["switch"] },
			titles:    []string{"Deploy probes failed and the rollback did not start"},
			shellText: []string{`"$1 and the rollback did not start"`}},
		{name: "probes fail, the rollback does not come up", action: "deploy", code: engine.ExitFailed, total: 2,
			setup:     func(r *rig) { probesFail(r); r.h.S.Fail["up:api@"+fake.Dir(A)] = true },
			titles:    []string{"Deploy probes failed and the rollback did not come up"},
			shellText: []string{`"$1 and the rollback did not come up"`}},
		{name: "health wait fails, rolled back", action: "auto", code: engine.ExitRolledBack, total: 1,
			setup:     func(r *rig) { healthFail(r) },
			titles:    []string{"Deploy did not become healthy: rolled back to aaaaaaa"},
			shellText: []string{`rollback_or_alert "Deploy did not become healthy"`}},
		{name: "health wait fails, not rolled back", action: "auto", code: engine.ExitLiveNotRolledBack, total: 1,
			setup:     func(r *rig) { unsure(r); healthFail(r) },
			titles:    []string{"Deploy did not become healthy and was not rolled back"},
			shellText: []string{`"$1 and was not rolled back"`}},
		{name: "vps-release lock busy", action: "auto", code: engine.ExitLockTimeout, total: 0,
			setup: func(r *rig) { r.h.S.Fail["release-lock"] = true }},
		{name: "a repository cannot be read", action: "auto", code: engine.ExitNoContact, total: 0,
			setup: func(r *rig) { r.h.S.Fail["release-offline"] = true }},
		// The shell exits with the hook's own status; the engine always 1
		// (an intended difference: a hook's 3, 4, 7 or 8 must not read as
		// handled). Neither alerts; auto-deploy does.
		{name: "hook fails", action: "auto", code: engine.ExitFailed, total: 1,
			setup: func(r *rig) { r.h.S.Fail["hooks"] = true }},
		{name: "pull fails", action: "auto", code: engine.ExitFailed, total: 1,
			setup: func(r *rig) { r.h.S.Fail["pull"] = true }},
		{name: "stack refused", action: "auto", code: engine.ExitFailed, total: 2,
			setup:     func(r *rig) { r.h.S.Fail["stack:outbound access"] = true },
			titles:    []string{"Deploy refused: outbound access"},
			shellText: []string{`/usr/local/bin/vps-notify "Deploy refused: $1"`}},
		{name: "stack gate missing", action: "auto", code: engine.ExitFailed, total: 2,
			setup:     func(r *rig) { r.h.S.Fail["stack-missing"] = true },
			titles:    []string{"Deploy refused: the stack gate is missing"},
			shellText: []string{`stack_refuse "the stack gate is missing"`}},
		{name: "unattended update that nothing shows to be safe", action: "auto", code: engine.ExitHeld, total: 1,
			setup:     func(r *rig) { keepsData(r, "api") },
			titles:    []string{"Deploy needs you: the update of api waits for you"},
			shellText: []string{`"Deploy needs you: $incompatible declares an incompatible migration"`}},
		{name: "held commit", action: "auto", code: engine.ExitHeld, total: 0,
			setup: func(r *rig) { r.h.S.Hold = B }},
	} {
		t.Run(tc.name, func(t *testing.T) {
			for _, s := range tc.shellText {
				if !strings.Contains(shell, s) {
					t.Fatalf("the shell wrapper no longer has %q", s)
				}
			}
			r := newRig(t)
			if tc.setup != nil {
				tc.setup(r)
			}
			r.h.Save()
			e := r.engine()
			if tc.crash != nil {
				e.CrashPoint = func(p string) { tc.crash(r, p); r.h.Save() }
			}
			code := e.Run(engine.Options{Action: tc.action})
			if code != tc.code {
				t.Fatalf("exit %d, want %d\n%s", code, tc.code, r.out)
			}
			if got, want := strings.Join(r.titles(), "|"), strings.Join(tc.titles, "|"); got != want {
				t.Fatalf("alerts %q, want %q", got, want)
			}
			total := len(r.titles())
			if code != 0 && !handled[code] {
				total++ // auto-deploy fails the unit, and OnFailure alerts
			}
			if total != tc.total {
				t.Fatalf("%d alerts in all with auto-deploy's, the shell sends %d", total, tc.total)
			}
		})
	}
	if !strings.Contains(probes, `"Deploy probes failed on $sites_failed site(s)"`) {
		t.Fatal("vps-deploy-probes no longer titles its alert as the engine does")
	}
}

// Parity 6: the alert bodies the shell's tests read. The stack refusal ends
// with the instruction to correct the release (SH:224-227), and a rollback's
// alert says how to deploy the commit again (SH:1162-1168; TSH:637).
func TestParityAlertBodies(t *testing.T) {
	r := newRig(t)
	r.h.S.Fail["stack:outbound access"] = true
	r.h.Save()
	r.run("deploy")
	if b := r.body("Deploy refused: outbound access"); !strings.HasSuffix(b, "Correct the release (docs/04, \"Outbound access\" and \"A uid for each app\") and push again.") ||
		!strings.HasPrefix(b, "vps-deploy did not bring the stack up, and the running containers are unchanged, because the stack gate refused outbound access:\ndetail for outbound access") {
		t.Fatalf("stack refusal body:\n%s", b)
	}
	r = newRig(t)
	r.h.S.Fail["probes:"+fake.Dir(B)] = true
	r.h.Save()
	r.run("deploy")
	b := r.body("Deploy probes failed: rolled back to aaaaaaa")
	for _, want := range []string{
		"After compose up reported the containers healthy, these sites did not answer as their access rules declare:\napp.example.org\n\n",
		"bbbbbbb changed no app deploy hook, and the previous version can read the data of every service whose image changed, so vps-deploy switched /opt/deploy back to aaaaaaa and brought it up again. The previous release aaaaaaa is live again and its probes passed.",
		"To deploy bbbbbbb again without a new commit, once the cause is fixed outside the repo, run sudo vps-release unhold.",
	} {
		if !strings.Contains(b, want) {
			t.Fatalf("rollback body lacks %q:\n%s", want, b)
		}
	}
	r = newRig(t)
	r.h.S.Fail["probes:"+fake.Dir(B)], r.h.S.Fail["probes-forged"] = true, true
	r.h.S.Releases[fake.Dir(B)].Files["apps/api/deploy.sh"] = "#!/bin/sh\n"
	r.h.Save()
	r.run("deploy")
	if b := r.body("Deploy probes failed on 1 site(s)"); !strings.Contains(b, "app.example.org\napp.example.org (forged identity header)\n") {
		t.Fatalf("one site with two findings:\n%s", b)
	}
	r = newRig(t)
	r.h.S.Releases[fake.Dir(B)].Files["apps/api/deploy.sh"] = "#!/bin/sh\n"
	r.h.S.Fail["probes:"+fake.Dir(B)] = true
	r.h.Save()
	r.run("deploy")
	if b := r.body("Deploy probes failed on 1 site(s)"); !strings.HasSuffix(b, "Details are in the deploy log; a host the box cannot answer for can be listed in deploy-probes.skip (scaffold/docs/05-access-model.md).") {
		t.Fatalf("probe failure body:\n%s", b)
	}
}

// index returns the position of the first log line with the prefix, or -1.
func (r *rig) index(prefix string) int {
	for i, l := range r.h.S.Log {
		if strings.HasPrefix(l, prefix) {
			return i
		}
	}
	return -1
}

// Parity 4a: the pre-deploy check runs before the link is switched and
// before the hooks under the engine, and after both under the shell
// (SH:957-973 inside bring_up, which follows the hooks at SH:796-806). The
// difference is intended and named in docs/deploy-engine.md §7; this test
// pins it, so a change to either order is seen.
func TestParityPrecheckBeforeSwitchAndHooks(t *testing.T) {
	r := newRig(t)
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	pre, sw, hooks := r.index("precheck --commit "+B), r.index("switch "+fake.Dir(B)), r.index("hooks")
	if pre < 0 || sw < 0 || hooks < 0 || !(pre < sw && sw < hooks) {
		t.Fatalf("precheck %d switch %d hooks %d: %v", pre, sw, hooks, r.h.S.Log)
	}
	if !strings.Contains(repoFile(t, "docs/deploy-engine.md"), "the shell runs it after the hooks") {
		t.Fatal("docs/deploy-engine.md no longer names this difference")
	}
}

// Parity 4: a failing hook leaves what the shell leaves (SH:804 under set -e):
// the link on the new release, the hold cleared, nothing recorded as
// deployed, the stack not brought up, no alert from the deploy, and a failed
// run. The shell's exit is the hook's own status, the engine's 1 (intended,
// TestParityExitCodesAndAlerts).
func TestParityHookFailureState(t *testing.T) {
	r := newRig(t)
	r.h.S.Hold = strings.Repeat("c", 40)
	r.h.S.Fail["hooks"] = true
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitFailed {
		t.Fatalf("exit %d", code)
	}
	s := r.h.S
	if s.Link != fake.Dir(B) || s.Hold != "" || s.LastDeployed != A || len(s.Notifications) != 0 {
		t.Fatalf("link %s hold %q last %s alerts %v", s.Link, s.Hold, s.LastDeployed, s.Notifications)
	}
	if s.Containers["deploy-api-1"].Image != "api@sha256:01" || s.LogSaves != 0 {
		t.Fatalf("the stack was touched after a failed hook: %+v saves %d", s.Containers["deploy-api-1"], s.LogSaves)
	}
}

// Parity 7: last-deployed is written after the stack came up and before the
// probes (SH:1267, between bring_up at 1253 and the probes at 1281), and on
// a rollback it names the restored commit (SH:1150).
func TestParityRecordedAfterBringUpBeforeProbes(t *testing.T) {
	r := newRig(t)
	e := r.engine()
	var atVerify string
	e.CrashPoint = func(p string) {
		if p == "verify" {
			atVerify = r.h.S.LastDeployed
		}
	}
	if code := e.Run(engine.Options{Action: "deploy"}); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	if atVerify != B {
		t.Fatalf("last-deployed was %q when the checks began", atVerify)
	}
	if rec := r.last(); !rec.StackUp || !rec.Recorded {
		t.Fatalf("record %+v", rec)
	}
}

// Parity 9: the rewind guard (SH:173-194, the engine's rewindGuard). The
// cases vps-release's own refuse_rewind catches first on both paths (a tip
// that is an ancestor of the verified or last-deployed commit, VR:176-191)
// never reach either guard; the fake stands in for vps-release and lets them
// through, so here they are the guard's.
func TestParityRewindGuard(t *testing.T) {
	for _, tc := range []struct {
		name   string
		last   string
		anc    bool
		action string
		allow  bool
		want   int
	}{
		{"descendant", A, true, "deploy", false, engine.ExitOK},
		{"the same commit", B, false, "deploy", false, engine.ExitOK},
		{"not a descendant", A, false, "deploy", false, engine.ExitFailed},
		{"not a descendant, --allow-rewind", A, false, "deploy", true, engine.ExitOK},
		{"not a descendant, --auto", A, false, "auto", false, engine.ExitFailed},
		{"malformed record", "not-a-commit", false, "deploy", false, engine.ExitOK},
		{"no record", "", false, "deploy", false, engine.ExitOK},
	} {
		t.Run(tc.name, func(t *testing.T) {
			r := newRig(t)
			r.h.S.LastDeployed = tc.last
			if !tc.anc {
				r.h.S.Ancestors = map[string][]string{}
			}
			r.h.Save()
			code := r.engine().Run(engine.Options{Action: tc.action, AllowRewind: tc.allow})
			if code != tc.want {
				t.Fatalf("exit %d, want %d\n%s", code, tc.want, r.out)
			}
			if code == engine.ExitFailed {
				if r.h.S.Link != fake.Dir(A) || !strings.Contains(r.out.String(), "a rewind to an older commit is refused. An administrator can run sudo vps-deploy --allow-rewind on purpose") {
					t.Fatalf("a refused rewind changed the host or said otherwise: link %s\n%s", r.h.S.Link, r.out)
				}
			}
		})
	}
	// --rollback passes the guard (SH:187): the previous release is older.
	r := newRig(t)
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatal(code)
	}
	r.h.S.Ancestors = map[string][]string{}
	r.h.Save()
	if code := r.run("rollback"); code != engine.ExitOK || r.h.S.Link != fake.Dir(A) {
		t.Fatalf("--rollback: exit %d link %s", code, r.h.S.Link)
	}
}

// When the hold cannot be written, the alert after a rollback says so, and does
// not say that automatic deploys skip the commit.
func TestARollbackWhoseHoldIsNotWritten(t *testing.T) {
	for title, down := range map[string]bool{"Deploy probes failed: rolled back to aaaaaaa": false, "Deploy probes failed and the rollback did not come up": true} {
		r := newRig(t)
		r.h.S.Fail["probes:"+fake.Dir(B)], r.h.S.Fail["hold"] = true, true
		r.h.S.Fail["up:api@"+fake.Dir(A)] = down
		r.h.Save()
		r.run("auto")
		if b := r.body(title); !strings.Contains(b, "The hold could not be recorded, so auto-deploy may try bbbbbbb again.") || strings.Contains(b, "skip bbbbbbb") {
			t.Fatalf("%s:\n%s", title, b)
		}
	}
}
