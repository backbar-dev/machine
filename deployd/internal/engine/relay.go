package engine

import (
	"bufio"
	"bytes"
	"fmt"
	"regexp"
	"slices"
	"strings"
	"time"

	"github.com/backbar-dev/machine/deployd/internal/journal"
	"github.com/backbar-dev/machine/deployd/internal/plan"
)

// The blue/green relay (docs/deploy-engine.md, "Blue/green"). Compose stays the only
// owner of the long-lived container, so the new version reaches it in two
// hops: a candidate takes the traffic while compose recreates the service,
// then the service takes it back and the candidate drains and stops.
//
//   A1 candidate started from the new release (docker compose run, no alias)
//   A2 candidate ready (/readyz 200 from Caddy's network namespace)
//   A3 Caddy retargeted to the candidate (validated graceful reload)
//   A4 the candidate's release confirmed through Caddy (X-Release)
//   -- the /opt/deploy link is switched and the hooks run --
//   B1 the old container is kept for the drain time, then
//   B2 compose recreates the service from the new release
//   B3 the service is ready and serves the candidate's release
//   B4 Caddy retargeted back to the service
//   B5 the candidate is kept for the drain time, then removed
//
// Before A3 a failure removes the candidate; between A3 and B2 it moves
// Caddy back to the old container, which is still running. After B2 the
// old version is gone, so a failure leaves Caddy on the candidate (the new,
// verified version) and asks for attention. No data is ever restored.

// unrelayable says a service cannot be switched without downtime at all
// (Caddy does not route to it, it sends no release ID, or its release path
// is not reachable through Caddy), as opposed to a candidate that started
// and then failed. A service switched only by default falls back to a
// recreate on it; one that opted in is refused.
type unrelayable struct{ error }

// routed reports whether Caddy sends requests to a service.
func (e *Engine) routed(svc string) (bool, error) {
	dials, err := e.W.Router.Dials()
	if err != nil {
		return false, fmt.Errorf("cannot read Caddy's configuration: %w", err)
	}
	return slices.ContainsFunc(dials, func(d string) bool {
		h, _, _ := strings.Cut(d, ":")
		return h == svc
	}), nil
}

func (e *Engine) relayPort(svc string) (string, error) {
	dials, err := e.W.Router.Dials()
	if err != nil {
		return "", fmt.Errorf("cannot read Caddy's configuration: %w", err)
	}
	port := ""
	for _, d := range dials {
		h, p, ok := strings.Cut(d, ":")
		if ok && h == svc {
			if port != "" && port != p {
				return "", fmt.Errorf("Caddy dials %s on more than one port (%s and %s); set %s", svc, port, p, plan.LabelPort)
			}
			port = p
		}
	}
	if s := e.newProj.Services[svc]; s != nil && s.Labels[plan.LabelPort] != "" {
		if port != "" && port != s.Labels[plan.LabelPort] {
			return "", fmt.Errorf("%s says port %s, but Caddy dials %s:%s", plan.LabelPort, s.Labels[plan.LabelPort], svc, port)
		}
		port = s.Labels[plan.LabelPort]
	}
	if !regexp.MustCompile(`^[0-9]{1,5}$`).MatchString(port) {
		return "", unrelayable{fmt.Errorf("Caddy does not route to %s, so there is no traffic to move", svc)}
	}
	return port, nil
}

func (e *Engine) readiness(svc string) string {
	if p := e.loadPlan(); p != nil {
		if c := p.Service(svc); c != nil && c.Readiness != "" {
			return c.Readiness
		}
	}
	return "/readyz"
}

func (e *Engine) drain(svc string) time.Duration {
	if e.C.DrainOverride > 0 {
		return e.C.DrainOverride
	}
	if p := e.loadPlan(); p != nil {
		if c := p.Service(svc); c != nil && c.Drain > 0 {
			return time.Duration(c.Drain) * time.Second
		}
	}
	return plan.DefaultDrain * time.Second
}

