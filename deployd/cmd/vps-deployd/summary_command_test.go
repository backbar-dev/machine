//go:build linux

package main

import (
	"bytes"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"syscall"
	"testing"
)

func TestStatusSummaryCommand(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("the command test needs root to isolate the journal in a chroot")
	}

	root := t.TempDir()
	if err := os.Chmod(root, 0o755); err != nil {
		t.Fatal(err)
	}
	const program = "/vps-deployd"
	binary := filepath.Join(root, program)
	build := exec.Command("go", "build", "-buildvcs=false", "-o", binary, ".")
	build.Env = append(os.Environ(), "CGO_ENABLED=0", "GOOS=linux", "GOARCH="+runtime.GOARCH)
	if output, err := build.CombinedOutput(); err != nil {
		t.Fatalf("build vps-deployd: %v\n%s", err, output)
	}
	if err := os.Chmod(binary, 0o755); err != nil {
		t.Fatal(err)
	}

	dir := filepath.Join(root, journalDir)
	const journalMode = 0o750
	if err := os.MkdirAll(dir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(dir, journalMode); err != nil {
		t.Fatal(err)
	}
	const record = `{"schema":1,"seq":1,"updated":"2026-12-20T12:00:00Z","action":"auto","state":"committed","exit_code":4,"precheck_held":["records"],"outcome":"journal detail"}`
	if err := os.WriteFile(filepath.Join(dir, "20261220T120000Z-00000001.json"), []byte(record), 0o600); err != nil {
		t.Fatal(err)
	}

	runSummary := func(t *testing.T, credential *syscall.Credential) (string, string, error) {
		t.Helper()
		cmd := exec.Command(program, "status", "--summary")
		cmd.Dir = "/"
		cmd.SysProcAttr = &syscall.SysProcAttr{Chroot: root, Credential: credential}
		var stdout, stderr bytes.Buffer
		cmd.Stdout, cmd.Stderr = &stdout, &stderr
		err := cmd.Run()
		if errors.Is(err, syscall.EPERM) {
			t.Skipf("cannot start the command in the isolated root: %v", err)
		}
		return stdout.String(), stderr.String(), err
	}

	t.Run("root", func(t *testing.T) {
		const want = `{"schema":1,"updated":"2026-12-20T12:00:00Z","action":"auto","state":"committed","exit_code":4,"precheck_held":["records"]}` + "\n"
		stdout, stderr, err := runSummary(t, nil)
		if err != nil || stdout != want || stderr != "" {
			t.Fatalf("status --summary: %v, stdout %q, stderr %q", err, stdout, stderr)
		}
		info, err := os.Stat(dir)
		if err != nil {
			t.Fatal(err)
		}
		if mode := info.Mode().Perm(); mode != journalMode {
			t.Fatalf("journal directory mode = %04o, want %04o", mode, journalMode)
		}
	})

	t.Run("non-root", func(t *testing.T) {
		const want = "vps-deployd: must run as root (sudo vps-deploy)\n"
		stdout, stderr, err := runSummary(t, &syscall.Credential{Uid: 65534, Gid: 65534})
		var exit *exec.ExitError
		if !errors.As(err, &exit) || exit.ExitCode() != 1 || stdout != "" || stderr != want {
			t.Fatalf("status --summary as non-root: %v, stdout %q, stderr %q", err, stdout, stderr)
		}
	})
}
