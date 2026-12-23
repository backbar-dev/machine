package engine_test

import (
	"strings"
	"testing"

	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/fake"
)

// A deploy that comes after a stopped one recreates everything that changed
// since the last deploy that completed (docs/15, "What a deploy recreates").

const (
	routeFile   = ".generated/caddy/apps.caddy"
	mountedFile = "apps/api/settings.yaml"
	secretFile  = "apps/api/signing.key"
)

var (
	C = strings.Repeat("c", 40)
	D = strings.Repeat("d", 40)
)

// mountRig has three releases with the same images. api mounts all three
// files, and each release gives them the contents named for it.
func mountRig(t *testing.T, contents map[string]string) *rig {
	t.Helper()
	r := newRig(t)
	svc := func() map[string]fake.Svc {
		return map[string]fake.Svc{"web": {Image: "web@sha256:01"}, "api": {Image: "api@sha256:01", Mounts: []string{routeFile, mountedFile, secretFile}}}
	}
	base := r.h.S.Releases[fake.Dir(A)].Files
	for _, c := range []string{A, B, C, D} {
		v, ok := contents[c]
		if !ok {
			continue
		}
		files := map[string]string{}
		for k, x := range base {
			files[k] = x
		}
		files[routeFile] += "\n# " + v
		files[mountedFile] = v
		files["secrets/"+secretFile+".sops"] = v
		r.h.AddRelease(&fake.Release{Commit: c, Scaffold: strings.Repeat("5", 40), Files: files, Services: svc()})
	}
	r.h.S.Ancestors[B] = []string{A}
	r.h.S.Ancestors[C] = []string{A, B}
	r.h.S.Ancestors[D] = []string{A, B, C}
	r.h.Save()
	return r
}

func (r *rig) deployTip(commit string, want int) {
	r.t.Helper()
	r.h.S.Tip = commit
	r.h.Save()
	if code := r.run("auto"); code != want {
		r.t.Fatalf("the deploy of %.7s exited %d, not %d:\n%s", commit, code, want, r.out)
	}
}

// matches asserts that api runs with the files of the live release.
func (r *rig) matches() {
	r.t.Helper()
	stale, err := r.h.World().Stack.StaleMounts(r.h.S.Link)
	if err != nil || len(stale) > 0 {
		r.t.Fatalf("containers run with files that differ from the live release: %v (%v)\n%s", stale, err, r.out)
	}
}

func TestDeployAfterStoppedHook(t *testing.T) {
	r := mountRig(t, map[string]string{A: "one", B: "two", C: "two"})
	r.h.S.Fail["hooks"] = true
	r.deployTip(B, engine.ExitFailed)
	delete(r.h.S.Fail, "hooks")
	r.deployTip(C, engine.ExitOK)
	r.matches()
	if r.h.S.LastDeployed != C {
		t.Fatalf("last-deployed is %s", r.h.S.LastDeployed)
	}
}

// Without the mounts' own answer the last completed commit still decides, and
// the plan is honest about each kind of file.
func TestStoppedHookBaseWithoutMountAnswer(t *testing.T) {
	r := mountRig(t, map[string]string{A: "one", B: "two", C: "two", D: "two"})
	r.h.S.Fail["hooks"], r.h.S.Fail["stale-mounts"] = true, true
	r.deployTip(B, engine.ExitFailed)
	r.deployTip(C, engine.ExitFailed)
	delete(r.h.S.Fail, "hooks")
	r.deployTip(D, engine.ExitOK)
	delete(r.h.S.Fail, "stale-mounts")
	r.matches()
	if got := r.last().BaseHead; got != A {
		t.Fatalf("the plan compared with %s, not the last completed deploy", got)
	}
	for _, f := range []string{routeFile, mountedFile, secretFile} {
		if !strings.Contains(string(r.last().Plan), f) {
			t.Fatalf("the plan does not name %s", f)
		}
	}
}

// The stopped deploy had recreated a container before it stopped, and the next
// commit takes its change back: no two commits on record differ, and only the
// container's own mounts say that it must be recreated.
func TestDeployAfterPartialBringUpTakenBack(t *testing.T) {
	r := mountRig(t, map[string]string{A: "one", B: "two", C: "one"})
	r.h.S.Fail["hooks"] = true
	r.deployTip(B, engine.ExitFailed)
	delete(r.h.S.Fail, "hooks")
	r.h.Reboot()
	r.deployTip(C, engine.ExitOK)
	r.matches()
}

