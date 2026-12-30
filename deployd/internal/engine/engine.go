// Package engine is the deploy state machine: plan, prepare, validate,
// activate, verify and commit, with every transition saved to the journal
// before the next step starts, and a reconcile pass that reads an unfinished
// record against the host before a new run begins (docs/deploy-engine.md).
package engine

import (
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"regexp"
	"slices"
	"sort"
	"strings"
	"time"

	"github.com/backbar-dev/machine/deployd/internal/appdata"
	"github.com/backbar-dev/machine/deployd/internal/journal"
	"github.com/backbar-dev/machine/deployd/internal/plan"
	"github.com/backbar-dev/machine/deployd/internal/snapshot"
)

// Exit codes, shared with the shell wrapper and auto-deploy, which reads
// 3, 4, 6, 7, 8, 69 and 75 as already handled (or alerted) and anything else
// but 0 as a failure that it alerts itself.
const (
	ExitOK     = 0
	ExitFailed = 1
	ExitUsage  = 2
	// ExitHeld: the branch tip is held; nothing was deployed.
	ExitHeld = 3
	// ExitAppHeld: the deploy is live, but a pre-deploy check held at least
	// one app back, and that has been alerted (the shell's #338 meaning of
	// 4). An app held by its declaration alone exits 0, as in the shell.
	ExitAppHeld = 4
	// ExitAttention: a person must look before another deploy can start.
	ExitAttention = 5
	// ExitLiveChecksFailed: the deploy is live, its local probes passed, a
	// later check failed, and that has been alerted. auto-deploy reads it as
	// it reads 4, so the one alert is the only one. A local probe failure
	// instead follows the rollback rule below.
	ExitLiveChecksFailed = 6
	// ExitRolledBack: a check after the deploy failed (the probes or the
	// health wait), the previous release came up again and was recorded, and
	// that has been alerted, whatever the rollback's own probes said and
	// whether or not its hold could be written (the shell's 7). A rollback
	// that did not switch, did not come up or could not be recorded exits 1.
	ExitRolledBack = 7
	// ExitLiveNotRolledBack: a check after the deploy failed, the deploy is
	// live and was not rolled back, and that has been alerted (the shell's 8).
	ExitLiveNotRolledBack = 8
	// ExitNoContact: vps-release could not read a repository, which says
	// nothing about the commit; no new release was started.
	ExitNoContact = 69
	// ExitLockTimeout: vps-release (or the wrapper's heavy-operation lock)
	// waited for another run and gave up; nothing has changed.
	ExitLockTimeout = 75
)

// Config is the server's deploy settings (release.env), with test overrides.
type Config struct {
	ProbeRollback  bool
	MinFreeBytes   uint64
	MinFreeInodes  uint64
	MemoryReserve  int64
	VerifyExternal bool
	// AwaitsDNS: this new server still waits for its DNS records or its
	// first certificates, which vps-dns-arrival checks and reports.
	AwaitsDNS    bool
	Link         string
	ReleasesDir  string
	ReadyTimeout time.Duration
	StopTimeout  time.Duration
	// DrainOverride replaces each service's drain time when set (tests).
	DrainOverride time.Duration
	Out           io.Writer
	// CheckTimeout is how long a new version may take over its private check,
	// migrations included.
	CheckTimeout time.Duration
	// SnapshotAge and SnapshotKeep limit how long the snapshots from before
	// updates are kept.
	SnapshotAge  time.Duration
	SnapshotKeep int
	// SteadyFor is how long a container with no healthcheck must have been
	// running before it counts as up.
	SteadyFor time.Duration
}

// DefaultConfig is what a server gets without overrides.
func DefaultConfig(out io.Writer) Config {
	return Config{
		ProbeRollback: true, MinFreeBytes: 1 << 30, MinFreeInodes: 50000,
		MemoryReserve: 128 << 20, VerifyExternal: true,
		Link: "/opt/deploy", ReleasesDir: "/opt/deploy-releases",
		ReadyTimeout: 180 * time.Second, StopTimeout: 15 * time.Second, Out: out,
		CheckTimeout: 10 * time.Minute, SnapshotAge: 7 * 24 * time.Hour, SnapshotKeep: 2,
		SteadyFor: 10 * time.Second,
	}
}

// Options are the command-line choices of one run.
type Options struct {
	Action      string // deploy, auto or rollback
	AllowRewind bool
	PlanOnly    bool
	// AcceptData is the commit whose changes to existing data a person has
	// accepted. It accepts no other commit's.
	AcceptData string
	// NoSnapshot is the commit that a person has chosen to deploy although no
	// snapshot of the services in NoSnapshotOf can be taken before an update
	// that could not be tried first.
	NoSnapshot   string
	NoSnapshotOf []string
}

// Engine runs one deploy.
type Engine struct {
	W World
	J *journal.Store
	C Config
	// Snapshots and Ledgers keep the data from before an update, and what the
	// server knows of each app's data. Both are set whenever W.Data is.
	Snapshots *snapshot.Store
	Ledgers   *appdata.Ledgers
	// CrashPoint, when set, is called after every durable step with its
	// name. The crash tests kill the process there; nothing else sets it.
	CrashPoint func(string)

	rec    *journal.Record
	resume *journal.Record
	// interrupted is set when this run reconciled an unfinished record.
	interrupted bool
	planOnly    bool
	plan        *plan.Plan
	newProj     *plan.Project
	oldProj     *plan.Project
	otherProjs  []*plan.Project // the releases of the record's OtherBases
	uncompared  bool            // the definitions of an earlier release were not compared
	filesUnread bool            // the files that the commits changed are not all known
	acceptData  string
	noSnapshot  string
	noSnapshotOf,
	uncopied []string // what this run could not copy
	// passed are the services whose old version did not start again after the
	// copy, and whose update a person wants all the same.
	passed []passedOver
	// accepted are the undeclared changes that the trial on a copy made, by
	// service, where a person has accepted this release's changes.
	accepted map[string][]appdata.TableChange
	// backupLock releases the backup lock, while this run holds it.
	backupLock func()
	unread     bool // the backups of the app to restore could not be listed
	// stuck are the services an update could not put back.
	stuck []string
	// down are the services whose data is back, and whose previous version did
	// not come up again, until a person has been told. wasDown says that a
	// person has been told of one, and notUp names every one of this process.
	down    []downed
	wasDown bool
	// offline: this run finishes an interrupted deploy without the repository.
	offline bool
	notUp   []string
	// owed are the services of an alert that promised another one if the
	// update fails.
	owed []string
	// refused: no snapshot can be taken first, so the same deploy is refused
	// again.
	refused bool
	// unwritten are the services whose data record could not be written.
	unwritten []string
	// shut are the services whose page stays closed when this run ends.
	shut []string
}

// kitDeclaration is the label Circuit images carry (#259).
const kitDeclaration = "org.vps-app-kit.declaration"

var (
	shaRe     = regexp.MustCompile(`^[0-9a-f]{40}$`)
	composeRe = regexp.MustCompile(`(?m)^[ \t]*(export[ \t]+)?(COMPOSE|DOCKER)_[A-Za-z0-9_.-]*[ \t]*[=:]`)
)

// errStop ends a run with a code and a message, after the record says so.
type errStop struct {
	code    int
	state   journal.State
	outcome string
}

func (e *errStop) Error() string { return e.outcome }

func stop(code int, state journal.State, format string, a ...any) error {
	return &errStop{code: code, state: state, outcome: fmt.Sprintf(format, a...)}
}

func (e *Engine) logf(format string, a ...any) {
	fmt.Fprintf(e.C.Out, "vps-deployd: "+format+"\n", a...)
}

func (e *Engine) crash(point string) {
	if e.CrashPoint != nil {
		e.CrashPoint(point)
	}
}

func (e *Engine) save(point string) error {
	if err := e.J.Save(e.rec); err != nil {
		return err
	}
	e.crash(point)
	return nil
}

func (e *Engine) to(s journal.State, note string) error {
	if err := e.J.Transition(e.rec, s, note); err != nil {
		return err
	}
	e.crash(string(s))
	return nil
}

// Run reconciles any unfinished record, then deploys.
func (e *Engine) Run(o Options) int {
	if present, held := e.W.Host.HeavyLockHeld(); present && !held {
		e.logf("the heavy-operation lock is not held. Run sudo vps-deploy, which takes it, rather than vps-deployd directly.")
		return ExitFailed
	}
	if o.PlanOnly {
		// A plan only reports: it must not move Caddy or remove containers.
		if rec, err := e.J.Current(); err != nil || rec != nil {
			e.logf("a deploy is unfinished (sudo vps-deployd status); a plan only reports, so nothing is reconciled or planned. The next deploy reconciles it.")
			return ExitAttention
		}
	} else if code := e.Reconcile(); code != ExitOK {
		return code
	} else {
		e.wasDown = false // this run may bring it up
		e.reopenServing()
	}
	if o.Action == "" {
		o.Action = "deploy"
	}
	// A deploy interrupted earlier, whose stack was never brought up again,
	// is still to be finished: the marker names it.
	if id, ok := e.J.ConvergeNeeded(); ok {
		e.interrupted = true
		if e.resume == nil && id != "" {
			if prev, err := e.J.Load(id); err == nil {
				if live, _ := e.W.Releases.LiveDir(); live != "" && live == prev.Release {
					e.resume = prev
				}
			}
		}
	}
	rec, err := e.J.Begin(o.Action, o.AllowRewind)
	if err != nil {
		e.logf("cannot write the deploy journal: %v. Nothing has changed.", err)
		return ExitFailed
	}
	e.rec = rec
	e.noSnapshotOf, e.uncopied, e.passed = o.NoSnapshotOf, nil, nil
	e.acceptData, e.noSnapshot, e.accepted = o.AcceptData, o.NoSnapshot, map[string][]appdata.TableChange{}
	e.crash("begun")
	e.logf("deploy %s started (%s).", rec.ID, o.Action)
	err = e.run(o)
	if !o.PlanOnly {
		e.openServing()
	}
	return e.ended(err)
}

// ended closes the record of a run, and turns its result into an exit code.
func (e *Engine) ended(err error) int {
	if err == nil {
		return ExitOK
	}
	var s *errStop
	if !errors.As(err, &s) {
		s = &errStop{code: ExitFailed, state: journal.Failed, outcome: err.Error()}
	}
	s = e.recordStays(s)
	if e.wasDown {
		s = &errStop{code: ExitAttention, state: s.state, outcome: s.outcome}
	}
	if len(e.owed) > 0 && s.code != ExitOK && s.code != ExitAppHeld {
		all := strings.Join(e.owed, ", ")
		e.tell("Deploy failed after the alert about "+all, calm(fmt.Sprintf("The deploy of %s, which changed more rows of %s than the trial did, has failed: %s", short(e.rec.NewHead), all, s.outcome)))
	}
	e.rec.Outcome, e.rec.ExitCode = s.outcome, s.code
	if s.outcome != "" {
		e.logf("%s", s.outcome)
	}
	// A handled result tells auto-deploy it can suppress its own failure
	// report. Only return one after the journal has recorded the outcome.
	var finishErr error
	if s.state == journal.NeedsAttention && e.rec.State == journal.NeedsAttention {
		finishErr = e.J.Save(e.rec)
	} else if !e.rec.State.Terminal() {
		finishErr = e.J.Transition(e.rec, s.state, s.outcome)
	}
	if finishErr != nil {
		e.logf("cannot write the deploy journal: %v", finishErr)
		if s.code == ExitAttention {
			return ExitAttention
		}
		return ExitFailed
	}
	e.crash("ended:" + string(s.state))
	return s.code
}

