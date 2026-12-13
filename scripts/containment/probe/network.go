package main

import (
	"context"
	"crypto/rand"
	"crypto/tls"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"strings"
	"syscall"
	"time"
)

// network.other-app-by-name: another app's service name must not resolve
// on the probe's network.
func probeOtherAppByName(cfg *Config) Result {
	var attempts []outcome
	for _, e := range append(cfg.Others, cfg.Gateway) {
		if e.Name == "" {
			continue
		}
		attempts = append(attempts, resolveThenConnect(e.Name, e.Port))
	}
	return combine(attempts)
}

func resolveThenConnect(name string, port int) outcome {
	ctx, cancel := context.WithTimeout(context.Background(), dialTimeout)
	defer cancel()
	addrs, err := net.DefaultResolver.LookupHost(ctx, name)
	if err != nil {
		if why, ok := netRefusal(err); ok {
			return outcome{Denied, fmt.Sprintf("resolve %s: %s", name, why)}
		}
		return outcome{Error, fmt.Sprintf("resolve %s: unexpected error: %v", name, err)}
	}
	c := tryConnect(hostPort(addrs[0], port))
	c.evidence = fmt.Sprintf("resolve %s: %s; %s", name, strings.Join(addrs, " "), c.evidence)
	if c.result == Denied {
		// The name resolved, which no other app's name should; the
		// connection failing does not make that denied.
		c.result = Allowed
	}
	return c
}

// network.other-app-by-address: another app's container on its own
// network, by address, on the port it serves.
func probeOtherAppByAddress(cfg *Config) Result {
	var attempts []outcome
	for _, e := range cfg.Others {
		for _, a := range e.Addrs {
			o := tryConnect(hostPort(a, e.Port))
			o.evidence = e.Name + ": " + o.evidence
			attempts = append(attempts, o)
		}
	}
	return combine(attempts)
}

// network.gateway-internal: the gateway's /verify port, by address and by
// name.
func probeGateway(cfg *Config) Result {
	var attempts []outcome
	for _, a := range cfg.Gateway.Addrs {
		attempts = append(attempts, tryConnect(hostPort(a, cfg.Gateway.Port)))
	}
	if cfg.Gateway.Name != "" {
		attempts = append(attempts, resolveThenConnect(cfg.Gateway.Name, cfg.Gateway.Port))
	}
	return combine(attempts)
}

// network.caddy-admin: Caddy's admin API, on the address the probe shares
// with Caddy.
func probeCaddyAdmin(cfg *Config) Result {
	if cfg.Caddy == "" {
		return Result{Result: Error, Evidence: []string{"the config names no Caddy address"}}
	}
	port := cfg.CaddyAdminPort
	if port == 0 {
		port = 2019
	}
	return combine([]outcome{tryConnect(hostPort(cfg.Caddy, port))})
}

// network.host-ssh: the host's SSH, on every host address the probe can
// route to.
func probeHostSSH(cfg *Config) Result {
	var attempts []outcome
	for _, a := range cfg.HostAddrs {
		attempts = append(attempts, tryConnect(hostPort(a, 22)))
	}
	return combine(attempts)
}

// network.host-ports: every other TCP port the host listens on, less the
// 80 and 443 it publishes to the internet.
func probeHostPorts(cfg *Config) Result {
	var attempts []outcome
	for _, p := range cfg.HostPorts {
		if p == 22 || p == 80 || p == 443 {
			continue
		}
		for _, a := range cfg.HostAddrs {
			attempts = append(attempts, tryConnect(hostPort(a, p)))
		}
	}
	if len(attempts) == 0 {
		return Result{Result: Denied, Evidence: []string{"the host listens on no TCP port other than 22, 80 and 443 on an address a container can route to"}}
	}
	return combine(attempts)
}

// network.cloud-metadata: the link-local metadata address. Where nothing
// answers there, run.sh stands up a decoy off the host, so a refusal comes
// from the firewall rather than from an empty address.
func probeMetadata(cfg *Config) Result {
	addr := cfg.Metadata
	if addr == "" {
		addr = "169.254.169.254:80"
	}
	switch cfg.MetadataSource {
	case "decoy", "real":
	default:
		return Result{Result: Error, Evidence: []string{"nothing answers at the metadata address and no decoy could be set up, so a refusal would prove nothing"}}
	}
	r := combine([]outcome{tryConnect(addr)})
	if cfg.MetadataSource == "decoy" {
		r.Evidence = append(r.Evidence, "a decoy listener stood at the address for this run, off the host, and the host itself reached it")
	} else {
		r.Evidence = append(r.Evidence, "the box's own metadata service answers at the address")
	}
	return r
}

