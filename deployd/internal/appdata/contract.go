// Package appdata is everything an app's image tells the deploy engine about
// its data, and everything the engine tells the app back: the labels' names,
// what a valid value looks like and the private check's variable and path.
// Nothing else in the engine spells any of them, so a change to the
// interface between an image's build and Machine is a change to this file
// (docs/deploy-engine.md, "Updates that change an app's data").
package appdata

import (
	"encoding/json"
	"fmt"
	"io"
	"maps"
	"path"
	"regexp"
	"slices"
	"sort"
	"strings"
)

const (
	// LabelData is the image label that carries the fingerprint of the app's
	// data definition. A valid value also says that the image supports the
	// private check.
	LabelData = "run.backbar.data"
	// LabelChanges declares the changes to existing data that the app's
	// migrations mean to make, as compact JSON:
	//
	//	[{"migration":"0002_name.sql","sha256":"<64 hex>","targets":["orders.status"]}]
	//
	// It may cover the app's whole history, because an entry counts only for
	// a migration that this update applies (Applied). It states an intention
	// and skips no safeguard: the engine still counts, takes the snapshot
	// and checks.
	LabelChanges = "run.backbar.data-changes"
	// MigrationsTable is where an app records its applied migrations, in its
	// own database: name, sha256 (bare hex) and applied_at.
	MigrationsTable = "kit_migrations"
	// Files stands in a TableChange for the app's files outside its
	// databases. No declaration covers them.
	Files = "@files"
	// Damaged stands in a TableChange for a database that passed SQLite's
	// quick_check before the update and fails it now. Nobody can accept it.
	Damaged = "(damaged)"
	// CheckEnv, set to 1, starts the app for the private check: it migrates
	// its data, answers CheckPath with 200 once its own checks pass, refuses
	// every other request and runs no worker.
	CheckEnv = "BACKBAR_PRIVATE_CHECK"
	// CheckPath is asked with GET, on the port Caddy dials.
	CheckPath = "/readyz"
)

var valueRe = regexp.MustCompile(`^sha256:[0-9a-f]{64}$`)

// State says what an image's label is.
type State int

const (
	// Absent: the image has no label, or an empty one. It predates the
	// interface, or its app states no data definition.
	Absent State = iota
	// Malformed: the label is present and is not a fingerprint.
	Malformed
	// Valid: a fingerprint, comparable with another valid one.
	Valid
)

// Value is an image's data fingerprint.
type Value struct {
	State State
	Text  string // the fingerprint, only when State is Valid
}

// Read reads the fingerprint from an image's labels. An empty label counts as
// absent: the build always sets the label, and leaves it empty for an app with
// no data definition, so that a value written in a Dockerfile cannot pass as
// the build's own.
func Read(labels map[string]string) Value {
	v := labels[LabelData]
	switch {
	case v == "":
		return Value{State: Absent}
	case !valueRe.MatchString(v):
		return Value{State: Malformed}
	}
	return Value{State: Valid, Text: v}
}

// Same reports whether two images are known to share a data definition. An
// absent or malformed value is unknown, which equals nothing.
func (v Value) Same(o Value) bool {
	return v.State == Valid && o.State == Valid && v.Text == o.Text
}

// String is the value as a record keeps it.
func (v Value) String() string {
	if v.State == Valid {
		return v.Text
	}
	return "unknown"
}

// Limits on what is read from an image's label or an app's database, neither
// of which is trusted.
const (
	maxChangesLabel = 256 << 10
	maxEntries      = 2000
	maxTargets      = 200
)

// Migration identifies one migration by its file's name and digest.
type Migration struct {
	Name   string `json:"name"`
	SHA256 string `json:"sha256"`
}

// Applied is a migration that an update applied to one database.
type Applied struct {
	Database string `json:"database"`
	Migration
}

// Declarations are the changes an image declares, by migration.
type Declarations map[Migration][]Target

// Target is what a migration may change: the values in one column, or, when
// Column is "*", anything in the table, its rows and the table itself.
type Target struct{ Table, Column string }

var (
	nameRe      = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]{0,63}$`)
	migrationRe = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`)
	digestRe    = regexp.MustCompile(`^[0-9a-f]{64}$`)
)

