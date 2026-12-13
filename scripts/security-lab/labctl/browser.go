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
	return reply{status: res.StatusCode, location: res.Header.Get("Location"), body: string(data)}, nil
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
// redirect to sign in or to its refusal page, or a 401 or 403.
func (l *lab) refusedByGateway(r reply) bool {
	if r.status == http.StatusUnauthorized || r.status == http.StatusForbidden {
		return true
	}
	return (r.status == http.StatusFound || r.status == http.StatusSeeOther) &&
		strings.HasPrefix(r.location, l.url("auth", "/"))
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
// gateway's sign-in page and the code mailed to email, back to that page.
func (b *browser) signIn(sub, path, email string) error {
	r, err := b.get(b.lab.url(sub, path))
	if err != nil {
		return err
	}
	if r.status != http.StatusFound || !strings.HasPrefix(r.location, b.lab.url("auth", "/login")) {
		return fmt.Errorf("%s%s without a session answered %s, not the sign-in page", sub, path, r)
	}
	login, err := b.get(r.location)
	if err != nil {
		return err
	}
	if login.status != http.StatusOK {
		return fmt.Errorf("the sign-in page answered %s", login)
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
	if done.status != http.StatusFound {
		return fmt.Errorf("entering the code for %s answered %s", email, done)
	}
	return nil
}