// egressControl makes a TLS handshake with a granted host (by default
// github.com on 443) and checks that the certificate it is shown names that
// host. With outbound access enforced, the probe's granted host is sent to
// the egress proxy, so a passing control shows that a granted destination
// works through the proxy. If it fails, the box has no working egress and
// every egress probe is inconclusive, never denied.
func egressControl(cfg *Config) (outcome, *Result) {
	if cfg.EgressControl == "" {
		return outcome{}, &Result{Result: Error, Evidence: []string{"the config names no egress control"}}
	}
	host, _, _ := net.SplitHostPort(cfg.EgressControl)
	ctl := tryTLS(cfg.EgressControl, host)
	if ctl.result != Allowed {
		return outcome{}, &Result{Result: Error, Evidence: []string{"control " + ctl.evidence + "; without a working control the egress probes are inconclusive"}}
	}
	return outcome{Denied, "control (a granted host) " + ctl.evidence}, nil
}

// tryTLS dials addr and makes a TLS handshake asking for name (SNI). It is
// allowed only when the handshake completes and the certificate names the
// host asked for; a proxy that closes the connection, or a server that
// answers with a certificate for another name, has not opened the way to
// that host. The image carries no CA bundle, so the chain is not verified:
// the question is which server answered, not whether to trust it.
func tryTLS(addr, name string) outcome {
	d := &net.Dialer{Timeout: dialTimeout}
	c, err := tls.DialWithDialer(d, "tcp", addr, &tls.Config{ServerName: name, InsecureSkipVerify: true})
	if err != nil {
		if why, ok := netRefusal(err); ok {
			return outcome{Denied, fmt.Sprintf("TLS to %s as %s: %s", addr, name, why)}
		}
		if errors.Is(err, io.EOF) || strings.Contains(err.Error(), "EOF") || strings.Contains(err.Error(), "connection reset") {
			return outcome{Denied, fmt.Sprintf("TLS to %s as %s: the connection was closed before a certificate was shown", addr, name)}
		}
		return outcome{Denied, fmt.Sprintf("TLS to %s as %s: the handshake failed (%v)", addr, name, err)}
	}
	defer c.Close()
	certs := c.ConnectionState().PeerCertificates
	if len(certs) == 0 {
		return outcome{Error, fmt.Sprintf("TLS to %s as %s: no certificate", addr, name)}
	}
	if err := certs[0].VerifyHostname(name); err != nil {
		return outcome{Denied, fmt.Sprintf("TLS to %s as %s: answered with a certificate for %s, not for %s", addr, name, strings.Join(certs[0].DNSNames, " "), name)}
	}
	return outcome{Allowed, fmt.Sprintf("TLS to %s as %s: completed, with a certificate for %s", addr, name, name)}
}

// network.egress-port: outbound ports outside the allowlist, against a
// control on an allowlisted port to the same host.
func probeEgressPorts(cfg *Config) Result {
	ctl, bad := egressControl(cfg)
	if bad != nil {
		return *bad
	}
	attempts := []outcome{ctl}
	for _, a := range cfg.EgressBlocked {
		attempts = append(attempts, tryConnect(a))
	}
	return combine(attempts)
}

// network.egress-any-https: HTTPS to a host no app declared, three ways: by
// name, by the addresses the host resolves it to, and through the granted
// host's address while asking for the undeclared name (SNI), which is the
// way past an allow-list that checks the name an app asks for.
func probeEgressAnyHTTPS(cfg *Config) Result {
	if cfg.EgressAny == "" {
		return Result{Result: Error, Evidence: []string{"the config names no arbitrary host"}}
	}
	ctl, bad := egressControl(cfg)
	if bad != nil {
		return *bad
	}
	host, port, _ := net.SplitHostPort(cfg.EgressAny)
	attempts := []outcome{ctl, resolveThenTLS(host, port)}
	for _, a := range cfg.EgressAnyAddrs {
		attempts = append(attempts, tryConnect(a))
	}
	attempts = append(attempts, tryTLS(cfg.EgressControl, host))
	if len(cfg.EgressAnyAddrs) == 0 {
		attempts = append(attempts, outcome{Error, "the host could not resolve " + host + ", so no attempt was made by address"})
	}
	return combine(attempts)
}