func (e *Engine) run(o Options) error {
	e.planOnly = o.PlanOnly
	if err := e.doPlan(o); err != nil {
		return err
	}
	if o.PlanOnly {
		return stop(ExitOK, journal.Skipped, "plan only: nothing has changed.")
	}
	if err := e.to(journal.Prepare, ""); err != nil {
		return err
	}
	if err := e.doPrepare(); err != nil {
		return err
	}
	if err := e.to(journal.Validate, ""); err != nil {
		return err
	}
	if err := e.doValidate(); err != nil {
		return err
	}
	if err := e.to(journal.Activate, ""); err != nil {
		return err
	}
	if err := e.doActivate(); err != nil {
		return err
	}
	if err := e.to(journal.Verify, ""); err != nil {
		return err
	}
	verr := e.doVerify()
	if verr != nil {
		return e.afterFailedVerify(verr)
	}
	if len(e.unwritten) > 0 {
		return stop(ExitOK, journal.Failed, "the release is live and every check passed.") // see recordStays
	}
	if err := e.to(journal.Commit, ""); err != nil {
		return err
	}
	e.housekeeping()
	// 4 only for a pre-deploy check's hold, as in the shell (vps-deploy.j2,
	// the last lines): a declaration hold has been alerted, and the deploy
	// of the rest is announced as applied.
	if len(e.rec.PrecheckHeld) > 0 {
		e.rec.ExitCode = ExitAppHeld
	}
	if err := e.J.Transition(e.rec, journal.Committed, "every configured check passed"); err != nil {
		return err
	}
	e.crash("committed")
	_ = e.J.Prune()
	e.logf("deploy %s committed: %s is live and every configured check passed.", e.rec.ID, short(e.rec.NewHead))
	if len(e.rec.HeldServices) > 0 {
		e.logf("the deploy is live, except for these services, which a gate held back: %s", strings.Join(e.rec.HeldServices, " "))
	}
	if e.rec.ExitCode == ExitAppHeld {
		return &errStop{code: ExitAppHeld, state: journal.Committed}
	}
	return nil
}

// ---- plan ----------------------------------------------------------------

func (e *Engine) doPlan(o Options) error {
	r, w := e.rec, e.W
	var err error
	if r.OldHead, err = w.Releases.Current(); err != nil {
		return releaseStop(err, "cannot read the live release: %v. Nothing has changed.", err)
	}
	if r.OldDir, err = w.Releases.LiveDir(); err != nil {
		return stop(ExitFailed, journal.Failed, "cannot read %s: %v. Nothing has changed.", e.C.Link, err)
	}
	r.OldScaffold = "none"
	if r.OldDir != "" {
		r.OldScaffold = w.Releases.Field(r.OldDir, "scaffold")
	}
	var dir string
	if o.Action == "rollback" {
		dir, err = w.Releases.Previous()
		if err != nil {
			return releaseStop(err, "cannot read the release history: %v. Nothing has changed.", err)
		}
		if dir == "" {
			return stop(ExitFailed, journal.Failed, "there is no earlier release to roll back to. Nothing has changed.")
		}
		// A kept release is verified again: a signer may have been removed since.
		if err := w.Releases.Recheck(dir); err != nil {
			return releaseStop(err, "the earlier release %s no longer verifies: %v. Nothing has changed.", dir, err)
		}
	} else {
		dir, err = w.Releases.Prepare()
		var x interface{ ExitCode() int }
		if errors.As(err, &x) && x.ExitCode() == ExitNoContact && o.Action == "auto" && e.interrupted && r.OldDir != "" {
			// An app may be closed or stopped until the interrupted deploy is
			// finished, and the live release is on this server already.
			e.logf("%v. The live release %s is brought up again without the repository.", err, liveName(r.OldDir))
			if err := w.Releases.Recheck(r.OldDir); err != nil {
				return releaseStop(err, "the live release %s no longer verifies: %v. Nothing has changed.", r.OldDir, err)
			}
			dir, e.offline = r.OldDir, true
			// A run that finishes the deploy of this release judges and holds it as
			// that deploy would have. Any other run only starts the release again,
			// and so does one that finds a hold, because there is only one.
			held, herr := w.Releases.Held()
			x := e.resume
			r.Converge = x == nil || x.Release != dir || x.Action == "rollback" || x.Converge || held != "" || herr != nil
		} else if err != nil {
			return releaseStop(err, "vps-release could not prepare the release: %v. Nothing has changed.", err)
		}
	}
	if !regexp.MustCompile(`^` + regexp.QuoteMeta(e.C.ReleasesDir) + `/[0-9a-f]{40}$`).MatchString(dir) {
		return stop(ExitFailed, journal.Failed, "vps-release returned %q, which is not a release. Nothing has changed.", dir)
	}
	r.Release = dir
	r.NewHead = w.Releases.Field(dir, "commit")
	r.NewScaffold = w.Releases.Field(dir, "scaffold")
	if !shaRe.MatchString(r.NewHead) {
		return stop(ExitFailed, journal.Failed, "%s names no commit. Nothing has changed.", dir)
	}
	if o.Action == "auto" && !r.Converge {
		if held, _ := w.Releases.Held(); held == r.NewHead {
			why := "after a rollback or a failed check"
			if w.Releases.HeldForMigration() {
				why = "until a person applies it, because nothing shows that its update is safe for the data"
			}
			// Read only when it is needed: it asks about every container.
			stale := func() bool { return r.OldDir != r.Release && len(e.staleMounts(r.OldDir)) > 0 }
			if r.OldDir == "" || !e.interrupted && !stale() {
				return stop(ExitHeld, journal.Skipped, "%s is held %s; it is not deployed.", short(r.NewHead), why)
			}
			// An interrupted run left the live release part-way up (a deploy
			// or rollback killed after its switch), or a container has files
			// that the live release does not. The tip stays held, and the
			// live release is brought up again in its place.
			e.logf("%s is held %s. The live release %s is brought up again in its place.", short(r.NewHead), why, liveName(r.OldDir))
			dir = r.OldDir
			r.Release, r.Converge = dir, true
			r.NewHead = w.Releases.Field(dir, "commit")
			r.NewScaffold = w.Releases.Field(dir, "scaffold")
		}
	}
	r.BaseHead, r.BaseDir, r.BaseScaffold = r.OldHead, r.OldDir, r.OldScaffold
	bases := []string{r.OldHead}
	if x := e.resume; x != nil && o.Action != "rollback" && x.NewHead == r.NewHead && x.OldHead != r.NewHead {
		r.BaseHead, r.BaseDir, r.BaseScaffold, r.ResumedFrom = x.OldHead, x.OldDir, x.OldScaffold, x.ID
		bases = append(bases, r.BaseHead)
		if r.BaseDir != "" && w.Releases.Field(r.BaseDir, "commit") != r.BaseHead {
			r.BaseDir = r.OldDir // the earlier release has been pruned
		}
		e.logf("this run finishes the interrupted deploy %s, so the plan compares %s with %s.", x.ID, short(r.NewHead), short(r.BaseHead))
	} else if o.Action != "rollback" && r.NewHead == r.OldHead {
		e.logf("%s is already deployed; its containers are brought up again.", short(r.NewHead))
	}
	// A deploy that stopped after its switch leaves the live commit and the
	// last one whose bring-up completed apart, and a container may have the
	// files of either: it kept those of the last completed deploy, or a restart
	// gave it the live ones. What changed since ANY of bases counts. BaseHead
	// is the one the plan and a rollback decision name: the last completed one,
	// or the live one when the last completed one is being deployed (a rollback
	// was interrupted) or the live release is only brought up again.
	if last := w.Releases.LastDeployed(); shaRe.MatchString(last) && r.OldDir != "" && last != r.BaseHead && last != r.NewHead {
		if _, err := w.Releases.ChangedPaths(last, r.NewHead); err == nil {
			bases = append(bases, last)
			if !r.Converge {
				r.BaseHead, r.BaseDir = last, e.C.ReleasesDir+"/"+last
				r.BaseScaffold = w.Releases.Field(r.BaseDir, "scaffold")
				if w.Releases.Field(r.BaseDir, "commit") != last {
					// That release has been removed, so its scaffold is not known
					// and counts as changed.
					r.BaseDir, r.BaseScaffold = r.OldDir, "unknown"
				}
			}
			e.logf("the last deploy that completed is %s, so the plan also compares %s with it.", short(last), short(r.NewHead))
		}
	}
	e.uncompared, e.filesUnread = false, false
	r.OtherBases = nil
	for _, b := range bases {
		if shaRe.MatchString(b) && b != r.BaseHead && b != r.NewHead {
			r.OtherBases = append(r.OtherBases, b)
		}
	}
	// Compose reads COMPOSE_* and DOCKER_* from the project's .env, and would
	// merge an override file silently: both are refused, as in the shell.
	if b, err := w.Releases.ReadFile(dir, ".env"); err == nil && composeRe.Match(b) {
		return stop(ExitFailed, journal.Failed, ".env sets a COMPOSE_* or DOCKER_* variable; compose behaviour must come from the tracked compose files. Nothing has changed.")
	}
	for _, f := range []string{"docker-compose.override.yml", "docker-compose.override.yaml", "compose.override.yml", "compose.override.yaml"} {
		if _, err := w.Releases.ReadFile(dir, f); err == nil {
			return stop(ExitFailed, journal.Failed, "%s is in the release, and compose would merge it. Nothing has changed.", f)
		}
	}
	if err := e.rewindGuard(o); err != nil {
		return err
	}
	if err := e.loadProjects(); err != nil {
		return err
	}
	var changed []string
	changedUnknown := false
	if shaRe.MatchString(r.BaseHead) {
		var err error
		if changed, err = w.Releases.ChangedPaths(r.BaseHead, r.NewHead); err != nil {
			e.logf("the paths %s and %s differ in could not be read (%v); a failed deploy will not roll back by itself.", short(r.BaseHead), short(r.NewHead), err)
			changedUnknown = true
		}
	}
	// What a one-shot service last did is known only if each release that it may
	// have run from was read: the last one that a deploy completed, the live
	// one, and that of a deploy that was interrupted.
	if last := w.Releases.LastDeployed(); shaRe.MatchString(last) && r.OldDir != "" && last != r.BaseHead && last != r.NewHead && !slices.Contains(r.OtherBases, last) ||
		r.BaseDir != "" && w.Releases.Field(r.BaseDir, "commit") != r.BaseHead || len(e.otherProjs) != len(r.OtherBases) {
		e.uncompared = true
	}
	e.filesUnread = changedUnknown || e.uncompared
	changed = append(changed, e.pathsSinceOtherBases(r.NewHead)...)
	nets, err := w.Stack.ChangedNetworks(dir)
	if err != nil {
		return stop(ExitFailed, journal.Failed, "cannot compare the networks with the live ones: %v. Nothing has changed.", err)
	}
	in := plan.Inputs{
		From: r.BaseHead, To: r.NewHead, FromScaffold: r.BaseScaffold, ToScaffold: r.NewScaffold,
		FirstSwitch: r.BaseHead == "none" || r.BaseDir == "", ChangedPaths: changed, ChangedNetworks: nets,
		NewRoutes: e.routeRows(dir), HookApps: map[string]bool{}, ChangedUnknown: changedUnknown,
		StaleMounts: e.staleMounts(dir), OtherBases: e.otherProjs,
	}
	for _, a := range w.Releases.ExecutableHooks(dir) {
		in.HookApps[a] = true
	}
	if r.BaseDir != "" {
		in.OldRoutes = e.routeRows(r.BaseDir)
	}
	e.plan = plan.Build(e.oldProj, e.newProj, in)
	e.liveDrift()
	fmt.Fprint(e.C.Out, e.plan.Text())
	if err := e.storePlan(); err != nil {
		return err
	}
	if len(e.plan.Refusals) > 0 {
		return stop(ExitFailed, journal.Failed, "the plan cannot be activated: %s. Nothing has changed.", strings.Join(e.plan.Refusals, "; "))
	}
	fp, err := e.fingerprint()
	if err != nil {
		return stop(ExitFailed, journal.Failed, "cannot fingerprint the release: %v. Nothing has changed.", err)
	}
	r.Fingerprint = fp
	return e.save("planned")
}

