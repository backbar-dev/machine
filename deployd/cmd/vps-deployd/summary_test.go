//go:build linux

package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/journal"
)

func TestStatusSummaryReadsLatestWithoutChangingJournal(t *testing.T) {
	dir := t.TempDir()
	if err := os.Chmod(dir, 0o750); err != nil {
		t.Fatal(err)
	}

	latest := journal.Record{
		ID: "20261220T120000Z-00000001", Seq: 2, Schema: journal.SchemaVersion,
		Updated: time.Date(2026, 12, 20, 12, 0, 0, 0, time.UTC),
		Action:  "auto", State: journal.Committed, ExitCode: engine.ExitAppHeld, NewHead: strings.Repeat("b", 40),
		HeldServices: []string{"records", "records--db"}, HeldApps: []string{"records"},
		PrecheckHeld: []string{"records"}, Outcome: "private outcome",
		Plan: json.RawMessage(`{"reason":"private plan"}`),
	}
	// A backward clock step puts the latest record first by filename.
	older := journal.Record{
		ID: "20261221T120000Z-00000002", Seq: 1, Schema: journal.SchemaVersion,
		Action: "deploy", State: journal.Failed, ExitCode: 1,
	}
	files := map[string][]byte{"current": []byte(latest.ID + "\n")}
	for _, record := range []journal.Record{latest, older} {
		data, err := json.Marshal(record)
		if err != nil {
			t.Fatal(err)
		}
		files[record.ID+".json"] = data
	}
	for name, data := range files {
		path := filepath.Join(dir, name)
		if err := os.WriteFile(path, data, 0o600); err != nil {
			t.Fatal(err)
		}
		if err := os.Chmod(path, 0o640); err != nil {
			t.Fatal(err)
		}
	}

	var out, stderr bytes.Buffer
	if code := statusSummary(dir, &out, &stderr); code != engine.ExitOK || stderr.Len() != 0 {
		t.Fatalf("status summary exit %d, stderr %q", code, stderr.String())
	}
	want := `{"schema":1,"updated":"2026-12-20T12:00:00Z","action":"auto","state":"committed","new_head":"` +
		latest.NewHead + `","exit_code":4,"held_services":["records","records--db"],"held_apps":["records"],"precheck_held":["records"]}` + "\n"
	if got := out.String(); got != want {
		t.Fatalf("summary = %s, want %s", got, want)
	}
	info, err := os.Stat(dir)
	if err != nil || info.Mode().Perm() != 0o750 {
		t.Fatalf("journal directory changed: %v, %v", info, err)
	}
	entries, err := os.ReadDir(dir)
	if err != nil || len(entries) != len(files) {
		t.Fatalf("journal entries changed: %v, %v", entries, err)
	}
	for name, want := range files {
		path := filepath.Join(dir, name)
		got, err := os.ReadFile(path)
		if err != nil || !bytes.Equal(got, want) {
			t.Fatalf("%s changed: %q, %v", name, got, err)
		}
		info, err := os.Stat(path)
		if err != nil || info.Mode().Perm() != 0o640 {
			t.Fatalf("%s mode changed: %v, %v", name, info, err)
		}
	}
}

// A record of a data update has a later version than the summary's.
func TestSummaryOfADataUpdateKeepsItsOwnVersion(t *testing.T) {
	for _, c := range []struct {
		state journal.State
		exit  int
		held  []string
		want  string
	}{
		{journal.Committed, engine.ExitOK, nil, `"state":"committed","new_head":"HEAD","exit_code":0}`},
		{journal.Failed, engine.ExitAttention, []string{"records"}, `"state":"failed","new_head":"HEAD","exit_code":5,"held_services":["records"]}`},
	} {
		dir := t.TempDir()
		at := time.Date(2026, 12, 24, 9, 0, 0, 0, time.UTC)
		store := &journal.Store{Dir: dir, Now: func() time.Time { return at }}
		r := &journal.Record{Schema: journal.SchemaVersion, ID: "20261224T090000Z-00000001", Action: "auto", NewHead: strings.Repeat("b", 40)}
		r.AddSafe(&journal.Safe{Service: "records"})
		r.State, r.ExitCode, r.HeldServices = c.state, c.exit, c.held
		if err := store.Save(r); err != nil {
			t.Fatal(err)
		}
		if r.Schema != journal.SchemaSafe {
			t.Fatalf("the record has version %d", r.Schema)
		}
		var out, stderr bytes.Buffer
		code := statusSummary(dir, &out, &stderr)
		want := `{"schema":1,"updated":"2026-12-24T09:00:00Z","action":"auto",` + strings.Replace(c.want, "HEAD", r.NewHead, 1) + "\n"
		if code != engine.ExitOK || out.String() != want || stderr.Len() != 0 {
			t.Errorf("%s: exit %d, summary = %s, want %s, stderr %q", c.state, code, out.String(), want, stderr.String())
		}
	}
}

func TestStatusSummaryEmptyJournal(t *testing.T) {
	dir := t.TempDir()
	absent := filepath.Join(dir, "absent")
	for _, path := range []string{dir, absent} {
		var out, stderr bytes.Buffer
		if code := statusSummary(path, &out, &stderr); code != engine.ExitOK || out.String() != "{}\n" || stderr.Len() != 0 {
			t.Fatalf("status summary exit %d, stdout %q, stderr %q", code, out.String(), stderr.String())
		}
	}
	if _, err := os.Stat(absent); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("missing journal directory changed: %v", err)
	}
}

func TestSummaryDoesNotReportAnUnknownExitAsSuccess(t *testing.T) {
	dir := t.TempDir()
	store := &journal.Store{Dir: dir, Now: time.Now}
	r := &journal.Record{Schema: journal.SchemaVersion, ID: "20261220T120000Z-00000001", Action: "auto"}
	for _, state := range []journal.State{journal.Verify, journal.Interrupted, journal.NeedsAttention} {
		r.State = state
		if err := store.Save(r); err != nil {
			t.Fatal(err)
		}
		var out bytes.Buffer
		if statusSummary(dir, &out, &out) != 0 || !strings.Contains(out.String(), string(state)) || strings.Contains(out.String(), "exit_code") {
			t.Fatalf("%s: %s", state, out.String())
		}
	}
}

func TestSummaryDoesNotFallBackToPreviousSuccess(t *testing.T) {
	dir := t.TempDir()
	store := &journal.Store{Dir: dir, Now: time.Now}
	if err := store.Save(&journal.Record{Schema: journal.SchemaVersion, ID: "20261220T120000Z-00000001", State: journal.Committed}); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "20261221T120000Z-00000002.json"), []byte("{"), 0o600); err != nil {
		t.Fatal(err)
	}
	var out, stderr bytes.Buffer
	if statusSummary(dir, &out, &stderr) != engine.ExitFailed || out.Len() != 0 {
		t.Fatalf("expected no summary, got %s", out.String())
	}
}
