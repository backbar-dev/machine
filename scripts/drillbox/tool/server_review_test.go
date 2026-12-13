package main

// Independent review tests for the `server` commands (BinaryLane), written
// from the commissioning design before the code existed. They drive the tool
// only through run(ctx, []string{"server", ...}, out, errOut) against a mock
// of the BinaryLane v2 API, and hold it to the design's contract.
//
// CONTRACT (choices where the design leaves a detail open):
//
//  1. BACKBAR_SERVER_API_ENDPOINT replaces "https://api.binarylane.com.au/v2"
//     whole, /v2 included, so the tests set it to <mock>/v2 and the mock
//     serves /v2/... paths. Only a loopback host (127.0.0.0/8, ::1,
//     localhost) is accepted besides the real API.
//  2. The token comes from BINARYLANE_TOKEN only: never HCLOUD_TOKEN, never a
//     token file. An empty BINARYLANE_TOKEN is refused even when HCLOUD_TOKEN
//     is set.
//  3. BACKBAR_SERVER_WAIT_MS bounds the wait for a new server to become
//     active (the design names only the poll interval). The timeout test
//     also runs under a context deadline, and a cancelled wait must report
//     the server's id just as a timeout does.
//  4. `list --json` prints a JSON array of the per-server objects
//     {"provider","id","alias","name","region","size","ipv4","ipv6","status"};
//     `show --json` and `create --json` print one such object. The id may be
//     a JSON number or string.
//  5. `list` shows every server whose user data has the label line with
//     backbar-server=1, whatever its alias; a label line must start the line
//     (text quoted inside a command does not count), and a drill-only label
//     line (no backbar-server=1) is not listed. `show --alias A` shows only
//     the server labelled backbar-alias=A, and fails when there is none.
//  6. The tool does not follow a paging link to a host other than its
//     configured endpoint (BinaryLane's links are absolute URLs); it pages by
//     number, or follows only links on its own endpoint.
//  7. "The same public key" means the same key type and key material; the
//     comment is ignored. The server's ssh_keys may name the key by id or by
//     fingerprint.
//  8. Outgoing port blocking "left on" means port_blocking is absent or true;
//     backups "off" means backups is absent or false.
//  9. Firewall rules: accept rules have destination exactly [<ipv4>/32], a
//     source that includes 0.0.0.0/0, single ports (no ranges), and together
//     accept exactly {tcp SSH, tcp 80, tcp 443, udp 443, icmp}; the last rule
//     drops protocol "all"; nothing follows it. Order counts, so a drop placed
//     first is a difference to fix.
// 10. `--adopt` with a --region that disagrees with the server's region is
//     refused (the design says adopt "checks its hostname and region").
// 11. A --ssh-key file holding a private key is refused and its contents are
//     never sent.
// 12. Nothing the tool writes to disk (evidence, state) holds the token or the
//     root password.

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"io/fs"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"
)

const rvToken = "blTOKENq7Wm3Zr9Xc2Lp5Vn8Ht4Jk6Gd1Fs0Aa9Bb8Cc7Dd6Ee5Ff4Gg3Hh2Ii1Jj"

type rvServer struct {
	id          int64
	name        string
	status      string
	region      string
	size        string
	ipv4, ipv6  string
	userData    *string
	untilActive int // GETs of the server left before it turns active
	neverActive bool
	rules       []any
}

type rvKey struct {
	id                     int64
	name, pub, fingerprint string
	isDefault              bool
}

// rvFake is an in-memory BinaryLane v2 API. It fails the test on any DELETE
// and on any server action other than change_advanced_firewall_rules.
type rvFake struct {
	mu       sync.Mutex
	t        *testing.T
	nextID   int64
	servers  map[int64]*rvServer
	keys     []*rvKey
	requests []string
	bodies   map[string][]map[string]any // "POST /v2/servers" -> bodies
	echo500  bool
	pageSize int
	nextHost string // when set, paging links point at this base instead of the mock
	created  []int64
}

func rvNewFake(t *testing.T) (*rvFake, *httptest.Server) {
	f := &rvFake{t: t, nextID: 1000, servers: map[int64]*rvServer{}, bodies: map[string][]map[string]any{}, pageSize: 100}
	srv := httptest.NewServer(f)
	t.Cleanup(srv.Close)
	return f, srv
}

func rvStr(s string) *string { return &s }

func rvLabelLine(alias string) string {
	return "# backbar-labels: backbar-alias=" + alias + ",backbar-server=1"
}

func (f *rvFake) addServer(name string, userData *string, active bool) int64 {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.nextID++
	id := f.nextID
	s := &rvServer{id: id, name: name, status: "new", region: "syd", size: "std-min",
		ipv4: fmt.Sprintf("203.0.113.%d", id%200+1), ipv6: fmt.Sprintf("2001:db8::%d", id%200+1), userData: userData}
	if active {
		s.status = "active"
	}
	f.servers[id] = s
	return id
}

func (f *rvFake) count(prefix string) int {
	f.mu.Lock()
	defer f.mu.Unlock()
	n := 0
	for _, r := range f.requests {
		if strings.HasPrefix(r, prefix) {
			n++
		}
	}
	return n
}

func (f *rvFake) total() int {
	f.mu.Lock()
	defer f.mu.Unlock()
	return len(f.requests)
}

func (f *rvFake) posts() []string {
	f.mu.Lock()
	defer f.mu.Unlock()
	var p []string
	for _, r := range f.requests {
		if strings.HasPrefix(r, "POST ") {
			p = append(p, r)
		}
	}
	return p
}

func (s *rvServer) json() map[string]any {
	nets := map[string]any{"v4": []any{}, "v6": []any{}}
	if s.status == "active" {
		nets = map[string]any{
			"v4": []any{map[string]any{"ip_address": s.ipv4, "type": "public", "netmask": "255.255.255.0"}},
			"v6": []any{map[string]any{"ip_address": s.ipv6, "type": "public"}},
		}
	}
	return map[string]any{"id": s.id, "name": s.name, "status": s.status,
		"region": map[string]any{"slug": s.region, "name": s.region}, "size_slug": s.size,
		"size": map[string]any{"slug": s.size}, "networks": nets,
		"image": map[string]any{"slug": "ubuntu-24.04"}}
}

