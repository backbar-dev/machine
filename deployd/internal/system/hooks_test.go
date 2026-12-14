//go:build linux

package system

import (
	"bytes"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

// Parity 4 (hooks): the environment, order and failure of the app deploy
// hooks against the shell wrapper's (vps-deploy.j2 13-21 for the
// environment, 383 for the project name, 796-806 for the loop). The shell
// runs each executable ./apps/*/deploy.sh in glob order from /opt/deploy,
// with PATH led by /usr/local/lib/vps-scaffold/bin (root's python3 that
// writes no bytecode), PYTHONDONTWRITEBYTECODE=1, COMPOSE_PROJECT_NAME=deploy
// and the deploy lock's fd 9 closed; a failing hook stops the loop.
func hookRelease(t *testing.T) (dir, out string) {
	t.Helper()
	dir = t.TempDir()
	out = filepath.Join(t.TempDir(), "hooks.log")
	write := func(rel, body string, mode os.FileMode) {
		p := filepath.Join(dir, rel)
		if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(p, []byte(body), mode); err != nil {
			t.Fatal(err)
		}
	}
	write("docker-compose.yml", "include:\n  - apps/alpha/docker-compose.yml\n  - apps/beta/docker-compose.yml\n  - apps/linked/docker-compose.yml\n", 0o644)
	hook := `#!/bin/sh
{
  echo "hook $(basename "$(dirname "$0")")"
  echo "PATH=$PATH"
  echo "PYTHONDONTWRITEBYTECODE=${PYTHONDONTWRITEBYTECODE:-}"
  echo "COMPOSE_PROJECT_NAME=${COMPOSE_PROJECT_NAME:-}"
  echo "PWD=$PWD"
  echo "cwd=$(pwd -P)"
  if [ -e /proc/self/fd/9 ]; then echo "fd9=open"; else echo "fd9=closed"; fi
  echo "python3=$(command -v python3)"
} >>` + out + "\n"
	write("apps/beta/deploy.sh", hook, 0o755)
	write("apps/alpha/deploy.sh", hook, 0o755)
	// Not in the include list: the engine does not run it (an intended
	// difference, docs/deploy-engine.md §4).
	write("apps/gamma/deploy.sh", hook, 0o755)
	// Not executable: neither path runs it.
	write("apps/delta/deploy.sh", hook, 0o644)
	// A symlinked hook: the engine runs only regular files (intended).
	write("apps/linked/real.sh", hook, 0o755)
	if err := os.Symlink("real.sh", filepath.Join(dir, "apps/linked/deploy.sh")); err != nil {
		t.Fatal(err)
	}
	return dir, out
}

func TestParityHookEnvironmentAndOrder(t *testing.T) {
	dir, out := hookRelease(t)
	bin := t.TempDir()
	if err := os.WriteFile(filepath.Join(bin, "python3"), []byte("#!/bin/sh\nexit 0\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	// fd 9 open in this process, as the deploy lock is in the wrapper: a
	// hook must not inherit it.
	f, err := os.OpenFile(filepath.Join(t.TempDir(), "lock"), os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	h := &Host{R: &Runner{Out: &bytes.Buffer{}}, ScaffoldBin: bin}
	if err := h.RunHooks(dir, map[string]bool{}); err != nil {
		t.Fatal(err)
	}
	b, err := os.ReadFile(out)
	if err != nil {
		t.Fatal(err)
	}
	got := string(b)
	if strings.Count(got, "hook ") != 2 || strings.Index(got, "hook alpha") > strings.Index(got, "hook beta") {
		t.Fatalf("want alpha then beta, and no other hook:\n%s", got)
	}
	for _, want := range []string{
		"PATH=" + bin + ":" + PATH + "\n",
		"PYTHONDONTWRITEBYTECODE=1\n",
		"COMPOSE_PROJECT_NAME=deploy\n",
		"PWD=" + dir + "\n",
		"fd9=closed\n",
		"python3=" + bin + "/python3\n",
	} {
		if !strings.Contains(got, want) {
			t.Fatalf("the hooks did not see %q:\n%s", want, got)
		}
	}
	if real, _ := filepath.EvalSymlinks(dir); !strings.Contains(got, "cwd="+real+"\n") {
		t.Fatalf("the hooks did not run from the release:\n%s", got)
	}
	// Without root's python3 on the host, PATH is the fixed one.
	_ = os.Remove(out)
	h.ScaffoldBin = filepath.Join(bin, "absent")
	if err := h.RunHooks(dir, nil); err != nil {
		t.Fatal(err)
	}
	if b, _ := os.ReadFile(out); !strings.Contains(string(b), "PATH="+PATH+"\n") {
		t.Fatalf("PATH without the helper:\n%s", b)
	}
}

// A held app's hook is skipped (SH:799-801), and a failing hook stops the
// loop with an error, so the hooks after it do not run (SH:804 under set -e).
func TestParityHookSkipAndFailure(t *testing.T) {
	dir, out := hookRelease(t)
	h := &Host{R: &Runner{Out: &bytes.Buffer{}}}
	if err := h.RunHooks(dir, map[string]bool{"alpha": true}); err != nil {
		t.Fatal(err)
	}
	if b, _ := os.ReadFile(out); strings.Contains(string(b), "hook alpha") || !strings.Contains(string(b), "hook beta") {
		t.Fatalf("the held app's hook ran, or the other did not:\n%s", b)
	}
	_ = os.Remove(out)
	if err := os.WriteFile(filepath.Join(dir, "apps/alpha/deploy.sh"), []byte("#!/bin/sh\nexit 3\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := h.RunHooks(dir, nil); err == nil {
		t.Fatal("a failing hook did not fail")
	}
	if b, _ := os.ReadFile(out); strings.Contains(string(b), "hook beta") {
		t.Fatalf("a hook ran after one that failed:\n%s", b)
	}
}

// A hook that runs Python from the release writes no __pycache__ there, so
// vps-release verify still passes (the reason for SH:14-17).
func TestParityHookWritesNoBytecode(t *testing.T) {
	py, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("no python3 on this machine")
	}
	dir := t.TempDir()
	if err := os.MkdirAll(filepath.Join(dir, "apps/alpha"), 0o755); err != nil {
		t.Fatal(err)
	}
	_ = os.WriteFile(filepath.Join(dir, "docker-compose.yml"), []byte("include:\n  - apps/alpha/docker-compose.yml\n"), 0o644)
	_ = os.WriteFile(filepath.Join(dir, "apps/alpha/helper.py"), []byte("X = 1\n"), 0o644)
	hook := "#!/bin/sh\ncd \"$(dirname \"$0\")\" && " + py + " -c 'import helper'\n"
	if err := os.WriteFile(filepath.Join(dir, "apps/alpha/deploy.sh"), []byte(hook), 0o755); err != nil {
		t.Fatal(err)
	}
	h := &Host{R: &Runner{Out: &bytes.Buffer{}}}
	if err := h.RunHooks(dir, nil); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(dir, "apps/alpha/__pycache__")); err == nil {
		t.Fatal("a hook that imported a module from the release wrote __pycache__ into it")
	}
}

// An entry the caller passes replaces the fixed one of the same name.
func TestEnvExtraReplaces(t *testing.T) {
	e := env("/x", "PATH=/a:/b", "EXTRA=1")
	n := 0
	for _, v := range e {
		if strings.HasPrefix(v, "PATH=") {
			n++
			if v != "PATH=/a:/b" {
				t.Fatalf("PATH %q", v)
			}
		}
	}
	if n != 1 || e[len(e)-1] != "EXTRA=1" {
		t.Fatalf("env %v", e)
	}
}

// Parity 7: the last-deployed record, as the shell's record_deployed
// (vps-deploy.j2 195-207): the state directory 0700 even when it existed
// wider, the record 0600 with a newline, no .tmp left, and auto-deploy's
// retry record removed. (The engine clears the bring-up marker itself,
// journal.ClearConverge, just before it records.)
func TestParityRecordDeployed(t *testing.T) {
	state := filepath.Join(t.TempDir(), "vps-deploy")
	if err := os.MkdirAll(state, 0o755); err != nil {
		t.Fatal(err)
	}
	_ = os.WriteFile(filepath.Join(state, "auto-retry"), []byte("x y\n"), 0o600)
	_ = os.WriteFile(filepath.Join(state, "last-deployed.tmp"), []byte("stale"), 0o644)
	x := &Releases{State: state}
	c := strings.Repeat("c", 40)
	if err := x.RecordDeployed(c); err != nil {
		t.Fatal(err)
	}
	if fi, _ := os.Stat(state); fi.Mode().Perm() != 0o700 {
		t.Fatalf("state directory %v", fi.Mode())
	}
	fi, err := os.Stat(filepath.Join(state, "last-deployed"))
	if err != nil || fi.Mode().Perm() != 0o600 {
		t.Fatalf("record %v %v", fi, err)
	}
	if b, _ := os.ReadFile(filepath.Join(state, "last-deployed")); string(b) != c+"\n" {
		t.Fatalf("record %q", b)
	}
	for _, gone := range []string{"last-deployed.tmp", "auto-retry"} {
		if _, err := os.Stat(filepath.Join(state, gone)); err == nil {
			t.Fatalf("%s is still there", gone)
		}
	}
	if x.LastDeployed() != c {
		t.Fatalf("read back %q", x.LastDeployed())
	}
	if err := x.RecordDeployed("not-a-commit"); err == nil {
		t.Fatal("a malformed commit was recorded")
	}
}
