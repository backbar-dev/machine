//go:build linux

package system

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"io"
	"maps"
	"net"
	"net/http"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"
)

// AdminSocket is where Caddy's admin API listens inside its container: a
// unix socket on a tmpfs, mode 0600, owned by Caddy's uid (run-caddy.sh).
// It has no TCP listener at all. Root on the host reaches the socket through
// the container's root directory under /proc, so nothing is published and
// nothing else on the host or in another container can reach it.
const AdminSocket = "/run/caddy-admin/admin.sock"

// Caddy is the admin API client.
type Caddy struct {
	Stack   *Stack
	Service string // the compose service that runs Caddy
	// Socket overrides the socket's path (tests).
	Socket string

	container string
	pid       int
}

func (c *Caddy) socket() (string, error) {
	if c.Socket != "" {
		return c.Socket, nil
	}
	ctr, found, err := c.Stack.ServiceContainer(c.Service)
	if err != nil || !found {
		return "", fmt.Errorf("no %s container: %v", c.Service, err)
	}
	pid, err := c.Stack.Pid(ctr.Name)
	if err != nil {
		return "", err
	}
	c.container, c.pid = ctr.Name, pid
	return "/proc/" + strconv.Itoa(pid) + "/root" + AdminSocket, nil
}

// sameCaddy confirms, after a request, that the process whose root the
// socket was reached through is still Caddy's: a PID reused between the
// lookup and the dial would otherwise have answered.
func (c *Caddy) sameCaddy() error {
	if c.Socket != "" {
		return nil
	}
	pid, err := c.Stack.Pid(c.container)
	if err != nil || pid != c.pid {
		return fmt.Errorf("Caddy's process changed while its admin API was being used; nothing was trusted")
	}
	return nil
}

func (c *Caddy) client() (*http.Client, error) {
	sock, err := c.socket()
	if err != nil {
		return nil, err
	}
	return &http.Client{
		Timeout: 30 * time.Second,
		Transport: &http.Transport{
			DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
				var d net.Dialer
				return d.DialContext(ctx, "unix", sock)
			},
			DisableKeepAlives: true,
		},
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}, nil
}

func (c *Caddy) config() (any, string, error) {
	cl, err := c.client()
	if err != nil {
		return nil, "", err
	}
	resp, err := cl.Get("http://caddy-admin/config/")
	if err != nil {
		return nil, "", err
	}
	defer resp.Body.Close()
	b, err := io.ReadAll(io.LimitReader(resp.Body, 64<<20))
	if err != nil {
		return nil, "", err
	}
	if resp.StatusCode != 200 {
		return nil, "", fmt.Errorf("GET /config/: %d", resp.StatusCode)
	}
	if err := c.sameCaddy(); err != nil {
		return nil, "", err
	}
	// Numbers stay as written (durations in nanoseconds, sizes in bytes).
	dec := json.NewDecoder(bytes.NewReader(b))
	dec.UseNumber()
	var v any
	if err := dec.Decode(&v); err != nil {
		return nil, "", err
	}
	return v, resp.Header.Get("Etag"), nil
}

// walk visits every upstream "dial" in a configuration.
func walk(v any, fn func(dial string) string) {
	switch x := v.(type) {
	case map[string]any:
		if ups, ok := x["upstreams"].([]any); ok {
			for _, u := range ups {
				if m, ok := u.(map[string]any); ok {
					if d, ok := m["dial"].(string); ok {
						m["dial"] = fn(d)
					}
				}
			}
		}
		for _, y := range x {
			walk(y, fn)
		}
	case []any:
		for _, y := range x {
			walk(y, fn)
		}
	}
}

// Dials lists every upstream address.
func (c *Caddy) Dials() ([]string, error) {
	v, _, err := c.config()
	if err != nil {
		return nil, err
	}
	var out []string
	walk(v, func(d string) string { out = append(out, d); return d })
	return out, nil
}

// closedID marks the answers Close adds, so that Open removes those alone.
func closedID(service string) string { return "backbar-closed-" + service + "-" }

