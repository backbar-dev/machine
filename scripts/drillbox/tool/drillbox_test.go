package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"
)

// fakeHetzner is an in-memory stand-in for the parts of the Hetzner Cloud
// API that drillbox uses. ignoreSelector makes it return every resource
// whatever label_selector says, as a broken API or proxy might.
type fakeHetzner struct {
	mu             sync.Mutex
	t              *testing.T
	token          string
	nextID         int64
	servers        map[int64]map[string]any
	keys           map[int64]map[string]any
	deleted        []string
	ignoreSelector bool
	pageSize       int
	failCreate     bool
	requests       []string
	// unavailable lists "type@location" pairs Hetzner does not offer now,
	// and deprecated the types it has deprecated everywhere.
	unavailable map[string]bool
	deprecated  map[string]bool
	userData    map[int64]string
	// clock, when set, is the creation time the fake gives new servers.
	clock time.Time
}

func newFake(t *testing.T) (*fakeHetzner, *httptest.Server) {
	f := &fakeHetzner{t: t, token: strings.Repeat("a", 64), nextID: 100,
		servers: map[int64]map[string]any{}, keys: map[int64]map[string]any{}, pageSize: 50,
		unavailable: map[string]bool{}, deprecated: map[string]bool{}, userData: map[int64]string{}}
	srv := httptest.NewServer(f)
	t.Cleanup(srv.Close)
	return f, srv
}

func labelsOf(r map[string]any) map[string]string {
	m, _ := r["labels"].(map[string]string)
	return m
}

func matches(sel string, labels map[string]string) bool {
	if sel == "" {
		return true
	}
	for _, term := range strings.Split(sel, ",") {
		k, v, _ := strings.Cut(term, "=")
		if labels[k] != v {
			return false
		}
	}
	return true
}

func (f *fakeHetzner) addServer(labels map[string]string) int64 {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.nextID++
	id := f.nextID
	f.servers[id] = map[string]any{"id": id, "name": fmt.Sprintf("srv-%d", id), "status": "running",
		"created": time.Now().UTC().Format(time.RFC3339), "labels": labels,
		"public_net":  map[string]any{"ipv4": map[string]any{"ip": "203.0.113.7"}, "ipv6": map[string]any{"ip": "2001:db8::/64"}},
		"server_type": map[string]any{"name": "cpx11"}, "datacenter": map[string]any{"location": map[string]any{"name": "nbg1"}}}
	return id
}

func (f *fakeHetzner) addKey(labels map[string]string, created time.Time) int64 {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.nextID++
	id := f.nextID
	f.keys[id] = map[string]any{"id": id, "name": fmt.Sprintf("key-%d", id), "labels": labels, "created": created.UTC().Format(time.RFC3339)}
	return id
}

func writeErr(w http.ResponseWriter, status int, code string) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	fmt.Fprintf(w, `{"error":{"code":%q,"message":"%s"}}`, code, code)
}

func (f *fakeHetzner) list(w http.ResponseWriter, r *http.Request, coll map[int64]map[string]any, field string) {
	sel := r.URL.Query().Get("label_selector")
	page, _ := strconv.Atoi(r.URL.Query().Get("page"))
	if page < 1 {
		page = 1
	}
	var ids []int64
	for id, res := range coll {
		if f.ignoreSelector || matches(sel, labelsOf(res)) {
			ids = append(ids, id)
		}
	}
	// Stable order, for paging.
	for i := range ids {
		for j := i + 1; j < len(ids); j++ {
			if ids[j] < ids[i] {
				ids[i], ids[j] = ids[j], ids[i]
			}
		}
	}
	start, end := (page-1)*f.pageSize, page*f.pageSize
	if start > len(ids) {
		start = len(ids)
	}
	if end > len(ids) {
		end = len(ids)
	}
	items := []map[string]any{}
	for _, id := range ids[start:end] {
		items = append(items, coll[id])
	}
	var next any
	if end < len(ids) {
		next = page + 1
	}
	json.NewEncoder(w).Encode(map[string]any{field: items, "meta": map[string]any{"pagination": map[string]any{"page": page, "next_page": next}}})
}

