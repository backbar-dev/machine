package snapshot

import (
	"crypto/sha256"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/backbar-dev/machine/deployd/internal/appdata"
)

const deploy = "20261223T000000Z-0123abcd"

func sql(t *testing.T, path, script string) {
	t.Helper()
	// Killed rather than closed, so that what it wrote is still in its log.
	out, err := exec.Command("/usr/bin/python3", "-I", "-c", `import os,sqlite3,sys
db=sqlite3.connect(sys.argv[1],isolation_level=None); db.execute("PRAGMA journal_mode=WAL"); db.executescript(sys.argv[2]); os._exit(0)`, path, script).CombinedOutput()
	if err != nil {
		t.Fatalf("%v %s", err, out)
	}
}

func read(t *testing.T, path, query string) string {
	t.Helper()
	out, err := exec.Command("/usr/bin/python3", "-I", "-c", `import sqlite3,sys
print(sqlite3.connect(sys.argv[1]).execute(sys.argv[2]).fetchone()[0])`, path, query).CombinedOutput()
	if err != nil {
		t.Fatalf("%v %s", err, out)
	}
	return strings.TrimSpace(string(out))
}

func setUp(t *testing.T) (*Store, []Volume) {
	t.Helper()
	dir := t.TempDir()
	s, err := Open(filepath.Join(dir, "backbar-snapshots"))
	if err != nil {
		t.Fatal(err)
	}
	var vols []Volume
	for _, n := range []string{"one", "two"} {
		p := filepath.Join(dir, "volumes", n, "_data")
		if err := os.MkdirAll(filepath.Join(p, "uploads"), 0o750); err != nil {
			t.Fatal(err)
		}
		sql(t, filepath.Join(p, "app.db"), "CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT); INSERT INTO t VALUES (1,'old')")
		if err := os.WriteFile(filepath.Join(p, "uploads", "a.txt"), []byte("old "+n), 0o640); err != nil {
			t.Fatal(err)
		}
		if err := os.Symlink("a.txt", filepath.Join(p, "uploads", "link")); err != nil {
			t.Fatal(err)
		}
		vols = append(vols, Volume{Name: n, Path: p})
	}
	return s, vols
}

func take(t *testing.T, s *Store, vols []Volume) *Meta {
	t.Helper()
	m, err := s.Take(Meta{Service: "notes", Deploy: deploy, Reason: "before-update", Volumes: vols})
	if err != nil {
		t.Fatal(err)
	}
	return m
}

func change(t *testing.T, vols []Volume) {
	t.Helper()
	for _, v := range vols {
		sql(t, filepath.Join(v.Path, "app.db"), "UPDATE t SET v='new'")
		if err := os.WriteFile(filepath.Join(v.Path, "uploads", "a.txt"), []byte("new"), 0o640); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(v.Path, "uploads", "b.txt"), []byte("new"), 0o640); err != nil {
			t.Fatal(err)
		}
	}
}

func isOld(t *testing.T, vols []Volume) {
	t.Helper()
	for _, v := range vols {
		if got := read(t, filepath.Join(v.Path, "app.db"), "SELECT v FROM t"); got != "old" {
			t.Fatalf("%s holds %q", v.Name, got)
		}
		b, err := os.ReadFile(filepath.Join(v.Path, "uploads", "link"))
		if err != nil || string(b) != "old "+v.Name {
			t.Fatalf("%s: %q %v", v.Name, b, err)
		}
		if _, err := os.Lstat(filepath.Join(v.Path, "uploads", "b.txt")); err == nil {
			t.Fatalf("%s: a file from the update is still there", v.Name)
		}
		if fi, _ := os.Stat(filepath.Join(v.Path, "uploads", "a.txt")); fi.Mode().Perm() != 0o640 {
			t.Fatalf("%s: mode %v", v.Name, fi.Mode())
		}
	}
}

