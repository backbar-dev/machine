//go:build linux

// vps-deployd runs one deploy and exits. It is not a daemon: the root-owned
// vps-deploy wrapper starts it, under the heavy-operation lock, when the
// server has deploy_engine: deployd (docs/deploy-engine.md).
//
//	vps-deployd [deploy] [--auto] [--rollback] [--allow-rewind]
//	vps-deployd plan        prepare the tip and print the plan; change nothing else
//	vps-deployd reconcile   reconcile an unfinished deploy, and stop
//	vps-deployd status      print the current or last journal record
//	vps-deployd status --summary   print a summary of the last journal record
//	vps-deployd expire-snapshots   delete the data snapshots kept for their time
//	vps-deployd restore-points [APP]        list the apps, or the copies of one app's data
//	vps-deployd restore-check APP COPY      say what a restore of that copy will do
//	vps-deployd restore-stage APP COPY      read a backup from the repository, while the app goes on
//	vps-deployd restore APP COPY            restore it; vps-app-restore asks a person first
//	vps-deployd version
//
// Exit codes, as the shell wrapper's (docs/deploy-engine.md, "How a deploy
// runs"): 0 live, 1 failed, 2 usage, 3 held commit skipped or an unattended
// incompatible migration refused, 4 live but a pre-deploy check held an app
// back, 5 a person must look, 6 live but a later check failed, 7 rolled back,
// 8 live and not rolled back, 75 a lock wait ran out. 3, 4, 6, 7, 8 and 75
// have been alerted where an alert is due.
package main

import (
	"bufio"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/backbar-dev/machine/deployd/internal/appdata"
	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/journal"
	"github.com/backbar-dev/machine/deployd/internal/snapshot"
	"github.com/backbar-dev/machine/deployd/internal/system"
)

// Version is set at link time by the reproducible build.
var Version = "dev"

const (
	journalDir = "/var/lib/vps-deploy/journal"
	lockFile   = "/run/vps-deploy.lock"
	releaseEnv = "/etc/vps-scaffold/release.env"
	ledgerDir  = "/var/lib/vps-deploy/appdata"
	outputDir  = "/var/lib/vps-deploy/private-check"
	restoreDir = "/var/lib/vps-deploy/app-restore"
	backupEnv  = "/etc/restic/config.env"
)

// restoreArgs is how many names each part of a restore may take.
var restoreArgs = map[string][2]int{"restore-points": {0, 1}, "restore-check": {2, 2}, "restore-stage": {2, 2}, "restore": {2, 2}}

