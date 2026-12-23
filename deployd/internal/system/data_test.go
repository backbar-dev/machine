//go:build linux

package system

import (
	"encoding/json"
	"reflect"
	"strings"
	"testing"

	"github.com/backbar-dev/machine/deployd/internal/engine"
)

const caddyConfig = `{"apps":{"http":{"servers":{"s":{"listen":[],"routes":[
 {"match":[{"host":["a.example"]}],"handle":[{"handler":"subroute","routes":[
   {"handle":[{"handler":"reverse_proxy","upstreams":[{"dial":"auth:9091"}]}]},
   {"handle":[{"handler":"headers"},{"handler":"reverse_proxy","upstreams":[{"dial":"app:8080"}]}]}]}]},
 {"handle":[{"handler":"reverse_proxy","upstreams":[{"dial":"app-1:8080"}]}]}]}}}}}`

func parsed(t *testing.T, s string) any {
	t.Helper()
	var v any
	if err := json.Unmarshal([]byte(s), &v); err != nil {
		t.Fatal(err)
	}
	return v
}

func ids(v any) []string {
	b, _ := json.Marshal(v)
	var out []string
	for _, p := range strings.Split(string(b), `"@id":"`)[1:] {
		id, _, _ := strings.Cut(p, `"`)
		out = append(out, id)
	}
	return out
}

func TestCloseAndOpenAreExact(t *testing.T) {
	n := 0
	v := closeHandlers(parsed(t, caddyConfig), "app", &n, "b", nil)
	if n != 1 || !reflect.DeepEqual(ids(v), []string{"backbar-closed-app-1"}) {
		t.Fatalf("n %d, %v", n, ids(v))
	}
	b, _ := json.Marshal(v)
	// The answer comes after the handler before the proxy, and before the proxy.
	h, c, p := strings.Index(string(b), `"headers"}`), strings.Index(string(b), "backbar-closed"), strings.Index(string(b), "app:8080")
	if h < 0 || !(h < c && c < p) {
		t.Fatalf("order %d %d %d", h, c, p)
	}
	n = 0
	v = closeHandlers(v, "app-1", &n, "b", nil)
	if len(ids(v)) != 2 {
		t.Fatalf("%v", ids(v))
	}
	v, removed := openHandlers(v, closedID("app"))
	if removed != 1 || !reflect.DeepEqual(ids(v), []string{"backbar-closed-app-1-1"}) {
		t.Fatalf("opening app left %v", ids(v))
	}
	v, _ = openHandlers(v, closedID("app-1"))
	if !reflect.DeepEqual(v, parsed(t, caddyConfig)) {
		b, _ := json.Marshal(v)
		t.Fatalf("not as it was: %s", b)
	}
}

const composeConfig = `{"name":"deploy","services":{"notes":{"image":"n@sha256:1","user":"10001","cap_drop":["ALL"],"read_only":true,"mem_limit":"64m",
 "security_opt":["no-new-privileges:true"],"environment":{"A":"1"},"ports":[{"published":"1"}],"networks":{"p":null},"depends_on":{"db":{}},"container_name":"x",
 "restart":"always","extra_hosts":["h:1"],"tmpfs":["/tmp"],"unknown_setting":"kept",
 "volumes":[{"type":"volume","source":"data","target":"/data","volume":{}},{"type":"volume","source":"ro","target":"/ro","read_only":true},{"type":"bind","source":"/etc/x","target":"/x","read_only":true}]},
 "db":{"image":"d"}},"volumes":{"data":{"name":"deploy_data"},"ro":{"name":"deploy_ro"}},"networks":{"p":{}}}`