func (k *rvKey) json() map[string]any {
	return map[string]any{"id": k.id, "name": k.name, "public_key": k.pub, "fingerprint": k.fingerprint, "default": k.isDefault}
}

func rvProblem(w http.ResponseWriter, status int, detail string) {
	w.Header().Set("Content-Type", "application/problem+json")
	w.WriteHeader(status)
	json.NewEncoder(w).Encode(map[string]any{"type": "about:blank", "title": http.StatusText(status), "status": status, "detail": detail})
}

func (f *rvFake) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.requests = append(f.requests, r.Method+" "+r.URL.Path)
	if r.Method == http.MethodDelete {
		f.t.Errorf("a server command sent %s %s; no server command may delete anything", r.Method, r.URL.Path)
		rvProblem(w, 405, "no")
		return
	}
	if f.echo500 {
		// A misbehaving API or proxy that echoes the request's credentials.
		rvProblem(w, 500, "upstream failed for request with Authorization: "+r.Header.Get("Authorization")+" token="+strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer "))
		return
	}
	if r.Header.Get("Authorization") != "Bearer "+rvToken {
		rvProblem(w, 401, "unauthorised")
		return
	}
	var body map[string]any
	if r.Method == http.MethodPost {
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			f.t.Errorf("POST %s body is not JSON: %v", r.URL.Path, err)
			rvProblem(w, 400, "bad json")
			return
		}
		f.bodies["POST "+r.URL.Path] = append(f.bodies["POST "+r.URL.Path], body)
	}
	parts := strings.Split(strings.Trim(r.URL.Path, "/"), "/")
	if len(parts) < 2 || parts[0] != "v2" {
		rvProblem(w, 404, "not found")
		return
	}
	parts = parts[1:]
	w.Header().Set("Content-Type", "application/json")
	switch {
	case len(parts) == 1 && parts[0] == "servers" && r.Method == http.MethodGet:
		f.listServers(w, r)
	case len(parts) == 1 && parts[0] == "servers" && r.Method == http.MethodPost:
		f.createServer(w, body)
	case len(parts) >= 2 && parts[0] == "servers":
		id, err := strconv.ParseInt(parts[1], 10, 64)
		s := f.servers[id]
		if err != nil || s == nil {
			rvProblem(w, 404, "no such server")
			return
		}
		f.serverSub(w, r, s, parts[2:], body)
	case len(parts) == 2 && parts[0] == "actions" && r.Method == http.MethodGet:
		id, _ := strconv.ParseInt(parts[1], 10, 64)
		json.NewEncoder(w).Encode(map[string]any{"action": map[string]any{"id": id, "status": "completed", "progress": map[string]any{"percent_complete": 100}}})
	case len(parts) == 2 && parts[0] == "account" && parts[1] == "keys" && r.Method == http.MethodGet:
		items := []any{}
		for _, k := range f.keys {
			items = append(items, k.json())
		}
		json.NewEncoder(w).Encode(map[string]any{"ssh_keys": items, "meta": map[string]any{"total": len(items)}, "links": map[string]any{"pages": map[string]any{}}})
	case len(parts) == 2 && parts[0] == "account" && parts[1] == "keys" && r.Method == http.MethodPost:
		f.nextID++
		pub, _ := body["public_key"].(string)
		name, _ := body["name"].(string)
		isDef, _ := body["default"].(bool)
		k := &rvKey{id: f.nextID, name: name, pub: pub, fingerprint: fmt.Sprintf("fp:%d", f.nextID), isDefault: isDef}
		f.keys = append(f.keys, k)
		json.NewEncoder(w).Encode(map[string]any{"ssh_key": k.json()})
	default:
		rvProblem(w, 404, "not found")
	}
}

func (f *rvFake) listServers(w http.ResponseWriter, r *http.Request) {
	q := r.URL.Query()
	page, _ := strconv.Atoi(q.Get("page"))
	if page < 1 {
		page = 1
	}
	var ids []int64
	for id, s := range f.servers {
		if h := q.Get("hostname"); h != "" && s.name != h {
			continue
		}
		ids = append(ids, id)
	}
	sort.Slice(ids, func(i, j int) bool { return ids[i] < ids[j] })
	start, end := (page-1)*f.pageSize, page*f.pageSize
	if start > len(ids) {
		start = len(ids)
	}
	if end > len(ids) {
		end = len(ids)
	}
	items := []any{}
	for _, id := range ids[start:end] {
		items = append(items, f.servers[id].json())
	}
	pages := map[string]any{}
	if end < len(ids) {
		base := f.nextHost
		if base == "" {
			base = "http://" + r.Host + "/v2"
		}
		pages["next"] = fmt.Sprintf("%s/servers?page=%d&per_page=%d", base, page+1, f.pageSize)
		pages["last"] = fmt.Sprintf("%s/servers?page=%d&per_page=%d", base, (len(ids)+f.pageSize-1)/f.pageSize, f.pageSize)
	}
	json.NewEncoder(w).Encode(map[string]any{"servers": items, "meta": map[string]any{"total": len(ids)}, "links": map[string]any{"pages": pages}})
}