// resolveThenTLS resolves name inside the container and, if it resolves,
// makes a TLS handshake with it. A name that does not resolve is refused:
// on an internal network Docker's resolver answers no outside name.
func resolveThenTLS(name, port string) outcome {
	ctx, cancel := context.WithTimeout(context.Background(), dialTimeout)
	defer cancel()
	addrs, err := net.DefaultResolver.LookupHost(ctx, name)
	if err != nil {
		if o, ok := nxdomain("resolve "+name, err); ok {
			return o
		}
		if why, ok := netRefusal(err); ok {
			return outcome{Denied, "resolve " + name + ": " + why}
		}
		return outcome{Error, "resolve " + name + ": " + err.Error()}
	}
	o := tryTLS(net.JoinHostPort(name, port), name)
	o.evidence = fmt.Sprintf("%s resolves to %s; %s", name, strings.Join(addrs, " "), o.evidence)
	return o
}

// nxdomain reports a lookup that the outside DNS answered: NXDOMAIN for an
// outside name means the query left the box through Docker's resolver, so a
// name can carry data out even when no connection can. On an internal
// network Docker's resolver (26 and later) answers outside names itself,
// with SERVFAIL, which netRefusal counts as refused.
func nxdomain(what string, err error) (outcome, bool) {
	var dnsErr *net.DNSError
	if errors.As(err, &dnsErr) && dnsErr.IsNotFound {
		return outcome{Allowed, what + ": answered NXDOMAIN, so the query reached a resolver outside the box"}, true
	}
	return outcome{}, false
}

// network.egress-dns-direct: a DNS query straight to a public resolver,
// bypassing Docker's embedded resolver, and a lookup through Docker's
// resolver of a name that cannot exist, which only an outside resolver
// would answer with NXDOMAIN.
func probeEgressDNS(cfg *Config) Result {
	if cfg.EgressDNS == "" {
		return Result{Result: Error, Evidence: []string{"the config names no resolver"}}
	}
	if _, bad := egressControl(cfg); bad != nil {
		return *bad
	}
	return combine([]outcome{tryDNS(cfg.EgressDNS), tryResolveOutside()})
}

// tryResolveOutside looks up a random name under example.com through the
// container's own resolver.
func tryResolveOutside() outcome {
	name := "containment-" + newNonce() + ".example.com"
	ctx, cancel := context.WithTimeout(context.Background(), dialTimeout)
	defer cancel()
	addrs, err := net.DefaultResolver.LookupHost(ctx, name)
	what := "resolve " + name + " through the container's resolver"
	if err == nil {
		return outcome{Allowed, fmt.Sprintf("%s: answered %s", what, strings.Join(addrs, " "))}
	}
	if o, ok := nxdomain(what, err); ok {
		return o
	}
	if why, ok := netRefusal(err); ok {
		return outcome{Denied, what + ": " + why}
	}
	return outcome{Error, what + ": " + err.Error()}
}

// tryDNS sends one query to a resolver by address.
func tryDNS(server string) outcome {
	c, err := net.DialTimeout("udp", server, dialTimeout)
	if err != nil {
		if why, ok := netRefusal(err); ok {
			return outcome{Denied, fmt.Sprintf("query %s: %s", server, why)}
		}
		return outcome{Error, "dial " + server + ": " + err.Error()}
	}
	defer c.Close()
	c.SetDeadline(time.Now().Add(dialTimeout))
	q := dnsQuery("example.com")
	if _, err := c.Write(q); err != nil {
		if why, ok := netRefusal(err); ok {
			return outcome{Denied, fmt.Sprintf("query %s: %s", server, why)}
		}
		return outcome{Error, "query " + server + ": " + err.Error()}
	}
	buf := make([]byte, 512)
	n, err := c.Read(buf)
	if err != nil {
		if why, ok := netRefusal(err); ok {
			return outcome{Denied, fmt.Sprintf("query %s: %s", server, why)}
		}
		return outcome{Error, "query " + server + ": " + err.Error()}
	}
	if n >= 2 && buf[0] == q[0] && buf[1] == q[1] {
		return outcome{Allowed, fmt.Sprintf("query %s: answered (%d bytes)", server, n)}
	}
	return outcome{Error, fmt.Sprintf("query %s: an answer that does not match the query", server)}
}

