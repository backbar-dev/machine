package fake

import (
	"bytes"
	"encoding/json"
	"fmt"
	"maps"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"sort"
	"strings"
	"time"

	"github.com/backbar-dev/machine/deployd/internal/engine"
	"github.com/backbar-dev/machine/deployd/internal/plan"
)

// App is what an image does to its data. The data is a real SQLite file in a
// real folder, so what a test finds afterwards is what an app would find.
type App struct {
	Labels map[string]string `json:"labels,omitempty"`
	// Version is the data definition the image works with, kept in
	// user_version. A file from a later one makes the app refuse to start.
	Version int `json:"version"`
	// Migrate is the SQL that brings the version before to this one.
	Migrate string `json:"migrate,omitempty"`
	// Upload removes or adds a file beside the database: "-name" or "+name".
	// "!" damages the database.
	Upload string `json:"upload,omitempty"`
	// Fails: check-exits (after half its migration), check-hangs, copy-start
	// (an ordinary start on the copy), live-start (an ordinary start on the
	// live data).
	Fails string `json:"fails,omitempty"`
	// NoHealth: the image has no health check of its own.
	NoHealth bool `json:"no_health,omitempty"`
	// Health is the timing of its health check.
	Health plan.Health `json:"health,omitzero"`
	// ExitsAfterSec: the image has no healthcheck, and stops by itself this
	// long after it started.
	ExitsAfterSec int64 `json:"exits_after_sec,omitempty"`
	// HealthAfterSec: its healthcheck first answers this long after it started.
	HealthAfterSec int64 `json:"health_after_sec,omitempty"`
}

// DataState is the part of the host that holds apps' data.
type DataState struct {
	VolumeRoot string          `json:"volume_root,omitempty"`
	Apps       map[string]*App `json:"apps,omitempty"`
	Closed     map[string]bool `json:"closed,omitempty"`
	// Page is the page a closed service shows: paused, stopped, or alerted
	// when the stopped page says that an alert was sent.
	Page map[string]string `json:"page,omitempty"`
	// Acked are the saves the app has told somebody it has kept.
	Acked []string `json:"acked,omitempty"`
	// OpenedOn names each image that has started on the live data for people.
	OpenedOn []string `json:"opened_on,omitempty"`
	// Backup is a folder with the backup of the volume deploy_notes.
	Backup string `json:"backup,omitempty"`
	// Staged is the backup that has been read from the repository.
	Staged     string `json:"staged,omitempty"`
	BackupLock bool   `json:"-"`
}

// VolumePath is a volume's folder.
func (h *Host) VolumePath(name string) string { return filepath.Join(h.S.VolumeRoot, name, "_data") }

const appScript = `
import json, os, sqlite3, sys
folder, version, migrate, mode, save, upload = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6]
db = sqlite3.connect(os.path.join(folder, "app.db"), isolation_level=None)
db.execute("PRAGMA journal_mode=WAL")
have = db.execute("PRAGMA user_version").fetchone()[0]
if have > version:
    sys.exit(3)
if have < version:
    if mode == "half":
        db.execute(migrate.split(";")[0])
        os._exit(4)
    db.executescript("BEGIN;" + migrate + f";PRAGMA user_version={version};COMMIT;")
    if upload[:1] == "-":
        os.remove(os.path.join(folder, upload[1:]))
    elif upload[:1] == "+":
        open(os.path.join(folder, upload[1:]), "w").write("made by the update")
    elif upload == "!":
        root, size = db.execute("SELECT rootpage FROM sqlite_schema WHERE name='notes'").fetchone()[0], db.execute("PRAGMA page_size").fetchone()[0]
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db.close()
        with open(os.path.join(folder, "app.db"), "r+b") as f:
            f.seek((root - 1) * size)
            f.write(b"\xff" * 200)
        os._exit(0)
if save:
    db.execute("INSERT INTO saves(what) VALUES (?)", (save,))
# Killed rather than closed, so that a log is left as a crash leaves one.
os._exit(0)
`

