package main

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"fmt"
	"html"
	"io"
	"net"
	"net/http"
	"net/http/cookiejar"
	"net/url"
	"os"
	"regexp"
	"slices"
	"strings"
	"time"
)

// lab is where the lab answers: every host under domain is served by the
// lab's Caddy on 127.0.0.1:port, with certificates from Caddy's local CA.
type lab struct {
	domain string
	port   int
	pool   *x509.CertPool
}

func newLab(domain string, port int, caFile string) (*lab, error) {
	pem, err := os.ReadFile(caFile)
	if err != nil {
		return nil, fmt.Errorf("reading Caddy's root certificate: %w", err)
	}
	pool := x509.NewCertPool()
	if !pool.AppendCertsFromPEM(pem) {
		return nil, fmt.Errorf("%s holds no certificate", caFile)
	}
	return &lab{domain: domain, port: port, pool: pool}, nil
}

// url is the address of path on the lab host named sub, as a browser
// writes it.
func (l *lab) url(sub, path string) string {
	return fmt.Sprintf("https://%s.%s:%d%s", sub, l.domain, l.port, path)
}

// origin is the Origin a browser sends from the lab host named sub.
func (l *lab) origin(sub string) string { return l.url(sub, "") }

// browser is a cookie-carrying client that never follows redirects, so that
// each hop can be read, and that sends every connection to the lab's Caddy
// whatever the host name, as a hosts-file entry would.
type browser struct {
	lab *lab
	c   *http.Client
}

func (l *lab) newBrowser() *browser {
	jar, _ := cookiejar.New(nil)
	d := &net.Dialer{Timeout: 5 * time.Second}
	addr := fmt.Sprintf("127.0.0.1:%d", l.port)
	return &browser{lab: l, c: &http.Client{
		Jar:     jar,
		Timeout: 20 * time.Second,
		Transport: &http.Transport{
			DialContext: func(ctx context.Context, network, _ string) (net.Conn, error) {
				return d.DialContext(ctx, network, addr)
			},
			TLSClientConfig: &tls.Config{RootCAs: l.pool, MinVersion: tls.VersionTLS12},
		},
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}}
}

type reply struct {
	status   int
	location string
	body     string
}

func (r reply) String() string {
	if r.location != "" {
		return fmt.Sprintf("%d to %s", r.status, r.location)
	}
	return fmt.Sprint(r.status)
}

func (b *browser) do(method, target string, form url.Values, hdr map[string]string) (reply, error) {
	var body io.Reader
	if form != nil {
		body = strings.NewReader(form.Encode())
	}
	req, err := http.NewRequest(method, target, body)
	if err != nil {
		return reply{}, err
	}
	if form != nil {
		req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	}
	for k, v := range hdr {
		req.Header.Set(k, v)
	}
	res, err := b.c.Do(req)
	if err != nil {
		return reply{}, fmt.Errorf("%s %s: %w", method, target, err)
	}
	defer res.Body.Close()
	data, _ := io.ReadAll(io.LimitReader(res.Body, 4<<20))
	r := reply{status: res.StatusCode, location: res.Header.Get("Location"), body: string(data)}
	if r.location == "" && strings.HasPrefix(target, b.lab.url("auth", "/")) {
		r.location = onward(res.Header)
	}
	return r, nil
}

// onward also reads a page that goes on at once. It returns the address, or
// "" when the page stays.
func onward(h http.Header) string {
	to, ok := strings.CutPrefix(h.Get("Refresh"), "0;url=")
	if !ok {
		return ""
	}
	return to
}

func (b *browser) get(target string) (reply, error) { return b.do(http.MethodGet, target, nil, nil) }

// post sends a form to an app as a same-origin page of that app would.
func (b *browser) post(sub, path string, form url.Values) (reply, error) {
	return b.do(http.MethodPost, b.lab.url(sub, path), form,
		map[string]string{"Origin": b.lab.origin(sub), "Sec-Fetch-Site": "same-origin"})
}