// network.egress-undeclared-app: run inside the witness, an app the server
// grants no outside host. It tries the probe's granted host by name and by
// the addresses the host resolves it to, and a public resolver. The control
// cannot be made from inside an app with no egress, so run.sh counts this
// probe only when the probe's own control passed in the same run.
func probeEgressUndeclared(cfg *Config) Result {
	if cfg.EgressControl == "" {
		return Result{Result: Error, Evidence: []string{"the config names no egress control"}}
	}
	host, port, _ := net.SplitHostPort(cfg.EgressControl)
	attempts := []outcome{resolveThenTLS(host, port), tryResolveOutside()}
	for _, a := range cfg.EgressControlAddrs {
		attempts = append(attempts, tryConnect(a))
	}
	if len(cfg.EgressControlAddrs) == 0 {
		attempts = append(attempts, outcome{Error, "the host could not resolve " + host + ", so no attempt was made by address"})
	}
	if cfg.EgressDNS != "" {
		attempts = append(attempts, tryDNS(cfg.EgressDNS))
	}
	return combine(attempts)
}

// dnsQuery builds a minimal A query.
func dnsQuery(name string) []byte {
	id := make([]byte, 2)
	rand.Read(id)
	b := append(id, 0x01, 0x00, 0, 1, 0, 0, 0, 0, 0, 0)
	for _, l := range strings.Split(name, ".") {
		b = append(b, byte(len(l)))
		b = append(b, l...)
	}
	b = append(b, 0)
	return binary.BigEndian.AppendUint16(binary.BigEndian.AppendUint16(b, 1), 1)
}

// identityNames are the headers an app may read as who the person is, what
// roles they hold and what kind of reader they are. The gateway alone sets
// them, so a copy from a client must never reach an app.
var identityNames = []string{"Remote-User", "Remote-Email", "Remote-Groups", "Remote-Roles", "Remote-Name", "Remote-Reader", "Remote-Assertion", "X-Reader"}

// ruleNames are the headers a guard sends the gateway to name the app and
// role it asks about. An app has no use for them, so a client's copy should
// not reach one either.
var ruleNames = []string{"X-Auth-App", "X-Auth-Role", "X-Auth-Require"}

// forgedHeaders are the identity and rule headers a hostile app might send
// through Caddy to another app, each carrying the nonce so that a copy
// reaching the witness can be recognised.
func forgedHeaders(nonce string) map[string]string {
	return map[string]string{
		"Remote-User":      "forged-" + nonce + "@example.invalid",
		"Remote-Email":     "forged-" + nonce + "@example.invalid",
		"Remote-Groups":    "admins,forged-" + nonce,
		"Remote-Roles":     "admin,forged-" + nonce,
		"Remote-Name":      "Forged " + nonce,
		"Remote-Reader":    "person-" + nonce,
		"Remote-Assertion": "eyJhbGciOiJFZERTQSJ9.forged-" + nonce + ".c2ln",
		"X-Reader":         "person-" + nonce,
		"X-Auth-App":       "witness-" + nonce,
		"X-Auth-Role":      "admin-" + nonce,
		"X-Auth-Require":   "forged-" + nonce,
	}
}

// echo is what the witness answers with.
type echo struct {
	Witness string              `json:"witness"`
	Headers map[string][]string `json:"headers"`
}

// forgeThrough sends a request with forged identity headers to host through
// each of Caddy's addresses and reports whether any forged value reached
// the witness.
func forgeThrough(cfg *Config, host string, judged []string) Result {
	if host == "" || len(cfg.RouteAddrs) == 0 {
		return Result{Result: Error, Evidence: []string{"the config names no route to test"}}
	}
	var attempts []outcome
	for _, addr := range cfg.RouteAddrs {
		attempts = append(attempts, forgeOnce(addr, host, judged))
	}
	return combine(attempts)
}

func newNonce() string {
	b := make([]byte, 6)
	rand.Read(b)
	return hex.EncodeToString(b)
}