// staleMounts asks which running containers have mounted files that differ
// from a release. Without a complete answer, what was found still counts, the
// plan still has what the commits changed, and one alert is sent until a check
// succeeds.
func (e *Engine) staleMounts(dir string) map[string][]string {
	if e.rec.OldDir == "" {
		return nil // the first switch recreates everything, and nothing came from a release yet
	}
	stale, err := e.W.Stack.StaleMounts(dir)
	first := !e.planOnly && e.W.Releases.MountsRead(err == nil)
	if err != nil {
		e.logf("not every container's mounted files could be compared with the release (%v); only the files the commits changed are certain to be noticed.", err)
	}
	if first {
		e.W.Host.Notify("Mounted files could not be checked",
			"vps-deploy could not compare the mounted files of every running container with the live release. It still recreates each container whose files changed since the live commit or since the last completed deploy. The deploy log says what went wrong, and a host play installs the check again. No further alert is sent until a check succeeds.",
			"default", "warning")
	}
	return stale
}

// pathsSinceOtherBases are the paths that differ between a commit and the
// bases that BaseHead does not name.
func (e *Engine) pathsSinceOtherBases(to string) []string {
	var out []string
	for _, b := range e.rec.OtherBases {
		p, err := e.W.Releases.ChangedPaths(b, to)
		if err != nil {
			e.logf("the paths %s and %s differ in could not be read (%v).", short(b), short(to), err)
			e.filesUnread = true
		}
		out = append(out, p...)
	}
	return out
}

// liveDrift catches a blue/green service whose running container is not the
// image the release names, although the two releases agree: a run that was
// interrupted after the link switch but before the relay recreated it. The
// service is relayed again, rather than recreated in place by the compose up.
func (e *Engine) liveDrift() {
	for i := range e.plan.Services {
		c := &e.plan.Services[i]
		s := e.newProj.Services[c.Name]
		if c.Strategy != plan.Unchanged || s == nil || s.Labels[plan.LabelStrategy] != plan.BlueGreen {
			continue
		}
		ctr, found, err := e.W.Stack.ServiceContainer(c.Name)
		if err != nil || !found || ctr.Image == s.Image {
			continue
		}
		c.Change, c.Strategy = "drift", plan.BlueGreen
		c.Reason = "its running container is " + ctr.Image + ", not the release's image"
		c.Image = &plan.Delta{From: ctr.Image, To: s.Image}
		e.plan.ImagesMoved = true
		if c.Readiness == "" {
			c.Readiness = s.Labels[plan.LabelReadiness]
		}
		if c.Readiness == "" {
			c.Readiness = "/readyz"
		}
		if c.Drain == 0 {
			c.Drain = plan.DefaultDrain
		}
		e.logf("%s: %s; it is relayed again.", c.Name, c.Reason)
	}
}

func (e *Engine) storePlan() error {
	b, err := json.Marshal(e.plan)
	if err != nil {
		return err
	}
	e.rec.Plan = b
	return nil
}

func (e *Engine) loadPlan() *plan.Plan {
	if e.plan == nil && len(e.rec.Plan) > 0 {
		var p plan.Plan
		if json.Unmarshal(e.rec.Plan, &p) == nil {
			e.plan = &p
		}
	}
	return e.plan
}

func (e *Engine) loadProjects() error {
	r := e.rec
	b, err := e.W.Stack.Config(r.Release)
	if err != nil {
		return stop(ExitFailed, journal.Failed, "docker compose config failed for the new release: %v. Nothing has changed.", err)
	}
	if e.newProj, err = plan.Parse(b, r.Release+"\x00"+e.C.Link); err != nil {
		return stop(ExitFailed, journal.Failed, "%v. Nothing has changed.", err)
	}
	e.oldProj = nil
	if r.BaseDir != "" {
		b, err := e.W.Stack.Config(r.BaseDir)
		if err != nil {
			return stop(ExitFailed, journal.Failed, "docker compose config failed for the live release: %v. Nothing has changed.", err)
		}
		if e.oldProj, err = plan.Parse(b, r.BaseDir+"\x00"+e.C.Link); err != nil {
			return stop(ExitFailed, journal.Failed, "%v. Nothing has changed.", err)
		}
	}
	// These only add to what the plan finds, so one that cannot be read does
	// not stop the deploy that may repair it.
	e.otherProjs = nil
	for _, c := range r.OtherBases {
		dir := e.C.ReleasesDir + "/" + c
		if e.W.Releases.Field(dir, "commit") != c {
			continue // removed
		}
		b, err := e.W.Stack.Config(dir)
		if err == nil {
			var p *plan.Project
			if p, err = plan.Parse(b, dir+"\x00"+e.C.Link); err == nil {
				e.otherProjs = append(e.otherProjs, p)
			}
		}
		if err != nil {
			e.logf("the configuration of the earlier release %s could not be read, so its images are not compared: %v", short(c), err)
		}
	}
	return nil
}

// fingerprint covers what the plan was computed from: the release's own
// record and manifest (every file, rendered secrets included), the resolved
// configuration of both releases, and where the live link points.
func (e *Engine) fingerprint() (string, error) {
	r := e.rec
	h := sha256.New()
	fp, err := e.W.Releases.Fingerprint(r.Release)
	if err != nil {
		return "", err
	}
	fmt.Fprintf(h, "release %s %s\n", r.Release, fp)
	fmt.Fprintf(h, "config %s\n", e.newProj.Digest)
	fmt.Fprintf(h, "live %s base %s others %s\n", r.OldDir, r.BaseDir, strings.Join(r.OtherBases, " "))
	if e.oldProj != nil {
		ofp, err := e.W.Releases.Fingerprint(r.BaseDir)
		if err != nil {
			return "", err
		}
		fmt.Fprintf(h, "live-release %s live-config %s\n", ofp, e.oldProj.Digest)
	}
	return fmt.Sprintf("%x", h.Sum(nil)), nil
}

func (e *Engine) rewindGuard(o Options) error {
	r := e.rec
	last := e.W.Releases.LastDeployed()
	if !shaRe.MatchString(last) || last == r.NewHead {
		return nil
	}
	if e.W.Releases.IsAncestor(last, r.NewHead) {
		return nil
	}
	if o.Action == "rollback" || o.AllowRewind || r.Converge {
		e.logf("%s does not descend from the last deployed commit %s; proceeding (%s, allow-rewind=%v, bringing up the live release=%v).", short(r.NewHead), short(last), o.Action, o.AllowRewind, r.Converge)
		return nil
	}
	return stop(ExitFailed, journal.Failed, "%s is not a descendant of the last deployed commit %s, and a rewind to an older commit is refused. An administrator can run sudo vps-deploy --allow-rewind on purpose. Nothing has changed.", short(r.NewHead), short(last))
}

// ---- prepare -------------------------------------------------------------

func (e *Engine) doPrepare() error {
	if err := e.admission("before the image pull"); err != nil {
		return err
	}
	r := e.rec
	if e.offline {
		// The registry may not answer either, and the server has had these images.
		if ids, err := e.imageIDs(); err == nil {
			r.Images = ids
			return e.save("pulled")
		}
	}
	if err := e.W.Stack.Pull(r.Release); err != nil {
		return stop(ExitFailed, journal.Failed, "the image pull failed: %v. The running release is unchanged.", err)
	}
	ids, err := e.imageIDs()
	if err != nil {
		return stop(ExitFailed, journal.Failed, "cannot read the pulled images: %v. The running release is unchanged.", err)
	}
	r.Images = ids
	return e.save("pulled")
}

func (e *Engine) imageIDs() (map[string]string, error) {
	refs, err := e.W.Stack.Images(e.rec.Release)
	if err != nil {
		return nil, err
	}
	return e.W.Stack.ImageIDs(refs)
}

// admission refuses to go on when the disk is too full for the pull, the
// new containers' first writes and the migrations they may run.
func (e *Engine) admission(when string) error {
	root, err := e.W.Stack.DockerRoot()
	if err != nil || root == "" {
		root = "/var/lib/docker"
	}
	seen := map[string]bool{}
	for _, p := range []string{root, e.C.ReleasesDir, "/var/lib/vps-deploy"} {
		if seen[p] {
			continue
		}
		seen[p] = true
		free, inodes, err := e.W.Host.Disk(p)
		if err != nil {
			continue // a path that does not exist here has nothing to fill
		}
		if free < e.C.MinFreeBytes {
			return stop(ExitFailed, journal.Failed,
				"%s has %d MB free %s, and a deploy needs at least %d MB. The running release is unchanged. Free space (sudo docker image prune -a removes images no container uses), then deploy again.",
				p, free>>20, when, e.C.MinFreeBytes>>20)
		}
		if inodes < e.C.MinFreeInodes {
			return stop(ExitFailed, journal.Failed,
				"%s has %d free inodes %s, and a deploy needs at least %d. The running release is unchanged. Remove unneeded files there, then deploy again.",
				p, inodes, when, e.C.MinFreeInodes)
		}
	}
	return nil
}

// ---- validate ------------------------------------------------------------