// A server already in this state repairs itself when its live release is
// brought up again, and a rollback leaves nothing behind either.
func TestStaleMountRepairedOnRedeployAndRollback(t *testing.T) {
	r := mountRig(t, map[string]string{A: "one", B: "two"})
	r.deployTip(B, engine.ExitOK)
	r.h.S.Containers["deploy-api-1"].From = fake.Dir(A)
	r.deployTip(B, engine.ExitOK)
	r.matches()
	r.h.S.Containers["deploy-api-1"].From = fake.Dir(B)
	if code := r.run("rollback"); code != engine.ExitOK {
		t.Fatalf("rollback exited %d\n%s", code, r.out)
	}
	r.matches()
	n := len(r.h.S.Log)
	r.deployTip(A, engine.ExitOK)
	for _, l := range r.h.S.Log[n:] {
		if strings.HasPrefix(l, "up api") {
			t.Fatalf("a container that matches was recreated: %s", l)
		}
	}
}

// The forward deploy fails before it reaches a container that a still earlier
// release had started, so the rollback has to recreate it.
func TestAutomaticRollbackRecreatesStaleMount(t *testing.T) {
	r := mountRig(t, map[string]string{A: "one", B: "one", C: "two"})
	r.h.S.Containers["deploy-api-1"].From = fake.Dir(C)
	r.h.S.Fail["up:web@"+fake.Dir(B)] = true
	r.deployTip(B, engine.ExitRolledBack)
	if r.h.S.Link != fake.Dir(A) {
		t.Fatalf("the link is at %s", r.h.S.Link)
	}
	r.matches()
}

// The release that a stopped deploy left live is a base too: a restart gave
// the container its files, and the next commit takes them back. The commits
// alone find it, and the missing answer sends one alert until a check succeeds.
func TestLiveReleaseIsABase(t *testing.T) {
	r := mountRig(t, map[string]string{A: "one", B: "two", C: "one", D: "three"})
	r.h.S.Fail["hooks"], r.h.S.Fail["stale-mounts"] = true, true
	r.deployTip(B, engine.ExitFailed)
	delete(r.h.S.Fail, "hooks")
	r.h.Reboot()
	r.deployTip(C, engine.ExitOK)
	alerts := func() (n int) {
		for _, x := range r.titles() {
			if x == "Mounted files could not be checked" {
				n++
			}
		}
		return n
	}
	if alerts() != 1 {
		t.Fatalf("%d alerts for two deploys without an answer: %v", alerts(), r.titles())
	}
	delete(r.h.S.Fail, "stale-mounts")
	r.matches()
	r.deployTip(D, engine.ExitOK)
	r.h.S.Fail["stale-mounts"] = true
	r.deployTip(D, engine.ExitOK)
	if alerts() != 2 {
		t.Fatalf("a check that fails again after a success sent no alert of its own: %v", r.titles())
	}
}

// What an incomplete answer did find still counts.
func TestPartialMountAnswerCounts(t *testing.T) {
	r := mountRig(t, map[string]string{A: "one", B: "two"})
	r.deployTip(B, engine.ExitOK)
	r.h.S.Containers["deploy-api-1"].From = fake.Dir(A)
	r.h.S.Fail["stale-partial"] = true
	r.deployTip(B, engine.ExitOK)
	delete(r.h.S.Fail, "stale-partial")
	r.matches()
}

// The release of the last completed deploy has been removed, so its scaffold
// is not known, and a service that mounts from the scaffold is recreated.
func TestRemovedBaseReleaseScaffoldCountsAsChanged(t *testing.T) {
	r := mountRig(t, map[string]string{A: "one", B: "two", C: "two"})
	for _, c := range []string{A, B, C} {
		x := r.h.S.Releases[fake.Dir(c)]
		api := x.Services["api"]
		api.Mounts = []string{"scaffold/x.conf"}
		x.Services["api"] = api
	}
	r.h.S.Fail["hooks"], r.h.S.Fail["stale-mounts"] = true, true
	r.deployTip(B, engine.ExitFailed)
	delete(r.h.S.Fail, "hooks")
	delete(r.h.S.Releases, fake.Dir(A))
	before := r.h.S.Containers["deploy-api-1"]
	r.deployTip(C, engine.ExitOK)
	if r.h.S.Containers["deploy-api-1"] == before {
		t.Fatalf("a service that mounts the scaffold of a removed release was left alone:\n%s", r.out)
	}
}

// The newest commit is held after a rollback, and a container has files the
// live release does not: the live release is brought up again, and the hold
// stays. With nothing to repair, the run is skipped.
func TestStaleMountRepairedWhileTheTipIsHeld(t *testing.T) {
	r := mountRig(t, map[string]string{A: "one", B: "two"})
	r.deployTip(B, engine.ExitOK)
	if code := r.run("rollback"); code != engine.ExitOK || r.h.S.Hold != B {
		t.Fatalf("rollback exited %d with %q held\n%s", code, r.h.S.Hold, r.out)
	}
	r.deployTip(B, engine.ExitHeld)
	r.says("is held after a rollback or a failed check;")
	r.h.S.Containers["deploy-api-1"].From = fake.Dir(B)
	r.deployTip(B, engine.ExitOK)
	r.says("is held after a rollback or a failed check. The live release")
	r.matches()
	if r.h.S.Link != fake.Dir(A) || r.h.S.Hold != B || r.h.S.LastDeployed != A {
		t.Fatalf("live %s, held %s, last %s", r.h.S.Link, r.h.S.Hold, r.h.S.LastDeployed)
	}
}