func (e *Engine) releasePath(svc string) string {
	if e.newProj != nil {
		if s := e.newProj.Services[svc]; s != nil && s.Labels[plan.LabelRelease] != "" {
			return s.Labels[plan.LabelRelease]
		}
	}
	return "/healthz"
}

// waitReady polls a container until /readyz answers 200, and returns its
// release ID.
func (e *Engine) waitReady(container, port, path string) (string, error) {
	return e.waitReadyAs(container, "", port, path)
}

// waitReadyAs polls the compose service's container when service is set,
// asking it by the service's name, as Caddy dials it.
func (e *Engine) waitReadyAs(container, service, port, path string) (string, error) {
	deadline := e.W.Host.Now().Add(e.C.ReadyTimeout)
	var last Probe
	for {
		var c Container
		var found bool
		var err error
		if service != "" {
			c, found, err = e.W.Stack.ServiceContainer(service)
			container = service
		} else {
			c, found, err = e.W.Stack.Container(container)
		}
		if err == nil && found && !c.Running {
			return "", fmt.Errorf("%s stopped before it was ready", container)
		}
		if found && c.Healthy {
			last = e.W.Prober.Ready(container, port, path)
			if last.Status == 200 {
				return last.Release, nil
			}
		}
		if !e.W.Host.Now().Before(deadline) {
			return "", fmt.Errorf("%s was not ready within %s (last answer: %s)", container, e.C.ReadyTimeout, describe(last))
		}
		e.W.Host.Sleep(2 * time.Second)
	}
}

// checkThroughCaddy confirms each of the service's sites answers through
// the local Caddy with the expected release.
func (e *Engine) checkThroughCaddy(svc, want string) error {
	if want == "" {
		return nil
	}
	for _, host := range e.hostsFor(svc) {
		var pr Probe
		for i := 0; i < 5; i++ {
			pr = e.W.Prober.ThroughCaddy(host, e.releasePath(svc), nil)
			if pr.Release == want {
				break
			}
			e.W.Host.Sleep(time.Second)
		}
		if pr.Release != want {
			return fmt.Errorf("https://%s%s answered %s with X-Release %q, expected %q", host, e.releasePath(svc), describe(pr), pr.Release, want)
		}
	}
	return nil
}

func (e *Engine) relayStart(svc string) error {
	r, w := e.rec, e.W
	x := r.Relay(svc)
	x.Candidate = svc + "-candidate"
	port, err := e.relayPort(svc)
	if err != nil {
		return err
	}
	x.Port = port
	// A candidate left by an earlier run is not this run's: reconcile
	// removes those, but make sure.
	if _, found, _ := w.Stack.Container(x.Candidate); found {
		if err := w.Stack.Remove(x.Candidate, e.C.StopTimeout); err != nil {
			return fmt.Errorf("a stale %s could not be removed: %w", x.Candidate, err)
		}
	}
	if c, found, _ := w.Stack.ServiceContainer(svc); found && c.Running {
		if pr := w.Prober.Ready(svc, port, e.readiness(svc)); pr.Status == 200 {
			x.OldRelease = pr.Release
		}
	}
	if err := w.Stack.RunCandidate(r.Release, svc, x.Candidate, r.ID); err != nil {
		return fmt.Errorf("the candidate did not start: %w", err)
	}
	x.CandidateUp = true
	if err := e.save("relay:" + svc + ":candidate-up"); err != nil {
		return err
	}
	id, err := e.waitReady(x.Candidate, port, e.readiness(svc))
	if err != nil {
		return err
	}
	if id == "" {
		// Without a release ID, the checks through Caddy cannot tell the new
		// version from the old one, and would prove nothing.
		return unrelayable{fmt.Errorf("the candidate answers %s without an X-Release header, which blue/green needs (vps-app-kit v0.11.1 or later)", e.readiness(svc))}
	}
	x.NewRelease = id
	// Caddy is sent to the candidate's own address on the network it shares
	// with Caddy: no other container can answer to an IP the way one could
	// to a name.
	ip, err := w.Stack.CandidateIP(x.Candidate)
	if err != nil || ip == "" {
		return fmt.Errorf("the candidate's address on Caddy's network could not be read: %v", err)
	}
	x.CandidateIP = ip
	x.CandidateReady = true
	if err := e.save("relay:" + svc + ":candidate-ready"); err != nil {
		return err
	}
	if err := e.retarget(svc, ip); err != nil {
		return fmt.Errorf("Caddy refused the switch to the candidate: %w", err)
	}
	x.ToCandidate = true
	if err := e.save("relay:" + svc + ":to-candidate"); err != nil {
		return err
	}
	if err := e.checkThroughCaddy(svc, x.NewRelease); err != nil {
		// The release path's answer through Caddy was not the candidate's:
		// a gated or missing path answers without X-Release.
		if pr := e.W.Prober.ThroughCaddy(firstHost(e.hostsFor(svc)), e.releasePath(svc), nil); pr.Release == "" {
			return unrelayable{err}
		}
		return err
	}
	x.Verified = true
	e.logf("%s: the candidate serves %s through Caddy (was %s).", svc, orNone(x.NewRelease), orNone(x.OldRelease))
	return e.save("relay:" + svc + ":verified")
}

