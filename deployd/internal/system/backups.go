//go:build linux

package system

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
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
	Own string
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
		found, err := b.list(own)
		return own, found, "", err
	}
	if part {
		return "", nil, "its backup does not hold exactly the volumes that the app writes to", nil
	}
	return "", nil, "this server makes no backup of its volumes", nil
}

func (b *Backups) list(name string) ([]engine.Backup, error) {
	out, err := (&Runner{}).Output(5*time.Minute, "/", nil, b.Restore, "--service", name, "--list", "--json")
	if err != nil {
		return nil, err
	}
	return parseBackups(out)
}

// parseBackups reads restic's list of snapshots. The time of a backup is that of
// its run, which its tag gives, as in restore.sh's own list.
func parseBackups(out []byte) ([]engine.Backup, error) {
	var all []struct {
		ID   string    `json:"id"`
		Time time.Time `json:"time"`
		Tags []string  `json:"tags"`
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

func (b *Backups) Place(name, id string) error {
	if !backupRe.MatchString(name) || !resticRe.MatchString(id) {
		return fmt.Errorf("bad backup name")
	}
	if err := b.Forget(); err != nil {
		return err
	}
	if err := os.MkdirAll(b.Own, 0o700); err != nil {
		return err
	}
	at := func(n string) string { return filepath.Join(b.Own, n) }
	err := b.R.Stream(3*time.Hour, "/", []string{
		"RESTORE_NO_CONFIRM=true",
		"RESTORE_DEPLOY_LOCK=" + at("deploy.lock"), "BACKUP_LOCK=" + at("backup.lock"),
		"RESTORE_UNFINISHED_DIR=" + at("unfinished"), "RESTORE_ENGINE_JOURNAL=" + at("journal"), "RESTORE_STAGING_DIR=" + at("staging"),
	}, nil, b.Restore, "--service", name, "--component", "@files", "--snapshot", id)
	if err != nil {
		return fmt.Errorf("restore.sh did not restore the backup, and the lines above say why: %w", err)
	}
	return b.Forget()
}

func (b *Backups) Forget() error { return os.RemoveAll(b.Own) }