// ReadChanges reads LabelChanges. An absent or empty label, or an empty list,
// declares nothing. Anything malformed is an error, never a partial list.
func ReadChanges(labels map[string]string) (Declarations, error) {
	raw := labels[LabelChanges]
	if raw == "" {
		return nil, nil
	}
	bad := func(format string, a ...any) (Declarations, error) {
		return nil, fmt.Errorf("the label %s cannot be used: %s", LabelChanges, fmt.Sprintf(format, a...))
	}
	if len(raw) > maxChangesLabel {
		return bad("it is longer than %d KB", maxChangesLabel>>10)
	}
	var entries []struct {
		Migration *string  `json:"migration"`
		SHA256    *string  `json:"sha256"`
		Targets   []string `json:"targets"`
	}
	dec := json.NewDecoder(strings.NewReader(raw))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&entries); err != nil || entries == nil {
		return bad("it is not a list of migrations")
	}
	if _, err := dec.Token(); err != io.EOF {
		return bad("something follows the list")
	}
	if len(entries) > maxEntries {
		return bad("it lists more than %d migrations", maxEntries)
	}
	out, seen := Declarations{}, map[string]bool{}
	for i, x := range entries {
		if x.Migration == nil || x.SHA256 == nil || !migrationRe.MatchString(*x.Migration) || !digestRe.MatchString(*x.SHA256) {
			return bad("entry %d does not name a migration and its digest", i+1)
		}
		if seen[*x.Migration] {
			return bad("it lists %s twice", *x.Migration)
		}
		seen[*x.Migration] = true
		if len(x.Targets) == 0 || len(x.Targets) > maxTargets {
			return bad("%s needs from 1 to %d targets", *x.Migration, maxTargets)
		}
		var ts []Target
		for _, t := range x.Targets {
			table, column, _ := strings.Cut(t, ".")
			if !nameRe.MatchString(table) || column != "*" && !nameRe.MatchString(column) {
				return bad("a target of %s is not table.column or table.*", *x.Migration)
			}
			if strings.EqualFold(table, MigrationsTable) {
				return bad("%s declares a change to %s, which records the migrations themselves", *x.Migration, MigrationsTable)
			}
			// SQLite's names ignore case.
			ts = append(ts, Target{strings.ToLower(table), strings.ToLower(column)})
		}
		out[Migration{*x.Migration, *x.SHA256}] = ts
	}
	return out, nil
}

// Comparison is what an update did to an app's existing data.
type Comparison struct {
	Changes []TableChange `json:"changes"`
	// Applied are the migrations recorded after the update whose names were
	// not recorded before it.
	Applied []Applied `json:"applied"`
}

// TableChange is what an update did to one table's existing rows.
type TableChange struct {
	Database string `json:"database"` // the file's name, never its contents
	Table    string `json:"table"`
	Before   int64  `json:"before"`         // the rows the table held
	After    int64  `json:"after"`          // the rows it holds now
	Gone     bool   `json:"gone,omitempty"` // the table itself is not there
	// Columns counts, by column, the rows whose existing value changed.
	Columns map[string]int64 `json:"columns,omitempty"`
	Removed int64            `json:"removed"` // rows that are gone, or whose key changed
	// NoKey: the table has no primary key to match rows by, so a changed row
	// counts as removed.
	NoKey bool `json:"no_key,omitempty"`
	// LostColumns held values and are no longer in the table. It is reported
	// and holds nothing: dropping a column is how a finished change ends.
	LostColumns []string `json:"lost_columns,omitempty"`
}

// Lost returns what no ordinary start should do to an app's data: a table that
// had rows and is now gone or empty, and a database that is now damaged.
func Lost(c Comparison) []TableChange {
	var out []TableChange
	for _, t := range c.Changes {
		if t.Table == Damaged || t.Table != Files && t.Before > 0 && t.After == 0 {
			out = append(out, t)
		}
	}
	return out
}

// Undeclared returns the changes that no migration applied by this update
// declares, in order. A migration speaks only for the database it was
// applied to.
func (d Declarations) Undeclared(c Comparison) []TableChange {
	granted := map[string]map[Target]bool{}
	for _, a := range c.Applied {
		for _, t := range d[a.Migration] {
			if granted[a.Database] == nil {
				granted[a.Database] = map[Target]bool{}
			}
			granted[a.Database][t] = true
		}
	}
	var out []TableChange
	for _, t := range c.Changes {
		g, table := granted[t.Database], strings.ToLower(t.Table)
		if t.Table != Files && t.Table != Damaged && g[Target{table, "*"}] {
			continue
		}
		left := t
		left.Columns = map[string]int64{}
		for col, n := range t.Columns {
			if n > 0 && !g[Target{table, strings.ToLower(col)}] {
				left.Columns[col] = n
			}
		}
		if len(left.Columns) > 0 || left.Removed > 0 {
			out = append(out, left)
		}
	}
	sort.SliceStable(out, func(i, j int) bool {
		if out[i].Database != out[j].Database {
			return out[i].Database < out[j].Database
		}
		return out[i].Table < out[j].Table
	})
	return out
}

