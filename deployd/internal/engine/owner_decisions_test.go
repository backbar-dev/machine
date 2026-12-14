package engine_test

import (
	"strings"
	"testing"

	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/fake"
	"github.com/backbar-dev/machine/deployd/internal/journal"
)

// The owner's decisions of 2026-12-07 (inbox items 14 and 21).

func setMigration(r *rig, svc, m string) {
	for _, d := range []string{fake.Dir(A), fake.Dir(B)} {
		x := r.h.S.Releases[d].Services[svc]
		labels := map[string]string{}
		for k, v := range x.Labels {
			labels[k] = v
		}
		if m == "" {
			delete(labels, "vps-scaffold.deploy.migration")
		} else {
			labels["vps-scaffold.deploy.migration"] = m
		}
		x.Labels = labels
		r.h.S.Releases[d].Services[svc] = x
	}
}

// Item 21: a failed deploy whose changed images all declare their data safe
// rolls back; the previous image serves again and the commit is held.
func TestItem21DeclaredSafeImageChangeRollsBack(t *testing.T) {
	r := newRig(t)
	setMigration(r, "api", "none")
	r.h.S.Fail["probes:"+fake.Dir(B)] = true
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitRolledBack {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	s := r.h.S
	if r.last().State != journal.RolledBack || s.Link != fake.Dir(A) || s.Hold != B {
		t.Fatalf("state %s link %s hold %s\n%s", r.last().State, s.Link, s.Hold, r.out)
	}
	if s.Containers["deploy-web-1"].Image != "web@sha256:01" || s.Containers["deploy-api-1"].Image != "api@sha256:01" {
		t.Fatalf("the previous images must serve again: %+v", s.Containers)
	}
	n := 0
	for _, x := range s.Notifications {
		if strings.HasPrefix(x, "Deploy probes failed") {
			n++
		}
	}
	if n != 1 || !r.hasNotification("rolled back to aaaaaaa") {
		t.Fatalf("expected one alert: %v", s.Notifications)
	}
}

// Item 21: an undeclared migration stays live, held, and the alert says how
// to declare one.
func TestItem21UndeclaredStaysLiveHeld(t *testing.T) {
	r := newRig(t)
	setMigration(r, "api", "")
	r.h.S.Fail["probes:"+fake.Dir(B)] = true
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitLiveNotRolledBack {
		t.Fatalf("exit %d", code)
	}
	o := r.last().Outcome
	if r.h.S.Link != fake.Dir(B) || r.h.S.Hold != B || !strings.Contains(o, "does not declare") || !strings.Contains(o, "declare vps-scaffold.deploy.migration: none (or compatible)") {
		t.Fatalf("link %s hold %s outcome %s", r.h.S.Link, r.h.S.Hold, o)
	}
}

// Item 21: an incompatible migration stays live, held, with the reason.
func TestItem21IncompatibleStaysLiveHeld(t *testing.T) {
	r := newRig(t)
	setMigration(r, "api", "incompatible")
	r.h.S.Fail["probes:"+fake.Dir(B)] = true
	r.h.Save()
	r.run("deploy")
	if r.h.S.Link != fake.Dir(B) || r.h.S.Hold != B || !strings.Contains(r.last().Outcome, "declares an incompatible migration") {
		t.Fatalf("link %s hold %s outcome %s", r.h.S.Link, r.h.S.Hold, r.last().Outcome)
	}
}

// Item 21: a changed hook stays live and held.
func TestItem21ChangedHookStaysLiveHeld(t *testing.T) {
	r := newRig(t)
	setMigration(r, "api", "none")
	r.h.S.Releases[fake.Dir(B)].Files["apps/api/deploy.sh"] = "#!/bin/sh\n"
	r.h.S.Fail["probes:"+fake.Dir(B)] = true
	r.h.Save()
	r.run("deploy")
	if r.h.S.Link != fake.Dir(B) || r.h.S.Hold != B || !strings.Contains(r.last().Outcome, "changed an app deploy hook") {
		t.Fatalf("link %s hold %s outcome %s", r.h.S.Link, r.h.S.Hold, r.last().Outcome)
	}
}

// Item 14: a kit app with no strategy label that declares migration none is
// switched without downtime by default; the same app on a non-kit image is
// recreated.
func TestItem14KitAppSwitchedWithoutDowntimeByDefault(t *testing.T) {
	r := newRig(t)
	setMigration(r, "api", "none")
	r.h.S.KitImages = map[string]bool{"api@sha256:02": true}
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	if x := r.last().Relays["api"]; x == nil || !x.CandidateGone || x.NewRelease != "api-r2" {
		t.Fatalf("api was not relayed: %+v\n%s", r.last().Relays, r.out)
	}
	r.noViolations()

	r2 := newRig(t)
	setMigration(r2, "api", "none")
	r2.h.Save()
	r2.run("deploy")
	if _, ok := r2.last().Relays["api"]; ok {
		t.Fatal("a non-kit image must not be relayed by default")
	}
}

// Item 14: an app that opts out keeps the plain restart even when it is a
// kit app that declares no migration.
func TestItem14OptOutKeepsTheRestart(t *testing.T) {
	r := newRig(t)
	setMigration(r, "api", "none")
	for _, d := range []string{fake.Dir(A), fake.Dir(B)} {
		x := r.h.S.Releases[d].Services["api"]
		x.Labels["vps-scaffold.deploy.strategy"] = "recreate"
		r.h.S.Releases[d].Services["api"] = x
	}
	r.h.S.KitImages = map[string]bool{"api@sha256:02": true}
	r.h.Save()
	r.run("deploy")
	if _, ok := r.last().Relays["api"]; ok {
		t.Fatal("an explicit recreate must not be relayed")
	}
}

// #259 review: the automatic rollback must not start a held image. A held
// service keeps the container it had (the previous release's) through the
// forward deploy and through the rollback.
func TestRollbackLeavesAHeldServiceAlone(t *testing.T) {
	r := newRig(t)
	setMigration(r, "web", "none")
	setMigration(r, "api", "none")
	r.h.S.PrecheckHeld = []string{"api"}
	r.h.S.Fail["probes:"+fake.Dir(B)] = true
	// A held service that was not running is not started, by the deploy or
	// by its rollback.
	delete(r.h.S.Containers, "deploy-api-1")
	r.h.Save()
	nlog := len(r.h.S.Log)
	if code := r.run("deploy"); code != engine.ExitRolledBack {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	if r.last().State != journal.RolledBack || r.h.S.Link != fake.Dir(A) {
		t.Fatalf("state %s link %s\n%s", r.last().State, r.h.S.Link, r.out)
	}
	for _, l := range r.h.S.Log[nlog:] {
		if strings.HasPrefix(l, "up api ") {
			t.Fatalf("the held api was brought up: %v", r.h.S.Log[nlog:])
		}
	}
	if _, ok := r.h.S.Containers["deploy-api-1"]; ok {
		t.Fatal("the held api, which was not running, was started")
	}
}

// #259 review N2: the pre-deploy check never runs an image a declaration
// held back; the helper is told to skip it.
func TestN2PrecheckSkipsDeclarationHeldServices(t *testing.T) {
	r := newRig(t)
	r.h.S.DeclHolds = []engine.Hold{{App: "api", Services: []string{"api"}, Why: "asks for more"}}
	r.h.Save()
	r.run("deploy")
	args := strings.Join(r.h.S.PrecheckArgs, " ")
	if !strings.Contains(args, "--skip api") {
		t.Fatalf("the held api was not skipped: %s", args)
	}
}

// #259 review N1: a rollback checks the release it restores; an image there
// that the server no longer allows is held and keeps the container it has.
func TestN1RollbackDoesNotRestoreAHeldImage(t *testing.T) {
	r := newRig(t)
	setMigration(r, "web", "none")
	setMigration(r, "api", "none")
	r.h.S.DeclHoldsPrev = []engine.Hold{{App: "api", Services: []string{"api"}, Why: "the old image asks for more"}}
	r.h.S.Fail["probes:"+fake.Dir(B)] = true
	r.h.Save()
	r.run("deploy")
	if r.last().State != journal.RolledBack || r.h.S.Link != fake.Dir(A) {
		t.Fatalf("state %s link %s\n%s", r.last().State, r.h.S.Link, r.out)
	}
	if got := r.h.S.Containers["deploy-api-1"].Image; got != "api@sha256:02" {
		t.Fatalf("api must keep the container it had, not go back to a held image: %s", got)
	}
	if r.h.S.Containers["deploy-web-1"].Image != "web@sha256:01" {
		t.Fatalf("web should be back on the previous image")
	}
}

// #259 review N1: when the check cannot run against the release being
// restored, nothing is rolled back; the deploy stays live and held.
func TestN1NoRollbackWhenTheCheckCannotRun(t *testing.T) {
	r := newRig(t)
	setMigration(r, "web", "none")
	setMigration(r, "api", "none")
	r.h.S.Fail["declarations:"+fake.Dir(A)] = true
	r.h.S.Fail["probes:"+fake.Dir(B)] = true
	r.h.Save()
	r.run("deploy")
	if r.h.S.Link != fake.Dir(B) || r.h.S.Hold != B || !strings.Contains(r.last().Outcome, "declaration check could not run against the previous release") {
		t.Fatalf("link %s hold %s outcome %s", r.h.S.Link, r.h.S.Hold, r.last().Outcome)
	}
}

// CRM-008: every compose step that may stop and start services is recorded
// in the journal with its start and end, naming the services, so a traffic
// check can tell a declared recreate window from a fault.
func TestRecreateWindowsAreJournalled(t *testing.T) {
	r := newRig(t)
	r.run("deploy")
	var starts, ends []string
	for _, h := range r.last().History {
		switch h.Name {
		case "recreate-start":
			starts = append(starts, h.Note)
		case "recreate-end":
			ends = append(ends, h.Note)
		}
	}
	if len(starts) == 0 || len(starts) != len(ends) {
		t.Fatalf("starts %v ends %v", starts, ends)
	}
	joined := strings.Join(starts, "|")
	if !strings.Contains(joined, "web") || !strings.Contains(joined, "the stack") {
		t.Fatalf("expected the relay's recreate of web and the stack's up: %v", starts)
	}
}

// Final review F1: once the early failure clears, the next --auto run
// finishes the interrupted deploy and clears the bring-up marker.
func TestF1NextRunFinishesAndClearsTheMarker(t *testing.T) {
	r := newRig(t)
	e := r.engine()
	e.CrashPoint = func(p string) {
		if p == "relay:web:old-drained" {
			panic("killed")
		}
	}
	func() { defer func() { _ = recover() }(); e.Run(engine.Options{Action: "deploy"}) }()
	r.h.S.Fail["prepare"] = true
	r.h.Save()
	if code := r.run("auto"); code != engine.ExitFailed {
		t.Fatalf("the early failure should fail: %d", code)
	}
	if _, ok := r.j.ConvergeNeeded(); !ok {
		t.Fatal("the bring-up marker was lost when the run after the interruption failed early")
	}
	delete(r.h.S.Fail, "prepare")
	r.h.Save()
	r.out.Reset()
	if code := r.run("auto"); code != engine.ExitOK {
		t.Fatalf("exit %d\n%s", code, r.out)
	}
	if _, ok := r.j.ConvergeNeeded(); ok {
		t.Fatal("the marker should be cleared once the stack is up")
	}
	r.assertLiveB()
}

// Final review N1 parity: the restore is checked with the new release's
// checker; when that check is missing although the forward deploy ran it,
// nothing is rolled back.
func TestN1ParityRestoreWithoutACheckerIsNotMade(t *testing.T) {
	r := newRig(t)
	setMigration(r, "web", "none")
	setMigration(r, "api", "none")
	r.h.S.Fail["probes:"+fake.Dir(B)] = true
	r.h.Save()
	e := r.engine()
	// The forward check runs; by the time of the restore, the checker is gone.
	e.CrashPoint = func(p string) {
		if p == "verified" {
			r.h.S.Fail["no-checker:"+fake.Dir(B)] = true
			r.h.Save()
		}
	}
	e.Run(engine.Options{Action: "deploy"})
	if r.h.S.Link != fake.Dir(B) || r.h.S.Hold != B || !strings.Contains(r.last().Outcome, "declaration check could not run") {
		t.Fatalf("link %s hold %s outcome %s", r.h.S.Link, r.h.S.Hold, r.last().Outcome)
	}
}

// Final review F2: a service switched only by default whose candidate sends
// no X-Release is recreated instead, and the deploy commits.
func TestF2DefaultWithoutReleaseIDFallsBack(t *testing.T) {
	r := newRig(t)
	setMigration(r, "api", "none")
	r.h.S.KitImages = map[string]bool{"api@sha256:02": true}
	r.h.S.ImageRelease["api@sha256:02"] = ""
	r.h.Save()
	if code := r.run("deploy"); code != engine.ExitOK || r.h.S.Hold != "" {
		t.Fatalf("exit %d hold %q\n%s", code, r.h.S.Hold, r.out)
	}
	if r.h.S.Containers["deploy-api-1"].Image != "api@sha256:02" || !strings.Contains(r.out.String(), "recreated instead") {
		t.Fatalf("api %s\n%s", r.h.S.Containers["deploy-api-1"].Image, r.out)
	}
	r.noViolations()
}

// Final review Low: when the commits' changed files cannot be read, a hook
// change cannot be ruled out, so the deploy stays live and held.
func TestChangedFilesUnknownFailsClosed(t *testing.T) {
	r := newRig(t)
	setMigration(r, "web", "none")
	setMigration(r, "api", "none")
	r.h.S.Fail["diff"] = true
	r.h.S.Fail["probes:"+fake.Dir(B)] = true
	r.h.Save()
	r.run("deploy")
	if r.h.S.Link != fake.Dir(B) || r.h.S.Hold != B || !strings.Contains(r.last().Outcome, "could not be read") {
		t.Fatalf("link %s hold %s outcome %s", r.h.S.Link, r.h.S.Hold, r.last().Outcome)
	}
}

// Final review L4: a plan only reports. With a deploy unfinished, it changes
// nothing (no reconcile, no new record) and says so.
func TestPlanOnlyNeverReconciles(t *testing.T) {
	r := newRig(t)
	e := r.engine()
	e.CrashPoint = func(p string) {
		if p == "relay:web:to-candidate" {
			panic("killed")
		}
	}
	func() { defer func() { _ = recover() }(); e.Run(engine.Options{Action: "deploy"}) }()
	before := strings.Join(r.h.S.Dials, ",")
	cur, _ := r.j.Current()
	if code := r.engine().Run(engine.Options{Action: "deploy", PlanOnly: true}); code != engine.ExitAttention {
		t.Fatalf("exit %d", code)
	}
	after, _ := r.j.Current()
	if strings.Join(r.h.S.Dials, ",") != before || after == nil || after.ID != cur.ID {
		t.Fatalf("a plan moved Caddy or the journal: dials %v", r.h.S.Dials)
	}
	if _, ok := r.h.S.Containers["web-candidate"]; !ok {
		t.Fatal("a plan removed the candidate")
	}
}
