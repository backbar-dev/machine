package plan

import (
	"strings"
	"testing"
	"time"
)

const oldCfg = `{"services":{
 "web":{"image":"web@sha256:01","user":"65532:65532","read_only":true,"cap_drop":["ALL"],"mem_limit":"134217728","pids_limit":128,
   "volumes":[{"type":"bind","source":"/opt/deploy-releases/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/apps/web/conf","target":"/conf","read_only":true},{"type":"volume","source":"web_data","target":"/data"}],
   "networks":{"web_proxy":null},"environment":{"PUBLIC_URL":"https://web","TOKEN":"s3cret"},
   "labels":{"vps-scaffold.deploy.strategy":"blue-green"}},
 "gone":{"image":"x"}}}`

const newCfg = `{"services":{
 "web":{"image":"web@sha256:02","user":"65532:65532","read_only":true,"cap_drop":["ALL"],"cap_add":["NET_BIND_SERVICE"],"mem_limit":"268435456","pids_limit":128,
   "volumes":[{"type":"bind","source":"/opt/deploy-releases/bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb/apps/web/conf","target":"/conf","read_only":true},{"type":"volume","source":"web_data","target":"/data"}],
   "networks":{"web_proxy":null,"web_db":null},"environment":{"PUBLIC_URL":"https://web","TOKEN":"n3w","NEW":"1"},
   "labels":{"vps-scaffold.deploy.strategy":"blue-green"}},
 "fresh":{"image":"y"}}}`

func build(t *testing.T, in Inputs) *Plan {
	t.Helper()
	o, err := Parse([]byte(oldCfg), "/opt/deploy-releases/"+strings.Repeat("a", 40))
	if err != nil {
		t.Fatal(err)
	}
	n, err := Parse([]byte(newCfg), "/opt/deploy-releases/"+strings.Repeat("b", 40))
	if err != nil {
		t.Fatal(err)
	}
	return Build(o, n, in)
}

func TestDiffNamesEverythingAndNoValues(t *testing.T) {
	p := build(t, Inputs{From: "a", To: "b", ChangedPaths: []string{"apps/web/conf/site.toml", "apps/x/deploy.sh"},
		OldRoutes: []string{"web.{$DOMAIN} public /"}, NewRoutes: []string{"web.{$DOMAIN} groups staff"}})
	w := p.Service("web")
	if w.Strategy != StopFirst || w.DataBlock == "" || w.Change != "changed" {
		t.Fatalf("web %+v", w)
	}
	if w.Image.To != "web@sha256:02" || w.MemLimit.To != "268435456" || strings.Join(w.CapAddAdded, ",") != "NET_BIND_SERVICE" {
		t.Fatalf("web %+v", w)
	}
	if strings.Join(w.NetworksAdded, ",") != "web_db" || strings.Join(w.EnvAdded, ",") != "NEW" || strings.Join(w.EnvChanged, ",") != "TOKEN" {
		t.Fatalf("web %+v", w)
	}
	if len(w.MountsAdded)+len(w.MountsRemoved) != 0 {
		t.Fatalf("the same repo file in two releases is the same mount: %+v", w)
	}
	if strings.Join(w.MountedFiles, ",") != "apps/web/conf" {
		t.Fatalf("web %+v", w)
	}
	if p.Service("gone").Strategy != Remove || p.Service("fresh").Strategy != Create {
		t.Fatalf("plan %+v", p.Services)
	}
	if strings.Join(p.HooksChanged, ",") != "apps/x/deploy.sh" || strings.Join(p.RoutesAdded, ",") != "web.{$DOMAIN} groups staff" || strings.Join(p.RoutesRemove, ",") != "web.{$DOMAIN} public /" {
		t.Fatalf("plan %+v", p)
	}
	txt := p.Text()
	for _, v := range []string{"s3cret", "n3w", "https://web"} {
		if strings.Contains(txt, v) {
			t.Fatalf("the plan text shows a value (%s):\n%s", v, txt)
		}
	}
	if !strings.Contains(txt, "settings changed: TOKEN") || !strings.Contains(txt, "route added") {
		t.Fatalf("text:\n%s", txt)
	}
}

func TestFirstSwitchRecreatesEverything(t *testing.T) {
	p := build(t, Inputs{FirstSwitch: true})
	if s := p.Service("web"); s.Strategy != Recreate || !strings.Contains(s.Reason, "first deploy") {
		t.Fatalf("web %+v", s)
	}
}

func TestChangedNetworkForcesStopFirst(t *testing.T) {
	p := build(t, Inputs{ChangedNetworks: map[string]bool{"web_db": true}})
	if s := p.Service("web"); s.Strategy != StopFirst || !s.OnChangedNetwork {
		t.Fatalf("web %+v", s)
	}
}