func (e *Engine) doValidate() error {
	r := e.rec
	// Read everything again from the host and compare with the plan.
	if err := e.loadProjects(); err != nil {
		return err
	}
	fp, err := e.fingerprint()
	if err != nil || fp != r.Fingerprint {
		return stop(ExitFailed, journal.Failed, "the release, its settings or the live release changed after the plan, so the plan no longer describes what would be activated. Nothing has changed; deploy again to plan afresh.")
	}
	ids, err := e.imageIDs()
	if err != nil || !sameMap(ids, r.Images) {
		return stop(ExitFailed, journal.Failed, "the images changed after they were pulled, so the plan no longer describes what would be activated. Nothing has changed; deploy again.")
	}
	p := e.loadPlan()
	if err := e.acceptance(); err != nil {
		return err
	}
	planned := map[string]string{}
	for _, c := range p.Services {
		planned[c.Name] = c.Strategy
	}
	if err := e.classifyData(p); err != nil {
		return err
	}
	if err := e.gates(p); err != nil {
		return err
	}
	// A service eligible for a switch without downtime by default (no
	// strategy label, and two versions that share their data) is relayed when
	// its image is a kit app, which answers /readyz and sends X-Release.
	for i := range p.Services {
		c := &p.Services[i]
		if !c.DefaultBlueGreen || c.Strategy != plan.Recreate {
			continue
		}
		s := e.newProj.Services[c.Name]
		if s == nil {
			continue
		}
		if labels, err := e.W.Stack.ImageLabels(s.Image); err == nil && labels[kitDeclaration] != "" {
			c.Strategy, c.Reason = plan.BlueGreen, "by default: a kit app whose two versions share their data"
		}
	}
	// Memory headroom for the candidates, which run together: each one
	// admitted takes its share from what the next one may have.
	var committed int64
	for i := range p.Services {
		c := &p.Services[i]
		if c.Strategy != plan.BlueGreen {
			continue
		}
		need, avail, err := e.headroom(c.Name)
		if err == nil && avail-committed >= need+e.C.MemoryReserve {
			committed += need
			continue
		}
		c.Strategy = plan.StopFirst
		c.Reason = fmt.Sprintf("only %d MiB of memory is left for it, and a second copy needs about %d MiB with the %d MiB reserve kept free", (avail-committed)>>20, need>>20, e.C.MemoryReserve>>20)
		e.logf("%s will be brought up stop-first: %s.", c.Name, c.Reason)
		e.W.Host.Notify("Deploy: "+c.Name+" brought up stop-first",
			fmt.Sprintf("The deploy of %s brings %s up stop-first rather than blue/green, because %s. %s will be unavailable while its new container starts.", short(r.NewHead), c.Name, c.Reason, c.Name),
			"default", "warning")
	}
	// The plan was printed before the images could be compared.
	for _, c := range p.Services {
		if c.Strategy != planned[c.Name] || (c.Strategy == plan.StopFirst && c.Reason != "") {
			why := ""
			if c.Reason != "" {
				why = ", because " + c.Reason
				if strings.HasPrefix(c.Reason, "by default") {
					why = " " + c.Reason
				}
			}
			e.logf("now that the images have been compared, %s will be updated by %s%s.", c.Name, c.Strategy, why)
		}
	}
	if err := e.storePlan(); err != nil {
		return err
	}
	if err := e.rehearseAll(p); err != nil {
		return err
	}
	return e.save("validated")
}

// headroom estimates the memory a candidate needs: half again what the live
// container uses now, at least 32 MiB, at most its limit; and what is free.
func (e *Engine) headroom(service string) (need, avail int64, err error) {
	avail, err = e.W.Host.MemAvailable()
	if err != nil {
		return 0, 0, err
	}
	need = 32 << 20
	if c, found, _ := e.W.Stack.ServiceContainer(service); found {
		if used, err := e.W.Stack.MemoryUsage(c.Name); err == nil && used*3/2 > need {
			need = used * 3 / 2
		}
	}
	if s := e.newProj.Services[service]; s != nil {
		var limit int64
		if _, err := fmt.Sscanf(s.MemLimit, "%d", &limit); err == nil && limit > 0 && need > limit {
			need = limit
		}
	}
	return need, avail, nil
}

// gates runs the shell's per-app checks (#259's declarations, #338's
// pre-deploy checks) before anything changes, through the same helpers. A
// held app keeps the containers it has; the rest of the deploy goes ahead.
func (e *Engine) gates(p *plan.Plan) error {
	if e.W.Gates != nil {
		if err := e.stackGate(); err != nil {
			return err
		}
	}
	if err := e.unattended(p); err != nil {
		return err
	}
	if e.W.Gates == nil {
		return nil
	}
	return e.declarationsAndPrecheck(p)
}

// stackGate runs the stack gate first, as in the shell: a structural
// failure refuses the deploy, and the declaration check then reads the stack
// that passed. A gate that cannot run refuses it too.
func (e *Engine) stackGate() error {
	r := e.rec
	refusal, err := e.W.Gates.Stack(r.Release)
	switch {
	case errors.Is(err, ErrStackGateMissing):
		refusal = &StackRefusal{Title: "the stack gate is missing", Why: "/usr/local/sbin/vps-deploy-stack-gate is not installed (run the deploy-user play)"}
	case err != nil:
		refusal = &StackRefusal{Title: "the stack gate could not run", Why: "the stack gate could not check the release", Detail: err.Error()}
	}
	if refusal == nil {
		return nil
	}
	// The shell's stack_refuse, word for word (vps-deploy.j2 220-230).
	e.W.Host.Notify("Deploy refused: "+refusal.Title,
		fmt.Sprintf("vps-deploy did not bring the stack up, and the running containers are unchanged, because %s:\n%s\n\nCorrect the release (docs/04, \"Outbound access\" and \"A uid for each app\") and push again.", refusal.Why, refusal.Detail),
		"high", "warning")
	return stop(ExitFailed, journal.Failed, "refusing to deploy: %s. Nothing has changed.", refusal.Why)
}

// unattended leaves to a person what nothing shows to be safe and the engine
// cannot try first: an automatic deploy holds the commit, sends one alert and
// stops before anything changes, with exit 3. A person applies it with sudo
// vps-deploy, which takes a snapshot first where it can (keepFirst).
func (e *Engine) unattended(p *plan.Plan) error {
	r := e.rec
	// Only a run that compares the live release with the new one: not the
	// first switch from a checkout, not a run that brings the live release up
	// again, and not one that finishes an interrupted deploy whose switch
	// already made the new release live.
	if r.Action != "auto" || r.Converge || r.ResumedFrom != "" || !shaRe.MatchString(r.OldHead) || r.OldDir == "" || r.NewHead == r.OldHead {
		return nil
	}
	var names, whys []string
	for _, c := range p.Waiting() {
		if !e.isHeld(c.Name) {
			names = append(names, c.Name)
			whys = append(whys, fmt.Sprintf("- %s: %s.", c.Name, c.Waits))
		}
	}
	if len(names) == 0 {
		return nil
	}
	all := strings.Join(names, ", ")
	next := fmt.Sprintf("Automatic deploys skip %s.", short(r.NewHead))
	if err := e.W.Releases.HoldMigration(r.NewHead); err != nil {
		e.logf("the hold on %s could not be recorded: %v", short(r.NewHead), err)
		next = fmt.Sprintf("The hold on %s could not be recorded, so automatic deploys may try it again.", short(r.NewHead))
	} else {
		r.HoldDone = true
	}
	then := "When the last backup is recent and you are ready, apply the update with: sudo vps-deploy"
	if _, err := e.keepers(p); err != nil && e.refused {
		why := calm(err.Error())
		then = strings.ToUpper(why[:1]) + why[1:] + ". " + strings.Replace(e.withoutSnapshot(), "refuses this release again", "refuses this release", 1)
	}
	e.W.Host.Notify("Deploy needs you: the update of "+all+" waits for you",
		fmt.Sprintf("The server has not deployed %s, because it cannot find out by itself whether the change is safe for the data:\n%s\n\nNothing has changed on the server. %s\n\n%s", short(r.NewHead), strings.Join(whys, "\n"), next, then),
		"high", "warning")
	return stop(ExitHeld, journal.Skipped, "%s updates %s, and nothing shows that the update is safe for the data, so it waits for a person. Nothing has changed.", short(r.NewHead), all)
}

// declarationsAndPrecheck runs the per-app gates after the stack gate.
func (e *Engine) declarationsAndPrecheck(p *plan.Plan) error {
	r := e.rec
	held := map[string]bool{}
	apps := map[string]bool{}
	holds, present, err := e.W.Gates.Declarations(r.Release, r.Release)
	r.DeclChecked = present && err == nil
	if err != nil {
		e.W.Host.Notify("Deploy refused: the app declaration check could not run",
			fmt.Sprintf("vps-deployd has not deployed %s, because the check that compares each image's declaration with what this server allows could not run. The running release has not changed. The deploy log has the check's own message.", short(r.NewHead)),
			"high", "warning")
		return stop(ExitFailed, journal.Failed, "the app declaration check could not run (%v). Nothing has changed.", err)
	}
	if !present {
		e.logf("this release's scaffold has no app declaration check; deploying without it.")
	}
	var summary []string
	for _, h := range holds {
		apps[h.App] = true
		for _, s := range h.Services {
			held[s] = true
		}
		summary = append(summary, h.App+": "+h.Why)
	}
	holdOneShots(e.newProj, held)
	if len(holds) > 0 {
		var names []string
		for a := range apps {
			names = append(names, a)
		}
		sort.Strings(names)
		e.W.Host.Notify("Deploy did not update "+strings.Join(names, ", "),
			fmt.Sprintf("vps-deployd is deploying %s without updating these apps, because each new image declares more than this server allows:\n\n%s\n\nThe services that run each held image keep the containers they had before this deploy, and a service that was not running is not started. The rest of the deploy goes ahead.\n\nIf the new declaration is intended, change what the server allows in the server repo (scaffold/docs/04-server-repo.md, \"What an app may declare\"), then push. If it is not intended, correct the app and publish a new image.", short(r.NewHead), strings.Join(summary, "\n\n")),
			"high", "warning")
	}
	a := PrecheckArgs{Commit: r.NewHead, AllDue: p.FirstSwitch, Skip: sortedKeys(held)}
	for _, c := range p.Services {
		if held[c.Name] {
			continue
		}
		if c.OnChangedNetwork {
			a.NetworkChanged = append(a.NetworkChanged, c.Name)
		} else if len(c.MountedFiles) > 0 {
			a.Force = append(a.Force, c.Name)
		}
	}
	pre, present, err := e.W.Gates.Precheck(r.Release, a)
	if err != nil {
		return stop(ExitFailed, journal.Failed, "the pre-deploy checks could not read the compose configuration (%v). Nothing has changed.", err)
	}
	if !present {
		e.logf("this host has no pre-deploy check helper; deploying without it.")
	}
	pheld := map[string]bool{}
	for _, s := range pre {
		held[s] = true
		apps[s] = true
		pheld[s] = true
	}
	holdOneShots(e.newProj, held)
	r.HeldServices, r.HeldApps, r.PrecheckHeld = sortedKeys(held), sortedKeys(apps), sortedKeys(pheld)
	if len(held) > 0 {
		e.logf("holding back %s (services %s); deploying the rest.", strings.Join(r.HeldApps, ", "), strings.Join(r.HeldServices, " "))
		for i := range p.Services {
			if held[p.Services[i].Name] && p.Services[i].Strategy != plan.Unchanged {
				p.Services[i].Strategy, p.Services[i].Reason = "held", "a pre-deploy gate held it back"
			}
		}
	}
	return nil
}

