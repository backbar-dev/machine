//go:build linux

package system

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"
)

// Releases is vps-release, called by its absolute path. The signature
// check, the export, the secrets render and the switch are its own; this
// type never repeats them.
type Releases struct {
	R          *Runner
	Bin        string // /usr/local/sbin/vps-release
	Link       string // /opt/deploy
	Root       string // /opt/deploy-releases
	State      string // /var/lib/vps-deploy
	ReleaseDir *regexp.Regexp
}

// NewReleases returns the production paths.
func NewReleases(r *Runner) *Releases {
	return &Releases{R: r, Bin: "/usr/local/sbin/vps-release", Link: "/opt/deploy", Root: "/opt/deploy-releases",
		State: "/var/lib/vps-deploy", ReleaseDir: regexp.MustCompile(`^/opt/deploy-releases/[0-9a-f]{40}$`)}
}

var sha = regexp.MustCompile(`^[0-9a-f]{40}$`)

// call runs vps-release with a time limit. vps-release waits up to
// VPS_RELEASE_LOCK_WAIT seconds for its lock and then exits 75, which the
// engine passes on as "busy, try later". Without a shorter wait, its own
// 1800 seconds outlast every limit here, so the engine would kill it first
// and report a plain failure. Half the limit leaves the other half for the
// work itself.
func (x *Releases) call(timeout time.Duration, args ...string) (string, error) {
	wait := fmt.Sprintf("VPS_RELEASE_LOCK_WAIT=%d", int(timeout.Seconds()/2))
	out, err := x.R.Output(timeout, "/", []string{wait}, x.Bin, args...)
	return strings.TrimSpace(string(out)), err
}

func (x *Releases) Current() (string, error) { return x.call(time.Minute, "current") }

func (x *Releases) LiveDir() (string, error) {
	fi, err := os.Lstat(x.Link)
	if errors.Is(err, os.ErrNotExist) || err == nil && fi.Mode()&os.ModeSymlink == 0 {
		return "", nil
	}
	if err != nil {
		return "", err
	}
	d, err := filepath.EvalSymlinks(x.Link)
	if err != nil {
		return "", err
	}
	if !x.ReleaseDir.MatchString(d) {
		return "", nil
	}
	return d, nil
}

// Prepare fetches, verifies, exports and renders the tip. vps-release
// prints its progress on stderr and the path on stdout.
func (x *Releases) Prepare() (string, error)  { return x.call(30*time.Minute, "prepare") }
func (x *Releases) Previous() (string, error) { return x.call(time.Minute, "previous") }
func (x *Releases) Recheck(dir string) error {
	_, err := x.call(5*time.Minute, "recheck", dir)
	return err
}
func (x *Releases) Switch(dir string) error {
	_, err := x.call(5*time.Minute, "switch", dir)
	return err
}
func (x *Releases) BackupSet(dir string, held []string) error {
	_, err := x.call(10*time.Minute, append([]string{"backup-set", dir}, held...)...)
	return err
}
func (x *Releases) Hold(c string) error {
	_, err := x.call(time.Minute, "hold", c)
	return err
}
func (x *Releases) HoldMigration(c string) error {
	_, err := x.call(time.Minute, "hold", c, "migration")
	return err
}
func (x *Releases) Held() (string, error) { return x.call(time.Minute, "held") }
func (x *Releases) HeldForMigration() bool {
	why, _ := x.call(time.Minute, "held-why")
	return why == "migration"
}
func (x *Releases) Unhold() error {
	_, err := x.call(time.Minute, "unhold")
	return err
}
func (x *Releases) Prune() error {
	_, err := x.call(10*time.Minute, "prune")
	return err
}

func (x *Releases) Field(dir, key string) string {
	b, err := os.ReadFile(filepath.Join(dir, ".release"))
	if err != nil {
		return ""
	}
	sc := bufio.NewScanner(bytes.NewReader(b))
	for sc.Scan() {
		if k, v, ok := strings.Cut(sc.Text(), "="); ok && k == key {
			return v
		}
	}
	return ""
}

// Fingerprint hashes the release record and the manifest vps-release wrote
// when it prepared the release (every file's mode and hash, rendered
// secrets included). A release prepared before manifests existed is hashed
// by its record alone.
func (x *Releases) Fingerprint(dir string) (string, error) {
	if !x.ReleaseDir.MatchString(dir) {
		return "", fmt.Errorf("%s is not a release", dir)
	}
	h := sha256.New()
	for _, f := range []string{".release", ".manifest"} {
		b, err := os.ReadFile(filepath.Join(dir, f))
		if err != nil && !(f == ".manifest" && errors.Is(err, os.ErrNotExist)) {
			return "", err
		}
		fmt.Fprintf(h, "%s %d\n", f, len(b))
		h.Write(b)
	}
	return fmt.Sprintf("%x", h.Sum(nil)), nil
}