func TestUnchangedReleaseIsUnchanged(t *testing.T) {
	o, _ := Parse([]byte(oldCfg), "/opt/deploy-releases/"+strings.Repeat("a", 40))
	o2, _ := Parse([]byte(strings.ReplaceAll(oldCfg, strings.Repeat("a", 40), strings.Repeat("c", 40))), "/opt/deploy-releases/"+strings.Repeat("c", 40))
	p := Build(o, o2, Inputs{})
	if s := p.Service("web"); s.Strategy != Unchanged {
		t.Fatalf("moving to a new release directory alone is not a change: %+v", s)
	}
}

func TestIncludedApps(t *testing.T) {
	root := "include:\n  - scaffold/docker/caddy.base.yml\n  - .generated/caddy/networks.yml\n  - apps/web/docker-compose.yml\n" +
		"  # - apps/sample-app/docker-compose.yml\n  #- apps/old/docker-compose.yml\n  - apps/planka/docker-compose.yml   \n" +
		"  - apps/x/docker-compose.override.yml\n"
	got := IncludedApps([]byte(root))
	if len(got) != 2 || !got["web"] || !got["planka"] {
		t.Fatalf("included %v", got)
	}
}

func TestSharedCaddyTakesNoPerAppStrategy(t *testing.T) {
	o, _ := Parse([]byte(`{"services":{"caddy":{"image":"caddy@sha256:01"}}}`), "")
	n, _ := Parse([]byte(`{"services":{"caddy":{"image":"caddy@sha256:02","labels":{"vps-scaffold.deploy.strategy":"blue-green"}}}}`), "")
	p := Build(o, n, Inputs{})
	if s := p.Service("caddy"); s.Strategy != "refuse" || len(p.Refusals) != 1 {
		t.Fatalf("caddy %+v", s)
	}
	n2, _ := Parse([]byte(`{"services":{"caddy":{"image":"caddy@sha256:02"}}}`), "")
	if s := Build(o, n2, Inputs{}).Service("caddy"); s.Strategy != Recreate {
		t.Fatalf("a plain caddy change is the stack's recreate: %+v", s)
	}
}

// M2 and M7: what could stand in for another container, or reach Caddy's
// admin socket, is refused.
func TestStandInsAndSharedNamespacesRefused(t *testing.T) {
	cases := map[string]string{
		`"hostname":"api"`:                           "hostname",
		`"container_name":"web-candidate"`:           "container_name",
		`"networks":{"web_proxy":{"aliases":["x"]}}`: "proxy network",
		`"pid":"service:caddy"`:                      "namespace",
		`"ipc":"container:deploy-caddy-1"`:           "namespace",
		`"volumes_from":["caddy"]`:                   "volumes_from",
		`"user":"65531:65531"`:                       "uid 65531",
	}
	for field, want := range cases {
		cfg := `{"services":{"web":{"image":"w",` + field + `},"api":{"image":"a"}}}`
		n, err := Parse([]byte(cfg), "")
		if err != nil {
			t.Fatalf("%s: %v", field, err)
		}
		p := Build(nil, n, Inputs{})
		if !strings.Contains(strings.Join(p.Refusals, "|"), want) {
			t.Fatalf("%s: refusals %v", field, p.Refusals)
		}
	}
	ok, _ := Parse([]byte(`{"services":{"caddy":{"image":"c","user":"65531:65531"},"auth":{"image":"g","networks":{"planka_members":{"aliases":["auth-members"]}}}}}`), "")
	if r := Build(nil, ok, Inputs{}).Refusals; len(r) != 0 {
		t.Fatalf("Caddy's own uid and an alias off the proxy networks must pass: %v", r)
	}
}

// A service new in a release that mounts a volume the previous release had
// (a rename onto the old data) counts as an image change that nothing vouches for.
func TestNewServiceOnOldDataIsNotSafeToGoBackFrom(t *testing.T) {
	old, _ := Parse([]byte(`{"services":{"shop":{"image":"s@1","volumes":[{"type":"volume","source":"shop_data","target":"/data"}]}}}`), "")
	cur, _ := Parse([]byte(`{"services":{"store":{"image":"s@2","volumes":[{"type":"volume","source":"shop_data","target":"/data"}]}}}`), "")
	if b := Build(old, cur, Inputs{}).RollbackBlock(); !strings.Contains(b, "store") {
		t.Fatalf("%q", b)
	}
	renamed, _ := Parse([]byte(`{"services":{"store":{"image":"s@1","volumes":[{"type":"volume","source":"shop_data","target":"/data"}]}}}`), "")
	if b := Build(old, renamed, Inputs{}).RollbackBlock(); b != "" {
		t.Fatalf("the same image under a new name may go back: %q", b)
	}
	fresh, _ := Parse([]byte(`{"services":{"shop":{"image":"s@1","volumes":[{"type":"volume","source":"shop_data","target":"/data"}]},"new":{"image":"n@1","volumes":[{"type":"volume","source":"new_data","target":"/data"}]}}}`), "")
	if b := Build(old, fresh, Inputs{}).RollbackBlock(); b != "" {
		t.Fatalf("a new service on new data is safe to go back from: %q", b)
	}
}