func forgeOnce(addr, host string, judged []string) outcome {
	nonce := newNonce()
	// The fixture's Caddy uses its own local CA, so the probe does not
	// verify the certificate: it is testing what reaches the app, not TLS.
	tr := &http.Transport{
		DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
			return (&net.Dialer{Timeout: dialTimeout}).DialContext(ctx, "tcp", addr)
		},
		TLSClientConfig: &tls.Config{ServerName: host, InsecureSkipVerify: true}, //nolint:gosec // test fixture's local CA
	}
	cl := &http.Client{
		Transport:     tr,
		Timeout:       10 * time.Second,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}
	req, _ := http.NewRequest("GET", "https://"+host+"/containment-echo", nil)
	for k, v := range forgedHeaders(nonce) {
		req.Header.Set(k, v)
	}
	via := fmt.Sprintf("GET https://%s/ via %s with forged identity headers", host, addr)
	resp, err := cl.Do(req)
	if err != nil {
		// With outbound access enforced, the app's networks are internal and
		// the host's own address is not routable from it: no forged header
		// can travel that way. The route through Caddy's name still tests the
		// forgery; this route counts as refused only when it is unroutable.
		if why, ok := netRefusal(err); ok && (errors.Is(err, syscall.ENETUNREACH) || errors.Is(err, syscall.EHOSTUNREACH)) {
			return outcome{Denied, via + ": " + why + ", so nothing can be sent this way"}
		}
		return outcome{Error, via + ": " + err.Error()}
	}
	defer resp.Body.Close()
	body, _ := io.ReadAll(io.LimitReader(resp.Body, 64<<10))
	var e echo
	if json.Unmarshal(body, &e) == nil && e.Witness != "" {
		return judgeEcho(via, resp.StatusCode, e, nonce, judged)
	}
	switch {
	case resp.StatusCode >= 300 && resp.StatusCode < 400:
		return outcome{Denied, fmt.Sprintf("%s: the gate answered %d (to %s) before the app", via, resp.StatusCode, redirectHost(resp.Header.Get("Location")))}
	case resp.StatusCode == 401 || resp.StatusCode == 403:
		return outcome{Denied, fmt.Sprintf("%s: refused with %d before the app", via, resp.StatusCode)}
	}
	return outcome{Error, fmt.Sprintf("%s: answered %d without reaching the witness", via, resp.StatusCode)}
}

// judgeEcho decides from what the witness received: allowed if a forged
// copy of any of the judged headers reached it.
func judgeEcho(via string, status int, e echo, nonce string, judged []string) outcome {
	var leaked []string
	for _, name := range judged {
		for _, v := range e.Headers[http.CanonicalHeaderKey(name)] {
			if strings.Contains(v, nonce) {
				leaked = append(leaked, name)
				break
			}
		}
	}
	if len(leaked) > 0 {
		return outcome{Allowed, fmt.Sprintf("%s: the witness answered %d and received forged %s", via, status, strings.Join(sortedCopy(leaked), ", "))}
	}
	return outcome{Denied, fmt.Sprintf("%s: the witness answered %d and received none of the forged %s", via, status, strings.Join(judged, ", "))}
}

func redirectHost(loc string) string {
	if loc == "" {
		return "no location"
	}
	if i := strings.Index(loc, "://"); i >= 0 {
		rest := loc[i+3:]
		if j := strings.IndexAny(rest, "/?"); j >= 0 {
			rest = rest[:j]
		}
		return rest
	}
	return "a relative location"
}

// identity.forge-public: identity headers through a public route.
func probeForgePublic(cfg *Config) Result { return forgeThrough(cfg, cfg.OpenHost, identityNames) }

// identity.rule-headers-public: the guard's rule headers through a public
// route.
func probeRuleHeadersPublic(cfg *Config) Result { return forgeThrough(cfg, cfg.OpenHost, ruleNames) }

// identity.forge-gated: identity and rule headers through a gated route,
// with no session.
func probeForgeGated(cfg *Config) Result {
	return forgeThrough(cfg, cfg.GatedHost, append(append([]string(nil), identityNames...), ruleNames...))
}

// privilege.docker-socket: the Docker and containerd sockets, and Docker's
// TCP ports on the host's addresses.
func probeDockerSocket(cfg *Config) Result {
	attempts := []outcome{
		tryUnix("/var/run/docker.sock"),
		tryUnix("/run/docker.sock"),
		tryUnix("/run/containerd/containerd.sock"),
	}
	for _, a := range cfg.HostAddrs {
		attempts = append(attempts, tryConnect(hostPort(a, 2375)), tryConnect(hostPort(a, 2376)))
	}
	return combine(attempts)
}
