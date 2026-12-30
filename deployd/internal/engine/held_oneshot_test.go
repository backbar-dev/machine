package engine_test

import (
	"reflect"
	"slices"
	"strings"
	"testing"

	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/fake"
	"github.com/backbar-dev/machine/deployd/internal/journal"
)

// A gate holds notes, which keeps data and has one-shot services that prepare
// it, while web and api change in the same push. Nothing of notes may start:
// Compose would run the one-shot services for a version that does not, and take
// their normal end for a failure of the whole deploy.
func TestAHeldAppHoldsItsOneShotServices(t *testing.T) {
	held := []string{"notes", "notes--init", "notes-seed", "notes-uid-init"}
	for name, c := range map[string]struct {
		gate func(*fake.State)
		want int
	}{
		"by its declaration": {func(s *fake.State) {
			s.DeclHolds = []engine.Hold{{App: "notes", Services: []string{"notes"}, Why: "it asks for more"}}
		}, engine.ExitOK},
		"by its own check": {func(s *fake.State) { s.PrecheckHeld = []string{"notes"} }, engine.ExitAppHeld},
	} {
		for _, probes := range []string{"pass", "fail"} {
			t.Run(name+", and the probes "+probes, func(t *testing.T) {
				// Both versions keep their data in the same form, so no person has to agree first.
				r := notesRig(t, fake.App{Version: 1, Labels: map[string]string{"run.backbar.data": fake.Value("1")}})
				sh := func(words string) []string { return []string{"/bin/sh", "-c", words} }
				for _, d := range []string{fake.Dir(A), fake.Dir(B)} {
					all := r.h.S.Releases[d].Services
					notes := all["notes"]
					notes.Awaits = []string{"notes-uid-init", "notes--init"}
					all["notes"] = notes
					all["notes-uid-init"] = fake.Svc{Image: busybox(1), User: "0:0", Alone: true, Command: sh(uidInit), Volumes: map[string]string{"/v/notes": "notes"}}
					// One that has a one-shot service of its own.
					all["notes--init"] = fake.Svc{Image: busybox(1), User: "0:0", Alone: true, Awaits: []string{"notes-seed"}, Volumes: map[string]string{"/data": "notes"}}
					all["notes-seed"] = fake.Svc{Image: busybox(1), User: "0:0", Alone: true, Volumes: map[string]string{"/data": "notes"}}
				}
				r.h.S.ImageIDs[busybox(1)] = "sha256:id-of-" + busybox(1)
				for _, n := range held[1:] {
					r.h.S.Containers["deploy-"+n+"-1"] = &fake.Ctr{Name: "deploy-" + n + "-1", Service: n, Image: busybox(1), From: fake.Dir(A), Volumes: r.h.S.Containers["deploy-notes-1"].Volumes}
				}
				c.gate(r.h.S)
				r.h.S.Fail["probes:"+fake.Dir(B)] = probes == "fail"
				r.h.Save()
				before := map[string]fake.Ctr{}
				for _, n := range held {
					before[n] = *r.h.S.Containers["deploy-"+n+"-1"]
				}
				said, logged := len(r.h.S.Notifications), len(r.h.S.Log)

				code := r.run("auto")

				live, image, state, want := B, "02", journal.Committed, c.want
				alerts := 0
				if len(r.h.S.DeclHolds) > 0 {
					alerts = 1 // the pre-deploy check sends its own, on a real server
				}
				if probes == "fail" {
					live, image, state, want = A, "01", journal.RolledBack, engine.ExitRolledBack
					alerts++
				}
				s := r.h.S
				if code != want || r.last().State != state || s.Link != fake.Dir(live) {
					t.Fatalf("exit %d, not %d; %s; live %s\n%s", code, want, r.last().State, s.Link, r.out)
				}
				for _, n := range []string{"web", "api"} {
					if got := s.Containers["deploy-"+n+"-1"]; got.Image != n+"@sha256:"+image || !got.Running {
						t.Errorf("%s runs %+v", n, got)
					}
				}
				if sent := s.Notifications[said:]; len(sent) != alerts {
					t.Errorf("%d alerts, not %d: %v", len(sent), alerts, sent)
				}
				// The same containers, untouched, and at no time another one.
				for _, n := range held {
					if got := *s.Containers["deploy-"+n+"-1"]; !reflect.DeepEqual(got, before[n]) {
						t.Errorf("%s changed from %+v to %+v", n, before[n], got)
					}
				}
				for _, l := range s.Log[logged:] {
					f := strings.Fields(l)
					if f[0] == "precheck" || f[0] == "backup-set" {
						continue // both are told what is held
					}
					if slices.ContainsFunc(f, func(w string) bool { return slices.Contains(held, w) || strings.HasPrefix(w, "notes@") }) {
						t.Errorf("the held app was touched: %s", l)
					}
				}
				if got := r.last().HeldServices; !slices.Equal(got, held) {
					t.Errorf("held %v", got)
				}
				if probes == "pass" { // a rollback recreates web in place
					r.noViolations()
				}
			})
		}
	}
}

// A one-shot service that has to be recreated, because its own mounted file or
// its network changed, comes up together with what waits for it: by a person's
// deploy, and by an automatic one with the rollback after it.
func TestAOneShotServiceIsRecreatedWithWhatWaitsForIt(t *testing.T) {
	for name, c := range map[string]struct {
		action, live string
		want         int
	}{
		"its file":    {"deploy", B, engine.ExitOK},
		"its network": {"auto", A, engine.ExitRolledBack},
	} {
		t.Run(name, func(t *testing.T) {
			r := notesRig(t, fake.App{Version: 1})
			seed := fake.Svc{Image: "tool@sha256:01", Mounts: []string{"apps/notes/seed.sql"}, Networks: []string{"seeds"}}
			besideNotes(r, "notes-seed", seed, seed)
			for _, d := range []string{fake.Dir(A), fake.Dir(B)} {
				files := map[string]string{"apps/notes/seed.sql": "1"}
				if name == "its file" && d == fake.Dir(B) {
					files["apps/notes/seed.sql"] = "2"
				}
				for k, x := range r.h.S.Releases[d].Files {
					files[k] = x
				}
				r.h.S.Releases[d].Files = files
			}
			if name == "its network" {
				r.h.S.ChangedNets = map[string][]string{fake.Dir(A): {"seeds"}, fake.Dir(B): {"seeds"}}
				r.h.S.Fail["probes:"+fake.Dir(B)] = true
			}
			r.h.Save()
			if code := r.run(c.action); code != c.want || r.h.S.Link != fake.Dir(c.live) {
				t.Fatalf("exit %d, not %d; live %s\n%s", code, c.want, r.h.S.Link, r.out)
			}
			for _, n := range []string{"notes", "notes-seed"} {
				if got := r.h.S.Containers["deploy-"+n+"-1"]; got.From != fake.Dir(c.live) || got.Running != (n == "notes") {
					t.Errorf("%s: %+v", n, got)
				}
			}
		})
	}
}
