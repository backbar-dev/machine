package engine_test

import (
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
	r.h.S.Apps[notesV2].Fails = ""
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("second run: exit %d\n%s", code, r.out)
	}
	r.served(notesV2, "2")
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

// A one-shot service that had run to its end is not asked about its data; one
// that failed, or that nothing waits for, is.
func TestAOneShotServiceIsKnownByWhatItDid(t *testing.T) {
	for name, c := range map[string]struct {
		exit   int
		awaits []string
		want   int
	}{
		"it ended well":        {0, []string{"notes-prepare"}, engine.ExitOK},
		"it failed":            {1, []string{"notes-prepare"}, engine.ExitHeld},
		"nothing waits for it": {0, nil, engine.ExitHeld},
	} {
		t.Run(name, func(t *testing.T) {
			r := notesRig(t, fake.App{Version: 1, Labels: map[string]string{appdata.LabelData: fake.Value("1")}})
			onlyNotesChanges(r)
			for i, d := range []string{fake.Dir(A), fake.Dir(B)} {
				rel := r.h.S.Releases[d]
				s := rel.Services["notes"]
				s.Awaits = c.awaits
				rel.Services["notes"] = s
				image := []string{"busybox@sha256:01", "busybox@sha256:02"}[i]
				rel.Services["notes-prepare"] = fake.Svc{Image: image, Volumes: map[string]string{"/data": "prepared"}}
				r.h.S.ImageIDs[image] = "sha256:b" + image[len(image)-1:]
			}
			r.h.S.Containers["deploy-notes-prepare-1"] = &fake.Ctr{Name: "deploy-notes-prepare-1", Service: "notes-prepare", Image: "busybox@sha256:01",
				ExitCode: c.exit, Volumes: map[string]string{"/data": "deploy_prepared"}}
			if code := r.run("auto"); code != c.want {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
		})
	}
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
			r.alerted("--no-snapshot=" + B)
			if r.version() != "1" || len(r.snapshots()) > 0 || strings.Contains(strings.Join(r.h.S.Log, " "), "halt") {
				t.Fatalf("data %s snapshots %v log %v", r.version(), r.snapshots(), r.h.S.Log)
			}
			if code := r.engine().Run(engine.Options{Action: "deploy", NoSnapshot: A}); code != engine.ExitFailed {
				t.Fatalf("another commit's word: exit %d\n%s", code, r.out)
			}
			if code := r.engine().Run(engine.Options{Action: "deploy", NoSnapshot: B}); code != engine.ExitOK {
				t.Fatalf("with a person's word: exit %d\n%s", code, r.out)
			}
			if r.version() != "2" {
				t.Fatalf("data %s\n%s", r.version(), r.out)
			}
		})
	}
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
