// Package journal keeps the durable record of each deploy: one JSON file per
// run under a root-owned directory, rewritten and fsync'd at every
// transition, so that a run killed at any point leaves a record saying how far
// it got. A pointer file names the run that has not finished; the next run
// reads it first and reconciles before doing anything else.
//
// The record holds no secret values. Environment settings appear in the plan
// by name only, and no hash of a value is kept, because a hash of a short
// secret can be guessed.
package journal

import (
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
	"time"
)

// State is a step of the deploy state machine.
type State string

// The working states, in order, and the terminal ones.
const (
	Plan     State = "plan"
	Prepare  State = "prepare"
	Validate State = "validate"
	Activate State = "activate"
	Verify   State = "verify"
	Commit   State = "commit"

	// Committed: the release is live and every configured check passed.
	Committed State = "committed"
	// Failed: the run stopped; Outcome says what is live.
	Failed State = "failed"
	// RolledBack: verification failed and the previous release is live again.
	RolledBack State = "rolled-back"
	// Skipped: nothing to do (a held commit).
	Skipped State = "skipped"
	// Interrupted: the run was killed; a later run reconciled it.
	Interrupted State = "interrupted"
	// NeedsAttention: reconcile could not reach a safe state by itself.
	NeedsAttention State = "needs-attention"
)

// SchemaVersion is the record format this engine writes for an ordinary
// deploy.
const SchemaVersion = 1

// SchemaSafe is the format of a record with a data update in it (Safe). An
// engine from before them stops at such a record and asks for a person,
// rather than bring the old version up on data it did not know had changed.
const SchemaSafe = 2

// SchemaRestore is the format of a record of a restore. An engine from before
// restores does not know the phase Placing, and would start an app on data that
// is only partly in place.
const SchemaRestore = 3

// KnownSchema reports whether this engine understands a record's format.
func KnownSchema(n int) bool { return n >= SchemaVersion && n <= SchemaRestore }

// Known reports whether s is a state this engine knows.
func (s State) Known() bool {
	return s.Index() >= 0 || s.Terminal() || s == NeedsAttention
}

// Terminal reports whether no further transition follows s.
func (s State) Terminal() bool {
	switch s {
	case Committed, Failed, RolledBack, Skipped, Interrupted:
		return true
	}
	return false
}

// order is the forward order of the working states.
var order = []State{Plan, Prepare, Validate, Activate, Verify, Commit}

// Index returns the position of a working state, or -1.
func (s State) Index() int {
	for i, o := range order {
		if o == s {
			return i
		}
	}
	return -1
}

// Step is one entry in a record's history.
type Step struct {
	At   time.Time `json:"at"`
	Name string    `json:"name"`
	Note string    `json:"note,omitempty"`
}

// Relay is the progress of one blue/green service through its relay
// (docs/deploy-engine.md, "Blue/green"). Each flag is set once the step has happened, so
// reconcile knows what is running and where Caddy may be sending traffic.
type Relay struct {
	Service   string `json:"service"`
	Candidate string `json:"candidate"`
	Port      string `json:"port,omitempty"`
	// CandidateIP is the address Caddy is sent to: the candidate's own IP on
	// the network it shares with Caddy, never a name another container could
	// answer to.
	CandidateIP    string `json:"candidate_ip,omitempty"`
	CandidateUp    bool   `json:"candidate_up,omitempty"`
	CandidateReady bool   `json:"candidate_ready,omitempty"`
	ToCandidate    bool   `json:"to_candidate,omitempty"`
	Verified       bool   `json:"verified,omitempty"`
	OldDrained     bool   `json:"old_drained,omitempty"`
	Recreated      bool   `json:"recreated,omitempty"`
	BackToService  bool   `json:"back_to_service,omitempty"`
	CandidateGone  bool   `json:"candidate_gone,omitempty"`
	Abandoned      bool   `json:"abandoned,omitempty"`
	OldRelease     string `json:"old_release_id,omitempty"`
	NewRelease     string `json:"new_release_id,omitempty"`
	StopFirst      string `json:"stop_first,omitempty"`
}

// Phase is how far an update that changes an app's data has got. Each is
// saved before the step it names begins.
type Phase string