// holdOneShots also holds each service that runs once before a held one. It
// prepares what the held service uses, so it must not run for a version that
// does not start, and compose up --wait fails on a service that has ended
// unless one that waits for it comes up in the same call.
func holdOneShots(p *plan.Project, held map[string]bool) {
	for more := true; more; {
		more = false
		for n, s := range p.Services {
			if !held[n] && slices.ContainsFunc(s.AwaitedBy, func(by string) bool { return held[by] }) {
				held[n], more = true, true
			}
		}
	}
}

// withWaiting adds the services that wait for a one-shot service of the list,
// so that Compose runs it first and does not take its end for a failure.
func withWaiting(p *plan.Project, svcs []string) []string {
	for i := 0; i < len(svcs); i++ { // it grows
		if s := p.Services[svcs[i]]; s != nil {
			for _, by := range s.AwaitedBy {
				if !slices.Contains(svcs, by) {
					svcs = append(svcs, by)
				}
			}
		}
	}
	return svcs
}

// notHeld lists a stack's services less the held ones, and first holds the
// one-shot services that this release gives the held ones.
func (e *Engine) notHeld(dir string) []string {
	b, err := e.W.Stack.Config(dir)
	if err != nil {
		return nil
	}
	proj, err := plan.Parse(b, dir)
	if err != nil {
		return nil
	}
	held := map[string]bool{}
	for _, s := range e.rec.HeldServices {
		held[s] = true
	}
	holdOneShots(proj, held)
	e.rec.HeldServices = sortedKeys(held)
	var out []string
	for n := range proj.Services {
		out = append(out, n)
	}
	sort.Strings(out)
	return e.withoutHeld(out)
}

func (e *Engine) withoutHeld(svcs []string) []string {
	var out []string
	for _, s := range svcs {
		if !e.isHeld(s) {
			out = append(out, s)
		}
	}
	return out
}

func (e *Engine) isHeld(svc string) bool {
	for _, h := range e.rec.HeldServices {
		if h == svc {
			return true
		}
	}
	return false
}

// ---- activate ------------------------------------------------------------

func (e *Engine) doActivate() error {
	r, w, p := e.rec, e.W, e.loadPlan()
	if live, err := w.Releases.LiveDir(); err != nil || live != r.OldDir {
		return stop(ExitFailed, journal.Failed, "%s moved after the plan (now %q). Nothing has changed; deploy again.", e.C.Link, live)
	}
	if err := e.admission("before the new containers start"); err != nil {
		return err
	}
	bg := p.ByStrategy(plan.BlueGreen)
	// Phase A: each blue/green service gets a candidate from the new
	// release, readiness, the switch and a check through Caddy, before
	// anything else changes. A failure here leaves the host as it was.
	for _, svc := range bg {
		err := e.relayStart(svc)
		var u unrelayable
		if err != nil && errors.As(err, &u) && p.Service(svc).DefaultBlueGreen {
			// Switched only by default, and it cannot be: the plain recreate
			// it would have had deploys it instead.
			e.abandonRelays([]string{svc})
			c := p.Service(svc)
			c.Strategy, c.Reason = plan.Recreate, "the default switch without downtime cannot apply: "+err.Error()
			e.logf("%s: %s; it is recreated instead.", svc, c.Reason)
			if serr := e.storePlan(); serr != nil {
				return serr
			}
			continue
		}
		if err != nil {
			e.abandonRelays(bg)
			// Only a forward deploy holds its commit. A run bringing the live
			// release up again (after a rollback) keeps the hold it found, and
			// a --rollback holds nothing new.
			holdNote := " Nothing is held, so the next deploy tries again."
			if (r.Action == "deploy" || r.Action == "auto") && !r.Converge {
				if hErr := w.Releases.Hold(r.NewHead); hErr == nil {
					r.HoldDone = true
					holdNote = fmt.Sprintf(" Automatic deploys skip %s until a new commit reaches the branch; sudo vps-release unhold lets them try it again.", short(r.NewHead))
				}
			}
			msg := fmt.Sprintf("The new version of %s did not pass its checks before taking traffic: %v. The running version keeps serving, and nothing else has changed.%s", svc, err, holdNote)
			w.Host.Notify("Deploy stopped: "+svc+" candidate failed", msg, "high", "warning")
			return stop(ExitFailed, journal.Failed, "%s", msg)
		}
	}
	bg = p.ByStrategy(plan.BlueGreen)
	// Then each service whose data changes is paused, copied and checked. Any
	// failure from here until it opens puts its old data and version back.
	if err := e.prepareSafe(p); err != nil {
		e.abandonRelays(bg)
		return err
	}
	err := e.goLive(p, bg)
	if err == nil {
		return nil
	}
	// Whatever failed, each relay goes back to its old container, and each
	// service that has not opened gets its data and old version back. One that
	// cannot be put back needs a person, whatever else went wrong.
	e.abandonRelays(bg)
	var uf *upFailed
	failedUp := errors.As(err, &uf) // its own alert names what is not running
	if r.Switched && !failedUp {
		e.notePassed()
	}
	if !r.Switched {
		// The old version is still the live one, so it is tried once more.
		for _, o := range e.passed {
			if err := e.phase(o.x, journal.Stopping); err != nil {
				e.logf("%s: the journal could not record %s: %v", o.x.Service, journal.Stopping, err)
			}
		}
	}
	e.returnSafe()
	if err := e.safeAttention(); err != nil {
		return err
	}
	e.tellDown("The deploy stopped first, for this reason: " + calm(err.Error()))
	for _, svc := range r.SafeNames() {
		if r.Safe[svc].Phase == journal.Returned {
			e.forgetAttempt(svc) // it ended by itself
		}
	}
	if !failedUp {
		return err
	}
	// The health wait failed, so the shell's rollback rule applies.
	if uf.closed != "" {
		return e.afterFailedOpening(uf)
	}
	return e.afterFailedUp(uf)
}

// goLive switches the release and brings its stack up. doActivate undoes what
// can be undone when it fails.
func (e *Engine) goLive(p *plan.Plan, bg []string) error {
	r, w := e.rec, e.W
	// The backup set goes in after the gates, so that a held copy keeps the
	// backup plan of the containers it still runs.
	if err := w.Releases.BackupSet(r.Release, r.HeldApps); err != nil {
		return stop(ExitFailed, journal.Failed, "vps-release could not install the backup set of %s: %v. The running release is unchanged.", short(r.NewHead), err)
	}
	// From here on nothing may start the old version again.
	for _, o := range e.passed {
		if err := e.phase(o.x, journal.Returned); err != nil {
			return err
		}
	}
	if err := w.Releases.Switch(r.Release); err != nil {
		return stop(ExitFailed, journal.Failed, "vps-release could not switch %s: %v. The running release is unchanged.", e.C.Link, err)
	}
	r.Switched = true
	if err := e.save("switched"); err != nil {
		return err
	}
	if err := e.holdBookkeeping(); err != nil {
		return err
	}
	skip := map[string]bool{}
	for _, a := range r.HeldApps {
		skip[a] = true
	}
	if err := w.Host.RunHooks(e.C.Link, skip); err != nil {
		return stop(ExitFailed, journal.Failed, "an app deploy hook failed: %v. %s points at %s.", err, e.C.Link, short(r.NewHead))
	}
	r.HooksRun = true
	if err := e.save("hooks"); err != nil {
		return err
	}
	if err := w.Host.SaveContainerLogs(); err != nil {
		e.logf("could not save the containers' log lines before the deploy: %v", err)
	}
	if err := e.bringUp(p, bg); err != nil {
		return err
	}
	r.StackUp = true
	if err := e.save("stack-up"); err != nil {
		return err
	}
	if err := e.J.ClearConverge(); err != nil {
		e.logf("cannot clear the bring-up marker: %v", err)
	}
	if err := w.Releases.RecordDeployed(r.NewHead); err != nil {
		return stop(ExitFailed, journal.Failed, "cannot record the deployed commit: %v", err)
	}
	r.Recorded = true
	return e.save("recorded")
}

// holdNew holds this run's commit, and reports whether it is held. A run that
// brings the live release up again in place of the held newest commit writes no
// hold: there is only one, and it would let automatic deploys take that commit.
func (e *Engine) holdNew() (bool, error) {
	if e.rec.Converge {
		held, _ := e.W.Releases.Held()
		return held == e.rec.NewHead, nil
	}
	err := e.W.Releases.Hold(e.rec.NewHead)
	return err == nil, err
}

// holdSentence holds this run's commit and says so for an alert.
func (e *Engine) holdSentence() string {
	held, err := e.holdNew()
	switch {
	case err != nil:
		e.logf("the hold on %s could not be recorded: %v", short(e.rec.NewHead), err)
		return fmt.Sprintf(" The hold on %s could not be recorded.", short(e.rec.NewHead))
	case held:
		return fmt.Sprintf(" Automatic deploys skip %s until a new commit reaches the branch.", short(e.rec.NewHead))
	}
	return ""
}

func (e *Engine) holdBookkeeping() error {
	r := e.rec
	var err error
	if r.Converge {
		// Bringing the live release up again in place of a held tip: the
		// hold stays, so auto-deploy keeps skipping that tip.
	} else if r.Action == "rollback" {
		if shaRe.MatchString(r.OldHead) {
			err = e.W.Releases.Hold(r.OldHead)
		}
	} else {
		err = e.W.Releases.Unhold()
	}
	if err != nil {
		e.logf("the hold could not be updated: %v", err)
	}
	r.HoldDone = true
	return e.save("hold")
}

// up runs one compose up and records its window in the journal: a
// "recreate-start" and a "recreate-end" step naming the services compose may
// stop and start (all of them, for a whole-stack up), so a traffic check can
// tell a declared stop-first or recreate window from a fault.
func (e *Engine) up(o UpOptions) error {
	who := "the stack"
	if len(o.Services) > 0 {
		who = strings.Join(o.Services, " ")
	}
	_ = e.J.Note(e.rec, "recreate-start", who)
	err := e.W.Stack.Up(e.C.Link, o)
	note := who
	if err != nil {
		note += " (failed)"
	}
	_ = e.J.Note(e.rec, "recreate-end", note)
	return err
}

// upFailed is a compose up --wait that failed after its retry: the health
// wait, which the shell rolls back by the same rule as failed probes.
type upFailed struct {
	msg string
	// lead, when set, replaces the alert's list of containers that are not
	// running: the answers wait names what the copy answered instead.
	lead string
	// closed names the service that did not open after its data was updated.
	closed string
}

func (u *upFailed) Error() string { return u.msg }