// abandonRelays undoes phase A for every relay that has not reached B2.
func (e *Engine) abandonRelays(svcs []string) {
	for _, svc := range svcs {
		x, ok := e.rec.Relays[svc]
		if !ok || x.Recreated || x.CandidateGone {
			continue
		}
		if x.CandidateReady && !x.BackToService && x.CandidateIP != "" {
			if dials, err := e.W.Router.Dials(); err == nil && !dialsHost(dials, x.CandidateIP) {
				// Killed or failed before the switch reached Caddy: nothing to move.
			} else if err := e.retarget(x.CandidateIP, svc); err != nil {
				e.logf("%s: Caddy could not be moved back from the candidate: %v. The candidate keeps serving.", svc, err)
				continue
			}
			x.ToCandidate = false
			_ = e.save("relay:" + svc + ":abandon-retargeted")
		}
		if x.CandidateUp {
			if err := e.W.Stack.Remove(x.Candidate, e.C.StopTimeout); err != nil {
				e.logf("%s: the candidate could not be removed: %v", svc, err)
				continue
			}
		}
		x.CandidateGone, x.Abandoned = true, true
		_ = e.save("relay:" + svc + ":abandoned")
	}
}

// retarget moves Caddy's route from one upstream to another, which loads a
// new Caddy configuration, and notes the moment in the journal's history as
// "caddy-reload" (docs/deploy-engine.md, "Known limits": an HTTP/1.1 POST in
// flight at that moment can meet EOF), so a traffic check can tell that from
// any other failure. A switch Caddy refused is noted as
// "caddy-reload-failed" instead: no configuration was loaded, so it opens no
// such window.
func (e *Engine) retarget(from, to string) error {
	err := e.W.Router.Retarget(from, to)
	step := "caddy-reload"
	if err != nil {
		step = "caddy-reload-failed"
	}
	_ = e.J.Note(e.rec, step, from+" -> "+to)
	return err
}