func (r *rig) says(want string) {
	r.t.Helper()
	if !strings.Contains(r.out.String(), want) {
		r.t.Fatalf("the log does not say %q:\n%s", want, r.out)
	}
}

// A commit held for its migration is named as such, when it is skipped and when
// the live release is repaired in its place.
func TestTheLogNamesAMigrationHold(t *testing.T) {
	const why = "is held until a person applies it, because nothing shows that its update is safe for the data"
	r := migrationRig(t)
	r.held(B)
	r.deployTip(B, engine.ExitHeld)
	r.says(why + ";")
	r.h.S.Releases[fake.Dir(B)].Files[mountedFile] = "two"
	r.h.S.Containers["deploy-api-1"].From = fake.Dir(B)
	r.deployTip(B, engine.ExitOK)
	r.says(why + ". The live release")
}

// migrationRig: api's image is old in A and new in the others, it keeps data,
// and nothing shows what the update does to that.
func migrationRig(t *testing.T) *rig {
	r := mountRig(t, map[string]string{A: "one", B: "one", C: "one", D: "one"})
	for _, c := range []string{A, B, C, D} {
		x := r.h.S.Releases[fake.Dir(c)]
		api := x.Services["api"]
		api.Volumes = map[string]string{"/data": "api_data"}
		if c != A {
			api.Image = "api@sha256:02"
		}
		x.Services["api"] = api
	}
	r.h.S.Containers["deploy-api-1"].Volumes = map[string]string{"/data": "deploy_api_data"}
	r.hasVolume("deploy_api_data")
	r.h.Save()
	return r
}

func (r *rig) held(commit string) {
	r.t.Helper()
	live := r.h.S.Link
	r.deployTip(commit, engine.ExitHeld)
	if r.h.S.Hold != commit || r.h.S.Link != live || !r.hasNotification("the update of api waits for you") {
		r.t.Fatalf("held %q, live %s, alerts %v\n%s", r.h.S.Hold, r.h.S.Link, r.titles(), r.out)
	}
}

// A person applies the change and rolls back, and the rollback's bring-up
// fails: last-deployed has the new image, and the live release the old one.
func TestMigrationHeldSinceTheLiveRelease(t *testing.T) {
	r := migrationRig(t)
	r.h.S.Tip = B
	if code := r.run("deploy"); code != engine.ExitOK {
		t.Fatalf("a person's deploy exited %d\n%s", code, r.out)
	}
	r.h.S.Fail["up:web"] = true
	if code := r.run("rollback"); code == engine.ExitOK || r.h.S.Link != fake.Dir(A) || r.h.S.LastDeployed != B {
		t.Fatalf("rollback exited %d, live %s, last %s\n%s", code, r.h.S.Link, r.h.S.LastDeployed, r.out)
	}
	delete(r.h.S.Fail, "up:web")
	r.held(C)
}

// A person's deploy of the change stopped before the bring-up: the live
// release has the new image, and last-deployed the old one. A retry of that
// commit goes through, and a new commit waits for a person.
func TestMigrationHeldSinceTheLastCompletedDeploy(t *testing.T) {
	for _, retry := range []bool{false, true} {
		r := migrationRig(t)
		r.h.S.Tip = B
		r.h.S.Fail["hooks"] = true
		if code := r.run("deploy"); code != engine.ExitFailed || r.h.S.LastDeployed != A {
			t.Fatalf("the stopped deploy exited %d\n%s", code, r.out)
		}
		delete(r.h.S.Fail, "hooks")
		if retry {
			r.deployTip(B, engine.ExitOK)
			continue
		}
		r.held(C)
	}
}

// Before the first switch no container came from a release, so the check has
// nothing to say, and its silence is no fault.
func TestFirstSwitchAsksNoMounts(t *testing.T) {
	r := mountRig(t, map[string]string{A: "one", B: "two"})
	r.h.S.Link, r.h.S.LastDeployed, r.h.S.History = "", "", nil
	r.h.S.Fail["stale-mounts"] = true
	r.deployTip(B, engine.ExitOK)
	if r.hasNotification("Mounted files could not be checked") {
		t.Fatalf("the first switch sent an alert: %v", r.titles())
	}
}