func upFailure(format string, a ...any) error {
	return &upFailed{msg: fmt.Sprintf(format, a...)}
}

// bringUp: services on changed networks, the blue/green relays' second
// half, the stack, then the services whose mounted files changed.
func (e *Engine) bringUp(p *plan.Plan, bg []string) error {
	var netSvcs, mountSvcs []string
	held := len(e.rec.HeldServices) > 0
	var include []string
	for _, c := range p.Services {
		if e.isHeld(c.Name) {
			continue
		}
		if c.Change != "removed" {
			include = append(include, c.Name)
		}
		if c.OnChangedNetwork {
			netSvcs = append(netSvcs, c.Name)
		}
		if len(c.MountedFiles) > 0 && c.Strategy != plan.BlueGreen && c.Strategy != plan.SafeUpdate {
			mountSvcs = append(mountSvcs, c.Name)
		}
	}
	netSvcs, mountSvcs = withWaiting(e.newProj, netSvcs), withWaiting(e.newProj, mountSvcs)
	// The services whose data changed open first: each is closed to people
	// until it does, and nothing after it can then send its data back.
	for _, svc := range p.ByStrategy(plan.SafeUpdate) {
		if err := e.openSafe(svc); err != nil {
			return err
		}
	}
	for _, c := range p.Services {
		if c.Finishing && !e.isHeld(c.Name) {
			if err := e.finishOpening(c.Name); err != nil {
				return err
			}
		}
	}
	if len(netSvcs) > 0 {
		e.logf("recreating services on networks whose definition changed: %s", strings.Join(netSvcs, " "))
		if err := e.up(UpOptions{Services: netSvcs, ForceRecreate: true, NoDeps: held}); err != nil {
			return upFailure("compose up failed for the services on changed networks: %v", err)
		}
	}
	for _, svc := range bg {
		if err := e.relayFinish(svc); err != nil {
			return err
		}
	}
	// With an app held back, only the named services come up, and none of
	// their dependencies, so compose neither replaces nor starts a held one.
	all := UpOptions{ForceRecreate: p.FirstSwitch}
	if held {
		all = UpOptions{Services: include, NoDeps: true, ForceRecreate: p.FirstSwitch}
	}
	if !held || len(include) > 0 {
		if err := e.up(all); err != nil {
			return upFailure("compose up failed: %v", err)
		}
	}
	if len(mountSvcs) > 0 {
		e.logf("recreating services whose mounted files changed: %s", strings.Join(mountSvcs, " "))
		if err := e.up(UpOptions{Services: mountSvcs, ForceRecreate: true, NoDeps: held}); err != nil {
			return upFailure("compose up failed for the services whose mounted files changed: %v", err)
		}
	}
	for _, c := range p.Services {
		if c.Answers == "" || e.isHeld(c.Name) || c.Strategy == plan.Remove || c.Strategy == plan.Unchanged {
			continue
		}
		if err := e.waitAnswers(c.Name, c.AnswersPort, c.Answers); err != nil {
			return &upFailed{msg: err.Error(), lead: err.Error()}
		}
	}
	return e.settleData(p)
}

// waitAnswers asks a service with no health check of its own for path,
// with GET from Caddy's container straight to port, until it answers below
// 500 or the ready time runs out (backbar.yaml, A2.1). First, as relayPort
// does for blue/green, it holds the deploy when Caddy dials the service on
// another port: the probe would pass while people received 502.
func (e *Engine) waitAnswers(svc, port, path string) error {
	dials, err := e.W.Router.Dials()
	if err != nil {
		return fmt.Errorf("the deploy cannot read Caddy's configuration to confirm the port Caddy dials for %s: %v", svc, err)
	}
	for _, d := range dials {
		if h, p, ok := strings.Cut(d, ":"); ok && strings.EqualFold(h, svc) && p != port { // DNS names ignore case
			return fmt.Errorf("Caddy dials %s:%s, but %s listens on port %s (site.port), so people would receive 502. "+
				"Make the copy's .caddy route dial %s:%s, or set site.port to %s", h, p, svc, port, svc, port, p)
		}
	}
	deadline := e.W.Host.Now().Add(e.C.ReadyTimeout)
	var last Probe
	for {
		c, found, err := e.W.Stack.ServiceContainer(svc)
		if err == nil && found && !c.Running {
			return fmt.Errorf("%s stopped before it answered %s", svc, path)
		}
		if found && c.Running {
			last = e.W.Prober.Ready(svc, port, path)
			if last.Err == nil && last.Status >= 100 && last.Status < 500 {
				e.logf("%s answered %s with %d", svc, path, last.Status)
				return nil
			}
		}
		if !e.W.Host.Now().Before(deadline) {
			if last.Err == nil && last.Status != 0 {
				return fmt.Errorf("%s answered GET %s on port %s with status %d within %s, and the deploy waits for a status below 500",
					svc, path, port, last.Status, e.C.ReadyTimeout)
			}
			return fmt.Errorf("%s did not answer GET %s on port %s within %s (%s)", svc, path, port, e.C.ReadyTimeout, describe(last))
		}
		e.W.Host.Sleep(2 * time.Second)
	}
}

// ---- verify --------------------------------------------------------------

type layerFailure struct {
	layers []string
	// localHosts are the sites the local probes found failing, as
	// vps-deploy-probes names them.
	localHosts []string
	saveErr    error // the journal could not record the results
}

func (l *layerFailure) Error() string {
	msg := strings.Join(l.layers, "; ")
	if l.saveErr != nil {
		msg += fmt.Sprintf(" (and the journal could not record these results: %v)", l.saveErr)
	}
	return msg
}

func (e *Engine) doVerify() error {
	r := e.rec
	res := map[string]string{}
	var failed, localHosts []string
	record := func(layer, result string, ok bool) {
		res[layer] = result
		if !ok {
			failed = append(failed, layer+": "+result)
		}
		e.logf("verify %s: %s", layer, result)
	}
	// 1. The local probes (vps-deploy-probes).
	if hosts, err := e.W.Prober.LocalProbes(e.C.Link); err != nil || len(hosts) > 0 {
		if len(hosts) == 0 {
			hosts = []string{fmt.Sprint(err)}
		}
		localHosts = hosts
		record("local", "failed for "+strings.Join(hosts, ", "), false)
	} else {
		record("local", "passed", true)
	}
	// 2. The release each blue/green service now serves through Caddy.
	sites := e.sites(r.Release)
	relNotes, relOK := []string{}, true
	for _, svc := range r.RelayNames() {
		x := r.Relays[svc]
		if x.Abandoned || x.NewRelease == "" {
			continue
		}
		for _, host := range e.hostsFor(svc) {
			pr := e.W.Prober.ThroughCaddy(host, e.releasePath(svc), nil)
			if pr.Release != x.NewRelease {
				relOK = false
				relNotes = append(relNotes, fmt.Sprintf("%s answered X-Release %q, expected %q", host, pr.Release, x.NewRelease))
			} else {
				relNotes = append(relNotes, fmt.Sprintf("%s serves %s", host, x.NewRelease))
			}
		}
	}
	if len(relNotes) == 0 {
		record("release", "no blue/green service changed", true)
	} else {
		record("release", strings.Join(relNotes, "; "), relOK)
	}
	// 3. External HTTPS through the public name.
	if !e.C.VerifyExternal {
		record("external", "not configured (DEPLOY_VERIFY_EXTERNAL=0)", true)
	} else if e.C.AwaitsDNS {
		record("external", "not tested, because vps-dns-arrival still waits for this server's DNS records or certificates", true)
	} else {
		var notes []string
		ok := true
		// A host this deploy adds may still be waiting for DNS or its
		// certificate; it is reported, not tested.
		added := map[string]bool{}
		env := e.envValues(r.Release)
		if p := e.loadPlan(); p != nil {
			for _, row := range p.RoutesAdded {
				if f := strings.Fields(row); len(f) > 0 {
					for _, a := range strings.Split(f[0], ",") {
						added[resolvePlaceholders(strings.TrimPrefix(strings.TrimSpace(a), "https://"), env)] = true
					}
				}
			}
		}
		for _, s := range sites {
			if added[s.host] {
				notes = append(notes, s.host+" is new in this deploy (not tested)")
				continue
			}
			pr, inDNS := e.W.Prober.External(s.host, "/")
			switch {
			case !inDNS:
				notes = append(notes, s.host+" is not in public DNS (skipped)")
			case pr.Err != nil || pr.Status == 0 || pr.Status >= 500:
				ok = false
				notes = append(notes, fmt.Sprintf("%s: %s", s.host, describe(pr)))
			default:
				notes = append(notes, fmt.Sprintf("%s %d", s.host, pr.Status))
			}
		}
		if len(notes) == 0 {
			notes = []string{"no sites"}
		}
		record("external", strings.Join(notes, "; "), ok)
	}
	// 4. The authenticated smoke test, when a synthetic identity is set up.
	input, _ := json.Marshal(map[string]any{"commit": r.NewHead, "release": r.Release, "deploy": r.ID, "services": e.relayReleases()})
	if configured, err := e.W.Prober.Smoke(input); !configured {
		record("smoke", "not configured", true)
	} else if err != nil {
		record("smoke", "failed: "+err.Error(), false)
	} else {
		record("smoke", "passed", true)
	}
	// 5. Negative access: forged identity on a gated site, and no route to a
	// candidate by its own name.
	var neg []string
	negOK := true
	forged := map[string]string{"Remote-User": "forged", "Remote-Email": "forged@example.invalid", "Remote-Groups": "admins"}
	for _, s := range sites {
		if !s.gated {
			continue
		}
		pr := e.W.Prober.ThroughCaddy(s.host, "/vps-deployd-negative-"+r.ID[len(r.ID)-8:], forged)
		if pr.Status != 302 {
			negOK = false
			neg = append(neg, fmt.Sprintf("%s with forged identity headers answered %s, expected 302 to sign-in", s.host, describe(pr)))
		}
	}
	for _, svc := range r.RelayNames() {
		pr := e.W.Prober.ThroughCaddy(svc+"-candidate", "/", nil)
		if pr.Status >= 200 && pr.Status < 400 {
			negOK = false
			neg = append(neg, fmt.Sprintf("the candidate name %s-candidate answered %d through Caddy", svc, pr.Status))
		}
	}
	if len(neg) == 0 {
		neg = []string{"forged identity refused and no candidate routable"}
	}
	record("negative", strings.Join(neg, "; "), negOK)
	r.Verifying = res
	if err := e.save("verified"); err != nil {
		// The checks' results stand even when the journal cannot record
		// them: a failed layer is still reported as one, so the decision
		// after it is made on what failed, with the save error beside it.
		if len(failed) > 0 {
			return &layerFailure{layers: failed, localHosts: localHosts, saveErr: err}
		}
		return err
	}
	if len(failed) > 0 {
		return &layerFailure{layers: failed, localHosts: localHosts}
	}
	return nil
}

func describe(p Probe) string {
	if p.Err != nil {
		return p.Err.Error()
	}
	if p.Status == 0 {
		return "no answer"
	}
	return fmt.Sprint(p.Status)
}

