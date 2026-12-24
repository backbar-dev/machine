package appdata

import (
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"
)

// Opening is one version starting to serve people on an app's data.
type Opening struct {
	At      time.Time `json:"at"`
	Image   string    `json:"image"`
	ImageID string    `json:"image_id"`
	Data    string    `json:"data"`
	Commit  string    `json:"commit,omitempty"`
}

// Value is the opening's fingerprint. An image without one is recorded as
// unknown, which equals nothing.
func (o *Opening) Value() Value {
	if v := Read(map[string]string{LabelData: o.Data}); v.State == Valid {
		return v
	}
	return Value{State: Absent}
}

// Holds reports whether a version is the one that opened, or keeps its data in
// the same form. One with no fingerprint is known by its image alone.
func (o *Opening) Holds(v Value, imageID string) bool {
	return v.Same(o.Value()) || v.State == Absent && o.Value().State == Absent && o.ImageID == imageID
}

// Ledger is what the server remembers about one app's data between deploys.
// Fingerprints have no order of their own, so the order they opened in is
// the only record of which data is older.
type Ledger struct {
	Schema  int       `json:"schema"`
	Service string    `json:"service"`
	Opened  []Opening `json:"opened,omitempty"`
	// Pending is a version that has crossed the point of no return and has
	// not yet been seen to serve. The data is in its form, and no older
	// version may be started on it.
	Pending  *Opening `json:"pending,omitempty"`
	Snapshot string   `json:"snapshot,omitempty"` // the one from before Pending
	// Attempts counts the data updates of one commit that began and were
	// cut short.
	Attempts      int    `json:"attempts,omitempty"`
	AttemptCommit string `json:"attempt_commit,omitempty"`
}

const (
	ledgerSchema = 1
	ledgerKeep   = 100
)

// Ledgers is the directory of ledgers.
type Ledgers struct{ Dir string }

var serviceRe = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$`)

// Load reads an app's ledger; one that does not exist is empty. A ledger
// that cannot be read is an error, because it may hold a Pending.
func (l *Ledgers) Load(service string) (*Ledger, error) {
	if !serviceRe.MatchString(service) {
		return nil, fmt.Errorf("%q is not a service name", service)
	}
	b, err := os.ReadFile(filepath.Join(l.Dir, service+".json"))
	if errors.Is(err, fs.ErrNotExist) {
		return &Ledger{Schema: ledgerSchema, Service: service}, nil
	}
	if err != nil {
		return nil, err
	}
	var x Ledger
	if err := json.Unmarshal(b, &x); err != nil {
		return nil, fmt.Errorf("the data ledger of %s cannot be read: %w", service, err)
	}
	if x.Schema != ledgerSchema || x.Service != service {
		return nil, fmt.Errorf("the data ledger of %s is not one this engine knows", service)
	}
	return &x, nil
}

// Services names the apps that have a ledger.
func (l *Ledgers) Services() ([]string, error) {
	ents, err := os.ReadDir(l.Dir)
	if errors.Is(err, fs.ErrNotExist) {
		return nil, nil
	}
	var out []string
	for _, e := range ents {
		if svc, ok := strings.CutSuffix(e.Name(), ".json"); ok && serviceRe.MatchString(svc) {
			out = append(out, svc)
		}
	}
	return out, err
}

// Pending names the apps with an update that opened and was never seen to
// serve.
func (l *Ledgers) Pending() []string {
	var out []string
	names, _ := l.Services()
	for _, svc := range names {
		if x, err := l.Load(svc); err == nil && x.Pending != nil {
			out = append(out, svc)
		}
	}
	return out
}

// Now is the form the app's data is in: that of the last version to open,
// whether or not it was seen to serve. It is empty when none has.
func (x *Ledger) Now() string {
	if x.Pending != nil {
		return x.Pending.Data
	}
	if n := len(x.Opened); n > 0 {
		return x.Opened[n-1].Data
	}
	return ""
}

// Save writes a ledger durably.
func (l *Ledgers) Save(x *Ledger) error {
	if !serviceRe.MatchString(x.Service) {
		return fmt.Errorf("%q is not a service name", x.Service)
	}
	if err := os.MkdirAll(l.Dir, 0o700); err != nil {
		return err
	}
	if n := len(x.Opened); n > ledgerKeep {
		x.Opened = x.Opened[n-ledgerKeep:]
	}
	b, err := json.MarshalIndent(x, "", "  ")
	if err != nil {
		return err
	}
	f, err := os.CreateTemp(l.Dir, ".tmp-*")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	if _, err := f.Write(append(b, '\n')); err != nil {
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
	if err := os.Rename(f.Name(), filepath.Join(l.Dir, x.Service+".json")); err != nil {
		return err
	}
	d, err := os.Open(l.Dir)
	if err != nil {
		return err
	}
	defer d.Close()
	return d.Sync()
}

// Settle records that a version serves: Pending is done with, and the list
// grows when the data's definition is not the one it ended with.
func (x *Ledger) Settle(o Opening) {
	x.Pending, x.Snapshot, x.Attempts, x.AttemptCommit = nil, "", 0, ""
	if n := len(x.Opened); n > 0 && x.Opened[n-1].Data == o.Data {
		return
	}
	x.Opened = append(x.Opened, o)
}