func (f *fakeHetzner) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.requests = append(f.requests, r.Method+" "+r.URL.Path)
	if r.Header.Get("Authorization") != "Bearer "+f.token {
		writeErr(w, 401, "unauthorized")
		return
	}
	parts := strings.Split(strings.Trim(r.URL.Path, "/"), "/")
	if len(parts) < 1 {
		writeErr(w, 404, "not_found")
		return
	}
	var coll map[int64]map[string]any
	field := ""
	if parts[0] == "server_types" && r.Method == http.MethodGet {
		name := r.URL.Query().Get("name")
		var locs []map[string]any
		for _, l := range []string{"nbg1", "fsn1", "hel1", "ash", "hil"} {
			locs = append(locs, map[string]any{"name": l, "available": !f.unavailable[name+"@"+l], "deprecation": nil})
		}
		t := map[string]any{"name": name, "locations": locs, "deprecation": nil}
		if f.deprecated[name] {
			t["deprecation"] = map[string]any{"unavailable_after": "2026-01-01T00:00:00Z"}
		}
		json.NewEncoder(w).Encode(map[string]any{"server_types": []any{t}})
		return
	}
	switch parts[0] {
	case "servers":
		coll, field = f.servers, "servers"
	case "ssh_keys":
		coll, field = f.keys, "ssh_keys"
	default:
		writeErr(w, 404, "not_found")
		return
	}
	switch {
	case r.Method == http.MethodGet && len(parts) == 1:
		f.list(w, r, coll, field)
	case r.Method == http.MethodGet && len(parts) == 2:
		id, _ := strconv.ParseInt(parts[1], 10, 64)
		res, ok := coll[id]
		if !ok {
			writeErr(w, 404, "not_found")
			return
		}
		json.NewEncoder(w).Encode(map[string]any{strings.TrimSuffix(field, "s"): res})
	case r.Method == http.MethodDelete && len(parts) == 2:
		id, _ := strconv.ParseInt(parts[1], 10, 64)
		if _, ok := coll[id]; !ok {
			writeErr(w, 404, "not_found")
			return
		}
		delete(coll, id)
		f.deleted = append(f.deleted, fmt.Sprintf("%s/%d", parts[0], id))
		if parts[0] == "servers" {
			json.NewEncoder(w).Encode(map[string]any{"action": map[string]any{"id": 1, "status": "running"}})
		} else {
			w.WriteHeader(204)
		}
	case r.Method == http.MethodPost && len(parts) == 1:
		var body map[string]any
		json.NewDecoder(r.Body).Decode(&body)
		labels := map[string]string{}
		if l, ok := body["labels"].(map[string]any); ok {
			for k, v := range l {
				labels[k] = v.(string)
			}
		}
		f.nextID++
		id := f.nextID
		if parts[0] == "ssh_keys" {
			for _, k := range f.keys {
				if k["name"] == body["name"] {
					writeErr(w, 409, "uniqueness_error")
					return
				}
			}
			f.keys[id] = map[string]any{"id": id, "name": body["name"], "labels": labels, "created": time.Now().UTC().Format(time.RFC3339)}
			w.WriteHeader(201)
			json.NewEncoder(w).Encode(map[string]any{"ssh_key": f.keys[id]})
			return
		}
		if f.failCreate {
			writeErr(w, 422, "resource_unavailable")
			return
		}
		keys, _ := body["ssh_keys"].([]any)
		for _, k := range keys {
			if _, ok := f.keys[int64(k.(float64))]; !ok {
				writeErr(w, 422, "invalid_input")
				return
			}
		}
		f.userData[id], _ = body["user_data"].(string)
		created := time.Now().UTC()
		if !f.clock.IsZero() {
			created = f.clock
		}
		f.servers[id] = map[string]any{"id": id, "name": body["name"], "status": "initializing",
			"created": created.Format(time.RFC3339), "labels": labels,
			"public_net":  map[string]any{"ipv4": map[string]any{"ip": "198.51.100.9"}, "ipv6": map[string]any{"ip": "2001:db8:1::/64"}},
			"server_type": map[string]any{"name": body["server_type"]}, "datacenter": map[string]any{"location": map[string]any{"name": body["location"]}}}
		w.WriteHeader(201)
		json.NewEncoder(w).Encode(map[string]any{"server": f.servers[id]})
		// The next read finds it running, as Hetzner's would within a minute.
		f.servers[id]["status"] = "running"
	default:
		writeErr(w, 405, "method_not_allowed")
	}
}