func TestChangedNetworkRecreatesLocalPair(t *testing.T) {
	const raw = `{"services":{
      "notices":{"image":"example/web","networks":{"notices_egress":{},"notices_proxy":{}}, "labels":{"vps-scaffold.deploy.strategy":"stop-first"}},
      "egress-notices":{"image":"example/proxy","networks":{"notices_egress":{},"egress_out":{}}, "labels":{"vps-scaffold.local-listener":"abc"}},
      "other":{"image":"example/other","networks":{"other_proxy":{}}},
      "egress-other":{"image":"example/proxy","networks":{"other_egress":{},"egress_out":{}}}
    }}`
	cur, err := Parse([]byte(raw), "")
	if err != nil {
		t.Fatal(err)
	}
	// A restored project is compared with itself. First installation also
	// needs to include the new member if a network is being replaced.
	for _, old := range []*Project{nil, cur} {
		for _, net := range []string{"notices_proxy", "notices_egress", "egress_out", "other_proxy"} {
			p := Build(old, cur, Inputs{ChangedNetworks: map[string]bool{net: true}})
			for _, name := range []string{"notices", "egress-notices"} {
				got := p.Service(name)
				if got.OnChangedNetwork != (net != "other_proxy") || (got.OnChangedNetwork && got.Change == Unchanged) {
					t.Fatalf("network %s: %+v", net, got)
				}
			}
			if net == "egress_out" && p.Service("other").OnChangedNetwork {
				t.Fatal("ordinary outbound proxy pulled an unrelated web service into the restart")
			}
		}
	}
}

func TestStaleMountMarksItsServiceChanged(t *testing.T) {
	cur := &Project{Services: map[string]*Service{"web": {Name: "web", Image: "a", Raw: []byte("{}")}}}
	p := Build(cur, cur, Inputs{From: "a", To: "b", StaleMounts: map[string][]string{"web": {"apps/web/x"}}})
	if c := p.Service("web"); c.Change != "files" || c.Strategy == Unchanged {
		t.Fatalf("web is %s, %s", c.Change, c.Strategy)
	}
}

func TestImageChangeSinceAnotherBaseCounts(t *testing.T) {
	at := func(image string) *Project {
		return &Project{Services: map[string]*Service{"web": {Name: "web", Image: image, Raw: []byte("{}")}}}
	}
	p := Build(at("new"), at("new"), Inputs{From: "a", To: "b", OtherBases: []*Project{at("old")}})
	if p.RollbackBlock() == "" || len(p.OtherImages["web"]) != 1 {
		t.Fatalf("rollback block %q, other images %v", p.RollbackBlock(), p.OtherImages)
	}
	p = Build(at("new"), at("new"), Inputs{From: "a", To: "b", OtherBases: []*Project{at("new")}})
	if p.RollbackBlock() != "" {
		t.Fatalf("rollback block %q", p.RollbackBlock())
	}
}

func TestHealthTiming(t *testing.T) {
	p, err := Parse([]byte(`{"services":{"a":{"image":"a","healthcheck":{"interval":"1m30s","retries":5}},"b":{"image":"b","healthcheck":{"disable":true}}}}`), "/")
	if err != nil {
		t.Fatal(err)
	}
	image := Health{Test: true, Interval: time.Second, StartPeriod: 3 * time.Minute, Retries: 2}
	if got, want := p.Services["a"].Health.Over(image), (Health{true, 90 * time.Second, 30 * time.Second, 3 * time.Minute, 5}); got != want {
		t.Fatalf("%+v", got)
	}
	if !p.Services["b"].HealthOff {
		t.Fatal("the health check is not off")
	}
}

// A service that mounts the whole release has every file of it.
func TestAMountOfTheWholeReleaseHoldsEveryFile(t *testing.T) {
	in := func(commit string) *Project {
		p, err := Parse([]byte(`{"services":{"web":{"image":"web@sha256:01","volumes":[{"type":"bind","source":"/opt/deploy-releases/`+commit+`","target":"/repo"}]}}}`), "/opt/deploy-releases/"+commit)
		if err != nil {
			t.Fatal(err)
		}
		return p
	}
	a, b := in(strings.Repeat("a", 40)), in(strings.Repeat("b", 40))
	for changed, want := range map[string]string{"README.md": "files", "": Unchanged} {
		var paths []string
		if changed != "" {
			paths = []string{changed}
		}
		if c := Build(a, b, Inputs{From: "a", To: "b", ChangedPaths: paths}).Service("web"); c.Change != want || len(c.MountsAdded)+len(c.MountsRemoved) != 0 {
			t.Fatalf("%q: %+v", changed, c)
		}
	}
}
