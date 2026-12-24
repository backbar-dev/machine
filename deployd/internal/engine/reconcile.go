package engine

import (
	"errors"
	"fmt"
	"io/fs"
	"strings"

	"github.com/backbar-dev/machine/deployd/internal/journal"
)

// Reconcile reads an unfinished record against the host and brings the host
// to a safe state before a new run. It repairs routing (Caddy never left on
// a candidate when the service container can serve), removes candidates, and
// replays the idempotent bookkeeping that follows a switch (the hold). It
// never moves the /opt/deploy link and never touches data: the run that
// follows converges the containers to whatever the link points at.
//
// A candidate is only a container this engine started: compose's one-off
// container of project deploy, named <service>-candidate, carrying the
// deploy ID of a run in the journal (system.Stack.Candidates checks the rest,
// including that the label is not baked into the image). Caddy is moved to a
// candidate by its IP, recorded in the journal, so an upstream whose name
// merely ends in -candidate is an ordinary app and is left alone.
//
// It returns ExitOK when the host is safe, and ExitAttention when it is not
// and a person must look; the record then stays current, and the next run
// tries again.
func (e *Engine) Reconcile() int {
	rec, err := e.J.Current()
	if err != nil {
		e.logf("cannot read the deploy journal: %v. Nothing has changed; a person must look at /var/lib/vps-deploy/journal.", err)
		return ExitAttention
	}
	if rec != nil && (!journal.KnownSchema(rec.Schema) || !rec.State.Known()) {
		e.logf("the unfinished record %s has schema %d and state %q, which this engine does not know (perhaps a newer engine wrote it). Nothing has changed; a person must look at /var/lib/vps-deploy/journal.", rec.ID, rec.Schema, rec.State)
		return ExitAttention
	}
	var found []string
	if rec != nil {
		e.rec = rec
		e.plan = nil
		e.logf("deploy %s did not finish: it stopped at %s. Reconciling before anything else.", rec.ID, stoppedAt(rec))
	}
	live, _ := e.W.Releases.LiveDir()
	if rec != nil {
		switch {
		case rec.Release == "" || !rec.Switched && live != rec.Release:
			found = append(found, fmt.Sprintf("the live release is still %s", liveName(live)))
		case live == rec.Release:
			found = append(found, fmt.Sprintf("%s points at the new release %s", e.C.Link, short(rec.NewHead)))
		default:
			found = append(found, fmt.Sprintf("%s points at %s", e.C.Link, liveName(live)))
		}
	}
	replaced := rec != nil && e.dataReplaced(rec)
	err = e.reconcileSafe(rec, &found)
	e.tellDown("This was found while an interrupted deploy was put in order.")
	if err != nil {
		return e.attention(rec, found, err.Error())
	}
	dials, err := e.W.Router.Dials()
	if err != nil {
		// Without Caddy's configuration nothing can be said about where
		// traffic goes. That matters only if a relay may have moved it: from
		// the moment a candidate was ready, until it was removed.
		moved := false
		if rec != nil {
			for _, x := range rec.Relays {
				if x.CandidateReady && !x.CandidateGone {
					moved = true
				}
			}
		}
		if moved {
			return e.attention(rec, found, "Caddy's configuration could not be read ("+err.Error()+"), and the interrupted deploy may have moved traffic to a candidate")
		}
		e.logf("Caddy's configuration could not be read (%v); no relay had moved traffic, so the deploy goes on.", err)
		dials = nil
	}
	cands, err := e.W.Stack.Candidates()
	if err != nil {
		return e.attention(rec, found, "the candidate containers could not be listed: "+err.Error())
	}
	// The candidates this engine made, and where each one answers.
	type cand struct{ name, svc, ip string }
	var mine []cand
	addrs := map[string]cand{} // ip -> candidate
	for _, c := range cands {
		if !e.ownDeploy(rec, c.DeployID) {
			e.logf("%s carries the candidate label but no deploy in the journal started it; it is left alone.", c.Name)
			continue
		}
		x := cand{name: c.Name, svc: c.CandidateOf}
		if ip, err := e.W.Stack.CandidateIP(c.Name); err == nil && ip != "" {
			x.ip = ip
			addrs[ip] = x
		}
		mine = append(mine, x)
	}
	if rec != nil {
		for _, svc := range rec.RelayNames() {
			r := rec.Relays[svc]
			if r.CandidateIP != "" && !r.CandidateGone {
				if _, ok := addrs[r.CandidateIP]; !ok {
					addrs[r.CandidateIP] = cand{name: r.Candidate, svc: svc, ip: r.CandidateIP}
				}
			}
		}
	}
	var blocked []string
	for _, ip := range sortedKeysC(addrs) {
		c := addrs[ip]
		routed, port := false, ""
		for _, d := range dials {
			h, p, _ := strings.Cut(d, ":")
			if h == ip {
				routed, port = true, p
			}
		}
		if !routed {
			continue
		}
		svc := c.svc
		ctr, ok, _ := e.W.Stack.ServiceContainer(svc)
		ready := ok && ctr.Running && e.W.Prober.Ready(svc, port, e.readinessFor(rec, svc)).Status == 200
		if !ready {
			// The candidate holds the traffic, so the service container can
			// be brought up again without anyone noticing: that is the
			// relay's second half, finished here.
			e.logf("Caddy sends %s to its candidate (%s) and the service container is not ready; bringing the service up again from %s.", svc, ip, e.C.Link)
			if err := e.W.Stack.Up(e.C.Link, UpOptions{Services: []string{svc}, NoDeps: true, ForceRecreate: true}); err == nil {
				if _, err := e.waitReadyAs("", svc, port, e.readinessFor(rec, svc)); err == nil {
					ready = true
				}
			}
		}
		if !ready {
			blocked = append(blocked, fmt.Sprintf("Caddy sends %s to its candidate %s, and the service container is not ready to take it back", svc, c.name))
			continue
		}
		if err := e.retarget(ip, svc); err != nil {
			blocked = append(blocked, fmt.Sprintf("Caddy refused the move of %s back from its candidate: %v", svc, err))
			continue
		}
		found = append(found, fmt.Sprintf("Caddy was sending %s to its candidate %s; the service container is ready, so Caddy sends it there again", svc, c.name))
	}
	if len(blocked) > 0 {
		return e.attention(rec, found, strings.Join(blocked, "; "))
	}
	for _, c := range mine {
		if err := e.W.Stack.Remove(c.name, e.C.StopTimeout); err != nil {
			return e.attention(rec, found, fmt.Sprintf("%s could not be removed: %v", c.name, err))
		}
		found = append(found, fmt.Sprintf("%s was removed", c.name))
		if rec != nil {
			if x, ok := rec.Relays[c.svc]; ok {
				x.CandidateGone, x.ToCandidate = true, false
			}
		}
	}
	if rec == nil {
		if len(found) > 0 {
			e.logf("tidied without an unfinished record: %s.", strings.Join(found, "; "))
		}
		return ExitOK
	}
	// The bookkeeping that follows a switch is idempotent: replay it. An
	// automatic rollback that switched back holds the commit it left; a
	// --rollback holds the one it rolled back from. A run that was bringing the
	// live release up again keeps the hold it found (holdNew).
	if rolledBack(rec) && !rec.Converge && shaRe.MatchString(rec.NewHead) {
		if err := e.W.Releases.Hold(rec.NewHead); err == nil {
			found = append(found, fmt.Sprintf("the hold on %s was recorded", short(rec.NewHead)))
		}
	}
	if rec.Release != "" && live == rec.Release {
		// The link is the truth: a run killed between the switch and saving
		// it has switched too. The run that follows finishes this one, so it
		// plans against the release this one started from.
		if rec.State != journal.Commit {
			e.resume = rec
		}
		if rec.Action == "rollback" && shaRe.MatchString(rec.OldHead) {
			if err := e.W.Releases.Hold(rec.OldHead); err == nil && !rec.HoldDone {
				found = append(found, fmt.Sprintf("the hold on %s was recorded", short(rec.OldHead)))
			}
		}
	}
	summary := strings.Join(found, "; ")
	at := stoppedAt(rec)
	// Anything past the start of activation may have left the host between
	// two releases. The marker outlives this run, so a run that fails before
	// it brings the stack up cannot make the interruption forgotten. It is
	// written first: once the record is closed, nothing else remembers this.
	// Without a live release there is nothing to bring up.
	bringUp := live != "" && (at.Index() >= journal.Activate.Index() || rec.Switched || rolledBack(rec))
	if bringUp {
		if err := e.J.MarkConverge(rec.ID); err != nil {
			e.logf("cannot record that the stack must be brought up again: %v", err)
			return ExitAttention
		}
	}
	rec.Outcome = "interrupted at " + string(at) + ": " + summary
	if err := e.J.Transition(rec, journal.Interrupted, summary); err != nil {
		e.logf("cannot close the unfinished record: %v", err)
		return ExitAttention
	}
	if rec.Action == "restore" {
		e.logf("reconciled %s: %s.", rec.ID, summary)
		apps := strings.Join(rec.SafeNames(), ", ")
		if apps == "" {
			e.rec = nil
			return ExitOK // it had not touched an app
		}
		x := rec.Safe[rec.SafeNames()[0]] // a restore has one app
		now := "To see the copies that can be restored, run: sudo vps-app-restore " + apps
		if !replaced {
			now = apps + " has its data from before the restore. " + now
		}
		if x.Phase == journal.Opening || x.Phase == journal.Opened {
			now = fmt.Sprintf("%s has the older data, from the copy %s, and may have saved something since. To go back to the data from before the restore, run: sudo vps-app-restore %s %s", apps, (&point{id: x.Point}).short(), apps, x.Snapshot)
		}
		e.W.Host.Notify("Restore interrupted: "+apps, fmt.Sprintf("The restore of %s stopped without finishing. %s", apps, now),
			"default", "warning")
		e.rec = nil
		return ExitOK
	}
	e.logf("reconciled %s: %s. The deploy that follows brings the containers to the release %s points at.", rec.ID, summary, e.C.Link)
	next := "It then deploys as usual."
	if held, _ := e.W.Releases.Held(); held != "" {
		next = fmt.Sprintf("Automatic deploys skip %s.", short(held))
		if bringUp && liveName(live) == short(held) {
			next = fmt.Sprintf("Automatic deploys skip %s, which is the live release. If it is still the newest commit on the branch, the next automatic run starts its containers again.", short(held))
		} else if bringUp {
			next += fmt.Sprintf(" If %s is still the newest commit on the branch, the next automatic run starts the containers of %s, the live release, again.", short(held), liveName(live))
		}
	}
	e.W.Host.Notify("Deploy interrupted and reconciled",
		fmt.Sprintf("Deploy %s stopped at %s without finishing. The next run found that %s. %s", rec.ID, at, summary, next),
		"default", "warning")
	e.rec = nil
	return ExitOK
}

