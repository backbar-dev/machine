package engine_test

import (
	"testing"

	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/fake"
	"github.com/backbar-dev/machine/deployd/internal/journal"
)

// vps-release exits 3 when the two-signature rule holds a change for an
// administrator's signature (spec A7.1). It has sent the one alert itself, so
// the engine exits 3 as well (auto-deploy reads that as handled), sends no
// alert, and changes nothing on the host.
func TestPrepareHeldForApprovalExitsHeldAndChangesNothing(t *testing.T) {
	r := newRig(t)
	r.h.S.Fail["release-held"] = true
	r.h.Save()
	before := len(r.h.S.Log)
	if code := r.run("auto"); code != engine.ExitHeld {
		t.Fatalf("exit %d, want %d\n%s", code, engine.ExitHeld, r.out)
	}
	s := r.h.S
	if s.Link != fake.Dir(A) || s.LastDeployed != A || s.HooksRun != 0 {
		t.Fatalf("link %s last %s hooks %d", s.Link, s.LastDeployed, s.HooksRun)
	}
	if len(s.Notifications) != 0 {
		t.Fatalf("the engine alerted: %v", s.Notifications)
	}
	for _, l := range s.Log[before:] {
		if len(l) >= 7 && (l[:7] == "switch " || l[:3] == "up ") {
			t.Fatalf("a held change reached the host: %v", s.Log[before:])
		}
	}
	if rec := r.last(); rec.State != journal.Skipped || rec.ExitCode != engine.ExitHeld {
		t.Fatalf("record %s %d", rec.State, rec.ExitCode)
	}
}
