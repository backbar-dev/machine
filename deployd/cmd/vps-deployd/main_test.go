//go:build linux

package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/backbar-dev/machine/deployd/internal/engine"
)

// Parity 8: the deploy lock. The shell takes /run/vps-deploy.lock with
// flock -w 1800 and exits 1 with nothing changed when the wait runs out
// (vps-deploy.j2 386-390); the engine takes the same file. Its mode is 0600
// where the shell's is 0644 (intended: no other account may hold it), and it
// is close-on-exec, so no hook inherits it (the shell closes fd 9 for each
// hook, 804).
func TestParityDeployLock(t *testing.T) {
	path := filepath.Join(t.TempDir(), "vps-deploy.lock")
	lf, code := takeLock(path, time.Second)
	if lf == nil || code != engine.ExitOK {
		t.Fatalf("a free lock was not taken: %d", code)
	}
	fi, err := os.Stat(path)
	if err != nil || fi.Mode().Perm() != 0o600 {
		t.Fatalf("lock file mode %v %v", fi.Mode(), err)
	}
	flags, _, errno := syscall.Syscall(syscall.SYS_FCNTL, lf.Fd(), syscall.F_GETFD, 0)
	if errno != 0 || flags&syscall.FD_CLOEXEC == 0 {
		t.Fatalf("the lock's descriptor is inherited by children (flags %x)", flags)
	}
	// A child process sees no descriptor beyond 0, 1 and 2.
	out, err := exec.Command("/bin/sh", "-c", "ls /proc/self/fd").Output()
	if err != nil {
		t.Fatal(err)
	}
	for _, fd := range strings.Fields(string(out)) {
		if fd != "0" && fd != "1" && fd != "2" && fd != "3" { // 3 is ls's own directory
			t.Fatalf("a child inherited fd %s: %q", fd, out)
		}
	}
	// A second deploy while the lock is held waits, then gives up with 1.
	start := time.Now()
	second, code := takeLock(path, time.Second)
	if second != nil || code != engine.ExitFailed {
		t.Fatalf("a second deploy took a held lock: %d", code)
	}
	if time.Since(start) < time.Second {
		t.Fatalf("the second deploy did not wait (%s)", time.Since(start))
	}
	// Once the first lets go, the next one takes it.
	lf.Close()
	third, code := takeLock(path, 3*time.Second)
	if third == nil || code != engine.ExitOK {
		t.Fatalf("a freed lock was not taken: %d", code)
	}
	third.Close()
}

func TestConfigKnowsAServerThatAwaitsItsDNS(t *testing.T) {
	was := awaitsDNS
	defer func() { awaitsDNS = was }()
	script, err := os.ReadFile("../../../ansible/roles/deploy-user/files/vps-dns-arrival")
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	awaitsDNS = nil
	for _, p := range was {
		if !strings.Contains(string(script), `ROOT / "`+p[1:]+`"`) {
			t.Fatalf("vps-dns-arrival does not use %s", p)
		}
		awaitsDNS = append(awaitsDNS, filepath.Join(dir, filepath.Base(p)))
	}
	if len(awaitsDNS) != 2 || config(os.Stdout).AwaitsDNS {
		t.Fatalf("%v: a server that awaits nothing", awaitsDNS)
	}
	for _, p := range awaitsDNS {
		if err := os.WriteFile(p, nil, 0o600); err != nil {
			t.Fatal(err)
		}
		if !config(os.Stdout).AwaitsDNS {
			t.Fatalf("%s is not read", p)
		}
		if err := os.Remove(p); err != nil {
			t.Fatal(err)
		}
	}
}
