package engine_test

import (
	"encoding/json"
	"maps"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/backbar-dev/machine/deployd/internal/appdata"
	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/fake"
)

// A one-shot service that mounts something of the release passes only if that
// is listed alike in every earlier release, and no link is part of it.
func TestAOneShotServiceIsComparedByWhatItMounts(t *testing.T) {
	const file = "apps/notes/m.sql"
	set := func(name, holds string) func(a, b *fake.Release) {
		return func(_, b *fake.Release) { b.Files[name] = holds }
	}
	link := func(name string) func(a, b *fake.Release) {
		return func(a, b *fake.Release) {
			a.Links = map[string]string{name: "../../shared/m.sql"}
			b.Links = a.Links
		}
	}
	waits := "so every automatic deploy of this server waits"
	for name, c := range map[string]struct {
		mount string
		set   func(a, b *fake.Release)
		says  string // "" when the update goes through
	}{
		"a file, and another changed":        {file, set("README.md", "2"), ""},
		"a file that changed":                {file, set(file, "2"), "mounted files have changed"},
		"a folder, and a file beside it":     {"apps/notes", set("apps/notes.md", "2"), ""},
		"a folder, and an older list":        {"apps/notes", set(".folders", B), ""},
		"a folder with a file that changed":  {"apps/notes", set(file, "2"), "mounted files have changed"},
		"a folder with a new file":           {"apps/notes", set("apps/notes/new", "1"), "mounted files have changed"},
		"a folder with a secret that is new": {"apps/notes", set("apps/notes/.env", "KEY=2"), "mounted files have changed"},
		"a secret that changed": {"apps/notes/.env", func(a, b *fake.Release) {
			a.Files["apps/notes/.env"], b.Files["apps/notes/.env"] = "KEY=1", "KEY=2"
		}, "mounted files have changed"},
		"the whole release":                {"", set("README.md", "2"), "mounted files have changed"},
		"the live link":                    {"/opt/deploy", set("README.md", "2"), "mounted files have changed"},
		"a file by the live link":          {"/opt/deploy/" + file, set(file, "2"), "mounted files have changed"},
		"an unusual path to the live link": {"/opt/../opt/deploy/", set("README.md", "2"), "mounted files have changed"},
		"all releases":                     {"/opt/deploy-releases", set("README.md", "2"), waits},
		"a release that it names":          {fake.Dir(A) + "/../" + C + "/" + file, set("README.md", "2"), waits},
		"the folder above them":            {"/opt", set("README.md", "2"), waits},
		"the whole server":                 {"/", set("README.md", "2"), waits},
		"a link":                           {"apps/notes/link.sql", link("apps/notes/link.sql"), waits},
		"a folder with a link in it":       {"apps/notes", link("apps/notes/sub/link.sql"), waits},
		"a file in a folder that is a link": {"linked/m.sql", func(a, b *fake.Release) {
			link("linked")(a, b)
			a.Files["linked/m.sql"], b.Files["linked/m.sql"] = "1", "1"
		}, waits},
		"something that is not there": {"apps/notes/none", set("README.md", "2"), "could not compare it"},
		"no list of the new files":    {file, set(".fail", B), "could not compare it"},
		"no list of the earlier ones": {file, set(".fail", A), "could not compare it"},
	} {
		t.Run(name, func(t *testing.T) {
			r := notesRig(t, fake.App{Version: 1})
			s := fake.Svc{Image: "tool@sha256:01", Mounts: []string{c.mount}, Volumes: r.h.S.Releases[fake.Dir(A)].Services["notes"].Volumes}
			besideNotes(r, "notes-migrate", s, s)
			a, b := r.h.S.Releases[fake.Dir(A)], r.h.S.Releases[fake.Dir(B)]
			a.Files, b.Files = maps.Clone(a.Files), maps.Clone(a.Files)
			a.Files[file], b.Files[file] = "1", "1"
			c.set(a, b)
			if of := b.Files[".fail"]; of != "" {
				delete(b.Files, ".fail")
				r.h.S.Fail["manifest:"+of] = true
			}
			if of := b.Files[".folders"]; of != "" {
				delete(b.Files, ".folders")
				r.h.S.Fail["folders:"+of] = true
			}
			r.h.Save()
			want := engine.ExitHeld
			if c.says == "" {
				want = engine.ExitOK
			}
			if code := r.run("auto"); code != want {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			if c.says != "" {
				r.alerted("- notes-migrate: it runs once before notes starts and can change the data, and ")
				r.alerted(c.says)
			}
		})
	}
}

// serverRig makes a host with the services of one of the four servers in the
// plan's test data. The first release runs, and the second is the same.
func serverRig(t *testing.T, name string) *rig {
	t.Helper()
	text, err := os.ReadFile(filepath.Join("..", "plan", "testdata", "estate", name+".json"))
	if err != nil {
		t.Fatal(err)
	}
	r := newRig(t)
	r.h.S.Containers, r.h.S.Dials, r.h.S.Hosts = map[string]*fake.Ctr{}, nil, map[string]string{}
	for _, commit := range []string{A, B} {
		var p struct{ Services map[string]map[string]any }
		if err := json.Unmarshal([]byte(strings.ReplaceAll(string(text), strings.Repeat("0", 40), commit)), &p); err != nil {
			t.Fatal(err)
		}
		rel := r.h.S.Releases[fake.Dir(commit)]
		rel.Files = map[string]string{".env": "DOMAIN=example.org\n"}
		rel.Services = map[string]fake.Svc{}
		for svc, raw := range p.Services {
			s := fake.Svc{Image: raw["image"].(string), Volumes: map[string]string{}, More: raw}
			vols, binds := map[string]string{}, map[string]string{}
			mounts, _ := raw["volumes"].([]any)
			for _, m := range mounts {
				v := m.(map[string]any)
				source, target := v["source"].(string), v["target"].(string)
				if v["type"] == "bind" {
					rel.Files[strings.TrimPrefix(source, fake.Dir(commit)+"/")] = "1"
					if v["read_only"] != true {
						binds[target] = source
					}
					continue
				}
				s.Volumes[target] = source
				if v["read_only"] != true {
					vols[target] = "deploy_" + source
				}
				fill(t, r.h.VolumePath("deploy_"+source))
			}
			rel.Services[svc] = s
			if commit == A {
				once := raw["network_mode"] == "none"
				r.h.S.Containers["deploy-"+svc+"-1"] = &fake.Ctr{Name: "deploy-" + svc + "-1", Service: svc, Image: s.Image, Running: !once, Ready: true, Volumes: vols, Binds: binds, From: fake.Dir(A)}
				r.h.S.Dials = append(r.h.S.Dials, svc+":8080")
			}
		}
		r.h.AddRelease(rel)
	}
	r.h.Save()
	return r
}

// Two of the four servers have an init that can write to a file of the
// release. A commit that changes the file waits for a person, whose deploy
// needs nothing but the ordinary command. No other commit waits.
func TestAnInitThatMountsAFileOfTheRelease(t *testing.T) {
	for server, init := range map[string]string{"server-a": "app11", "server-b": "app5", "server-c": "", "server-d": ""} {
		t.Run(server, func(t *testing.T) {
			r := serverRig(t, server)
			b := r.h.S.Releases[fake.Dir(B)]
			b.Files["README.md"] = "2"
			r.h.Save()
			if code := r.run("auto"); code != engine.ExitOK || len(r.h.S.Notifications) > 0 {
				t.Fatalf("exit %d, %q\n%s", code, r.h.S.Bodies, r.out)
			}
			if init == "" {
				return
			}
			r = serverRig(t, server)
			b = r.h.S.Releases[fake.Dir(B)]
			b.Files["apps/"+init+"/file2"] = "2"
			r.h.Save()
			if code := r.run("auto"); code != engine.ExitHeld || r.h.S.Link != fake.Dir(A) {
				t.Fatalf("exit %d, live %s\n%s", code, r.h.S.Link, r.out)
			}
			r.alerted("- " + init + ": it runs once before ")
			r.alerted("its image, settings or mounted files have changed")
			r.alerted("sudo vps-deploy")
			r.neverSays("--no-snapshot")
			if code := r.run("deploy"); code != engine.ExitOK || r.h.S.Link != fake.Dir(B) {
				t.Fatalf("exit %d, live %s\n%s", code, r.h.S.Link, r.out)
			}
			metas, _, err := r.engine().Snapshots.List()
			if err != nil || len(metas) != 1 || len(metas[0].Volumes) != 2 {
				t.Fatalf("%+v %v\n%s", metas, err, r.out)
			}
		})
	}
}

// The files of the live release count too, when a later deploy has made it live
// and has not completed. Here git shows no difference, because the file is a
// rendered secret.
func TestAOneShotServiceIsComparedByWhatItMountsInEveryRelease(t *testing.T) {
	for holds, want := range map[string]int{"KEY=1": engine.ExitOK, "KEY=2": engine.ExitHeld} {
		r := notesRig(t, fake.App{Version: 1})
		s := fake.Svc{Image: "tool@sha256:01", Mounts: []string{"apps/notes/.env"}, Volumes: r.h.S.Releases[fake.Dir(A)].Services["notes"].Volumes}
		besideNotes(r, "notes-migrate", s, s)
		a, b := r.h.S.Releases[fake.Dir(A)], r.h.S.Releases[fake.Dir(B)]
		a.Files, b.Files = maps.Clone(a.Files), maps.Clone(a.Files)
		a.Files["apps/notes/.env"], b.Files["apps/notes/.env"] = "KEY=1", holds
		c := *a
		c.Commit = C
		r.h.S.Releases[fake.Dir(C)] = &c
		r.h.S.Link, r.h.S.LastDeployed, r.h.S.Tip = fake.Dir(B), A, C
		r.h.S.Ancestors[C] = []string{A, B}
		r.h.Save()
		if code := r.run("auto"); code != want {
			t.Fatalf("%s: exit %d\n%s", holds, code, r.out)
		}
	}
}

// A folder of the server is data, and the engine cannot copy it.
func TestAFolderOfTheServerIsNotGivenUpUnsaid(t *testing.T) {
	r := notesRig(t, fake.App{Version: 1})
	a := fake.Svc{Image: "tool@sha256:01", Volumes: r.h.S.Releases[fake.Dir(A)].Services["notes"].Volumes}
	b := a
	b.Command = []string{"other"}
	besideNotes(r, "notes-migrate", a, b)
	r.h.S.Containers["deploy-notes-migrate-1"].Binds = map[string]string{"/srv": "/srv/notes"}
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitHeld || r.h.S.Link != fake.Dir(A) {
		t.Fatalf("exit %d, live %s\n%s", code, r.h.S.Link, r.out)
	}
	r.alerted("no snapshot of all the data of notes-migrate can be taken first: it writes to /srv")
}

// A sign-in gateway goes through by itself between two images that carry the
// same data fingerprint, on every server. The first image to carry one waits.
// On server-a the gateway shares a private network with an app that keeps data,
// so a person has to name the gateway there. On the others the ordinary command
// takes a snapshot.
func TestAGatewayOnEachServer(t *testing.T) {
	for server, named := range map[string]bool{"server-a": true, "server-b": false, "server-d": false} {
		for old, first := range map[string]bool{fake.Value("1"): false, "": true} {
			for _, action := range []string{"auto", "deploy"} {
				t.Run(server+" "+action+" from "+old, func(t *testing.T) {
					r := serverRig(t, server)
					b := r.h.S.Releases[fake.Dir(B)]
					s := b.Services["auth"]
					was := map[string]string{}
					if !first {
						was[appdata.LabelData] = old
					}
					now := s.Image + "ff"
					r.h.S.Apps = map[string]*fake.App{s.Image: {Labels: was}, now: {Labels: map[string]string{appdata.LabelData: fake.Value("1")}}}
					r.h.S.ImageIDs[now] = "sha256:next"
					s.More = maps.Clone(s.More)
					s.Image, s.More["image"] = now, now
					b.Services["auth"] = s
					r.h.Save()
					want := engine.ExitOK
					if first && (action == "auto" || named) {
						want = engine.ExitHeld
					}
					if code := r.run(action); code != want {
						t.Fatalf("exit %d\n%s", code, r.out)
					}
					if !first {
						if n := r.snapshots(); len(n) > 0 {
							t.Fatal(n)
						}
						return
					}
					if !named {
						if n := r.snapshots(); action == "deploy" && len(n) != 1 {
							t.Fatal(n)
						}
						return
					}
					r.alerted("it works with app12, which keeps data of its own")
					r.alerted("sudo vps-deploy --no-snapshot=" + B + ":auth")
					if code := r.engine().Run(engine.Options{Action: "deploy", NoSnapshot: B, NoSnapshotOf: []string{"auth"}}); code != engine.ExitOK {
						t.Fatalf("exit %d\n%s", code, r.out)
					}
				})
			}
		}
	}
}

// A folder of the release that a service writes to may hold data, which stays
// behind in the old release. A person's deploy is refused, and says so.
func TestAFolderOfTheReleaseMayHoldData(t *testing.T) {
	folder := fake.Dir(A) + "/apps/notes/data"
	oneShot := func(t *testing.T) *rig {
		r := notesRig(t, fake.App{Version: 1})
		a := fake.Svc{Image: "tool@sha256:01", Volumes: r.h.S.Releases[fake.Dir(A)].Services["notes"].Volumes}
		b := a
		b.Command = []string{"other"}
		besideNotes(r, "notes-migrate", a, b)
		r.h.S.Containers["deploy-notes-migrate-1"].Binds = map[string]string{"/m": folder}
		return r
	}
	app := func(t *testing.T) *rig {
		r := vendorRig(t, fake.App{Migrate: addColumn})
		r.h.S.Containers["deploy-notes-1"].Binds = map[string]string{"/m": folder}
		return r
	}
	holds := func(files map[string]string, links map[string]string) func(*rig) {
		return func(r *rig) {
			a := r.h.S.Releases[fake.Dir(A)]
			a.Files, a.Links = maps.Clone(a.Files), links
			maps.Copy(a.Files, files)
		}
	}
	for name, c := range map[string]struct {
		rig     func(*testing.T) *rig
		set     func(*rig)
		refused string
	}{
		"a one-shot, and nothing listed":       {oneShot, holds(nil, nil), "notes-migrate"},
		"a one-shot, and a folder of one file": {oneShot, holds(map[string]string{"apps/notes/data/.keep": ""}, nil), "notes-migrate"},
		"a one-shot, and a link":               {oneShot, holds(nil, map[string]string{"apps/notes/data": "/srv"}), "notes-migrate"},
		"a one-shot, and a file":               {oneShot, holds(map[string]string{"apps/notes/data": "1"}, nil), ""},
		"a one-shot, and no list": {oneShot, func(r *rig) {
			holds(map[string]string{"apps/notes/data": "1"}, nil)(r)
			r.h.S.Fail["manifest:"+A] = true
		}, "notes-migrate"},
		"a one-shot, and a file by the live link": {oneShot, func(r *rig) {
			holds(map[string]string{"apps/notes/data": "1"}, nil)(r)
			r.h.S.Containers["deploy-notes-migrate-1"].Binds["/m"] = "/opt/deploy/apps/notes/data"
		}, ""},
		"a one-shot, and the live link itself":     {oneShot, func(r *rig) { r.h.S.Containers["deploy-notes-migrate-1"].Binds["/m"] = "/opt/deploy" }, "notes-migrate"},
		"the app itself, and a folder of one file": {app, holds(map[string]string{"apps/notes/data/.keep": ""}, nil), "notes"},
		"the app itself, and a file":               {app, holds(map[string]string{"apps/notes/data": "1"}, nil), ""},
	} {
		t.Run(name, func(t *testing.T) {
			r := c.rig(t)
			c.set(r)
			r.h.Save()
			if code := r.run("auto"); code != engine.ExitHeld {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			want := engine.ExitOK
			if c.refused != "" {
				want = engine.ExitHeld
				r.alerted("--no-snapshot=" + B + ":" + c.refused)
			}
			if code := r.run("deploy"); code != want || len(r.snapshots()) != map[bool]int{true: 0, false: 1}[c.refused != ""] {
				t.Fatalf("exit %d, snapshots %v\n%s", code, r.snapshots(), r.out)
			}
			if c.refused != "" {
				r.alerted("no snapshot of all the data of " + c.refused + " can be taken first: it writes to /m, which is not an ordinary Docker volume")
			}
		})
	}
}

// Without its container, the earlier release says where the service wrote.
func TestAFolderOfTheReleaseMayHoldDataWithNoContainer(t *testing.T) {
	for name, want := range map[string]int{"it holds something": engine.ExitHeld, "it is empty": engine.ExitOK, "it is a file of the release": engine.ExitOK} {
		t.Run(name, func(t *testing.T) {
			r := notesRig(t, fake.App{Version: 1})
			a := fake.Svc{Image: "tool@sha256:01", Mounts: []string{"apps/notes/data"}, Volumes: r.h.S.Releases[fake.Dir(A)].Services["notes"].Volumes}
			b := a
			b.Command = []string{"other"}
			besideNotes(r, "notes-migrate", a, b)
			delete(r.h.S.Containers, "deploy-notes-migrate-1")
			r.h.S.Fail["holds:"+fake.Dir(A)+"/apps/notes/data"] = name != "it is empty"
			if name == "it is a file of the release" {
				r.h.S.Releases[fake.Dir(A)].Files["apps/notes/data"] = "1"
			}
			r.h.Save()
			if code := r.run("deploy"); code != want {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			if want == engine.ExitHeld {
				r.alerted("no snapshot of all the data of notes-migrate can be taken first: it writes to /m/apps/notes/data")
			}
		})
	}
}