const (
	// Rehearsing: the old version serves, and the new one runs on a copy.
	Rehearsing Phase = "rehearsing"
	Rehearsed  Phase = "rehearsed"
	// Closing to Snapshotting: the live data has not been touched.
	Closing      Phase = "closing"
	Stopping     Phase = "stopping"
	Snapshotting Phase = "snapshotting"
	// Placing: a restore is putting the older data in place. A failure restores
	// the snapshot.
	Placing Phase = "placing"
	// Checking: the new version may have changed the live data. A failure
	// restores the snapshot.
	Checking Phase = "checking"
	Checked  Phase = "checked"
	// Opening is the point of no return: from here people may save, so the
	// engine never puts the old data back.
	Opening Phase = "opening"
	Opened  Phase = "opened"
	// Restoring to Returned: the way back, before Opening only.
	Restoring Phase = "restoring"
	Restored  Phase = "restored"
	Returned  Phase = "returned"
)

// Safe is the progress of one service through an update that changes its
// data (docs/deploy-engine.md, "Updates that change an app's data").
type Safe struct {
	Service string `json:"service"`
	Phase   Phase  `json:"phase"`
	// Container is the old version's, which stays until the new one opens.
	Container string `json:"container"`
	// Restart is its restart policy, which is taken away while it is stopped
	// so that a reboot cannot start it on data that is being changed.
	Restart string `json:"restart,omitempty"`
	// StartOld: the old version was serving this data, so going back starts
	// it. It is false when an earlier update had already opened.
	StartOld bool `json:"start_old,omitempty"`
	// Serving: only a snapshot is taken, and the page was never closed.
	Serving    bool     `json:"serving,omitempty"`
	OldImage   string   `json:"old_image,omitempty"`
	OldImageID string   `json:"old_image_id,omitempty"`
	OldData    string   `json:"old_data,omitempty"`
	NewImage   string   `json:"new_image,omitempty"`
	NewImageID string   `json:"new_image_id,omitempty"`
	NewData    string   `json:"new_data,omitempty"`
	Port       string   `json:"port,omitempty"`
	Volumes    []Volume `json:"volumes,omitempty"`
	Snapshot   string   `json:"snapshot,omitempty"`
	// Without names data that Snapshot does not hold (snapshot.Meta).
	Without []string `json:"without,omitempty"`
	// Vendor: the image states no fingerprint, so its own health check, or
	// the path in Asks on AsksPort, says whether it is ready.
	Vendor   bool   `json:"vendor,omitempty"`
	Asks     string `json:"asks,omitempty"`
	AsksPort string `json:"asks_port,omitempty"`
	// Retries and StartsWithin (seconds) are how long the app's own health
	// check allows it to get ready, on the copy.
	Retries      int   `json:"retries,omitempty"`
	StartsWithin int64 `json:"starts_within,omitempty"`
	// NotRehearsed says why the new version was not tried on a copy first.
	NotRehearsed string `json:"not_rehearsed,omitempty"`
	// Point is the snapshot or the backup that a restore puts in place.
	Point string `json:"point,omitempty"`
	// Replaced: restore.sh has put other data in place of what this run had to
	// put back (--replace-unfinished-update).
	Replaced bool `json:"replaced,omitempty"`
}

// Volume is a named volume and its folder on the host.
type Volume struct {
	Name string `json:"name"`
	Path string `json:"path"`
}

