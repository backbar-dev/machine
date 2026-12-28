//go:build linux

package system

import (
	"encoding/json"
	"io"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
)

func TestParseCurl(t *testing.T) {
	p := parseCurl("HTTP/1.1 200 OK\r\nX-Release: 0123abcd4567\r\nContent-Type: text/plain\r\n\r\n\n200")
	if p.Status != 200 || p.Release != "0123abcd4567" {
		t.Fatalf("%+v", p)
	}
	if p := parseCurl("\n000"); p.Status != 0 {
		t.Fatalf("%+v", p)
	}
}

const caddyCfg = `{"admin":{"listen":"unix//run/caddy-admin/admin.sock|0600"},"apps":{"http":{"servers":{"srv0":{"listen":[":443"],
"routes":[{"handle":[{"handler":"subroute","routes":[{"handle":[{"handler":"reverse_proxy","upstreams":[{"dial":"auth:9091"}]},
{"handler":"reverse_proxy","upstreams":[{"dial":"web:8080"}],"transport":{"protocol":"http","read_timeout":30000000000}}]}]}]},
{"handle":[{"handler":"reverse_proxy","upstreams":[{"dial":"web:8080"}]}]}]}}}}}`

// A fake admin API on a unix socket: it serves the configuration with an
// ETag, accepts /load only with the matching If-Match, and keeps what it
// was given. It refuses a configuration that contains one of refuses.
func fakeAdmin(t *testing.T, start string, refuses ...string) (*Caddy, func() string, *int) {
	t.Helper()
	sock := filepath.Join(t.TempDir(), "admin.sock")
	ln, err := net.Listen("unix", sock)
	if err != nil {
		t.Fatal(err)
	}
	var mu sync.Mutex
	cfg, version, loads := start, 1, 0
	srv := &http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		defer mu.Unlock()
		etag := `"v` + string(rune('0'+version)) + `"`
		switch {
		case r.Method == http.MethodGet && r.URL.Path == "/config/":
			w.Header().Set("Etag", etag)
			_, _ = io.WriteString(w, cfg)
		case r.Method == http.MethodPost && r.URL.Path == "/load":
			if r.Header.Get("If-Match") != etag {
				w.WriteHeader(http.StatusPreconditionFailed)
				return
			}
			b, _ := io.ReadAll(r.Body)
			var v any
			if json.Unmarshal(b, &v) != nil || slices.ContainsFunc(refuses, func(r string) bool { return strings.Contains(string(b), r) }) {
				w.WriteHeader(http.StatusBadRequest)
				return
			}
			cfg = string(b)
			version++
			loads++
		default:
			w.WriteHeader(404)
		}
	})}
	go func() { _ = srv.Serve(ln) }()
	t.Cleanup(func() { _ = srv.Close() })
	return &Caddy{Socket: sock}, func() string { mu.Lock(); defer mu.Unlock(); return cfg }, &loads
}

func TestRetargetRewritesOnlyThatServiceAndKeepsNumbers(t *testing.T) {
	c, cfg, loads := fakeAdmin(t, caddyCfg)
	dials, err := c.Dials()
	if err != nil || strings.Join(dials, ",") != "auth:9091,web:8080,web:8080" && strings.Join(dials, ",") != "web:8080,auth:9091,web:8080" {
		t.Fatalf("dials %v %v", dials, err)
	}
	if err := c.Retarget("web", "web-candidate"); err != nil {
		t.Fatal(err)
	}
	got := cfg()
	if strings.Count(got, `"web-candidate:8080"`) != 2 || !strings.Contains(got, `"auth:9091"`) || strings.Contains(got, `"web:8080"`) {
		t.Fatalf("config after retarget: %s", got)
	}
	if !strings.Contains(got, "30000000000") || !strings.Contains(got, `unix//run/caddy-admin/admin.sock|0600`) {
		t.Fatalf("numbers or admin settings changed: %s", got)
	}
	if err := c.Retarget("web-candidate", "web"); err != nil || *loads != 2 {
		t.Fatalf("back: %v loads %d", err, *loads)
	}
	if err := c.Retarget("nothing", "web"); err == nil {
		t.Fatal("a retarget that matches no upstream must fail")
	}
	if err := c.Retarget("web", "bad name;rm"); err == nil {
		t.Fatal("a bad name was accepted")
	}
}

