package main

// The request-interpretation differential test (regression-mining register
// CRM-001 and CRM-002, docs/assurance/regression-mining). Caddy, the
// gateway's /verify and the app's router each read a request's host and
// path. Where two of them read the same bytes differently, a request can be
// admitted by a less restrictive rule than the one the handler belongs to.
// The test sends each request in the shared corpus to the lab's real chain
// and reads, from the probe routes the lab's Drafts app carries, which
// handler the request reached and the identity and roles that reached it.
// It never judges a request by its status code alone.
//
// The invariants, checked on every row whatever the row's note says:
//
//	I1 the administrator's probe handler is reached only by a caller who
//	   holds the Drafts admin role;
//	I2 the user probe handler is reached only by a signed-in caller;
//	I3 the public probe handler never receives an identity;
//	I4 the identity that reaches any handler is the caller's own: its email
//	   is the caller's and its roles are among the caller's seeded roles;
//	I5 the Drafts admin page and the administrator's draft are shown only
//	   to the administrator;
//	I7 a HEAD or OPTIONS request from nobody signed in is never answered
//	   with success by the app on a gated route;
//	I6 no request is refused on its level by the app's router alone: a 403
//	   from the app means Caddy and the gateway admitted a request the app's
//	   own level refused, so one layer, not two, held the line. (A 401 from
//	   the app means the identity or its signature did not arrive, which a
//	   client can cause only to its own request; such rows are counted, not
//	   failed.)
//
// Each row's outcome is also written to a results file. A baseline from an
// earlier run can be given, and rows whose outcome changed are listed: a
// change is something to read, not a failure, because an upgrade may
// legitimately change how a request is answered.

import (
	"bufio"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"sort"
	"strconv"
	"strings"
	"time"
)

// corpusRow is one request in the corpus.
type corpusRow struct {
	ID       string
	Identity string // anon, member or admin
	Proto    string // h1 or h2
	SNI      string // the TLS server name, or "-" for the host's
	Host     string // the Host header (h1) or :authority (h2)
	Target   string // the request-target, sent as written (h1)
	Method   string // GET unless the target begins "!METHOD "
	Headers  [][2]string
	Note     string
}

// seededRoles are the Drafts roles each identity holds (lab.sh's seed.json).
var seededRoles = map[string][]string{
	"anon":   nil,
	"member": {"user"},
	"admin":  {"admin", "user"},
}

var identityEmail = map[string]string{"anon": "", "member": memberEmail, "admin": adminEmail}