func (f *fakeHetzner) has(kind string, id int64) bool {
	f.mu.Lock()
	defer f.mu.Unlock()
	if kind == "server" {
		_, ok := f.servers[id]
		return ok
	}
	_, ok := f.keys[id]
	return ok
}

func testApp(t *testing.T, f *fakeHetzner, url string, now time.Time) (*app, *bytes.Buffer) {
	t.Helper()
	c, err := newHetzner(url, f.token)
	if err != nil {
		t.Fatal(err)
	}
	out := &bytes.Buffer{}
	return &app{api: c, stateDir: filepath.Join(t.TempDir(), "state"), now: func() time.Time { return now },
		out: out, errOut: &bytes.Buffer{},
		keygen: func(path, comment string) error {
			if err := os.WriteFile(path, []byte("private"), 0o600); err != nil {
				return err
			}
			return os.WriteFile(path+".pub", []byte("ssh-ed25519 AAAAtest "+comment+"\n"), 0o644)
		},
		waitSSH: func(context.Context, string, string, time.Duration) error { return nil },
		poll:    time.Millisecond, maxWait: 5 * time.Second,
		budgetUSD: 10, prices: stubPrices}, out
}

func drillLabels(run string, expires time.Time) map[string]string {
	return map[string]string{labelDrill: "1", labelRun: run, labelExpires: strconv.FormatInt(expires.Unix(), 10)}
}

// The key safety test: whatever the API returns, reap deletes nothing that
// lacks backbar-drill=1, including production-looking servers, servers whose
// drill label has another value, and expired-looking servers of other tools.
func TestReapNeverTouchesUnlabelledServers(t *testing.T) {
	for _, ignore := range []bool{false, true} {
		t.Run(fmt.Sprintf("api_ignores_selector=%v", ignore), func(t *testing.T) {
			f, srv := newFake(t)
			f.ignoreSelector = ignore
			now := time.Now()
			prod := f.addServer(map[string]string{"role": "production"})
			bare := f.addServer(nil)
			other := f.addServer(map[string]string{labelDrill: "0", labelExpires: "1"})
			lookalike := f.addServer(map[string]string{"backbar-drill-old": "1", labelExpires: "1"})
			prodKey := f.addKey(map[string]string{"role": "admin"}, now.Add(-48*time.Hour))
			bareKey := f.addKey(nil, now.Add(-48*time.Hour))
			expired := f.addServer(drillLabels("old", now.Add(-time.Minute)))
			a, _ := testApp(t, f, srv.URL, now)
			if err := a.reap(context.Background(), false); err != nil {
				t.Fatal(err)
			}
			for _, id := range []int64{prod, bare, other, lookalike} {
				if !f.has("server", id) {
					t.Errorf("reap deleted the unlabelled server %d", id)
				}
			}
			for _, id := range []int64{prodKey, bareKey} {
				if !f.has("key", id) {
					t.Errorf("reap deleted the unlabelled SSH key %d", id)
				}
			}
			if f.has("server", expired) {
				t.Errorf("reap kept the expired drill server")
			}
			for _, d := range f.deleted {
				if d != fmt.Sprintf("servers/%d", expired) {
					t.Errorf("reap deleted %s, which is not the expired drill server", d)
				}
			}
		})
	}
}

