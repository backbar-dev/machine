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

// bump gives every service a new image.
func bump(v map[string]any) map[string]any {
	b, _ := json.Marshal(v)
	var out map[string]any
	_ = json.Unmarshal(b, &out)
	for _, raw := range out["services"].(map[string]any) {
		s := raw.(map[string]any)
		s["image"] = s["image"].(string) + "-next"
	}
	return out
}

func TestEstatesPlanWithoutRefusalsAndHoldChangedImages(t *testing.T) {
	for _, name := range []string{"server-a", "server-b", "server-c", "server-d"} {
		t.Run(name, func(t *testing.T) {
			v := loadEstate(t, name)
			cur := project(t, v)
			if r := Build(nil, cur, Inputs{}).Refusals; len(r) != 0 {
				t.Fatalf("the estate as it is would be refused: %v", r)
			}
			p := Build(cur, project(t, bump(v)), Inputs{From: "a", To: "b"})
			if len(p.Refusals) != 0 {
				t.Fatalf("an image bump would be refused: %v", p.Refusals)
			}
			for _, c := range p.Services {
				if c.Strategy != Recreate {
					t.Fatalf("%s: a service without evidence keeps the plain restart, got %s (%s)", c.Name, c.Strategy, c.Reason)
				}
			}
			if b := p.RollbackBlock(); !strings.Contains(b, "nothing shows") {
				t.Fatalf("without evidence, an image change must stay live and held: %q", b)
			}
		})
	}
}

// Once the engine has found that two versions share their data, every service
// that can be is switched without downtime, and a failure rolls back.
func TestEstatesRollBackAndSwitchOnEvidence(t *testing.T) {
	for _, name := range []string{"server-a", "server-b", "server-c", "server-d"} {
		t.Run(name, func(t *testing.T) {
			v := loadEstate(t, name)
			cur := project(t, bump(v))
			p := Build(project(t, v), cur, Inputs{From: "a", To: "b"})
			eligible := 0
			for i := range p.Services {
				c := &p.Services[i]
				s := cur.Services[c.Name]
				c.ShareData(s, false, false)
				shouldBe := !IsShared(c.Name) && len(s.Ports) == 0 && s.NetworkMode == ""
				if c.DefaultBlueGreen != shouldBe {
					t.Fatalf("%s: default switch %v, want %v", c.Name, c.DefaultBlueGreen, shouldBe)
				}
				if shouldBe {
					eligible++
				}
			}
			if b := p.RollbackBlock(); b != "" || eligible == 0 {
				t.Fatalf("%d eligible, block %q", eligible, b)
			}
		})
	}
}
