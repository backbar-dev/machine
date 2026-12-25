package engine_test

import (
	"testing"

	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/fake"
)

// The stack gate the shell runs (vps-deploy-stack-gate) refuses a deploy on
// the engine path too: the drift of .generated/caddy from its sources, a
// stack that breaks the separation between apps (render-egress.py --verify,
// including declared links), and a service on another app's uid
// (render-app-uids.py --verify). A gate that cannot run refuses as well.
// Each refusal changes nothing: the link stays on the running release, no
// container is touched, and one alert names the reason.
func TestStackGateRefusesTheDeploy(t *testing.T) {
	for _, tc := range []struct{ fail, title string }{
		{"stack:rendered files", "Deploy refused: rendered files"},
		{"stack:outbound access", "Deploy refused: outbound access"},
		{"stack:volume owners", "Deploy refused: volume owners"},
		{"stack:Caddy configuration", "Deploy refused: Caddy configuration"},
		{"stack-cannot-run", "Deploy refused: the stack gate could not run"},
	} {
		t.Run(tc.fail, func(t *testing.T) {
			r := newRig(t)
			before := len(r.h.S.Log)
			r.h.S.Fail[tc.fail] = true
			r.h.Save()
			if code := r.run("deploy"); code != engine.ExitFailed {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			if r.h.S.Link != fake.Dir(A) {
				t.Fatalf("the link moved to %s", r.h.S.Link)
			}
			if !r.hasNotification(tc.title) || len(r.h.S.Notifications) != 1 {
				t.Fatalf("notifications %v", r.h.S.Notifications)
			}
			for _, l := range r.h.S.Log[before:] {
				if len(l) > 2 && l[:2] == "up" {
					t.Fatalf("a container was brought up: %v", r.h.S.Log[before:])
				}
			}
		})
	}
}
