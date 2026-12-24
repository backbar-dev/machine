//go:build linux

package snapshot

import (
	"bytes"
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

// The program that reads apps' databases runs with no rights over the server.
func TestTheHelperIsConfined(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("only root can confine it")
	}
	dir := t.TempDir()
	scratch, root, outside := filepath.Join(dir, "scratch"), filepath.Join(dir, "root"), filepath.Join(dir, "outside")
	for _, d := range []string{scratch, root} {
		if err := os.Mkdir(d, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.WriteFile(outside, []byte("root's"), 0o666); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(outside, 0o666); err != nil {
		t.Fatal(err)
	}
	if err := give(scratch); err != nil {
		t.Fatal(err)
	}
	cmd := confined(context.Background(), root, scratch, "/usr/bin/python3", "-I", "-c", `import os,sys
def refused(what, f):
    try:
        f()
    except OSError:
        return
    print("allowed:", what)
out = sys.argv[1]
if os.getuid() != 65534 or os.geteuid() != 65534 or os.getgid() != 65534 or os.getgroups():
    print("ids", os.getresuid(), os.getresgid(), os.getgroups())
refused("read outside", lambda: open(out))
refused("remove outside", lambda: os.remove(out))
refused("read /etc", lambda: os.listdir("/etc"))
refused("read /proc", lambda: os.listdir("/proc"))
refused("write /", lambda: open("/x", "w"))
refused("write /usr", lambda: open("/usr/x", "w"))
refused("become root", lambda: os.setuid(0))
refused("leave", lambda: os.chroot("."))
open("mine", "w").write("x")
print("pid", os.getpid(), sorted(os.listdir("/")) == sorted(set(os.listdir("/")) & {"usr", "lib", "lib64", "scratch"}))`, outside)
	cmd.Env = []string{"PATH=/usr/bin:/bin"}
	out, err := cmd.CombinedOutput()
	if err != nil || strings.TrimSpace(string(out)) != "pid 1 True" {
		t.Fatalf("%v\n%s", err, out)
	}
	if b, err := os.ReadFile(outside); err != nil || string(b) != "root's" {
		t.Fatalf("%q %v", b, err)
	}
	if _, err := os.Stat(filepath.Join(scratch, "mine")); err != nil {
		t.Fatal(err)
	}
	if ents, _ := os.ReadDir(root); len(ents) > 0 {
		t.Fatalf("a mount or a file was left behind: %v", ents)
	}
}

// The comparison itself runs there: a program that only the server can see is
// not found.
func TestTheComparisonIsConfined(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("only root can confine it")
	}
	s, vols := setUp(t)
	m := take(t, s, vols)
	if _, err := s.Changes(m.ID); err != nil {
		t.Fatal(err)
	}
	s.Python = filepath.Join(t.TempDir(), "python3")
	if err := os.WriteFile(s.Python, []byte("#!/bin/sh\necho '{}'\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Changes(m.ID); err == nil {
		t.Fatal("the comparison ran a program from outside its view")
	}
}

// An app's file cannot make the comparison use up the server's memory.
func TestTheComparisonHasAMemoryLimit(t *testing.T) {
	cmd := exec.Command("python3", "-I", "-c", `import sys
exec(sys.stdin.read())
try:
    bytearray(1 << 30)
    print("allowed")
except MemoryError:
    print("refused")`)
	cmd.Dir, cmd.Stdin = t.TempDir(), bytes.NewReader(helper)
	if out, err := cmd.CombinedOutput(); err != nil || !strings.HasSuffix(string(out), "refused\n") {
		t.Fatalf("%v\n%s", err, out)
	}
}
