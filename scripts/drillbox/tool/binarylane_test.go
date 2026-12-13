package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"testing"
)

// fakeBinaryLane is an in-memory stand-in for the parts of BinaryLane's v2
// API that the server commands use. Any DELETE fails the test.
type fakeBinaryLane struct {
	mu       sync.Mutex
	t        *testing.T
	token    string
	nextID   int64
	servers  map[int64]map[string]any
	userData map[int64]*string
	keys     map[int64]map[string]any
	rules    map[int64][]any
	posts    []string
	bodies   []map[string]any
}

func newFakeBL(t *testing.T) (*fakeBinaryLane, *httptest.Server) {
	f := &fakeBinaryLane{t: t, token: "bl-" + strings.Repeat("z", 60), nextID: 500,
		servers: map[int64]map[string]any{}, userData: map[int64]*string{}, keys: map[int64]map[string]any{}, rules: map[int64][]any{}}
	srv := httptest.NewServer(f)
	t.Cleanup(srv.Close)
	return f, srv
}

func (f *fakeBinaryLane) add(name string, ud *string) int64 {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.nextID++
	id := f.nextID
	f.servers[id] = map[string]any{"id": id, "name": name, "status": "active", "size_slug": "std-min",
		"region": map[string]any{"slug": "syd"},
		"networks": map[string]any{"v4": []any{map[string]any{"ip_address": "203.0.113.9", "type": "public"}},
			"v6": []any{map[string]any{"ip_address": "2001:db8::9", "type": "public"}}}}
	f.userData[id] = ud
	return id
}

func (f *fakeBinaryLane) reply(w http.ResponseWriter, v any) {
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(v)
}

func (f *fakeBinaryLane) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if r.Header.Get("Authorization") != "Bearer "+f.token {
		w.WriteHeader(401)
		return
	}
	if r.Method == http.MethodDelete {
		f.t.Errorf("a DELETE was sent: %s", r.URL.Path)
		w.WriteHeader(500)
		return
	}
	var body map[string]any
	if r.Method == http.MethodPost {
		_ = json.NewDecoder(r.Body).Decode(&body)
		f.posts = append(f.posts, r.URL.Path)
		f.bodies = append(f.bodies, body)
	}
	parts := strings.Split(strings.Trim(r.URL.Path, "/"), "/")
	switch {
	case r.URL.Path == "/servers" && r.Method == http.MethodGet:
		host := r.URL.Query().Get("hostname")
		var list []any
		for _, s := range f.servers {
			if host == "" || strings.EqualFold(s["name"].(string), host) {
				list = append(list, s)
			}
		}
		f.reply(w, map[string]any{"servers": list, "meta": map[string]any{"total": len(list)}, "links": map[string]any{"pages": map[string]any{}}})
	case r.URL.Path == "/servers" && r.Method == http.MethodPost:
		f.nextID++
		id := f.nextID
		ud := body["user_data"].(string)
		f.servers[id] = map[string]any{"id": id, "name": body["name"], "status": "new", "size_slug": body["size"],
			"region": map[string]any{"slug": body["region"]}, "networks": map[string]any{"v4": []any{}, "v6": []any{}}}
		f.userData[id] = &ud
		f.reply(w, map[string]any{"server": f.servers[id]})
	case len(parts) >= 2 && parts[0] == "servers":
		id, _ := strconv.ParseInt(parts[1], 10, 64)
		s, ok := f.servers[id]
		if !ok {
			w.WriteHeader(404)
			return
		}
		switch {
		case len(parts) == 2:
			if s["status"] == "new" { // the first read finds it booting; the next, active
				s["status"] = "active"
				s["networks"] = map[string]any{"v4": []any{map[string]any{"ip_address": "203.0.113.7", "type": "public"}},
					"v6": []any{map[string]any{"ip_address": "2001:db8::7", "type": "public"}}}
				f.reply(w, map[string]any{"server": map[string]any{"id": id, "name": s["name"], "status": "new"}})
				return
			}
			f.reply(w, map[string]any{"server": s})
		case parts[2] == "user_data":
			f.reply(w, map[string]any{"user_data": f.userData[id]})
		case parts[2] == "advanced_firewall_rules":
			f.reply(w, map[string]any{"firewall_rules": f.rules[id]})
		case parts[2] == "actions":
			f.rules[id] = body["firewall_rules"].([]any)
			f.reply(w, map[string]any{"action": map[string]any{"id": 9, "status": "completed", "type": "change_advanced_firewall_rules"}})
		}
	case r.URL.Path == "/account/keys" && r.Method == http.MethodGet:
		var list []any
		for _, k := range f.keys {
			list = append(list, k)
		}
		f.reply(w, map[string]any{"ssh_keys": list, "meta": map[string]any{"total": len(list)}})
	case r.URL.Path == "/account/keys" && r.Method == http.MethodPost:
		f.nextID++
		k := map[string]any{"id": f.nextID, "name": body["name"], "public_key": body["public_key"], "default": false}
		f.keys[f.nextID] = k
		f.reply(w, map[string]any{"ssh_key": k})
	default:
		w.WriteHeader(404)
	}
}