func (e *Engine) relayFinish(svc string) error {
	r, w := e.rec, e.W
	x := r.Relays[svc]
	if x == nil || !x.Verified {
		return stop(ExitFailed, journal.Failed, "%s has no verified candidate; this is a bug", svc)
	}
	// B1: in-flight requests on the old container finish (Caddy's graceful
	// reload lets them), and it is kept for the drain time.
	w.Host.Sleep(e.drain(svc))
	x.OldDrained = true
	if err := e.save("relay:" + svc + ":old-drained"); err != nil {
		return err
	}
	// B2: compose recreates the service from the new release.
	upErr := e.up(UpOptions{Services: []string{svc}, NoDeps: true, ForceRecreate: true})
	x.Recreated = true
	if err := e.save("relay:" + svc + ":recreated"); err != nil {
		return err
	}
	attention := func(why error) error {
		msg := fmt.Sprintf("%s's new version is serving from its candidate container %s, because %v. The candidate is the verified new version, so the site is up; nothing has been rolled back. Bring the service container up (sudo vps-deploy, or sudo docker compose -p deploy up -d %s from %s), and the next deploy moves Caddy back to it and removes the candidate.", svc, x.Candidate, why, svc, e.C.Link)
		w.Host.Notify("Deploy needs attention: "+svc, msg, "high", "warning")
		return stop(ExitAttention, journal.NeedsAttention, "%s", msg)
	}
	if upErr != nil {
		return attention(fmt.Errorf("compose could not recreate %s: %w", svc, upErr))
	}
	id, err := e.waitReadyAs("", svc, x.Port, e.readiness(svc))
	if err != nil {
		return attention(err)
	}
	if x.NewRelease != "" && id != x.NewRelease {
		return attention(fmt.Errorf("the recreated %s reports release %q, not the candidate's %q", svc, id, x.NewRelease))
	}
	if err := e.retarget(x.CandidateIP, svc); err != nil {
		return attention(fmt.Errorf("Caddy refused the switch back: %w", err))
	}
	x.BackToService = true
	if err := e.save("relay:" + svc + ":back-to-service"); err != nil {
		return err
	}
	if err := e.checkThroughCaddy(svc, x.NewRelease); err != nil {
		// The service is the same version as the candidate; send traffic back
		// to the candidate while a person looks.
		if rerr := e.retarget(svc, x.CandidateIP); rerr == nil {
			x.BackToService = false
			_ = e.save("relay:" + svc + ":returned-to-candidate")
		}
		return attention(err)
	}
	// B5: the candidate drains, then stops.
	w.Host.Sleep(e.drain(svc))
	if err := w.Stack.Remove(x.Candidate, e.C.StopTimeout); err != nil {
		e.logf("%s: the candidate could not be removed (%v); the next deploy removes it.", svc, err)
	} else {
		x.CandidateGone = true
	}
	e.logf("%s: the relay finished; the service serves %s.", svc, orNone(x.NewRelease))
	return e.save("relay:" + svc + ":done")
}

func dialsHost(dials []string, host string) bool {
	for _, d := range dials {
		if h, _, _ := strings.Cut(d, ":"); h == host {
			return true
		}
	}
	return false
}

func firstHost(h []string) string {
	if len(h) == 0 {
		return ""
	}
	return h[0]
}

func orNone(s string) string {
	if s == "" {
		return "(no X-Release)"
	}
	return s
}

// ---- sites ---------------------------------------------------------------

type site struct {
	host  string
	gated bool
}

// routeRows reads the rendered access table, one row per line.
func (e *Engine) routeRows(dir string) []string {
	b, err := e.W.Releases.ReadFile(dir, ".generated/caddy/route-access.tsv")
	if err != nil {
		return nil
	}
	var out []string
	sc := bufio.NewScanner(bytes.NewReader(b))
	for sc.Scan() {
		l := strings.TrimSpace(sc.Text())
		if l == "" || strings.HasPrefix(l, "#") {
			continue
		}
		out = append(out, strings.ReplaceAll(l, "\t", " "))
	}
	return out
}

var hostRe = regexp.MustCompile(`^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)*$`)