// Record is one deploy run.
type Record struct {
	ID     string `json:"id"`
	Schema int    `json:"schema"`
	// Seq orders the records: the wall clock can jump backwards, a counter
	// cannot. Records from before it existed read as 0.
	Seq         int64     `json:"seq"`
	Action      string    `json:"action"`
	AllowRewind bool      `json:"allow_rewind,omitempty"`
	Started     time.Time `json:"started"`
	Updated     time.Time `json:"updated"`
	State       State     `json:"state"`
	History     []Step    `json:"history"`

	OldHead     string `json:"old_head,omitempty"`
	OldScaffold string `json:"old_scaffold,omitempty"`
	OldDir      string `json:"old_dir,omitempty"`
	// Base is what the plan compares against: the live release, or, when
	// this run finishes one that was interrupted after its switch, the
	// release that one started from.
	BaseHead     string `json:"base_head,omitempty"`
	BaseDir      string `json:"base_dir,omitempty"`
	BaseScaffold string `json:"base_scaffold,omitempty"`
	// OtherBases are further commits whose files a container may still have.
	OtherBases  []string `json:"other_bases,omitempty"`
	ResumedFrom string   `json:"resumed_from,omitempty"`
	Release     string   `json:"release,omitempty"`
	NewHead     string   `json:"new_head,omitempty"`
	NewScaffold string   `json:"new_scaffold,omitempty"`

	// Plan is the structured diff printed before anything changed; it is
	// stored as JSON so the journal does not depend on the plan package.
	Plan        json.RawMessage `json:"plan,omitempty"`
	Fingerprint string          `json:"fingerprint,omitempty"`
	// Images maps each image reference to the local image ID after the pull.
	Images map[string]string `json:"images,omitempty"`

	Switched  bool              `json:"switched,omitempty"`
	HoldDone  bool              `json:"hold_done,omitempty"`
	HooksRun  bool              `json:"hooks_run,omitempty"`
	StackUp   bool              `json:"stack_up,omitempty"`
	Recorded  bool              `json:"recorded,omitempty"`
	Relays    map[string]*Relay `json:"relays,omitempty"`
	Verifying map[string]string `json:"verification,omitempty"`
	// Safe holds the services whose data this deploy changes.
	Safe map[string]*Safe `json:"safe,omitempty"`

	// Held are the services and apps a gate held back (an image that declares
	// more than the server allows, or a failed pre-deploy check): they keep
	// the containers they had.
	HeldServices []string `json:"held_services,omitempty"`
	// PrecheckHeld are the services a pre-deploy check held back, which
	// alone make a live deploy exit 4.
	PrecheckHeld []string `json:"precheck_held,omitempty"`
	// DeclChecked: the forward deploy ran the declaration check.
	DeclChecked bool     `json:"declarations_checked,omitempty"`
	HeldApps    []string `json:"held_apps,omitempty"`
	// Converge marks a run that brings up the live release after an
	// interrupted one, although the branch tip is held.
	Converge bool `json:"converge,omitempty"`

	Outcome  string `json:"outcome,omitempty"`
	ExitCode int    `json:"exit_code"`
}

// Relay returns the relay record for a service, creating it.
func (r *Record) Relay(service string) *Relay {
	if r.Relays == nil {
		r.Relays = map[string]*Relay{}
	}
	if x, ok := r.Relays[service]; ok {
		return x
	}
	x := &Relay{Service: service}
	r.Relays[service] = x
	return x
}

// AddSafe adds a data update to the record, and marks the record as one an
// older engine must not handle.
func (r *Record) AddSafe(x *Safe) {
	if r.Safe == nil {
		r.Safe = map[string]*Safe{}
	}
	r.Safe[x.Service], r.Schema = x, SchemaSafe
	if x.Point != "" {
		r.Schema = SchemaRestore
	}
}

// SafeNames returns the services with a data update, in a stable order.
func (r *Record) SafeNames() []string {
	var n []string
	for k := range r.Safe {
		n = append(n, k)
	}
	sort.Strings(n)
	return n
}

// RelayNames returns the relayed services in a stable order.
func (r *Record) RelayNames() []string {
	var n []string
	for k := range r.Relays {
		n = append(n, k)
	}
	sort.Strings(n)
	return n
}

// Store is the journal directory.
type Store struct {
	Dir  string
	Keep int
	Now  func() time.Time
}

var idRe = regexp.MustCompile(`^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}$`)

const pointer = "current"

// convergeFile names an interrupted run whose host may be part-way between
// two releases. Reconcile writes it; it is cleared only when a later run has
// brought the stack up (or ended with nothing to bring up), so a run that
// fails early, before activation, cannot make the interruption forgotten.
const convergeFile = "converge"

// Open prepares the journal directory (root-only).
func Open(dir string) (*Store, error) {
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return nil, err
	}
	if err := os.Chmod(dir, 0o700); err != nil {
		return nil, err
	}
	return &Store{Dir: dir, Keep: 50, Now: func() time.Time { return time.Now().UTC() }}, nil
}

