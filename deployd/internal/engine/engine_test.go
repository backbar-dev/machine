package engine_test

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/backbar-dev/machine/deployd/internal/appdata"
	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/fake"
	"github.com/backbar-dev/machine/deployd/internal/journal"
	"github.com/backbar-dev/machine/deployd/internal/snapshot"
)

var (
	A = strings.Repeat("a", 40)
	B = strings.Repeat("b", 40)
)

type rig struct {
	t   *testing.T
	dir string
	h   *fake.Host
	j   *journal.Store
	out *bytes.Buffer
}

func newRig(t *testing.T) *rig {
	t.Helper()
	dir := t.TempDir()
	h := fake.Scenario(dir)
	j, err := journal.Open(filepath.Join(dir, "journal"))
	if err != nil {
		t.Fatal(err)
	}
	return &rig{t: t, dir: dir, h: h, j: j, out: &bytes.Buffer{}}
}

func (r *rig) engine() *engine.Engine {
	c := engine.DefaultConfig(r.out)
	c.ReadyTimeout = 20 * time.Second
	e := &engine.Engine{W: r.h.World(), J: r.j, C: c}
	withData(e, r.h, r.dir)
	return e
}

// withData gives an engine the snapshot store and ledgers when the host has
// an app with data.
func withData(e *engine.Engine, h *fake.Host, dir string) {
	if h.S.VolumeRoot == "" {
		return
	}
	s, err := snapshot.Open(filepath.Join(dir, "docker", "backbar-snapshots"))
	if err != nil {
		panic(err)
	}
	e.Snapshots, e.Ledgers = s, &appdata.Ledgers{Dir: filepath.Join(dir, "appdata")}
}

func (r *rig) run(action string) int {
	return r.engine().Run(engine.Options{Action: action})
}

func (r *rig) last() *journal.Record {
	rec, err := r.j.Last()
	if err != nil || rec == nil {
		r.t.Fatalf("no journal record: %v", err)
	}
	return rec
}

func (r *rig) noViolations() {
	r.t.Helper()
	if len(r.h.S.Violations) > 0 {
		r.t.Fatalf("violations: %v\nlog: %v", r.h.S.Violations, r.h.S.Log)
	}
}

func (r *rig) hasNotification(sub string) bool {
	for _, n := range r.h.S.Notifications {
		if strings.Contains(n, sub) {
			return true
		}
	}
	return false
}

func (r *rig) assertLiveB() {
	r.t.Helper()
	s := r.h.S
	if s.Link != fake.Dir(B) {
		r.t.Fatalf("link = %s, want B", s.Link)
	}
	if got := strings.Join(s.Dials, ","); got != "web:8080,api:9000,auth:9091" {
		r.t.Fatalf("dials = %s", got)
	}
	for name, c := range s.Containers {
		if c.CandidateOf != "" {
			r.t.Fatalf("candidate %s left behind", name)
		}
	}
	if s.Containers["deploy-web-1"].Image != "web@sha256:02" || s.Containers["deploy-api-1"].Image != "api@sha256:02" {
		r.t.Fatalf("containers not on B: %+v", s.Containers)
	}
	if s.LastDeployed != B {
		r.t.Fatalf("last deployed = %s", s.LastDeployed)
	}
	r.noViolations()
}