// pageStyle has the colours, sizes and card of Interlock's sign-in pages
// (internal/server/templates/base.html there), in rem so that a person's own
// text size counts.
const pageStyle = `:root{color-scheme:light dark;--bg:#f6f7f9;--card:#fff;--edge:transparent;--text:#1c1e21;--soft:#eef1f5;--link:#2563eb}` +
	`@media (prefers-color-scheme:dark){:root{--bg:#16181c;--card:#1f2228;--edge:#2c2f36;--text:#e7e9ea;--soft:#262b33;--link:#8bb0ff}main{box-shadow:none!important}}` +
	`*{box-sizing:border-box}` +
	`body{margin:0;min-height:100vh;padding:max(24px,8vh) 16px 32px;background:var(--bg);color:var(--text);font:1rem/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}` +
	`main{max-width:25rem;margin:0 auto;padding:1.5rem;background:var(--card);border:1px solid var(--edge);border-radius:14px;box-shadow:0 1px 3px rgba(0,0,0,.08),0 8px 24px rgba(0,0,0,.06);overflow-wrap:break-word}` +
	`svg{display:block;width:52px;height:52px;padding:14px;border-radius:26px;background:var(--soft);color:var(--link)}` +
	`h1{margin:1rem 0 .5rem;font-size:1.3125rem;line-height:1.75rem;font-weight:650;text-wrap:balance}` +
	`p{margin:0;font-size:.9375rem;line-height:1.375rem}` +
	`@media (max-width:420px){body{padding-top:16px}main{padding:1.25rem}}` +
	`@media print{body{padding:0}main{border:0;box-shadow:none}svg{display:none}}`

// pagePolicy lets the page have its own style and nothing else.
var pagePolicy = func() string {
	sum := sha256.Sum256([]byte(pageStyle))
	return "default-src 'none'; style-src 'sha256-" + base64.StdEncoding.EncodeToString(sum[:]) + "'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
}()

// page is what a person sees in place of a closed app: a language, a title
// and one heading for a screen reader, and nothing to fetch. It reads well
// without its style too. The words are the owner's to approve
// (docs/deploy-engine.md).
func page(title, heading, text, icon string) string {
	return `<!doctype html><html lang="en-AU"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light dark"><meta name="robots" content="noindex"><title>` + title +
		`</title><style>` + pageStyle + `</style></head><body><main><svg aria-hidden="true" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="` + icon + `"/></svg><h1>` +
		heading + "</h1><p>" + text + "</p></main></body></html>\n"
}

// checkForm is all that a page can say about a form. The page may answer the GET
// that follows a successful save, so it never says whether a form was saved.
const checkForm = "If you sent a form, check whether the form was saved before you send it again."

var pausedPage = page("Being updated", "This site is being updated",
	"Please try again in a few minutes. "+checkForm,
	"M20 11a8 8 0 0 0-14.3-4L4 9m0-5v5h5M4 13a8 8 0 0 0 14.3 4L20 15m0 5v-5h-5")

func stoppedPage(alerted bool) string {
	text := checkForm
	if alerted {
		text = "The person who looks after this site has been sent an alert. " + text
	}
	return page("Not available", "This site is not available at the moment", text,
		"M12 3a9 9 0 1 0 0 18a9 9 0 0 0 0-18M12 8v5M12 16.5v.01")
}

// Close puts a 503 answer before each handler that sends requests to the
// service. Handlers before it, such as the sign-in check, still run.
func (c *Caddy) Close(service string) error {
	return c.rewrite(service, pausedPage, "60")
}

// Stop is Close for a service that will not come back until a person acts,
// so it names no time to try again.
func (c *Caddy) Stop(service string, alerted bool) error {
	return c.rewrite(service, stoppedPage(alerted), "")
}

// Open removes what Close or Stop added.
func (c *Caddy) Open(service string) error {
	return c.rewrite(service, "", "")
}

var closedRe = regexp.MustCompile(`^backbar-closed-(.+)-[0-9]+$`)

