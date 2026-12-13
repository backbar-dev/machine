//go:build linux

package system

import (
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/backbar-dev/machine/deployd/internal/engine"
)

// Exercise the real Stack and Gates adapters. The launcher records the release
// selected for each call, including an up after the live link switches back.
func TestComposeProjectFollowsTheRelease(t *testing.T) {
	root := t.TempDir()
	launcher, docker := filepath.Join(root, "launcher"), filepath.Join(root, "docker")
	for file, body := range map[string]string{
		launcher: "#!/bin/sh\ncd \"$1\" || exit 1\nshift\nexport PROJECT_ROOT=$(pwd -P)\nexec \"$@\"\n",
		docker:   "#!/bin/sh\nprintf '%s %s\\n' \"$PROJECT_ROOT\" \"$*\" >>\"$(dirname \"$0\")/calls\"\n",
	} {
		if err := os.WriteFile(file, []byte(body), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	dir, old := filepath.Join(root, "new"), filepath.Join(root, "old")
	for _, d := range []string{dir, old} {
		if err := os.Mkdir(d, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	r := &Runner{Out: io.Discard, ProjectLauncher: launcher}
	s := &Stack{R: r, Docker: docker}
	g := &Gates{R: r, StackGateBin: docker}
	link := filepath.Join(root, "live")
	if err := os.Symlink(dir, link); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Config(dir); err != nil {
		t.Fatal(err)
	}
	if err := s.Pull(dir); err != nil {
		t.Fatal(err)
	}
	if _, err := g.Stack(dir); err != nil {
		t.Fatal(err)
	}
	if err := s.RunCandidate(dir, "web", "web-candidate", "test"); err != nil {
		t.Fatal(err)
	}
	if err := s.Up(link, engine.UpOptions{}); err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(link); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(old, link); err != nil {
		t.Fatal(err)
	}
	if err := s.Up(link, engine.UpOptions{}); err != nil {
		t.Fatal(err)
	}
	calls, err := os.ReadFile(filepath.Join(root, "calls"))
	if err != nil {
		t.Fatal(err)
	}
	for _, call := range []string{dir + " compose config", dir + " compose pull", dir + " " + dir, dir + " compose run", dir + " compose up", old + " compose up"} {
		if !strings.Contains(string(calls), call) {
			t.Errorf("missing %q in %s", call, calls)
		}
	}
}