func TestReapExpiryRules(t *testing.T) {
	f, srv := newFake(t)
	now := time.Now()
	live := f.addServer(drillLabels("live", now.Add(time.Hour)))
	past := f.addServer(drillLabels("past", now.Add(-time.Second)))
	exact := f.addServer(drillLabels("exact", now))
	noExp := f.addServer(map[string]string{labelDrill: "1", labelRun: "noexp"})
	badExp := f.addServer(map[string]string{labelDrill: "1", labelRun: "bad", labelExpires: "soon"})
	liveKey := f.addKey(drillLabels("live", now.Add(time.Hour)), now.Add(-time.Hour))
	pastKey := f.addKey(drillLabels("past", now.Add(-time.Second)), now.Add(-time.Hour))
	orphan := f.addKey(drillLabels("gone", now.Add(time.Hour)), now.Add(-time.Hour))
	fresh := f.addKey(drillLabels("starting", now.Add(time.Hour)), now.Add(-time.Minute))
	noExpKey := f.addKey(map[string]string{labelDrill: "1", labelRun: "x"}, now)
	a, out := testApp(t, f, srv.URL, now)
	if err := a.reap(context.Background(), false); err != nil {
		t.Fatal(err)
	}
	want := map[string]map[int64]bool{
		"server": {live: true, past: false, exact: false, noExp: false, badExp: false},
		"key":    {liveKey: true, pastKey: false, orphan: false, fresh: true, noExpKey: false},
	}
	for kind, ids := range want {
		for id, keep := range ids {
			if f.has(kind, id) != keep {
				t.Errorf("%s %d: kept=%v, want %v", kind, id, f.has(kind, id), keep)
			}
		}
	}
	var res reapResult
	if err := json.Unmarshal(out.Bytes(), &res); err != nil {
		t.Fatalf("reap's output is not JSON: %v", err)
	}
	if len(res.Reaped) != 7 {
		t.Errorf("reap reported %d deletions, want 7: %+v", len(res.Reaped), res.Reaped)
	}
}

func TestReapDryRunDeletesNothing(t *testing.T) {
	f, srv := newFake(t)
	now := time.Now()
	f.addServer(drillLabels("past", now.Add(-time.Hour)))
	f.addKey(drillLabels("past", now.Add(-time.Hour)), now.Add(-2*time.Hour))
	a, _ := testApp(t, f, srv.URL, now)
	if err := a.reap(context.Background(), true); err != nil {
		t.Fatal(err)
	}
	if len(f.deleted) != 0 {
		t.Errorf("a dry run deleted %v", f.deleted)
	}
}

func TestReapPages(t *testing.T) {
	f, srv := newFake(t)
	f.pageSize = 2
	now := time.Now()
	var ids []int64
	for i := 0; i < 5; i++ {
		ids = append(ids, f.addServer(drillLabels(fmt.Sprintf("r%d", i), now.Add(-time.Hour))))
	}
	a, _ := testApp(t, f, srv.URL, now)
	if err := a.reap(context.Background(), false); err != nil {
		t.Fatal(err)
	}
	for _, id := range ids {
		if f.has("server", id) {
			t.Errorf("the server %d on a later page was not reaped", id)
		}
	}
}

func TestUpCreatesLabelledServerAndKey(t *testing.T) {
	f, srv := newFake(t)
	now := time.Now()
	a, out := testApp(t, f, srv.URL, now)
	err := a.up(context.Background(), upOptions{name: "rebuild-1", serverType: "cpx11", location: "hel1", ttl: 3 * time.Hour, maxServers: 3, wait: true})
	if err != nil {
		t.Fatal(err)
	}
	var b box
	if err := json.Unmarshal(out.Bytes(), &b); err != nil {
		t.Fatalf("up's output is not JSON: %v\n%s", err, out)
	}
	if b.IPv4 != "198.51.100.9" || b.SSHUser != "root" || b.SSHPort != 22 || b.Expires != now.Add(3*time.Hour).Unix() {
		t.Errorf("unexpected box: %+v", b)
	}
	if len(f.servers) != 1 || len(f.keys) != 1 {
		t.Fatalf("want one server and one key, have %d and %d", len(f.servers), len(f.keys))
	}
	for _, res := range []map[int64]map[string]any{f.servers, f.keys} {
		for _, r := range res {
			l := labelsOf(r)
			if l[labelDrill] != "1" || l[labelRun] != "rebuild-1" || l[labelExpires] != strconv.FormatInt(b.Expires, 10) {
				t.Errorf("resource %v lacks the drill labels: %v", r["id"], l)
			}
		}
	}
	cfg, err := os.ReadFile(b.SSHConfig)
	if err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{"Host drill-rebuild-1", "HostName 198.51.100.9", "IdentitiesOnly yes", "HostKeyAlias drill-rebuild-1"} {
		if !strings.Contains(string(cfg), want) {
			t.Errorf("ssh_config lacks %q", want)
		}
	}
	info, err := os.Stat(filepath.Dir(b.KeyPath))
	if err != nil || info.Mode().Perm() != 0o700 {
		t.Errorf("the run directory is not 0700: %v %v", info.Mode(), err)
	}
}