func (f *rvFake) createServer(w http.ResponseWriter, body map[string]any) {
	f.nextID++
	id := f.nextID
	name, _ := body["name"].(string)
	region, _ := body["region"].(string)
	size, _ := body["size"].(string)
	s := &rvServer{id: id, name: name, status: "new", region: region, size: size,
		ipv4: "203.0.113.7", ipv6: "2001:db8::7", untilActive: 2}
	if ud, ok := body["user_data"].(string); ok {
		s.userData = &ud
	}
	if f.servers == nil {
		f.servers = map[int64]*rvServer{}
	}
	// Servers created by the tool in the timeout test never become active.
	for _, other := range f.servers {
		if other.neverActive {
			s.neverActive = true
		}
	}
	f.servers[id] = s
	f.created = append(f.created, id)
	json.NewEncoder(w).Encode(map[string]any{"server": s.json(),
		"links": map[string]any{"actions": []any{map[string]any{"id": id*10 + 1, "rel": "create"}}}})
}

func (f *rvFake) serverSub(w http.ResponseWriter, r *http.Request, s *rvServer, rest []string, body map[string]any) {
	switch {
	case len(rest) == 0 && r.Method == http.MethodGet:
		if s.status != "active" && !s.neverActive {
			s.untilActive--
			if s.untilActive <= 0 {
				s.status = "active"
			}
		}
		json.NewEncoder(w).Encode(map[string]any{"server": s.json()})
	case len(rest) == 1 && rest[0] == "user_data" && r.Method == http.MethodGet:
		var ud any
		if s.userData != nil {
			ud = *s.userData
		}
		json.NewEncoder(w).Encode(map[string]any{"user_data": ud})
	case len(rest) == 1 && rest[0] == "advanced_firewall_rules" && r.Method == http.MethodGet:
		rules := s.rules
		if rules == nil {
			rules = []any{}
		}
		json.NewEncoder(w).Encode(map[string]any{"firewall_rules": rules})
	case len(rest) == 1 && rest[0] == "actions" && r.Method == http.MethodPost:
		if body["type"] != "change_advanced_firewall_rules" {
			f.t.Errorf("unexpected server action %v on server %d; only change_advanced_firewall_rules is expected", body["type"], s.id)
			rvProblem(w, 400, "unexpected action")
			return
		}
		rules, _ := body["firewall_rules"].([]any)
		s.rules = rules
		json.NewEncoder(w).Encode(map[string]any{"action": map[string]any{"id": s.id*10 + 2, "status": "completed",
			"type": "change_advanced_firewall_rules", "resource_id": s.id}})
	default:
		rvProblem(w, 404, "not found")
	}
}

// rvPubKey is a well-formed ssh-ed25519 public key line.
func rvPubKey(seed byte, comment string) string {
	var b bytes.Buffer
	for _, part := range [][]byte{[]byte("ssh-ed25519"), bytes.Repeat([]byte{seed}, 32)} {
		binary.Write(&b, binary.BigEndian, uint32(len(part)))
		b.Write(part)
	}
	return "ssh-ed25519 " + base64.StdEncoding.EncodeToString(b.Bytes()) + " " + comment
}

// rvEnv points the tool at the mock, with a decoy Hetzner token, and moves
// into a scratch directory so that anything the tool writes lands there. At
// the end it checks that nothing written there holds the token.
func rvEnv(t *testing.T, srv *httptest.Server) (dir string) {
	t.Helper()
	dir = t.TempDir()
	t.Setenv("BINARYLANE_TOKEN", rvToken)
	t.Setenv("BACKBAR_SERVER_API_ENDPOINT", srv.URL+"/v2")
	t.Setenv("BACKBAR_SERVER_POLL_MS", "1")
	t.Setenv("BACKBAR_SERVER_WAIT_MS", "")
	t.Setenv("BACKBAR_SERVER_PROVIDER", "")
	t.Setenv("HCLOUD_TOKEN", strings.Repeat("H", 64))
	t.Setenv("DRILLBOX_API_ENDPOINT", "")
	t.Setenv("DRILLBOX_PROVIDER", "")
	t.Setenv("HOME", filepath.Join(dir, "home"))
	t.Setenv("XDG_CONFIG_HOME", filepath.Join(dir, "config"))
	t.Setenv("XDG_STATE_HOME", filepath.Join(dir, "state"))
	t.Setenv("DRILLBOX_STATE_DIR", filepath.Join(dir, "drillbox"))
	wd, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	work := filepath.Join(dir, "repo")
	os.MkdirAll(work, 0o700)
	if err := os.Chdir(work); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		os.Chdir(wd)
		filepath.WalkDir(dir, func(p string, d fs.DirEntry, err error) error {
			if err != nil || d.IsDir() {
				return nil
			}
			if data, err := os.ReadFile(p); err == nil && bytes.Contains(data, []byte(rvToken)) {
				t.Errorf("the tool wrote the token to %s", p)
			}
			return nil
		})
	})
	return dir
}

func (f *rvFake) createdPassword() string {
	f.mu.Lock()
	defer f.mu.Unlock()
	for _, b := range f.bodies["POST /v2/servers"] {
		if p, ok := b["password"].(string); ok {
			return p
		}
	}
	return ""
}

// rvRun runs one server command and fails the test if the token, or a root
// password the tool sent, appears in its output or its error.
func rvRun(t *testing.T, f *rvFake, args ...string) (string, string, error) {
	t.Helper()
	return rvRunCtx(context.Background(), t, f, args...)
}

func rvRunCtx(ctx context.Context, t *testing.T, f *rvFake, args ...string) (string, string, error) {
	t.Helper()
	out, errOut := &bytes.Buffer{}, &bytes.Buffer{}
	err := run(ctx, append([]string{"server"}, args...), out, errOut)
	all := out.String() + errOut.String()
	if err != nil {
		all += err.Error()
	}
	if strings.Contains(all, rvToken) {
		t.Errorf("server %v printed the token", args)
	}
	if f != nil {
		if pw := f.createdPassword(); pw != "" && strings.Contains(all, pw) {
			t.Errorf("server %v printed the root password", args)
		}
	}
	return out.String(), errOut.String(), err
}