// Begin creates a record for a new run and makes it the current one.
func (s *Store) Begin(action string, allowRewind bool) (*Record, error) {
	now := s.Now()
	var b [4]byte
	if _, err := rand.Read(b[:]); err != nil {
		return nil, err
	}
	seq, err := s.maxSeq()
	if err != nil {
		return nil, err
	}
	r := &Record{
		ID:          now.Format("20060102T150405Z") + "-" + hex.EncodeToString(b[:]),
		Schema:      SchemaVersion,
		Seq:         seq + 1,
		Action:      action,
		AllowRewind: allowRewind,
		Started:     now,
		State:       Plan,
	}
	r.History = append(r.History, Step{At: now, Name: string(Plan)})
	if err := s.Save(r); err != nil {
		return nil, err
	}
	if err := writeAtomic(filepath.Join(s.Dir, pointer), []byte(r.ID+"\n")); err != nil {
		return nil, err
	}
	return r, nil
}

// Note appends a history line without changing the state, and saves.
func (s *Store) Note(r *Record, name, note string) error {
	r.History = append(r.History, Step{At: s.Now(), Name: name, Note: note})
	return s.Save(r)
}

// Transition moves a record to a new state and saves it. Moves backwards, or
// out of a terminal state, are refused: they would mean a bug in the engine.
func (s *Store) Transition(r *Record, to State, note string) error {
	if r.State.Terminal() {
		return fmt.Errorf("journal: %s is already %s", r.ID, r.State)
	}
	if !to.Terminal() && to != NeedsAttention && r.State != NeedsAttention {
		if to.Index() < r.State.Index() {
			return fmt.Errorf("journal: %s cannot move back from %s to %s", r.ID, r.State, to)
		}
	}
	r.State = to
	r.History = append(r.History, Step{At: s.Now(), Name: string(to), Note: note})
	if err := s.Save(r); err != nil {
		return err
	}
	if to.Terminal() {
		return s.clearPointer(r.ID)
	}
	return nil
}

// Save writes the record durably: a temporary file, fsync, rename, fsync of
// the directory.
func (s *Store) Save(r *Record) error {
	if !idRe.MatchString(r.ID) {
		return fmt.Errorf("journal: bad id %q", r.ID)
	}
	r.Updated = s.Now()
	b, err := json.MarshalIndent(r, "", "  ")
	if err != nil {
		return err
	}
	return writeAtomic(filepath.Join(s.Dir, r.ID+".json"), append(b, '\n'))
}

// Current returns the unfinished record, or nil.
func (s *Store) Current() (*Record, error) {
	b, err := os.ReadFile(filepath.Join(s.Dir, pointer))
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	id := string(b)
	for len(id) > 0 && (id[len(id)-1] == '\n' || id[len(id)-1] == ' ') {
		id = id[:len(id)-1]
	}
	if !idRe.MatchString(id) {
		return nil, fmt.Errorf("journal: the current pointer names %q, which is not a run", id)
	}
	r, err := s.Load(id)
	if errors.Is(err, os.ErrNotExist) {
		// Killed between writing the pointer and the record cannot happen
		// (the record is written first), so this is damage: say so.
		return nil, fmt.Errorf("journal: the current pointer names %s, which has no record", id)
	}
	if err != nil {
		return nil, err
	}
	if r.State.Terminal() {
		// Killed between the terminal save and removing the pointer.
		return nil, s.clearPointer(r.ID)
	}
	return r, nil
}

// Load reads one record.
func (s *Store) Load(id string) (*Record, error) {
	if !idRe.MatchString(id) {
		return nil, fmt.Errorf("journal: bad id %q", id)
	}
	b, err := os.ReadFile(filepath.Join(s.Dir, id+".json"))
	if err != nil {
		return nil, err
	}
	var r Record
	if err := json.Unmarshal(b, &r); err != nil {
		return nil, fmt.Errorf("journal: %s: %w", id, err)
	}
	return &r, nil
}

// Last returns the newest record by sequence, or nil.
func (s *Store) Last() (*Record, error) {
	recs, err := s.ordered()
	if err != nil || len(recs) == 0 {
		return nil, err
	}
	return recs[len(recs)-1], nil
}

