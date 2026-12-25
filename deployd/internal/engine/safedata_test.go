package engine_test

import (
	"fmt"
	"maps"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/backbar-dev/machine/deployd/internal/appdata"
	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/fake"
	"github.com/backbar-dev/machine/deployd/internal/journal"
	"github.com/backbar-dev/machine/deployd/internal/plan"
)

const (
	addColumn = "ALTER TABLE notes ADD COLUMN archived INTEGER NOT NULL DEFAULT 0"
	rewrites  = "UPDATE notes SET state='closed' WHERE id<=412"
	notesV1   = "notes@sha256:01"
	notesV2   = "notes@sha256:02"
	// serverClaim is the shell engine's label, which this engine never reads.
	serverClaim = "vps-scaffold.deploy.migration"
)

func notesRig(t *testing.T, next fake.App) *rig {
	t.Helper()
	r := newRig(t)
	fake.Notes(r.h, r.dir, next)
	return r
}

func labels(kv ...string) map[string]string {
	m := map[string]string{appdata.LabelData: fake.Value("2")}
	for i := 0; i < len(kv); i += 2 {
		m[kv[i]] = kv[i+1]
	}
	return m
}

// records is a migration's own line in kit_migrations, with a digest made of
// one digit.
func records(name, digit string) string {
	return ";INSERT INTO kit_migrations VALUES ('" + name + "','" + strings.Repeat(digit, 64) + "','2026-01-02')"
}

func declares(name, digit, targets string) map[string]string {
	return labels(appdata.LabelChanges, `[{"migration":"`+name+`","sha256":"`+strings.Repeat(digit, 64)+`","targets":[`+targets+`]}]`)
}

// nothingLost checks what must hold after any run, however it ended: every
// save that anybody was told of is in the live data, nothing from a copy is,
// the uploads are there, no private container is left, and the host never saw
// a version on data it could not use or two versions on the same data.
func nothingLost(t *testing.T, h *fake.Host, out string) {
	t.Helper()
	have := map[string]bool{}
	for _, s := range h.Rows("deploy_notes", "SELECT what FROM saves") {
		have[s] = true
	}
	for _, s := range h.S.Acked {
		if !have[s] {
			t.Fatalf("the save %s was acknowledged and is not in the data; have %v\nlog %v\n%s", s, have, h.S.Log, out)
		}
	}
	if have["job-on-the-copy"] {
		t.Fatalf("a rehearsal's own job reached the live data\n%s", out)
	}
	if n := h.Rows("deploy_notes", "SELECT count(*) FROM notes"); n[0] != "415" {
		t.Fatalf("%s notes\n%s", n, out)
	}
	for _, n := range []string{"plan.txt", "map.txt"} {
		if b, err := os.ReadFile(filepath.Join(h.VolumePath("deploy_notes"), "uploads", n)); err != nil || string(b) != "uploads/"+n {
			t.Fatalf("upload %s: %q %v\n%s", n, b, err, out)
		}
	}
	for n, c := range h.S.Containers {
		if c.Private {
			t.Fatalf("%s was left behind\n%s", n, out)
		}
	}
	if len(h.S.Violations) > 0 {
		t.Fatalf("violations: %v\nlog %v\n%s", h.S.Violations, h.S.Log, out)
	}
}

func (r *rig) version() string { return r.h.Rows("deploy_notes", "PRAGMA user_version")[0] }

// served checks which version people reach, and that its restart policy is
// back.
func (r *rig) served(image, version string) {
	r.t.Helper()
	c := r.h.S.Containers["deploy-notes-1"]
	if c.Image != image || !c.Running || c.Restart != "unless-stopped" || r.h.S.Closed["notes"] || r.version() != version {
		r.t.Fatalf("container %+v closed %v data %s, want %s on data %s\nlog %v\n%s", c, r.h.S.Closed, r.version(), image, version, r.h.S.Log, r.out)
	}
	nothingLost(r.t, r.h, r.out.String())
}

func (r *rig) alerted(sub string) {
	r.t.Helper()
	for i, n := range r.h.S.Notifications {
		if strings.Contains(n+"\n"+r.h.S.Bodies[i], sub) {
			return
		}
	}
	r.t.Fatalf("no alert says %q: %q %q\n%s", sub, r.h.S.Notifications, r.h.S.Bodies, r.out)
}

// neverSays checks that no alert and no line of the log has sub.
func (r *rig) neverSays(sub string) {
	r.t.Helper()
	if all := strings.Join(r.h.S.Notifications, "\n") + strings.Join(r.h.S.Bodies, "\n") + r.out.String(); strings.Contains(all, sub) {
		r.t.Fatalf("something says %q: %s", sub, all)
	}
}

func (r *rig) snapshots() []string {
	ents, _ := os.ReadDir(filepath.Join(r.dir, "docker", "backbar-snapshots"))
	var out []string
	for _, e := range ents {
		out = append(out, e.Name())
	}
	return out
}

