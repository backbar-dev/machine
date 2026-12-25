package engine_test

import (
	"encoding/json"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/backbar-dev/machine/deployd/internal/appdata"
	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/fake"
	"github.com/backbar-dev/machine/deployd/internal/journal"
	"github.com/backbar-dev/machine/deployd/internal/plan"
)

// A vendor's image states no data fingerprint. What it does to a copy of the
// data, and its own health check, are the evidence.

func vendorRig(t *testing.T, next fake.App) *rig {
	t.Helper()
	next.Labels = map[string]string{}
	r := notesRig(t, next)
	r.h.S.Apps[notesV1].Labels = map[string]string{}
	onlyNotesChanges(r)
	return r
}

func (r *rig) logOrder(want ...string) {
	r.t.Helper()
	log, at := strings.Join(r.h.S.Log, "\n"), 0
	for _, w := range want {
		i := strings.Index(log[at:], w)
		if i < 0 {
			r.t.Fatalf("%q did not come in its order:\n%s", w, log)
		}
		at += i
	}
}

func TestAVendorUpdateIsTriedOnACopyFirst(t *testing.T) {
	r := vendorRig(t, fake.App{Migrate: addColumn})
	if code := r.run("auto"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.served(notesV2, "2")
	// One ordinary start on the copy, and none on the live data before it opens.
	r.logOrder("private notes@sha256:02 check=false live=false", "close notes", "halt deploy-notes-1", "switch ", "up notes notes@sha256:02", "open notes")
	if log := strings.Join(r.h.S.Log, "\n"); strings.Contains(log, "live=true") || strings.Contains(log, "check=true") {
		t.Fatalf("a private check ran:\n%s", log)
	}
	x := r.last().Safe["notes"]
	if x.Phase != journal.Opened || !x.Vendor || len(r.snapshots()) != 1 {
		t.Fatalf("%+v %v", x, r.snapshots())
	}
	led, err := r.engine().Ledgers.Load("notes")
	if err != nil || led.Pending != nil || len(led.Opened) != 1 || led.Opened[0].ImageID != r.h.S.ImageIDs[notesV2] {
		t.Fatalf("ledger %+v %v", led, err)
	}
}

// Its own start may rewrite rows, expire some or remove a file. It may not
// lose a table.
// A person can accept that rows are lost, but not a database that cannot be read.
func TestADamagedDatabaseCannotBeAccepted(t *testing.T) {
	r := vendorRig(t, fake.App{Migrate: addColumn, Upload: "!"})
	for _, o := range []engine.Options{{Action: "auto"}, {Action: "deploy", AcceptData: B}} {
		if code := r.engine().Run(o); code != engine.ExitHeld {
			t.Fatalf("%+v: exit %d\n%s", o, code, r.out)
		}
		r.served(notesV1, "1")
	}
	r.alerted("leave the database app.db damaged")
}

func TestAVendorUpdateThatLosesATableWaits(t *testing.T) {
	for name, c := range map[string]struct {
		app  fake.App
		says string
	}{
		"rewrites rows":   {fake.App{Migrate: rewrites}, ""},
		"removes some":    {fake.App{Migrate: "DELETE FROM kit_migrations; INSERT INTO kit_migrations VALUES ('a','b','c')"}, ""},
		"removes a file":  {fake.App{Migrate: addColumn, Upload: "-uploads/map.txt"}, ""},
		"drops a table":   {fake.App{Migrate: "ALTER TABLE notes RENAME TO n2"}, "would remove the table notes, which holds 415 rows"},
		"empties a table": {fake.App{Migrate: "DELETE FROM notes"}, "would empty the table notes, which holds 415 rows"},
		"empties another": {fake.App{Migrate: "DELETE FROM kit_migrations"}, "would empty the table kit_migrations, which holds 1 row"},
	} {
		t.Run(name, func(t *testing.T) {
			r := vendorRig(t, c.app)
			code := r.run("auto")
			if c.says == "" {
				if code != engine.ExitOK || r.h.S.Containers["deploy-notes-1"].Image != notesV2 {
					t.Fatalf("exit %d\n%s", code, r.out)
				}
				return
			}
			if code != engine.ExitHeld || r.h.S.Hold != B || len(r.snapshots()) > 0 {
				t.Fatalf("exit %d hold %s\n%s", code, r.h.S.Hold, r.out)
			}
			r.served(notesV1, "1")
			r.alerted(c.says)
			// A person's own run is refused too, until it accepts this release.
			if code := r.run("deploy"); code != engine.ExitHeld {
				t.Fatalf("by hand: exit %d\n%s", code, r.out)
			}
			r.served(notesV1, "1")
			if code := r.engine().Run(engine.Options{Action: "deploy", AcceptData: B}); code != engine.ExitOK {
				t.Fatalf("accepted: exit %d\n%s", code, r.out)
			}
		})
	}
}

// What cannot be tried on a copy waits for a person, and a person's run then
// goes on, with a snapshot first.
func TestAVendorUpdateThatCannotBeTriedWaits(t *testing.T) {
	for name, c := range map[string]struct {
		app   fake.App
		setup func(*rig)
		says  string
	}{
		"it needs the network":   {fake.App{Migrate: addColumn, Fails: "copy-start"}, nil, "without the network"},
		"it has no health check": {fake.App{Migrate: addColumn, NoHealth: true}, nil, "no health check"},
		"there is no memory":     {fake.App{Migrate: addColumn}, func(r *rig) { r.h.S.MemAvailable = 1 << 20 }, "not enough free memory"},
	} {
		t.Run(name, func(t *testing.T) {
			r := vendorRig(t, c.app)
			if c.setup != nil {
				c.setup(r)
			}
			if code := r.run("auto"); code != engine.ExitHeld || r.h.S.Hold != B {
				t.Fatalf("exit %d hold %s\n%s", code, r.h.S.Hold, r.out)
			}
			r.served(notesV1, "1")
			r.alerted(c.says)
			r.alerted("sudo vps-deploy")
			if len(r.snapshots()) > 0 || strings.Contains(strings.Join(r.h.S.Log, " "), "halt") {
				t.Fatalf("snapshots %v log %v", r.snapshots(), r.h.S.Log)
			}
			if code := r.run("deploy"); code != engine.ExitOK {
				t.Fatalf("by hand: exit %d\n%s", code, r.out)
			}
			r.served(notesV2, "2")
			if len(r.snapshots()) != 1 {
				t.Fatalf("snapshots %v", r.snapshots())
			}
		})
	}
}

// Without a health check, the path that the server repo names is asked.
func TestAVendorAppIsAskedItsPath(t *testing.T) {
	r := vendorRig(t, fake.App{Migrate: addColumn, NoHealth: true})
	b := r.h.S.Releases[fake.Dir(B)]
	s := b.Services["notes"]
	s.Labels = map[string]string{plan.LabelAnswers: "/", plan.LabelPort: "8080"}
	b.Services["notes"] = s
	if code := r.run("auto"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.served(notesV2, "2")
}

func TestAVendorUpdateThatDoesNotOpenGoesForwardOnly(t *testing.T) {
	r := vendorRig(t, fake.App{Migrate: addColumn, Fails: "live-start"})
	if code := r.run("auto"); code != engine.ExitLiveNotRolledBack {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	if !r.h.S.Closed["notes"] || r.version() != "2" || r.h.S.Hold != B {
		t.Fatalf("closed %v data %s hold %s", r.h.S.Closed, r.version(), r.h.S.Hold)
	}
	nothingLost(t, r.h, r.out.String())
	r.alerted("passed its checks and then did not come up")
	r.h.S.Apps[notesV2].Fails = ""
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("second run: exit %d\n%s", code, r.out)
	}
	r.served(notesV2, "2")
}

// The alert does not say that a version passed its checks when no trial on a
// copy had passed.
func TestAnUntriedVendorUpdateThatDoesNotOpenSaysSo(t *testing.T) {
	r := vendorRig(t, fake.App{Migrate: addColumn, Fails: "live-start"})
	r.h.S.MemAvailable = 1 << 20
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitLiveNotRolledBack {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.alerted("did not pass a trial on a copy of its data first, and it did not come up")
	if strings.Contains(strings.Join(r.h.S.Bodies, "\n"), "passed its checks") {
		t.Fatalf("%q", r.h.S.Bodies)
	}
}

// The server's strategy can ask for more care than the evidence allows, and
// never for less.
func TestTheStrategyOnlyAddsCare(t *testing.T) {
	same := map[string]string{appdata.LabelData: fake.Value("1")}
	other := map[string]string{appdata.LabelData: fake.Value("2")}
	for name, c := range map[string]struct {
		labels   map[string]string
		strategy string
		relayed  bool
		safe     bool
	}{
		"equal, blue-green":     {same, plan.BlueGreen, true, false},
		"equal, stop-first":     {same, plan.StopFirst, false, false},
		"equal, recreate":       {same, plan.Recreate, false, false},
		"different, blue-green": {other, plan.BlueGreen, false, true},
		"different, stop-first": {other, plan.StopFirst, false, true},
		"different, recreate":   {other, plan.Recreate, false, true},
		"no value, blue-green":  {map[string]string{}, plan.BlueGreen, false, true},
	} {
		t.Run(name, func(t *testing.T) {
			next := fake.App{Labels: c.labels, Migrate: addColumn}
			if !c.safe {
				next.Version = 1
			}
			r := notesRig(t, next)
			onlyNotesChanges(r)
			b := r.h.S.Releases[fake.Dir(B)]
			s := b.Services["notes"]
			s.Labels = map[string]string{plan.LabelStrategy: c.strategy, serverClaim: "none"}
			b.Services["notes"] = s
			if code := r.run("auto"); code != engine.ExitOK {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			if rec := r.last(); (rec.Relays["notes"] != nil) != c.relayed || (rec.Safe["notes"] != nil) != c.safe {
				t.Fatalf("relays %v safe %v\n%s", rec.Relays, rec.Safe, r.out)
			}
		})
	}
}

// A gateway whose data may change waits for a person, whose own run keeps a
// copy of its data first and does not close it.
func TestAPersonsGatewayUpdateKeepsACopyFirst(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: addColumn})
	onlyNotesChanges(r)
	r.h.S.Apps[notesV2].Labels["org.backbar.gateway.build"] = "standard"
	if code := r.run("auto"); code != engine.ExitHeld || len(r.snapshots()) > 0 {
		t.Fatalf("exit %d snapshots %v\n%s", code, r.snapshots(), r.out)
	}
	r.alerted("other apps depend on this service")
	r.h.S.DiskFree = 1 << 30
	if code := r.run("deploy"); code != engine.ExitHeld {
		t.Fatalf("no room: exit %d\n%s", code, r.out)
	}
	r.served(notesV1, "1")
	r.alerted("no room to keep a copy")
	r.h.S.DiskFree = 10 << 30
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("by hand: exit %d\n%s", code, r.out)
	}
	r.served(notesV2, "2")
	for _, l := range r.h.S.Log {
		if strings.HasPrefix(l, "close ") {
			t.Fatalf("the gateway was closed: %v", r.h.S.Log)
		}
	}
	metas, _, err := r.engine().Snapshots.List()
	if err != nil || len(metas) != 1 || metas[0].Commit != A || metas[0].Files < 3 {
		t.Fatalf("%+v %v", metas, err)
	}
}

const (
	uidInit   = `c=$$(find /v/notes -xdev '(' ! -user 10011 -o ! -group 10011 ')' -exec chown -h 10011:10011 {} + -print) || exit 1; echo notes-uid-init: gave $$(printf '%s' "$$c" | grep -c .) files to uid 10011`
	imageInit = `[ "$$(stat -c %u:%g /data)" = "10011:10011" ] || chown -R 10011:10011 /data; [ "$$(stat -c %u:%g /srv/x)" = "10011:10011" ] || chown -R 10011:10011 /srv/x`
)

func busybox(n int) string {
	return "busybox:1.3" + strconv.Itoa(n) + "@sha256:" + strings.Repeat(strconv.Itoa(n), 64)
}

// besideNotes gives both releases a one-shot service on the volume of notes,
// which ran to its end in the first. Notes itself stays as it is.
func besideNotes(r *rig, name string, a, b fake.Svc) {
	onlyNotesChanges(r)
	for d, x := range map[string]fake.Svc{fake.Dir(A): a, fake.Dir(B): b} {
		rel := r.h.S.Releases[d]
		s := rel.Services["notes"]
		s.Awaits, s.Image = []string{name}, notesV1
		rel.Services["notes"], rel.Services[name] = s, x
		r.h.S.ImageIDs[x.Image] = "sha256:id-of-" + x.Image
	}
	r.h.S.Containers["deploy-"+name+"-1"] = &fake.Ctr{Name: "deploy-" + name + "-1", Service: name, Image: a.Image, Volumes: r.h.S.Containers["deploy-notes-1"].Volumes}
}

// A one-shot service is passed over only if nothing about it has changed, or
// if it is an init in exactly the form that Machine writes.
func TestAOneShotServiceThatChangedWaits(t *testing.T) {
	sh := func(words string) []string { return []string{"/bin/sh", "-c", words} }
	more := func(key string, v any) func(*fake.Svc) {
		return func(s *fake.Svc) { s.More = map[string]any{key: v} }
	}
	// An init as Machine writes it, and then what set changes.
	init := func(set func(*fake.Svc)) func(*fake.Svc) {
		return func(s *fake.Svc) {
			s.User, s.Alone = "0:0", true
			if s.Labels["name"] == "notes--init" {
				s.Image, s.Entrypoint, s.Volumes = busybox(2), sh(imageInit), map[string]string{"/data": "notes", "/srv/x": "more"}
			} else {
				s.Image, s.Command, s.Volumes = busybox(2), sh(uidInit), map[string]string{"/v/notes": "notes"}
			}
			if set != nil {
				set(s)
			}
		}
	}
	for name, c := range map[string]struct {
		svc    string
		change func(*fake.Svc)
		want   int
	}{
		"nothing":                       {"notes-migrate", func(*fake.Svc) {}, engine.ExitOK},
		"image":                         {"notes-migrate", func(s *fake.Svc) { s.Image = "tool@sha256:02" }, engine.ExitHeld},
		"what a file holds":             {"notes-migrate", func(*fake.Svc) {}, engine.ExitHeld},
		"an older image that still ran": {"notes-migrate", func(*fake.Svc) {}, engine.ExitHeld},
		"command":                       {"notes-migrate", func(s *fake.Svc) { s.Command = []string{"other"} }, engine.ExitHeld},
		"entrypoint":                    {"notes-migrate", func(s *fake.Svc) { s.Entrypoint = []string{"other"} }, engine.ExitHeld},
		"environment":                   {"notes-migrate", func(s *fake.Svc) { s.Env = map[string]string{"TO": "2"} }, engine.ExitHeld},
		"volume": {"notes-migrate", func(s *fake.Svc) {
			s.Volumes = map[string]string{"/data": s.Volumes["/data"], "/more": "more"}
		}, engine.ExitHeld},
		"account": {"notes-migrate", func(s *fake.Svc) { s.User = "0:0" }, engine.ExitHeld},
		"file":    {"notes-migrate", func(s *fake.Svc) { s.Mounts = []string{"apps/notes/migrate.sql"} }, engine.ExitHeld},

		// Each of these can change what it does while its own entry stays the same.
		"a driver option of its volume": {"notes-migrate", func(*fake.Svc) {}, engine.ExitHeld},
		"a config":                      {"notes-migrate", more("configs", []any{map[string]any{"source": "sql"}}), engine.ExitHeld},
		"a secret":                      {"notes-migrate", more("secrets", []any{map[string]any{"source": "key"}}), engine.ExitHeld},
		"a file of labels":              {"notes-migrate", more("label_file", []any{"/x"}), engine.ExitHeld},
		"an image that is built":        {"notes-migrate", more("build", map[string]any{"context": "/x"}), engine.ExitHeld},
		"a setting nobody knows":        {"notes-migrate", more("provider", map[string]any{"type": "x"}), engine.ExitHeld},
		"a seccomp profile":             {"notes-migrate", more("security_opt", []any{"seccomp:./x.json"}), engine.ExitHeld},
		"the files of an image":         {"notes-migrate", more("volumes", []any{map[string]any{"type": "image", "source": "x", "target": "/x"}}), engine.ExitHeld},
		"never started":                 {"notes-migrate", func(*fake.Svc) {}, engine.ExitHeld},
		"no container and no digest":    {"notes-migrate", func(*fake.Svc) {}, engine.ExitHeld},
		"no container and a digest":     {"notes-migrate", func(*fake.Svc) {}, engine.ExitOK},
		"files that cannot be compared": {"notes-migrate", func(*fake.Svc) {}, engine.ExitHeld},
		"no files, and none compared":   {"notes-migrate", func(*fake.Svc) {}, engine.ExitOK},

		"Machine's init for an account":      {"notes-uid-init", init(nil), engine.ExitOK},
		"Machine's init for an image":        {"notes--init", init(nil), engine.ExitOK},
		"its name with another image":        {"notes-uid-init", init(func(s *fake.Svc) { s.Image = "tool@sha256:02" }), engine.ExitHeld},
		"its name with more words":           {"notes-uid-init", init(func(s *fake.Svc) { s.Command[2] += "; rm -r /v/notes" }), engine.ExitHeld},
		"its name with other words":          {"notes--init", init(func(s *fake.Svc) { s.Entrypoint[2] = "true; " + s.Entrypoint[2] }), engine.ExitHeld},
		"its command with an entrypoint":     {"notes-uid-init", init(func(s *fake.Svc) { s.Entrypoint = []string{"x"} }), engine.ExitHeld},
		"its command with a network":         {"notes-uid-init", init(func(s *fake.Svc) { s.Alone = false }), engine.ExitHeld},
		"its command under another name":     {"notes-migrate", init(func(s *fake.Svc) { s.Image, s.Command = busybox(2), sh(uidInit) }), engine.ExitHeld},
		"its command with a folder":          {"notes-uid-init", init(func(s *fake.Svc) { s.Mounts = []string{"srv/data"} }), engine.ExitHeld},
		"its command with an environment":    {"notes-uid-init", init(func(s *fake.Svc) { s.Env = map[string]string{"PATH": "/v/notes"} }), engine.ExitHeld},
		"its command for another volume":     {"notes-uid-init", init(func(s *fake.Svc) { s.Volumes["/v/more"] = "more" }), engine.ExitHeld},
		"its command for another path":       {"notes--init", init(func(s *fake.Svc) { s.Volumes = map[string]string{"/data": "notes", "/other": "more"} }), engine.ExitHeld},
		"its command for a volume elsewhere": {"notes-uid-init", init(func(s *fake.Svc) { s.Volumes = map[string]string{"/other": "notes"} }), engine.ExitHeld},
		"its command for its own programs": {"notes--init", init(func(s *fake.Svc) {
			s.Entrypoint, s.Volumes = sh(strings.ReplaceAll(imageInit, "/data", "/bin")), map[string]string{"/bin": "notes", "/srv/x": "more"}
		}), engine.ExitHeld},
		"its command as another account": {"notes-uid-init", init(func(s *fake.Svc) { s.User = "1:1" }), engine.ExitHeld},
		"its command and a hook":         {"notes-uid-init", init(func(s *fake.Svc) { s.More = map[string]any{"post_start": []any{"x"}} }), engine.ExitHeld},
		"its command and a config":       {"notes-uid-init", init(func(s *fake.Svc) { s.More = map[string]any{"configs": []any{"x"}} }), engine.ExitHeld},
		"its command, privileged":        {"notes-uid-init", init(func(s *fake.Svc) { s.More = map[string]any{"privileged": true} }), engine.ExitHeld},
		"its command and a capability":   {"notes-uid-init", init(func(s *fake.Svc) { s.More = map[string]any{"cap_add": []string{"CHOWN", "SYS_ADMIN"}} }), engine.ExitHeld},
	} {
		t.Run(name, func(t *testing.T) {
			r := notesRig(t, fake.App{Version: 1})
			a := fake.Svc{Image: "tool@sha256:01", Volumes: r.h.S.Releases[fake.Dir(A)].Services["notes"].Volumes}
			a.Labels = map[string]string{"name": c.svc}
			switch name {
			case "what a file holds", "files that cannot be compared":
				a.Mounts = []string{"apps/notes/migrate.sql"}
			case "no container and no digest":
				a.Image = "tool:1"
			}
			b := a
			c.change(&b)
			if b.More != nil && a.Alone == b.Alone {
				a.More = b.More // the entry itself stays the same
			}
			besideNotes(r, c.svc, a, b)
			switch name {
			case "a driver option of its volume":
				r.h.S.Releases[fake.Dir(B)].VolumeOpts = map[string]string{"notes": "/srv/x"}
			case "never started":
				r.h.S.Containers["deploy-notes-migrate-1"].NeverRan = true
			case "no container and no digest", "no container and a digest":
				delete(r.h.S.Containers, "deploy-notes-migrate-1")
			case "files that cannot be compared", "no files, and none compared":
				r.h.S.Fail["diff"] = true
			}
			if name == "what a file holds" {
				rel := r.h.S.Releases[fake.Dir(B)]
				rel.Files = maps.Clone(rel.Files)
				rel.Files["apps/notes/migrate.sql"] = "2"
			}
			if name == "an older image that still ran" {
				r.h.S.ImageIDs["tool@sha256:00"] = "sha256:older"
				r.h.S.Containers["deploy-notes-migrate-1"].Image = "tool@sha256:00"
			}
			r.h.Save()
			if code := r.run("auto"); code != c.want {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			if c.want == engine.ExitHeld {
				r.alerted("- " + c.svc + ": it runs once before notes starts and can change the data, and ")
				if name == "a config" {
					r.alerted("- notes-migrate: it runs once before notes starts and can change the data, and the engine does not compare what its Compose setting configs points to, so every automatic deploy of this server waits.")
				}
				if r.h.S.Link != fake.Dir(A) || r.h.S.Hold != B {
					t.Fatalf("live %s, held %s", r.h.S.Link, r.h.S.Hold)
				}
			}
		})
	}
}

// One that failed, or that nothing waits for, is judged as any other service.
func TestAOneShotServiceIsKnownByWhatItDid(t *testing.T) {
	for name, c := range map[string]struct {
		exit   int
		awaits []string
	}{
		"it failed":            {1, []string{"notes-migrate"}},
		"nothing waits for it": {0, nil},
	} {
		t.Run(name, func(t *testing.T) {
			r := notesRig(t, fake.App{Version: 1})
			vols := map[string]string{"/data": "prepared"}
			besideNotes(r, "notes-migrate", fake.Svc{Image: "tool@sha256:01", Volumes: vols}, fake.Svc{Image: "tool@sha256:02", Volumes: vols})
			for _, d := range []string{fake.Dir(A), fake.Dir(B)} {
				s := r.h.S.Releases[d].Services["notes"]
				s.Awaits = c.awaits
				r.h.S.Releases[d].Services["notes"] = s
			}
			ctr := r.h.S.Containers["deploy-notes-migrate-1"]
			ctr.ExitCode, ctr.Volumes = c.exit, map[string]string{"/data": "deploy_prepared"}
			r.h.Save()
			if code := r.run("auto"); code != engine.ExitHeld {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			r.neverSays("it runs once before")
		})
	}
}

// A person's deploy of a changed one-shot service keeps a copy of the data
// first, and a failure then does not go back by itself.
func TestAPersonDeploysAChangedOneShotService(t *testing.T) {
	r := notesRig(t, fake.App{Version: 1})
	a := fake.Svc{Image: "tool@sha256:01", Volumes: r.h.S.Releases[fake.Dir(A)].Services["notes"].Volumes}
	b := a
	b.Image = "tool@sha256:02"
	besideNotes(r, "notes-migrate", a, b)
	r.h.S.Fail["probes:"+fake.Dir(B)] = true
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitLiveNotRolledBack || r.h.S.Link != fake.Dir(B) {
		t.Fatalf("exit %d, live %s\n%s", code, r.h.S.Link, r.out)
	}
	if n := r.snapshots(); len(n) != 1 {
		t.Fatalf("snapshots %v\n%s", n, r.out)
	}
	r.noViolations()
}

// The one-shot service that prepares the app's own volume does not stop the
// app from being updated on the safe path. A second app on the volume does.
func TestAOneShotServiceMayShareTheVolume(t *testing.T) {
	for name, c := range map[string]struct {
		awaits []string
		ctr    *fake.Ctr
		old    bool
		want   int
	}{
		"it ended well":             {[]string{"notes--init"}, &fake.Ctr{}, true, engine.ExitOK},
		"its container was removed": {[]string{"notes--init"}, nil, true, engine.ExitOK},
		"it is new":                 {[]string{"notes--init"}, nil, false, engine.ExitHeld},
		"it is still running":       {[]string{"notes--init"}, &fake.Ctr{Running: true}, true, engine.ExitHeld},
		"it failed":                 {[]string{"notes--init"}, &fake.Ctr{ExitCode: 1}, true, engine.ExitHeld},
		"nothing waits for it":      {nil, &fake.Ctr{}, true, engine.ExitHeld},
	} {
		t.Run(name, func(t *testing.T) {
			r := vendorRig(t, fake.App{Migrate: addColumn})
			for _, d := range []string{fake.Dir(A), fake.Dir(B)} {
				if d == fake.Dir(A) && !c.old {
					continue
				}
				rel := r.h.S.Releases[d]
				s := rel.Services["notes"]
				s.Awaits = c.awaits
				rel.Services["notes"] = s
				rel.Services["notes--init"] = fake.Svc{Image: "busybox@sha256:01", Volumes: s.Volumes}
			}
			r.h.S.ImageIDs["busybox@sha256:01"] = "sha256:b1"
			if c.ctr != nil {
				c.ctr.Name, c.ctr.Service, c.ctr.Image, c.ctr.Volumes = "deploy-notes--init-1", "notes--init", "busybox@sha256:01", r.h.S.Containers["deploy-notes-1"].Volumes
				r.h.S.Containers[c.ctr.Name] = c.ctr
			}
			if code := r.run("auto"); code != c.want {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
		})
	}
}

// A health check that asks for more time than the deploy may take, or for more
// than can be counted, waits for a person.
func TestAHealthCheckThatTakesTooLongWaits(t *testing.T) {
	const most = 1<<63 - 1
	for name, c := range map[string]struct {
		health plan.Health
		want   int
	}{
		"just within":                 {plan.Health{Interval: 50 * time.Second, Timeout: 10 * time.Second, StartPeriod: 10 * time.Minute, Retries: 20}, engine.ExitOK},
		"one try more":                {plan.Health{Interval: 50 * time.Second, Timeout: 10 * time.Second, StartPeriod: 10 * time.Minute, Retries: 21}, engine.ExitHeld},
		"a long start":                {plan.Health{Interval: time.Second, Timeout: time.Second, StartPeriod: 30 * 24 * time.Hour, Retries: 1}, engine.ExitHeld},
		"many tries":                  {plan.Health{Interval: time.Second, Timeout: time.Second, Retries: most}, engine.ExitHeld},
		"two that hide each other":    {plan.Health{Interval: most, Timeout: most, StartPeriod: time.Hour, Retries: 1}, engine.ExitHeld},
		"a sum that does not fit":     {plan.Health{Interval: most, Timeout: most, Retries: 1}, engine.ExitHeld},
		"a product that does not fit": {plan.Health{Interval: 1 << 30, Timeout: 1 << 30, Retries: 1 << 33}, engine.ExitHeld},
	} {
		t.Run(name, func(t *testing.T) {
			r := vendorRig(t, fake.App{Migrate: addColumn, Health: c.health})
			before := r.h.S.ClockSec
			if code := r.run("auto"); code != c.want {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			if took := r.h.S.ClockSec - before; took > 1800 {
				t.Fatalf("it took %d seconds", took)
			}
			if c.want == engine.ExitHeld {
				r.alerted("- notes: its health check allows it more than 30 minutes to get ready, and the engine waits no longer than that.")
			}
		})
	}
}

// An app that allows itself longer than the usual limit to get ready has that
// long on the copy, however often it is asked there.
func TestASlowVendorAppKeepsItsTime(t *testing.T) {
	r := vendorRig(t, fake.App{Migrate: addColumn, Fails: "copy-start",
		Health: plan.Health{Interval: time.Minute, Timeout: 10 * time.Second, StartPeriod: 5 * time.Minute, Retries: 15}})
	before := r.h.S.ClockSec
	if code := r.run("auto"); code != engine.ExitHeld {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	// 5 minutes, and then 15 tries of 70 seconds.
	if took := r.h.S.ClockSec - before; took < 1350 || took > 1500 {
		t.Fatalf("it was given %d seconds", took)
	}
	r.logOrder("retries 525")
}

// A person's deploy of an update that could not be tried first needs a snapshot
// of all the data, or the person's word for that one commit.
// The release says where the data is when no container can.
func TestAnAppWithNoContainerKeepsASnapshot(t *testing.T) {
	r := vendorRig(t, fake.App{Migrate: addColumn, NoHealth: true})
	delete(r.h.S.Containers, "deploy-notes-1")
	r.h.Save()
	if code := r.run("auto"); code != engine.ExitHeld || r.version() != "1" {
		t.Fatalf("exit %d, data %s\n%s", code, r.version(), r.out)
	}
	if code := r.run("deploy"); code != engine.ExitOK || r.version() != "2" || len(r.snapshots()) != 1 {
		t.Fatalf("exit %d, data %s, snapshots %v\n%s", code, r.version(), r.snapshots(), r.out)
	}
}

func TestAnUpdateWithoutASnapshotNeedsAPersonsWord(t *testing.T) {
	for name, c := range map[string]struct {
		setup func(*rig)
		says  string
	}{
		"no room": {func(r *rig) { r.h.S.DiskFree = 1 << 30 }, "there is no room to keep a copy"},
		"another service uses the volume": {func(r *rig) {
			r.h.S.Containers["deploy-other-1"] = &fake.Ctr{Name: "deploy-other-1", Service: "other", Running: true, Volumes: r.h.S.Containers["deploy-notes-1"].Volumes}
		}, "both deploy-notes-1 and deploy-other-1 are using the volume"},
		"it has a database service": {func(r *rig) {
			for _, d := range []string{fake.Dir(A), fake.Dir(B)} {
				rel := r.h.S.Releases[d]
				s := rel.Services["notes"]
				s.Networks = []string{"backend"}
				rel.Services["notes"] = s
				rel.Services["db"] = fake.Svc{Image: "db@sha256:01", Volumes: map[string]string{"/db": "db"}, Networks: []string{"backend"}}
			}
			r.h.S.ImageIDs["db@sha256:01"] = "sha256:d1"
			r.h.S.Containers["deploy-db-1"] = &fake.Ctr{Name: "deploy-db-1", Service: "db", Image: "db@sha256:01", Running: true, Ready: true, Volumes: map[string]string{"/db": "deploy_db"}}
		}, "it works with db"},
	} {
		t.Run(name, func(t *testing.T) {
			r := vendorRig(t, fake.App{Migrate: addColumn, NoHealth: true})
			c.setup(r)
			r.h.Save()
			if code := r.run("deploy"); code != engine.ExitHeld {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			r.alerted(c.says)
			r.alerted("sudo vps-deploy --no-snapshot=" + B + ":notes")
			if r.version() != "1" || len(r.snapshots()) > 0 || strings.Contains(strings.Join(r.h.S.Log, " "), "halt") {
				t.Fatalf("data %s snapshots %v log %v", r.version(), r.snapshots(), r.h.S.Log)
			}
			if code := r.engine().Run(engine.Options{Action: "deploy", NoSnapshot: A, NoSnapshotOf: []string{"notes"}}); code != engine.ExitFailed {
				t.Fatalf("another commit's word: exit %d\n%s", code, r.out)
			}
			if code := r.engine().Run(engine.Options{Action: "deploy", NoSnapshot: B, NoSnapshotOf: []string{"gone"}}); code != engine.ExitFailed || r.version() != "1" {
				t.Fatalf("a service that is not there: exit %d\n%s", code, r.out)
			}
			if code := r.engine().Run(engine.Options{Action: "deploy", NoSnapshot: B, NoSnapshotOf: []string{"notes"}}); code != engine.ExitOK {
				t.Fatalf("with a person's word: exit %d\n%s", code, r.out)
			}
			if r.version() != "2" {
				t.Fatalf("data %s\n%s", r.version(), r.out)
			}
		})
	}
}

// withDatabase adds services that keep their data in a database of their own,
// so that the engine cannot copy it, and that the release updates.
func withDatabase(r *rig, services ...string) {
	run := func(svc, image string, vols map[string]string) {
		r.h.S.Containers["deploy-"+svc+"-1"] = &fake.Ctr{Name: "deploy-" + svc + "-1", Service: svc, Image: image, Running: true, Ready: true, Volumes: vols}
	}
	for i, d := range []string{fake.Dir(A), fake.Dir(B)} {
		for _, svc := range services {
			image := []string{svc + "@sha256:01", svc + "@sha256:02"}[i]
			r.h.S.Releases[d].Services[svc] = fake.Svc{Image: image, Networks: []string{"backend"}}
			r.h.S.ImageIDs[image] = "sha256:id-of-" + image
			run(svc, svc+"@sha256:01", nil)
		}
		r.h.S.Releases[d].Services["db"] = fake.Svc{Image: "db@sha256:01", Volumes: map[string]string{"/db": "db"}, Networks: []string{"backend"}}
	}
	r.h.S.ImageIDs["db@sha256:01"] = "sha256:d1"
	run("db", "db@sha256:01", map[string]string{"/db": "deploy_db"})
	r.h.Save()
}

// Giving up the snapshot of data that cannot be copied gives up no other.
// Every service that cannot be copied is named, so that a person who goes
// without a snapshot knows them all.
func TestWithoutASnapshotOnlyWhereNoneCanBeTaken(t *testing.T) {
	r := vendorRig(t, fake.App{Migrate: addColumn, NoHealth: true})
	withDatabase(r, "files", "media")
	if code := r.run("deploy"); code != engine.ExitHeld || len(r.snapshots()) > 0 {
		t.Fatalf("exit %d, snapshots %v\n%s", code, r.snapshots(), r.out)
	}
	r.alerted("no snapshot of all the data of files can be taken first: it works with db")
	r.alerted("no snapshot of all the data of media can be taken first: it works with db")
	r.neverSays("the data of notes can")
	r.alerted("run: sudo vps-deploy --no-snapshot=" + B + ":files,media. ")
	if code := r.engine().Run(engine.Options{Action: "deploy", NoSnapshot: B, NoSnapshotOf: []string{"files", "media"}}); code != engine.ExitOK || r.version() != "2" {
		t.Fatalf("exit %d, data %s\n%s", code, r.version(), r.out)
	}
	metas, _, err := r.engine().Snapshots.List()
	if err != nil || len(metas) != 1 || metas[0].Service != "notes" {
		t.Fatalf("%+v %v\n%s", metas, err, r.out)
	}
}

// Two services that a person names, each with data of its own, get a snapshot
// each, and the output does not say that either has no copy.
func TestAServiceWithItsOwnSnapshotIsNotCalledUncopied(t *testing.T) {
	r := vendorRig(t, fake.App{Migrate: addColumn, NoHealth: true})
	for i, d := range []string{fake.Dir(A), fake.Dir(B)} {
		image := []string{"db@sha256:01", "db@sha256:02"}[i]
		r.h.S.Releases[d].Services["db"] = fake.Svc{Image: image, Volumes: map[string]string{"/db": "db"}, Networks: []string{"backend"}}
		s := r.h.S.Releases[d].Services["notes"]
		s.Networks = append(s.Networks, "backend")
		r.h.S.Releases[d].Services["notes"] = s
		r.h.S.ImageIDs[image] = "sha256:id-of-" + image
	}
	fill(t, r.h.VolumePath("deploy_db"))
	r.h.S.Containers["deploy-db-1"] = &fake.Ctr{Name: "deploy-db-1", Service: "db", Image: "db@sha256:01", Running: true, Ready: true, Restart: "unless-stopped", Volumes: map[string]string{"/db": "deploy_db"}}
	r.h.Save()
	if code := r.engine().Run(engine.Options{Action: "deploy", NoSnapshot: B, NoSnapshotOf: []string{"notes", "db"}}); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	if s := strings.Join(r.snapshots(), " "); !strings.Contains(s, "--notes") || !strings.Contains(s, "--db") {
		t.Fatalf("snapshots %s\n%s", s, r.out)
	}
	r.neverSays("no copy from before this update")
}

// An old version that does not start again after the copy does not keep a
// person from the update that they have asked for. If the update then stops
// before the release is switched, the alert says that the app is down.
func TestAPersonsWordAndAnOldVersionThatDoesNotStart(t *testing.T) {
	broken := func(t *testing.T) *rig {
		r := vendorRig(t, fake.App{Migrate: addColumn, NoHealth: true})
		dir := filepath.Join(r.dir, "srv")
		fill(t, dir)
		r.h.S.Containers["deploy-notes-1"].Binds = map[string]string{"/srv": dir}
		r.h.S.Fail["resume"], r.h.S.Fail["up:notes@"+fake.Dir(A)] = true, true
		r.h.Save()
		return r
	}
	word := engine.Options{Action: "deploy", NoSnapshot: B, NoSnapshotOf: []string{"notes"}}

	r := broken(t)
	if code := r.engine().Run(word); code != engine.ExitOK || r.version() != "2" {
		t.Fatalf("exit %d, data %s\n%s", code, r.version(), r.out)
	}
	if c := r.h.S.Containers["deploy-notes-1"]; c.Image != notesV2 || !c.Running || c.Restart != "unless-stopped" {
		t.Fatalf("%+v\n%s", c, r.out)
	}
	r.says("could not be started again after its data was copied")
	r.says("A person has chosen to update it all the same.")
	if len(r.h.S.Notifications) > 0 {
		t.Fatalf("alerts %q", r.h.S.Notifications)
	}

	r = broken(t)
	r.h.S.Fail["switch"] = true
	r.h.Save()
	if code := r.engine().Run(word); code == engine.ExitOK || r.version() != "1" {
		t.Fatalf("exit %d, data %s\n%s", code, r.version(), r.out)
	}
	r.alerted("Deploy needs you: an app is not running")
	r.alerted("The snapshot does not hold the folder /srv.")

	// The release is switched and a deploy hook fails, so the new version was
	// never started. The alert names the app, which is down.
	r = broken(t)
	r.h.S.Fail["hooks"] = true
	r.h.Save()
	if code := r.engine().Run(word); code == engine.ExitOK || r.h.S.Link != fake.Dir(B) || r.version() != "1" || r.h.S.Containers["deploy-notes-1"].Image != notesV1 {
		t.Fatalf("exit %d, link %s, data %s\n%s", code, r.h.S.Link, r.version(), r.out)
	}
	r.alerted("Deploy needs you: an app is not running")
	r.alerted("The previous version of notes")
	r.alerted("The deploy stopped first, for this reason: an app deploy hook failed")

	// A hook that fails while the app is up sends no such alert.
	r = broken(t)
	r.h.S.Fail = map[string]bool{"hooks": true}
	r.h.Save()
	if code := r.engine().Run(word); code == engine.ExitOK || len(r.h.S.Notifications) > 0 {
		t.Fatalf("exit %d, alerts %q\n%s", code, r.h.S.Notifications, r.out)
	}

	// Killed while it tries the old version again after a switch that failed:
	// the next run tries it too, and tells a person.
	r = broken(t)
	r.h.S.Fail["switch"] = true
	r.h.Save()
	e, tries := r.engine(), 0
	e.W.Data = killedAtResume{e.W.Data, &tries}
	func() {
		defer func() {
			if recover() == nil {
				t.Fatalf("it was not killed\n%s", r.out)
			}
		}()
		e.Run(word)
	}()
	if cur, err := r.j.Current(); err != nil || cur == nil || cur.Safe["notes"].Phase != journal.Stopping {
		t.Fatalf("%+v %v", cur, err)
	}
	r.run("auto")
	r.alerted("Deploy needs you: an app is not running")
	r.alerted("The previous version of notes")

	// A service that nobody named keeps the update from going on.
	r = broken(t)
	r.h.S.Containers["deploy-notes-1"].Binds = nil
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitAttention || r.version() != "1" {
		t.Fatalf("exit %d, data %s\n%s", code, r.version(), r.out)
	}
	r.alerted("Deploy needs you: an app is not running")
	r.neverSays("The snapshot does not hold")
}

// cannotBeCopied puts folders into a volume that lie deeper than a path can
// name, so that cp fails, for root too.
func cannotBeCopied(t *testing.T, r *rig) {
	t.Helper()
	in, err := os.OpenRoot(r.h.VolumePath("deploy_notes"))
	if err != nil {
		t.Fatal(err)
	}
	name := strings.Repeat("d", 250)
	for range 20 {
		if err := in.Mkdir(name, 0o700); err != nil {
			t.Fatal(err)
		}
		next, err := in.OpenRoot(name)
		if err != nil {
			t.Fatal(err)
		}
		in.Close()
		in = next
	}
	in.Close()
}

// A copy that turns out not to work stops the update, unless the person has
// given up what cannot be copied. The old version serves in between either way.
func TestACopyThatFailsAndAPersonsWord(t *testing.T) {
	r := vendorRig(t, fake.App{Migrate: addColumn, NoHealth: true})
	cannotBeCopied(t, r)
	if code := r.run("deploy"); code != engine.ExitHeld || r.version() != "1" || !r.h.S.Containers["deploy-notes-1"].Running {
		t.Fatalf("exit %d, data %s\n%s", code, r.version(), r.out)
	}
	r.alerted("run: sudo vps-deploy --no-snapshot=" + B + ":notes")
	if code := r.engine().Run(engine.Options{Action: "deploy", NoSnapshot: B, NoSnapshotOf: []string{"notes"}}); code != engine.ExitOK || r.version() != "2" || len(r.snapshots()) > 0 {
		t.Fatalf("exit %d, data %s, snapshots %v\n%s", code, r.version(), r.snapshots(), r.out)
	}
	r.noViolations()
}

// Machine's own relay for an app's outgoing requests sits beside the app's
// data and keeps none. Any other service there may have its data in it.
func TestARelayForOutgoingRequestsIsSwapped(t *testing.T) {
	for name, want := range map[string]int{"egress-notes": engine.ExitOK, "egress-gone": engine.ExitHeld, "worker": engine.ExitHeld} {
		t.Run(name, func(t *testing.T) {
			r := vendorRig(t, fake.App{Version: 1})
			for i, d := range []string{fake.Dir(A), fake.Dir(B)} {
				rel := r.h.S.Releases[d]
				s := rel.Services["notes"]
				s.Image, s.Networks = notesV1, []string{"private"}
				rel.Services["notes"] = s
				image := []string{"relay@sha256:01", "relay@sha256:02"}[i]
				rel.Services[name] = fake.Svc{Image: image, Networks: []string{"private"}}
				r.h.S.ImageIDs[image] = "sha256:e" + image[len(image)-1:]
			}
			r.h.S.Containers["deploy-"+name+"-1"] = &fake.Ctr{Name: "deploy-" + name + "-1", Service: name, Image: "relay@sha256:01", Running: true, Ready: true}
			if code := r.run("auto"); code != want {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
		})
	}
}

// The person's word holds only for the services it names. If another cannot be
// copied when the deploy runs, nothing is updated, and the alert gives the
// command that names both.
func TestAPersonsWordReachesNoOtherService(t *testing.T) {
	for name, spoil := range map[string]func(*testing.T, *rig){
		"the disk has filled up": func(_ *testing.T, r *rig) { r.h.S.DiskFree = 1 << 30 },
		"a file that takes more room than there is": func(t *testing.T, r *rig) {
			f := filepath.Join(r.h.VolumePath("deploy_notes"), "big")
			if err := os.WriteFile(f, nil, 0o600); err != nil {
				t.Fatal(err)
			}
			if err := os.Truncate(f, 1<<35); err != nil {
				t.Fatal(err)
			}
		},
		"folders that cannot be copied": cannotBeCopied,
	} {
		t.Run(name, func(t *testing.T) {
			r := vendorRig(t, fake.App{Migrate: addColumn, NoHealth: true})
			withDatabase(r, "files")
			if code := r.run("auto"); code != engine.ExitHeld {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			r.alerted("run: sudo vps-deploy --no-snapshot=" + B + ":files. ")
			spoil(t, r)
			r.h.Save()
			code := r.engine().Run(engine.Options{Action: "deploy", NoSnapshot: B, NoSnapshotOf: []string{"files"}})
			if code != engine.ExitHeld || r.version() != "1" || !r.h.S.Containers["deploy-notes-1"].Running || r.h.S.Containers["deploy-files-1"].Image != "files@sha256:01" {
				t.Fatalf("exit %d, data %s\n%s", code, r.version(), r.out)
			}
			r.alerted("no snapshot of all the data of notes can be taken first: ")
			r.alerted("run: sudo vps-deploy --no-snapshot=" + B + ":files,notes")
			code = r.engine().Run(engine.Options{Action: "deploy", NoSnapshot: B, NoSnapshotOf: []string{"files", "notes"}})
			if code != engine.ExitOK || r.version() != "2" {
				t.Fatalf("exit %d, data %s\n%s", code, r.version(), r.out)
			}
			r.noViolations()
		})
	}
}

// A person who gives up the snapshot of a service gives up only what cannot be
// copied. The rest is in the snapshot, which names what it does not hold.
func TestWhatCanBeCopiedIsKeptAllTheSame(t *testing.T) {
	for name, c := range map[string]struct {
		setup   func(*testing.T, *rig)
		without []string
		kept    string
		says    string
	}{
		"a database in another service": {func(_ *testing.T, r *rig) {
			r.h.S.Releases[fake.Dir(A)].Services["db"] = fake.Svc{Image: "db@sha256:01", Volumes: map[string]string{"/db": "db"}, Networks: []string{"backend"}}
			r.h.S.Releases[fake.Dir(B)].Services["db"] = r.h.S.Releases[fake.Dir(A)].Services["db"]
			for _, d := range []string{fake.Dir(A), fake.Dir(B)} {
				s := r.h.S.Releases[d].Services["notes"]
				s.Networks = append(s.Networks, "backend")
				r.h.S.Releases[d].Services["notes"] = s
			}
			r.h.S.ImageIDs["db@sha256:01"] = "sha256:d1"
			r.h.S.Containers["deploy-db-1"] = &fake.Ctr{Name: "deploy-db-1", Service: "db", Image: "db@sha256:01", Running: true, Ready: true, Volumes: map[string]string{"/db": "deploy_db"}}
		}, []string{"the service db"}, "deploy_more deploy_notes", "it works with db"},
		"a folder of the server": {func(t *testing.T, r *rig) {
			dir := filepath.Join(r.dir, "srv")
			fill(t, dir)
			r.h.S.Containers["deploy-notes-1"].Binds = map[string]string{"/srv": dir}
		}, []string{"the folder /srv"}, "deploy_more deploy_notes", "it writes to /srv"},
		"a volume that another service uses too": {func(_ *testing.T, r *rig) {
			r.h.S.Containers["deploy-other-1"] = &fake.Ctr{Name: "deploy-other-1", Service: "other", Running: true, Volumes: map[string]string{"/more": "deploy_more"}}
		}, []string{"the volume deploy_more"}, "deploy_notes", "are using the volume deploy_more"},
		"a volume that does not fit": {func(t *testing.T, r *rig) {
			big := filepath.Join(r.h.VolumePath("deploy_more"), "big")
			if err := os.WriteFile(big, nil, 0o600); err != nil {
				t.Fatal(err)
			}
			if err := os.Truncate(big, 1<<42); err != nil {
				t.Fatal(err)
			}
		}, []string{"the volume deploy_more"}, "deploy_notes", "there is no room to keep a copy"},
		"a volume that turns out not to be copied": {func(t *testing.T, r *rig) {
			cannotBeCopied(t, r)
		}, []string{"the volume deploy_notes"}, "deploy_more", "could not be copied"},
		"a folder and a volume": {func(t *testing.T, r *rig) {
			dir := filepath.Join(r.dir, "srv")
			fill(t, dir)
			r.h.S.Containers["deploy-notes-1"].Binds = map[string]string{"/srv": dir}
			r.h.S.Containers["deploy-other-1"] = &fake.Ctr{Name: "deploy-other-1", Service: "other", Running: true, Volumes: map[string]string{"/more": "deploy_more"}}
		}, []string{"the volume deploy_more", "the folder /srv"}, "deploy_notes", ""},
	} {
		t.Run(name, func(t *testing.T) {
			r := vendorRig(t, fake.App{Migrate: addColumn, NoHealth: true})
			fill(t, r.h.VolumePath("deploy_more"))
			for _, d := range []string{fake.Dir(A), fake.Dir(B)} {
				s := r.h.S.Releases[d].Services["notes"]
				s.Volumes = map[string]string{"/data": "notes", "/more": "more"}
				r.h.S.Releases[d].Services["notes"] = s
			}
			r.h.S.Containers["deploy-notes-1"].Volumes["/more"] = "deploy_more"
			c.setup(t, r)
			r.h.Save()
			// Without the person's word nothing is deployed and nothing is kept.
			if code := r.run("deploy"); code != engine.ExitHeld || r.version() != "1" || len(r.snapshots()) > 0 {
				t.Fatalf("exit %d, data %s, snapshots %v\n%s", code, r.version(), r.snapshots(), r.out)
			}
			r.alerted(c.says)
			r.out.Reset()
			if code := r.engine().Run(engine.Options{Action: "deploy", NoSnapshot: B, NoSnapshotOf: []string{"notes"}}); code != engine.ExitOK || r.version() != "2" {
				t.Fatalf("exit %d, data %s\n%s", code, r.version(), r.out)
			}
			metas, _, err := r.engine().Snapshots.List()
			if err != nil || len(metas) != 1 {
				t.Fatalf("%+v %v\n%s", metas, err, r.out)
			}
			var vols []string
			for _, v := range metas[0].Volumes {
				vols = append(vols, v.Name)
			}
			slices.Sort(vols)
			if got := strings.Join(vols, " "); got != c.kept || !slices.Equal(metas[0].Without, c.without) {
				t.Fatalf("kept %s without %q\n%s", got, metas[0].Without, r.out)
			}
			want := "notes: " + strings.Join(c.without, "") + " has no copy from before this update. The last backup is the only way back for its data."
			if len(c.without) > 1 {
				want = "notes: " + strings.Join(c.without, " and ") + " have no copy from before this update. The last backup is the only way back for their data."
			}
			if !strings.Contains(r.out.String(), want) {
				t.Fatalf("the output does not say %q\n%s", want, r.out)
			}
			if r.h.S.Containers["deploy-notes-1"].Image != notesV2 {
				t.Fatalf("%+v", r.h.S.Containers["deploy-notes-1"])
			}
		})
	}
}

// Every release that a one-shot service may last have run from counts. Here a
// deploy to B made it live and did not complete, so A is the last that did.
func TestAOneShotServiceIsComparedWithEveryEarlierRelease(t *testing.T) {
	for name, c := range map[string]struct {
		then func(*rig)
		want int
	}{
		"it did the same in both":                    {func(*rig) {}, engine.ExitOK},
		"it did something else in the completed one": {func(r *rig) { command(r, A, "other") }, engine.ExitHeld},
		"it did something else in the live one":      {func(r *rig) { command(r, B, "other") }, engine.ExitHeld},
		"the completed one is gone from the server":  {func(r *rig) { delete(r.h.S.Releases, fake.Dir(A)) }, engine.ExitHeld},
		"the live one made it, and it never ran": {func(r *rig) {
			command(r, A, "other")
			r.h.S.Containers["deploy-notes-migrate-1"].NeverRan = true
		}, engine.ExitHeld},
	} {
		t.Run(name, func(t *testing.T) {
			r := notesRig(t, fake.App{Version: 1})
			s := fake.Svc{Image: "tool@sha256:01", Command: []string{"migrate"}, Volumes: r.h.S.Releases[fake.Dir(A)].Services["notes"].Volumes}
			besideNotes(r, "notes-migrate", s, s)
			c3 := *r.h.S.Releases[fake.Dir(B)]
			c3.Services = maps.Clone(c3.Services)
			c3.Commit = C
			r.h.S.Releases[fake.Dir(C)] = &c3
			r.h.S.Link, r.h.S.LastDeployed, r.h.S.Tip = fake.Dir(B), A, C
			r.h.S.Ancestors[C] = []string{A, B}
			c.then(r)
			r.h.Save()
			if code := r.run("auto"); code != c.want {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			if c.want == engine.ExitHeld {
				r.alerted("- notes-migrate: it runs once before notes starts")
			}
		})
	}
}

func command(r *rig, commit, word string) {
	s := r.h.S.Releases[fake.Dir(commit)].Services["notes-migrate"]
	s.Command = []string{word}
	r.h.S.Releases[fake.Dir(commit)].Services["notes-migrate"] = s
}

// What starts after a changed one-shot service does not start beside its old
// version before that has run, although two of its versions may run together.
func TestWhatAwaitsAChangedOneShotIsNotSwitchedSideBySide(t *testing.T) {
	for want, image := range map[string]string{plan.BlueGreen: "tool@sha256:01", plan.StopFirst: "tool@sha256:02"} {
		r := notesRig(t, fake.App{Version: 1})
		a := fake.Svc{Image: "tool@sha256:01", Volumes: r.h.S.Releases[fake.Dir(A)].Services["notes"].Volumes}
		b := a
		b.Image = image
		besideNotes(r, "notes-migrate", a, b)
		s := r.h.S.Releases[fake.Dir(B)].Services["notes"]
		s.Labels, s.Env = map[string]string{plan.LabelStrategy: plan.BlueGreen}, map[string]string{"NEW": "1"}
		r.h.S.Releases[fake.Dir(B)].Services["notes"] = s
		r.h.Save()
		if code := r.run("deploy"); code != engine.ExitOK {
			t.Fatalf("exit %d\n%s", code, r.out)
		}
		var p plan.Plan
		if err := json.Unmarshal(r.last().Plan, &p); err != nil {
			t.Fatal(err)
		}
		if c := p.Service("notes"); c.Strategy != want || want == plan.StopFirst && c.Reason != "it starts only after notes-migrate has run" {
			t.Fatalf("%s: %+v\n%s", want, c, r.out)
		}
	}
}

// noRoute takes the app's route out of Caddy, as Theatre ships ntfy: it is
// reached only on a port of the server.
func noRoute(r *rig) {
	r.h.S.Dials = slices.DeleteFunc(r.h.S.Dials, func(d string) bool { return strings.HasPrefix(d, "notes:") })
	delete(r.h.S.Hosts, "notes.example.org")
	r.h.Save()
}

// An app that Caddy sends nobody to has no page to close. Its own health check
// says whether it works, so its update is tried in the same way.
func TestAnAppWithNoRouteIsTriedByItsHealthCheck(t *testing.T) {
	r := vendorRig(t, fake.App{Migrate: addColumn})
	noRoute(r)
	if code := r.run("auto"); code != engine.ExitOK || r.version() != "2" || len(r.snapshots()) != 1 {
		t.Fatalf("exit %d, data %s, snapshots %v\n%s", code, r.version(), r.snapshots(), r.out)
	}
	r.logOrder("private", "halt")
	if strings.Contains(strings.Join(r.h.S.Log, "\n"), "close notes") || len(r.h.S.Notifications) > 0 {
		t.Fatalf("%v %q", r.h.S.Log, r.h.S.Notifications)
	}
	r.noViolations()
}

// It waits for a person where nothing would say whether the new version works,
// or where Caddy does not say clearly how it is reached.
func TestAnAppWithNoRouteWaitsWithoutACheck(t *testing.T) {
	for name, c := range map[string]struct {
		app  fake.App
		set  func(*rig)
		says string
	}{
		"no health check":           {fake.App{Migrate: addColumn, NoHealth: true}, noRoute, "it has no health check"},
		"a fingerprint and no port": {fake.App{Migrate: addColumn, Labels: map[string]string{appdata.LabelData: fake.Value("2")}}, noRoute, "the port it listens on is not known"},
		"no answer from Caddy":      {fake.App{Migrate: addColumn}, func(r *rig) { noRoute(r); r.h.S.Fail["caddy"] = true }, "the port it listens on is not known"},
		"two ports":                 {fake.App{Migrate: addColumn}, func(r *rig) { r.h.S.Dials = append(r.h.S.Dials, "notes:9090") }, "the port it listens on is not known"},
	} {
		t.Run(name, func(t *testing.T) {
			r := notesRig(t, c.app)
			if c.app.Labels == nil {
				r.h.S.Apps[notesV1].Labels, r.h.S.Apps[notesV2].Labels = map[string]string{}, map[string]string{}
			}
			onlyNotesChanges(r)
			c.set(r)
			r.h.Save()
			if code := r.run("auto"); code != engine.ExitHeld || r.version() != "1" {
				t.Fatalf("exit %d, data %s\n%s", code, r.version(), r.out)
			}
			r.alerted(c.says)
		})
	}
}

// A failed update is put back or left as for any other app, and no alert
// speaks of a page.
func TestAFailedUpdateOfAnAppWithNoRoute(t *testing.T) {
	for name, c := range map[string]struct {
		set     func(*rig)
		version string
		says    string
	}{
		"in the trial": {func(r *rig) { r.h.S.Apps[notesV2].Fails = "copy-start" }, "1", "the update of notes waits for you"},
		"as it opens":  {func(r *rig) { r.h.S.Fail["up:notes@"+fake.Dir(B)] = true }, "2", "notes did not open after its update"},
	} {
		t.Run(name, func(t *testing.T) {
			r := vendorRig(t, fake.App{Migrate: addColumn})
			noRoute(r)
			c.set(r)
			r.h.Save()
			if code := r.run("auto"); code == engine.ExitOK {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			if got := strings.Join(append(r.titles(), r.h.S.Bodies...), "\n"); !strings.Contains(got, c.says) || strings.Contains(got, "page") {
				t.Fatalf("%s\n%s", got, r.out)
			}
			r.noViolations()
			if name == "in the trial" {
				r.served(notesV1, "1")
				return
			}
			// The next run starts it again on the same data.
			r.h.S.Fail = map[string]bool{}
			r.h.Save()
			if code := r.run("deploy"); code != engine.ExitOK || r.version() != "2" {
				t.Fatalf("exit %d, data %s\n%s", code, r.version(), r.out)
			}
		})
	}
}

// killedAtResume is a run that is killed when it starts an old version for the
// second time.
type killedAtResume struct {
	engine.Data
	tries *int
}

func (k killedAtResume) Resume(container, restart string) error {
	if *k.tries++; *k.tries == 2 {
		panic("killed")
	}
	return k.Data.Resume(container, restart)
}
