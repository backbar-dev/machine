package engine_test

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/fake"
)

// The local probes fail (sites do not answer as declared), and the rollback is
// blocked because api's image change is undeclared: the deploy stays live and
// broken. This is not "a non-local check failed".
func TestReviewLocalFailureNoRollbackExitCode(t *testing.T) {
	r := newRig(t)
	r.h.S.Fail["probes:"+fake.Dir(B)] = true
	r.h.Save()
	code := r.run("auto")
	t.Logf("exit %d link %s hold %s notes %v", code, r.h.S.Link, r.h.S.Hold, r.h.S.Notifications)
	if code == 6 {
		t.Errorf("FINDING: local probes failed and nothing was rolled back, yet the exit is 6, which auto-deploy and the resume unit treat as success")
	}
	if code != 1 {
		t.Errorf("exit %d, want 1: a live deploy whose local probes failed must fail the run", code)
	}
}

// The reviewer's second reproduction on #387: the local probes fail, and the
// journal cannot be written from the verify step on, so the verification's
// own save fails. The run must still read the failure as a local one and
// exit 1, not 6.
func TestReviewJournalUnwritableAtVerifyExitCode(t *testing.T) {
	r := newRig(t)
	r.h.S.Fail["probes:"+fake.Dir(B)] = true
	r.h.Save()
	jdir := filepath.Join(r.dir, "journal")
	e := r.engine()
	e.CrashPoint = func(point string) {
		if point != "verify" {
			return
		}
		// Root ignores file modes, so the journal is made unwritable by
		// putting a plain file where its directory was.
		if err := os.Rename(jdir, jdir+".moved"); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(jdir, nil, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	code := e.Run(engine.Options{Action: "auto"})
	t.Logf("exit %d\n%s", code, r.out)
	if code != engine.ExitFailed {
		t.Errorf("exit %d, want 1: the local probes failed and the journal could not record it", code)
	}
	if strings.Contains(r.out.String(), "because the local probes passed") {
		t.Errorf("the outcome says the local probes passed")
	}
}
