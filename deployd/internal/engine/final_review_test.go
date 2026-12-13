package engine_test

import (
	"testing"

	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/fake"
)

// F1: crash after the switch, mid relay; the next run reconciles, then fails
// before activation (e.g. the fetch fails at boot). The interrupted record is
// closed and no record is current, so auto-deploy (link == tip) never retries.
func TestFinalInterruptForgottenWhenNextRunFailsEarly(t *testing.T) {
	r := newRig(t)
	e := r.engine()
	e.CrashPoint = func(p string) {
		if p == "relay:web:old-drained" {
			panic("killed")
		}
	}
	func() { defer func() { _ = recover() }(); e.Run(engine.Options{Action: "deploy"}) }()
	r.h.S.Fail["prepare"] = true
	r.h.Save()
	r.out.Reset()
	code := r.run("auto")
	cur, _ := r.j.Current()
	s := r.h.S
	t.Logf("exit %d current %v link %s last %s web %s api %s\n%s", code, cur != nil, s.Link, s.LastDeployed, s.Containers["deploy-web-1"].Image, s.Containers["deploy-api-1"].Image, r.out)
	// Adapted after the fix: the durable bring-up marker (journal/converge)
	// is what remembers the interruption once the record is closed.
	_, converge := r.j.ConvergeNeeded()
	if cur == nil && !converge && s.Link == fake.Dir(B) && s.LastDeployed != B {
		t.Errorf("FINDING F1: the link is on B, B was never brought up/recorded, and no record is current, so auto-deploy (current==tip) exits 0 from now on")
	}
}

// F2: a kit image for a service Caddy does not route to (a worker), declared
// migration none, with no strategy label: default blue/green cannot relay it.
func TestFinalDefaultBlueGreenWorker(t *testing.T) {
	r := newRig(t)
	s := r.h.S
	for _, d := range []string{fake.Dir(A), fake.Dir(B)} {
		img := "worker@sha256:01"
		if d == fake.Dir(B) {
			img = "worker@sha256:02"
		}
		s.Releases[d].Services["worker"] = fake.Svc{Image: img, Labels: map[string]string{"vps-scaffold.deploy.migration": "none"}}
		s.ImageIDs[img] = "sha256:w" + img[len(img)-2:]
	}
	s.KitImages = map[string]bool{"worker@sha256:02": true}
	s.Containers["deploy-worker-1"] = &fake.Ctr{Name: "deploy-worker-1", Service: "worker", Image: "worker@sha256:01", Running: true, Ready: true, IP: "10.9.9.9"}
	r.h.Save()
	code := r.run("deploy")
	t.Logf("exit %d hold %q link %s worker %s notes %v\n%s", code, s.Hold, s.Link, s.Containers["deploy-worker-1"].Image, s.Notifications, r.out)
	if code != engine.ExitOK {
		t.Errorf("FINDING F2: a kit worker declaring migration none, which a plain recreate deploys, stops the deploy (exit %d) and holds %s", code, short(s.Hold))
	}
}

// F3: the converge run after a crash at the rollback switch hits a candidate
// failure; Phase A's Hold(r.NewHead) replaces the hold on the failed tip with
// the live commit, so auto-deploy would deploy the rolled-back tip again.
func TestFinalConvergeCandidateFailureMovesHold(t *testing.T) {
	r := newRig(t)
	b, a := r.h.S.Releases[fake.Dir(B)], r.h.S.Releases[fake.Dir(A)]
	for n, sv := range a.Services {
		x := b.Services[n]
		x.Env = sv.Env
		if n == "api" {
			x.Image = sv.Image
		}
		b.Services[n] = x
	}
	r.h.S.Fail["probes:"+fake.Dir(B)] = true
	r.h.Save()
	e := r.engine()
	e.CrashPoint = func(p string) {
		if p == "rollback-switched" {
			_ = r.h.World().Releases.Hold(B)
			panic("killed")
		}
	}
	func() { defer func() { _ = recover() }(); e.Run(engine.Options{Action: "deploy"}) }()
	t.Logf("after crash: link %s hold %s web %s", r.h.S.Link, short(r.h.S.Hold), r.h.S.Containers["deploy-web-1"].Image)
	r.h.S.Fail["ready:web-candidate"] = true
	delete(r.h.S.Fail, "probes:"+fake.Dir(B))
	r.h.Save()
	r.out.Reset()
	code := r.run("auto")
	t.Logf("auto exit %d link %s hold %s\n%s", code, r.h.S.Link, short(r.h.S.Hold), r.out)
	if r.h.S.Hold != B {
		t.Errorf("FINDING F3: the hold on the rolled-back tip B was replaced by %q; auto-deploy (held != tip) would deploy B again", short(r.h.S.Hold))
	}
}

func short(s string) string {
	if len(s) > 7 {
		return s[:7]
	}
	return s
}