// LatestForSummary reads the newest run without maintaining the journal.
// Pruning sorts damaged records first. A report must instead stop because
// the unreadable record may be newer than the last readable success.
func (s *Store) LatestForSummary() (*Record, error) {
	recs, err := s.ordered()
	if err != nil || len(recs) == 0 {
		return nil, err
	}
	for _, r := range recs {
		if r.Seq < 0 || !KnownSchema(r.Schema) || !r.State.Known() {
			return nil, errors.New("journal: cannot determine the newest run")
		}
	}
	return recs[len(recs)-1], nil
}

func (s *Store) list() ([]string, error) {
	ents, err := os.ReadDir(s.Dir)
	if err != nil {
		return nil, err
	}
	var ids []string
	for _, e := range ents {
		n := e.Name()
		if filepath.Ext(n) == ".json" && idRe.MatchString(n[:len(n)-5]) {
			ids = append(ids, n[:len(n)-5])
		}
	}
	sort.Strings(ids)
	return ids, nil
}

// ordered loads every record, oldest first by sequence, then by name. A
// record that cannot be read sorts first, so it is pruned first.
func (s *Store) ordered() ([]*Record, error) {
	ids, err := s.list()
	if err != nil {
		return nil, err
	}
	var recs []*Record
	for _, id := range ids {
		r, err := s.Load(id)
		if err != nil {
			r = &Record{ID: id, Seq: -1}
		}
		recs = append(recs, r)
	}
	sort.SliceStable(recs, func(i, j int) bool {
		if recs[i].Seq != recs[j].Seq {
			return recs[i].Seq < recs[j].Seq
		}
		return recs[i].ID < recs[j].ID
	})
	return recs, nil
}

func (s *Store) maxSeq() (int64, error) {
	recs, err := s.ordered()
	if err != nil || len(recs) == 0 {
		return 0, err
	}
	return recs[len(recs)-1].Seq, nil
}

// MarkConverge records that the host must be brought up again, naming the
// interrupted run.
func (s *Store) MarkConverge(id string) error {
	if !idRe.MatchString(id) {
		return fmt.Errorf("journal: bad id %q", id)
	}
	return writeAtomic(filepath.Join(s.Dir, convergeFile), []byte(id+"\n"))
}

// ConvergeNeeded returns the interrupted run's ID when the marker is set.
func (s *Store) ConvergeNeeded() (string, bool) {
	b, err := os.ReadFile(filepath.Join(s.Dir, convergeFile))
	if err != nil {
		return "", false
	}
	id := strings.TrimSpace(string(b))
	if !idRe.MatchString(id) {
		// A damaged marker still means "bring the stack up".
		return "", true
	}
	return id, true
}

// ClearConverge removes the marker, durably.
func (s *Store) ClearConverge() error {
	err := os.Remove(filepath.Join(s.Dir, convergeFile))
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	return syncDir(s.Dir)
}

// Prune keeps the newest Keep records by sequence, and never the current one.
func (s *Store) Prune() error {
	recs, err := s.ordered()
	if err != nil {
		return err
	}
	cur, _ := os.ReadFile(filepath.Join(s.Dir, pointer))
	for i := 0; i < len(recs)-s.Keep; i++ {
		if string(cur) == recs[i].ID+"\n" {
			continue
		}
		_ = os.Remove(filepath.Join(s.Dir, recs[i].ID+".json"))
	}
	return nil
}

func (s *Store) clearPointer(id string) error {
	p := filepath.Join(s.Dir, pointer)
	b, err := os.ReadFile(p)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	if string(b) != id+"\n" {
		return nil
	}
	if err := os.Remove(p); err != nil {
		return err
	}
	return syncDir(s.Dir)
}

func writeAtomic(path string, data []byte) error {
	dir := filepath.Dir(path)
	f, err := os.CreateTemp(dir, ".tmp-*")
	if err != nil {
		return err
	}
	tmp := f.Name()
	defer os.Remove(tmp)
	if err := f.Chmod(0o600); err != nil {
		f.Close()
		return err
	}
	if _, err := f.Write(data); err != nil {
		f.Close()
		return err
	}
	if err := f.Sync(); err != nil {
		f.Close()
		return err
	}
	if err := f.Close(); err != nil {
		return err
	}
	if err := os.Rename(tmp, path); err != nil {
		return err
	}
	return syncDir(dir)
}

func syncDir(dir string) error {
	d, err := os.Open(dir)
	if err != nil {
		return err
	}
	defer d.Close()
	return d.Sync()
}