// Closed names the services that have an answer of Close's or Stop's.
func (c *Caddy) Closed() ([]string, error) {
	v, _, err := c.config()
	if err != nil {
		return nil, err
	}
	found := map[string]bool{}
	var look func(v any)
	look = func(v any) {
		switch x := v.(type) {
		case map[string]any:
			id, _ := x["@id"].(string)
			if m := closedRe.FindStringSubmatch(id); m != nil {
				found[m[1]] = true
			}
			for _, y := range x {
				look(y)
			}
		case []any:
			for _, y := range x {
				look(y)
			}
		}
	}
	look(v)
	return slices.Sorted(maps.Keys(found)), nil
}

// rewrite replaces whatever answers in the service's place: with body, or with
// nothing when body is empty. A page whose own policy Caddy does not take is
// put there without it: the service is closed all the same, and at worst the
// page has no style.
func (c *Caddy) rewrite(service, body, retryAfter string) error {
	err := c.replace(service, body, retryAfter, rand.Text())
	if err != nil && body != "" {
		err = c.replace(service, body, retryAfter, "")
	}
	return err
}

// replace is one attempt. With a token, the page keeps its own policy.
func (c *Caddy) replace(service, body, retryAfter, token string) error {
	if !nameRe.MatchString(service) {
		return fmt.Errorf("bad service name")
	}
	v, etag, err := c.config()
	if err != nil {
		return err
	}
	v, removed := openHandlers(v, closedID(service))
	added := 0
	if body != "" {
		headers := map[string]any{"Cache-Control": []any{"no-store"}, "Content-Type": []any{"text/html; charset=utf-8"},
			"Content-Security-Policy": []any{pagePolicy}}
		if retryAfter != "" {
			headers["Retry-After"] = []any{retryAfter}
		}
		if token != "" {
			headers[closedHeader] = []any{token}
		}
		v = closeHandlers(v, service, &added, body, headers)
		if added == 0 {
			return fmt.Errorf("no handler sends requests to %s", service)
		}
		if token != "" {
			ownPolicy(v, service, token, &added)
		}
	} else if removed == 0 {
		return nil
	}
	return c.load(v, etag)
}

var numberRe = regexp.MustCompile(`^[0-9]+$`)

// openHandlers returns v without the handlers whose @id is prefix and a number.
func openHandlers(v any, prefix string) (any, int) {
	n := 0
	switch x := v.(type) {
	case map[string]any:
		for k, y := range x {
			z, m := openHandlers(y, prefix)
			x[k], n = z, n+m
		}
	case []any:
		out := x[:0]
		for _, y := range x {
			if m, ok := y.(map[string]any); ok {
				id, _ := m["@id"].(string)
				// The number must follow at once: app-b's markers begin with
				// app's prefix too.
				if rest, ok := strings.CutPrefix(id, prefix); ok && numberRe.MatchString(rest) {
					n++
					continue
				}
			}
			z, m := openHandlers(y, prefix)
			out, n = append(out, z), n+m
		}
		return out, n
	}
	return v, n
}

// closeHandlers returns v with a 503 answer before each reverse_proxy that
// dials the service by its name.
func closeHandlers(v any, service string, n *int, body string, headers map[string]any) any {
	switch x := v.(type) {
	case map[string]any:
		for k, y := range x {
			x[k] = closeHandlers(y, service, n, body, headers)
		}
	case []any:
		out := []any{} // an empty list stays one, rather than becoming null
		for _, y := range x {
			if m, ok := y.(map[string]any); ok && m["handler"] == "reverse_proxy" && proxiesTo(m, service) {
				*n++
				out = append(out, map[string]any{
					"@id": closedID(service) + strconv.Itoa(*n), "handler": "static_response", "status_code": 503,
					"headers": headers, "body": body,
				})
			}
			out = append(out, closeHandlers(y, service, n, body, headers))
		}
		return out
	}
	return v
}

// closedHeader marks an answer of Close's inside Caddy, with a token that is
// new each time and that no app knows. It never leaves Caddy.
const closedHeader = "Backbar-Closed"

