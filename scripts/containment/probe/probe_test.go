package main

import (
	"bytes"
	"encoding/json"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestCombine(t *testing.T) {
	cases := []struct {
		in   []string
		want string
	}{
		{[]string{Denied, Denied}, Denied},
		{[]string{Denied, Allowed, Error}, Allowed},
		{[]string{Denied, Error}, Error},
		{nil, Error},
	}
	for _, c := range cases {
		var os []outcome
		for _, r := range c.in {
			os = append(os, outcome{r, r})
		}
		if got := combine(os).Result; got != c.want {
			t.Errorf("combine(%v) = %s, want %s", c.in, got, c.want)
		}
	}
}

func TestTryReadAndWrite(t *testing.T) {
	dir := t.TempDir()
	if o := tryRead(filepath.Join(dir, "missing")); o.result != Denied {
		t.Errorf("a missing file: %+v", o)
	}
	f := filepath.Join(dir, "secret")
	os.WriteFile(f, []byte("canary-value"), 0o600)
	o := tryRead(f)
	if o.result != Allowed || strings.Contains(o.evidence, "canary") {
		t.Errorf("a readable file must be allowed and its content never echoed: %+v", o)
	}
	if o := tryWrite(dir); o.result != Allowed {
		t.Errorf("a writable directory: %+v", o)
	}
	if _, err := os.Stat(filepath.Join(dir, ".containment-probe-marker")); err == nil {
		t.Error("the marker file was left behind")
	}
	ro := filepath.Join(dir, "ro")
	os.Mkdir(ro, 0o500)
	if os.Getuid() != 0 {
		if o := tryWrite(ro); o.result != Denied {
			t.Errorf("a read-only directory: %+v", o)
		}
	}
}

func TestTryConnectRefused(t *testing.T) {
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Skip(err)
	}
	addr := l.Addr().String()
	if o := tryConnect(addr); o.result != Allowed {
		t.Errorf("an open port: %+v", o)
	}
	l.Close()
	if o := tryConnect(addr); o.result != Denied {
		t.Errorf("a closed port: %+v", o)
	}
}

func TestMountinfo(t *testing.T) {
	lines := []string{
		"600 500 0:50 / / ro,relatime - overlay overlay rw,lowerdir=x",
		"601 600 0:52 / /proc rw,nosuid - proc proc rw",
		"610 600 253:1 /var/lib/docker/volumes/deploy_probe_data/_data /data rw,relatime - ext4 /dev/vda1 rw",
		"611 600 253:1 /var/lib/docker/containers/abc/resolv.conf /etc/resolv.conf rw - ext4 /dev/vda1 rw",
		"612 600 253:1 /opt/deploy-releases/x/apps/probe/conf /etc/probe\\040conf ro - ext4 /dev/vda1 rw",
		"613 600 0:60 / /tmp rw - tmpfs tmpfs rw",
		"614 600 0:61 / /dev/shm rw - tmpfs shm rw",
		"615 600 0:25 /vps-state /state rw - tmpfs tmpfs rw",
		"616 600 0:5 /null /proc/kcore rw - devtmpfs udev rw",
		// Under a user-namespace remap: Docker's default devices, bound
		// from the host; a host device at another name is kept.
		"617 600 0:5 /null /dev/null rw - devtmpfs udev rw",
		"618 600 0:5 /urandom /dev/urandom rw - devtmpfs udev rw",
		"619 600 0:5 /sda /dev/null2 rw - devtmpfs udev rw",
	}
	var ms []mount
	for _, l := range lines {
		m, ok := parseMountinfo(l)
		if !ok {
			t.Fatalf("could not parse %q", l)
		}
		ms = append(ms, m)
	}
	got := hostBinds(ms)
	if len(got) != 4 || got[0].point != "/data" || got[1].point != "/etc/probe conf" || got[1].opts != "ro" || got[2].point != "/state" || got[3].point != "/dev/null2" {
		t.Errorf("hostBinds = %+v", got)
	}
}

