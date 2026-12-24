//go:build linux

package system

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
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
	copies := filepath.Join(dir, "sqlite")
	answer := `[{"id":"` + id + `","paths":["` + data + `","` + copies + `/notes"],"time":"2026-12-24T14:03:09.5+11:00","tags":["notes-files","2026-12-24T03:00:00Z","backbar.image=` + image + `","backbar.data=` + form + `"]}]`
	if err := os.WriteFile(script, []byte("#!/bin/sh\necho \"$*\" >> "+dir+"/calls\n[ \"$3\" = --list ] && echo '"+answer+"' && exit 0\nenv | grep ^RESTORE_\nenv | grep ^BACKUP_LOCK\nmkdir -p \"$RESTORE_UNFINISHED_DIR\"\n[ \"$7\" != --stage ] || echo \"$6\" > \"$RESTORE_STAGING_DIR.read\"\n[ ! -e "+dir+"/fails ]\n"), 0o700); err != nil {
		t.Fatal(err)
	}
	var log strings.Builder
	b := &Backups{R: &Runner{Out: &log}, Restore: script, Services: filepath.Join(dir, "services"), Own: filepath.Join(dir, "own"), Copies: copies, Gate: filepath.Join(dir, "gate")}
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
	if f := found[0]; f.ID != id || f.Image != image || f.Data != form || f.Taken.UTC().Format("15:04:05") != "03:00:00" || f.Other {
		t.Fatalf("%+v", f)
	}
	if b.Staged(name, id) {
		t.Fatal("nothing has been read yet")
	}
	if err := b.Stage(name, id); err != nil || !b.Staged(name, id) || b.Staged(name, strings.Repeat("cd", 32)) {
		t.Fatalf("%v %s", err, log.String())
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
	if !strings.HasSuffix(string(calls), "--service notes --component @files --snapshot "+id+" --staged\n") {
		t.Fatalf("%s", calls)
	}
	if err := os.WriteFile(dir+"/fails", nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := b.Place(name, id); err == nil {
		t.Fatal("a failed restore.sh passed")
	}
	release, err := b.Quiet(0)
	if err != nil {
		t.Fatal(err)
	}
	if left, _ := os.ReadDir(b.Own); len(left) != 1 || left[0].Name() != "deploy.lock" {
		t.Fatalf("something was left: %v", left)
	}
	if _, err := b.Quiet(0); err == nil {
		t.Fatal("the lock was taken twice")
	}
	release()
	for _, c := range []struct {
		paths string
		other bool
	}{
		{data, false},
		{data + `","` + other, true},
		{copies + `/notes`, true},
		{data + `/uploads`, true},
		{data + `","` + copies + `/other`, true},
	} {
		found, err := parseBackups([]byte(`[{"id":"`+id+`","paths":["`+c.paths+`"]}]`), realSet([]string{data}), copies+"/notes")
		if err != nil || found[0].Other != c.other {
			t.Fatalf("%s: %+v %v", c.paths, found, err)
		}
	}
	for text, want := range map[string]string{"exit 0": "", "echo not finished >&2; exit 75": "not finished"} {
		if err := os.WriteFile(b.Gate, []byte("#!/bin/sh\n"+text+"\n"), 0o700); err != nil {
			t.Fatal(err)
		}
		if says, err := b.Unfinished(); err != nil || says != want {
			t.Fatalf("%q %v", says, err)
		}
	}
	if err := os.Remove(b.Gate); err != nil {
		t.Fatal(err)
	}
	if _, err := b.Unfinished(); err == nil {
		t.Fatal("a missing gate passed")
	}
	if _, err := parseBackups([]byte(`[{"id":"short"}]`), nil, ""); err == nil {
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

func TestPlaceHelper(t *testing.T) {
	own := os.Getenv("PLACE_HELPER")
	if own == "" {
		t.Skip("run by TestOnlyTheEngineIsKilled")
	}
	b := &Backups{R: &Runner{Out: os.Stderr}, Restore: filepath.Join(own, "../restore.sh"), Own: own}
	_ = b.Place("notes", strings.Repeat("ab", 32))
}

// A restore.sh that outlives its engine still holds its lock, so nothing goes
// back until it has ended.
func TestOnlyTheEngineIsKilled(t *testing.T) {
	dir := t.TempDir()
	own := filepath.Join(dir, "own")
	if err := os.MkdirAll(own, 0o700); err != nil {
		t.Fatal(err)
	}
	script := "#!/bin/sh\nexec 6>>\"$RESTORE_DEPLOY_LOCK\"\nflock -n 6 || exit 1\ntouch " + dir + "/began\nsleep 2\necho placed > " + dir + "/data\n"
	if err := os.WriteFile(filepath.Join(dir, "restore.sh"), []byte(script), 0o700); err != nil {
		t.Fatal(err)
	}
	cmd := exec.Command(os.Args[0], "-test.run", "^TestPlaceHelper$")
	cmd.Env = append(os.Environ(), "PLACE_HELPER="+own)
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	for i := 0; ; i++ {
		if _, err := os.Stat(dir + "/began"); err == nil {
			break
		}
		if i > 100 {
			t.Fatal("restore.sh did not begin")
		}
		time.Sleep(50 * time.Millisecond)
	}
	if err := cmd.Process.Kill(); err != nil {
		t.Fatal(err)
	}
	_ = cmd.Wait()
	b := &Backups{Own: own}
	if _, err := b.Quiet(0); err == nil {
		t.Fatal("the restore.sh that lived on was not seen")
	}
	release, err := b.Quiet(10 * time.Second)
	if err != nil {
		t.Fatal(err)
	}
	defer release()
	if _, err := os.Stat(dir + "/data"); err != nil {
		t.Fatal("the lock was given while restore.sh was at work")
	}
}

func TestAtTheLimitEverythingEnds(t *testing.T) {
	dir := t.TempDir()
	r := &Runner{Out: os.Stderr}
	if err := r.StreamAll(500*time.Millisecond, "/", nil, "/bin/sh", "-c", "(sleep 2; touch "+dir+"/late) & wait"); err == nil {
		t.Fatal("the limit passed")
	}
	time.Sleep(2500 * time.Millisecond)
	if _, err := os.Stat(dir + "/late"); err == nil {
		t.Fatal("a child lived on")
	}
}