// The database's last change is only in its -wal file when the copy is
// made, so a copy that left the side files out would lose it.
func TestTakeAndRestore(t *testing.T) {
	s, vols := setUp(t)
	if fi, err := os.Stat(filepath.Join(vols[0].Path, "app.db-wal")); err != nil || fi.Size() == 0 {
		t.Fatalf("the test needs a log with changes in it: %v", err)
	}
	m := take(t, s, vols)
	if fi, _ := os.Stat(filepath.Join(s.Root, m.ID)); fi.Mode().Perm() != 0o700 {
		t.Fatalf("mode %v", fi.Mode())
	}
	change(t, vols)
	if err := s.Restore(m.ID, false); err != nil {
		t.Fatal(err)
	}
	isOld(t, vols)
	// Again, as a run that was cut short would: nothing moves.
	if err := s.Restore(m.ID, false); err != nil {
		t.Fatal(err)
	}
	isOld(t, vols)
}

func TestRestoreCutShortAtEachStep(t *testing.T) {
	for _, at := range []string{"aside one", "back one", "aside two", "back two"} {
		s, vols := setUp(t)
		m := take(t, s, vols)
		change(t, vols)
		s.Step = func(p string) {
			if p == at {
				panic("killed")
			}
		}
		func() {
			defer func() {
				if recover() == nil {
					t.Fatalf("not stopped at %s", at)
				}
			}()
			_ = s.Restore(m.ID, false)
		}()
		s.Step = nil
		if err := s.Restore(m.ID, false); err != nil {
			t.Fatalf("%s: %v", at, err)
		}
		isOld(t, vols)
	}
}

// Older data put in place of the present data is undone by the snapshot of the
// present data, wherever it was cut short, and the older snapshot stays whole.
func TestOlderDataPutInPlaceCanBeUndone(t *testing.T) {
	for _, at := range []string{"aside one", "in place one", "aside two", "in place two", ""} {
		s, vols := setUp(t)
		old := take(t, s, vols)
		change(t, vols)
		live := listing(t, vols[0].Path) + listing(t, vols[1].Path)
		in, err := s.Incoming(old.ID, "20261224T000000Z-0123abcd", "notes")
		if err != nil {
			t.Fatal(err)
		}
		now, err := s.Take(Meta{Service: "notes", Deploy: "20261224T000000Z-0123abcd", Reason: "before-restore", Volumes: vols})
		if err != nil {
			t.Fatal(err)
		}
		s.Step = func(p string) {
			if p == at {
				panic("killed")
			}
		}
		func() {
			defer func() {
				if killed := recover() != nil; killed != (at != "") {
					t.Fatalf("at %q: stopped %v", at, killed)
				}
			}()
			if err := s.PutInPlace(now.ID, in); err != nil {
				t.Fatal(err)
			}
			isOld(t, vols)
		}()
		s.Step = nil
		if err := s.Restore(now.ID, false); err != nil {
			t.Fatalf("at %q: %v", at, err)
		}
		if back := listing(t, vols[0].Path) + listing(t, vols[1].Path); back != live {
			t.Fatalf("at %q: the data is\n%s\nand was\n%s", at, back, live)
		}
		if n, err := s.Unrestored(old.ID); err != nil || n != len(vols) {
			t.Fatalf("at %q: the older snapshot holds %d volumes, %v", at, n, err)
		}
	}
}

func TestAnOpenedSnapshotNeedsAPerson(t *testing.T) {
	s, vols := setUp(t)
	m := take(t, s, vols)
	change(t, vols)
	if err := s.MarkOpened(m.ID); err != nil {
		t.Fatal(err)
	}
	if err := s.Restore(m.ID, false); err == nil {
		t.Fatal("restored without a person")
	}
	if got := read(t, filepath.Join(vols[0].Path, "app.db"), "SELECT v FROM t"); got != "new" {
		t.Fatalf("the data moved: %q", got)
	}
	if err := s.Restore(m.ID, true); err != nil {
		t.Fatal(err)
	}
	isOld(t, vols)
}