func TestDeployBlueGreenCommits(t *testing.T) {
	r := newRig(t)
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.assertLiveB()
	rec := r.last()
	if rec.State != journal.Committed {
		t.Fatalf("state %s", rec.State)
	}
	var names, reloads []string
	for _, s := range rec.History {
		if strings.HasPrefix(s.Name, "recreate-") {
			continue // the journalled compose windows
		}
		if s.Name == "caddy-reload" {
			reloads = append(reloads, s.Note)
			continue
		}
		names = append(names, s.Name)
	}
	if got := strings.Join(names, ","); got != "plan,prepare,validate,activate,verify,commit,committed" {
		t.Fatalf("history %s", got)
	}
	// Each switch of Caddy is noted, to the candidate and back (Known limits).
	if len(reloads) != 2 || !strings.HasPrefix(reloads[0], "web -> ") || !strings.HasSuffix(reloads[1], " -> web") {
		t.Fatalf("caddy reloads %v", reloads)
	}
	x := rec.Relays["web"]
	if x == nil || !x.Verified || !x.BackToService || !x.CandidateGone || x.NewRelease != "web-r2" || x.OldRelease != "web-r1" {
		t.Fatalf("relay %+v", x)
	}
	if r.h.S.Slept < 90 {
		t.Fatalf("the old container and the candidate should each be kept 45 s; slept %d", r.h.S.Slept)
	}
	// The log shows Caddy moved to the candidate before compose touched web,
	// and back only after.
	log := strings.Join(r.h.S.Log, "\n")
	ip := x.CandidateIP
	if !strings.HasPrefix(ip, "172.18.") {
		t.Fatalf("the relay should record the candidate's IP: %+v", x)
	}
	i1 := strings.Index(log, "retarget web -> "+ip)
	i2 := strings.Index(log, "up web web@sha256:02")
	i3 := strings.Index(log, "retarget "+ip+" -> web")
	if !(i1 >= 0 && i1 < i2 && i2 < i3) {
		t.Fatalf("relay order wrong:\n%s", log)
	}
	for _, l := range []string{"local", "release", "external", "smoke", "negative"} {
		if rec.Verifying[l] == "" {
			t.Errorf("verification layer %s missing: %v", l, rec.Verifying)
		}
	}
	if !strings.Contains(r.out.String(), "settings changed: KEY") || strings.Contains(r.out.String(), "two") {
		t.Fatalf("the plan must name the changed setting and never show its value:\n%s", r.out)
	}
	if _, err := os.Stat(filepath.Join(r.dir, "journal", "current")); !os.IsNotExist(err) {
		t.Fatal("the current pointer should be gone after a commit")
	}
}

func TestPlanStoredWithoutSecretValues(t *testing.T) {
	r := newRig(t)
	r.run("deploy")
	b, _ := json.Marshal(r.last())
	if strings.Contains(string(b), `"two"`) || strings.Contains(string(b), `"one"`) {
		t.Fatalf("a setting's value reached the journal: %s", b)
	}
	if !strings.Contains(string(b), `"env_changed":["KEY"]`) {
		t.Fatalf("the plan should name KEY: %s", b)
	}
}

func TestHeldCommitIsSkipped(t *testing.T) {
	r := newRig(t)
	r.h.S.Hold = B
	r.h.Save()
	if code := r.run("auto"); code != engine.ExitHeld {
		t.Fatalf("exit %d", code)
	}
	if r.last().State != journal.Skipped || r.h.S.Link != fake.Dir(A) {
		t.Fatal("a held commit must change nothing")
	}
}

func TestRewindRefused(t *testing.T) {
	r := newRig(t)
	r.h.S.Ancestors = map[string][]string{}
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitFailed {
		t.Fatalf("exit %d", code)
	}
	if !strings.Contains(r.out.String(), "rewind") || r.h.S.Link != fake.Dir(A) {
		t.Fatalf("expected a rewind refusal:\n%s", r.out)
	}
	e := r.engine()
	if code := e.Run(engine.Options{Action: "deploy", AllowRewind: true}); code != engine.ExitOK {
		t.Fatalf("--allow-rewind: exit %d\n%s", code, r.out)
	}
}

func TestComposeVariablesAndOverridesRefused(t *testing.T) {
	for _, c := range []struct{ file, body string }{
		{".env", "DOMAIN=x\nCOMPOSE_FILE=/tmp/evil.yml\n"},
		{".env", "  export DOCKER_HOST : tcp://x\n"},
		{"compose.override.yml", "services: {}\n"},
	} {
		r := newRig(t)
		r.h.S.Releases[fake.Dir(B)].Files[c.file] = c.body
		r.h.Save()
		if code := r.run("deploy"); code != engine.ExitFailed || r.h.S.Link != fake.Dir(A) {
			t.Fatalf("%s %q: exit %d, link %s", c.file, c.body, code, r.h.S.Link)
		}
	}
}