// ReadFile reads a file inside a release, never outside it.
func (x *Releases) ReadFile(dir, rel string) ([]byte, error) {
	if dir != x.Link && !x.ReleaseDir.MatchString(dir) {
		return nil, fmt.Errorf("%s is not a release", dir)
	}
	clean := filepath.Clean(rel)
	if filepath.IsAbs(clean) || clean == ".." || strings.HasPrefix(clean, "../") {
		return nil, fmt.Errorf("%s is outside the release", rel)
	}
	root, err := filepath.EvalSymlinks(dir)
	if err != nil {
		return nil, err
	}
	p, err := filepath.EvalSymlinks(filepath.Join(root, clean))
	if err != nil {
		return nil, err
	}
	if p != root && !strings.HasPrefix(p, root+"/") {
		return nil, fmt.Errorf("%s leads outside the release", rel)
	}
	return os.ReadFile(p)
}

// git as root against the root mirror, with nothing but this command line.
func (x *Releases) git(args ...string) ([]byte, error) {
	a := append([]string{"--git-dir=" + x.State + "/repo.git", "-c", "core.hooksPath=/dev/null"}, args...)
	return x.R.Output(time.Minute, "/", []string{"GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=/dev/null", "GIT_NO_REPLACE_OBJECTS=1"}, "/usr/bin/git", a...)
}

func (x *Releases) IsAncestor(a, b string) bool {
	if !sha.MatchString(a) || !sha.MatchString(b) {
		return false
	}
	_, err := x.git("merge-base", "--is-ancestor", a, b)
	return err == nil
}

func (x *Releases) ChangedPaths(a, b string) ([]string, error) {
	if !sha.MatchString(a) || !sha.MatchString(b) {
		return nil, fmt.Errorf("not commits")
	}
	out, err := x.git("diff", "--name-only", a, b, "--")
	if err != nil {
		return nil, err
	}
	var paths []string
	for _, l := range strings.Split(string(out), "\n") {
		if l != "" {
			paths = append(paths, l)
		}
	}
	return paths, nil
}

func (x *Releases) LastDeployed() string {
	b, _ := os.ReadFile(filepath.Join(x.State, "last-deployed"))
	s := strings.TrimSpace(string(b))
	if sha.MatchString(s) {
		return s
	}
	return ""
}

// DemoClosed reads the record that vps-demo-reset keeps, as vps-deploy-probes does.
func (x *Releases) DemoClosed() bool {
	b, _ := os.ReadFile(filepath.Join(x.State, "demo-reset.json"))
	var r struct {
		Closed bool `json:"closed"`
	}
	return json.Unmarshal(b, &r) == nil && r.Closed
}

// RecordDeployed writes root's record of the last deployed commit, which the
// rewind guard reads, as the shell wrapper's record_deployed does: the state
// directory is made 0700 even when it exists, the record is written 0600 and
// renamed into place, and auto-deploy's record of a retry made for an
// earlier pair of commits is removed, because the live release is now the
// one last brought up.
func (x *Releases) RecordDeployed(c string) error {
	if !sha.MatchString(c) {
		return fmt.Errorf("%q is not a commit", c)
	}
	if err := os.MkdirAll(x.State, 0o700); err != nil {
		return err
	}
	if err := os.Chmod(x.State, 0o700); err != nil {
		return err
	}
	p := filepath.Join(x.State, "last-deployed")
	tmp := p + ".tmp"
	// A leftover temporary file would keep its own mode through WriteFile.
	_ = os.Remove(tmp)
	if err := os.WriteFile(tmp, []byte(c+"\n"), 0o600); err != nil {
		return err
	}
	f, err := os.Open(tmp)
	if err == nil {
		_ = f.Sync()
		f.Close()
	}
	if err := os.Rename(tmp, p); err != nil {
		return err
	}
	if err := os.Remove(filepath.Join(x.State, "auto-retry")); err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	return nil
}

// MountsRead records whether the mounted files could be compared, in the file
// the shell wrapper and auto-deploy use too, and reports whether an alert is
// due: the first failure since the last success.
func (x *Releases) MountsRead(ok bool) bool {
	p := filepath.Join(x.State, "mounts-unread")
	if ok {
		_ = os.Remove(p)
		return false
	}
	if _, err := os.Lstat(p); err == nil {
		return false
	}
	_ = os.WriteFile(p, nil, 0o600)
	return true
}

// ExecutableHooks names the apps with an executable apps/<app>/deploy.sh in
// a release.
func (x *Releases) ExecutableHooks(dir string) []string {
	if !x.ReleaseDir.MatchString(dir) && dir != x.Link {
		return nil
	}
	hooks, _ := filepath.Glob(filepath.Join(dir, "apps", "*", "deploy.sh"))
	var out []string
	for _, h := range hooks {
		if fi, err := os.Lstat(h); err == nil && fi.Mode().IsRegular() && fi.Mode()&0o111 != 0 {
			out = append(out, filepath.Base(filepath.Dir(h)))
		}
	}
	return out
}