func (e *Engine) relayReleases() map[string]string {
	out := map[string]string{}
	for n, x := range e.rec.Relays {
		if x.NewRelease != "" && !x.Abandoned {
			out[n] = x.NewRelease
		}
	}
	return out
}

// failure is a failed deploy as the shell's rollback rule reports it
// (vps-deploy.j2, rollback_or_alert and perform_rollback): the trigger names
// every alert ("<trigger>: rolled back to C", "<trigger> and the rollback did
// not come up"), and the lead opens each alert's body.
type failure struct {
	trigger string
	lead    string
	// summary is the run's outcome line in the log and the journal when the
	// deploy stays live.
	summary string
	// failed and cause make the outcome line after a rollback that came up:
	// "the new release B <failed> (<cause>), so vps-deploy rolled it back and
	// the previous release A is live again". The line names the forward
	// failure as the release's, so that it does not read as the rollback's.
	failed string
	cause  string
	// liveAlert sends the one alert for a deploy that stays live. When nil,
	// the alert is "<trigger> and was not rolled back", as the shell's.
	liveAlert func(outcome string)
	// liveCode is the exit of a deploy that stays live and has been alerted.
	liveCode int
	// housekeeping: the prunes and notices follow, as they do after the
	// shell's probes. A failed health wait exits before them, in both.
	housekeeping bool
}

// afterFailedVerify applies the shell's automatic-rollback rule (docs/15).
func (e *Engine) afterFailedVerify(verr error) error {
	w := e.W
	why := verr.Error()
	// Fail closed: the local probes count as passed only when the error is a
	// layer failure that names no local layer. Any other error (the journal
	// could not be saved, say) is treated as though they failed.
	localFailed := true
	lf, isLayer := verr.(*layerFailure)
	if isLayer {
		localFailed = false
		for _, l := range lf.layers {
			if strings.HasPrefix(l, "local:") {
				localFailed = true
			}
		}
	}
	lead := fmt.Sprintf("After the containers came up, these checks failed: %s.", why)
	outcome := ""
	switch {
	case !isLayer:
		// Not known which checks failed: nothing is rolled back, and the run
		// fails so that auto-deploy alerts as well.
		outcome = "The deploy is live and has not been rolled back, because the results of the checks after it could not be recorded, so which checks failed is not known. Check the deploy log and sudo vps-deployd status, then choose between sudo vps-deploy --rollback and a fix forward."
	case !localFailed:
		// Only the local probes, which say whether the sites answer through
		// Caddy as their access rules declare, roll a deploy back. The other
		// layers (external HTTPS, the release ID, the smoke test, the
		// negative test) can fail for reasons outside the release, such as a
		// certificate still being issued, so they alert and leave it live.
		outcome = "The deploy is live and has not been rolled back, because the local probes passed and only they roll a deploy back. Check the failing layers above; an administrator can roll back by hand with sudo vps-deploy --rollback."
	}
	if outcome != "" {
		e.owed = nil
		w.Host.Notify("Deploy checks failed", lead+"\n\n"+outcome, "high", "warning")
		e.housekeeping()
		// 6 when the local probes passed: the sites answer as declared, and
		// a later layer failed. 8 when they may not have: the deploy is live
		// and not rolled back, and the one alert has gone (the shell's 8).
		code := ExitLiveChecksFailed
		if localFailed {
			code = ExitLiveNotRolledBack
		}
		return stop(code, journal.Failed, "verification failed (%s). %s", why, outcome)
	}
	// The local probes failed: the shell's first trigger, with its words
	// (vps-deploy.j2 1290-1299, and vps-deploy-probes' own alert when the
	// deploy stays live). The engine's later layers, which the shell does
	// not have, are named after the sites when they failed too.
	lead = "After compose up reported the containers healthy, these sites did not answer as their access rules declare:\n" + strings.Join(lf.localHosts, "\n")
	var others []string
	for _, l := range lf.layers {
		if !strings.HasPrefix(l, "local:") {
			others = append(others, l)
		}
	}
	if len(others) > 0 {
		lead += "\n\nThe deploy engine's later checks failed as well: " + strings.Join(others, "; ") + "."
	}
	return e.rollbackOrAlert(failure{
		trigger: "Deploy probes failed",
		lead:    lead,
		summary: fmt.Sprintf("verification failed (%s)", why),
		failed:  "failed the checks after the deploy",
		cause:   why,
		liveAlert: func(outcome string) {
			e.owed = nil
			w.Host.Notify(fmt.Sprintf("Deploy probes failed on %d site(s)", sites(lf.localHosts)),
				lead+"\n\n"+outcome+" Details are in the deploy log; a host the box cannot answer for can be listed in deploy-probes.skip (scaffold/docs/05-access-model.md).",
				"high", "warning")
		},
		liveCode:     ExitLiveNotRolledBack,
		housekeeping: true,
	})
}

// afterFailedUp is the shell's second trigger: compose up --wait did not
// bring the new release up, after its one retry (vps-deploy.j2, the
// bring_up after the hooks). The same rule as for failed probes applies.
func (e *Engine) afterFailedUp(uerr error) error {
	notUp, _ := e.W.Stack.NotUp()
	list := strings.Join(notUp, "\n")
	if list == "" {
		list = "(none listed; the deploy log has the detail)"
	}
	lead := "compose up did not report the containers healthy. These are not running:\n" + list
	var uf *upFailed
	if errors.As(uerr, &uf) && uf.lead != "" {
		lead = uf.lead
	}
	return e.rollbackOrAlert(failure{
		trigger:  "Deploy did not become healthy",
		lead:     lead,
		summary:  uerr.Error(),
		failed:   "failed its health wait",
		cause:    uerr.Error(),
		liveCode: ExitLiveNotRolledBack,
	})
}

// rollbackOrAlert decides, then rolls back or sends the one alert that says
// why not.
func (e *Engine) rollbackOrAlert(f failure) error {
	outcome, prev := e.decideRollback()
	if outcome != "" {
		if f.liveAlert != nil {
			f.liveAlert(outcome)
		} else {
			e.owed = nil
			e.W.Host.Notify(f.trigger+" and was not rolled back", f.lead+"\n\n"+outcome, "high", "warning")
		}
		if f.housekeeping {
			e.housekeeping()
		}
		return stop(f.liveCode, journal.Failed, "%s. %s", f.summary, outcome)
	}
	return e.performRollback(f, prev)
}

// decideRollback returns why the deploy may not be rolled back, or "" and
// the release to roll back to. A commit that must not go back for a data
// reason is held, so automatic deploys do not apply it again.
func (e *Engine) decideRollback() (outcome, prev string) {
	r, w, p := e.rec, e.W, e.loadPlan()
	why := ""
	if r.Action != "rollback" {
		prev, _ = w.Releases.Previous()
		if p != nil {
			why = p.RollbackBlock()
		}
		if why == "" && prev != "" {
			why = e.openedSince(prev)
		}
	}
	switch {
	case r.Action == "rollback":
		outcome = "The release is live and has not been rolled back again, because this deploy was itself a rollback."
	case !e.C.ProbeRollback:
		outcome = "The deploy is live and has not been rolled back, because automatic rollback is switched off on this server (deploy_probe_rollback: false). An administrator can roll back by hand with sudo vps-deploy --rollback, or fix forward."
	case r.NewHead == r.BaseHead:
		outcome = "The deploy is live and has not been rolled back, because this run redeployed the commit that was already live, so the cause is not a change it made."
	case prev == "":
		outcome = "The deploy is live and has not been rolled back, because there is no earlier release to roll back to."
	case why != "":
		// Going back could damage data: the deploy stays live, and the commit
		// is held so automatic deploys do not apply it again.
		outcome = "The deploy is live and has not been rolled back, because " + why + "." + e.holdSentence() + " Check the app before choosing between sudo vps-deploy --rollback and a fix forward."
	}
	if outcome == "" && w.Gates != nil {
		// The release being restored is checked as a forward deploy would
		// be: an image it would bring back that declares more than this
		// server now allows is held, and keeps the container it has. When
		// the check cannot run, nothing is rolled back.
		// The new release's checker, run against the release being restored
		// (as the shell does): the previous release's scaffold may predate
		// the check. A restore that cannot be checked, when the forward
		// deploy was, is not made.
		holds, present, err := w.Gates.Declarations(r.Release, prev)
		if err == nil && !present && r.DeclChecked {
			err = fmt.Errorf("this release's declaration check is missing")
		}
		if err != nil {
			outcome = fmt.Sprintf("The deploy is live and has not been rolled back, because the app declaration check could not run against the previous release %s (%v), so it is not known that its images are allowed.%s", short(w.Releases.Field(prev, "commit")), err, e.holdSentence())
		}
		held := map[string]bool{}
		apps := map[string]bool{}
		for _, s := range r.HeldServices {
			held[s] = true
		}
		for _, a := range r.HeldApps {
			apps[a] = true
		}
		for _, h := range holds {
			apps[h.App] = true
			for _, s := range h.Services {
				held[s] = true
			}
		}
		r.HeldServices, r.HeldApps = sortedKeys(held), sortedKeys(apps)
	}
	if outcome == "" {
		if err := w.Releases.Recheck(prev); err != nil {
			outcome = fmt.Sprintf("The deploy is live and has not been rolled back, because the previous release %s no longer verifies against the root-owned trust stores.", short(w.Releases.Field(prev, "commit")))
		}
	}
	return outcome, prev
}