func TestUpLimits(t *testing.T) {
	f, srv := newFake(t)
	now := time.Now()
	a, _ := testApp(t, f, srv.URL, now)
	ok := upOptions{name: "a", serverType: "cpx11", location: "nbg1", ttl: time.Hour, maxServers: 3}
	cases := map[string]func(o *upOptions){
		"large type":    func(o *upOptions) { o.serverType = "ccx63" },
		"unknown place": func(o *upOptions) { o.location = "sin" },
		"long ttl":      func(o *upOptions) { o.ttl = 13 * time.Hour },
		"short ttl":     func(o *upOptions) { o.ttl = time.Minute },
		"bad name":      func(o *upOptions) { o.name = "Prod;rm" },
		"max above 5":   func(o *upOptions) { o.maxServers = 6 },
		"max of 0":      func(o *upOptions) { o.maxServers = 0 },
	}
	for name, change := range cases {
		o := ok
		change(&o)
		if err := a.up(context.Background(), o); err == nil {
			t.Errorf("%s: up did not refuse", name)
		}
	}
	if len(f.requests) != 0 {
		t.Errorf("refused options still called the API: %v", f.requests)
	}

	// Three drill servers exist: a fourth is refused, and unlabelled
	// servers do not count towards the limit.
	for i := 0; i < 3; i++ {
		f.addServer(drillLabels(fmt.Sprintf("x%d", i), now.Add(time.Hour)))
	}
	f.addServer(map[string]string{"role": "production"})
	if err := a.up(context.Background(), ok); err == nil || !strings.Contains(err.Error(), "limit is 3") {
		t.Errorf("a fourth drill server was not refused: %v", err)
	}
	if len(f.keys) != 0 {
		t.Errorf("a refused up uploaded a key")
	}
	o := ok
	o.maxServers = 4
	if err := a.up(context.Background(), o); err != nil {
		t.Errorf("--max-servers 4 refused a fourth: %v", err)
	}
	// The same run name twice is refused.
	o.maxServers = 5
	if err := a.up(context.Background(), o); err == nil || !strings.Contains(err.Error(), "already exists") {
		t.Errorf("a second up of the same run was not refused: %v", err)
	}
}

func TestUpCleansUpWhenCreateFails(t *testing.T) {
	f, srv := newFake(t)
	f.failCreate = true
	a, _ := testApp(t, f, srv.URL, time.Now())
	err := a.up(context.Background(), upOptions{name: "fails", serverType: "cpx11", location: "nbg1", ttl: time.Hour, maxServers: 3})
	if err == nil {
		t.Fatal("up succeeded although the server was not created")
	}
	if len(f.keys) != 0 {
		t.Errorf("the run's key was left at Hetzner")
	}
	if _, err := os.Stat(a.runDir("fails")); !os.IsNotExist(err) {
		t.Errorf("the run's directory was left behind")
	}
}

func TestDownIsIdempotentAndScoped(t *testing.T) {
	f, srv := newFake(t)
	now := time.Now()
	a, _ := testApp(t, f, srv.URL, now)
	if err := a.up(context.Background(), upOptions{name: "r1", serverType: "cpx11", location: "nbg1", ttl: time.Hour, maxServers: 3}); err != nil {
		t.Fatal(err)
	}
	other := f.addServer(drillLabels("r2", now.Add(time.Hour)))
	otherKey := f.addKey(drillLabels("r2", now.Add(time.Hour)), now)
	// An unlabelled server that carries the same run label is not ours.
	impostor := f.addServer(map[string]string{labelRun: "r1"})
	for i := 0; i < 3; i++ {
		if err := a.down(context.Background(), "r1"); err != nil {
			t.Fatalf("down #%d: %v", i+1, err)
		}
	}
	if !f.has("server", other) || !f.has("key", otherKey) {
		t.Errorf("down of r1 deleted r2's resources")
	}
	if !f.has("server", impostor) {
		t.Errorf("down deleted a server without the drill label")
	}
	for _, r := range f.servers {
		if labelsOf(r)[labelRun] == "r1" && isDrill(labelsOf(r)) {
			t.Errorf("r1's server is still there")
		}
	}
	for _, r := range f.keys {
		if labelsOf(r)[labelRun] == "r1" {
			t.Errorf("r1's key is still there")
		}
	}
	if _, err := os.Stat(a.runDir("r1")); !os.IsNotExist(err) {
		t.Errorf("r1's local directory is still there")
	}
}

