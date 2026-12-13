//go:build linux

package system

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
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
	if err := c.sameCaddy(); err != nil {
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