func TestDataUpdateOpensTheNewVersion(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: addColumn + records("0002_add.sql", "2"), Upload: "+uploads/new.txt"})
	// What the renderer writes for an app that declares nothing.
	b := r.h.S.Releases[fake.Dir(B)]
	s0 := b.Services["notes"]
	s0.Labels = map[string]string{serverClaim: "incompatible"}
	b.Services["notes"] = s0
	if code := r.run("auto"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.served(notesV2, "2")
	if r.h.S.Link != fake.Dir(B) || r.h.S.LastDeployed != B || r.h.S.Containers["deploy-web-1"].Image != "web@sha256:02" {
		t.Fatalf("link %s last %s", r.h.S.Link, r.h.S.LastDeployed)
	}
	x := r.last().Safe["notes"]
	if x == nil || x.Phase != journal.Opened || x.NotRehearsed != "" || r.last().Schema != journal.SchemaSafe {
		t.Fatalf("record %+v", x)
	}
	log := strings.Join(r.h.S.Log, "\n")
	want := []string{"private notes@sha256:02 check=true live=false", "private notes@sha256:02 check=false live=false",
		"close notes", "halt deploy-notes-1", "private notes@sha256:02 check=true live=true", "switch ", "up notes notes@sha256:02", "open notes"}
	at := 0
	for _, w := range want {
		i := strings.Index(log[at:], w)
		if i < 0 {
			t.Fatalf("%q did not come in its order:\n%s", w, log)
		}
		at += i
	}
	if s := r.snapshots(); len(s) != 1 || s[0] != x.Snapshot {
		t.Fatalf("snapshots %v", s)
	}
	led, err := r.engine().Ledgers.Load("notes")
	if err != nil || led.Pending != nil || led.Attempts != 0 || len(led.Opened) != 2 || led.Opened[0].Data != fake.Value("1") || led.Opened[1].Data != fake.Value("2") {
		t.Fatalf("ledger %+v %v", led, err)
	}
}