// ownPolicy keeps the page's own Content-Security-Policy. A route may add the
// app's policy to every answer as it is sent, and that would block the page's
// style. The first of a list of routes has the last word on its answers, and
// this one speaks only about an answer that carries the token.
func ownPolicy(v any, service, token string, n *int) {
	root, _ := v.(map[string]any)
	apps, _ := root["apps"].(map[string]any)
	h, _ := apps["http"].(map[string]any)
	servers, _ := h["servers"].(map[string]any)
	for _, name := range slices.Sorted(maps.Keys(servers)) {
		server, _ := servers[name].(map[string]any)
		errs, _ := server["errors"].(map[string]any) // what a site answers after an error
		for _, in := range []map[string]any{server, errs} {
			routes, _ := in["routes"].([]any)
			if !holds(routes, closedID(service)) {
				continue
			}
			*n++
			in["routes"] = append([]any{map[string]any{
				"@id": closedID(service) + strconv.Itoa(*n),
				"handle": []any{map[string]any{"handler": "headers", "response": map[string]any{
					"deferred": true,
					"require":  map[string]any{"status_code": []any{503}, "headers": map[string]any{closedHeader: []any{token}}},
					"set":      map[string]any{"Content-Security-Policy": []any{pagePolicy}},
					"delete":   []any{closedHeader},
				}}},
			}}, routes...)
		}
	}
}

// holds says whether v has something that Close added for the id's service.
func holds(v any, prefix string) bool {
	switch x := v.(type) {
	case map[string]any:
		if id, _ := x["@id"].(string); strings.HasPrefix(id, prefix) && closedRe.MatchString(id) {
			return true
		}
		for _, y := range x {
			if holds(y, prefix) {
				return true
			}
		}
	case []any:
		return slices.ContainsFunc(x, func(y any) bool { return holds(y, prefix) })
	}
	return false
}

func proxiesTo(handler map[string]any, service string) bool {
	ups, _ := handler["upstreams"].([]any)
	for _, u := range ups {
		if m, ok := u.(map[string]any); ok {
			d, _ := m["dial"].(string)
			if h, _, _ := strings.Cut(d, ":"); strings.EqualFold(h, service) {
				return true
			}
		}
	}
	return false
}

// Retarget rewrites the upstreams whose host is from to host to and loads
// the result. Caddy's /load adapts and validates the whole configuration
// before it replaces the running one, and the replacement is graceful:
// requests in flight finish on the old handlers. The ETag makes the load
// refuse if anything else changed the configuration since it was read.
func (c *Caddy) Retarget(from, to string) error {
	if !nameRe.MatchString(from) || !nameRe.MatchString(to) {
		return fmt.Errorf("bad upstream names")
	}
	v, etag, err := c.config()
	if err != nil {
		return err
	}
	n := 0
	walk(v, func(d string) string {
		h, p, ok := strings.Cut(d, ":")
		if ok && h == from {
			n++
			return to + ":" + p
		}
		return d
	})
	if n == 0 {
		return fmt.Errorf("no upstream dials %s", from)
	}
	if err := c.load(v, etag); err != nil {
		return err
	}
	dials, err := c.Dials()
	if err != nil {
		return err
	}
	for _, d := range dials {
		if h, _, _ := strings.Cut(d, ":"); h == from {
			return fmt.Errorf("Caddy still dials %s after the load", from)
		}
	}
	return nil
}

// load replaces Caddy's whole configuration with v, unless it has changed
// since etag was read.
func (c *Caddy) load(v any, etag string) error {
	body, err := json.Marshal(v)
	if err != nil {
		return err
	}
	cl, err := c.client()
	if err != nil {
		return err
	}
	req, _ := http.NewRequest(http.MethodPost, "http://caddy-admin/load", bytes.NewReader(body))
	req.Header.Set("Content-Type", "application/json")
	if etag != "" {
		req.Header.Set("If-Match", etag)
	}
	resp, err := cl.Do(req)
	if err != nil {
		return err
	}
	msg, _ := io.ReadAll(io.LimitReader(resp.Body, 4096))
	resp.Body.Close()
	if resp.StatusCode != 200 {
		return fmt.Errorf("POST /load: %d %s", resp.StatusCode, strings.TrimSpace(string(msg)))
	}
	return c.sameCaddy()
}
