//go:build linux

package system

import (
	"context"
	"crypto/tls"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"regexp"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/backbar-dev/machine/deployd/internal/engine"
)

// Prober answers the engine's HTTP questions.
type Prober struct {
	R     *Runner
	Stack *Stack
	Caddy string // the compose service that runs Caddy
	// Probes is vps-deploy-probes; SmokeHook the optional smoke test.
	Probes    string
	SmokeHook string
}

var pathRe = regexp.MustCompile(`^/[A-Za-z0-9._~/-]*$`)

// Ready asks http://<name>:<port><path> with curl inside Caddy's container,
// so the answer comes over the same network and name Caddy will use. The
// caddy image ships curl; the app images (distroless) have no shell.
func (p *Prober) Ready(name, port, path string) engine.Probe {
	if !nameRe.MatchString(name) || !regexp.MustCompile(`^[0-9]{1,5}$`).MatchString(port) || !pathRe.MatchString(path) {
		return engine.Probe{Err: fmt.Errorf("bad readiness target")}
	}
	ctr, found, err := p.Stack.ServiceContainer(p.Caddy)
	if err != nil || !found {
		return engine.Probe{Err: fmt.Errorf("no %s container", p.Caddy)}
	}
	out, err := (&Runner{}).Output(15*time.Second, "/", nil, p.Stack.Docker, "exec", ctr.Name,
		"curl", "-sS", "-m", "5", "-o", "/dev/null", "-D", "-", "-w", "\n%{http_code}",
		"http://"+name+":"+port+path)
	if err != nil {
		return engine.Probe{Err: err}
	}
	return parseCurl(string(out))
}

func parseCurl(s string) engine.Probe {
	lines := strings.Split(strings.TrimRight(s, "\n"), "\n")
	code, _ := strconv.Atoi(strings.TrimSpace(lines[len(lines)-1]))
	pr := engine.Probe{Status: code}
	for _, l := range lines {
		if k, v, ok := strings.Cut(l, ":"); ok && strings.EqualFold(strings.TrimSpace(k), "X-Release") {
			pr.Release = strings.TrimSpace(v)
		}
	}
	return pr
}

func noRedirect(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }

func answer(resp *http.Response, err error) engine.Probe {
	if err != nil {
		return engine.Probe{Err: err}
	}
	defer resp.Body.Close()
	_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 1<<20))
	return engine.Probe{Status: resp.StatusCode, Release: resp.Header.Get("X-Release")}
}

// ThroughCaddy asks the local Caddy for https://host/path, as the probes
// do: the address is 127.0.0.1, the name goes in SNI and Host, and the
// certificate is not checked (it may still be issuing). Redirects are not
// followed.
func (p *Prober) ThroughCaddy(host, path string, headers map[string]string) engine.Probe {
	if !pathRe.MatchString(path) {
		return engine.Probe{Err: fmt.Errorf("bad path")}
	}
	cl := &http.Client{
		Timeout:       10 * time.Second,
		CheckRedirect: noRedirect,
		Transport: &http.Transport{
			DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
				var d net.Dialer
				return d.DialContext(ctx, "tcp", "127.0.0.1:443")
			},
			TLSClientConfig:   &tls.Config{ServerName: host, InsecureSkipVerify: true}, //nolint:gosec // a routing probe, as vps-deploy-probes
			DisableKeepAlives: true,
		},
	}
	req, err := http.NewRequest(http.MethodGet, "https://"+host+path, nil)
	if err != nil {
		return engine.Probe{Err: err}
	}
	req.Header.Set("User-Agent", "vps-deployd")
	for k, v := range headers {
		req.Header.Set(k, v)
	}
	return answer(cl.Do(req))
}

// External asks https://host/path through public DNS with the certificate
// verified. A host with no address in DNS is reported as not in DNS.
func (p *Prober) External(host, path string) (engine.Probe, bool) {
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if addrs, err := net.DefaultResolver.LookupHost(ctx, host); err != nil || len(addrs) == 0 {
		return engine.Probe{}, false
	}
	cl := &http.Client{Timeout: 15 * time.Second, CheckRedirect: noRedirect,
		Transport: &http.Transport{DisableKeepAlives: true, TLSClientConfig: &tls.Config{MinVersion: tls.VersionTLS12}}}
	req, err := http.NewRequest(http.MethodGet, "https://"+host+path, nil)
	if err != nil {
		return engine.Probe{Err: err}, true
	}
	req.Header.Set("User-Agent", "vps-deployd")
	return answer(cl.Do(req)), true
}

// LocalProbes runs vps-deploy-probes quietly; it returns the failing hosts.
func (p *Prober) LocalProbes(dir string) ([]string, error) {
	f, err := os.CreateTemp("/run", "vps-deployd.probes.")
	if err != nil {
		return nil, err
	}
	name := f.Name()
	f.Close()
	defer os.Remove(name)
	err = p.R.Stream(15*time.Minute, "/", []string{"VPS_DEPLOY_PROBES_NOTIFY=", "VPS_DEPLOY_PROBES_FAILED_FILE=" + name}, nil, p.Probes, dir)
	if err == nil {
		return nil, nil
	}
	b, _ := os.ReadFile(name)
	var hosts []string
	for _, l := range strings.Split(string(b), "\n") {
		if l = strings.TrimSpace(l); l != "" {
			hosts = append(hosts, l)
		}
	}
	if len(hosts) == 0 {
		return []string{"(the probes did not run to the end; the deploy log has the detail)"}, nil
	}
	return hosts, nil
}

// Smoke runs the authenticated smoke hook, when the server has one. The hook
// is a root-owned executable that no one else can write, in a directory no
// one else can write; anything else is refused rather than run as root. It
// reads the deploy as JSON on stdin and exits 0 when the synthetic identity
// could do what it checks. Absent means not configured.
func (p *Prober) Smoke(input []byte) (bool, error) {
	fi, err := os.Lstat(p.SmokeHook)
	if errors.Is(err, os.ErrNotExist) {
		return false, nil
	}
	if err != nil {
		return true, err
	}
	if err := rootOnly(p.SmokeHook, fi); err != nil {
		return true, err
	}
	dir := p.SmokeHook[:strings.LastIndex(p.SmokeHook, "/")]
	if di, err := os.Stat(dir); err != nil {
		return true, err
	} else if err := rootOnly(dir, di); err != nil {
		return true, err
	}
	if fi.Mode()&0o100 == 0 {
		return true, fmt.Errorf("%s is not executable", p.SmokeHook)
	}
	return true, p.R.Stream(2*time.Minute, "/", nil, input, p.SmokeHook)
}

func rootOnly(path string, fi os.FileInfo) error {
	st, ok := fi.Sys().(*syscall.Stat_t)
	if !ok || st.Uid != 0 {
		return fmt.Errorf("%s is not owned by root; refusing to run it", path)
	}
	if fi.Mode()&os.ModeSymlink != 0 {
		return fmt.Errorf("%s is a link; refusing to run it", path)
	}
	if fi.Mode().Perm()&0o022 != 0 {
		return fmt.Errorf("%s is writable by someone other than root; refusing to run it", path)
	}
	return nil
}
