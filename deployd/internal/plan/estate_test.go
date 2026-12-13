package plan

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// Four servers' real app shapes (server-a to server-d), rendered by
// `docker compose config` from their server repos with
// dummy settings and then anonymised: app names, images, settings, volumes,
// aliases and private network names are replaced, and only the shape is kept
// (services, mounts, networks, limits, users, labels the scaffold reads).

func loadEstate(t *testing.T, name string) map[string]any {
	t.Helper()
	b, err := os.ReadFile(filepath.Join("testdata", "estate", name+".json"))
	if err != nil {
		t.Fatal(err)
	}
	var v map[string]any
	if err := json.Unmarshal(b, &v); err != nil {
		t.Fatal(err)
	}
	return v
}

func project(t *testing.T, v map[string]any) *Project {
	t.Helper()
	b, _ := json.Marshal(v)
	p, err := Parse(b, "/opt/deploy-releases/"+strings.Repeat("0", 40))
	if err != nil {
		t.Fatal(err)
	}
	return p
}

// bump gives every service a new image, and optionally a migration label.
func bump(v map[string]any, migration string) map[string]any {
	b, _ := json.Marshal(v)
	var out map[string]any
	_ = json.Unmarshal(b, &out)
	for _, raw := range out["services"].(map[string]any) {
		s := raw.(map[string]any)
		s["image"] = s["image"].(string) + "-next"
		if migration != "" {
			labels, _ := s["labels"].(map[string]any)
			if labels == nil {
				labels = map[string]any{}
			}
			labels[LabelMigration] = migration
			s["labels"] = labels
		}
	}
	return out
}

// labelOnly adds the migration label and leaves the images as they are.
func labelOnly(v map[string]any, migration string) map[string]any {
	out := bump(v, migration)
	for _, raw := range out["services"].(map[string]any) {
		s := raw.(map[string]any)
		s["image"] = strings.TrimSuffix(s["image"].(string), "-next")
	}
	return out
}

func TestEstatesPlanWithoutRefusalsAndHoldUndeclaredImages(t *testing.T) {
	for _, name := range []string{"server-a", "server-b", "server-c", "server-d"} {
		t.Run(name, func(t *testing.T) {
			v := loadEstate(t, name)
			cur := project(t, v)
			if r := Build(nil, cur, Inputs{}).Refusals; len(r) != 0 {
				t.Fatalf("the estate as it is would be refused: %v", r)
			}
			p := Build(cur, project(t, bump(v, "")), Inputs{From: "a", To: "b"})
			if len(p.Refusals) != 0 {
				t.Fatalf("an image bump would be refused: %v", p.Refusals)
			}
			for _, c := range p.Services {
				if c.Strategy != Recreate {
					t.Fatalf("%s: undeclared services keep the plain restart, got %s (%s)", c.Name, c.Strategy, c.Reason)
				}
			}
			if b := p.RollbackBlock(); !strings.Contains(b, "does not declare") {
				t.Fatalf("an undeclared image change must stay live and held: %q", b)
			}
		})
	}
}

func TestEstatesDeclaredNoneRollBackAndSwitchByDefault(t *testing.T) {
	for _, name := range []string{"server-a", "server-b", "server-c", "server-d"} {
		t.Run(name, func(t *testing.T) {
			v := loadEstate(t, name)
			declared := bump(v, "none")
			// The old release declares too, and only the images move.
			old := project(t, labelOnly(v, "none"))
			p := Build(old, project(t, declared), Inputs{From: "a", To: "b"})
			if len(p.Refusals) != 0 {
				t.Fatalf("refusals %v", p.Refusals)
			}
			if b := p.RollbackBlock(); b != "" {
				t.Fatalf("every service declares none, so a failure rolls back: %q", b)
			}
			eligible := 0
			for _, c := range p.Services {
				s := project(t, declared).Services[c.Name]
				shouldBe := !IsShared(c.Name) && len(s.Ports) == 0 && s.NetworkMode == ""
				if c.DefaultBlueGreen != shouldBe {
					t.Fatalf("%s: default switch %v, want %v", c.Name, c.DefaultBlueGreen, shouldBe)
				}
				if shouldBe {
					eligible++
				}
			}
			if eligible == 0 {
				t.Fatal("no service in the estate would be eligible")
			}
			t.Logf("%s: %d of %d services eligible for a switch without downtime", name, eligible, len(p.Services))
		})
	}
}

func TestEstatesIncompatibleHolds(t *testing.T) {
	v := loadEstate(t, "server-a")
	p := Build(project(t, v), project(t, bump(v, "incompatible")), Inputs{})
	if b := p.RollbackBlock(); !strings.Contains(b, "incompatible migration") {
		t.Fatalf("%q", b)
	}
}