func TestDownTreatsVanishedResourcesAsDeleted(t *testing.T) {
	f, srv := newFake(t)
	c, _ := newClient(srv.URL, f.token)
	if err := c.deleteServer(context.Background(), 999); err != nil {
		t.Errorf("deleting a server that is gone: %v", err)
	}
	if err := c.deleteSSHKey(context.Background(), 999); err != nil {
		t.Errorf("deleting a key that is gone: %v", err)
	}
}

func TestParseTTL(t *testing.T) {
	good := map[string]time.Duration{"3h": 3 * time.Hour, "90m": 90 * time.Minute, "12h": 12 * time.Hour, "10m": 10 * time.Minute, " 2h30m ": 150 * time.Minute}
	for in, want := range good {
		got, err := parseTTL(in, maxTTL)
		if err != nil || got != want {
			t.Errorf("parseTTL(%q) = %v, %v; want %v", in, got, err, want)
		}
	}
	for _, in := range []string{"", "3", "1d", "12h1s", "13h", "9m", "-1h", "0", "forever"} {
		if _, err := parseTTL(in, maxTTL); err == nil {
			t.Errorf("parseTTL(%q) accepted", in)
		}
	}
}

func TestEndpointIsHetznerOrLoopback(t *testing.T) {
	for _, ok := range []string{"", hetznerAPI, "http://127.0.0.1:9999", "http://localhost:1/v1", "http://[::1]:80"} {
		if _, err := checkEndpoint(ok); err != nil {
			t.Errorf("checkEndpoint(%q) refused: %v", ok, err)
		}
	}
	for _, bad := range []string{"https://api.hetzner.cloud.evil.example/v1", "http://10.0.0.1", "https://example.com", "file:///etc/passwd", "http://127.0.0.1.example.com"} {
		if _, err := checkEndpoint(bad); err == nil {
			t.Errorf("checkEndpoint(%q) accepted", bad)
		}
	}
}

func TestTokenSources(t *testing.T) {
	tok := strings.Repeat("Z", 64)
	dir := t.TempDir()
	t.Setenv("XDG_CONFIG_HOME", dir)
	t.Setenv("HCLOUD_TOKEN", "")
	t.Setenv("DRILLBOX_TOKEN_FILE", "")
	t.Setenv("DRILLBOX_TOKEN_SOPS", "")
	if _, err := loadToken(); err == nil || !strings.Contains(err.Error(), "store-token") {
		t.Errorf("no token: %v", err)
	}
	p := filepath.Join(dir, "backbar", "hcloud-token")
	os.MkdirAll(filepath.Dir(p), 0o700)
	os.WriteFile(p, []byte(tok+"\n"), 0o644)
	if _, err := loadToken(); err == nil || !strings.Contains(err.Error(), "0600") {
		t.Errorf("a world-readable token file was accepted: %v", err)
	}
	os.Chmod(p, 0o600)
	if got, err := loadToken(); err != nil || got != tok {
		t.Errorf("the 0600 file was not read: %v", err)
	}
	t.Setenv("HCLOUD_TOKEN", "short")
	if _, err := loadToken(); err == nil || strings.Contains(err.Error(), "short") {
		t.Errorf("a malformed HCLOUD_TOKEN was accepted, or echoed: %v", err)
	}
	t.Setenv("HCLOUD_TOKEN", strings.Repeat("Y", 64))
	if got, _ := loadToken(); got != strings.Repeat("Y", 64) {
		t.Errorf("HCLOUD_TOKEN did not come first")
	}
}

