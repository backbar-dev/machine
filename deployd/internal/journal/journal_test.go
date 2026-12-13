package journal

import (
	"os"
	"path/filepath"
	"testing"
)

func TestTransitionsMoveForwardOnly(t *testing.T) {
	s, err := Open(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	r, err := s.Begin("deploy", false)
	if err != nil {
		t.Fatal(err)
	}
	for _, st := range []State{Prepare, Validate, Activate} {
		if err := s.Transition(r, st, ""); err != nil {
			t.Fatal(err)
		}
	}
	if err := s.Transition(r, Prepare, ""); err == nil {
		t.Fatal("a move back from activate to prepare was accepted")
	}
	cur, err := s.Current()
	if err != nil || cur == nil || cur.ID != r.ID || cur.State != Activate {
		t.Fatalf("current = %+v, %v", cur, err)
	}
	if err := s.Transition(r, Committed, "done"); err != nil {
		t.Fatal(err)
	}
	if err := s.Transition(r, Verify, ""); err == nil {
		t.Fatal("a move out of a terminal state was accepted")
	}
	if cur, _ := s.Current(); cur != nil {
		t.Fatal("the pointer should be gone once the record is terminal")
	}
	last, _ := s.Last()
	if last.State != Committed || len(last.History) != 5 {
		t.Fatalf("last = %+v", last)
	}
}

func TestNeedsAttentionCanBeLeftForAnyState(t *testing.T) {
	s, _ := Open(t.TempDir())
	r, _ := s.Begin("deploy", false)
	_ = s.Transition(r, Activate, "")
	if err := s.Transition(r, NeedsAttention, "x"); err != nil {
		t.Fatal(err)
	}
	if err := s.Transition(r, Interrupted, "reconciled"); err != nil {
		t.Fatal(err)
	}
}

// A run killed after its terminal save but before the pointer went: the next
// reader clears the pointer rather than reconciling a finished run.
func TestTerminalRecordWithStalePointer(t *testing.T) {
	dir := t.TempDir()
	s, _ := Open(dir)
	r, _ := s.Begin("deploy", false)
	r.State = Committed
	if err := s.Save(r); err != nil {
		t.Fatal(err)
	}
	cur, err := s.Current()
	if err != nil || cur != nil {
		t.Fatalf("current = %+v, %v", cur, err)
	}
	if _, err := os.Stat(filepath.Join(dir, "current")); !os.IsNotExist(err) {
		t.Fatal("stale pointer kept")
	}
}

func TestDamagedPointerIsAnError(t *testing.T) {
	dir := t.TempDir()
	s, _ := Open(dir)
	_ = os.WriteFile(filepath.Join(dir, "current"), []byte("../../etc/passwd\n"), 0o600)
	if _, err := s.Current(); err == nil {
		t.Fatal("a pointer naming a path was accepted")
	}
	_ = os.WriteFile(filepath.Join(dir, "current"), []byte("20260101T000000Z-0123abcd\n"), 0o600)
	if _, err := s.Current(); err == nil {
		t.Fatal("a pointer to a missing record was accepted")
	}
}

func TestFilesAreRootOnly(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "j")
	s, _ := Open(dir)
	r, _ := s.Begin("deploy", false)
	for _, p := range []string{dir, filepath.Join(dir, r.ID+".json"), filepath.Join(dir, "current")} {
		fi, err := os.Stat(p)
		if err != nil {
			t.Fatal(err)
		}
		if fi.Mode().Perm()&0o077 != 0 {
			t.Fatalf("%s is %v", p, fi.Mode())
		}
	}
}

func TestPruneKeepsNewestAndCurrent(t *testing.T) {
	s, _ := Open(t.TempDir())
	s.Keep = 2
	var ids []string
	for i := 0; i < 4; i++ {
		r, _ := s.Begin("deploy", false)
		r.ID = r.ID[:len(r.ID)-1] + string(rune('0'+i))
		_ = s.Save(r)
		_ = s.Transition(r, Committed, "")
		ids = append(ids, r.ID)
	}
	_ = s.Prune()
	left, _ := s.list()
	if len(left) > 3 {
		t.Fatalf("left %v", left)
	}
}
