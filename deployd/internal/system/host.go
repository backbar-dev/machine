//go:build linux

package system

import (
	"bufio"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/backbar-dev/machine/deployd/internal/plan"
)

// Host is the machine: disk, memory, hooks, the notifier and the locks.
type Host struct {
	R        *Runner
	Link     string
	Notifier string // /usr/local/bin/vps-notify
	HeavyBin string // /usr/local/sbin/vps-heavy-lock
	// ScaffoldBin holds root's python3 that writes no bytecode
	// (/usr/local/lib/vps-scaffold/bin), which the shell wrapper puts first
	// on PATH.
	ScaffoldBin string
}

// HookTimeout is the longest an app deploy hook may run. The shell sets no
// limit; a hook that runs longer is stopped and the deploy fails.
const HookTimeout = 30 * time.Minute

// hookEnv is what a hook sees beyond every child's environment: the shell
// wrapper's PATH, with root's python3 that writes no bytecode first when the
// host has it, so a hook that runs python3 cannot write a cache file into
// the release (PYTHONDONTWRITEBYTECODE is set for every child, env).
func (h *Host) hookEnv() []string {
	if h.ScaffoldBin == "" {
		return nil
	}
	if fi, err := os.Stat(filepath.Join(h.ScaffoldBin, "python3")); err != nil || fi.Mode()&0o111 == 0 {
		return nil
	}
	return []string{"PATH=" + h.ScaffoldBin + ":" + PATH}
}

func (h *Host) Disk(path string) (uint64, uint64, error) {
	var st syscall.Statfs_t
	if err := syscall.Statfs(path, &st); err != nil {
		return 0, 0, err
	}
	return st.Bavail * uint64(st.Bsize), st.Ffree, nil
}

func (h *Host) MemAvailable() (int64, error) {
	f, err := os.Open("/proc/meminfo")
	if err != nil {
		return 0, err
	}
	defer f.Close()
	sc := bufio.NewScanner(f)
	for sc.Scan() {
		if v, ok := strings.CutPrefix(sc.Text(), "MemAvailable:"); ok {
			kb, err := strconv.ParseInt(strings.TrimSuffix(strings.TrimSpace(v), " kB"), 10, 64)
			if err != nil {
				return 0, err
			}
			return kb << 10, nil
		}
	}
	return 0, fmt.Errorf("no MemAvailable in /proc/meminfo")
}

// RunHooks runs every executable apps/*/deploy.sh of the live release as
// root, from the stack directory, as the shell wrapper did. A release is
// root-owned and verified, so these are reviewed files.
//
// Only an app the root docker-compose.yml includes runs its hook
// (plan.IncludedApps), so a removed or quarantined app whose folder is still
// in the repo cannot recreate its container that way.
func (h *Host) RunHooks(dir string, skip map[string]bool) error {
	root, _ := os.ReadFile(filepath.Join(dir, "docker-compose.yml"))
	included := plan.IncludedApps(root)
	hooks, _ := filepath.Glob(filepath.Join(dir, "apps", "*", "deploy.sh"))
	sort.Strings(hooks)
	for _, hk := range hooks {
		fi, err := os.Lstat(hk)
		if err != nil || !fi.Mode().IsRegular() || fi.Mode()&0o111 == 0 {
			continue
		}
		rel := strings.TrimPrefix(hk, dir+"/")
		app := filepath.Base(filepath.Dir(hk))
		if !included[app] {
			fmt.Fprintf(h.R.Out, "Not running %s: apps/%s is not in docker-compose.yml's include list.\n", rel, app)
			continue
		}
		if skip[app] {
			fmt.Fprintf(h.R.Out, "Not running %s: a gate held apps/%s back.\n", rel, app)
			continue
		}
		fmt.Fprintf(h.R.Out, "Running app deploy hook: %s\n", rel)
		if err := h.R.Stream(HookTimeout, dir, h.hookEnv(), nil, filepath.Join(dir, rel)); err != nil {
			return err
		}
	}
	return nil
}