func TestEqualDataIsSwappedWithoutAPause(t *testing.T) {
	r := notesRig(t, fake.App{Version: 1, Labels: map[string]string{appdata.LabelData: fake.Value("1")}})
	// The server says incompatible, which is what a declaration defaults to.
	b := r.h.S.Releases[fake.Dir(B)]
	s := b.Services["notes"]
	s.Labels = map[string]string{serverClaim: "incompatible"}
	b.Services["notes"] = s
	if code := r.run("auto"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	if len(r.last().Safe) > 0 || len(r.snapshots()) > 0 || r.last().Schema != journal.SchemaVersion {
		t.Fatalf("a safe update ran for equal data: %+v %v", r.last().Safe, r.snapshots())
	}
	r.served(notesV2, "1")
}

// onlyNotesChanges makes the other services the same in both releases, so
// that only notes can decide whether a rollback is allowed.
func onlyNotesChanges(r *rig) {
	a, b := r.h.S.Releases[fake.Dir(A)], r.h.S.Releases[fake.Dir(B)]
	b.Services["web"], b.Services["api"] = a.Services["web"], a.Services["api"]
	b.Files = a.Files
}

func TestEqualDataRollsBackByItself(t *testing.T) {
	r := notesRig(t, fake.App{Version: 1, Labels: map[string]string{appdata.LabelData: fake.Value("1")}})
	onlyNotesChanges(r)
	r.h.S.Fail["probes:"+fake.Dir(B)] = true
	if code := r.run("auto"); code != engine.ExitRolledBack {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.served(notesV1, "1")
}

func TestChangedDataIsNeverRolledBackByItself(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: addColumn})
	onlyNotesChanges(r)
	// The server's own label claims that going back is safe.
	b := r.h.S.Releases[fake.Dir(B)]
	s := b.Services["notes"]
	s.Labels = map[string]string{serverClaim: "compatible"}
	b.Services["notes"] = s
	r.h.S.Fail["probes:"+fake.Dir(B)] = true
	if code := r.run("auto"); code != engine.ExitLiveNotRolledBack {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.served(notesV2, "2")
	r.alerted("nothing shows that the previous version of notes can read the data")
}

// A release with no label, after one that had it, is not known to read the
// data, whatever the server repo says of it.
func TestALegacyVersionAfterALabelledOneIsNotRolledBack(t *testing.T) {
	for _, l := range []map[string]string{{}, {appdata.LabelData: "", appdata.LabelChanges: ""}} {
		legacyIsNotRolledBack(t, l)
	}
}

func legacyIsNotRolledBack(t *testing.T, image map[string]string) {
	t.Helper()
	r := notesRig(t, fake.App{Version: 1, Labels: image})
	onlyNotesChanges(r)
	b := r.h.S.Releases[fake.Dir(B)]
	s := b.Services["notes"]
	s.Labels = map[string]string{serverClaim: "none", plan.LabelStrategy: plan.BlueGreen}
	b.Services["notes"] = s
	r.h.S.Fail["probes:"+fake.Dir(B)] = true
	if code := r.run("auto"); code != engine.ExitLiveNotRolledBack {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	if r.last().Relays["notes"] != nil {
		t.Fatal("two versions ran side by side")
	}
}

// Every refusal leaves the old version serving, holds the commit and alerts.
func TestRefusedBeforeThePause(t *testing.T) {
	const damaged = "the label run.backbar.data-changes cannot be used"
	closes := rewrites + records("0002_close.sql", "2")
	for name, c := range map[string]struct {
		app   fake.App
		setup func(*rig)
		says  string
	}{
		"the check exits half way":    {app: fake.App{Migrate: addColumn + ";" + rewrites, Fails: "check-exits"}, says: "did not pass its check on a copy"},
		"the check hangs":             {app: fake.App{Migrate: addColumn, Fails: "check-hangs"}, says: "was not ready within"},
		"it does not start as usual":  {app: fake.App{Migrate: addColumn, Fails: "copy-start"}, says: "did not start as usual on that copy"},
		"it rewrites rows":            {app: fake.App{Migrate: rewrites}, says: "would change state in 412 of 415 existing rows of notes"},
		"it deletes rows":             {app: fake.App{Migrate: "DELETE FROM notes WHERE id=1"}, says: "would remove 1 of 415 existing rows of notes"},
		"it changes keys":             {app: fake.App{Migrate: "UPDATE notes SET id=id+1000 WHERE id<3"}, says: "would remove 2 of 415 existing rows of notes"},
		"it drops a table":            {app: fake.App{Migrate: "ALTER TABLE notes RENAME TO n2"}, says: "would remove the table notes, which holds 415 rows"},
		"it deletes an upload":        {app: fake.App{Migrate: addColumn, Upload: "-uploads/map.txt"}, says: "remove 1 of 2 existing files"},
		"another column is declared":  {app: fake.App{Migrate: closes, Labels: declares("0002_close.sql", "2", `"notes.body"`)}, says: "412 of 415"},
		"another digest is declared":  {app: fake.App{Migrate: closes, Labels: declares("0002_close.sql", "3", `"notes.*"`)}, says: "412 of 415"},
		"another name is declared":    {app: fake.App{Migrate: closes, Labels: declares("0003_close.sql", "2", `"notes.*"`)}, says: "412 of 415"},
		"the migration is not new":    {app: fake.App{Migrate: rewrites, Labels: declares("0001_first.sql", "1", `"notes.*"`)}, says: "412 of 415"},
		"the migration did not run":   {app: fake.App{Migrate: rewrites, Labels: declares("0002_close.sql", "2", `"notes.*"`)}, says: "412 of 415"},
		"an old record gets a digest": {app: fake.App{Migrate: rewrites + ";UPDATE kit_migrations SET sha256='" + strings.Repeat("2", 64) + "'", Labels: declares("0001_first.sql", "2", `"notes.*"`)}, says: "412 of 415"},
		"a column covers no rows":     {app: fake.App{Migrate: "DELETE FROM notes WHERE id=1" + records("0002_close.sql", "2"), Labels: declares("0002_close.sql", "2", `"notes.state","notes.id","notes.body"`)}, says: "remove 1 of 415"},
		"the declaration is damaged":  {app: fake.App{Migrate: addColumn, Labels: labels(appdata.LabelChanges, "notes:changed")}, says: damaged},
		"the declaration is empty":    {app: fake.App{Migrate: closes, Labels: labels(appdata.LabelChanges, "")}, says: "412 of 415"},
		"damaged, and unrehearsed": {app: fake.App{Migrate: addColumn, Labels: labels(appdata.LabelChanges, "notes:changed")}, setup: func(r *rig) {
			onlyNotesChanges(r)
			r.h.S.MemAvailable = 1 << 20
		}, says: damaged},
		"everything is declared": {app: fake.App{Migrate: closes, Labels: declares("0002_close.sql", "2", `"*.*"`)}, says: damaged},
		"the label is damaged":   {app: fake.App{Labels: labels(appdata.LabelData, "sha256:22")}, says: "not a data fingerprint"},
		"there is no room":       {app: fake.App{Migrate: addColumn}, setup: func(r *rig) { r.h.S.DiskFree = 1<<30 + 1000 }, says: "no room to keep a copy"},
	} {
		t.Run(name, func(t *testing.T) {
			r := notesRig(t, c.app)
			if c.setup != nil {
				c.setup(r)
			}
			if code := r.run("auto"); code != engine.ExitHeld {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			r.served(notesV1, "1")
			r.alerted(c.says)
			if r.h.S.Link != fake.Dir(A) || r.h.S.Hold != B || len(r.snapshots()) > 0 || strings.Contains(strings.Join(r.h.S.Log, " "), "halt") {
				t.Fatalf("link %s hold %s snapshots %v log %v", r.h.S.Link, r.h.S.Hold, r.snapshots(), r.h.S.Log)
			}
		})
	}
}

func TestADeclaredOrAcceptedChangeGoesAhead(t *testing.T) {
	for _, targets := range []string{`"notes.state"`, `"Notes.*"`} {
		r := notesRig(t, fake.App{Migrate: rewrites + records("0002_close.sql", "2"), Labels: declares("0002_close.sql", "2", targets)})
		if code := r.run("auto"); code != engine.ExitOK {
			t.Fatalf("declared %s: exit %d\n%s", targets, code, r.out)
		}
		r.served(notesV2, "2")
	}
	r := notesRig(t, fake.App{Migrate: rewrites})
	if code := r.engine().Run(engine.Options{Action: "deploy", AcceptData: A}); code != engine.ExitFailed {
		t.Fatalf("an acceptance of another release: exit %d\n%s", code, r.out)
	}
	r.served(notesV1, "1")
	if code := r.engine().Run(engine.Options{Action: "deploy", AcceptData: B}); code != engine.ExitOK {
		t.Fatalf("accepted: exit %d\n%s", code, r.out)
	}
	r.served(notesV2, "2")
}

// People go on saving while the new version is tried on a copy. moves gives
// every save another key, so the copy, which has none, shows no change.
const moves = "UPDATE saves SET id=id+1000"

func TestASaveMadeDuringTheTrialIsCompared(t *testing.T) {
	const late = "The trial on a copy of the data did not show this."
	accept := engine.Options{Action: "deploy", AcceptData: B}

	r := notesRig(t, fake.App{Migrate: moves})
	if code := r.run("auto"); code != engine.ExitHeld || r.last().Safe["notes"].NotRehearsed != "" {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.served(notesV1, "1")
	r.alerted("existing rows of saves, and no migration in this update declares that. " + late + " An acceptance covers only the changes that the next trial shows.")
	r.neverSays("--accept-data-changes")
	if len(r.snapshots()) > 0 || !strings.Contains(strings.Join(r.h.S.Log, " "), "halt") {
		t.Fatalf("snapshots %v log %v", r.snapshots(), r.h.S.Log)
	}
	// The next trial has those saves, and people make more during it. They
	// are more rows of the kind that the person accepts.
	if code := r.engine().Run(accept); code != engine.ExitOK {
		t.Fatalf("accepted: exit %d\n%s", code, r.out)
	}
	r.served(notesV2, "2")

	r = notesRig(t, fake.App{Migrate: moves + records("0002_move.sql", "2"), Labels: declares("0002_move.sql", "2", `"saves.*"`)})
	if code := r.run("auto"); code != engine.ExitOK {
		t.Fatalf("declared: exit %d\n%s", code, r.out)
	}
	r.served(notesV2, "2")

	// A person who accepts one kind of change has not accepted another.
	r = notesRig(t, fake.App{Migrate: rewrites + ";" + moves})
	if code := r.engine().Run(accept); code != engine.ExitHeld {
		t.Fatalf("another kind of change: exit %d\n%s", code, r.out)
	}
	r.served(notesV1, "1")
	r.alerted("because the update of notes would remove")
	r.alerted(late)
}

// Failures after the page has closed and before it opens put everything back.
func TestPutBackBeforeOpening(t *testing.T) {
	noMemory := func(r *rig) {
		onlyNotesChanges(r)
		r.h.S.MemAvailable = 1 << 20
	}
	fail := func(what string) func(*rig) { return func(r *rig) { r.h.S.Fail[what] = true } }
	for name, c := range map[string]struct {
		app   fake.App
		setup func(*rig)
		code  int
		says  string
	}{
		"the live check fails":            {fake.App{Migrate: addColumn, Fails: "live-check"}, nil, engine.ExitHeld, "did not pass its check on the data"},
		"unrehearsed, and it rewrites":    {fake.App{Migrate: rewrites}, noMemory, engine.ExitHeld, "412 of 415"},
		"unrehearsed, and it fails half":  {fake.App{Migrate: rewrites + ";" + addColumn, Fails: "check-exits"}, noMemory, engine.ExitHeld, "stopped before it was ready"},
		"the container does not stop":     {fake.App{Migrate: addColumn}, fail("halt"), engine.ExitHeld, "could not be stopped"},
		"Caddy cannot close it":           {fake.App{Migrate: addColumn}, fail("close"), engine.ExitHeld, "could not close"},
		"a backup is running":             {fake.App{Migrate: addColumn}, fail("backup-lock"), engine.ExitHeld, "a backup is running"},
		"the backup set cannot go in":     {fake.App{Migrate: addColumn}, fail("backup-set"), engine.ExitFailed, ""},
		"the release cannot be switched":  {fake.App{Migrate: addColumn}, fail("switch"), engine.ExitFailed, ""},
		"another app's deploy hook fails": {fake.App{Migrate: addColumn}, fail("hooks"), engine.ExitFailed, ""},
	} {
		t.Run(name, func(t *testing.T) {
			r := notesRig(t, c.app)
			if c.setup != nil {
				c.setup(r)
			}
			if code := r.run("auto"); code != c.code {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			r.served(notesV1, "1")
			if c.says != "" {
				r.alerted(c.says)
			}
			if len(r.snapshots()) > 0 {
				t.Fatalf("left behind: %v", r.snapshots())
			}
		})
	}
}

// A deploy that stopped after its switch leaves a live release that names an
// image nobody ran. The way back, and the snapshot's record, go by the release
// that the running version came from.
func TestTheRunningVersionIsNotTheLiveRelease(t *testing.T) {
	stoppedAt := strings.Repeat("c", 40)
	stopped := func(t *testing.T, next fake.App) *rig {
		r := notesRig(t, next)
		live := *r.h.S.Releases[fake.Dir(A)]
		live.Commit, live.Services = stoppedAt, map[string]fake.Svc{}
		for n, s := range r.h.S.Releases[fake.Dir(A)].Services {
			live.Services[n] = s
		}
		live.Services["notes"] = fake.Svc{Image: "notes@sha256:03", Volumes: map[string]string{"/data": "notes"}}
		r.h.AddRelease(&live)
		r.h.S.Link = fake.Dir(stoppedAt)
		r.h.S.Ancestors[B] = []string{A, stoppedAt}
		r.h.Save()
		return r
	}
	r := stopped(t, fake.App{Migrate: addColumn, Fails: "live-check"})
	r.h.S.Fail["pruned"] = true
	if code := r.run("auto"); code != engine.ExitHeld {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.served(notesV1, "1")

	r = stopped(t, fake.App{Migrate: addColumn})
	if code := r.run("auto"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.served(notesV2, "2")
	metas, _, err := r.engine().Snapshots.List()
	if err != nil || len(metas) != 1 || metas[0].Commit != A {
		t.Fatalf("the snapshot's record: %+v %v", metas, err)
	}
}

func TestNotRehearsedSaysSo(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: addColumn})
	onlyNotesChanges(r)
	r.h.S.MemAvailable = 1 << 20
	if code := r.run("auto"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.served(notesV2, "2")
	if !strings.Contains(r.last().Safe["notes"].NotRehearsed, "memory") || !strings.Contains(r.out.String(), "An ordinary start was not tried either") {
		t.Fatalf("%+v\n%s", r.last().Safe["notes"], r.out)
	}
}

// After the page opens nothing goes back: the service stays closed on the new
// data, the commit is held, and the next good version brings it up.
// The daily clean-up leaves the snapshot that an unfinished update still
// needs, however long the server was off.
func TestCleaningUpSparesAnUnfinishedUpdate(t *testing.T) {
	for _, phase := range []journal.Phase{journal.Checking, journal.Checked, journal.Restoring} {
		app := fake.App{Migrate: addColumn}
		if phase == journal.Restoring {
			app.Fails = "live-check"
		}
		r := notesRig(t, app)
		e := r.engine()
		e.CrashPoint = func(p string) {
			if p == "safe:notes:"+string(phase) {
				panic("killed")
			}
		}
		func() {
			defer func() { _ = recover() }()
			e.Run(engine.Options{Action: "auto"})
		}()
		later := r.engine()
		later.C.SnapshotAge, later.C.SnapshotKeep = 0, 0
		later.ExpireSnapshots()
		if len(r.snapshots()) != 1 {
			t.Fatalf("%s: left %v\n%s", phase, r.snapshots(), r.out)
		}
		r.run("auto")
		nothingLost(t, r.h, r.out.String())
		if r.h.S.Closed["notes"] {
			t.Fatalf("%s: still closed\n%s", phase, r.out)
		}
	}
}

// Compose calls the new version healthy, and it does not answer as ready:
// people are not sent to it, on the first try or on a later one.
func TestThePageOpensOnlyOnAnAnswer(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: addColumn})
	r.h.S.Answer = map[string]int{"notes/readyz": 503}
	for _, action := range []string{"auto", "deploy"} {
		if code := r.run(action); code != engine.ExitLiveNotRolledBack {
			t.Fatalf("%s: exit %d\n%s", action, code, r.out)
		}
		if !r.h.S.Closed["notes"] || r.version() != "2" {
			t.Fatalf("%s: closed %v data %s\n%s", action, r.h.S.Closed, r.version(), r.out)
		}
		nothingLost(t, r.h, r.out.String())
	}
	r.h.S.Answer = nil
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.served(notesV2, "2")
}

func TestAFailureAfterOpeningGoesForwardOnly(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: addColumn, Fails: "live-start"})
	if code := r.run("auto"); code != engine.ExitLiveNotRolledBack {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	c := r.h.S.Containers["deploy-notes-1"]
	if c.Image != notesV2 || r.version() != "2" || !r.h.S.Closed["notes"] || r.h.S.Hold != B {
		t.Fatalf("%+v data %s closed %v hold %s\n%s", c, r.version(), r.h.S.Closed, r.h.S.Hold, r.out)
	}
	if p := r.h.S.Page["notes"]; p != "alerted" {
		t.Fatalf("the page is %q", p)
	}
	nothingLost(t, r.h, r.out.String())
	r.alerted("The data has not been put back")
	id := r.last().Safe["notes"].Snapshot
	r.alerted(id)
	if err := r.engine().Snapshots.Restore(id, false); err == nil {
		t.Fatal("the engine could restore a snapshot from before an opening")
	}
	// Still broken, and now the alert does not go out either: a second try
	// fails the same way, loses nothing and does not claim an alert.
	r.h.S.Fail["notify"] = true
	if code := r.run("deploy"); code != engine.ExitLiveNotRolledBack {
		t.Fatalf("second run: exit %d\n%s", code, r.out)
	}
	nothingLost(t, r.h, r.out.String())
	if r.h.S.Hold != B {
		t.Fatalf("hold %q", r.h.S.Hold)
	}
	if p := r.h.S.Page["notes"]; p != "stopped" {
		t.Fatalf("the page is %q", p)
	}
	if !r.h.S.Closed["notes"] {
		t.Fatal("the page opened on a version that does not answer")
	}
	// The cause is gone, and the same version comes up.
	r.h.S.Apps[notesV2].Fails = ""
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("third run: exit %d\n%s", code, r.out)
	}
	r.served(notesV2, "2")
}

// A fix that changes the data again, after a version that opened and failed.
// If the fix fails too, the version from before the first update must not be
// started on data it cannot read.
func TestAFixThatChangesTheDataAgain(t *testing.T) {
	for _, fixFails := range []string{"", "live-check"} {
		r := notesRig(t, fake.App{Migrate: addColumn, Fails: "live-start"})
		r.run("auto")
		const v3 = "notes@sha256:03"
		c := strings.Repeat("c", 40)
		rel := *r.h.S.Releases[fake.Dir(B)]
		rel.Commit, rel.Services = c, map[string]fake.Svc{}
		for n, s := range r.h.S.Releases[fake.Dir(B)].Services {
			rel.Services[n] = s
		}
		rel.Services["notes"] = fake.Svc{Image: v3, Volumes: map[string]string{"/data": "notes"}}
		r.h.S.Apps[v3] = &fake.App{Version: 3, Migrate: "ALTER TABLE notes ADD COLUMN colour TEXT", Fails: fixFails, Labels: map[string]string{appdata.LabelData: fake.Value("3")}}
		r.h.AddRelease(&rel)
		r.h.S.Ancestors[c] = []string{A, B}
		r.h.S.Tip = c
		code := r.run("auto")
		if fixFails == "" {
			if code != engine.ExitOK {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			r.served(v3, "3")
			continue
		}
		if code != engine.ExitHeld || r.version() != "2" || !r.h.S.Closed["notes"] {
			t.Fatalf("exit %d data %s closed %v\n%s", code, r.version(), r.h.S.Closed, r.out)
		}
		nothingLost(t, r.h, r.out.String())
	}
}

func TestAServiceThatCannotBePutBackKeepsItsPageClosed(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: addColumn, Fails: "live-check"})
	r.h.S.Fail["resume"], r.h.S.Fail["up:notes"] = true, true
	if code := r.run("auto"); code != engine.ExitAttention {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.alerted("could not be started again")
	if p := r.h.S.Page["notes"]; p != "alerted" {
		t.Fatalf("the page is %q", p)
	}
	if !r.h.S.Closed["notes"] || r.version() != "1" {
		t.Fatalf("closed %v data %s", r.h.S.Closed, r.version())
	}
	// Somebody starts the previous version, and the next run opens its page.
	c := r.h.S.Containers["deploy-notes-1"]
	c.Running, c.Ready = true, true
	r.run("auto")
	r.served(notesV1, "1")
}

// The disk fills in the middle of the pause, so that not even the journal can
// be written. The old version must still come back, and what people save
// after that must outlive the next run, which reads an out-of-date record.
func TestTheWayBackWithoutAJournal(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: addColumn})
	dir := filepath.Join(r.dir, "journal")
	e := r.engine()
	e.CrashPoint = func(p string) {
		if p == "safe:notes:checking" {
			// A file in the folder's place stops root as well.
			_ = os.Rename(dir, dir+".away")
			_ = os.WriteFile(dir, nil, 0o600)
		}
	}
	code := e.Run(engine.Options{Action: "auto"})
	if os.Remove(dir) != nil || os.Rename(dir+".away", dir) != nil {
		t.Fatal("the journal's folder was not taken away")
	}
	if code != engine.ExitFailed {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.served(notesV1, "1")
	if n := len(r.h.S.Acked); n < 3 || !strings.HasPrefix(r.h.S.Acked[n-1], "person-") {
		t.Fatalf("nobody used the app after it came back: %v", r.h.S.Acked)
	}
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("the next run: exit %d\n%s", code, r.out)
	}
	r.served(notesV2, "2")
}

