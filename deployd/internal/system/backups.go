//go:build linux

package system

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"syscall"
	"time"

	"github.com/backbar-dev/machine/deployd/internal/engine"
)

// Backups reads and restores the server's backups with the backup role's
// restore.sh, which knows the repository, its keys and its rules.
type Backups struct {
	R        *Runner
	Restore  string // /opt/backup/restore.sh
	Services string // /etc/restic/services, one file for each service
	// Own is the engine's folder for restore.sh's record, staged files and locks.
	// The engine holds the real locks itself. Its journal is the record of a
	// restore that was cut short, so restore.sh's own record stops no deploy.
	// Its deploy.lock is held by each restore.sh that is at work, and is never
	// deleted.
	Own string
	// Copies is where backup.sh puts its copies of SQLite databases, in a folder
	// for each service. A backup holds that folder beside the app's own.
	Copies string
	Gate   string // /usr/local/sbin/vps-restore-gate
}

var (
	settingRe = regexp.MustCompile(`^(SERVICE_NAME|BACKUP_PATHS|BACKUP_DUMPS|DB_NAME|SQLITE_REQUIRED)=(.*)$`)
	backupRe  = regexp.MustCompile(`^[A-Za-z0-9_][A-Za-z0-9._-]*$`)
	resticRe  = regexp.MustCompile(`^[0-9a-f]{64}$`)
	runRe     = regexp.MustCompile(`^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$`)
)

// settings reads the few plain settings of a service file that say what its
// backup holds. The file is never run here.
func settings(b []byte) map[string]string {
	out := map[string]string{}
	for _, l := range strings.Split(string(b), "\n") {
		if m := settingRe.FindStringSubmatch(strings.TrimSpace(l)); m != nil {
			out[m[1]] = strings.Trim(m[2], `"'`)
		}
	}
	return out
}

func real(p string) string {
	if r, err := filepath.EvalSymlinks(p); err == nil {
		return r
	}
	return filepath.Clean(p)
}

func realSet(paths []string) []string {
	var out []string
	for _, p := range paths {
		if p != "" {
			out = append(out, real(p))
		}
	}
	slices.Sort(out)
	return slices.Compact(out)
}

func (b *Backups) List(folders []string) (name string, found []engine.Backup, why string, err error) {
	files, err := filepath.Glob(filepath.Join(b.Services, "*.env"))
	if err != nil {
		return "", nil, "", err
	}
	want, part := realSet(folders), false
	for _, f := range files {
		text, err := os.ReadFile(f)
		if errors.Is(err, fs.ErrNotExist) {
			continue
		}
		if err != nil {
			return "", nil, "", err
		}
		s := settings(text)
		has := realSet(strings.Split(s["BACKUP_PATHS"], ":"))
		if !slices.Equal(has, want) {
			part = part || slices.ContainsFunc(has, func(p string) bool {
				return slices.ContainsFunc(want, func(w string) bool { return p == w || strings.HasPrefix(p, w+"/") || strings.HasPrefix(w, p+"/") })
			})
			continue
		}
		own := strings.TrimSuffix(filepath.Base(f), ".env")
		switch {
		case !backupRe.MatchString(own) || s["SERVICE_NAME"] != own:
			return "", nil, "its backup settings, " + f + ", name another service", nil
		case s["DB_NAME"] != "" || s["BACKUP_DUMPS"] != "":
			return "", nil, "its backup also holds a PostgreSQL database", nil
		case s["SQLITE_REQUIRED"] == "":
			// restore.sh takes an older snapshot only for a plan with one.
			return "", nil, "its backup settings name no folder with a required SQLite database, so restore.sh restores only the latest backup", nil
		}
		found, err := b.list(own, want)
		return own, found, "", err
	}
	if part {
		return "", nil, "its backup does not hold exactly the volumes that the app writes to", nil
	}
	return "", nil, "this server makes no backup of its volumes", nil
}

func (b *Backups) list(name string, want []string) ([]engine.Backup, error) {
	out, err := (&Runner{}).Output(5*time.Minute, "/", nil, b.Restore, "--service", name, "--list", "--json")
	if err != nil {
		return nil, err
	}
	return parseBackups(out, want, filepath.Join(b.Copies, name))
}

