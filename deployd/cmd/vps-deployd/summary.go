//go:build linux

package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"time"

	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/journal"
)

// summarySchema is the version of the summary's own fields. It changes only
// when they do, whatever the version of the journal record they come from.
const summarySchema = 1

type journalSummary struct {
	Schema       int           `json:"schema"`
	Updated      time.Time     `json:"updated"`
	Action       string        `json:"action"`
	State        journal.State `json:"state"`
	NewHead      string        `json:"new_head,omitempty"`
	ExitCode     *int          `json:"exit_code,omitempty"`
	HeldServices []string      `json:"held_services,omitempty"`
	HeldApps     []string      `json:"held_apps,omitempty"`
	PrecheckHeld []string      `json:"precheck_held,omitempty"`
}

func statusSummary(dir string, out, errOut io.Writer) int {
	r, err := (&journal.Store{Dir: dir}).LatestForSummary()
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		fmt.Fprintln(errOut, "vps-deployd: cannot read the journal summary")
		return engine.ExitFailed
	}
	enc := json.NewEncoder(out)
	if r == nil {
		err = enc.Encode(struct{}{})
	} else {
		summary := journalSummary{
			Schema: summarySchema, Updated: r.Updated, Action: r.Action, State: r.State,
			NewHead: r.NewHead, HeldServices: r.HeldServices,
			HeldApps: r.HeldApps, PrecheckHeld: r.PrecheckHeld,
		}
		// Reconciliation can mark an interrupted run or request attention
		// without recording an exit. The default zero would imply success.
		switch r.State {
		case journal.Committed, journal.Skipped:
			summary.ExitCode = &r.ExitCode
		case journal.Failed, journal.RolledBack, journal.NeedsAttention:
			if r.ExitCode != 0 {
				summary.ExitCode = &r.ExitCode
			}
		}
		err = enc.Encode(summary)
	}
	if err != nil {
		fmt.Fprintln(errOut, "vps-deployd: cannot write the journal summary")
		return engine.ExitFailed
	}
	return engine.ExitOK
}
