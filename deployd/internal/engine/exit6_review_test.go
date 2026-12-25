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
// blocked because the commit changes an app deploy hook: the deploy stays live and
// broken. This is not "a non-local check failed".
func TestReviewLocalFailureNoRollbackExitCode(t *testing.T) {
	r := newRig(t)
	r.h.S.Releases[fake.Dir(B)].Files["apps/api/deploy.sh"] = "#!/bin/sh\n"
	r.h.S.Fail["probes:"+fake.Dir(B)] = true
	r.h.Save()
	code := r.run("auto")
	t.Logf("exit %d link %s hold %s notes %v", code, r.h.S.Link, r.h.S.Hold, r.h.S.Notifications)
	if code == 6 {
		t.Errorf("FINDING: local probes failed and nothing was rolled back, yet the exit is 6, which auto-deploy and the resume unit treat as success")
	}
	// 8, as the shell's (vps-deploy.j2 1376-1377): live, not rolled back,
	// and the one alert has gone, which auto-deploy reads as handled.
	if code != engine.ExitLiveNotRolledBack {
		t.Errorf("exit %d, want 8", code)
	}
}

// The reviewer's second reproduction on #387: the local probes fail, and the
// journal cannot be written from the verify step on. The failed probes
// still need their alert. The caller must also see that the journal could
// not be closed, so it cannot treat this as a handled failure.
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
	if code != engine.ExitFailed || !strings.Contains(r.out.String(), "cannot write the deploy journal") {
		t.Errorf("exit %d, want a journal failure", code)
	}
	if len(r.h.S.Notifications) != 1 || !r.hasNotification("Deploy probes failed") {
		t.Errorf("want one local failure alert, got %v", r.h.S.Notifications)
	}
	if strings.Contains(r.out.String(), "because the local probes passed") {
		t.Errorf("the outcome says the local probes passed")
	}
}