// app runs an image's program against a folder once.
func (h *Host) app(image, folder, mode, save string) error {
	if folder == "" {
		return nil // it has no volume at /data, and would write to the test's own folder
	}
	a := h.S.Apps[image]
	cmd := exec.Command("/usr/bin/python3", "-I", "-c", appScript, folder, fmt.Sprint(a.Version), a.Migrate, mode, save, a.Upload)
	var b bytes.Buffer
	cmd.Stdout, cmd.Stderr = &b, &b
	if err := cmd.Run(); err != nil {
		return fmt.Errorf("%s: %w: %s", image, err, b.String())
	}
	return nil
}

func (h *Host) dataFolder(c *Ctr) (string, bool) {
	v, ok := c.Volumes["/data"]
	return h.VolumePath(v), ok && h.S.Apps[c.Image] != nil
}

// startApp is an ordinary start on the live data: it migrates, and its own
// jobs save something, which counts as kept from then on.
func (h *Host) startApp(c *Ctr) bool {
	c.StartedSec = h.S.ClockSec
	folder, ok := h.dataFolder(c)
	if !ok {
		return c.Ready
	}
	for _, o := range h.S.Containers {
		if o != c && o.Running && o.Volumes["/data"] == c.Volumes["/data"] {
			h.violate("%s and %s ran on the same live data", o.Name, c.Name)
		}
	}
	job := fmt.Sprintf("job-%d", len(h.S.Acked))
	if err := h.app(c.Image, folder, "", job); err != nil {
		h.violate("%s was started on live data it could not use: %v", c.Image, err)
		c.Ready = false
		return false
	}
	h.S.Acked = append(h.S.Acked, job)
	h.S.OpenedOn = append(h.S.OpenedOn, c.Image)
	c.Ready = c.Ready || !h.S.Fail["ready:"+c.Service]
	if h.S.Apps[c.Image].Fails == "live-start" {
		c.Ready = false
	}
	return c.Ready
}

// visit is a person saving something in the app, when its page is open.
func (h *Host) visit(service string) {
	c := h.S.Containers[ctrName(service)]
	if c == nil || !c.Running || !c.Ready || h.S.Closed[service] {
		return
	}
	folder, ok := h.dataFolder(c)
	if !ok {
		return
	}
	save := fmt.Sprintf("person-%d", len(h.S.Acked))
	if err := h.app(c.Image, folder, "", save); err != nil {
		h.violate("a person's save failed while the page was open: %v", err)
		return
	}
	h.S.Acked = append(h.S.Acked, save)
	h.Save()
}

// Rows reads the live database for a test.
func (h *Host) Rows(volume, query string) []string {
	cmd := exec.Command("/usr/bin/python3", "-I", "-c", `import json,sqlite3,sys
print(json.dumps([str(r[0]) for r in sqlite3.connect(sys.argv[1]).execute(sys.argv[2])]))`, filepath.Join(h.VolumePath(volume), "app.db"), query)
	out, err := cmd.Output()
	if err != nil {
		return []string{"error: " + err.Error()}
	}
	var rows []string
	_ = json.Unmarshal(out, &rows)
	return rows
}

type data Host

func (d *data) h() *Host { return (*Host)(d) }

func (d *data) Running(svc string) (engine.Running, bool, error) {
	c := d.S.Containers[ctrName(svc)]
	if c == nil {
		return engine.Running{}, false, nil
	}
	r := engine.Running{Container: c.Name, Image: c.Image, ImageID: d.S.ImageIDs[c.Image], Running: c.Running, ExitCode: c.ExitCode, NeverRan: c.NeverRan, Restart: c.Restart, Labels: map[string]string{}}
	if a := d.S.Apps[c.Image]; a != nil {
		r.Labels = a.Labels
	}
	for t, v := range c.Volumes {
		r.Mounts = append(r.Mounts, engine.Mounted{Type: "volume", Name: v, Source: d.h().VolumePath(v), Target: t, Plain: !d.S.Fail["odd-volume"]})
	}
	for t, at := range c.Binds {
		r.Mounts = append(r.Mounts, engine.Mounted{Type: "bind", Source: at, Target: t})
	}
	return r, true, nil
}