// parseBackups reads restic's list of snapshots. The time of a backup is that of
// its run, which its tag gives, as in restore.sh's own list. want are the app's
// folders, and copies is the one with the SQLite copies: a backup from when the
// app's folders were others would be restored in part, or over another app.
func parseBackups(out []byte, want []string, copies string) ([]engine.Backup, error) {
	var all []struct {
		ID    string    `json:"id"`
		Time  time.Time `json:"time"`
		Tags  []string  `json:"tags"`
		Paths []string  `json:"paths"`
	}
	if err := json.Unmarshal(bytes.TrimSpace(out), &all); err != nil {
		return nil, fmt.Errorf("restic's list of snapshots could not be read: %w", err)
	}
	var found []engine.Backup
	for _, s := range all {
		if !resticRe.MatchString(s.ID) {
			return nil, fmt.Errorf("restic's list has a snapshot with no full ID")
		}
		x := engine.Backup{ID: s.ID, Taken: s.Time}
		has := slices.DeleteFunc(realSet(s.Paths), func(p string) bool { return p == real(copies) })
		x.Other = !slices.Equal(has, want)
		for _, t := range s.Tags {
			switch k, v, _ := strings.Cut(t, "="); {
			case k == "backbar.image":
				x.Image = v
			case k == "backbar.data":
				x.Data = v
			case runRe.MatchString(t):
				if at, err := time.Parse(time.RFC3339, t); err == nil {
					x.Taken = at
				}
			}
		}
		found = append(found, x)
	}
	return found, nil
}

func (b *Backups) at(n string) string { return filepath.Join(b.Own, n) }

// script runs restore.sh for one backup. Its fifth argument is the step.
func (b *Backups) script(name, id, step string) error {
	if !backupRe.MatchString(name) || !resticRe.MatchString(id) {
		return fmt.Errorf("bad backup name")
	}
	err := b.R.StreamAll(3*time.Hour, "/", []string{
		"RESTORE_NO_CONFIRM=true",
		"RESTORE_DEPLOY_LOCK=" + b.at("deploy.lock"), "BACKUP_LOCK=" + b.at("backup.lock"),
		"RESTORE_UNFINISHED_DIR=" + b.at("unfinished"), "RESTORE_ENGINE_JOURNAL=" + b.at("journal"), "RESTORE_STAGING_DIR=" + b.at("staging"),
	}, b.Restore, "--service", name, "--component", "@files", "--snapshot", id, step)
	if err != nil {
		return fmt.Errorf("restore.sh did not restore the backup, and the lines above say why: %w", err)
	}
	return nil
}

func (b *Backups) Stage(name, id string) error {
	release, err := b.Quiet(0)
	if err != nil {
		return err
	}
	release()
	return b.script(name, id, "--stage")
}

func (b *Backups) Staged(name, id string) bool {
	text, err := os.ReadFile(b.at("staging.read"))
	return err == nil && strings.HasPrefix(string(text), id+"\n")
}

func (b *Backups) Place(name, id string) error { return b.script(name, id, "--staged") }

func (b *Backups) Quiet(wait time.Duration) (func(), error) {
	if err := os.MkdirAll(b.Own, 0o700); err != nil {
		return nil, err
	}
	f, err := os.OpenFile(b.at("deploy.lock"), os.O_CREATE|os.O_RDWR|syscall.O_CLOEXEC, 0o600)
	if err != nil {
		return nil, err
	}
	for until := time.Now().Add(wait); ; time.Sleep(200 * time.Millisecond) {
		if err = syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err == nil {
			break
		}
		if !errors.Is(err, syscall.EWOULDBLOCK) || time.Now().After(until) {
			f.Close()
			return nil, fmt.Errorf("an earlier restore of a backup is still at work: %w", err)
		}
	}
	ents, err := os.ReadDir(b.Own)
	for _, e := range ents {
		if e.Name() != "deploy.lock" {
			err = errors.Join(err, os.RemoveAll(b.at(e.Name())))
		}
	}
	if err != nil {
		f.Close()
		return nil, err
	}
	return func() { f.Close() }, nil
}

func (b *Backups) Expire(maxAge time.Duration) error {
	for _, n := range []string{"staging.read", "staging"} {
		if i, err := os.Stat(b.at(n)); err == nil {
			if time.Since(i.ModTime()) < maxAge {
				return nil
			}
			release, err := b.Quiet(0)
			if err == nil {
				release()
			}
			return err
		}
	}
	return nil
}

func (b *Backups) Unfinished() (string, error) {
	var said bytes.Buffer
	_, err := (&Runner{Out: &said}).Output(time.Minute, "/", nil, b.Gate)
	var code *exec.ExitError
	if errors.As(err, &code) && code.ExitCode() == engine.ExitLockTimeout {
		return strings.TrimSpace(said.String()), nil
	}
	return "", err
}