func TestPlanRefusals(t *testing.T) {
	cases := map[string]func(s *fake.Svc){
		"ports":     func(s *fake.Svc) { s.Ports = []string{`{"target":8080,"published":"8080"}`} },
		"strategy":  func(s *fake.Svc) { s.Labels = map[string]string{"vps-scaffold.deploy.strategy": "rolling"} },
		"drain":     func(s *fake.Svc) { s.Labels["vps-scaffold.deploy.drain"] = "5" },
		"migration": func(s *fake.Svc) { s.Labels["vps-scaffold.deploy.migration"] = "maybe" },
	}
	for name, mut := range cases {
		t.Run(name, func(t *testing.T) {
			r := newRig(t)
			s := r.h.S.Releases[fake.Dir(B)].Services["web"]
			s.Labels = map[string]string{"vps-scaffold.deploy.strategy": "blue-green"}
			mut(&s)
			r.h.S.Releases[fake.Dir(B)].Services["web"] = s
			r.h.Save()
			if code := r.run("deploy"); code != engine.ExitFailed {
				t.Fatalf("exit %d", code)
			}
			if !strings.Contains(r.out.String(), "REFUSED") || r.h.S.Link != fake.Dir(A) || r.h.S.CandidateRuns != 0 {
				t.Fatalf("expected a refusal before anything changed:\n%s", r.out)
			}
		})
	}
}

func TestIncompatibleMigrationIsStopFirst(t *testing.T) {
	r := newRig(t)
	s := r.h.S.Releases[fake.Dir(B)].Services["web"]
	s.Labels = map[string]string{"vps-scaffold.deploy.strategy": "blue-green", "vps-scaffold.deploy.migration": "incompatible"}
	r.h.S.Releases[fake.Dir(B)].Services["web"] = s
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	if r.h.S.CandidateRuns != 0 || !strings.Contains(r.out.String(), "web: changed, stop-first (the service declares an incompatible migration") {
		t.Fatalf("expected stop-first with its reason:\n%s", r.out)
	}
}

func TestDiskAdmissionRefuses(t *testing.T) {
	r := newRig(t)
	r.h.S.DiskFree = 200 << 20
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitFailed {
		t.Fatalf("exit %d", code)
	}
	if !strings.Contains(r.out.String(), "200 MB free before the image pull") || len(r.h.S.Pulled) != 0 || r.h.S.Link != fake.Dir(A) {
		t.Fatalf("expected a refusal before the pull:\n%s", r.out)
	}
	r2 := newRig(t)
	r2.h.S.Inodes = 10
	r2.h.Save()
	if code := r2.run("deploy"); code != engine.ExitFailed || !strings.Contains(r2.out.String(), "free inodes") {
		t.Fatalf("inodes: exit %d\n%s", code, r2.out)
	}
}

func TestPullFailureChangesNothing(t *testing.T) {
	r := newRig(t)
	r.h.S.Fail["pull"] = true
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitFailed || r.h.S.Link != fake.Dir(A) {
		t.Fatalf("exit %d", code)
	}
}

// The plan is bound to its inputs: a change between planning and activation
// is refused.
func TestInputsChangedAfterPlanRefused(t *testing.T) {
	for _, point := range []string{"planned", "pulled"} {
		t.Run(point, func(t *testing.T) {
			r := newRig(t)
			e := r.engine()
			e.CrashPoint = func(p string) {
				if p == point {
					r.h.S.Releases[fake.Dir(B)].Files[".generated/caddy/apps.caddy"] += "\n# changed\n"
					r.h.Save()
				}
			}
			if code := e.Run(engine.Options{Action: "deploy"}); code != engine.ExitFailed {
				t.Fatalf("exit %d", code)
			}
			if !strings.Contains(r.out.String(), "changed after the plan") || r.h.S.Link != fake.Dir(A) || r.h.S.CandidateRuns != 0 {
				t.Fatalf("expected a refusal:\n%s", r.out)
			}
		})
	}
	t.Run("image", func(t *testing.T) {
		r := newRig(t)
		e := r.engine()
		e.CrashPoint = func(p string) {
			if p == "pulled" {
				r.h.S.ImageIDs["web@sha256:02"] = "sha256:other"
				r.h.Save()
			}
		}
		if code := e.Run(engine.Options{Action: "deploy"}); code != engine.ExitFailed || !strings.Contains(r.out.String(), "images changed") {
			t.Fatalf("exit %d\n%s", code, r.out)
		}
	})
}

func TestLinkMovedBeforeActivateRefused(t *testing.T) {
	r := newRig(t)
	e := r.engine()
	e.CrashPoint = func(p string) {
		if p == "activate" {
			r.h.S.Link = fake.Dir(B)
			r.h.Save()
		}
	}
	if code := e.Run(engine.Options{Action: "deploy"}); code != engine.ExitFailed {
		t.Fatalf("exit %d", code)
	}
	if r.h.S.CandidateRuns != 0 {
		t.Fatal("nothing may start once the link moved")
	}
}