var nameRe = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.-]{0,191}$`)

// vps-dns-arrival keeps dnsWaiting while a new server waits for its DNS records,
// and then dnsReleased until every site can be reached.
var dnsWaiting, dnsReleased = "/etc/vps-scaffold/dns-waiting", "/var/lib/vps-deploy/dns-released"

// awaitsDNS reports whether this server waits for its DNS records or its first
// certificates. In vps-dns-arrival's state "fault" it has both, and a site
// still does not answer as it should, so the server waits for nothing.
func awaitsDNS() bool {
	if _, err := os.Lstat(dnsWaiting); err == nil {
		return true
	}
	b, err := os.ReadFile(dnsReleased)
	if err != nil {
		return !errors.Is(err, os.ErrNotExist)
	}
	// vps-dns-arrival takes a damaged file as a wait that has just begun.
	var state struct{ Fault int }
	return json.Unmarshal(b, &state) != nil || state.Fault == 0
}

var commitRe = regexp.MustCompile(`^[0-9a-f]{40}$`)

// withoutRe is a commit, and the services that may go without a snapshot.
var withoutRe = regexp.MustCompile(`^[0-9a-f]{40}:[a-zA-Z0-9][a-zA-Z0-9_.-]*(,[a-zA-Z0-9][a-zA-Z0-9_.-]*)*$`)

func without(word string) (commit string, services []string) {
	if !withoutRe.MatchString(word) {
		return "", nil
	}
	commit, names, _ := strings.Cut(word, ":")
	return commit, strings.Split(names, ",")
}

func usage() int {
	fmt.Fprintln(os.Stderr, "usage: vps-deployd [deploy] [--auto] [--rollback] [--allow-rewind] [--accept-data-changes=COMMIT] [--no-snapshot=COMMIT:SERVICE[,SERVICE]...] | plan | reconcile | status [--summary] | expire-snapshots | restore-points [APP] | restore-check APP COPY | restore-stage APP COPY | restore APP COPY | version")
	return engine.ExitUsage
}

func main() {
	// A panic exits 1, not Go's 2 (which is the usage code). The journal's
	// record is left as it was, current, so the next run reconciles it.
	defer func() {
		if p := recover(); p != nil {
			fmt.Fprintf(os.Stderr, "vps-deployd: internal error: %v. The deploy record is kept; the next run reconciles it.\n", p)
			os.Exit(1)
		}
	}()
	os.Exit(run(os.Args[1:]))
}

func run(args []string) int {
	cmd := "deploy"
	if len(args) > 0 && !strings.HasPrefix(args[0], "--") {
		cmd, args = args[0], args[1:]
	}
	if cmd == "version" {
		fmt.Println(Version)
		return 0
	}
	summary := cmd == "status" && len(args) == 1 && args[0] == "--summary"
	if summary {
		args = nil
	}
	var names []string
	if n, ok := restoreArgs[cmd]; ok {
		if names, args = args, nil; len(names) < n[0] || len(names) > n[1] {
			return usage()
		}
		for _, name := range names {
			if !nameRe.MatchString(name) {
				return usage()
			}
		}
	}
	o := engine.Options{Action: "deploy"}
	for _, a := range args {
		switch a {
		case "--auto":
			if o.Action == "deploy" {
				o.Action = "auto"
			}
		case "--rollback":
			o.Action = "rollback"
		case "--allow-rewind":
			o.AllowRewind = true
		default:
			name, c, _ := strings.Cut(a, "=")
			if name == "--no-snapshot" {
				if o.NoSnapshot, o.NoSnapshotOf = without(c); o.NoSnapshot == "" {
					return usage()
				}
				continue
			}
			if !commitRe.MatchString(c) {
				return usage()
			}
			switch name {
			case "--accept-data-changes":
				o.AcceptData = c
			default:
				return usage()
			}
		}
	}
	if (o.AcceptData != "" || o.NoSnapshot != "") && o.Action != "deploy" {
		return usage() // a person decides, on a deploy of their own
	}
	if cmd != "deploy" && len(args) > 0 {
		return usage()
	}
	if os.Geteuid() != 0 {
		fmt.Fprintln(os.Stderr, "vps-deployd: must run as root (sudo vps-deploy)")
		return engine.ExitFailed
	}
	if summary {
		return statusSummary(journalDir, os.Stdout, os.Stderr)
	}
	syscall.Umask(0o022)
	_ = os.Setenv("PATH", system.PATH)
	j, err := journal.Open(journalDir)
	if err != nil {
		fmt.Fprintf(os.Stderr, "vps-deployd: cannot open the journal: %v\n", err)
		return engine.ExitFailed
	}
	if cmd == "status" {
		return status(j)
	}
	switch cmd {
	case "deploy", "plan", "reconcile", "expire-snapshots", "restore-points", "restore-check", "restore-stage", "restore":
	default:
		return usage()
	}
	// One deploy at a time: the same lock file as the shell wrapper, so the
	// two can never run together during the migration.
	// The questions before a restore change nothing, and a person waits for
	// their answers.
	lf, code := (*os.File)(nil), engine.ExitOK
	if cmd != "restore-points" && cmd != "restore-check" && cmd != "restore-stage" {
		if lf, code = takeLock(lockFile, 30*time.Minute); lf == nil {
			return code
		}
	}
	// Keep the file referenced until the run ends. Without this, nothing
	// uses lf after flock, so Go's finaliser could close it during a garbage
	// collection and release the lock in the middle of a deploy.
	defer lf.Close()
	out := os.Stdout
	c := config(out)
	brokenE2E(&c)
	r := &system.Runner{Out: out}
	project := &system.Runner{Out: out, ProjectLauncher: "/usr/local/lib/vps-scaffold/vps-compose-project"}
	stack := system.NewStack(project)
	stack.StaleMountsBin = "/usr/local/sbin/vps-deploy-stale-mounts"
	rel := system.NewReleases(r)
	w := engine.World{
		Releases: rel,
		Stack:    stack,
		Router:   &system.Caddy{Stack: stack, Service: "caddy"},
		Prober: &system.Prober{R: r, Stack: stack, Caddy: "caddy",
			Probes: "/usr/local/sbin/vps-deploy-probes", SmokeHook: "/etc/vps-scaffold/deploy-smoke"},
		Host: &system.Host{R: r, Link: c.Link, Notifier: "/usr/local/bin/vps-notify", HeavyBin: "/usr/local/sbin/vps-heavy-lock",
			ScaffoldBin: "/usr/local/lib/vps-scaffold/bin"},
		Gates: &system.Gates{R: project, PrecheckBin: "/usr/local/sbin/vps-deploy-precheck", StackGateBin: "/usr/local/sbin/vps-deploy-stack-gate"},
	}
	e := &engine.Engine{W: w, J: j, C: c, Ledgers: &appdata.Ledgers{Dir: ledgerDir}}
	root, err := stack.DockerRoot()
	if err != nil || !strings.HasPrefix(root, "/") {
		fmt.Fprintf(os.Stderr, "vps-deployd: Docker's data folder could not be read: %v. Nothing has changed.\n", err)
		return engine.ExitFailed
	}
	if e.Snapshots, err = snapshot.Open(filepath.Join(root, "backbar-snapshots")); err != nil {
		fmt.Fprintf(os.Stderr, "vps-deployd: the snapshot folder could not be opened: %v. Nothing has changed.\n", err)
		return engine.ExitFailed
	}
	e.W.Data = &system.Data{Stack: stack, Lock: "/run/vps-backup.lock", Outputs: outputDir}
	e.W.Backups = &system.Backups{R: r, Restore: "/opt/backup/restore.sh", Services: "/etc/restic/services", Own: restoreDir, Copies: "/var/lib/vps-backup/sqlite", Gate: "/usr/local/sbin/vps-restore-gate"}
	switch cmd {
	case "restore-points":
		if len(names) == 0 {
			return e.RestoreApps()
		}
		return e.RestorePoints(names[0])
	case "restore-check":
		return e.RestoreCheck(names[0], names[1])
	case "restore-stage":
		return e.RestoreStage(names[0], names[1])
	case "restore":
		return e.Restore(names[0], names[1])
	case "expire-snapshots":
		e.ExpireSnapshots()
		return 0
	case "reconcile":
		// Reconcile acts on Caddy and containers, so it takes the same lock
		// rule as a deploy.
		if present, held := w.Host.HeavyLockHeld(); present && !held {
			fmt.Fprintln(os.Stderr, "vps-deployd: the heavy-operation lock is not held. Run sudo vps-deploy, which takes it, rather than vps-deployd reconcile directly.")
			return engine.ExitFailed
		}
		return e.Reconcile()
	case "plan":
		o.PlanOnly = true
	}
	return e.Run(o)
}

// takeLock opens the deploy lock and waits for it, as the shell wrapper's
// flock -w 1800 on the same file does. The file is created 0600 (the
// shell's is 0644, an intended difference: no other account may hold it)
// and close-on-exec, so no hook or helper inherits it. When the wait runs
// out the deploy exits 1 with nothing changed, as the shell's does.
func takeLock(path string, wait time.Duration) (*os.File, int) {
	lf, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR|syscall.O_CLOEXEC, 0o600)
	if err != nil {
		fmt.Fprintf(os.Stderr, "vps-deployd: %v\n", err)
		return nil, engine.ExitFailed
	}
	if !flock(lf, wait) {
		lf.Close()
		fmt.Fprintf(os.Stderr, "vps-deployd: another deploy has held the lock for the whole wait (%s); giving up. Nothing has changed.\n", wait)
		return nil, engine.ExitFailed
	}
	return lf, engine.ExitOK
}

func flock(f *os.File, wait time.Duration) bool {
	deadline := time.Now().Add(wait)
	for {
		err := syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB)
		if err == nil {
			return true
		}
		if !errors.Is(err, syscall.EWOULDBLOCK) || time.Now().After(deadline) {
			return false
		}
		time.Sleep(2 * time.Second)
	}
}

// config reads the deploy settings from release.env as data.
func config(out *os.File) engine.Config {
	c := engine.DefaultConfig(out)
	c.AwaitsDNS = awaitsDNS()
	if d := backupAge(backupEnv); d > 0 && d < c.SnapshotAge {
		c.SnapshotAge = d
	}
	f, err := os.Open(releaseEnv)
	if err != nil {
		return c
	}
	defer f.Close()
	sc := bufio.NewScanner(f)
	for sc.Scan() {
		k, v, ok := strings.Cut(sc.Text(), "=")
		if !ok {
			continue
		}
		n, nerr := strconv.ParseUint(strings.TrimSpace(v), 10, 64)
		switch k {
		case "PROBE_ROLLBACK":
			c.ProbeRollback = v == "1"
		case "DEPLOY_VERIFY_EXTERNAL":
			c.VerifyExternal = v != "0"
		case "DEPLOY_MIN_FREE_MB":
			if nerr == nil {
				c.MinFreeBytes = n << 20
			}
		case "DEPLOY_MIN_FREE_INODES":
			if nerr == nil {
				c.MinFreeInodes = n
			}
		case "DEPLOY_MEMORY_RESERVE_MB":
			if nerr == nil {
				c.MemoryReserve = int64(n) << 20
			}
		case "DEPLOY_PRIVATE_CHECK_SEC":
			if nerr == nil && n > 0 {
				c.CheckTimeout = time.Duration(n) * time.Second
			}
		}
	}
	return c
}

// backupAge is the longest this server keeps a backup, or 0 when it is not
// known. A snapshot is personal data as a backup is, and is kept no longer.
func backupAge(path string) time.Duration {
	b, err := os.ReadFile(path)
	if err != nil {
		return 0
	}
	days, found := 0, false
	for _, l := range strings.Split(string(b), "\n") {
		k, v, _ := strings.Cut(strings.TrimSpace(l), "=")
		unit := map[string]int{"KEEP_DAILY": 1, "KEEP_WEEKLY": 7, "KEEP_MONTHLY": 31}[k]
		n, err := strconv.Atoi(strings.Trim(v, `"' `))
		if unit == 0 || err != nil {
			continue
		}
		found = true
		if n*unit > days {
			days = n * unit
		}
	}
	if !found || days < 1 {
		return 0
	}
	return time.Duration(days) * 24 * time.Hour
}

func status(j *journal.Store) int {
	r, err := j.Current()
	if err == nil && r == nil {
		r, err = j.Last()
	}
	if err != nil {
		fmt.Fprintf(os.Stderr, "vps-deployd: %v\n", err)
		return engine.ExitFailed
	}
	if r == nil {
		fmt.Println("{}")
		return 0
	}
	b, _ := json.MarshalIndent(r, "", "  ")
	fmt.Println(string(b))
	if r.State == journal.NeedsAttention {
		return engine.ExitAttention
	}
	return 0
}