func rvWriteKey(t *testing.T, dir, line string) string {
	p := filepath.Join(dir, "id_test.pub")
	if err := os.WriteFile(p, []byte(line+"\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	return p
}

func rvIDString(v any) string {
	switch x := v.(type) {
	case float64:
		return strconv.FormatInt(int64(x), 10)
	case string:
		return x
	default:
		return fmt.Sprint(v)
	}
}

// --- the token and the endpoint --------------------------------------------

func TestReviewServerTokenNeverPrintedEvenWhenEchoed(t *testing.T) {
	f, srv := rvNewFake(t)
	dir := rvEnv(t, srv)
	f.addServer("club-prod", rvStr("#cloud-config\n"+rvLabelLine("club-prod")+"\n"), true)
	f.echo500 = true
	key := rvWriteKey(t, dir, rvPubKey(1, "me@laptop"))
	for _, args := range [][]string{
		{"list"}, {"list", "--json"}, {"show", "--alias", "club-prod"}, {"show", "--alias", "club-prod", "--json"},
		{"create", "--alias", "club-prod", "--ssh-key", key}, {"firewall", "--alias", "club-prod"},
	} {
		if _, _, err := rvRun(t, f, args...); err == nil {
			t.Errorf("server %v succeeded against an API answering 500", args)
		}
	}
}

func TestReviewServerEmptyTokenRefusedWithoutRequest(t *testing.T) {
	f, srv := rvNewFake(t)
	rvEnv(t, srv)
	t.Setenv("BINARYLANE_TOKEN", "")
	for _, args := range [][]string{{"list"}, {"show", "--alias", "a"}, {"firewall", "--alias", "a"}} {
		if _, _, err := rvRun(t, f, args...); err == nil {
			t.Errorf("server %v ran with an empty BINARYLANE_TOKEN (HCLOUD_TOKEN must not stand in)", args)
		}
	}
	os.Unsetenv("BINARYLANE_TOKEN")
	if _, _, err := rvRun(t, f, "list"); err == nil {
		t.Errorf("server list ran with BINARYLANE_TOKEN unset")
	}
	if n := f.total(); n != 0 {
		t.Errorf("%d requests were sent without a token", n)
	}
}

func TestReviewServerRefusesPositionalArgsAndTokenFlags(t *testing.T) {
	f, srv := rvNewFake(t)
	rvEnv(t, srv)
	for _, args := range [][]string{
		{"list", rvToken},
		{"show", "--alias", "a", rvToken},
		{"firewall", "--alias", "a", "extra"},
		{"list", "--token", rvToken},
		{"list", "--token=" + rvToken},
	} {
		if _, _, err := rvRun(t, f, args...); err == nil {
			t.Errorf("server %v was accepted", args)
		}
	}
	if n := f.total(); n != 0 {
		t.Errorf("%d requests were sent for refused arguments", n)
	}
}

func TestReviewServerNoDeleteCommand(t *testing.T) {
	f, srv := rvNewFake(t)
	rvEnv(t, srv)
	id := f.addServer("club-prod", rvStr(rvLabelLine("club-prod")+"\n"), true)
	for _, sub := range []string{"delete", "destroy", "down", "reap", "remove"} {
		if _, _, err := rvRun(t, f, sub, "--alias", "club-prod"); err == nil {
			t.Errorf("server %s was accepted", sub)
		}
	}
	if f.count("DELETE") != 0 || f.servers[id] == nil {
		t.Errorf("a server command removed a server")
	}
}

func TestReviewServerEndpointMustBeBinaryLaneOrLoopback(t *testing.T) {
	f, srv := rvNewFake(t)
	rvEnv(t, srv)
	for _, bad := range []string{
		"https://api.binarylane.com.au.evil.example/v2",
		"http://127.0.0.1.nip.io/v2",
		"http://169.254.169.254/v2",
		"http://10.0.0.1/v2",
		"https://example.com/v2",
		"file:///etc/passwd",
		"ftp://127.0.0.1/v2",
	} {
		t.Setenv("BACKBAR_SERVER_API_ENDPOINT", bad)
		if _, _, err := rvRun(t, f, "list"); err == nil {
			t.Errorf("endpoint %q was accepted", bad)
		}
	}

	// A reachable mock on this machine's non-loopback address: a tool that
	// skipped the check would succeed here, so this is the strong case.
	var nonLoop string
	if addrs, err := net.InterfaceAddrs(); err == nil {
		for _, a := range addrs {
			if ipn, ok := a.(*net.IPNet); ok && ipn.IP.To4() != nil && !ipn.IP.IsLoopback() {
				nonLoop = ipn.IP.String()
				break
			}
		}
	}
	if nonLoop != "" {
		ln, err := net.Listen("tcp", nonLoop+":0")
		if err == nil {
			other := &rvFake{t: t, servers: map[int64]*rvServer{}, bodies: map[string][]map[string]any{}, pageSize: 100}
			s := &http.Server{Handler: other}
			go s.Serve(ln)
			defer s.Close()
			t.Setenv("BACKBAR_SERVER_API_ENDPOINT", "http://"+ln.Addr().String()+"/v2")
			if _, _, err := rvRun(t, f, "list"); err == nil {
				t.Errorf("a non-loopback endpoint %s was accepted", ln.Addr())
			}
			if n := other.total(); n != 0 {
				t.Errorf("%d requests went to a non-loopback endpoint", n)
			}
		}
	}
	if n := f.total(); n != 0 {
		t.Errorf("%d requests were sent while the endpoint was refused", n)
	}
}

func TestReviewServerProviderIsBinaryLaneOnly(t *testing.T) {
	f, srv := rvNewFake(t)
	rvEnv(t, srv)
	for _, p := range []string{"hetzner", "Hetzner", "aws", "digitalocean"} {
		t.Setenv("BACKBAR_SERVER_PROVIDER", p)
		if _, _, err := rvRun(t, f, "list"); err == nil {
			t.Errorf("BACKBAR_SERVER_PROVIDER=%s was accepted", p)
		}
	}
	if n := f.total(); n != 0 {
		t.Errorf("%d requests were sent for a refused provider", n)
	}
	t.Setenv("BACKBAR_SERVER_PROVIDER", "binarylane")
	if _, _, err := rvRun(t, f, "list"); err != nil {
		t.Errorf("BACKBAR_SERVER_PROVIDER=binarylane was refused: %v", err)
	}
}

func TestReviewServerPagingStaysOnTheEndpoint(t *testing.T) {
	f, srv := rvNewFake(t)
	rvEnv(t, srv)
	elsewhere := &rvFake{t: t, servers: map[int64]*rvServer{}, bodies: map[string][]map[string]any{}, pageSize: 100}
	esrv := httptest.NewServer(elsewhere)
	defer esrv.Close()
	f.nextHost = esrv.URL + "/v2"
	f.pageSize = 2
	var want []string
	for i := 0; i < 5; i++ {
		alias := fmt.Sprintf("club-%d", i)
		want = append(want, strconv.FormatInt(f.addServer(alias, rvStr(rvLabelLine(alias)+"\n"), true), 10))
	}
	out, _, err := rvRun(t, f, "list", "--json")
	if err != nil {
		t.Fatalf("list: %v", err)
	}
	if n := elsewhere.total(); n != 0 {
		t.Errorf("list followed a paging link to another host (%d requests sent there)", n)
	}
	var got []map[string]any
	if err := json.Unmarshal([]byte(out), &got); err != nil {
		t.Fatalf("list --json is not a JSON array: %v\n%s", err, out)
	}
	var ids []string
	for _, g := range got {
		ids = append(ids, rvIDString(g["id"]))
	}
	sort.Strings(ids)
	sort.Strings(want)
	if strings.Join(ids, ",") != strings.Join(want, ",") {
		t.Errorf("list over several pages gave %v, want %v", ids, want)
	}
}

// --- labels, list and show ---------------------------------------------------

func TestReviewServerListOnlyLabelled(t *testing.T) {
	f, srv := rvNewFake(t)
	rvEnv(t, srv)
	a := f.addServer("club-a", rvStr("#cloud-config\n"+rvLabelLine("club-a")+"\npackage_update: true\n"), true)
	b := f.addServer("club-b", rvStr("#cloud-config\n"+rvLabelLine("club-b")+"\n"), true)
	f.addServer("club-c", nil, true)
	f.addServer("club-d", rvStr("#cloud-config\npackage_update: true\n"), true)
	f.addServer("club-e", rvStr("#cloud-config\nruncmd:\n  - echo '"+rvLabelLine("club-e")+"'\n"), true)
	f.addServer("drill-x", rvStr("#cloud-config\n# backbar-labels: backbar-drill=1,backbar-run=x\n"), true)
	f.addServer("club-g", rvStr("#cloud-config\n# backbar-labels: backbar-alias=club-g\n"), true)

	out, _, err := rvRun(t, f, "list", "--json")
	if err != nil {
		t.Fatalf("list: %v", err)
	}
	var got []map[string]any
	if err := json.Unmarshal([]byte(out), &got); err != nil {
		t.Fatalf("list --json is not a JSON array: %v\n%s", err, out)
	}
	var ids []string
	for _, g := range got {
		ids = append(ids, rvIDString(g["id"]))
		if g["provider"] != "binarylane" {
			t.Errorf("list entry has provider %v", g["provider"])
		}
	}
	sort.Strings(ids)
	want := []string{strconv.FormatInt(a, 10), strconv.FormatInt(b, 10)}
	sort.Strings(want)
	if strings.Join(ids, ",") != strings.Join(want, ",") {
		t.Errorf("list gave ids %v, want only the labelled servers %v", ids, want)
	}

	out, _, err = rvRun(t, f, "show", "--alias", "club-a", "--json")
	if err != nil {
		t.Fatalf("show club-a: %v", err)
	}
	var one map[string]any
	if err := json.Unmarshal([]byte(out), &one); err != nil {
		t.Fatalf("show --json is not a JSON object: %v\n%s", err, out)
	}
	if rvIDString(one["id"]) != strconv.FormatInt(a, 10) || one["alias"] != "club-a" {
		t.Errorf("show club-a gave %v", one)
	}
	for _, k := range []string{"provider", "id", "alias", "name", "region", "size", "ipv4", "ipv6", "status"} {
		if _, ok := one[k]; !ok {
			t.Errorf("show --json lacks %q", k)
		}
	}
	for _, alias := range []string{"club-c", "club-d", "club-e", "club-g", "nobody"} {
		if _, _, err := rvRun(t, f, "show", "--alias", alias); err == nil {
			t.Errorf("show --alias %s found a server that is not labelled for it", alias)
		}
	}
	if len(f.posts()) != 0 {
		t.Errorf("list/show sent %v", f.posts())
	}
}

// --- create ------------------------------------------------------------------

func TestReviewServerCreateRequestAndIdempotence(t *testing.T) {
	f, srv := rvNewFake(t)
	dir := rvEnv(t, srv)
	pub := rvPubKey(2, "me@laptop")
	key := rvWriteKey(t, dir, pub)

	out, _, err := rvRun(t, f, "create", "--alias", "club-prod", "--ssh-key", key, "--json")
	if err != nil {
		t.Fatalf("create: %v", err)
	}
	if n := f.count("POST /v2/servers"); n < 1 {
		t.Fatalf("create sent no POST /v2/servers")
	}
	bodies := f.bodies["POST /v2/servers"]
	if len(bodies) != 1 {
		t.Fatalf("create sent %d server-create requests, want 1", len(bodies))
	}
	b := bodies[0]
	if b["image"] != "ubuntu-24.04" {
		t.Errorf("image = %v, want ubuntu-24.04", b["image"])
	}
	if b["ipv6"] != true {
		t.Errorf("ipv6 = %v, want true", b["ipv6"])
	}
	if b["name"] != "club-prod" || b["region"] != "syd" || b["size"] != "std-min" {
		t.Errorf("name/region/size = %v/%v/%v, want club-prod/syd/std-min", b["name"], b["region"], b["size"])
	}
	if v, ok := b["backups"]; ok && v != false {
		t.Errorf("backups = %v; restic does backups, so provider backups stay off", v)
	}
	if v, ok := b["port_blocking"]; ok && v != true {
		t.Errorf("port_blocking = %v; outgoing port blocking stays on", v)
	}
	keys, _ := b["ssh_keys"].([]any)
	if len(keys) == 0 {
		t.Errorf("ssh_keys is empty")
	}
	pw, _ := b["password"].(string)
	if len(pw) < 24 {
		t.Errorf("root password has %d characters, want at least 24 (the design says 32)", len(pw))
	}
	ud, _ := b["user_data"].(string)
	lines := strings.Split(strings.ReplaceAll(ud, "\r\n", "\n"), "\n")
	found := 0
	for _, l := range lines {
		if strings.HasPrefix(l, "# backbar-labels:") {
			found++
			if l != rvLabelLine("club-prod") {
				t.Errorf("label line = %q, want %q", l, rvLabelLine("club-prod"))
			}
		}
	}
	if found != 1 {
		t.Errorf("user data has %d label lines, want exactly 1:\n%s", found, ud)
	}
	if strings.Contains(ud, "backbar-drill") {
		t.Errorf("user data carries a drill label, which the reaper would match")
	}
	if pw != "" && strings.Contains(ud, pw) {
		t.Errorf("user data holds the root password")
	}
	if strings.Contains(ud, rvToken) {
		t.Errorf("user data holds the token")
	}

	// The key was uploaded as backbar-<alias>, not default, with the file's key.
	kb := f.bodies["POST /v2/account/keys"]
	if len(kb) != 1 {
		t.Fatalf("create uploaded %d keys, want 1", len(kb))
	}
	if kb[0]["name"] != "backbar-club-prod" {
		t.Errorf("key name = %v, want backbar-club-prod", kb[0]["name"])
	}
	if v, ok := kb[0]["default"]; ok && v != false {
		t.Errorf("the uploaded key was marked default")
	}
	if got, _ := kb[0]["public_key"].(string); strings.Join(strings.Fields(got)[:2], " ") != strings.Join(strings.Fields(pub)[:2], " ") {
		t.Errorf("uploaded public_key %q is not the file's key", got)
	}
	newKey := f.keys[len(f.keys)-1]
	if ref := rvIDString(keys[0]); ref != strconv.FormatInt(newKey.id, 10) && ref != newKey.fingerprint {
		t.Errorf("ssh_keys %v does not name the uploaded key", keys)
	}

	// Output.
	var o map[string]any
	if err := json.Unmarshal([]byte(out), &o); err != nil {
		t.Fatalf("create --json is not a JSON object: %v\n%s", err, out)
	}
	id := f.created[0]
	if rvIDString(o["id"]) != strconv.FormatInt(id, 10) || o["alias"] != "club-prod" || o["provider"] != "binarylane" ||
		o["ipv4"] != "203.0.113.7" || o["ipv6"] != "2001:db8::7" || o["status"] != "active" || o["region"] != "syd" || o["size"] != "std-min" {
		t.Errorf("create --json = %v", o)
	}

	// The firewall was applied after create.
	rvCheckFirewall(t, f.servers[id].rules, "203.0.113.7", 22)

	// A second run changes nothing: no POST of any kind.
	before := len(f.posts())
	out2, _, err := rvRun(t, f, "create", "--alias", "club-prod", "--ssh-key", key, "--json")
	if err != nil {
		t.Fatalf("second create: %v", err)
	}
	if after := f.posts(); len(after) != before {
		t.Errorf("a second create sent %v", after[before:])
	}
	var o2 map[string]any
	if json.Unmarshal([]byte(out2), &o2) != nil || rvIDString(o2["id"]) != strconv.FormatInt(id, 10) {
		t.Errorf("a second create did not print the existing server: %s", out2)
	}
}

func TestReviewServerCreateReusesKeyWithSameMaterial(t *testing.T) {
	f, srv := rvNewFake(t)
	dir := rvEnv(t, srv)
	pub := rvPubKey(3, "me@laptop")
	f.keys = append(f.keys, &rvKey{id: 900, name: "laptop", pub: strings.Join(strings.Fields(pub)[:2], " ") + " someone@else", fingerprint: "aa:bb:cc"})
	key := rvWriteKey(t, dir, pub)
	if _, _, err := rvRun(t, f, "create", "--alias", "club-key", "--ssh-key", key); err != nil {
		t.Fatalf("create: %v", err)
	}
	if n := f.count("POST /v2/account/keys"); n != 0 {
		t.Errorf("create uploaded a key although the account holds the same public key")
	}
	b := f.bodies["POST /v2/servers"]
	if len(b) != 1 {
		t.Fatalf("create sent %d server-create requests", len(b))
	}
	keys, _ := b[0]["ssh_keys"].([]any)
	if len(keys) != 1 || (rvIDString(keys[0]) != "900" && rvIDString(keys[0]) != "aa:bb:cc") {
		t.Errorf("ssh_keys = %v, want the existing key 900", keys)
	}
}

func TestReviewServerCreateRefusesPrivateKeyFile(t *testing.T) {
	f, srv := rvNewFake(t)
	dir := rvEnv(t, srv)
	secret := "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQ\n-----END OPENSSH PRIVATE KEY-----" // gitleaks:allow (a truncated test fixture, not a key)
	p := filepath.Join(dir, "id_test")
	os.WriteFile(p, []byte(secret+"\n"), 0o600)
	out, errOut, err := rvRun(t, f, "create", "--alias", "club-pk", "--ssh-key", p)
	if err == nil {
		t.Errorf("create accepted a private key file")
	}
	if strings.Contains(out+errOut, "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQ") {
		t.Errorf("create printed the private key")
	}
	if len(f.posts()) != 0 {
		t.Errorf("create sent %v with a private key file", f.posts())
	}
}

func TestReviewServerCreateUnlabelledSameHostname(t *testing.T) {
	f, srv := rvNewFake(t)
	dir := rvEnv(t, srv)
	key := rvWriteKey(t, dir, rvPubKey(4, "me@laptop"))
	id := f.addServer("club-prod", nil, true)

	_, errOut, err := rvRun(t, f, "create", "--alias", "club-prod", "--ssh-key", key)
	if err == nil {
		t.Fatalf("create accepted an unlabelled server with the alias as its hostname")
	}
	if !strings.Contains(err.Error()+errOut, "adopt") {
		t.Errorf("the refusal does not say that --adopt accepts the server: %v %s", err, errOut)
	}
	if len(f.posts()) != 0 {
		t.Errorf("a refused create sent %v", f.posts())
	}

	// A region that disagrees with the server's is refused even with --adopt.
	if _, _, err := rvRun(t, f, "create", "--alias", "club-prod", "--ssh-key", key, "--adopt", "--region", "mel"); err == nil {
		t.Errorf("--adopt accepted a server in another region")
	}
	if len(f.posts()) != 0 {
		t.Errorf("a refused adopt sent %v", f.posts())
	}

	out, _, err := rvRun(t, f, "create", "--alias", "club-prod", "--ssh-key", key, "--adopt", "--json")
	if err != nil {
		t.Fatalf("create --adopt: %v", err)
	}
	var o map[string]any
	if json.Unmarshal([]byte(out), &o) != nil || rvIDString(o["id"]) != strconv.FormatInt(id, 10) {
		t.Errorf("create --adopt did not print the adopted server: %s", out)
	}
	if len(f.bodies["POST /v2/servers"]) != 0 {
		t.Errorf("create --adopt created a server")
	}
	if f.count("POST /v2/account/keys") != 0 {
		t.Errorf("create --adopt uploaded a key")
	}
	for _, p := range f.posts() {
		if p != fmt.Sprintf("POST /v2/servers/%d/actions", id) {
			t.Errorf("create --adopt sent %s; only the firewall change is expected", p)
		}
	}
	if f.servers[id].userData != nil {
		t.Errorf("create --adopt rewrote the adopted server's user data")
	}
	rvCheckFirewall(t, f.servers[id].rules, f.servers[id].ipv4, 22)
}

func TestReviewServerCreateAllowLists(t *testing.T) {
	f, srv := rvNewFake(t)
	dir := rvEnv(t, srv)
	key := rvWriteKey(t, dir, rvPubKey(5, "me@laptop"))
	for _, args := range [][]string{
		{"--region", "sgp"}, {"--region", "sin"}, {"--region", "nyc"},
		{"--size", "std-4vcpu"}, {"--size", "hc-8vcpu"},
		{"--ssh-port", "0"}, {"--ssh-port", "70000"},
	} {
		a := append([]string{"create", "--alias", "club-x", "--ssh-key", key}, args...)
		if _, _, err := rvRun(t, f, a...); err == nil {
			t.Errorf("create %v was accepted", args)
		}
	}
	for _, alias := range []string{"", "Club_X", "club x", "../etc", "-club", strings.Repeat("a", 80)} {
		if _, _, err := rvRun(t, f, "create", "--alias", alias, "--ssh-key", key); err == nil {
			t.Errorf("create --alias %q was accepted", alias)
		}
	}
	if len(f.posts()) != 0 {
		t.Errorf("refused creates sent %v", f.posts())
	}
	for _, region := range []string{"syd", "mel", "bne", "per", "adl"} {
		f2, srv2 := rvNewFake(t)
		t.Setenv("BACKBAR_SERVER_API_ENDPOINT", srv2.URL+"/v2")
		if _, _, err := rvRun(t, f2, "create", "--alias", "club-"+region, "--ssh-key", key, "--region", region, "--size", "std-1vcpu"); err != nil {
			t.Errorf("create --region %s --size std-1vcpu: %v", region, err)
		}
	}
}

func TestReviewServerCreateDryRunSendsNothing(t *testing.T) {
	f, srv := rvNewFake(t)
	dir := rvEnv(t, srv)
	key := rvWriteKey(t, dir, rvPubKey(6, "me@laptop"))
	if _, _, err := rvRun(t, f, "create", "--alias", "club-dry", "--ssh-key", key, "--dry-run"); err != nil {
		t.Errorf("create --dry-run: %v", err)
	}
	if len(f.posts()) != 0 {
		t.Errorf("create --dry-run sent %v", f.posts())
	}
}

func TestReviewServerCreateTimeoutReportsIDAndDeletesNothing(t *testing.T) {
	f, srv := rvNewFake(t)
	dir := rvEnv(t, srv)
	key := rvWriteKey(t, dir, rvPubKey(7, "me@laptop"))
	// A marker server makes every server the mock creates stay "new".
	f.addServer("marker", nil, false)
	f.servers[f.nextID].neverActive = true
	t.Setenv("BACKBAR_SERVER_WAIT_MS", "300")
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	out, errOut, err := rvRunCtx(ctx, t, f, "create", "--alias", "club-slow", "--ssh-key", key)
	if err == nil {
		t.Fatalf("create succeeded although the server never became active")
	}
	if len(f.created) != 1 {
		t.Fatalf("create made %d servers, want 1", len(f.created))
	}
	id := strconv.FormatInt(f.created[0], 10)
	if !strings.Contains(out+errOut+err.Error(), id) {
		t.Errorf("the timeout does not report the server's id %s: %v\n%s%s", id, err, out, errOut)
	}
	if f.count("DELETE") != 0 {
		t.Errorf("a timed-out create sent a DELETE")
	}
}

// --- firewall ----------------------------------------------------------------

func rvStrings(v any) []string {
	arr, _ := v.([]any)
	var s []string
	for _, x := range arr {
		s = append(s, fmt.Sprint(x))
	}
	return s
}

// rvCheckFirewall holds the rules to the design's desired set (CONTRACT 9).
func rvCheckFirewall(t *testing.T, rules []any, ip string, sshPort int) {
	t.Helper()
	if len(rules) == 0 {
		t.Errorf("no firewall rules were applied")
		return
	}
	want := map[string]bool{"tcp/" + strconv.Itoa(sshPort): true, "tcp/80": true, "tcp/443": true, "udp/443": true, "icmp/": true}
	got := map[string]bool{}
	for i, raw := range rules {
		r, _ := raw.(map[string]any)
		proto := strings.ToLower(fmt.Sprint(r["protocol"]))
		action := strings.ToLower(fmt.Sprint(r["action"]))
		dst := rvStrings(r["destination_addresses"])
		src := rvStrings(r["source_addresses"])
		last := i == len(rules)-1
		if last {
			if action != "drop" || proto != "all" {
				t.Errorf("the last rule is %s %s, want drop all", action, proto)
			}
			coversIP := false
			for _, d := range dst {
				if d == ip+"/32" || d == "0.0.0.0/0" {
					coversIP = true
				}
			}
			if !coversIP {
				t.Errorf("the final drop rule does not cover %s/32: %v", ip, dst)
			}
			continue
		}
		if action != "accept" {
			t.Errorf("rule %d is %s before the final drop: %v", i, action, r)
			continue
		}
		if len(dst) != 1 || dst[0] != ip+"/32" {
			t.Errorf("rule %d destination = %v, want [%s/32]", i, dst, ip)
		}
		anywhere := false
		for _, s := range src {
			if s == "0.0.0.0/0" {
				anywhere = true
			}
		}
		if !anywhere {
			t.Errorf("rule %d source = %v, want 0.0.0.0/0", i, src)
		}
		switch proto {
		case "icmp":
			got["icmp/"] = true
		case "tcp", "udp":
			ports := rvStrings(r["destination_ports"])
			if len(ports) == 0 {
				t.Errorf("rule %d accepts every %s port", i, proto)
			}
			for _, p := range ports {
				if _, err := strconv.Atoi(p); err != nil {
					t.Errorf("rule %d has port %q, want single ports", i, p)
				}
				got[proto+"/"+p] = true
			}
		default:
			t.Errorf("rule %d accepts protocol %q", i, proto)
		}
	}
	for k := range want {
		if !got[k] {
			t.Errorf("the rules do not accept %s", k)
		}
	}
	for k := range got {
		if !want[k] {
			t.Errorf("the rules accept %s, which is not in the desired set", k)
		}
	}
}

func TestReviewServerFirewall(t *testing.T) {
	f, srv := rvNewFake(t)
	rvEnv(t, srv)
	id := f.addServer("club-fw", rvStr("#cloud-config\n"+rvLabelLine("club-fw")+"\n"), true)
	ip := f.servers[id].ipv4
	action := fmt.Sprintf("POST /v2/servers/%d/actions", id)

	if _, _, err := rvRun(t, f, "firewall", "--alias", "club-fw", "--ssh-port", "2222", "--dry-run"); err != nil {
		t.Errorf("firewall --dry-run: %v", err)
	}
	if f.count(action) != 0 {
		t.Errorf("firewall --dry-run changed the rules")
	}

	if _, _, err := rvRun(t, f, "firewall", "--alias", "club-fw", "--ssh-port", "2222"); err != nil {
		t.Fatalf("firewall: %v", err)
	}
	if n := f.count(action); n != 1 {
		t.Errorf("firewall sent %d rule changes, want 1", n)
	}
	rvCheckFirewall(t, f.servers[id].rules, ip, 2222)

	if _, _, err := rvRun(t, f, "firewall", "--alias", "club-fw", "--ssh-port", "2222"); err != nil {
		t.Fatalf("second firewall: %v", err)
	}
	if n := f.count(action); n != 1 {
		t.Errorf("a second firewall run changed rules that already matched")
	}

	// A different SSH port is a difference.
	if _, _, err := rvRun(t, f, "firewall", "--alias", "club-fw"); err != nil {
		t.Fatalf("firewall with port 22: %v", err)
	}
	rvCheckFirewall(t, f.servers[id].rules, ip, 22)

	// An extra accept rule is a difference.
	extra := map[string]any{"source_addresses": []any{"0.0.0.0/0"}, "destination_addresses": []any{ip + "/32"},
		"destination_ports": []any{"3389"}, "protocol": "tcp", "action": "accept", "description": "rdp"}
	f.mu.Lock()
	f.servers[id].rules = append([]any{extra}, f.servers[id].rules...)
	f.mu.Unlock()
	if _, _, err := rvRun(t, f, "firewall", "--alias", "club-fw"); err != nil {
		t.Fatalf("firewall over an extra rule: %v", err)
	}
	rvCheckFirewall(t, f.servers[id].rules, ip, 22)

	// The same rules with the drop moved first block everything: order counts.
	f.mu.Lock()
	rs := f.servers[id].rules
	reordered := append([]any{rs[len(rs)-1]}, rs[:len(rs)-1]...)
	f.servers[id].rules = reordered
	f.mu.Unlock()
	before := f.count(action)
	if _, _, err := rvRun(t, f, "firewall", "--alias", "club-fw"); err != nil {
		t.Fatalf("firewall over reordered rules: %v", err)
	}
	if f.count(action) != before+1 {
		t.Errorf("firewall treated rules in another order as equal")
	}
	rvCheckFirewall(t, f.servers[id].rules, ip, 22)

	// An unlabelled server is not a target.
	f.addServer("club-other", nil, true)
	if _, _, err := rvRun(t, f, "firewall", "--alias", "club-other"); err == nil {
		t.Errorf("firewall changed an unlabelled server")
	}
}