func (d *data) Users(volume string) ([]engine.Container, error) {
	var out []engine.Container
	for _, c := range d.S.Containers {
		for _, v := range c.Volumes {
			if v == volume {
				out = append(out, (*stack)(d).conv(c))
			}
		}
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Name < out[j].Name })
	return out, nil
}

func (d *data) Place(typ, source string) (engine.Mounted, bool, error) {
	m := engine.Mounted{Type: typ, Source: source}
	if typ == "volume" {
		m.Name, m.Source, m.Plain = source, d.h().VolumePath(source), !d.S.Fail["odd-volume"]
	}
	ents, _ := os.ReadDir(m.Source)
	return m, len(ents) > 0 || d.S.Fail["holds:"+source], nil
}

func (d *data) MountPoints() ([]string, error) { return []string{"/", "/proc"}, nil }

func (d *data) Halt(name string, _ time.Duration) error {
	c := d.S.Containers[name]
	if c == nil {
		return fmt.Errorf("no container %s", name)
	}
	if d.S.Fail["halt"] {
		return fmt.Errorf("the container did not stop")
	}
	c.Restart = "no"
	d.h().Save()
	c.Running = false
	d.h().logf("halt %s", name)
	if d.S.Fail["pruned"] { // Docker's weekly prune comes by during the pause
		delete(d.S.Containers, name)
	}
	d.h().Save()
	return nil
}

func (d *data) Resume(name, restart string) error {
	c := d.S.Containers[name]
	if c == nil {
		return fmt.Errorf("no container %s", name)
	}
	if d.S.Fail["resume"] && !c.Running { // starting one that runs changes nothing
		return fmt.Errorf("the container did not start")
	}
	c.Restart = restart
	if !c.Running {
		c.Running, c.Ready = true, true
		d.h().startApp(c)
	}
	d.h().logf("resume %s", name)
	d.h().Save()
	return nil
}

func (d *data) StartPrivate(p engine.PrivateRun) error {
	r := (*stack)(d).release(p.Dir)
	x := r.Services[p.Service]
	a := d.S.Apps[x.Image]
	check := p.Env["BACKBAR_PRIVATE_CHECK"] == "1"
	folder := d.h().VolumePath("deploy_" + x.Volumes["/data"])
	live := p.Replace == nil
	c := &Ctr{Name: p.Name, Service: p.Service, Image: x.Image, Running: true, Private: true, DeployID: p.Deploy}
	if live {
		if !check {
			d.h().violate("an ordinary start ran on the live data before the page opened")
		}
		if o := d.S.Containers[ctrName(p.Service)]; o != nil && o.Running {
			d.h().violate("the private check ran on live data that %s was using", o.Name)
		}
		c.Volumes = x.volumes()
	} else {
		folder = p.Replace["deploy_"+x.Volumes["/data"]]
		// The old version is serving, and people go on using it.
		d.h().visit(p.Service)
	}
	d.S.Containers[p.Name] = c
	c.HealthOn = p.Health
	d.h().logf("private %s check=%v live=%v", x.Image, check, live)
	if p.Health {
		d.h().logf("retries %d", p.Retries)
	}
	mode, save := "", ""
	if check && a.Fails == "check-exits" {
		mode = "half"
	}
	if !check {
		save = "job-on-the-copy"
	}
	if err := d.h().app(x.Image, folder, mode, save); err != nil {
		c.Running = false
	}
	c.Ready = !(check && a.Fails == "check-hangs") && !(!check && a.Fails == "copy-start") && !(live && a.Fails == "live-check")
	d.h().Save()
	return nil
}

func (d *data) ImageHealth(image string) (plan.Health, error) {
	a := d.S.Apps[image]
	if a == nil || a.NoHealth {
		return plan.Health{}, nil
	}
	h := a.Health
	h.Test = true
	return h, nil
}