// sites lists the hosts in the access table, as vps-deploy-probes does, less
// those in deploy-probes.skip and those of a closed demonstration.
func (e *Engine) sites(dir string) []site {
	b, err := e.W.Releases.ReadFile(dir, ".generated/caddy/route-access.tsv")
	if err != nil {
		return nil
	}
	skip := map[string]bool{}
	if sb, err := e.W.Releases.ReadFile(dir, "deploy-probes.skip"); err == nil {
		for _, l := range strings.Split(string(sb), "\n") {
			if f := strings.Fields(l); len(f) > 0 && !strings.HasPrefix(f[0], "#") {
				skip[f[0]] = true
			}
		}
	}
	env := e.envValues(dir)
	if e.W.Releases.DemoClosed() {
		for host := range e.demoSites(dir, env) {
			skip[host] = true
		}
	}
	gate, open, order := map[string]bool{}, map[string]bool{}, []string{}
	for _, l := range strings.Split(string(b), "\n") {
		f := strings.Split(l, "\t")
		if len(f) < 2 || strings.HasPrefix(strings.TrimSpace(f[0]), "#") {
			continue
		}
		addr := f[0]
		if _, ok := gate[addr]; !ok {
			if _, ok := open[addr]; !ok {
				order = append(order, addr)
			}
		}
		switch f[1] {
		case "groups", "domains", "signed-in", "guests", "roles":
			gate[addr] = true
		case "public", "network":
			open[addr] = true
		}
	}
	var out []site
	for _, addr := range order {
		for _, raw := range strings.Split(addr, ",") {
			raw = strings.TrimPrefix(strings.TrimSpace(raw), "https://")
			host := resolvePlaceholders(raw, env)
			if !hostRe.MatchString(host) || skip[host] || skip[raw] {
				continue
			}
			out = append(out, site{host: host, gated: gate[addr] && !open[addr]})
		}
	}
	return out
}

// hostsFor finds the sites whose Caddy block proxies to the service, in the
// rendered bundle of the live release.
func (e *Engine) hostsFor(svc string) []string {
	dir := e.rec.Release
	b, err := e.W.Releases.ReadFile(dir, ".generated/caddy/apps.caddy")
	if err != nil {
		return nil
	}
	env := e.envValues(dir)
	dial := regexp.MustCompile(`(^|[\s"])` + regexp.QuoteMeta(svc) + `:[0-9]+\b`)
	var out []string
	depth := 0
	var addr string
	var body strings.Builder
	for _, l := range strings.Split(string(b), "\n") {
		t := strings.TrimSpace(l)
		if strings.HasPrefix(t, "#") {
			continue
		}
		if depth == 0 && strings.HasSuffix(t, "{") && !strings.HasPrefix(t, "(") && t != "{" {
			addr = strings.TrimSpace(strings.TrimSuffix(t, "{"))
			body.Reset()
		}
		depth += strings.Count(t, "{") - strings.Count(t, "}")
		if addr != "" {
			body.WriteString(t + "\n")
		}
		if depth == 0 && addr != "" {
			if dial.MatchString(body.String()) {
				for _, a := range strings.Split(addr, ",") {
					a = strings.TrimPrefix(strings.TrimSpace(a), "https://")
					if h := resolvePlaceholders(a, env); hostRe.MatchString(h) {
						out = append(out, h)
					}
				}
			}
			addr = ""
		}
	}
	return out
}

// envValues reads only the placeholder names a site address uses, from the
// release's root .env, in Compose's dotenv grammar.
func (e *Engine) envValues(dir string) map[string]string {
	out := map[string]string{}
	b, err := e.W.Releases.ReadFile(dir, ".env")
	if err != nil {
		return out
	}
	re := regexp.MustCompile(`^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$`)
	for _, l := range strings.Split(string(b), "\n") {
		m := re.FindStringSubmatch(l)
		if m == nil {
			continue
		}
		v := strings.TrimSpace(m[2])
		if len(v) >= 2 && (v[0] == '"' || v[0] == '\'') && v[len(v)-1] == v[0] {
			v = v[1 : len(v)-1]
		} else if i := strings.Index(v, " #"); i >= 0 {
			v = strings.TrimSpace(v[:i])
		}
		out[m[1]] = v
	}
	return out
}

var placeholderRe = regexp.MustCompile(`\{\$([A-Za-z_][A-Za-z0-9_]*)\}`)

func resolvePlaceholders(addr string, env map[string]string) string {
	return placeholderRe.ReplaceAllStringFunc(addr, func(m string) string {
		name := placeholderRe.FindStringSubmatch(m)[1]
		if v, ok := env[name]; ok && v != "" {
			return v
		}
		return m
	})
}
