package engine_test

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/fake"
)

const (
	sideList  = ".generated/caddy/demo-side.yml"
	sideCheck = "scaffold/scripts/server/demogateway.py"
	sideLabel = "vps-scaffold.side"
)

// places puts a service on the demonstration side of a release, as the
// renderer does: its list, Compose's label and the release's own check.
func places(h *fake.Host, commit, svc string) {
	rel := h.S.Releases[fake.Dir(commit)]
	rel.Files[sideCheck] = "the release's own check"
	rel.Files[sideList] = "# Generated\nservices:\n  " + svc + ":\n    labels:\n      " + sideLabel + ": demonstration\nvolumes:\n  other:\n    labels: {}\n"
	rel.Files[".generated/caddy/site-gateways.tsv"] = "# app, gateway, address\napi\t" + svc + "\tapi.{$DOMAIN}\nweb\tauth\tweb.{$DOMAIN}\n"
	labelled(h, commit, svc)
}

func labelled(h *fake.Host, commit, svc string) {
	rel := h.S.Releases[fake.Dir(commit)]
	s := rel.Services[svc]
	l := map[string]string{sideLabel: "demonstration"}
	for k, v := range s.Labels {
		l[k] = v
	}
	s.Labels = l
	rel.Services[svc] = s
}

// closedSite answers for one site as a closed demonstration does.
type closedSite struct {
	engine.Prober
	host string
}

func (c closedSite) ThroughCaddy(host, path string, h map[string]string) engine.Probe {
	if host == c.host && host == "api.example.org" {
		return engine.Probe{Status: 503}
	}
	return c.Prober.ThroughCaddy(host, path, h)
}

func (c closedSite) External(host, path string) (engine.Probe, bool) {
	if host == c.host {
		return engine.Probe{Status: 503}, true
	}
	return engine.Probe{Status: 302}, true
}

func TestAClosedDemonstrationFailsNoCheck(t *testing.T) {
	for name, c := range map[string]struct {
		closed bool
		host   string
		code   int
	}{
		"closed":                          {true, "api.example.org", engine.ExitAppHeld},
		"open, and its site does not":     {false, "api.example.org", engine.ExitLiveChecksFailed},
		"closed, and a standard site too": {true, "web.example.org", engine.ExitLiveChecksFailed},
	} {
		t.Run(name, func(t *testing.T) {
			r := newRig(t)
			places(r.h, A, "api")
			places(r.h, B, "api")
			r.h.S.PrecheckHeld, r.h.S.DemoClosed = []string{"api"}, c.closed
			r.h.Save()
			e := r.engine()
			e.W.Prober = closedSite{e.W.Prober, c.host}
			if code := e.Run(engine.Options{Action: "auto"}); code != c.code || (len(r.titles()) > 0) != (c.code == engine.ExitLiveChecksFailed) {
				t.Fatalf("exit %d, alerts %v\n%s", code, r.titles(), r.out)
			}
		})
	}
}

