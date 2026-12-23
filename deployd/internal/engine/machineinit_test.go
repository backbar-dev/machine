package engine

import (
	"os"
	"os/exec"
	"path/filepath"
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

	// As Compose prints them.
	const resolve = `import json, sys, yaml
s = yaml.safe_load(open(sys.argv[1]))["services"][sys.argv[2]]
s["volumes"] = [{"type": "volume", "source": v.split(":")[0], "target": v.split(":")[1], "volume": {}} for v in s["volumes"]]
s["labels"] = dict(l.split("=", 1) for l in s["labels"])
s.setdefault("command", None); s.setdefault("entrypoint", None)
print(json.dumps({"services": {sys.argv[2]: s}}))`
	for name, file := range map[string]string{"my_notes-uid-init": "out/app-users.yml", "uptime-kuma--init": "apps/uptime-kuma/docker-compose.yml"} {
		b, err := exec.Command("python3", "-c", resolve, filepath.Join(dir, file), name).CombinedOutput()
		if err != nil {
			t.Fatalf("%v\n%s", err, b)
		}
		p, err := plan.Parse(b, "")
		if err != nil {
			t.Fatal(err)
		}
		if !machineInit(name, p.Services[name]) {
			t.Errorf("%s is not known: %s", name, b)
		}
	}
}