// Each fault in a copy must be found before its name says it is whole.
func TestAnIncompleteSnapshotIsNeverPutBack(t *testing.T) {
	s, vols := setUp(t)
	m, err := s.Take(Meta{Service: "notes", Deploy: deploy, Volumes: vols[:1], Without: []string{"the volume deploy_more"}})
	if err != nil {
		t.Fatal(err)
	}
	change(t, vols)
	before := listing(t, vols[0].Path)
	for _, byPerson := range []bool{false, true} {
		if err := s.Restore(m.ID, byPerson); err == nil || !strings.Contains(err.Error(), "the volume deploy_more") {
			t.Fatalf("by a person %v: %v", byPerson, err)
		}
	}
	if now := listing(t, vols[0].Path); now != before {
		t.Fatalf("it has changed the data:\n%s\nwas\n%s", now, before)
	}
}

func TestIncompleteSnapshotsDoNotPushOutAWholeOne(t *testing.T) {
	s, vols := setUp(t)
	now := time.Date(2026, 12, 23, 12, 0, 0, 0, time.UTC)
	add := func(age time.Duration, without ...string) string {
		at := now.Add(-age)
		s.Now = func() time.Time { return at }
		m, err := s.Take(Meta{Service: "notes", Deploy: at.Format("20060102T150405Z") + "-0123abcd", Volumes: vols[:1], Without: without})
		if err != nil {
			t.Fatal(err)
		}
		return m.ID
	}
	older, whole := add(5*time.Hour), add(4*time.Hour)
	add(3*time.Hour, "the volume two")
	add(2*time.Hour, "the volume two")
	add(time.Hour, "the volume two")
	left := func(at time.Time) []string {
		s.Now = func() time.Time { return at }
		if _, err := s.Expire(7*24*time.Hour, 2, nil); err != nil {
			t.Fatal(err)
		}
		metas, _, err := s.List()
		if err != nil {
			t.Fatal(err)
		}
		var ids []string
		for _, m := range metas {
			ids = append(ids, m.ID)
		}
		return ids
	}
	if ids := left(now); len(ids) != 3 || !slices.Contains(ids, whole) || slices.Contains(ids, older) {
		t.Fatalf("left %v, want the newest two and %s", ids, whole)
	}
	if ids := left(now.Add(7*24*time.Hour - 210*time.Minute)); slices.Contains(ids, whole) {
		t.Fatalf("%s is older than 7 days and still there", whole)
	}
}