func TestNoMemoryHeadroomIsStopFirstAndLoud(t *testing.T) {
	r := newRig(t)
	r.h.S.MemAvailable = 100 << 20
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	if r.h.S.CandidateRuns != 0 || !r.hasNotification("brought up stop-first") {
		t.Fatalf("expected a loud stop-first: %v\n%s", r.h.S.Notifications, r.out)
	}
	var p struct {
		Services []struct{ Name, Strategy, Reason string }
	}
	_ = json.Unmarshal(r.last().Plan, &p)
	for _, s := range p.Services {
		if s.Name == "web" && (s.Strategy != "stop-first" || !strings.Contains(s.Reason, "MiB")) {
			t.Fatalf("plan records %+v", s)
		}
	}
}

func TestCandidateNotReadyKeepsOld(t *testing.T) {
	r := newRig(t)
	r.h.S.Fail["ready:web-candidate"] = true
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitFailed {
		t.Fatalf("exit %d", code)
	}
	s := r.h.S
	if s.Link != fake.Dir(A) || s.Containers["deploy-web-1"].Image != "web@sha256:01" || s.Containers["deploy-api-1"].Image != "api@sha256:01" {
		t.Fatalf("the old release must keep running untouched: %+v", s.Containers)
	}
	if _, ok := s.Containers["web-candidate"]; ok || strings.Join(s.Dials, ",") != "web:8080,api:9000,auth:9091" {
		t.Fatalf("candidate left or Caddy moved: %v", s.Dials)
	}
	if s.Hold != B || !r.hasNotification("candidate failed") || s.HooksRun != 0 {
		t.Fatalf("hold %q notes %v hooks %d", s.Hold, s.Notifications, s.HooksRun)
	}
	r.noViolations()
}

func TestCandidateServesWrongReleaseMovesCaddyBack(t *testing.T) {
	r := newRig(t)
	r.h.S.Fail["release:web-candidate"] = true
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitFailed {
		t.Fatalf("exit %d", code)
	}
	s := r.h.S
	if strings.Join(s.Dials, ",") != "web:8080,api:9000,auth:9091" || s.Link != fake.Dir(A) {
		t.Fatalf("Caddy should be back on the old web: %v", s.Dials)
	}
	if _, ok := s.Containers["web-candidate"]; ok {
		t.Fatal("candidate left behind")
	}
	if !strings.Contains(strings.Join(s.Log, "\n"), " -> web") || strings.Contains(strings.Join(s.Log, "\n"), "retarget web -> web-candidate") {
		t.Fatalf("expected a move back: %v", s.Log)
	}
	r.noViolations()
}

func TestCaddyRefusesSwitch(t *testing.T) {
	r := newRig(t)
	r.h.S.Fail["retarget:web-candidate"] = true
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitFailed || r.h.S.Link != fake.Dir(A) {
		t.Fatalf("exit %d", code)
	}
	if _, ok := r.h.S.Containers["web-candidate"]; ok {
		t.Fatal("candidate left behind")
	}
	// The refused switch loaded no configuration, so it is not noted as a
	// reload (the end-to-end check's known-limit window).
	var steps []string
	for _, st := range r.last().History {
		if strings.HasPrefix(st.Name, "caddy-reload") {
			steps = append(steps, st.Name)
		}
	}
	if len(steps) != 1 || steps[0] != "caddy-reload-failed" {
		t.Fatalf("caddy steps %v", steps)
	}
}

func TestRecreateFailureLeavesCandidateServing(t *testing.T) {
	r := newRig(t)
	r.h.S.Fail["up:web"] = true
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitAttention {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	s := r.h.S
	if c := s.Containers["web-candidate"]; c == nil || !strings.Contains(strings.Join(s.Dials, ","), c.IP+":8080") {
		t.Fatalf("Caddy should stay on the verified candidate: %v", s.Dials)
	}
	cur, _ := r.j.Current()
	if cur == nil || cur.State != journal.NeedsAttention {
		t.Fatalf("expected a current record needing attention: %+v", cur)
	}
	// While the service still cannot come up, a new run stops at reconcile.
	r.out.Reset()
	if code := r.run("deploy"); code != engine.ExitAttention {
		t.Fatalf("second run exit %d\n%s", code, r.out)
	}
	// Once it can, the next run moves Caddy back and finishes.
	delete(s.Fail, "up:web")
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("third run exit %d\n%s", code, r.out)
	}
	r.assertLiveB()
}

