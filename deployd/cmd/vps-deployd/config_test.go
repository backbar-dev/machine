//go:build linux

package main

import (
	"os"
	"path/filepath"
	"testing"
	"time"
)

// A snapshot is kept no longer than the server keeps its longest backup.
func TestBackupAge(t *testing.T) {
	const day = 24 * time.Hour
	for text, want := range map[string]time.Duration{
		"":               0,
		"BACKUP_X=1\n":   0,
		"KEEP_DAILY=3\n": 3 * day,
		"KEEP_DAILY=\"3\"\nKEEP_WEEKLY=2\nKEEP_MONTHLY=0\n": 14 * day,
		"KEEP_DAILY=0\nKEEP_MONTHLY=1\n":                    31 * day,
		"KEEP_DAILY=many\n":                                 0,
	} {
		p := filepath.Join(t.TempDir(), "backup.env")
		if err := os.WriteFile(p, []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
		if got := backupAge(p); got != want {
			t.Errorf("%q: %v, want %v", text, got, want)
		}
	}
	if got := backupAge(filepath.Join(t.TempDir(), "none")); got != 0 {
		t.Errorf("no file: %v", got)
	}
}