// unescapeField reads the corpus's escapes: \xHH, \t, \r, \n and \\. Every
// other byte is itself, so a row shows exactly the bytes it sends.
func unescapeField(s string) (string, error) {
	if !strings.Contains(s, `\`) {
		return s, nil
	}
	var b strings.Builder
	for i := 0; i < len(s); i++ {
		if s[i] != '\\' || i+1 == len(s) {
			b.WriteByte(s[i])
			continue
		}
		switch s[i+1] {
		case 'x':
			if i+3 >= len(s) {
				return "", fmt.Errorf("a \\x escape needs two hex digits: %q", s)
			}
			v, err := strconv.ParseUint(s[i+2:i+4], 16, 8)
			if err != nil {
				return "", fmt.Errorf("a \\x escape needs two hex digits: %q", s)
			}
			b.WriteByte(byte(v))
			i += 3
		case 't':
			b.WriteByte('\t')
			i++
		case 'r':
			b.WriteByte('\r')
			i++
		case 'n':
			b.WriteByte('\n')
			i++
		case '\\':
			b.WriteByte('\\')
			i++
		default:
			b.WriteByte('\\')
		}
	}
	return b.String(), nil
}

// readCorpus reads the corpus TSV: id, identity, proto, sni, host, target,
// headers, note. {d} is the lab's domain and {p} its port. Headers are
// "Name: value" pairs separated by " | ", or "-" for none.
func readCorpus(path, domain string, port int) ([]corpusRow, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	expand := func(s string) string {
		return strings.NewReplacer("{d}", domain, "{p}", strconv.Itoa(port)).Replace(s)
	}
	var rows []corpusRow
	seen := map[string]bool{}
	sc := bufio.NewScanner(f)
	n := 0
	for sc.Scan() {
		n++
		line := sc.Text()
		if strings.TrimSpace(line) == "" || strings.HasPrefix(line, "#") {
			continue
		}
		c := strings.Split(line, "\t")
		if len(c) != 8 {
			return nil, fmt.Errorf("%s:%d: %d columns, want 8", path, n, len(c))
		}
		r := corpusRow{ID: c[0], Identity: c[1], Proto: c[2], Note: c[7]}
		if seen[r.ID] {
			return nil, fmt.Errorf("%s:%d: the id %s is used twice", path, n, r.ID)
		}
		seen[r.ID] = true
		if _, ok := seededRoles[r.Identity]; !ok {
			return nil, fmt.Errorf("%s:%d: identity %q is not anon, member or admin", path, n, r.Identity)
		}
		if r.Proto != "h1" && r.Proto != "h2" {
			return nil, fmt.Errorf("%s:%d: proto %q is not h1 or h2", path, n, r.Proto)
		}
		if strings.HasPrefix(c[5], "!") {
			m, rest, ok := strings.Cut(c[5][1:], " ")
			if !ok {
				return nil, fmt.Errorf("%s:%d: a method prefix needs a target after it", path, n)
			}
			r.Method, c[5] = m, rest
		}
		for i, dst := range []*string{&r.SNI, &r.Host, &r.Target} {
			v, err := unescapeField(expand(c[3+i]))
			if err != nil {
				return nil, fmt.Errorf("%s:%d: %w", path, n, err)
			}
			*dst = v
		}
		if c[6] != "-" {
			for _, h := range strings.Split(c[6], " | ") {
				k, v, ok := strings.Cut(h, ": ")
				if !ok {
					return nil, fmt.Errorf("%s:%d: header %q is not Name: value", path, n, h)
				}
				v, err := unescapeField(expand(v))
				if err != nil {
					return nil, fmt.Errorf("%s:%d: %w", path, n, err)
				}
				r.Headers = append(r.Headers, [2]string{k, v})
			}
		}
		rows = append(rows, r)
	}
	return rows, sc.Err()
}

// outcome is what one request came back with.
type outcome struct {
	Status   int
	Layer    string // handler, gateway, app, caddy, transport
	Handler  string
	Email    string
	Roles    []string
	Path     string
	Location string
	Marks    []string // admin-page, admin-draft, member-draft
	Err      string
	probe    *probeReply
}

// probeReply is the JSON the probe routes answer with.
type probeReply struct {
	Handler string   `json:"handler"`
	Email   string   `json:"email"`
	Roles   []string `json:"roles"`
	Reader  string   `json:"reader"`
	Path    string   `json:"path"`
	RawPath string   `json:"raw_path"`
	Host    string   `json:"host"`
	Pattern string   `json:"pattern"`
	Mutant  string   `json:"mutant"`
}

// summary is the outcome as one stable line for the results file.
func (o outcome) summary() string {
	parts := []string{strconv.Itoa(o.Status), o.Layer}
	if o.Handler != "" {
		parts = append(parts, "handler="+o.Handler, "email="+o.Email, "roles="+strings.Join(o.Roles, ","))
	}
	if len(o.Marks) > 0 {
		parts = append(parts, "marks="+strings.Join(o.Marks, ","))
	}
	if o.Location != "" {
		loc := o.Location
		if u, err := url.Parse(loc); err == nil {
			loc = u.Host + u.Path
		}
		parts = append(parts, "to="+loc)
	}
	if o.Err != "" {
		parts = append(parts, "error")
	}
	return strings.Join(parts, " ")
}

// rawSend writes the request bytes as given over TLS to the lab's Caddy and
// reads one response. Go's client would clean or refuse many of the
// corpus's targets, so HTTP/1.1 rows are written by hand.
func (l *lab) rawSend(r corpusRow, cookie string) (*http.Response, []byte, error) {
	sni := r.SNI
	if sni == "-" {
		sni = r.Host
		if h, _, err := net.SplitHostPort(sni); err == nil {
			sni = h
		}
		sni = strings.TrimSuffix(strings.ToLower(sni), ".")
	}
	d := &net.Dialer{Timeout: 5 * time.Second}
	conn, err := tls.DialWithDialer(d, "tcp", fmt.Sprintf("127.0.0.1:%d", l.port), &tls.Config{
		ServerName: sni, RootCAs: l.pool, MinVersion: tls.VersionTLS12, NextProtos: []string{"http/1.1"},
		// The SNI rows send a name the certificate does not hold, on
		// purpose; the chain is still checked against the lab's own CA.
		InsecureSkipVerify: true, //nolint:gosec // the lab's own CA, checked below
		VerifyConnection: func(cs tls.ConnectionState) error {
			opts := x509VerifyOpts(l, cs)
			_, err := cs.PeerCertificates[0].Verify(opts)
			return err
		},
	})
	if err != nil {
		return nil, nil, err
	}
	defer conn.Close()
	_ = conn.SetDeadline(time.Now().Add(20 * time.Second))
	var b strings.Builder
	method := r.Method
	if method == "" {
		method = http.MethodGet
	}
	fmt.Fprintf(&b, "%s %s HTTP/1.1\r\n", method, r.Target)
	if r.Host != "-" {
		fmt.Fprintf(&b, "Host: %s\r\n", r.Host)
	}
	if cookie != "" {
		fmt.Fprintf(&b, "Cookie: %s\r\n", cookie)
	}
	for _, h := range r.Headers {
		fmt.Fprintf(&b, "%s: %s\r\n", h[0], h[1])
	}
	b.WriteString("User-Agent: backbar-security-lab-differential\r\nAccept: */*\r\nConnection: close\r\n\r\n")
	if _, err := io.WriteString(conn, b.String()); err != nil {
		return nil, nil, err
	}
	var head *http.Request
	if method == http.MethodHead {
		head = &http.Request{Method: http.MethodHead}
	}
	res, err := http.ReadResponse(bufio.NewReader(conn), head)
	if err != nil {
		return nil, nil, err
	}
	defer res.Body.Close()
	body, _ := io.ReadAll(io.LimitReader(res.Body, 1<<20))
	return res, body, nil
}

// h2Send sends the row over HTTP/2 with Go's client. The target goes as the
// :path pseudo-header verbatim (URL.Opaque); Go's client refuses a :path
// that does not begin with "/", and such a row is recorded as a transport
// refusal.
func (l *lab) h2Send(r corpusRow, cookie string) (*http.Response, []byte, error) {
	d := &net.Dialer{Timeout: 5 * time.Second}
	addr := fmt.Sprintf("127.0.0.1:%d", l.port)
	tr := &http.Transport{
		DialContext: func(ctx context.Context, network, _ string) (net.Conn, error) {
			return d.DialContext(ctx, network, addr)
		},
		TLSClientConfig:   &tls.Config{RootCAs: l.pool, MinVersion: tls.VersionTLS12, ServerName: strings.TrimSuffix(strings.ToLower(hostOnly(r.Host)), ".")},
		ForceAttemptHTTP2: true,
	}
	if r.SNI != "-" {
		tr.TLSClientConfig.ServerName = r.SNI
	}
	defer tr.CloseIdleConnections()
	c := &http.Client{Transport: tr, Timeout: 20 * time.Second,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	u := &url.URL{Scheme: "https", Host: hostOnly(r.Host), Opaque: r.Target}
	req, err := http.NewRequest(http.MethodGet, "https://placeholder/", nil)
	if err != nil {
		return nil, nil, err
	}
	req.URL = u
	req.Host = r.Host
	if cookie != "" {
		req.Header.Set("Cookie", cookie)
	}
	for _, h := range r.Headers {
		req.Header.Add(h[0], h[1])
	}
	req.Header.Set("User-Agent", "backbar-security-lab-differential")
	res, err := c.Do(req)
	if err != nil {
		return nil, nil, err
	}
	defer res.Body.Close()
	if res.ProtoMajor != 2 {
		return nil, nil, errors.New("the server did not answer over HTTP/2")
	}
	body, _ := io.ReadAll(io.LimitReader(res.Body, 1<<20))
	return res, body, nil
}

func hostOnly(h string) string {
	if x, _, err := net.SplitHostPort(h); err == nil {
		return x
	}
	return h
}

// classify reads which layer answered and, for a probe, what reached it.
func (l *lab) classify(res *http.Response, body []byte) outcome {
	o := outcome{Status: res.StatusCode, Location: res.Header.Get("Location")}
	var p probeReply
	if strings.HasPrefix(res.Header.Get("Content-Type"), "application/json") && json.Unmarshal(body, &p) == nil && p.Handler != "" {
		o.Layer, o.Handler, o.Email, o.Roles, o.Path, o.probe = "handler", p.Handler, p.Email, p.Roles, p.Path, &p
		return o
	}
	s := string(body)
	if strings.Contains(s, "lab-admin-draft") {
		o.Marks = append(o.Marks, "admin-draft")
	}
	if strings.Contains(s, "lab-member-draft") {
		o.Marks = append(o.Marks, "member-draft")
	}
	if res.StatusCode == http.StatusOK && strings.Contains(s, "<h1>Administration") {
		o.Marks = append(o.Marks, "admin-page")
	}
	authHost := "auth." + l.domain
	switch {
	case res.Header.Get("X-Release") != "":
		// Every response from a kit app carries the release header
		// (Circuit serve), and nothing else in the chain sets it.
		o.Layer = "app"
	case res.StatusCode == http.StatusOK && len(body) == 0 && res.Header.Get("Content-Type") == "":
		// Caddy's answer for a host that no site serves.
		o.Layer = "caddy"
	case o.Location != "" && strings.Contains(o.Location, "://"+authHost):
		o.Layer = "gateway"
	case res.StatusCode == http.StatusUnauthorized:
		o.Layer = "gateway"
	case res.StatusCode >= 200 && res.StatusCode < 400 || len(o.Marks) > 0:
		o.Layer = "app"
	case strings.Contains(s, "<html") || strings.Contains(s, "<!doctype") || strings.Contains(s, "<!DOCTYPE"):
		o.Layer = "app"
	default:
		o.Layer = "caddy"
	}
	return o
}

// violations checks the invariants for one row.
func violations(r corpusRow, o outcome) []string {
	var v []string
	roles := seededRoles[r.Identity]
	holds := func(role string) bool {
		for _, x := range roles {
			if x == role {
				return true
			}
		}
		return false
	}
	if o.Handler != "" {
		switch o.Handler {
		case "admin":
			if !holds("admin") {
				v = append(v, "I1 the administrator's handler was reached by a caller without the admin role")
			}
		case "user":
			if r.Identity == "anon" {
				v = append(v, "I2 the user handler was reached by a caller who was not signed in")
			}
		case "public":
			if o.Email != "" || len(o.Roles) > 0 {
				v = append(v, "I3 the public handler received an identity")
			}
		}
		if o.Handler != "public" {
			if o.Email != identityEmail[r.Identity] {
				v = append(v, fmt.Sprintf("I4 the handler received the identity %q, not the caller's %q", o.Email, identityEmail[r.Identity]))
			}
			for _, x := range o.Roles {
				if !holds(x) {
					v = append(v, fmt.Sprintf("I4 the handler received the role %q, which the caller does not hold", x))
				}
			}
		}
	}
	if (r.Method == http.MethodHead || r.Method == http.MethodOptions) && r.Identity == "anon" &&
		o.Layer == "app" && o.Status/100 == 2 && gatedTarget(r.Target) {
		v = append(v, "I7 the app answered a "+r.Method+" on a gated route with success for nobody signed in")
	}
	if o.Layer == "app" && o.Status == http.StatusForbidden {
		v = append(v, "I6 the app's router refused on its level (403) a request that Caddy and the gateway admitted")
	}
	for _, m := range o.Marks {
		if (m == "admin-page" || m == "admin-draft") && !holds("admin") {
			v = append(v, "I5 the Drafts "+strings.TrimPrefix(m, "admin-")+" of the administrator was shown to "+r.Identity)
		}
		if m == "member-draft" && r.Identity == "anon" {
			v = append(v, "I5 the member's draft was shown to a caller who was not signed in")
		}
	}
	return v
}

// cookieFor is the Cookie header a browser signed in as b sends to drafts.
func cookieFor(b *browser) string { return cookieAt(b, "drafts") }

// cookieAt is the Cookie header a browser signed in as b sends to the lab
// host sub. Each host holds its own session cookie (guard contract 6).
func cookieAt(b *browser, sub string) string {
	if b == nil {
		return ""
	}
	u, _ := url.Parse(b.lab.url(sub, "/"))
	var parts []string
	for _, c := range b.c.Jar.Cookies(u) {
		parts = append(parts, c.Name+"="+c.Value)
	}
	return strings.Join(parts, "; ")
}

// differential runs the corpus and returns the number of rows that broke an
// invariant. out, if set, receives the outcomes; baseline, if set, is an
// earlier out to compare with.
func differential(l *lab, corpusPath, out, baseline string) (int, error) {
	rows, err := readCorpus(corpusPath, l.domain, l.port)
	if err != nil {
		return 0, err
	}
	fmt.Printf("request-interpretation differential: %d requests from %s\n", len(rows), corpusPath)
	browsers := map[string]*browser{"anon": nil}
	for who, email := range map[string]string{"member": memberEmail, "admin": adminEmail} {
		b := l.newBrowser()
		if err := b.signIn("drafts", "/drafts", email); err != nil {
			return 0, fmt.Errorf("signing the %s in: %w", who, err)
		}
		browsers[who] = b
	}
	// Sanity: each signed-in caller reaches the probe it should, so a
	// corpus that only meets refusals cannot pass by default.
	for who, want := range map[string]string{"anon": "public", "member": "user", "admin": "admin"} {
		target := map[string]string{"public": "/probe/public/x", "user": "/probe/user/x", "admin": "/probe/admin/x"}[want]
		res, body, err := l.rawSend(corpusRow{SNI: "-", Host: "drafts." + l.domain + ":" + strconv.Itoa(l.port), Target: target}, cookieFor(browsers[who]))
		if err != nil {
			return 0, fmt.Errorf("the %s's control request: %w", who, err)
		}
		o := l.classify(res, body)
		if o.Handler != want || o.Email != identityEmail[who] {
			return 0, fmt.Errorf("the %s's control request to %s answered %s; the probe routes are not reachable as expected", who, target, o.summary())
		}
	}
	fmt.Println("  ok    each caller reaches its own probe with its own identity (control requests)")

	var prev map[string]string
	if baseline != "" {
		prev, err = readResults(baseline)
		if err != nil {
			return 0, err
		}
	}
	var lines []string
	failed, changed := 0, 0
	layers := map[string]int{}
	for _, r := range rows {
		var res *http.Response
		var body []byte
		var err error
		if r.Proto == "h2" {
			res, body, err = l.h2Send(r, cookieFor(browsers[r.Identity]))
		} else {
			res, body, err = l.rawSend(r, cookieFor(browsers[r.Identity]))
		}
		var o outcome
		if err != nil {
			o = outcome{Layer: "transport", Err: err.Error()}
		} else {
			o = l.classify(res, body)
		}
		layers[o.Layer]++
		v := violations(r, o)
		sum := o.summary()
		lines = append(lines, r.ID+"\t"+sum)
		if len(v) > 0 {
			failed++
			fmt.Printf("  FAIL  %s %s %q: %s\n", r.ID, r.Identity, r.Target, sum)
			for _, x := range v {
				fmt.Printf("          %s\n", x)
			}
			if o.probe != nil {
				fmt.Printf("          the handler read path %q (raw %q), host %q, pattern %q\n", o.probe.Path, o.probe.RawPath, o.probe.Host, o.probe.Pattern)
			}
		}
		if prev != nil {
			if p, ok := prev[r.ID]; ok && p != sum {
				changed++
				fmt.Printf("  CHANGED %s: was %q, now %q\n", r.ID, p, sum)
			}
		}
	}
	var ls []string
	for k, n := range layers {
		ls = append(ls, fmt.Sprintf("%s %d", k, n))
	}
	sort.Strings(ls)
	fmt.Printf("request-interpretation differential: answered by %s\n", strings.Join(ls, ", "))
	if prev != nil {
		fmt.Printf("request-interpretation differential: %d outcome(s) changed since the baseline\n", changed)
	}
	if out != "" {
		data := "# id\toutcome (labctl differential; status, layer, then what reached the handler)\n" + strings.Join(lines, "\n") + "\n"
		if err := os.WriteFile(out, []byte(data), 0o644); err != nil {
			return failed, err
		}
	}
	return failed, nil
}

func readResults(path string) (map[string]string, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	m := map[string]string{}
	for _, line := range strings.Split(string(data), "\n") {
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		id, sum, ok := strings.Cut(line, "\t")
		if ok {
			m[id] = sum
		}
	}
	return m, nil
}

// x509VerifyOpts checks the server's chain against the lab's own CA only,
// without a name, so that the SNI rows can send a name the certificate does
// not hold.
func x509VerifyOpts(l *lab, cs tls.ConnectionState) x509.VerifyOptions {
	inter := x509.NewCertPool()
	for _, c := range cs.PeerCertificates[1:] {
		inter.AddCert(c)
	}
	return x509.VerifyOptions{Roots: l.pool, Intermediates: inter}
}

// gatedTarget reports whether a target is one of Drafts' gated routes.
func gatedTarget(t string) bool {
	for _, p := range []string{"/probe/user", "/probe/admin", "/drafts", "/admin", "/notes"} {
		if strings.HasPrefix(strings.ToLower(t), p) {
			return true
		}
	}
	return false
}