// SaveContainerLogs keeps the containers' log lines before compose replaces
// them, as the shell wrapper does, where the host has the helper.
func (h *Host) SaveContainerLogs() error {
	const bin = "/usr/local/sbin/vps-container-logs"
	if fi, err := os.Stat(bin); err != nil || fi.Mode()&0o111 == 0 {
		return nil
	}
	return h.R.Stream(10*time.Minute, "/", nil, nil, bin, "save")
}

// Notify reports whether the alert has been accepted by the server that
// delivers it. vps-notify exits 0 either way, so only its own word counts, and
// a copy too old to give it counts as no.
func (h *Host) Notify(title, body, priority, tags string) bool {
	if _, err := os.Stat(h.Notifier); err != nil {
		return false
	}
	out, err := (&Runner{}).Output(time.Minute, "/", []string{"VPS_NOTIFY_REPORT=1"}, h.Notifier, title, body, priority, tags)
	return err == nil && strings.TrimSpace(string(out)) == "sent"
}

// HeavyLockHeld asks vps-heavy-lock whether this process runs under the
// heavy-operation lock. present is false on a host without the helper.
func (h *Host) HeavyLockHeld() (present, held bool) {
	fi, err := os.Stat(h.HeavyBin)
	if err != nil || fi.Mode()&0o111 == 0 {
		return false, false
	}
	cmd := []string{"held"}
	// The token the wrapper's lock exported is the only thing passed on.
	var extra []string
	if t := os.Getenv("VPS_HEAVY_LOCK_TOKEN"); t != "" {
		extra = append(extra, "VPS_HEAVY_LOCK_TOKEN="+t)
	}
	_, err = (&Runner{}).Output(time.Minute, "/", extra, h.HeavyBin, cmd...)
	return true, err == nil
}

// HostPlayNotice says whether the scaffold move needs a person, as the shell
// wrapper did: vps-host-apply decides, and only "needs a person" is sent.
func (h *Host) HostPlayNotice(oldScaffold, newScaffold string) (string, string) {
	applied := "none"
	if b, err := os.ReadFile("/var/lib/vps-site-applied"); err == nil {
		applied = strings.TrimSpace(string(b))
	}
	if applied == newScaffold {
		return "", ""
	}
	plan, next := "unknown", "Roles, timers and scripts only change on a play: run site-quick.yml (scaffold/docs/12-applying-scaffold-updates.md)."
	if fi, err := os.Stat("/usr/local/sbin/vps-host-apply"); err == nil && fi.Mode()&0o111 != 0 {
		if out, err := (&Runner{}).Output(5*time.Minute, "/", nil, "/usr/local/sbin/vps-host-apply", "--plan"); err == nil {
			plan = strings.TrimSpace(string(out))
		}
		if out, err := (&Runner{}).Output(5*time.Minute, "/", nil, "/usr/local/sbin/vps-host-apply", "--status"); err == nil {
			next = strings.TrimSpace(string(out))
		}
	}
	if plan == "auto" || plan == "current" {
		fmt.Fprintf(h.R.Out, "vps-deployd: scaffold moved %s -> %s; the last site play applied %s. %s\n", short(oldScaffold), short(newScaffold), short(applied), next)
		return "", ""
	}
	return "Host play due: scaffold moved to " + short(newScaffold),
		fmt.Sprintf("This deploy pulled scaffold %s -> %s; the last site play applied %s.\n%s\nscaffold-drift.timer reminds weekly until they match.", short(oldScaffold), short(newScaffold), short(applied), next)
}

func (h *Host) Sleep(d time.Duration) { time.Sleep(d) }
func (h *Host) Now() time.Time        { return time.Now() }

func short(s string) string {
	if len(s) > 7 {
		return s[:7]
	}
	return s
}
