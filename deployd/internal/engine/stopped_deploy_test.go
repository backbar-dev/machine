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
