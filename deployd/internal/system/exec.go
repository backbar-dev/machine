//go:build linux

// Package system is the engine's real host: vps-release for everything about
// releases, the docker CLI for Compose and containers, Caddy's admin API on
// its unix socket, curl inside Caddy's container for readiness, and the
// scaffold's notifier and lock helpers. Every program is run by absolute
// path with a fixed, minimal environment, never through a shell.
package system

import (
	"bytes"
	"context"
	"fmt"
	"io"
	"os/exec"
	"strings"
	"syscall"
	"time"
)

// PATH is the only search path any child sees.
const PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

// env is the environment of every child: nothing inherited from the caller
// (sudo has reset it already; this does not rely on that). Root runs code
// from the release (hooks, checkers): as in the shell wrapper, which
// exports it for everything it runs, nothing may write Python bytecode into
// a release, or vps-release verify finds the cache files as additions to its
// manifest. An entry in extra replaces the one here with the same name.
func env(dir string, extra ...string) []string {
	e := []string{"PATH=" + PATH, "HOME=/root", "LANG=C.UTF-8", "COMPOSE_PROJECT_NAME=deploy", "PYTHONDONTWRITEBYTECODE=1"}
	if dir != "" {
		// Compose names the project directory after PWD when it is the same
		// directory as the working one, so /opt/deploy stays /opt/deploy
		// rather than the release it points at.
		e = append(e, "PWD="+dir)
	}
	for _, x := range extra {
		k, _, _ := strings.Cut(x, "=")
		for i := 0; i < len(e); i++ {
			if strings.HasPrefix(e[i], k+"=") {
				e = append(e[:i], e[i+1:]...)
				i--
			}
		}
		e = append(e, x)
	}
	return e
}

// Runner runs programs.
type Runner struct {
	// Out receives the output a person should see in the deploy log.
	Out io.Writer
	// ProjectLauncher supplies the host Compose configuration to Stack and Gates.
	ProjectLauncher string
}

func (r *Runner) command(ctx context.Context, dir string, extraEnv []string, name string, args ...string) *exec.Cmd {
	if r.ProjectLauncher != "" && dir != "" && dir != "/" {
		args = append([]string{dir, name}, args...)
		name = r.ProjectLauncher
	}
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.Dir = dir
	cmd.Env = env(dir, extraEnv...)
	return cmd
}

// Output runs a program and returns its stdout. Stderr is returned in the
// error on failure.
func (r *Runner) Output(timeout time.Duration, dir string, extraEnv []string, name string, args ...string) ([]byte, error) {
	return r.output(timeout, dir, extraEnv, nil, name, args...)
}

// input is Output with something for the program to read.
func (r *Runner) input(timeout time.Duration, dir string, extraEnv []string, stdin []byte, name string, args ...string) ([]byte, error) {
	return r.output(timeout, dir, extraEnv, stdin, name, args...)
}

func (r *Runner) output(timeout time.Duration, dir string, extraEnv []string, stdin []byte, name string, args ...string) ([]byte, error) {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	cmd := r.command(ctx, dir, extraEnv, name, args...)
	if stdin != nil {
		cmd.Stdin = bytes.NewReader(stdin)
	}
	var out, errb bytes.Buffer
	cmd.Stdout = &out
	cmd.Stderr = &errb
	if r.Out != nil {
		// Progress lines (vps-release, compose) belong in the deploy log.
		cmd.Stderr = io.MultiWriter(&errb, r.Out)
	}
	err := cmd.Run()
	if err != nil {
		msg := strings.TrimSpace(errb.String())
		if len(msg) > 2000 {
			msg = msg[len(msg)-2000:]
		}
		return out.Bytes(), fmt.Errorf("%s %s: %w: %s", name, strings.Join(redact(args), " "), err, msg)
	}
	return out.Bytes(), nil
}

// Stream runs a program with its output going to the deploy log.
func (r *Runner) Stream(timeout time.Duration, dir string, extraEnv []string, stdin []byte, name string, args ...string) error {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	cmd := r.command(ctx, dir, extraEnv, name, args...)
	cmd.Stdout, cmd.Stderr = r.Out, r.Out
	if stdin != nil {
		cmd.Stdin = bytes.NewReader(stdin)
	}
	if err := cmd.Run(); err != nil {
		return fmt.Errorf("%s %s: %w", name, strings.Join(redact(args), " "), err)
	}
	return nil
}

// StreamAll is Stream for a program that starts others: at the limit all of
// them are killed. They are a process group of their own, so a terminal's Ctrl-C
// does not reach them.
func (r *Runner) StreamAll(timeout time.Duration, dir string, extraEnv []string, name string, args ...string) error {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	cmd := r.command(ctx, dir, extraEnv, name, args...)
	cmd.Stdout, cmd.Stderr = r.Out, r.Out
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	cmd.Cancel = func() error { return syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL) }
	cmd.WaitDelay = 10 * time.Second
	if err := cmd.Run(); err != nil {
		return fmt.Errorf("%s %s: %w", name, strings.Join(redact(args), " "), err)
	}
	return nil
}

// redact keeps header values out of error messages.
func redact(args []string) []string {
	out := make([]string, len(args))
	for i, a := range args {
		if i > 0 && args[i-1] == "-H" {
			k, _, _ := strings.Cut(a, ":")
			a = k + ": …"
		}
		out[i] = a
	}
	return out
}