func (d *data) AskPrivate(name, port, path string) engine.Probe {
	c := d.S.Containers[name]
	if c == nil || !c.Running || path != "/readyz" && path != "/" {
		return engine.Probe{Err: fmt.Errorf("no answer")}
	}
	if !c.Ready {
		return engine.Probe{Status: 503}
	}
	return engine.Probe{Status: 200}
}
func (d *data) KeepOutput(_, service string) (string, error) {
	return "/kept/" + service + ".log", nil
}
func (d *data) ExpireOutput(time.Duration) error { return nil }
func (d *data) Privates() ([]string, error) {
	var out []string
	for _, c := range d.S.Containers {
		if c.Private {
			out = append(out, c.Name)
		}
	}
	sort.Strings(out)
	return out, nil
}
func (d *data) BackupLock(time.Duration) (func(), error) {
	if d.S.Fail["backup-lock"] {
		return nil, fmt.Errorf("the backup lock was not free")
	}
	d.S.BackupLock = true
	return func() { d.S.BackupLock = false }, nil
}

type backups Host

// List has one backup, whose files are in the folder that Backup names.
func (b *backups) List([]string) (string, []engine.Backup, string, error) {
	if b.S.Fail["backup-list"] {
		return "", nil, "", fmt.Errorf("the repository did not answer")
	}
	if b.S.Backup == "" {
		return "", nil, "this server makes no backup of its volumes", nil
	}
	return "notes", []engine.Backup{{ID: strings.Repeat("c", 64), Taken: (*host)(b).Now().Add(-72 * time.Hour), Image: "notes@sha256:01", Data: Value("1"), Other: b.S.Fail["other-folders"]}}, "", nil
}

func (b *backups) Stage(name, id string) error {
	h := (*Host)(b)
	h.logf("stage %s %s", name, id[:8])
	if len(b.S.Closed) > 0 {
		h.violate("a backup was read from the repository while a page was closed")
	}
	if b.S.Fail["stage"] {
		return fmt.Errorf("the repository did not answer")
	}
	b.S.Staged = id
	h.Save()
	return nil
}

func (b *backups) Staged(_, id string) bool { return b.S.Staged == id }

func (b *backups) Place(name, id string) error {
	h := (*Host)(b)
	if !b.S.BackupLock {
		h.violate("a backup was put in place without the backup lock")
	}
	for _, c := range b.S.Containers {
		if c.Running && c.Volumes["/data"] == "deploy_notes" {
			h.violate("a backup was put in place under %s", c.Name)
		}
	}
	h.logf("place %s %s", name, id[:8])
	if b.S.Staged != id {
		h.violate("a backup was put in place that had not been read")
	}
	live := h.VolumePath("deploy_notes")
	if err := os.RemoveAll(filepath.Join(live, "app.db-wal")); err != nil {
		return err
	}
	if b.S.Fail["place"] { // part of the files only
		os.Remove(filepath.Join(live, "uploads/plan.txt"))
		return fmt.Errorf("restore.sh failed")
	}
	return exec.Command("/bin/cp", "-a", b.S.Backup+"/.", live).Run()
}

func (b *backups) Quiet(time.Duration) (func(), error) {
	if b.S.Fail["quiet"] {
		return nil, fmt.Errorf("an earlier restore of a backup is still at work")
	}
	(*Host)(b).logf("quiet")
	b.S.Staged = ""
	return func() {}, nil
}

func (b *backups) Expire(time.Duration) error { return nil }

func (b *backups) Unfinished() (string, error) {
	if b.S.Fail["unfinished"] {
		return "The last restore of 'other' did not finish.", nil
	}
	return "", nil
}

func (r *router) Close(service string) error {
	if r.S.Fail["close"] {
		return fmt.Errorf("admin socket refused")
	}
	if !slices.ContainsFunc(r.S.Dials, func(d string) bool { return strings.HasPrefix(d, service+":") }) {
		return fmt.Errorf("no handler sends requests to %s", service)
	}
	if r.S.Closed == nil {
		r.S.Closed = map[string]bool{}
	}
	r.S.Closed[service] = true
	r.page(service, "paused")
	(*Host)(r).logf("close %s", service)
	(*Host)(r).Save()
	return nil
}

