package engine_test

// The independent review's adversarial tests (2026-12-07), kept as they were
// written: each one fails on the engine the review read.

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/fake"
	"github.com/backbar-dev/machine/deployd/internal/journal"
)

// A1: a legitimate app whose service name ends in -candidate.
func TestReviewCandidateSuffixApp(t *testing.T) {
	r := newRig(t)
	s := r.h.S
	s.Dials = append(s.Dials, "pay-candidate:80")
	s.Containers["deploy-pay-1"] = &fake.Ctr{Name: "deploy-pay-1", Service: "pay", Image: "pay@1", Running: true, Ready: true}
	s.Containers["deploy-pay-candidate-1"] = &fake.Ctr{Name: "deploy-pay-candidate-1", Service: "pay-candidate", Image: "pc@1", Running: true, Ready: true}
	r.h.Save()
	code := r.engine().Reconcile()
	t.Logf("reconcile exit %d; dials now %v\n%s", code, s.Dials, r.out)
	for _, d := range s.Dials {
		if d == "pay:80" {
			t.Errorf("FINDING: reconcile moved the pay-candidate app's traffic to the pay app")
		}
	}
}

// A2: an app named shop-candidate with no app named shop: every deploy blocked.
func TestReviewCandidateSuffixAppBlocks(t *testing.T) {
	r := newRig(t)
	s := r.h.S
	s.Dials = append(s.Dials, "shop-candidate:80")
	s.Containers["deploy-shop-candidate-1"] = &fake.Ctr{Name: "deploy-shop-candidate-1", Service: "shop-candidate", Image: "sc@1", Running: true, Ready: true}
	r.h.Save()
	code := r.run("deploy")
	if code == engine.ExitAttention {
		t.Errorf("FINDING: an app named shop-candidate blocks every deploy (exit %d)\n%s", code, r.out)
	}
}

// A3: a journal written by a future engine (schema 2, unknown state).
func TestReviewFutureSchemaJournal(t *testing.T) {
	r := newRig(t)
	id := "20991231T000000Z-deadbeef"
	rec := fmt.Sprintf(`{"id":%q,"schema":2,"action":"deploy","state":"cutover-v2","relays_v2":{"web":{"phase":"traffic-on-candidate"}},"exit_code":0}`, id)
	_ = os.WriteFile(filepath.Join(r.dir, "journal", id+".json"), []byte(rec), 0o600)
	_ = os.WriteFile(filepath.Join(r.dir, "journal", "current"), []byte(id+"\n"), 0o600)
	code := r.run("deploy")
	if code != engine.ExitAttention {
		t.Errorf("FINDING: a schema-2 journal with an unknown state was accepted (exit %d)\n%s", code, r.out)
	}
}

// A4: crash after the automatic rollback switched the link and recorded the
// hold, before compose brought the previous release up; then auto-deploy.
func TestReviewCrashAfterRollbackSwitchThenAuto(t *testing.T) {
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
			_ = r.h.World().Releases.Hold(B)
			panic("killed")
		}
	}
	func() { defer func() { _ = recover() }(); e.Run(engine.Options{Action: "deploy"}) }()
	nlog := len(r.h.S.Log)
	r.out.Reset()
	code := r.run("auto")
	var ups []string
	for _, l := range r.h.S.Log[nlog:] {
		if strings.HasPrefix(l, "up ") {
			ups = append(ups, l)
		}
	}
	t.Logf("auto exit %d, link %s, compose ups after the crash: %v\n%s", code, r.h.S.Link, ups, r.out)
	if code == engine.ExitHeld && len(ups) == 0 {
		t.Errorf("FINDING: link is back on A but nothing brought A's containers up; the held auto run skipped (exit %d)", code)
	}
	// Added after the fix: the run must also succeed, not fail some other way.
	if code != engine.ExitOK || r.h.S.Link != fake.Dir(A) {
		t.Errorf("the held auto run should bring A up and commit (exit %d, link %s)", code, r.h.S.Link)
	}
}

// A5: a backward clock jump; the run's own record is pruned at once.
func TestReviewBackwardClockPrunesOwnRecord(t *testing.T) {
	r := newRig(t)
	for i := 0; i < 50; i++ {
		id := fmt.Sprintf("20261201T0000%02dZ-0000%04x", i, i)
		_ = os.WriteFile(filepath.Join(r.dir, "journal", id+".json"), []byte(`{"id":"`+id+`","schema":1,"state":"committed"}`), 0o600)
	}
	r.j.Now = func() time.Time { return time.Date(2020, 1, 1, 0, 0, 0, 0, time.UTC) }
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("exit %d", code)
	}
	ents, _ := os.ReadDir(filepath.Join(r.dir, "journal"))
	found := false
	for _, e := range ents {
		if strings.HasPrefix(e.Name(), "2020") {
			found = true
		}
	}
	last, _ := r.j.Last()
	if !found {
		t.Errorf("FINDING: after a backward clock jump the committed run's own record was pruned; status shows %s (%s)", last.ID, last.State)
	}
	_ = journal.Committed
}