// performRollback switches the link back to prev, holds the failed commit,
// brings the previous release up and sends the one alert, as the shell's
// perform_rollback does.
func (e *Engine) performRollback(f failure, prev string) error {
	r, w := e.rec, e.W
	prevHead := w.Releases.Field(prev, "commit")
	e.logf("%s; the deploy changed no hook and no data the previous release cannot read; rolling back to the previous release %s.", f.trigger, short(prevHead))
	if err := w.Releases.Switch(prev); err != nil {
		e.owed = nil
		w.Host.Notify(f.trigger+" and the rollback did not start", fmt.Sprintf("%s\n\nvps-deploy could not switch %s back to %s, so %s is still live. An administrator can try sudo vps-deploy --rollback, or fix forward.", f.lead, e.C.Link, short(prevHead), short(r.NewHead)), "high", "warning")
		return stop(ExitFailed, journal.Failed, "the switch back to %s failed; %s is still live.", short(prevHead), short(r.NewHead))
	}
	_ = e.J.Note(r, "rollback-switched", prev)
	e.crash("rollback-switched")
	holdNote := ""
	// A rollback that came up exits 7, as the shell's does, which auto-deploy
	// reads as already alerted: the alert says when the hold could not be
	// written or the restored release failed its probes too. A rollback that
	// did not come up, or could not be recorded, exits 1.
	code := ExitRolledBack
	skipped, err := e.holdNew()
	if err != nil {
		holdNote = fmt.Sprintf(" The hold could not be recorded, so auto-deploy may try %s again.", short(r.NewHead))
	}
	// The backup set goes back to the release now live, keeping the files of
	// the copies held, as the shell's perform_rollback does.
	if err := w.Releases.BackupSet(prev, r.HeldApps); err != nil {
		e.logf("the backup set of %s could not be installed: %v", short(prevHead), err)
		holdNote += fmt.Sprintf(" The backup set of %s could not be installed, so the backups may describe %s until the next deploy.", short(prevHead), short(r.NewHead))
	}
	trouble := ""
	unhold, again := "", ""
	if skipped {
		unhold = fmt.Sprintf(" Automatic deploys skip %s until a new commit reaches the branch; sudo vps-release unhold lets them deploy it again.", short(r.NewHead))
		again = fmt.Sprintf("\n\nAutomatic deploys skip %s until a new commit reaches the branch. To deploy %s again without a new commit, once the cause is fixed outside the repo, run sudo vps-release unhold.", short(r.NewHead), short(r.NewHead))
	}
	if upErr := e.restoreUp(prevHead, w.Releases.Field(prev, "scaffold")); upErr != nil {
		e.logf("the previous release %s did not come up: %v", short(prevHead), upErr)
		e.owed = nil
		w.Host.Notify(f.trigger+" and the rollback did not come up", fmt.Sprintf("%s\n\n%s changed no app deploy hook, and the previous version can read the data of every service whose image changed, so vps-deploy switched %s back to %s, but compose up did not bring that release up (the deploy log names the containers that are not running). Check the stack with sudo docker ps -a.%s", f.lead, short(r.NewHead), e.C.Link, short(prevHead), unhold+holdNote), "high", "warning")
		// Exit 1, as the shell's; the record stays current, so the next run
		// reconciles it before it deploys.
		return stop(ExitFailed, journal.NeedsAttention, "the rollback to %s did not come up.", short(prevHead))
	}
	if err := w.Releases.RecordDeployed(prevHead); err != nil {
		trouble += fmt.Sprintf(" The rollback could not be recorded as the last deployed commit: %v.", err)
		code = ExitFailed
	}
	if err := e.J.ClearConverge(); err != nil {
		e.logf("cannot clear the bring-up marker: %v", err)
	}
	result := fmt.Sprintf("The previous release %s is live again and its probes passed.", short(prevHead))
	if hosts, err := w.Prober.LocalProbes(e.C.Link); err != nil || len(hosts) > 0 {
		result = fmt.Sprintf("The previous release %s is live again, but its probes failed as well, so the cause is probably outside the two commits (Caddy, DNS or the host); the deploy log has each answer.", short(prevHead))
	}
	e.owed = nil
	w.Host.Notify(f.trigger+": rolled back to "+short(prevHead), fmt.Sprintf("%s\n\n%s changed no app deploy hook, and the previous version can read the data of every service whose image changed, so vps-deploy switched %s back to %s and brought it up again. %s%s%s", f.lead, short(r.NewHead), e.C.Link, short(prevHead), result, again, holdNote+trouble), "high", "warning")
	r.NewScaffold = w.Releases.Field(prev, "scaffold")
	if f.housekeeping {
		e.housekeeping()
	}
	return stop(code, journal.RolledBack, "the new release %s %s (%s), so vps-deploy rolled it back and the previous release %s is live again.", short(r.NewHead), f.failed, f.cause, short(prevHead))
}

// restoreUp brings the restored release up as the shell's bring_up does on
// a rollback (vps-deploy.j2 948-1018, called at 1149): the pre-deploy check
// with the restored commit, then the services on a network whose definition
// differs from the live one (the failed deploy may have changed it, and a
// container compose only reconnects loses its alias: the 2026-11-04 fault),
// then the stack, then the services whose mounted files differ between the
// two releases. A service a gate held back still runs the container it had
// before this deploy, which is the previous release's: every up leaves it
// alone and passes --no-deps, as the forward deploy did.
func (e *Engine) restoreUp(prevHead, prevScaffold string) error {
	r, w := e.rec, e.W
	mounted, onNets := e.restoreChanges(r.NewHead, prevHead, r.NewScaffold, prevScaffold)
	mounted, onNets = e.withoutHeld(mounted), e.withoutHeld(onNets)
	if w.Gates != nil {
		a := PrecheckArgs{Commit: prevHead, Force: mounted, NetworkChanged: onNets, Skip: append([]string(nil), r.HeldServices...)}
		pre, present, err := w.Gates.Precheck(e.C.Link, a)
		if err != nil {
			return fmt.Errorf("the pre-deploy checks could not read the compose configuration: %v", err)
		}
		if !present {
			e.logf("this host has no pre-deploy check helper; bringing the previous release up without it.")
		}
		if len(pre) > 0 {
			e.logf("the pre-deploy checks of the previous release hold back: %s", strings.Join(pre, " "))
			held, apps := map[string]bool{}, map[string]bool{}
			for _, s := range r.HeldServices {
				held[s] = true
			}
			for _, s := range r.HeldApps {
				apps[s] = true
			}
			for _, s := range pre {
				held[s], apps[s] = true, true
			}
			r.HeldServices, r.HeldApps = sortedKeys(held), sortedKeys(apps)
			mounted, onNets = e.withoutHeld(mounted), e.withoutHeld(onNets)
		}
	}
	held := len(r.HeldServices) > 0
	back := UpOptions{}
	if held {
		back = UpOptions{Services: e.notHeld(e.C.Link), NoDeps: true}
		mounted, onNets = e.withoutHeld(mounted), e.withoutHeld(onNets)
	}
	if len(onNets) > 0 {
		e.logf("recreating services on networks whose definition changed: %s", strings.Join(onNets, " "))
		if err := e.up(UpOptions{Services: onNets, ForceRecreate: true, NoDeps: held}); err != nil {
			return err
		}
	}
	if !held || len(back.Services) > 0 {
		if err := e.up(back); err != nil {
			return err
		}
	}
	if len(mounted) > 0 {
		e.logf("recreating services whose mounted files changed: %s", strings.Join(mounted, " "))
		if err := e.up(UpOptions{Services: mounted, ForceRecreate: true, NoDeps: held}); err != nil {
			return err
		}
	}
	return nil
}

// restoreChanges compares the live release (the one restored) with the
// release it replaces: the services that bind-mount a path the two commits
// differ in, and the services on a network whose definition differs from the
// network Docker has now.
func (e *Engine) restoreChanges(from, to, fromScaffold, toScaffold string) (mounted, onNets []string) {
	b, err := e.W.Stack.Config(e.C.Link)
	if err != nil {
		return nil, nil
	}
	dir, _ := e.W.Releases.LiveDir()
	proj, err := plan.Parse(b, dir+"\x00"+e.C.Link)
	if err != nil {
		return nil, nil
	}
	paths, _ := e.W.Releases.ChangedPaths(from, to)
	// A container that the forward deploy did not reach still has the files of
	// one of the commits that deploy was compared with.
	if e.rec.BaseHead != from && shaRe.MatchString(e.rec.BaseHead) {
		p, _ := e.W.Releases.ChangedPaths(e.rec.BaseHead, to)
		paths = append(paths, p...)
	}
	paths = append(paths, e.pathsSinceOtherBases(to)...)
	nets, err := e.W.Stack.ChangedNetworks(e.C.Link)
	if err != nil {
		e.logf("the networks could not be compared with the live ones (%v); none is recreated for that reason.", err)
	}
	p := plan.Build(proj, proj, plan.Inputs{From: from, To: to, FromScaffold: fromScaffold, ToScaffold: toScaffold, ChangedPaths: paths, ChangedNetworks: nets, StaleMounts: e.staleMounts(dir)})
	for _, c := range p.Services {
		if len(c.MountedFiles) > 0 {
			mounted = append(mounted, c.Name)
		}
		if c.OnChangedNetwork {
			onNets = append(onNets, c.Name)
		}
	}
	return withWaiting(proj, mounted), withWaiting(proj, onNets)
}

// ---- commit --------------------------------------------------------------

func (e *Engine) housekeeping() {
	r, w := e.rec, e.W
	e.ExpireSnapshots()
	// Superseded images are pruned only after the checks, so a rollback
	// above still found the previous release's images on the host.
	if err := w.Stack.PruneImages(); err != nil {
		e.logf("the image prune failed (disk, not availability): %v", err)
	}
	if err := w.Releases.Prune(); err != nil {
		e.logf("the release prune failed: %v", err)
	}
	if r.Action == "rollback" && r.State != journal.Failed {
		w.Host.Notify("Rolled back to "+short(r.NewHead), fmt.Sprintf("vps-deploy --rollback switched %s from %s to %s and redeployed it. Auto-deploy skips %s until a new commit reaches the branch.", e.C.Link, short(r.OldHead), short(r.NewHead), short(r.OldHead)), "high", "warning")
	}
	if r.OldScaffold != r.NewScaffold {
		if title, body := w.Host.HostPlayNotice(r.OldScaffold, r.NewScaffold); title != "" {
			w.Host.Notify(title, body, "default", "package")
		}
	}
}

// ---- helpers -------------------------------------------------------------

// sites counts the sites in the probes' findings. A finding begins with its
// host, and one site can have two.
func sites(findings []string) int {
	hosts := map[string]bool{}
	for _, f := range findings {
		host, _, _ := strings.Cut(f, " (")
		hosts[host] = true
	}
	return len(hosts)
}

// releaseStop ends a run whose vps-release call failed before anything
// changed. A vps-release that waited 30 minutes for another release run and
// gave up exits 75, and so does the run, as the shell's does under set -e:
// auto-deploy reads 75 as a wait, not a failure, and tries again next tick. A
// repository that could not be read (69) is passed on in the same way.
func releaseStop(err error, format string, a ...any) error {
	var x interface{ ExitCode() int }
	if errors.As(err, &x) && x.ExitCode() == ExitLockTimeout {
		return stop(ExitLockTimeout, journal.Failed, "vps-release is busy with another run and gave up waiting for it. Nothing has changed; the next run tries again.")
	}
	if errors.As(err, &x) && x.ExitCode() == ExitNoContact {
		return stop(ExitNoContact, journal.Failed, format, a...)
	}
	// vps-release exits 3 for a change that widens the server and has no
	// administrator's signature (the two-signature rule, spec A7.1). It has
	// already sent the one alert, so the engine sends none and, like the
	// held commit, leaves the running release alone.
	if errors.As(err, &x) && x.ExitCode() == ExitHeld {
		return stop(ExitHeld, journal.Skipped, "vps-release holds this change until an administrator approves it. Nothing has changed.")
	}
	return stop(ExitFailed, journal.Failed, format, a...)
}

func short(s string) string {
	if len(s) > 7 {
		return s[:7]
	}
	if s == "" {
		return "none"
	}
	return s
}

func sameMap(a, b map[string]string) bool {
	if len(a) != len(b) {
		return false
	}
	for k, v := range a {
		if b[k] != v {
			return false
		}
	}
	return true
}

func sortedKeys(m map[string]bool) []string {
	var out []string
	for k := range m {
		out = append(out, k)
	}
	sort.Strings(out)
	return out
}
