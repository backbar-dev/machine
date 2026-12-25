package snapshot

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// An app changes a folder for a link, and back, while its volume is copied.
// Nothing outside the volume is read into the copy or written to.
func TestTheCopyStaysInsideTheVolume(t *testing.T) {
	dir := t.TempDir()
	vol, outside := filepath.Join(dir, "vol"), filepath.Join(dir, "outside")
	for _, d := range []string{filepath.Join(vol, "a"), outside} {
		if err := os.MkdirAll(d, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	sql(t, filepath.Join(vol, "a", "file"), "CREATE TABLE t(v); INSERT INTO t VALUES ('inside')")
	if err := os.WriteFile(filepath.Join(outside, "file"), []byte("outside"), 0o600); err != nil {
		t.Fatal(err)
	}
	before := listing(t, outside)
	stop, done := make(chan struct{}), make(chan struct{})
	go func() {
		defer close(done)
		a, b := filepath.Join(vol, "a"), filepath.Join(vol, "b")
		for {
			select {
			case <-stop:
				return
			default:
			}
			_ = os.Rename(a, b)
			_ = os.Symlink(outside, a)
			_ = os.Remove(a)
			_ = os.Rename(b, a)
		}
	}()
	for i := 0; i < 300; i++ {
		to := filepath.Join(dir, "copy")
		_ = copyLive(vol, to) // it may refuse, and must not go outside
		_ = filepath.Walk(to, func(p string, fi os.FileInfo, err error) error {
			if err == nil && fi.Mode().IsRegular() {
				if b, _ := os.ReadFile(p); string(b) == "outside" {
					t.Errorf("%s came from outside the volume", p)
				}
			}
			return nil
		})
		if err := os.RemoveAll(to); err != nil {
			t.Fatal(err)
		}
	}
	close(stop)
	<-done
	if got := listing(t, outside); got != before {
		t.Fatalf("a file outside the volume changed:\n%s\n%s", before, got)
	}
}

// Links in the finished copy, and in a volume at rest, are never followed.
func TestLinksAreNotFollowed(t *testing.T) {
	s, vols := setUp(t)
	outside := filepath.Join(t.TempDir(), "db")
	sql(t, outside, "CREATE TABLE t(v); INSERT INTO t VALUES (1)")
	for n, to := range map[string]string{"away": filepath.Dir(outside), "away.db": outside} {
		if err := os.Symlink(to, filepath.Join(vols[0].Path, n)); err != nil {
			t.Fatal(err)
		}
	}
	before := listing(t, filepath.Dir(outside))
	w, err := s.Rehearsal(deploy, "notes", vols)
	if err != nil {
		t.Fatal(err)
	}
	if l, err := os.Readlink(filepath.Join(w.Volumes[0].Path, "away")); err != nil || l != filepath.Dir(outside) {
		t.Fatalf("the link was not copied as a link: %q %v", l, err)
	}
	// The new version puts a link where a database was.
	db := filepath.Join(w.Volumes[0].Path, "app.db")
	if os.Remove(db) != nil || os.Symlink(outside, db) != nil {
		t.Fatal("no link")
	}
	c, err := w.Changes()
	if err != nil || len(c.Changes) != 1 || c.Changes[0].Table != "t" || c.Changes[0].Removed != 1 {
		t.Fatalf("%+v %v", c, err)
	}
	if got := listing(t, filepath.Dir(outside)); got != before {
		t.Fatal("a file outside the volume changed")
	}
}

// A writer keeps two tables equal, in one transaction each time. Every copy
// must hold them equal and be sound, whatever the moment.
func TestALiveDatabaseIsCopiedInOneState(t *testing.T) {
	for _, mode := range []string{"WAL", "DELETE", "TRUNCATE", "PERSIST"} {
		t.Run(mode, func(t *testing.T) {
			dir := t.TempDir()
			vol := filepath.Join(dir, "vol")
			if err := os.Mkdir(vol, 0o700); err != nil {
				t.Fatal(err)
			}
			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			w := exec.CommandContext(ctx, "/usr/bin/python3", "-I", "-u", "-c", `import sqlite3,sys
db=sqlite3.connect(sys.argv[1],isolation_level=None,timeout=30); db.execute("PRAGMA journal_mode="+sys.argv[2])
db.execute("PRAGMA synchronous=OFF"); db.execute("PRAGMA wal_autocheckpoint=20")
db.executescript("CREATE TABLE a(v); CREATE TABLE b(v);")
print("ready")
while True:
    db.execute("BEGIN IMMEDIATE")
    for t in "ab":
        db.execute(f"INSERT INTO {t} VALUES (randomblob(3000))")
    db.execute("DELETE FROM a WHERE rowid < (SELECT max(rowid) FROM a) - 200")
    db.execute("DELETE FROM b WHERE rowid < (SELECT max(rowid) FROM b) - 200")
    db.execute("COMMIT")`, filepath.Join(vol, "app.db"), mode)
			out, err := w.StdoutPipe()
			if err != nil {
				t.Fatal(err)
			}
			if err := w.Start(); err != nil {
				t.Fatal(err)
			}
			if _, err := out.Read(make([]byte, 8)); err != nil {
				t.Fatal(err)
			}
			time.Sleep(200 * time.Millisecond)
			seen := map[string]bool{}
			for i := 0; i < 40; i++ {
				to := filepath.Join(dir, "copy")
				if err := copyLive(vol, to); err != nil {
					t.Fatalf("copy %d: %v", i, err)
				}
				db := filepath.Join(to, "app.db")
				if got := read(t, db, "PRAGMA integrity_check"); got != "ok" {
					t.Fatalf("copy %d: %s", i, got)
				}
				if got := read(t, db, "SELECT (SELECT max(rowid) FROM a) = (SELECT max(rowid) FROM b)"); got != "1" {
					t.Fatalf("copy %d holds half a commit", i)
				}
				seen[read(t, db, "SELECT max(rowid) FROM a")] = true
				if err := os.RemoveAll(to); err != nil {
					t.Fatal(err)
				}
			}
			if len(seen) < 10 {
				t.Fatalf("the app stood still while it was copied: %d states", len(seen))
			}
			cancel()
			_ = w.Wait()
		})
	}
}

// The error of a file in the volume does not carry the file's name.
func TestAnErrorDoesNotNameAFile(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root can read every file")
	}
	s, vols := setUp(t)
	if err := os.WriteFile(filepath.Join(vols[0].Path, "secret-name"), []byte("x"), 0); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Rehearsal(deploy, "notes", vols); err == nil || strings.Contains(err.Error(), "secret-name") {
		t.Fatalf("%v", err)
	}
}