func TestVerifyFailureRollsBackWhenNoImageChanged(t *testing.T) {
	r := newRig(t)
	// B changes only a route file, no image.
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
	if r.last().State != journal.RolledBack || r.h.S.Link != fake.Dir(A) || r.h.S.Hold != B || r.h.S.LastDeployed != A {
		t.Fatalf("expected a rollback to A: state %s link %s hold %s", r.last().State, r.h.S.Link, r.h.S.Hold)
	}
	if !r.hasNotification("rolled back to aaaaaaa") {
		t.Fatalf("notes %v", r.h.S.Notifications)
	}
}

// M5: a layer other than the local probes alerts and never rolls back, even
// when nothing but routes changed.
func TestNonLocalLayerFailureNeverRollsBack(t *testing.T) {
	r := newRig(t)
	b, a := r.h.S.Releases[fake.Dir(B)], r.h.S.Releases[fake.Dir(A)]
	for n, sv := range a.Services {
		x := b.Services[n]
		x.Image, x.Env = sv.Image, sv.Env
		b.Services[n] = x
	}
	r.h.S.Fail["smoke"] = true
	r.h.Save()
	// The deploy stays live and has been alerted, so the run exits 6, which
	// auto-deploy reads as handled: one alert, not a second from OnFailure.
	if code := r.run("deploy"); code != engine.ExitLiveChecksFailed {
		t.Fatalf("exit %d", code)
	}
	if r.last().State != journal.Failed || r.h.S.Link != fake.Dir(B) || !strings.Contains(r.last().Outcome, "only they roll a deploy back") {
		t.Fatalf("state %s outcome %s", r.last().State, r.last().Outcome)
	}
	if !strings.Contains(r.last().Verifying["smoke"], "synthetic user") || !r.hasNotification("Deploy checks failed") {
		t.Fatalf("layers %v notes %v", r.last().Verifying, r.h.S.Notifications)
	}
}

func TestExternalLayerFailureFailsTheDeploy(t *testing.T) {
	r := newRig(t)
	r.h.S.Fail["external"] = true
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitLiveChecksFailed || !strings.Contains(r.last().Verifying["external"], "502") {
		t.Fatalf("exit %d layers %v", code, r.last().Verifying)
	}
}

func TestRollbackAction(t *testing.T) {
	r := newRig(t)
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatal(code)
	}
	if code := r.run("rollback"); code != engine.ExitOK {
		t.Fatalf("rollback exit %d\n%s", code, r.out)
	}
	s := r.h.S
	if s.Link != fake.Dir(A) || s.Hold != B || s.Containers["deploy-web-1"].Image != "web@sha256:01" {
		t.Fatalf("link %s hold %s", s.Link, s.Hold)
	}
	if !r.hasNotification("Rolled back to aaaaaaa") {
		t.Fatalf("notes %v", s.Notifications)
	}
	r.noViolations()
}

func TestRedeploySameCommit(t *testing.T) {
	r := newRig(t)
	r.run("deploy")
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	if !strings.Contains(r.out.String(), "already deployed") || r.h.S.CandidateRuns != 1 {
		t.Fatalf("a redeploy of the same commit changes nothing blue/green (runs %d)\n%s", r.h.S.CandidateRuns, r.out)
	}
}

func TestReconcileRemovesStrayCandidate(t *testing.T) {
	r := newRig(t)
	// A candidate a finished deploy in the journal started is removed.
	r.run("deploy")
	id := r.last().ID
	r.h.S.Containers["web-candidate"] = &fake.Ctr{Name: "web-candidate", Service: "web", Image: "web@sha256:02", Running: true, Ready: true, CandidateOf: "web", DeployID: id, IP: "172.18.0.99"}
	// One that only carries the label, with no deploy of this engine behind
	// it, is left alone (M1).
	r.h.S.Containers["api-candidate"] = &fake.Ctr{Name: "api-candidate", Service: "api", Image: "x", Running: true, Ready: true, CandidateOf: "api", DeployID: "20991231T000000Z-0badc0de", IP: "172.18.0.98"}
	r.h.Save()
	if code := r.engine().Reconcile(); code != engine.ExitOK {
		t.Fatalf("exit %d", code)
	}
	if _, ok := r.h.S.Containers["web-candidate"]; ok {
		t.Fatal("stray candidate kept")
	}
	if _, ok := r.h.S.Containers["api-candidate"]; !ok {
		t.Fatal("a container that only carries the label was removed")
	}
}

