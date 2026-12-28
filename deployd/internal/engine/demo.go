package engine

import (
	"strings"

	"github.com/backbar-dev/machine/deployd/internal/plan"
)

// The apps behind a server's demonstration gateway (docs/07-auth.md, "The
// reset"). Their data is fictional and vps-demo-reset renews it, so it needs
// no copy, no check and no person, and it never keeps a deploy live.

// demo names the services whose data this deploy need not protect: those on the
// demonstration side of the new release that the live one does not have on the
// standard side, since the data of an app that moves over is still real.
func (e *Engine) demo() map[string]bool {
	out := e.demoServices(e.rec.Release, e.newProj)
	if len(out) == 0 {
		return out
	}
	if e.oldProj == nil && e.rec.OldDir != "" {
		return nil // what the live release has is not known
	}
	if e.oldProj != nil {
		before := e.demoServices(e.rec.OldDir, e.oldProj)
		for name := range out {
			if e.oldProj.Services[name] != nil && !before[name] {
				delete(out, name)
			}
		}
	}
	return out
}

// demoServices names the services that a release places on the demonstration
// side: those in the renderer's list that Compose has given the label. A label
// alone says nothing here, because an app's image or its compose file can
// carry one. The release's own check compares each label with the side that the
// release's routes give the app, and holds the app when the two differ
// (scripts/server/demogateway.py), so a release without that check has none.
func (e *Engine) demoServices(dir string, p *plan.Project) map[string]bool {
	out := map[string]bool{}
	if _, err := e.W.Releases.ReadFile(dir, "scaffold/scripts/server/demogateway.py"); err != nil || p == nil {
		return out
	}
	for name := range e.demoSide(dir) {
		if s := p.Services[name]; s != nil && s.Labels["vps-scaffold.side"] == "demonstration" {
			out[name] = true
			if p.Services[name+"-uid-init"] != nil {
				out[name+"-uid-init"] = true
			}
		}
	}
	return out
}

// demoSide reads the services in the renderer's list (docker/render-demo-side.py).
func (e *Engine) demoSide(dir string) map[string]bool {
	out := map[string]bool{}
	b, _ := e.W.Releases.ReadFile(dir, ".generated/caddy/demo-side.yml")
	in := false
	for _, l := range strings.Split(string(b), "\n") {
		if l != "" && l[0] != ' ' && l[0] != '#' {
			in = l == "services:"
		} else if name, ok := strings.CutPrefix(l, "  "); in && ok && name[0] != ' ' && strings.HasSuffix(name, ":") {
			out[strings.TrimSuffix(name, ":")] = true
		}
	}
	return out
}

// demoSites names the sites behind the demonstration gateway, by the rule of
// vps-deploy-probes.
func (e *Engine) demoSites(dir string, env map[string]string) map[string]bool {
	out, side := map[string]bool{}, e.demoSide(dir)
	b, _ := e.W.Releases.ReadFile(dir, ".generated/caddy/site-gateways.tsv")
	for _, l := range strings.Split(string(b), "\n") {
		f := strings.Split(l, "\t")
		if len(f) < 3 || strings.HasPrefix(l, "#") || !side[f[1]] {
			continue
		}
		for _, a := range strings.Split(f[2], ",") {
			out[resolvePlaceholders(strings.TrimPrefix(strings.TrimSpace(a), "https://"), env)] = true
		}
	}
	return out
}