// Whatever state a demonstration's service is in, the standard side's update
// goes ahead without a person.
func TestADemonstrationKeepsNoDeployWaiting(t *testing.T) {
	bare := fake.App{Labels: map[string]string{}, NoHealth: true}
	for name, c := range map[string]struct {
		next  fake.App
		setup func(r *rig)
	}{
		"another data form":     {fake.App{}, nil},
		"nothing to check with": {bare, nil},
		"its container is gone": {fake.App{}, func(r *rig) { delete(r.h.S.Containers, "deploy-notes-1") }},
		"a damaged data label":  {fake.App{Labels: map[string]string{"run.backbar.data": "x"}}, nil},
		"another account": {fake.App{}, func(r *rig) {
			x := r.h.S.Releases[fake.Dir(B)].Services["notes"]
			x.User = "20001:20001"
			r.h.S.Releases[fake.Dir(B)].Services["notes"] = x
		}},
		"a deploy hook": {fake.App{}, func(r *rig) { r.h.S.Releases[fake.Dir(B)].Hooks = []string{"notes"} }},
		"its init in another form": {fake.App{}, func(r *rig) {
			tool := fake.Svc{Image: "tool@sha256:01", Volumes: map[string]string{"/v/notes": "notes"}, Entrypoint: []string{"/bin/sh"}, Command: []string{"-c", "true"}}
			besideNotes(r, "notes-uid-init", tool, tool)
			x := r.h.S.Releases[fake.Dir(B)].Services["notes-uid-init"]
			x.Command = []string{"-c", "rm -r /v/notes"}
			r.h.S.Releases[fake.Dir(B)].Services["notes-uid-init"] = x
			r.h.S.Releases[fake.Dir(B)].Services["web"] = fake.Svc{Image: "web@sha256:02"}
		}},
		"new, on a volume that is there": {fake.App{}, func(r *rig) {
			delete(r.h.S.Releases[fake.Dir(A)].Services, "notes")
			delete(r.h.S.Containers, "deploy-notes-1")
		}},
		"the gateway's own form": {fake.App{Labels: map[string]string{"org.backbar.gateway.build": "demonstration", "run.backbar.data": fake.Value("9")}}, nil},
	} {
		t.Run(name, func(t *testing.T) {
			r := notesRig(t, c.next)
			places(r.h, A, "notes")
			places(r.h, B, "notes")
			if c.setup != nil {
				c.setup(r)
			}
			r.h.S.PrecheckHeld = []string{"notes"}
			r.h.Save()
			code := r.run("auto")
			if code != engine.ExitAppHeld || r.h.S.Link != fake.Dir(B) || r.h.S.Containers["deploy-web-1"].Image != "web@sha256:02" || r.h.S.Hold != "" || len(r.titles()) > 0 {
				t.Fatalf("exit %d, link %s, hold %q, alerts %v\n%s", code, r.h.S.Link, r.h.S.Hold, r.titles(), r.out)
			}
			r.noViolations()
		})
	}
}

func TestADemonstrationKeepsNoBrokenReleaseLive(t *testing.T) {
	for _, demo := range []bool{true, false} {
		r := notesRig(t, fake.App{})
		if demo {
			places(r.h, A, "notes")
			places(r.h, B, "notes")
		}
		r.h.S.PrecheckHeld = []string{"notes"}
		r.h.S.Fail["probes:"+fake.Dir(B)] = true
		r.h.Save()
		code, back := r.run("auto"), r.h.S.Link == fake.Dir(A)
		if back != demo || demo && code != engine.ExitRolledBack {
			t.Fatalf("demonstration %v: exit %d, link %s, alerts %v", demo, code, r.h.S.Link, r.titles())
		}
	}
}

// Real data stays protected unless the release itself places the service on
// the demonstration side. Its container is gone here, so its update has to wait.
func TestOnlyTheReleasePlacesAServiceOnTheDemonstrationSide(t *testing.T) {
	drop := func(r *rig, commit, file string) { delete(r.h.S.Releases[fake.Dir(commit)].Files, file) }
	for name, setup := range map[string]func(r *rig){
		"no sign of it":               func(r *rig) {},
		"the app's compose file":      func(r *rig) { labelled(r.h, A, "notes"); labelled(r.h, B, "notes") },
		"no check in the release":     func(r *rig) { drop(r, B, sideCheck) },
		"no list in the release":      func(r *rig) { drop(r, B, sideList) },
		"another service in the list": func(r *rig) { places(r.h, B, "api"); labelled(r.h, B, "notes") },
		"a volume of that name in the list": func(r *rig) {
			r.h.S.Releases[fake.Dir(B)].Files[sideList] = "services:\n  api:\n    labels: {}\nvolumes:\n  notes:\n    labels: {}\n"
		},
		"until now a standard service": func(r *rig) { drop(r, A, sideList) },
		"the list without the label": func(r *rig) {
			x := r.h.S.Releases[fake.Dir(B)].Services["notes"]
			x.Labels = nil
			r.h.S.Releases[fake.Dir(B)].Services["notes"] = x
		},
	} {
		t.Run(name, func(t *testing.T) {
			// The image's own label is there in each case.
			r := notesRig(t, fake.App{Labels: map[string]string{sideLabel: "demonstration", "run.backbar.data": fake.Value("2")}})
			if name != "no sign of it" && name != "the app's compose file" {
				places(r.h, A, "notes")
				places(r.h, B, "notes")
			}
			setup(r)
			delete(r.h.S.Containers, "deploy-notes-1")
			r.h.Save()
			if code := r.run("auto"); code != engine.ExitHeld || r.h.S.Link != fake.Dir(A) || !r.hasNotification("the update of notes waits for you") {
				t.Fatalf("exit %d, link %s, alerts %v\n%s", code, r.h.S.Link, r.titles(), r.out)
			}
		})
	}
}