// A second try without the volume that failed copies nothing again.
func TestASecondTryKeepsWhatIsCopied(t *testing.T) {
	s, vols := setUp(t)
	cp, log := filepath.Join(t.TempDir(), "cp"), filepath.Join(t.TempDir(), "log")
	if err := os.WriteFile(cp, []byte("#!/bin/sh\nfor last; do :; done\nbasename \"$last\" >> "+log+"\n/bin/cp \"$@\"\n[ \"$(basename \"$last\")\" != two ]\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	s.CP = cp
	var one *VolumeError
	if _, err := s.Take(Meta{Service: "notes", Deploy: deploy, Volumes: vols}); !errors.As(err, &one) || one.Volume != "two" {
		t.Fatalf("%v", err)
	}
	m, err := s.Take(Meta{Service: "notes", Deploy: deploy, Volumes: vols[:1], Without: []string{"the volume two"}})
	if err != nil {
		t.Fatal(err)
	}
	if b, _ := os.ReadFile(log); string(b) != "one\ntwo\n" {
		t.Fatalf("copied %q", b)
	}
	if ents, _ := os.ReadDir(filepath.Join(s.Root, m.ID, "volumes")); len(ents) != 1 {
		t.Fatalf("the snapshot holds %v", ents)
	}
}

func TestADifferentCopyIsRefused(t *testing.T) {
	for name, harm := range map[string]string{
		"a file is missing":      `rm "$last/uploads/a.txt"`,
		"a file is short":        `printf x > "$last/uploads/a.txt"`,
		"a mode differs":         `chmod 600 "$last/uploads/a.txt"`,
		"a link differs":         `rm "$last/uploads/link"; ln -s b.txt "$last/uploads/link"`,
		"a file was added":       `touch "$last/extra"`,
		"a database differs":     `touch -r "$last/app.db" "$last/../t"; printf x | dd of="$last/app.db" bs=1 seek=100 conv=notrunc 2>/dev/null; touch -r "$last/../t" "$last/app.db"; rm "$last/../t"`,
		"a database log differs": `touch -r "$last/app.db-wal" "$last/../t"; printf x | dd of="$last/app.db-wal" bs=1 seek=100 conv=notrunc 2>/dev/null; touch -r "$last/../t" "$last/app.db-wal"; rm "$last/../t"`,
	} {
		s, vols := setUp(t)
		cp := filepath.Join(t.TempDir(), "cp")
		if err := os.WriteFile(cp, []byte("#!/bin/sh\n/bin/cp \"$@\" || exit 1\nfor last; do :; done\n"+harm+"\n"), 0o755); err != nil {
			t.Fatal(err)
		}
		s.CP = cp
		if _, err := s.Take(Meta{Service: "notes", Deploy: deploy, Volumes: vols}); err == nil {
			t.Errorf("%s: accepted", name)
		}
		if l, _, _ := s.List(); len(l) != 0 {
			t.Errorf("%s: listed as whole", name)
		}
	}
}

func TestACopyThatFailsLeavesNothingToRestore(t *testing.T) {
	s, vols := setUp(t)
	s.CP = "/usr/bin/false"
	if _, err := s.Take(Meta{Service: "notes", Deploy: deploy, Volumes: vols}); err == nil {
		t.Fatal("no error")
	}
	if err := s.Restore(ID(deploy, "notes"), true); err == nil {
		t.Fatal("restored from a copy that failed")
	}
	isOld(t, vols)
	if err := s.Sweep(); err != nil {
		t.Fatal(err)
	}
	if ents, _ := os.ReadDir(s.Root); len(ents) != 0 {
		t.Fatalf("left behind: %v", ents)
	}
}

func TestRehearsalLeavesTheLiveDataAlone(t *testing.T) {
	s, vols := setUp(t)
	before := listing(t, vols[0].Path)
	w, err := s.Rehearsal(deploy, "notes", vols)
	if err != nil {
		t.Fatal(err)
	}
	if got := listing(t, vols[0].Path); got != before {
		t.Fatalf("the live folder changed:\n%s\n%s", before, got)
	}
	c, err := w.Changes()
	if err != nil || len(c.Changes) != 0 {
		t.Fatalf("an untouched copy: %+v %v", c, err)
	}
	sql(t, filepath.Join(w.Volumes[1].Path, "app.db"), `UPDATE t SET v='x'; CREATE TABLE kit_migrations(name TEXT, sha256 TEXT);
		INSERT INTO kit_migrations VALUES ('0002_a.sql', '`+strings.Repeat("a", 64)+`'), ('bad', 'short'), (7, 8)`)
	if err := os.Remove(filepath.Join(w.Volumes[0].Path, "uploads", "a.txt")); err != nil {
		t.Fatal(err)
	}
	c, err = w.Changes()
	if err != nil || len(c.Changes) != 2 || c.Changes[0].Database != "two/app.db" || c.Changes[0].Columns["v"] != 1 || c.Changes[1].Table != appdata.Files || c.Changes[1].Removed != 1 {
		t.Fatalf("%+v %v", c, err)
	}
	if len(c.Applied) != 1 || c.Applied[0].Name != "0002_a.sql" || c.Applied[0].Database != "two/app.db" {
		t.Fatalf("applied %+v", c.Applied)
	}
	if err := w.Remove(); err != nil {
		t.Fatal(err)
	}
	isOld(t, vols)
}

// A table that is gone is gone. A new one with the same ids, or even the same
// rows, is never taken for the old one under another name.
func TestARenameIsNotInferred(t *testing.T) {
	for name, change := range map[string]string{
		"an unrelated table with the same ids": `CREATE TABLE u(id INTEGER PRIMARY KEY, w TEXT); INSERT INTO u SELECT id, 'new' FROM t; DROP TABLE t`,
		"the same rows under another name":     `ALTER TABLE t RENAME TO u`,
	} {
		s, vols := setUp(t)
		w, err := s.Rehearsal(deploy, "notes", vols)
		if err != nil {
			t.Fatal(err)
		}
		db := filepath.Join(w.Volumes[1].Path, "app.db")
		sql(t, db, change)
		c, err := w.Changes()
		if err != nil || len(c.Changes) != 1 || c.Changes[0].Table != "t" || c.Changes[0].Before == 0 || c.Changes[0].Removed != c.Changes[0].Before {
			t.Errorf("%s: %+v %v", name, c, err)
		}
	}
}

// listing is every file's mode, size, time and contents. It leaves out
// SQLite's lock index (-shm), which anything that reads the database changes.
func listing(t *testing.T, dir string) string {
	t.Helper()
	var out strings.Builder
	err := filepath.Walk(dir, func(p string, fi os.FileInfo, err error) error {
		if err != nil || strings.HasSuffix(p, "-shm") {
			return err
		}
		var b []byte
		if fi.Mode().IsRegular() {
			if b, err = os.ReadFile(p); err != nil {
				return err
			}
		}
		fmt.Fprintf(&out, "%s %s %d %s %x\n", p, fi.Mode(), fi.Size(), fi.ModTime(), sha256.Sum256(b))
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	return out.String()
}

func TestExpire(t *testing.T) {
	s, vols := setUp(t)
	now := time.Date(2026, 12, 23, 12, 0, 0, 0, time.UTC)
	s.Now = func() time.Time { return now }
	add := func(age time.Duration, service string) string {
		at := now.Add(-age)
		s.Now = func() time.Time { return at }
		m, err := s.Take(Meta{Service: service, Deploy: at.Format("20060102T150405Z") + "-0123abcd", Volumes: vols[:1]})
		if err != nil {
			t.Fatal(err)
		}
		s.Now = func() time.Time { return now }
		return m.ID
	}
	const day = 24 * time.Hour
	keepA, keepB, third := add(time.Hour, "notes"), add(day, "notes"), add(2*day, "notes")
	other, old, damaged := add(6*day, "wiki"), add(8*day, "forms"), add(9*day, "plans")
	if err := os.WriteFile(filepath.Join(s.Root, damaged, "meta.json"), []byte("{"), 0o600); err != nil {
		t.Fatal(err)
	}
	gone, err := s.Expire(7*day, 2, nil)
	if err != nil {
		t.Fatal(err)
	}
	if got := fmt.Sprint(len(gone)); got != "3" {
		t.Fatalf("removed %v", gone)
	}
	for id, want := range map[string]bool{keepA: true, keepB: true, other: true, third: false, old: false, damaged: false} {
		if _, err := os.Stat(filepath.Join(s.Root, id)); (err == nil) != want {
			t.Errorf("%s: kept %v, want %v", id, err == nil, want)
		}
	}
}

func TestUsable(t *testing.T) {
	s, vols := setUp(t)
	if why := s.Usable(vols[0], []string{"/", "/proc"}); why != "" {
		t.Fatal(why)
	}
	for _, m := range []string{vols[0].Path, vols[0].Path + "/uploads"} {
		if s.Usable(vols[0], []string{m}) == "" {
			t.Errorf("a mount at %s was accepted", m)
		}
	}
	link := filepath.Join(t.TempDir(), "link")
	if err := os.Symlink(vols[0].Path, link); err != nil {
		t.Fatal(err)
	}
	if s.Usable(Volume{Name: "l", Path: link}, nil) == "" {
		t.Error("a link was accepted")
	}
}

func TestTheHelperCannotFillMemory(t *testing.T) {
	out := &limited{max: 1 << 10}
	cmd := exec.Command("/usr/bin/python3", "-I", "-c", "print('x' * (1 << 20))")
	cmd.Stdout = out
	if err := cmd.Run(); err == nil || out.buf.Len() > out.max {
		t.Fatalf("%d bytes were kept: %v", out.buf.Len(), err)
	}
}