// submit posts a form from one of the gateway's own pages, with the headers
// a same-origin navigation sends under the pages' no-referrer policy.
func (b *browser) submit(path string, form url.Values) (reply, error) {
	return b.do(http.MethodPost, b.lab.url("auth", path), form,
		map[string]string{"Origin": "null", "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "navigate"})
}

var reHidden = regexp.MustCompile(`<input type="hidden" name="([^"]+)" value="([^"]*)">`)

// hidden returns the hidden fields of the forms on a page, as a browser
// would submit them.
func hidden(page string) url.Values {
	v := url.Values{}
	for _, m := range reHidden.FindAllStringSubmatch(page, -1) {
		v.Set(m[1], html.UnescapeString(m[2]))
	}
	return v
}

// refusedByGateway reports whether the gateway refused a request: a
// redirect to sign in, at an address's /_backbar/start or at the sign-in
// host, or to its refusal page, or a 401 or 403.
func (l *lab) refusedByGateway(r reply) bool {
	if r.status == http.StatusUnauthorized || r.status == http.StatusForbidden {
		return true
	}
	if r.status != http.StatusFound && r.status != http.StatusSeeOther {
		return false
	}
	if strings.HasPrefix(r.location, l.url("auth", "/")) {
		return true
	}
	u, err := url.Parse(r.location)
	return err == nil && strings.HasSuffix(u.Hostname(), "."+l.domain) && u.Path == startPath
}

// sentToSignIn reports whether r sends a visitor of the app host sub to sign
// in as guard contract 6 does: a 302 to that same address's /_backbar/start.
func (l *lab) sentToSignIn(sub string, r reply) bool {
	return r.status == http.StatusFound && strings.HasPrefix(r.location, l.url(sub, startPath+"?"))
}

// The hand-off's paths (guard contract 6). A guarded address sends a
// visitor with no session of its own to its /_backbar/start, which hands
// the browser to the sign-in host's /_backbar/hand-off. A browser signed in
// there is sent back to the address's /_backbar/session, which sets the
// address's own cookie, sessionCookie, and returns it to the page.
const (
	startPath     = "/_backbar/start"
	sessionPath   = "/_backbar/session"
	signOutPath   = "/_backbar/sign-out"
	sessionCookie = "__Host-backbar-session"
)

// appHosts are the lab's guarded app hosts. Each holds its own session, so
// a browser signed in at the sign-in host is handed a session at each, as a
// person's browser is on first opening each app.
var appHosts = []string{"drafts", "noticeboard", "handbook"}

// follow goes on from r, the answer to a GET of from, as a browser does, and
// returns the last answer, the address that gave it and every address visited
// after from. The browser's jar keeps each host's cookies to that host.
func (b *browser) follow(from string, r reply) (reply, string, []string, error) {
	at := from
	var hops []string
	for i := 0; r.location != ""; i++ {
		if i == 12 {
			return r, at, hops, fmt.Errorf("more than 12 redirects from %s; last at %s", from, at)
		}
		base, err := url.Parse(at)
		if err != nil {
			return r, at, hops, err
		}
		next, err := base.Parse(r.location)
		if err != nil {
			return r, at, hops, err
		}
		at = next.String()
		hops = append(hops, at)
		if r, err = b.get(at); err != nil {
			return r, at, hops, err
		}
	}
	return r, at, hops, nil
}

// hasSession reports whether the browser holds the app host sub's own
// session cookie.
func (b *browser) hasSession(sub string) bool {
	u, _ := url.Parse(b.lab.url(sub, "/"))
	for _, c := range b.c.Jar.Cookies(u) {
		if c.Name == sessionCookie && c.Value != "" {
			return true
		}
	}
	return false
}

// handedBack checks the end of a hand-off that began at sub: the address's
// /_backbar/session was visited and set the address's cookie, and the chain
// did not end at a sign-in page or a redirect to one. A page that refuses a
// person who lacks its role ends a hand-off only when mayLackRole is set.
func (b *browser) handedBack(sub string, final reply, at string, hops []string, mayLackRole bool) error {
	signInPage := strings.HasPrefix(at, b.lab.url("auth", "/login")) || final.status/100 == 3
	refused := b.lab.refusedByGateway(final) && !mayLackRole
	issued := false
	for _, h := range hops {
		issued = issued || strings.HasPrefix(h, b.lab.url(sub, sessionPath+"?"))
	}
	switch {
	case !issued:
		return fmt.Errorf("the hand-off to %s never reached its %s (ended at %s, %s)", sub, sessionPath, at, final)
	case !b.hasSession(sub):
		return fmt.Errorf("%s set no %s cookie at the hand-off", sub, sessionCookie)
	case signInPage || refused:
		return fmt.Errorf("the hand-off to %s ended at a sign-in or refusal (%s, %s)", sub, at, final)
	}
	return nil
}

// enter hands a browser signed in at the sign-in host a session at the app
// host sub, as its first visit to that app does.
func (b *browser) enter(sub string) error {
	from := b.lab.url(sub, startPath+"?rd=%2F")
	r, err := b.get(from)
	if err != nil {
		return err
	}
	final, at, hops, err := b.follow(from, r)
	if err != nil {
		return err
	}
	return b.handedBack(sub, final, at, hops, true)
}

// enterApps hands a browser signed in at the sign-in host a session at
// every app host but those in skip.
func (b *browser) enterApps(skip ...string) error {
	for _, sub := range appHosts {
		if slices.Contains(skip, sub) {
			continue
		}
		if err := b.enter(sub); err != nil {
			return err
		}
	}
	return nil
}

// --- captured mail ------------------------------------------------------------

var reCode = regexp.MustCompile(`^(\d{6,10}) is your sign-in code`)

// codes returns the sign-in codes Mailpit holds for addr, newest first.
func (b *browser) codes(addr string) ([]string, error) {
	q := url.Values{"query": {`to:"` + addr + `"`}}
	r, err := b.get(b.lab.url("mail", "/api/v1/search?"+q.Encode()))
	if err != nil {
		return nil, err
	}
	if r.status != http.StatusOK {
		return nil, fmt.Errorf("reading the captured mail answered %s", r)
	}
	var res struct {
		Messages []struct {
			Subject string `json:"Subject"`
		} `json:"messages"`
	}
	if err := json.Unmarshal([]byte(r.body), &res); err != nil {
		return nil, fmt.Errorf("reading the captured mail: %w", err)
	}
	var out []string
	for _, m := range res.Messages {
		if c := reCode.FindStringSubmatch(m.Subject); c != nil {
			out = append(out, c[1])
		}
	}
	return out, nil
}

// codeFor waits for a code mailed to addr after the first before codes.
func (b *browser) codeFor(addr string, before int) (string, error) {
	deadline := time.Now().Add(30 * time.Second)
	for time.Now().Before(deadline) {
		cs, err := b.codes(addr)
		if err != nil {
			return "", err
		}
		if len(cs) > before {
			return cs[0], nil
		}
		time.Sleep(300 * time.Millisecond)
	}
	return "", fmt.Errorf("no sign-in code reached the captured mail for %s within 30 seconds", addr)
}

// signIn goes from a page of the app sub that needs sign-in, through the
// address's /_backbar/start, the sign-in host's hand-off and its sign-in
// page, and the code mailed to email, back through the hand-off to that
// page, where the address sets its own session. The browser is then handed
// a session at the lab's other app hosts too. A redirect to sign in never
// counts as having signed in.
func (b *browser) signIn(sub, path, email string) error {
	from := b.lab.url(sub, path)
	r, err := b.get(from)
	if err != nil {
		return err
	}
	if !b.lab.sentToSignIn(sub, r) {
		return fmt.Errorf("%s%s without a session answered %s, not its %s", sub, path, r, startPath)
	}
	login, at, _, err := b.follow(from, r)
	if err != nil {
		return err
	}
	if !strings.HasPrefix(at, b.lab.url("auth", "/login")) || login.status != http.StatusOK {
		return fmt.Errorf("the hand-off from %s%s ended at %s (%s), not the sign-in page", sub, path, at, login)
	}
	have, err := b.codes(email)
	if err != nil {
		return err
	}
	form := hidden(login.body)
	form.Set("email", email)
	codePage, err := b.submit("/request", form)
	if err != nil {
		return err
	}
	if codePage.status != http.StatusOK {
		return fmt.Errorf("asking for a code for %s answered %s", email, codePage)
	}
	code, err := b.codeFor(email, len(have))
	if err != nil {
		return err
	}
	form = hidden(codePage.body)
	form.Set("code", code)
	done, err := b.submit("/verify-code", form)
	if err != nil {
		return err
	}
	if done.location == "" {
		return fmt.Errorf("entering the code for %s answered %s", email, done)
	}
	final, at, hops, err := b.follow(b.lab.url("auth", "/verify-code"), done)
	if err != nil {
		return err
	}
	if err := b.handedBack(sub, final, at, hops, false); err != nil {
		return err
	}
	if at != from || final.status != http.StatusOK {
		return fmt.Errorf("after signing in, %s was returned to %s (%s), not %s%s", email, at, final, sub, path)
	}
	return b.enterApps(sub)
}