// dataReplaced reports whether restore.sh has put other data in place of what
// an unfinished run had to put back. It then says so in the record, and moves
// the engine's snapshot away (--replace-unfinished-update).
func (e *Engine) dataReplaced(rec *journal.Record) bool {
	for _, x := range rec.Safe {
		if x.Phase == journal.Restored {
			if _, err := e.Snapshots.Load(x.Snapshot); errors.Is(err, fs.ErrNotExist) {
				return true
			}
		}
	}
	return false
}

// stoppedAt is the last step that a run reached. A run that needed a person's
// attention had reached one before that.
func stoppedAt(rec *journal.Record) journal.State {
	for i := len(rec.History) - 1; i >= 0 && rec.State.Index() < 0; i-- {
		if s := journal.State(rec.History[i].Name); s.Index() >= 0 {
			return s
		}
	}
	return rec.State
}

// rolledBack reports whether an automatic rollback had switched the link back.
func rolledBack(rec *journal.Record) bool {
	for _, h := range rec.History {
		if h.Name == "rollback-switched" {
			return true
		}
	}
	return false
}

// ownDeploy reports whether a deploy ID is the unfinished run's or names a
// record in the journal.
func (e *Engine) ownDeploy(rec *journal.Record, id string) bool {
	if id == "" {
		return false
	}
	if rec != nil && rec.ID == id {
		return true
	}
	_, err := e.J.Load(id)
	return err == nil
}

func (e *Engine) attention(rec *journal.Record, found []string, why string) int {
	msg := fmt.Sprintf("A deploy cannot start, because %s. Nothing else has changed.", why)
	if len(found) > 0 {
		msg += " Found: " + strings.Join(found, "; ") + "."
	}
	e.logf("%s", msg)
	if rec != nil {
		rec.Outcome = msg
		if rec.State != journal.NeedsAttention {
			_ = e.J.Transition(rec, journal.NeedsAttention, msg)
		} else {
			_ = e.J.Save(rec)
		}
	}
	e.tell("Deploy needs attention", msg)
	return ExitAttention
}

func (e *Engine) readinessFor(rec *journal.Record, svc string) string {
	if rec != nil {
		return e.readiness(svc)
	}
	return "/readyz"
}

func liveName(dir string) string {
	if dir == "" {
		return "not a release"
	}
	i := strings.LastIndex(dir, "/")
	return short(dir[i+1:])
}

func sortedKeysC[V any](m map[string]V) []string {
	b := map[string]bool{}
	for k := range m {
		b[k] = true
	}
	return sortedKeys(b)
}