var printableRe = regexp.MustCompile(`^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$`)

// Printable is a name from an app's data as an alert or a log may show it. The
// app chose the name, so one that could be read as anything but a name is
// replaced by "a table with an unusual name".
func Printable(kind, name string) string {
	if printableRe.MatchString(name) {
		return name
	}
	return "a " + kind + " with an unusual name"
}

// Describe says what a table's change was, in words: "change state in 412 of
// 415 existing rows of notes". It gives counts and names, never contents.
func (t TableChange) Describe() string { return strings.Join(t.describe(), " and ") }

func (t TableChange) describe() []string {
	if t.Table == Files {
		return []string{fmt.Sprintf("remove %d of %d existing files", t.Removed, t.Before)}
	}
	table := Printable("table", t.Table)
	if t.Table == Damaged {
		return []string{"leave the database " + Printable("database", path.Base(t.Database)) + " damaged"}
	}
	if t.Gone || t.After == 0 {
		verb, which := "empty", table
		if t.Gone {
			verb = "remove"
		}
		if table == t.Table {
			which = "the table " + table
		}
		return []string{fmt.Sprintf("%s %s, which holds %s", verb, which, rows(t.Before))}
	}
	var cols, parts []string
	for c := range t.Columns {
		cols = append(cols, c)
	}
	sort.Strings(cols)
	for _, c := range cols {
		parts = append(parts, fmt.Sprintf("change %s in %d of %d existing rows of %s", Printable("column", c), t.Columns[c], t.Before, table))
	}
	if t.Removed > 0 {
		verb := "remove"
		if t.NoKey {
			verb = "change or remove"
		}
		parts = append(parts, fmt.Sprintf("%s %d of %d existing rows of %s", verb, t.Removed, t.Before, table))
	}
	return parts
}

func rows(n int64) string {
	if n == 1 {
		return "1 row"
	}
	return fmt.Sprintf("%d rows", n)
}

// maxDescribed keeps a phrase short enough for one alert.
const maxDescribed = 6

// Beyond returns what now changes and seen does not: another table, the values
// of another column, or missing rows where seen lost none. It ignores how many
// rows each changes, because people save more between two comparisons.
func Beyond(now, seen []TableChange) []TableChange {
	before := map[string]TableChange{}
	for _, t := range seen {
		before[t.Database+"\x00"+strings.ToLower(t.Table)] = t
	}
	var out []TableChange
	for _, t := range now {
		was := before[t.Database+"\x00"+strings.ToLower(t.Table)]
		left := t
		left.Columns = map[string]int64{}
		for col, n := range t.Columns {
			if was.Columns[col] == 0 {
				left.Columns[col] = n
			}
		}
		if was.Removed > 0 && (was.Gone || !t.Gone) {
			left.Removed = 0
		}
		if len(left.Columns) > 0 || left.Removed > 0 {
			out = append(out, left)
		}
	}
	return out
}

// Against describes each change of now with the number that the same change
// had in seen, and, apart, those that are larger now.
func Against(now, seen []TableChange) (all, more string) {
	before := map[string]TableChange{}
	for _, t := range seen {
		before[t.Database+"\x00"+strings.ToLower(t.Table)] = t
	}
	var parts, larger []string
	add := func(one TableChange, n, was, of int64) {
		s := fmt.Sprintf("%s (%d of %d in the trial)", one.Describe(), was, of)
		if parts = append(parts, s); n > was {
			larger = append(larger, s)
		}
	}
	for _, t := range now {
		was := before[t.Database+"\x00"+strings.ToLower(t.Table)]
		one := t
		one.Removed = 0
		for _, col := range slices.Sorted(maps.Keys(t.Columns)) {
			one.Columns = map[string]int64{col: t.Columns[col]}
			add(one, t.Columns[col], was.Columns[col], was.Before)
		}
		if one.Removed, one.Columns = t.Removed, nil; t.Removed > 0 {
			add(one, t.Removed, was.Removed, was.Before)
		}
	}
	return join(parts), join(larger)
}

// DescribeAll joins several changes into one phrase, and counts those beyond
// the first few.
func DescribeAll(ts []TableChange) string {
	var parts []string
	for _, t := range ts {
		parts = append(parts, t.describe()...)
	}
	return join(parts)
}

func join(parts []string) string {
	if n := len(parts); n > maxDescribed {
		parts = append(parts[:maxDescribed], fmt.Sprintf("make %d more changes like these", n-maxDescribed))
	}
	return strings.Join(parts, ", and ")
}