func TestStoreTokenChecksBeforeSaving(t *testing.T) {
	f, srv := newFake(t)
	dir := t.TempDir()
	path := filepath.Join(dir, "sub", "hcloud-token")
	logs := &bytes.Buffer{}
	logf := func(format string, a ...any) { fmt.Fprintf(logs, format+"\n", a...) }
	wrong := func(string) (string, error) { return strings.Repeat("b", 64), nil }
	if err := storeToken(context.Background(), srv.URL, storeOptions{path: path}, wrong, logf); err == nil {
		t.Fatal("a refused token was saved")
	}
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Errorf("a refused token left a file")
	}
	right := func(string) (string, error) { return f.token, nil }
	if err := storeToken(context.Background(), srv.URL, storeOptions{path: path}, right, logf); err != nil {
		t.Fatal(err)
	}
	info, err := os.Stat(path)
	if err != nil || info.Mode().Perm() != 0o600 {
		t.Fatalf("the token file is not 0600: %v %v", info, err)
	}
	if d, _ := os.Stat(filepath.Dir(path)); d.Mode().Perm() != 0o700 {
		t.Errorf("the token's directory is not 0700")
	}
	if strings.Contains(logs.String(), f.token) {
		t.Errorf("store-token printed the token")
	}
	// The check is read-only: one GET of the server list, nothing else.
	for _, r := range f.requests {
		if r != "GET /servers" {
			t.Errorf("store-token made the request %q", r)
		}
	}
}

func TestRunRefusesTokenAsArgument(t *testing.T) {
	err := run(context.Background(), []string{"list", strings.Repeat("a", 64)}, &bytes.Buffer{}, &bytes.Buffer{})
	if err == nil || !strings.Contains(err.Error(), "never an argument") {
		t.Errorf("a positional argument was accepted: %v", err)
	}
	if err := run(context.Background(), []string{"up", "--token", "x"}, &bytes.Buffer{}, &bytes.Buffer{}); err == nil {
		t.Errorf("--token was accepted")
	}
}

// The whole command, as a person runs it, against the mock: up, list, reap
// and down twice, with the token in HCLOUD_TOKEN and the run's real
// ssh-keygen key.
func TestCommandEndToEnd(t *testing.T) {
	if _, err := exec.LookPath("ssh-keygen"); err != nil {
		t.Skip("needs ssh-keygen")
	}
	f, srv := newFake(t)
	t.Setenv("HCLOUD_TOKEN", f.token)
	t.Setenv("DRILLBOX_API_ENDPOINT", srv.URL)
	state := t.TempDir()
	t.Setenv("DRILLBOX_STATE_DIR", state)
	cmd := func(args ...string) (string, string, error) {
		out, errOut := &bytes.Buffer{}, &bytes.Buffer{}
		err := run(context.Background(), args, out, errOut)
		if strings.Contains(out.String()+errOut.String(), f.token) {
			t.Errorf("drillbox %v printed the token", args)
		}
		return out.String(), errOut.String(), err
	}
	out, _, err := cmd("up", "--name", "e2e", "--location", "hel1", "--ttl", "90m", "--no-wait")
	if err != nil {
		t.Fatalf("up: %v", err)
	}
	var b box
	if err := json.Unmarshal([]byte(out), &b); err != nil {
		t.Fatalf("up printed no box.json: %v", err)
	}
	pub, err := os.ReadFile(b.KeyPath + ".pub")
	if err != nil || !strings.HasPrefix(string(pub), "ssh-ed25519 ") {
		t.Errorf("up did not make an ed25519 key: %v", err)
	}
	if info, err := os.Stat(b.KeyPath); err != nil || info.Mode().Perm() != 0o600 {
		t.Errorf("the run's private key is not 0600")
	}
	if out, _, err = cmd("list", "--json"); err != nil || !strings.Contains(out, `"run": "e2e"`) {
		t.Errorf("list: %v\n%s", err, out)
	}
	if _, _, err = cmd("reap", "--dry-run"); err != nil || len(f.deleted) != 0 {
		t.Errorf("reap --dry-run before the TTL: %v, deleted %v", err, f.deleted)
	}
	for i := 0; i < 2; i++ {
		if _, _, err = cmd("down", "--name", "e2e"); err != nil {
			t.Errorf("down #%d: %v", i+1, err)
		}
	}
	if len(f.servers) != 0 || len(f.keys) != 0 {
		t.Errorf("down left %d servers and %d keys", len(f.servers), len(f.keys))
	}
	if _, err := os.Stat(filepath.Join(state, "e2e")); !os.IsNotExist(err) {
		t.Errorf("down left the run's directory")
	}
	if _, _, err = cmd("up", "--name", "e2e", "--ttl", "24h"); err == nil {
		t.Errorf("up accepted a 24h TTL")
	}
	if _, _, err = cmd("up", "--name", "e2e", "--type", "ccx63"); err == nil {
		t.Errorf("up accepted a large server type")
	}
	t.Setenv("DRILLBOX_API_ENDPOINT", "https://api.example.com/v1")
	if _, _, err = cmd("list"); err == nil || !strings.Contains(err.Error(), "DRILLBOX_API_ENDPOINT") {
		t.Errorf("a foreign endpoint was accepted: %v", err)
	}
}