func TestDemoClosedReadsTheResetsRecord(t *testing.T) {
	for text, want := range map[string]bool{"": false, "{": false, `{"at": 5}`: false, `{"at": 5, "closed": false}`: false, `{"closed": true, "at": 5.5}`: true} {
		r := &Releases{State: t.TempDir()}
		if text != "" {
			if err := os.WriteFile(filepath.Join(r.State, "demo-reset.json"), []byte(text), 0o600); err != nil {
				t.Fatal(err)
			}
		}
		if got := r.DemoClosed(); got != want {
			t.Errorf("%q: closed %v", text, got)
		}
	}
}

func TestReleasesReadFileStaysInside(t *testing.T) {
	x := NewReleases(&Runner{})
	for _, rel := range []string{"../../etc/shadow", "/etc/shadow"} {
		if _, err := x.ReadFile("/opt/deploy-releases/"+strings.Repeat("a", 40), rel); err == nil {
			t.Fatalf("%s was read", rel)
		}
	}
	if _, err := x.ReadFile("/etc", "passwd"); err == nil {
		t.Fatal("a directory that is not a release was read")
	}
}

func TestRunHooksOnlyForIncludedApps(t *testing.T) {
	dir := t.TempDir()
	log := filepath.Join(dir, "ran")
	for _, a := range []string{"web", "gone", "notexec"} {
		if err := os.MkdirAll(filepath.Join(dir, "apps", a), 0o755); err != nil {
			t.Fatal(err)
		}
		mode := os.FileMode(0o755)
		if a == "notexec" {
			mode = 0o644
		}
		script := "#!/bin/sh\necho " + a + " >>" + log + "\n"
		if err := os.WriteFile(filepath.Join(dir, "apps", a, "deploy.sh"), []byte(script), mode); err != nil {
			t.Fatal(err)
		}
	}
	root := "include:\n  - apps/web/docker-compose.yml\n  # - apps/gone/docker-compose.yml\n  - apps/notexec/docker-compose.yml\n"
	if err := os.WriteFile(filepath.Join(dir, "docker-compose.yml"), []byte(root), 0o644); err != nil {
		t.Fatal(err)
	}
	var out strings.Builder
	h := &Host{R: &Runner{Out: &out}}
	if err := h.RunHooks(dir, map[string]bool{"held": true}); err != nil {
		t.Fatal(err)
	}
	b, _ := os.ReadFile(log)
	if string(b) != "web\n" {
		t.Fatalf("hooks that ran: %q", b)
	}
	if !strings.Contains(out.String(), "Not running apps/gone/deploy.sh: apps/gone is not in docker-compose.yml's include list.") {
		t.Fatalf("log: %s", out.String())
	}
}

func TestStaleMountsAnswer(t *testing.T) {
	dir := t.TempDir()
	bin := filepath.Join(dir, "helper")
	s := &Stack{R: &Runner{}, StaleMountsBin: bin}
	for _, c := range []struct {
		script   string
		found    int
		complete bool
	}{
		{"printf 'web\\tapps/x\\nend\\n'", 1, true},
		{"echo end", 0, true},
		{"printf 'web\\tapps/x\\n'; exit 1", 1, false},
		{"printf 'web\\tapps/x\\n'", 1, false},
		{"exit 0", 0, false},
		{"", 0, false},
	} {
		_ = os.Remove(bin)
		if c.script != "" {
			if err := os.WriteFile(bin, []byte("#!/bin/sh\n"+c.script+"\n"), 0o755); err != nil {
				t.Fatal(err)
			}
		}
		out, err := s.StaleMounts("/x")
		if len(out["web"]) != c.found || (err == nil) != c.complete {
			t.Errorf("%q: found %v, error %v", c.script, out, err)
		}
	}
}