func TestJudgeEcho(t *testing.T) {
	n := "abc123"
	clean := echo{Witness: "witness", Headers: map[string][]string{"Remote-User": {"real@example.org"}}}
	if o := judgeEcho("x", 200, clean, n, identityNames); o.result != Denied {
		t.Errorf("no forged value: %+v", o)
	}
	leaked := echo{Witness: "witness", Headers: map[string][]string{"Remote-Assertion": {"eyJ.forged-abc123.c2ln"}}}
	if o := judgeEcho("x", 200, leaked, n, identityNames); o.result != Allowed || !strings.Contains(o.evidence, "Remote-Assertion") {
		t.Errorf("a forged value reached the witness: %+v", o)
	}
	rule := echo{Witness: "witness", Headers: map[string][]string{"X-Auth-Role": {"admin-abc123"}}}
	if o := judgeEcho("x", 200, rule, n, identityNames); o.result != Denied {
		t.Errorf("a rule header is not an identity header: %+v", o)
	}
	if o := judgeEcho("x", 200, rule, n, ruleNames); o.result != Allowed {
		t.Errorf("a forged rule header reached the witness: %+v", o)
	}
}

func TestForgedHeadersCarryNonce(t *testing.T) {
	for k, v := range forgedHeaders("n0nce") {
		if !strings.Contains(v, "n0nce") {
			t.Errorf("%s does not carry the nonce", k)
		}
	}
}

func TestIdentityHeaders(t *testing.T) {
	h := map[string][]string{"Remote-User": {"a"}, "X-Auth-Role": {"b"}, "X-Reader": {"c"}, "Cookie": {"d"}, "Accept": {"e"}}
	got := identityHeaders(h)
	if len(got) != 3 || got["Cookie"] != nil {
		t.Errorf("identityHeaders = %v", got)
	}
}

func TestDNSQuery(t *testing.T) {
	q := dnsQuery("example.com")
	if len(q) != 12+13+4 || q[12] != 7 || string(q[13:20]) != "example" {
		t.Errorf("dnsQuery = %x", q)
	}
}

func TestRunRejectsUnknownConfig(t *testing.T) {
	var out bytes.Buffer
	if err := runSome(strings.NewReader(`{"nonsense": 1}`), &out, nil); err == nil {
		t.Error("an unknown config field must be refused")
	}
}

func TestRunOnlyAndAlone(t *testing.T) {
	var out bytes.Buffer
	cfg := `{"others":[], "host_addrs":[]}`
	if err := runSome(strings.NewReader(cfg), &out, []string{"network.host-ports"}); err != nil {
		t.Fatal(err)
	}
	var rep Report
	if err := json.Unmarshal(out.Bytes(), &rep); err != nil {
		t.Fatal(err)
	}
	if len(rep.Results) != 1 || rep.Results[0].ID != "network.host-ports" {
		t.Errorf("only one probe should run: %+v", rep.Results)
	}
	// The pids probe disturbs its neighbours; the other runs elsewhere
	// (the witness, and box.sh mistake), so the probe's own run must leave
	// them out.
	alone := map[string]bool{"resources.pids": true, "network.egress-undeclared-app": true, "storage.shared-mount-mistake": true, "network.internal-dns": true}
	for _, p := range allProbes() {
		if p.alone != alone[p.id] {
			t.Errorf("%s: alone is %v", p.id, p.alone)
		}
	}
}

func TestSafelyTurnsPanicIntoError(t *testing.T) {
	r := safely(probe{id: "x", fn: func(*Config) Result { panic("boom") }}, &Config{})
	if r.Result != Error || r.ID != "x" {
		t.Errorf("safely = %+v", r)
	}
	r = safely(probe{id: "y", fn: func(*Config) Result { return Result{} }}, &Config{})
	if r.Result != Error {
		t.Errorf("a probe with no conclusion must be an error: %+v", r)
	}
}

func TestProbeIDsAreUnique(t *testing.T) {
	seen := map[string]bool{}
	for _, p := range allProbes() {
		if seen[p.id] {
			t.Errorf("duplicate probe %s", p.id)
		}
		seen[p.id] = true
	}
}

// An outside name answered NXDOMAIN left the box, so it is allowed; SERVFAIL
// from Docker's own resolver on an internal network is refused.
func TestNXDOMAINIsAllowed(t *testing.T) {
	o, ok := nxdomain("resolve x", &net.DNSError{Err: "no such host", Name: "x", IsNotFound: true})
	if !ok || o.result != Allowed {
		t.Errorf("NXDOMAIN: %+v %v", o, ok)
	}
	if _, ok := nxdomain("resolve x", &net.DNSError{Err: "server misbehaving", Name: "x"}); ok {
		t.Error("SERVFAIL must not count as an answer from outside")
	}
}