func (r *router) Closed() ([]string, error) {
	if r.S.Fail["caddy"] {
		return nil, fmt.Errorf("admin socket refused")
	}
	return slices.Sorted(maps.Keys(r.S.Closed)), nil
}

func (r *router) page(service, p string) {
	if r.S.Page == nil {
		r.S.Page = map[string]string{}
	}
	r.S.Page[service] = p
}

func (r *router) Stop(service string, alerted bool) error {
	if !r.S.Closed[service] {
		(*Host)(r).violate("%s was not closed when its page changed", service)
	}
	r.page(service, map[bool]string{true: "alerted", false: "stopped"}[alerted])
	(*Host)(r).Save()
	return nil
}

func (r *router) Open(service string) error {
	if r.S.Fail["open"] {
		return fmt.Errorf("admin socket refused")
	}
	if r.S.Closed[service] {
		delete(r.S.Closed, service)
		delete(r.S.Page, service)
		(*Host)(r).logf("open %s", service)
		(*Host)(r).Save()
		(*Host)(r).visit(service)
	}
	return nil
}

// Notes adds to the standard host an app that keeps notes in SQLite and
// files beside it: version 1 is live, and the tip carries version 2.
func Notes(h *Host, dir string, next App) {
	const v1, v2 = "notes@sha256:01", "notes@sha256:02"
	h.S.VolumeRoot = filepath.Join(dir, "docker", "volumes")
	h.S.Closed = map[string]bool{}
	if next.Version == 0 {
		next.Version = 2
	}
	if next.Labels == nil {
		next.Labels = map[string]string{"run.backbar.data": Value("2")}
	}
	h.S.Apps = map[string]*App{v1: {Version: 1, Labels: map[string]string{"run.backbar.data": Value("1")}}, v2: &next}
	folder := h.VolumePath("deploy_notes")
	if err := os.MkdirAll(filepath.Join(folder, "uploads"), 0o750); err != nil {
		panic(err)
	}
	for _, n := range []string{"uploads/plan.txt", "uploads/map.txt"} {
		if err := os.WriteFile(filepath.Join(folder, n), []byte(n), 0o640); err != nil {
			panic(err)
		}
	}
	seed := exec.Command("/usr/bin/python3", "-I", "-c", `import sqlite3,sys
db=sqlite3.connect(sys.argv[1]); db.executescript("""PRAGMA journal_mode=WAL;
CREATE TABLE notes(id INTEGER PRIMARY KEY, body TEXT, state TEXT); CREATE TABLE saves(id INTEGER PRIMARY KEY, what TEXT);
CREATE TABLE kit_migrations(name TEXT PRIMARY KEY, sha256 TEXT, applied_at TEXT);
INSERT INTO kit_migrations VALUES ('0001_first.sql','"""+'1'*64+"""','2026-01-01');
WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<415) INSERT INTO notes SELECT i,'note '||i,'open' FROM n;
PRAGMA user_version=1;"""); db.commit(); db.close()`, filepath.Join(folder, "app.db"))
	if out, err := seed.CombinedOutput(); err != nil {
		panic(fmt.Sprint(err, string(out)))
	}
	for i, image := range []string{v1, v2} {
		r := h.S.Releases[Dir(strings.Repeat([]string{"a", "b"}[i], 40))]
		r.Services["notes"] = Svc{Image: image, Volumes: map[string]string{"/data": "notes"}}
		h.AddRelease(r)
	}
	h.S.Dials = append(h.S.Dials, "notes:8080")
	h.S.Hosts["notes.example.org"] = "notes"
	c := &Ctr{Name: ctrName("notes"), Service: "notes", Image: v1, Running: true, Ready: true, IP: h.ip(), Restart: "unless-stopped",
		Volumes: map[string]string{"/data": "deploy_notes"}}
	h.S.Containers[c.Name] = c
	h.S.ImageRelease[v1], h.S.ImageRelease[v2] = "notes-r1", "notes-r2"
	h.Save()
}

// Value is a data fingerprint made of one digit.
func Value(digit string) string { return "sha256:" + strings.Repeat(digit, 64) }
