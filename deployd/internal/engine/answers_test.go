package engine_test

import (
	"strings"
	"testing"

	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/fake"
	"github.com/backbar-dev/machine/deployd/internal/plan"
)

// A service with no health check of its own declares the path the deploy
// asks after compose up (backbar.yaml, A2.1): it is ready once it answers
// below 500, so a redirect to sign in or a 404 passes and a 500 does not.
func answersRig(t *testing.T, status int, labels map[string]string) *rig {
	r := newRig(t)
	s := r.h.S.Releases[fake.Dir(B)].Services["api"]
	s.Labels = labels
	r.h.S.Releases[fake.Dir(B)].Services["api"] = s
	if status != 0 {
		r.h.S.Answer = map[string]int{"api/": status}
	}
	return r
}

func TestAnswersBelow500PassTheWait(t *testing.T) {
	for _, status := range []int{200, 302, 404, 499} {
		r := answersRig(t, status, map[string]string{plan.LabelAnswers: "/", plan.LabelPort: "9000"})
		if code := r.run("deploy"); code != engine.ExitOK {
			t.Fatalf("status %d: exit %d\n%s", status, code, r.out)
		}
		if !strings.Contains(r.out.String(), "api answered / with") {
			t.Fatalf("status %d: the wait did not ask api\n%s", status, r.out)
		}
	}
}

func TestAnswer500FailsTheWait(t *testing.T) {
	r := answersRig(t, 500, map[string]string{plan.LabelAnswers: "/", plan.LabelPort: "9000"})
	if code := r.run("deploy"); code == engine.ExitOK {
		t.Fatalf("a service that answers 500 was taken as ready\n%s", r.out)
	}
	if !strings.Contains(r.out.String(), "did not answer / below 500") {
		t.Fatalf("the failure does not name the wait\n%s", r.out)
	}
}

func TestAnswersNeedsAPlainPathAndAPort(t *testing.T) {
	for _, labels := range []map[string]string{
		{plan.LabelAnswers: "/x?y", plan.LabelPort: "9000"},
		{plan.LabelAnswers: "/"},
		{plan.LabelAnswers: "x", plan.LabelPort: "9000"},
	} {
		r := answersRig(t, 0, labels)
		if code := r.run("deploy"); code == engine.ExitOK {
			t.Fatalf("labels %v were accepted\n%s", labels, r.out)
		}
	}
}