func TestUpRefusesWhatHetznerDoesNotOffer(t *testing.T) {
	f, srv := newFake(t)
	f.unavailable["cpx12@nbg1"] = true
	f.deprecated["cpx11"] = true
	a, _ := testApp(t, f, srv.URL, time.Now())
	o := upOptions{name: "v", serverType: "cpx12", location: "nbg1", ttl: time.Hour, maxServers: 3}
	if err := a.up(context.Background(), o); err == nil || !strings.Contains(err.Error(), "does not offer cpx12 in nbg1") {
		t.Errorf("an unavailable type was not refused: %v", err)
	}
	o.serverType = "cpx11"
	if err := a.up(context.Background(), o); err == nil || !strings.Contains(err.Error(), "deprecated") {
		t.Errorf("a deprecated type was not refused: %v", err)
	}
	if len(f.keys)+len(f.servers) != 0 {
		t.Errorf("a refused up created something")
	}
}

func TestUpBootsWithTheExpiryPowerOff(t *testing.T) {
	f, srv := newFake(t)
	now := time.Date(2026, 12, 7, 1, 0, 0, 0, time.UTC)
	a, _ := testApp(t, f, srv.URL, now)
	if err := a.up(context.Background(), upOptions{name: "ud", serverType: "cpx12", location: "hel1", ttl: 2 * time.Hour, maxServers: 3}); err != nil {
		t.Fatal(err)
	}
	var ud string
	for _, u := range f.userData {
		ud = u
	}
	for _, want := range []string{"#cloud-config", "OnCalendar=2026-12-07 03:00:00 UTC", "Persistent=true",
		"enable, --now, backbar-drill-expiry.timer", `[shutdown, -P, "+120"`} {
		if !strings.Contains(ud, want) {
			t.Errorf("the user data lacks %q:\n%s", want, ud)
		}
	}
}

func TestSoakTTL(t *testing.T) {
	for in, want := range map[string]time.Duration{"7d": 7 * 24 * time.Hour, "14d": 14 * 24 * time.Hour, "336h": 336 * time.Hour, "13h": 13 * time.Hour} {
		if got, err := parseTTL(in, maxSoakTTL); err != nil || got != want {
			t.Errorf("parseTTL(%q, soak) = %v, %v", in, got, err)
		}
	}
	for _, in := range []string{"15d", "337h", "0d", "-1d", "1.5d", "d"} {
		if _, err := parseTTL(in, maxSoakTTL); err == nil {
			t.Errorf("parseTTL(%q, soak) accepted", in)
		}
	}
	if _, err := parseTTL("2d", maxTTL); err == nil || !strings.Contains(err.Error(), "--soak") {
		t.Errorf("a 2-day TTL without --soak: %v", err)
	}
	f, srv := newFake(t)
	a, _ := testApp(t, f, srv.URL, time.Now())
	o := upOptions{name: "s", serverType: "cpx12", location: "hel1", ttl: 7 * 24 * time.Hour, maxServers: 3}
	if err := a.up(context.Background(), o); err == nil {
		t.Errorf("a 7-day box without soak was made")
	}
	o.soak = true
	if err := a.up(context.Background(), o); err != nil {
		t.Fatalf("a 7-day soak box: %v", err)
	}
	for _, s := range f.servers {
		if labelsOf(s)["soak"] != "1" {
			t.Errorf("the soak box lacks the soak label")
		}
	}
}
