package engine

import (
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"testing"

	"github.com/backbar-dev/machine/deployd/internal/plan"
)

// machineInit knows the two inits by their exact form, so a change to either
// script that writes one has to be made there too.
func TestMachineInitKnowsWhatMachineWrites(t *testing.T) {
	repo, err := filepath.Abs("../../..")
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	write := func(name, text string) {
		p := filepath.Join(dir, name)
		if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(p, []byte(text), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	run := func(args ...string) {
		if out, err := exec.Command("python3", args...).CombinedOutput(); err != nil {
			t.Fatalf("%v: %v\n%s", args, err, out)
		}
	}
	write("apps/my_notes/docker-compose.yml", "services:\n  my_notes:\n    image: example/notes:1\n    user: \"65532:65532\"\n    volumes:\n      - my_notes_data:/data\n      - my_notes_cache:/cache\nvolumes:\n  my_notes_data:\n  my_notes_cache:\n")
	write("apps/my_notes/my_notes.caddy", "# scaffold-app-uid -- a test\nnotes.example.org {\n\trespond 200\n}\n")
	write("docker-compose.yml", "include:\n  - apps/my_notes/docker-compose.yml\n")
	run("-I", filepath.Join(repo, "docker/render-app-uids.py"), dir, filepath.Join(dir, "out"), "my_notes")
	run(filepath.Join(repo, "scripts/server/register-app.py"), "--root", dir, filepath.Join(repo, "scripts/tests/fixtures/handover-uptime-kuma.yaml"))

	for name, file := range map[string]string{"my_notes-uid-init": "out/app-users.yml", "uptime-kuma--init": "apps/uptime-kuma/docker-compose.yml"} {
		b, err := os.ReadFile(filepath.Join(dir, file))
		if err != nil {
			t.Fatal(err)
		}
		_, own, _ := strings.Cut(string(b), "\n  "+name+":\n")
		if own == "" {
			t.Fatalf("no %s in %s", name, b)
		}
		one := func(key string) string {
			m := regexp.MustCompile(`(?m)^    ` + key + `: (.*)$`).FindStringSubmatch(own)
			if m == nil {
				return ""
			}
			return m[1]
		}
		s := &plan.Service{Image: one("image"), NetworkMode: one("network_mode"), Mounts: []plan.Mount{{Type: "volume"}}}
		key, words := "command", &s.Command
		if strings.HasSuffix(name, "--init") {
			key, words = "entrypoint", &s.Entrypoint
		}
		if err := json.Unmarshal([]byte(one(key)), words); err != nil {
			t.Fatalf("%s: %v in %s", name, err, own)
		}
		if !machineInit(name, s) {
			t.Errorf("%s is not known: %+v", name, s)
		}
	}
}