// A first switch was killed after the new release went live, so the run that
// finishes it does not know what was there before. The data then counts as real,
// and the server writes down which version opened it.
func TestAnUnknownLiveReleaseProtectsADemonstration(t *testing.T) {
	for _, killed := range []bool{false, true} {
		r := notesRig(t, fake.App{})
		places(r.h, B, "notes")
		r.h.S.Link, r.h.S.LastDeployed = "", ""
		r.h.Save()
		if killed {
			e := r.engine()
			e.CrashPoint = func(p string) {
				if r.h.S.Link == fake.Dir(B) {
					panic("killed")
				}
			}
			func() { defer func() { _ = recover() }(); e.Run(engine.Options{Action: "deploy"}) }()
			if r.h.S.Link != fake.Dir(B) {
				t.Fatalf("it was not killed after its switch\n%s", r.out)
			}
		}
		code := r.run("deploy")
		led, err := r.engine().Ledgers.Load("notes")
		if err != nil || (led.Now() != "") != killed {
			t.Fatalf("killed %v: exit %d, record %+v %v\n%s", killed, code, led, err, r.out)
		}
	}
}

// The release's own check holds a standard app that the list names wrongly, so
// its version and its data stay as they are.
func TestAServiceOnTheWrongSideIsLeftAsItIs(t *testing.T) {
	r := notesRig(t, fake.App{})
	places(r.h, A, "notes")
	places(r.h, B, "notes")
	r.h.S.DeclHolds = []engine.Hold{{App: "notes", Services: []string{"notes"}, Why: "The label does not say which side it is on."}}
	r.h.Save()
	before := *r.h.S.Containers["deploy-notes-1"]
	if code := r.run("auto"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	if now := r.h.S.Containers["deploy-notes-1"]; now == nil || now.Image != before.Image || !now.Running {
		t.Fatalf("notes was changed: %+v", now)
	}
	r.noViolations()
}

// A deploy that began before the reset was due is killed at each point, and the
// server starts again with the demonstration closed. The run that puts the
// deploy in order must leave it closed.
func TestAnInterruptedDeployLeavesTheDemonstrationClosed(t *testing.T) {
	fresh := func() *rig {
		r := notesRig(t, fake.App{})
		places(r.h, A, "notes")
		places(r.h, B, "notes")
		r.h.Save()
		return r
	}
	var points []string
	e := fresh().engine()
	e.CrashPoint = func(p string) { points = append(points, p) }
	e.Run(engine.Options{Action: "deploy"})
	if len(points) < 10 {
		t.Fatalf("points: %v", points)
	}
	for _, p := range points {
		r := fresh()
		cmd := exec.Command(os.Args[0], "-test.run=^TestCrashHelper$")
		cmd.Env = append(os.Environ(), "DEPLOYD_CRASH_HELPER=1", "DEPLOYD_DIR="+r.dir, "DEPLOYD_CRASH_AT="+p)
		_ = cmd.Run()
		h, err := fake.Load(filepath.Join(r.dir, "host.json"))
		if err != nil {
			t.Fatal(err)
		}
		if c := h.S.Containers["deploy-notes-1"]; c != nil {
			c.Running = false
		}
		h.S.PrecheckHeld, h.S.DemoClosed = []string{"notes"}, true
		h.Save()
		r.h = h
		code := r.run("auto")
		if c := r.h.S.Containers["deploy-notes-1"]; c != nil && c.Running {
			t.Errorf("killed at %s: notes runs after the recovery (exit %d)", p, code)
		}
		if strings.Contains(p, "safe:notes") {
			t.Errorf("%s: a demonstration was tried on a copy", p)
		}
	}
}