func (f *fakeBinaryLane) postsTo(path string) int {
	f.mu.Lock()
	defer f.mu.Unlock()
	n := 0
	for _, p := range f.posts {
		if p == path {
			n++
		}
	}
	return n
}

func blEnv(t *testing.T, f *fakeBinaryLane, srv *httptest.Server) string {
	t.Setenv("BINARYLANE_TOKEN", f.token)
	t.Setenv("BACKBAR_SERVER_API_ENDPOINT", srv.URL)
	t.Setenv("BACKBAR_SERVER_POLL_MS", "1")
	t.Setenv("BACKBAR_SERVER_PROVIDER", "")
	key := filepath.Join(t.TempDir(), "admin.pub")
	if err := os.WriteFile(key, []byte("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBackbarTestKey admin@club\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	return key
}

func runBL(t *testing.T, args ...string) (string, error) {
	t.Helper()
	var out, errOut bytes.Buffer
	err := run(context.Background(), append([]string{"server"}, args...), &out, &errOut)
	all := out.String() + errOut.String()
	if tok := os.Getenv("BINARYLANE_TOKEN"); tok != "" && strings.Contains(all, tok) {
		t.Fatalf("the token was printed")
	}
	return all, err
}

func TestServerCreateIsIdempotentAndLabelled(t *testing.T) {
	f, srv := newFakeBL(t)
	key := blEnv(t, f, srv)
	out, err := runBL(t, "create", "--alias", "club-vps", "--ssh-key", key, "--json")
	if err != nil {
		t.Fatalf("create: %v\n%s", err, out)
	}
	if f.postsTo("/servers") != 1 || f.postsTo("/account/keys") != 1 {
		t.Fatalf("posts = %v", f.posts)
	}
	body := f.bodies[1]
	if body["ipv6"] != true || body["image"] != "ubuntu-24.04" || len(body["password"].(string)) < 24 {
		t.Fatalf("create body = %v", body)
	}
	if strings.Contains(out, body["password"].(string)) {
		t.Fatal("the root password was printed")
	}
	if !strings.Contains(body["user_data"].(string), "# backbar-labels: backbar-alias=club-vps,backbar-server=1\n") {
		t.Fatalf("user data = %q", body["user_data"])
	}
	if !strings.Contains(out, `"ipv4": "203.0.113.7"`) || f.postsTo("/servers/501/actions")+f.postsTo("/servers/502/actions") != 1 {
		t.Fatalf("out = %s posts = %v", out, f.posts)
	}
	// A second run creates nothing and leaves the firewall alone.
	before := len(f.posts)
	if out, err := runBL(t, "create", "--alias", "club-vps", "--ssh-key", key); err != nil {
		t.Fatalf("second create: %v\n%s", err, out)
	}
	if len(f.posts) != before {
		t.Fatalf("second run posted %v", f.posts[before:])
	}
}

func TestServerRefusesUnlabelledServerUnlessAdopted(t *testing.T) {
	f, srv := newFakeBL(t)
	key := blEnv(t, f, srv)
	id := f.add("club-vps", nil)
	if _, err := runBL(t, "create", "--alias", "club-vps", "--ssh-key", key); err == nil || !strings.Contains(err.Error(), "--adopt") {
		t.Fatalf("want a refusal naming --adopt, got %v", err)
	}
	if len(f.posts) != 0 {
		t.Fatalf("posts after refusal: %v", f.posts)
	}
	out, err := runBL(t, "create", "--alias", "club-vps", "--ssh-key", key, "--adopt", "--json")
	if err != nil || !strings.Contains(out, `"adopted": true`) || !strings.Contains(out, fmt.Sprint(id)) {
		t.Fatalf("adopt: %v\n%s", err, out)
	}
	if f.postsTo("/servers") != 0 {
		t.Fatal("adopt created a server")
	}
}

func TestServerListOnlyLabelled(t *testing.T) {
	f, srv := newFakeBL(t)
	blEnv(t, f, srv)
	mine := "#cloud-config\n# backbar-labels: backbar-alias=a,backbar-server=1\n"
	drill := "#cloud-config\n# backbar-labels: backbar-drill=1,backbar-run=x\n"
	f.add("a", &mine)
	f.add("b", nil)
	f.add("c", &drill)
	out, err := runBL(t, "list", "--json")
	if err != nil {
		t.Fatal(err)
	}
	var rows []serverJSON
	if err := json.Unmarshal([]byte(out), &rows); err != nil || len(rows) != 1 || rows[0].Alias != "a" {
		t.Fatalf("list = %s (%v)", out, err)
	}
}

func TestServerRefusals(t *testing.T) {
	f, srv := newFakeBL(t)
	key := blEnv(t, f, srv)
	cases := map[string]func() ([]string, func()){
		"bad region": func() ([]string, func()) {
			return []string{"create", "--alias", "a", "--ssh-key", key, "--region", "sin"}, func() {}
		},
		"bad size": func() ([]string, func()) {
			return []string{"create", "--alias", "a", "--ssh-key", key, "--size", "hdd-500gb"}, func() {}
		},
		"positional token": func() ([]string, func()) { return []string{"list", f.token}, func() {} },
		"hetzner": func() ([]string, func()) {
			t.Setenv("BACKBAR_SERVER_PROVIDER", "hetzner")
			return []string{"list"}, func() { t.Setenv("BACKBAR_SERVER_PROVIDER", "") }
		},
		"remote endpoint": func() ([]string, func()) {
			t.Setenv("BACKBAR_SERVER_API_ENDPOINT", "https://example.com/v2")
			return []string{"list"}, func() { t.Setenv("BACKBAR_SERVER_API_ENDPOINT", srv.URL) }
		},
		"empty token": func() ([]string, func()) {
			t.Setenv("BINARYLANE_TOKEN", "")
			return []string{"list"}, func() { t.Setenv("BINARYLANE_TOKEN", f.token) }
		},
		"private key": func() ([]string, func()) {
			return []string{"create", "--alias", "a", "--ssh-key", strings.TrimSuffix(key, ".pub")}, func() {}
		},
	}
	for name, c := range cases {
		args, undo := c()
		var out, errOut bytes.Buffer
		err := run(context.Background(), append([]string{"server"}, args...), &out, &errOut)
		undo()
		if err == nil {
			t.Errorf("%s: no refusal", name)
		}
		if strings.Contains(out.String()+errOut.String()+fmt.Sprint(err), f.token) {
			t.Errorf("%s: the token was printed", name)
		}
	}
	if len(f.posts) != 0 {
		t.Fatalf("refusals posted %v", f.posts)
	}
}

func TestBinaryLaneDeleteServerOnlyDrill(t *testing.T) {
	f, srv := newFakeBL(t)
	blEnv(t, f, srv)
	prod := "#cloud-config\n# backbar-labels: backbar-alias=a,backbar-server=1\n"
	id := f.add("a", &prod)
	other := f.add("someone-else", nil)
	p, err := newBinaryLane(srv.URL, f.token, 0)
	if err != nil {
		t.Fatal(err)
	}
	for _, sid := range []int64{id, other} {
		if err := p.DeleteServer(context.Background(), strconv.FormatInt(sid, 10)); err == nil {
			t.Errorf("server %d: delete was not refused", sid)
		}
	}
}

func TestErrorsNeverEchoTheToken(t *testing.T) {
	tok := "bl-" + strings.Repeat("q", 60)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(500)
		fmt.Fprintf(w, `{"title":"boom %s","detail":"%s"}`, r.Header.Get("Authorization"), r.Header.Get("Authorization"))
	}))
	t.Cleanup(srv.Close)
	t.Setenv("BINARYLANE_TOKEN", tok)
	t.Setenv("BACKBAR_SERVER_API_ENDPOINT", srv.URL)
	var out, errOut bytes.Buffer
	err := run(context.Background(), []string{"server", "list"}, &out, &errOut)
	if err == nil || strings.Contains(err.Error()+out.String()+errOut.String(), tok) {
		t.Fatalf("err = %v", err)
	}
}