func TestReconcileUnreadableCaddy(t *testing.T) {
	// No relay had moved traffic: the deploy goes on, and the blue/green
	// service cannot be relayed without Caddy, so it fails before any change.
	r := newRig(t)
	r.h.S.Fail["caddy"] = true
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitFailed || r.h.S.Link != fake.Dir(A) {
		t.Fatalf("exit %d", code)
	}
	// A relay had moved traffic to the candidate: a person must look.
	r2 := newRig(t)
	e := r2.engine()
	e.CrashPoint = func(p string) {
		if p == "relay:web:to-candidate" {
			r2.h.S.Fail["caddy"] = true
			r2.h.Save()
			panic("killed")
		}
	}
	func() {
		defer func() { _ = recover() }()
		e.Run(engine.Options{Action: "deploy"})
	}()
	if code := r2.run("deploy"); code != engine.ExitAttention {
		t.Fatalf("exit %d\n%s", code, r2.out)
	}
}

func TestPrepareFailureChangesNothing(t *testing.T) {
	r := newRig(t)
	r.h.S.Fail["prepare"] = true
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitFailed || r.last().State != journal.Failed || r.h.S.Link != fake.Dir(A) {
		t.Fatalf("exit %d", code)
	}
}

func TestHookFailureFails(t *testing.T) {
	r := newRig(t)
	r.h.S.Fail["hooks"] = true
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitFailed {
		t.Fatalf("exit %d", code)
	}
}

func TestHookFailureMovesCaddyBack(t *testing.T) {
	r := newRig(t)
	r.h.S.Fail["hooks"] = true
	r.h.Save()
	r.run("deploy")
	if _, ok := r.h.S.Containers["web-candidate"]; ok || strings.Join(r.h.S.Dials, ",") != "web:8080,api:9000,auth:9091" {
		t.Fatalf("candidate %v dials %v", r.h.S.Containers, r.h.S.Dials)
	}
	r.noViolations()
}

// An automatic rollback that came up and was recorded exits 7, as the
// shell's does (vps-deploy.j2 1138 and 1155-1161, then 1371), which
// auto-deploy reads as already alerted: the one alert says when the restored
// release failed its probes too, or the hold could not be written. A rollback
// that could not be recorded exits 1.
func TestAutomaticRollbackExitCodes(t *testing.T) {
	for _, tc := range []struct {
		name     string
		prevFail bool
		fail     string
		want     int
	}{
		{"clean", false, "", engine.ExitRolledBack},
		{"previous release fails too", true, "", engine.ExitRolledBack},
		{"the hold cannot be recorded", false, "hold", engine.ExitRolledBack},
		{"last-deployed cannot be recorded", false, "record:" + A, engine.ExitFailed},
	} {
		t.Run(tc.name, func(t *testing.T) {
			r := newRig(t)
			b, a := r.h.S.Releases[fake.Dir(B)], r.h.S.Releases[fake.Dir(A)]
			for n, s := range a.Services {
				x := b.Services[n]
				x.Image, x.Env = s.Image, s.Env
				b.Services[n] = x
			}
			r.h.S.Fail["probes:"+fake.Dir(B)] = true
			r.h.S.Fail["probes:"+fake.Dir(A)] = tc.prevFail
			if tc.fail != "" {
				r.h.S.Fail[tc.fail] = true
			}
			r.h.Save()
			if code := r.run("deploy"); code != tc.want {
				t.Fatalf("exit %d, want %d\n%s", code, tc.want, r.out)
			}
			if r.last().State != journal.RolledBack || r.h.S.Link != fake.Dir(A) || !r.hasNotification("rolled back to") {
				t.Fatalf("state %s link %s notes %v", r.last().State, r.h.S.Link, r.h.S.Notifications)
			}
		})
	}
}