func TestPrivateConfig(t *testing.T) {
	run := engine.PrivateRun{Service: "notes", Env: map[string]string{"BACKBAR_PRIVATE_CHECK": "1"}}
	read := func(p engine.PrivateRun) (map[string]any, map[string]any) {
		b, err := privateConfig([]byte(composeConfig), p)
		if err != nil {
			t.Fatal(err)
		}
		v := parsed(t, string(b)).(map[string]any)
		if strings.Contains(string(b), `"secrets"`) || strings.Contains(string(b), `"configs"`) {
			t.Fatalf("Compose refuses an empty value: %s", b)
		}
		if v["networks"] != nil || len(v["services"].(map[string]any)) != 1 {
			t.Fatalf("%s", b)
		}
		return v["services"].(map[string]any)["notes"].(map[string]any), v["volumes"].(map[string]any)
	}
	s, vols := read(run)
	for _, k := range []string{"ports", "networks", "depends_on", "container_name", "extra_hosts"} {
		if _, ok := s[k]; ok {
			t.Errorf("%s is still there", k)
		}
	}
	for k, want := range map[string]any{"network_mode": "none", "restart": "no", "pull_policy": "never", "user": "10001", "read_only": true, "mem_limit": "64m", "unknown_setting": "kept"} {
		if s[k] != want {
			t.Errorf("%s is %v, want %v", k, s[k], want)
		}
	}
	if s["cap_drop"] == nil || s["security_opt"] == nil || s["tmpfs"] == nil {
		t.Error("hardening was lost")
	}
	if e := s["environment"].(map[string]any); e["A"] != "1" || e["BACKBAR_PRIVATE_CHECK"] != "1" {
		t.Errorf("environment %v", e)
	}
	if d := vols["data"].(map[string]any); d["external"] != true || d["name"] != "deploy_data" {
		t.Errorf("volumes %v", vols)
	}

	run.Replace = map[string]string{"deploy_data": "/copy/data"}
	s, vols = read(run)
	m := s["volumes"].([]any)[0].(map[string]any)
	if m["type"] != "bind" || m["source"] != "/copy/data" || m["target"] != "/data" || m["volume"] != nil || vols["data"] != nil {
		t.Errorf("mount %v, volumes %v", m, vols)
	}
	// A copy must stand in for every volume the app can write to, or the
	// rehearsal would run on the live data.
	run.Replace = map[string]string{}
	if _, err := privateConfig([]byte(composeConfig), run); err == nil {
		t.Error("a live volume was mounted in a rehearsal")
	}
	run.Replace = map[string]string{"deploy_data": "/copy", "other": "/o"}
	if _, err := privateConfig([]byte(composeConfig), run); err == nil {
		t.Error("a copy that nothing mounts was accepted")
	}
}

// A copy's own health check runs often, with the app's command and timeout. It
// has no more of a network for that.
func TestACopyIsCheckedOften(t *testing.T) {
	for name, own := range map[string]string{
		"in the service": `"healthcheck":{"test":["CMD","ok"],"timeout":"7s","interval":"1m0s","start_period":"3m0s","retries":3},`,
		"in the image":   "",
	} {
		b, err := privateConfig([]byte(strings.Replace(composeConfig, `"image":`, own+`"image":`, 1)), engine.PrivateRun{Service: "notes", Health: true, Retries: 101})
		if err != nil {
			t.Fatal(err)
		}
		s := parsed(t, string(b)).(map[string]any)["services"].(map[string]any)["notes"].(map[string]any)
		h := s["healthcheck"].(map[string]any)
		if h["interval"] != "2s" || h["start_interval"] != "2s" || h["retries"] != 101.0 || s["network_mode"] != "none" {
			t.Fatalf("%s: %v on %v", name, h, s["network_mode"])
		}
		if own != "" && (h["timeout"] != "7s" || h["start_period"] != "3m0s" || len(h["test"].([]any)) != 2) || own == "" && len(h) != 3 {
			t.Fatalf("%s: %v", name, h)
		}
	}
}

func TestClosedNamesWhatWasClosed(t *testing.T) {
	c, _, _ := fakeAdmin(t)
	closed := func() string {
		got, err := c.Closed()
		if err != nil {
			t.Fatal(err)
		}
		return strings.Join(got, ",")
	}
	if got := closed(); got != "" {
		t.Fatalf("closed %q", got)
	}
	for _, s := range []string{"web", "auth"} {
		if err := c.Close(s); err != nil {
			t.Fatal(err)
		}
	}
	if got := closed(); got != "auth,web" {
		t.Fatalf("closed %q", got)
	}
	if err := c.Open("web"); err != nil {
		t.Fatal(err)
	}
	if got := closed(); got != "auth" {
		t.Fatalf("closed %q", got)
	}
}

func TestKeptOutputIsPlainText(t *testing.T) {
	if got := string(printable([]byte("a\x1b[2Jb\r\n\tc\x00\u202e\xffé\n"))); got != "a[2Jb\n\tcé\n" {
		t.Fatalf("%q", got)
	}
}

func TestMountinfo(t *testing.T) {
	got := parseMountinfo("22 1 0:21 / /proc rw - proc proc rw\n30 1 8:1 / /mnt/a\\040b rw - ext4 /dev/x rw\n\n")
	if !reflect.DeepEqual(got, []string{"/proc", "/mnt/a b"}) {
		t.Fatalf("%v", got)
	}
}

func TestPages(t *testing.T) {
	for name, p := range map[string]string{"paused": pausedPage, "stopped": stoppedPage(true), "stopped, no alert": stoppedPage(false)} {
		if !strings.HasPrefix(p, `<!doctype html><html lang="en-AU">`) || strings.Count(p, "<h1>") != 1 || strings.Count(p, "<title>") != 1 ||
			!strings.Contains(p, "width=device-width") || strings.Count(p, "<main>") != 1 {
			t.Errorf("%s: %s", name, p)
		}
	}
	if !strings.Contains(stoppedPage(true), "has been sent an alert") || strings.Contains(stoppedPage(false), "alert") {
		t.Error("the alert is claimed when none went out, or not claimed when one did")
	}
}
