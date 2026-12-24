//go:build linux

package system

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestBackupsOfExactlyTheAppsFolders(t *testing.T) {
	dir := t.TempDir()
	data, other := filepath.Join(dir, "volumes/deploy_notes/_data"), filepath.Join(dir, "volumes/deploy_other/_data")
	for _, d := range []string{data, other, filepath.Join(dir, "services")} {
		if err := os.MkdirAll(d, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	id, image, form := strings.Repeat("ab", 32), "example.org/notes@sha256:"+strings.Repeat("1", 64), "sha256:"+strings.Repeat("2", 64)
	script := filepath.Join(dir, "restore.sh")
	answer := `[{"id":"` + id + `","time":"2026-12-24T14:03:09.5+11:00","tags":["notes-files","2026-12-24T03:00:00Z","backbar.image=` + image + `","backbar.data=` + form + `"]}]`
	if err := os.WriteFile(script, []byte("#!/bin/sh\necho \"$*\" >> "+dir+"/calls\n[ \"$3\" = --list ] && echo '"+answer+"' && exit 0\nenv | grep ^RESTORE_\nenv | grep ^BACKUP_LOCK\nmkdir -p \"$RESTORE_UNFINISHED_DIR\"\n[ ! -e "+dir+"/fails ]\n"), 0o700); err != nil {
		t.Fatal(err)
	}
	var log strings.Builder
	b := &Backups{R: &Runner{Out: &log}, Restore: script, Services: filepath.Join(dir, "services"), Own: filepath.Join(dir, "own")}
	set := func(text string) {
		t.Helper()
		if err := os.WriteFile(filepath.Join(dir, "services/notes.env"), []byte("# a plan\n"+text), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	plan := "SERVICE_NAME=notes\nBACKUP_PATHS=" + data + "\nSQLITE_REQUIRED=" + data + "\n"
	for _, c := range []struct{ name, text, why string }{
		{"no backup", "SERVICE_NAME=notes\n", "makes no backup"},
		{"another folder as well", strings.Replace(plan, "_data\nSQL", "_data:"+other+"\nSQL", 1), "not hold exactly the volumes"},
		{"a folder inside", strings.Replace(plan, "_data\nSQL", "_data/uploads\nSQL", 1), "not hold exactly the volumes"},
		{"PostgreSQL", plan + "BACKUP_DUMPS=postgres:db:u:d\n", "PostgreSQL"},
		{"no required SQLite", strings.Replace(plan, "SQLITE_REQUIRED="+data, "", 1), "only the latest backup"},
		{"another name", strings.Replace(plan, "=notes", "=other", 1), "name another service"},
	} {
		set(c.text)
		if name, found, why, err := b.List([]string{data}); err != nil || name != "" || found != nil || !strings.Contains(why, c.why) {
			t.Fatalf("%s: %q %v %q %v", c.name, name, found, why, err)
		}
	}
	set(plan)
	name, found, why, err := b.List([]string{data})
	if err != nil || name != "notes" || why != "" || len(found) != 1 {
		t.Fatalf("%q %v %q %v", name, found, why, err)
	}
	if f := found[0]; f.ID != id || f.Image != image || f.Data != form || f.Taken.UTC().Format("15:04:05") != "03:00:00" {
		t.Fatalf("%+v", f)
	}
	if err := b.Place(name, id); err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{"RESTORE_NO_CONFIRM=true", "RESTORE_UNFINISHED_DIR=" + dir + "/own/unfinished", "RESTORE_STAGING_DIR=" + dir + "/own/staging", "RESTORE_ENGINE_JOURNAL=" + dir + "/own/journal",
		"RESTORE_DEPLOY_LOCK=" + dir + "/own/deploy.lock", "BACKUP_LOCK=" + dir + "/own/backup.lock"} {
		if !strings.Contains(log.String(), want) {
			t.Fatalf("restore.sh was not given %s:\n%s", want, log.String())
		}
	}
	calls, _ := os.ReadFile(dir + "/calls")
	if !strings.HasSuffix(string(calls), "--service notes --component @files --snapshot "+id+"\n") {
		t.Fatalf("%s", calls)
	}
	if err := os.WriteFile(dir+"/fails", nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := b.Place(name, id); err == nil {
		t.Fatal("a failed restore.sh passed")
	}
	if err := b.Forget(); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(b.Own); !os.IsNotExist(err) {
		t.Fatalf("something was left: %v", err)
	}
	if _, err := parseBackups([]byte(`[{"id":"short"}]`)); err == nil {
		t.Fatal("a short ID was taken")
	}
}

// The names that Place gives restore.sh are the ones that it reads.
func TestRestoreShReadsWhatPlaceSets(t *testing.T) {
	b, err := os.ReadFile("../../../ansible/roles/backup/files/restore.sh")
	if err != nil {
		t.Fatal(err)
	}
	for _, n := range []string{"RESTORE_NO_CONFIRM", "RESTORE_DEPLOY_LOCK", "BACKUP_LOCK", "RESTORE_UNFINISHED_DIR", "RESTORE_STAGING_DIR", "RESTORE_ENGINE_JOURNAL"} {
		if !strings.Contains(string(b), "${"+n+":-") {
			t.Fatalf("restore.sh does not read %s", n)
		}
	}
}
