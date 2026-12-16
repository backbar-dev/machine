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
	if !strings.Contains(r.out.String(), "answered GET / on port 9000 with status 500") {
		t.Fatalf("the failure does not name the answer\n%s", r.out)
	}
	// The alert names what the copy answered, not containers that are not running.
	if !alerted(r, "answered GET / on port 9000 with status 500") || alerted(r, "These are not running") {
		t.Fatalf("the alert does not name the answer: %v", r.h.S.Bodies)
	}
}

// A hand-written .caddy that dials the copy on another port than site.port
// would pass the probe (a gated site's 302 passes) while signed-in people
// received 502. The deploy holds it, naming both ports.
func TestAnswersHoldACaddyDialOnAnotherPort(t *testing.T) {
	r := answersRig(t, 0, map[string]string{plan.LabelAnswers: "/", plan.LabelPort: "8080"})
	if code := r.run("deploy"); code == engine.ExitOK {
		t.Fatalf("Caddy dials api:9000 and the copy listens on 8080, yet the deploy passed\n%s", r.out)
	}
	want := "Caddy dials api:9000, but api listens on port 8080 (site.port)"
	if !strings.Contains(r.out.String(), want) || !alerted(r, want) {
		t.Fatalf("the deploy does not name the two ports\n%s\n%v", r.out, r.h.S.Bodies)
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

// Caddy's dial host is compared without regard to case, as DNS compares it.
func TestAnswersHoldADialInAnotherCase(t *testing.T) {
	r := answersRig(t, 0, map[string]string{plan.LabelAnswers: "/", plan.LabelPort: "8080"})
	files := r.h.S.Releases[fake.Dir(B)].Files
	files[".generated/caddy/apps.caddy"] = strings.Replace(files[".generated/caddy/apps.caddy"], "api:9000", "API:9000", 1)
	r.h.S.Dials = []string{"web:8080", "API:9000", "auth:9091"}
	if code := r.run("deploy"); code == engine.ExitOK {
		t.Fatalf("Caddy dials API:9000 and api listens on 8080, yet the deploy passed\n%s", r.out)
	}
	if !strings.Contains(r.out.String(), "Caddy dials API:9000, but api listens on port 8080") {
		t.Fatalf("the deploy does not name the two ports\n%s", r.out)
	}
}

// alerted reports whether an alert's body holds sub.
func alerted(r *rig, sub string) bool {
	for _, b := range r.h.S.Bodies {
		if strings.Contains(b, sub) {
			return true
		}
	}
	return false
}