func TestAPrunedContainerIsMadeAgain(t *testing.T) {
	r := notesRig(t, fake.App{Migrate: addColumn, Fails: "live-check"})
	e := r.engine()
	e.CrashPoint = func(p string) {
		if p == "safe:notes:restored" {
			delete(r.h.S.Containers, "deploy-notes-1")
		}
	}
	if code := e.Run(engine.Options{Action: "auto"}); code != engine.ExitHeld {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.served(notesV1, "1")
}

func TestTwoInterruptedAttemptsHold(t *testing.T) {
	twoInterruptedAttempts(t, notesRig(t, fake.App{Migrate: addColumn}))
	r := notesRig(t, fake.App{Migrate: addColumn})
	noRehearsal(r)
	twoInterruptedAttempts(t, r)
}

// noRehearsal leaves too little memory to run two versions at once.
func noRehearsal(r *rig) {
	onlyNotesChanges(r)
	r.h.S.MemAvailable = 1 << 20
}

func twoInterruptedAttempts(t *testing.T, r *rig) {
	t.Helper()
	for i := 0; i < 2; i++ {
		e := r.engine()
		e.CrashPoint = func(p string) {
			if p == "safe:notes:checking" {
				panic("killed")
			}
		}
		func() {
			defer func() { _ = recover() }()
			e.Run(engine.Options{Action: "auto"})
		}()
	}
	if code := r.run("auto"); code != engine.ExitHeld {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	r.alerted("cut short twice")
	r.served(notesV1, "1")
}

func TestLayoutsThatCannotBePutBackWait(t *testing.T) {
	for name, setup := range map[string]func(*rig, *fake.Svc){
		"an odd volume":     func(r *rig, _ *fake.Svc) { r.h.S.Fail["odd-volume"] = true },
		"a server folder":   func(_ *rig, s *fake.Svc) { s.Mounts = []string{"apps/notes/data"} },
		"another account":   func(_ *rig, s *fake.Svc) { s.User = "1002" },
		"a new volume":      func(_ *rig, s *fake.Svc) { s.Volumes["/more"] = "more" },
		"no volume it had":  func(_ *rig, s *fake.Svc) { s.Volumes = map[string]string{"/data": "other"} },
		"a hook of its own": func(r *rig, _ *fake.Svc) { r.h.S.Releases[fake.Dir(B)].Hooks = []string{"notes"} },
		"a shared volume": func(r *rig, _ *fake.Svc) {
			r.h.S.Releases[fake.Dir(B)].Services["worker"] = fake.Svc{Image: notesV2, Volumes: map[string]string{"/data": "notes"}}
		},
		"a database beside it and no volume": func(r *rig, s *fake.Svc) {
			s.Networks, s.Volumes = []string{"notes_backend"}, nil
			r.h.S.Containers["deploy-notes-1"].Volumes = nil
			r.h.S.Releases[fake.Dir(B)].Services["notes-db"] = fake.Svc{Image: "postgres@sha256:01", Networks: []string{"notes_backend"}, Volumes: map[string]string{"/var/lib/postgresql": "pg"}}
		},
		"a database beside it": func(r *rig, s *fake.Svc) {
			s.Networks = []string{"notes_backend"}
			r.h.S.Releases[fake.Dir(B)].Services["notes-db"] = fake.Svc{Image: "postgres@sha256:01", Networks: []string{"notes_backend"}, Volumes: map[string]string{"/var/lib/postgresql": "pg"}}
		},
	} {
		t.Run(name, func(t *testing.T) {
			r := notesRig(t, fake.App{Migrate: addColumn})
			b := r.h.S.Releases[fake.Dir(B)]
			s := b.Services["notes"]
			s.Volumes = map[string]string{"/data": "notes"}
			s.Labels = map[string]string{serverClaim: "compatible"}
			setup(r, &s)
			b.Services["notes"] = s
			if code := r.run("auto"); code != engine.ExitHeld {
				t.Fatalf("exit %d\n%s", code, r.out)
			}
			r.served(notesV1, "1")
			r.alerted("Deploy needs you: the update of notes")
		})
	}
}

// A sign-in gateway answers for every app. It is never closed, rehearsed or
// run beside another, however it is recognised.
func TestAGatewayIsNeverPaused(t *testing.T) {
	image := map[string]string{"org.backbar.gateway.build": "standard"}
	for name, setup := range map[string]func(*rig, *fake.Svc){
		"by its image":         func(r *rig, _ *fake.Svc) { maps.Copy(r.h.S.Apps[notesV2].Labels, image) },
		"by its restore guard": func(_ *rig, s *fake.Svc) { s.Env = map[string]string{"RESTORE_GUARD_DIR": "/guard"} },
	} {
		for _, equal := range []bool{true, false} {
			t.Run(fmt.Sprintf("%s, equal %v", name, equal), func(t *testing.T) {
				next := fake.App{Migrate: addColumn}
				if equal {
					next = fake.App{Version: 1, Labels: map[string]string{appdata.LabelData: fake.Value("1")}}
				}
				r := notesRig(t, next)
				onlyNotesChanges(r)
				b := r.h.S.Releases[fake.Dir(B)]
				s := b.Services["notes"]
				s.Labels = map[string]string{serverClaim: "compatible"}
				if equal {
					s.Labels = nil // the equal values are evidence enough
				}
				setup(r, &s)
				b.Services["notes"] = s
				// A kit app would run beside its old version by default.
				r.h.S.Apps[notesV2].Labels["org.vps-app-kit.declaration"] = "{}" // retired-term-ok: the label images carry
				r.h.S.Fail["probes:"+fake.Dir(B)] = equal
				code := r.run("auto")
				if equal && code != engine.ExitRolledBack || !equal && code != engine.ExitHeld {
					t.Fatalf("exit %d\n%s", code, r.out)
				}
				r.served(notesV1, "1")
				for _, l := range r.h.S.Log {
					if strings.HasPrefix(l, "close ") {
						t.Fatalf("the gateway was closed: %v", r.h.S.Log)
					}
				}
				if rec := r.last(); len(r.snapshots()) > 0 || len(rec.Safe) > 0 || rec.Relays["notes"] != nil {
					t.Fatalf("snapshots %v safe %v relays %v", r.snapshots(), rec.Safe, rec.Relays)
				}
			})
		}
	}
}

// ---- killed at every step --------------------------------------------------

func TestCrashDuringADataUpdate(t *testing.T) {
	for _, then := range []string{"deploy", "auto"} {
		runCrashScenario(t, scenario{
			name: "data update, then " + then, then: then,
			setup: func(h *fake.Host) { fake.Notes(h, filepath.Dir(h.Path), fake.App{Migrate: addColumn}) },
			check: func(t *testing.T, h *fake.Host, code int, out string) {
				nothingLost(t, h, out)
				r := &rig{t: t, h: h}
				c := h.S.Containers["deploy-notes-1"]
				if code != engine.ExitOK || c.Image != notesV2 || !c.Running || r.version() != "2" || h.S.Closed["notes"] {
					t.Fatalf("exit %d %+v data %s closed %v\n%s", code, c, r.version(), h.S.Closed, out)
				}
			},
		})
	}
}

func TestCrashWhilePuttingADataUpdateBack(t *testing.T) {
	for name, setup := range map[string]func(*fake.Host){
		"live check fails": func(h *fake.Host) {
			fake.Notes(h, filepath.Dir(h.Path), fake.App{Migrate: addColumn, Fails: "live-check"})
		},
		"unrehearsed and undeclared": func(h *fake.Host) {
			fake.Notes(h, filepath.Dir(h.Path), fake.App{Migrate: rewrites})
			onlyNotesChanges(&rig{h: h})
			h.S.MemAvailable = 1 << 20
		},
		"undeclared, and seen only on the live data": func(h *fake.Host) {
			fake.Notes(h, filepath.Dir(h.Path), fake.App{Migrate: moves})
		},
		"hook fails": func(h *fake.Host) {
			fake.Notes(h, filepath.Dir(h.Path), fake.App{Migrate: addColumn})
			h.S.Fail["hooks"] = true
		},
	} {
		runCrashScenario(t, scenario{
			name: name, setup: setup,
			check: func(t *testing.T, h *fake.Host, code int, out string) {
				nothingLost(t, h, out)
				r := &rig{t: t, h: h}
				c := h.S.Containers["deploy-notes-1"]
				if code == engine.ExitOK || c.Image != notesV1 || !c.Running || c.Restart != "unless-stopped" || r.version() != "1" || h.S.Closed["notes"] {
					t.Fatalf("exit %d %+v data %s closed %v\n%s", code, c, r.version(), h.S.Closed, out)
				}
			},
		})
	}
}

func TestCrashWhenTheOpenedVersionFails(t *testing.T) {
	runCrashScenario(t, scenario{
		name: "opened version fails",
		setup: func(h *fake.Host) {
			fake.Notes(h, filepath.Dir(h.Path), fake.App{Migrate: addColumn, Fails: "live-start"})
		},
		check: func(t *testing.T, h *fake.Host, code int, out string) {
			nothingLost(t, h, out)
			r := &rig{t: t, h: h}
			c := h.S.Containers["deploy-notes-1"]
			if code != engine.ExitLiveNotRolledBack || c.Image != notesV2 || r.version() != "2" || !h.S.Closed["notes"] {
				t.Fatalf("exit %d %+v data %s closed %v\n%s", code, c, r.version(), h.S.Closed, out)
			}
		},
	})
}
