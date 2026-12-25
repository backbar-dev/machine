//go:build linux

package system

import (
	"bufio"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"

	"github.com/backbar-dev/machine/deployd/internal/engine"
)

// Gates runs the shell wrapper's per-app checks with the same helpers.
type Gates struct {
	R            *Runner
	PrecheckBin  string // /usr/local/sbin/vps-deploy-precheck
	StackGateBin string // /usr/local/sbin/vps-deploy-stack-gate
}

// Stack runs the stack gate the shell runs. Exit 0 passes; exit 1 is a
// refusal whose first line is "TITLE<TAB>WHY"; anything else, or a missing
// gate, means it could not run, and the deploy is refused (fail closed).
func (g *Gates) Stack(dir string) (*engine.StackRefusal, error) {
	if _, err := os.Stat(g.StackGateBin); err != nil {
		return nil, fmt.Errorf("%w: %s: %v", engine.ErrStackGateMissing, g.StackGateBin, err)
	}
	out, err := g.R.Output(10*time.Minute, dir, nil, g.StackGateBin, dir)
	if err == nil {
		return nil, nil
	}
	var ee interface{ ExitCode() int }
	if !errors.As(err, &ee) || ee.ExitCode() != 1 {
		return nil, err
	}
	head, rest, _ := strings.Cut(string(out), "\n")
	title, why, ok := strings.Cut(head, "\t")
	if !ok || strings.TrimSpace(title) == "" || strings.TrimSpace(why) == "" {
		return nil, fmt.Errorf("the stack gate refused the release without saying why")
	}
	return &engine.StackRefusal{Title: title, Why: why, Detail: strings.TrimSpace(rest)}, nil
}

var holdName = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`)

var childName = regexp.MustCompile(`^[a-z][a-z0-9-]{0,31}$`)

// A generated relay and a named service can exceed the ordinary limit.
// Recognise those names only in the hold for their own copy.
func heldService(app, service string) bool {
	child, own := strings.CutPrefix(service, app+"--")
	return holdName.MatchString(service) || (holdName.MatchString(app) &&
		(service == "egress-"+app || (own && childName.MatchString(child))))
}

// Declarations runs check-app-declarations.py from the release's own
// scaffold, as the shell does (#259), and without writing bytecode into the
// release (-I ignores PYTHONDONTWRITEBYTECODE) or loading any from it: exit 0 is clean, exit 1 lists the apps
// held back in a file read strictly, anything else refuses the deploy.
func (g *Gates) Declarations(checkerRoot, dir string) ([]engine.Hold, bool, error) {
	checker := filepath.Join(checkerRoot, "scaffold", "scripts", "server", "check-app-declarations.py")
	if _, err := os.Stat(checker); errors.Is(err, os.ErrNotExist) {
		return nil, false, nil
	}
	f, err := os.CreateTemp("/run", "vps-deployd.holds.")
	if err != nil {
		return nil, true, err
	}
	name := f.Name()
	f.Close()
	defer os.Remove(name)
	err = g.R.Stream(10*time.Minute, dir, nil, nil, "/usr/bin/python3", "-I", "-B", "-X", "pycache_prefix=/nonexistent", checker, "--root", dir, "--labels", "local", "--holds", name)
	if err == nil {
		return nil, true, nil
	}
	var ee interface{ ExitCode() int }
	if !errors.As(err, &ee) || ee.ExitCode() != 1 {
		return nil, true, err
	}
	b, err := os.ReadFile(name)
	if err != nil {
		return nil, true, err
	}
	var holds []engine.Hold
	sc := bufio.NewScanner(strings.NewReader(string(b)))
	for sc.Scan() {
		f := strings.SplitN(sc.Text(), "\t", 3)
		if len(f) != 3 || !holdName.MatchString(f[0]) || strings.TrimSpace(f[2]) == "" {
			return nil, true, fmt.Errorf("the hold list has a malformed line")
		}
		h := engine.Hold{App: f[0], Why: f[2]}
		for _, s := range strings.Fields(f[1]) {
			if !heldService(f[0], s) {
				return nil, true, fmt.Errorf("the hold list names a bad service")
			}
			h.Services = append(h.Services, s)
		}
		if len(h.Services) == 0 {
			return nil, true, fmt.Errorf("the hold list names no service for %s", f[0])
		}
		holds = append(holds, h)
	}
	if len(holds) == 0 {
		return nil, true, fmt.Errorf("the check held apps back but listed none")
	}
	return holds, true, nil
}

// Precheck runs vps-deploy-precheck from the release (#338), which prints
// the services to hold back.
func (g *Gates) Precheck(dir string, a engine.PrecheckArgs) ([]string, bool, error) {
	fi, err := os.Stat(g.PrecheckBin)
	if err != nil || fi.Mode()&0o111 == 0 {
		return nil, false, nil
	}
	args := []string{"--commit", a.Commit}
	if a.AllDue {
		args = append(args, "--all-due")
	}
	for _, s := range a.Force {
		args = append(args, "--force", s)
	}
	for _, s := range a.NetworkChanged {
		args = append(args, "--network-changed", s)
	}
	// A helper that does not know --skip exits with its usage error, which
	// refuses the deploy rather than run a held image.
	for _, s := range a.Skip {
		args = append(args, "--skip", s)
	}
	out, err := g.R.Output(30*time.Minute, dir, nil, g.PrecheckBin, args...)
	if err != nil {
		return nil, true, err
	}
	var held []string
	for _, l := range strings.Fields(string(out)) {
		if !holdName.MatchString(l) {
			return nil, true, fmt.Errorf("vps-deploy-precheck printed a bad service name")
		}
		held = append(held, l)
	}
	return held, true, nil
}
