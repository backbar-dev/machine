// Package snapshot keeps the copies of an app's data that the deploy engine
// takes before an update changes it, and puts one back
// (docs/deploy-engine.md, "Updates that change an app's data").
//
// The store lies in Docker's data root, on the file system that holds the
// volumes. That lets a restore rename a copy into place rather than copy it
// back: it needs no free space, so it works on a full disk, and it uses the
// copy up, so no copy can be restored twice.
//
//	<root>/<deploy id>--<service>/          a finished snapshot (0700)
//	    meta.json                           what it is, and what made it
//	    volumes/<volume>/                   the volume's folder as it was
//	    replaced/<volume>/                  the data a restore moved aside
//	<root>/<deploy id>--<service>.partial/  one being taken: never used
//	<root>/work-<deploy id>--<service>/     a rehearsal's copies
package snapshot

import (
	"bytes"
	"context"
	_ "embed"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
	"syscall"
	"time"

	"github.com/backbar-dev/machine/deployd/internal/appdata"
)

//go:embed data.py
var helper []byte

// Schema is the format of meta.json.
const Schema = 1

// Volume is one named volume: Docker's name for it, and its folder.
type Volume struct {
	Name string `json:"name"`
	Path string `json:"path"`
}

// Meta describes a snapshot. It holds names and counts, and nothing from
// inside the data.
type Meta struct {
	Schema  int       `json:"schema"`
	ID      string    `json:"id"`
	Service string    `json:"service"`
	Deploy  string    `json:"deploy"`
	Reason  string    `json:"reason"` // before-update or before-restore
	Taken   time.Time `json:"taken"`
	Image   string    `json:"image"`    // the version that made the data
	ImageID string    `json:"image_id"` // that image's local ID
	Data    string    `json:"data"`     // its run.backbar.data value, or unknown
	Commit  string    `json:"commit,omitempty"`
	Volumes []Volume  `json:"volumes"`
	Files   int64     `json:"files"`
	Bytes   int64     `json:"bytes"`
	// Opened: the update went on to serve people. Only a person may restore
	// this snapshot from then on.
	Opened bool `json:"opened,omitempty"`
	// Live: it was copied while the service ran.
	Live bool `json:"live,omitempty"`
}

// Store is the snapshot directory.
type Store struct {
	Root   string
	Python string
	CP     string
	Now    func() time.Time
	// Timeout ends a copy or a comparison that takes too long.
	Timeout time.Duration
	// Step, when set, is called between the steps of a restore. Only tests
	// set it, to stop there.
	Step func(string)
}

func (s *Store) step(name string) {
	if s.Step != nil {
		s.Step(name)
	}
}

var idRe = regexp.MustCompile(`^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}--[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$`)

// ID names the snapshot one deploy takes of one service.
func ID(deploy, service string) string { return deploy + "--" + service }

// Open prepares the store, for root alone.
func Open(root string) (*Store, error) {
	if err := os.MkdirAll(root, 0o700); err != nil {
		return nil, err
	}
	fi, err := os.Lstat(root)
	if err != nil {
		return nil, err
	}
	if !fi.IsDir() {
		return nil, fmt.Errorf("%s is not a directory", root)
	}
	if err := os.Chmod(root, 0o700); err != nil {
		return nil, err
	}
	return &Store{Root: root, Python: "/usr/bin/python3", CP: "/bin/cp",
		Now: func() time.Time { return time.Now().UTC() }, Timeout: 30 * time.Minute}, nil
}

func (s *Store) dir(id string) (string, error) {
	if !idRe.MatchString(id) || strings.HasSuffix(id, ".partial") {
		return "", fmt.Errorf("snapshot: bad id %q", id)
	}
	return filepath.Join(s.Root, id), nil
}

// Usable says why a volume cannot be snapshotted and restored by renaming
// its folder, or "" when it can. The folder must be a plain directory on the
// store's own file system, and not a mount point.
func (s *Store) Usable(v Volume, mounts []string) string {
	fi, err := os.Lstat(v.Path)
	if err != nil {
		return "its folder cannot be read"
	}
	if !fi.IsDir() {
		return "its folder is not a plain directory"
	}
	for _, m := range mounts {
		if m == v.Path || strings.HasPrefix(m, v.Path+"/") {
			return "its folder is, or holds, a mount point"
		}
	}
	root, err := os.Stat(s.Root)
	if err != nil {
		return "the snapshot store cannot be read"
	}
	a, ok1 := fi.Sys().(*syscall.Stat_t)
	b, ok2 := root.Sys().(*syscall.Stat_t)
	if !ok1 || !ok2 || a.Dev != b.Dev {
		return "its folder is on another file system than the snapshots"
	}
	return ""
}

// Size is what a set of volumes holds on disk.
func Size(vols []Volume) (size, files int64, err error) {
	for _, v := range vols {
		err = filepath.WalkDir(v.Path, func(p string, d fs.DirEntry, err error) error {
			if errors.Is(err, fs.ErrNotExist) {
				return nil // a live app may remove a file under the walk
			}
			if err != nil {
				return err
			}
			fi, err := d.Info()
			if errors.Is(err, fs.ErrNotExist) {
				return nil
			}
			if err != nil {
				return err
			}
			files++
			if st, ok := fi.Sys().(*syscall.Stat_t); ok {
				// The larger of the two: a copy may fill the holes of a sparse
				// file, and a small file still takes a block.
				if n := st.Blocks * 512; n > fi.Size() {
					size += n
				} else {
					size += fi.Size()
				}
			}
			return nil
		})
		if err != nil {
			return 0, 0, err
		}
	}
	return size, files, nil
}

// Take copies the volumes of a stopped app and returns only once the copy is
// complete, checked and on disk. A copy that was cut short stays under its
// .partial name, which nothing restores.
func (s *Store) Take(m Meta) (*Meta, error) { return s.take(m, false) }

// TakeLive keeps the data of a service that goes on running. Each database is
// copied as one consistent state, through SQLite's own backup. A person's
// restore is the only one that may use it.
func (s *Store) TakeLive(m Meta) (*Meta, error) {
	m.Live, m.Opened = true, true
	return s.take(m, true)
}

func (s *Store) take(m Meta, live bool) (*Meta, error) {
	m.Schema, m.ID, m.Taken = Schema, ID(m.Deploy, m.Service), s.Now()
	final, err := s.dir(m.ID)
	if err != nil {
		return nil, err
	}
	if len(m.Volumes) == 0 {
		return nil, fmt.Errorf("snapshot: %s has no volume to keep", m.Service)
	}
	if _, err := os.Lstat(final); err == nil {
		return nil, fmt.Errorf("snapshot: %s already exists", m.ID)
	}
	tmp := final + ".partial"
	if err := os.RemoveAll(tmp); err != nil {
		return nil, err
	}
	copied := s.copyVolumes
	if live {
		copied = s.copyLive
	}
	if err := copied(m.Volumes, filepath.Join(tmp, "volumes")); err != nil {
		return nil, err
	}
	// Made now, so that a restore creates nothing and works on a full disk.
	if err := os.MkdirAll(filepath.Join(tmp, "replaced"), 0o700); err != nil {
		return nil, err
	}
	for _, v := range m.Volumes {
		was := v.Path
		if live {
			was = filepath.Join(tmp, "volumes", v.Name) // it has moved on since; this counts the copy
		}
		n, size, err := sameTree(was, filepath.Join(tmp, "volumes", v.Name))
		if err != nil {
			return nil, fmt.Errorf("the snapshot of the volume %s is not complete: %w", v.Name, err)
		}
		m.Files, m.Bytes = m.Files+n, m.Bytes+size
	}
	if err := writeMeta(tmp, &m); err != nil {
		return nil, err
	}
	if err := syncTree(tmp); err != nil {
		return nil, err
	}
	// The name is the statement that the copy is whole.
	if err := os.Rename(tmp, final); err != nil {
		return nil, err
	}
	return &m, syncDir(s.Root)
}

func (s *Store) copyVolumes(vols []Volume, dest string) error {
	if err := os.MkdirAll(dest, 0o700); err != nil {
		return err
	}
	for _, v := range vols {
		if v.Name == "" || strings.ContainsAny(v.Name, "/\x00") || v.Name == "." || v.Name == ".." {
			return fmt.Errorf("snapshot: bad volume name %q", v.Name)
		}
		// -a keeps owners, modes, times, links, access lists and extended
		// attributes, and copies a link as a link.
		if _, err := s.run(s.CP, "-a", v.Path, filepath.Join(dest, v.Name)); err != nil {
			return fmt.Errorf("the volume %s could not be copied: %w", v.Name, err)
		}
	}
	return nil
}

// Load reads a finished snapshot's description.
func (s *Store) Load(id string) (*Meta, error) {
	dir, err := s.dir(id)
	if err != nil {
		return nil, err
	}
	b, err := os.ReadFile(filepath.Join(dir, "meta.json"))
	if err != nil {
		return nil, err
	}
	var m Meta
	if err := json.Unmarshal(b, &m); err != nil {
		return nil, fmt.Errorf("snapshot: %s: %w", id, err)
	}
	if m.Schema != Schema || m.ID != id {
		return nil, fmt.Errorf("snapshot: %s has a description this engine does not know", id)
	}
	return &m, nil
}

// MarkOpened records that the update this snapshot preceded has gone on to
// serve people. Restore refuses it from then on, unless a person asks.
func (s *Store) MarkOpened(id string) error {
	m, err := s.Load(id)
	if err != nil {
		return err
	}
	dir, _ := s.dir(id)
	m.Opened = true
	if err := writeMeta(dir, m); err != nil {
		return err
	}
	return syncDir(dir)
}

// Unrestored counts the volumes whose copies a snapshot still holds.
func (s *Store) Unrestored(id string) (int, error) {
	m, err := s.Load(id)
	if err != nil {
		return 0, err
	}
	dir, _ := s.dir(id)
	n := 0
	for _, v := range m.Volumes {
		ok, err := exists(filepath.Join(dir, "volumes", v.Name))
		if err != nil {
			return 0, err
		}
		if ok {
			n++
		}
	}
	return n, nil
}

// Restore puts a snapshot back by renaming its folders into place, and moves
// the present data aside. It can be run again after being cut short at any
// point, and does what is left: a volume whose copy is no longer in the
// snapshot has already been restored. A snapshot whose update has opened is
// refused unless byPerson is set.
func (s *Store) Restore(id string, byPerson bool) error {
	m, err := s.Load(id)
	if err != nil {
		return err
	}
	if m.Opened && !byPerson {
		return fmt.Errorf("snapshot: %s is from before an update that has opened, so only a person may restore it", id)
	}
	dir, _ := s.dir(id)
	aside := filepath.Join(dir, "replaced")
	for _, v := range m.Volumes {
		kept, old := filepath.Join(dir, "volumes", v.Name), filepath.Join(aside, v.Name)
		haveKept, err := exists(kept)
		if err != nil {
			return err
		}
		haveLive, err := exists(v.Path)
		if err != nil {
			return err
		}
		if !haveKept {
			if !haveLive {
				return fmt.Errorf("snapshot: the volume %s is neither in place nor in %s", v.Name, id)
			}
			continue // restored by an earlier run
		}
		if haveLive {
			if err := os.RemoveAll(old); err != nil {
				return err
			}
			if err := os.Rename(v.Path, old); err != nil {
				return fmt.Errorf("the present data of the volume %s could not be moved aside: %w", v.Name, err)
			}
			s.step("aside " + v.Name)
		}
		if err := os.Rename(kept, v.Path); err != nil {
			return fmt.Errorf("the volume %s could not be put back: %w", v.Name, err)
		}
		s.step("back " + v.Name)
		for _, d := range []string{filepath.Dir(v.Path), filepath.Dir(kept), aside} {
			if err := syncDir(d); err != nil {
				return err
			}
		}
	}
	return nil
}

// Discard deletes a snapshot, finished or partial. The name goes first, so a
// deletion cut short never leaves half a snapshot under a finished name.
func (s *Store) Discard(id string) error {
	dir, err := s.dir(id)
	if err != nil {
		return err
	}
	if ok, err := exists(dir); err != nil {
		return err
	} else if ok {
		if err := os.RemoveAll(dir + ".partial"); err != nil {
			return err
		}
		if err := os.Rename(dir, dir+".partial"); err != nil {
			return err
		}
		if err := syncDir(s.Root); err != nil {
			return err
		}
	}
	return os.RemoveAll(dir + ".partial")
}

// Sweep deletes what an interrupted run left: rehearsal copies and partial
// snapshots.
func (s *Store) Sweep() error {
	ents, err := os.ReadDir(s.Root)
	if err != nil {
		return err
	}
	var first error
	for _, e := range ents {
		if n := e.Name(); strings.HasPrefix(n, "work-") || strings.HasSuffix(n, ".partial") {
			if err := os.RemoveAll(filepath.Join(s.Root, n)); err != nil && first == nil {
				first = err
			}
		}
	}
	return first
}

// List returns the finished snapshots, newest first. One that cannot be read
// is left out of the list, and unreadable names it.
func (s *Store) List() (metas []*Meta, unreadable []string, err error) {
	ents, err := os.ReadDir(s.Root)
	if err != nil {
		return nil, nil, err
	}
	for _, e := range ents {
		if !e.IsDir() || !idRe.MatchString(e.Name()) || strings.HasSuffix(e.Name(), ".partial") {
			continue
		}
		m, err := s.Load(e.Name())
		if err != nil {
			unreadable = append(unreadable, e.Name())
			continue
		}
		metas = append(metas, m)
	}
	sort.SliceStable(metas, func(i, j int) bool {
		if !metas[i].Taken.Equal(metas[j].Taken) {
			return metas[i].Taken.After(metas[j].Taken)
		}
		return metas[i].ID > metas[j].ID
	})
	return metas, unreadable, nil
}

// Expire deletes the snapshots older than maxAge and all but the newest keep
// of each service, and never the one named in spare. It goes by the time in
// the snapshot's name when its description cannot be read, so that damage
// never keeps personal data for longer.
func (s *Store) Expire(maxAge time.Duration, keep int, spare map[string]bool) (deleted []string, err error) {
	metas, unreadable, err := s.List()
	if err != nil {
		return nil, err
	}
	for _, id := range unreadable {
		t, perr := time.Parse("20060102T150405Z", id[:16])
		if perr != nil {
			continue
		}
		_, svc, _ := strings.Cut(id, "--")
		metas = append(metas, &Meta{ID: id, Service: svc, Taken: t})
	}
	sort.SliceStable(metas, func(i, j int) bool { return metas[i].Taken.After(metas[j].Taken) })
	seen := map[string]int{}
	now := s.Now()
	for _, m := range metas {
		if spare[m.ID] {
			continue
		}
		seen[m.Service]++
		// A clock that has jumped back makes a snapshot look newer than now;
		// the count still limits it.
		if now.Sub(m.Taken) < maxAge && seen[m.Service] <= keep {
			continue
		}
		if derr := s.Discard(m.ID); derr != nil {
			if err == nil {
				err = derr
			}
			continue
		}
		deleted = append(deleted, m.ID)
	}
	return deleted, err
}

// ---- the rehearsal -------------------------------------------------------

// Work is a rehearsal's folder: Volumes hold the copies that the new version
// runs on, and before the databases as they were.
type Work struct {
	s       *Store
	Dir     string
	Volumes []Volume
	files   map[string]bool
}

// Rehearsal copies the volumes of a running app. Every SQLite database is
// copied through SQLite's own backup, so the copy is one consistent state,
// and the live volume is only read.
func (s *Store) Rehearsal(deploy, service string, vols []Volume) (*Work, error) {
	if !idRe.MatchString(ID(deploy, service)) {
		return nil, fmt.Errorf("snapshot: bad rehearsal name")
	}
	w := &Work{s: s, Dir: filepath.Join(s.Root, "work-"+ID(deploy, service))}
	if err := os.RemoveAll(w.Dir); err != nil {
		return nil, err
	}
	if err := s.copyLive(vols, filepath.Join(w.Dir, "volumes")); err != nil {
		return nil, err
	}
	for _, v := range vols {
		w.Volumes = append(w.Volumes, Volume{Name: v.Name, Path: filepath.Join(w.Dir, "volumes", v.Name)})
	}
	return w, w.keepBefore()
}

// copyLive copies volumes that a service is using, each database as one
// consistent state.
func (s *Store) copyLive(vols []Volume, to string) error {
	if err := s.copyVolumes(vols, to); err != nil {
		// A live app may add or remove a file while cp runs. One more copy
		// settles a passing change, and a second failure is a fault.
		if err := os.RemoveAll(to); err != nil {
			return err
		}
		if err := s.copyVolumes(vols, to); err != nil {
			return err
		}
	}
	for _, v := range vols {
		dbs, err := s.databases(v.Path)
		if err != nil {
			return err
		}
		for _, db := range dbs {
			rel, err := filepath.Rel(v.Path, db.Path)
			if err != nil {
				return err
			}
			if err := s.liveDatabase(db.Path, filepath.Join(to, v.Name, rel)); err != nil {
				return fmt.Errorf("a consistent copy of %s could not be made: %w", filepath.Base(rel), err)
			}
		}
	}
	return nil
}

// liveDatabase replaces the file cp made of a live database with a copy
// through SQLite's backup, keeping the file's owner and mode.
func (s *Store) liveDatabase(live, dest string) error {
	fi, err := os.Lstat(live)
	if err != nil {
		return err
	}
	for _, side := range []string{"", "-wal", "-shm", "-journal"} {
		if err := os.Remove(dest + side); err != nil && !errors.Is(err, fs.ErrNotExist) {
			return err
		}
	}
	if _, err := s.data("copy", live, dest); err != nil {
		return err
	}
	if st, ok := fi.Sys().(*syscall.Stat_t); ok && os.Geteuid() == 0 {
		if err := os.Lchown(dest, int(st.Uid), int(st.Gid)); err != nil {
			return err
		}
	}
	return os.Chmod(dest, fi.Mode().Perm())
}

// keepBefore keeps the databases, and the names of the other files, as they
// were before the new version touched the copy.
func (w *Work) keepBefore() error {
	w.files = map[string]bool{}
	for _, v := range w.Volumes {
		dbs, err := w.s.databases(v.Path)
		if err != nil {
			return err
		}
		for _, db := range dbs {
			rel, _ := filepath.Rel(v.Path, db.Path)
			dest := filepath.Join(w.Dir, "before", v.Name, rel)
			if err := os.MkdirAll(filepath.Dir(dest), 0o700); err != nil {
				return err
			}
			if _, err := w.s.run(w.s.CP, "-p", db.Path, dest); err != nil {
				return err
			}
		}
		if err := os.MkdirAll(filepath.Join(w.Dir, "before", v.Name), 0o700); err != nil {
			return err
		}
		names, err := plainFiles(v.Path, dbs)
		if err != nil {
			return err
		}
		for n := range names {
			w.files[v.Name+"/"+n] = true
		}
	}
	return nil
}

// Changes compares the copy with what it was before the new version ran.
func (w *Work) Changes() (out appdata.Comparison, err error) {
	after := map[string]bool{}
	for _, v := range w.Volumes {
		got, err := w.s.compare(filepath.Join(w.Dir, "before", v.Name), v.Path, filepath.Join(w.Dir, "scratch"))
		if err != nil {
			return out, err
		}
		add(&out, v.Name, got)
		names, err := plainFiles(v.Path, nil)
		if err != nil {
			return out, err
		}
		for n := range names {
			after[v.Name+"/"+n] = true
		}
	}
	out.Changes = append(out.Changes, missing(w.files, after)...)
	return out, nil
}

// Remove deletes the rehearsal's copies.
func (w *Work) Remove() error { return os.RemoveAll(w.Dir) }

// Changes compares the live volumes with a snapshot of them, for an update
// that was not rehearsed. The app is stopped.
func (s *Store) Changes(id string) (out appdata.Comparison, err error) {
	m, err := s.Load(id)
	if err != nil {
		return out, err
	}
	dir, _ := s.dir(id)
	scratch := filepath.Join(s.Root, "work-"+id)
	defer os.RemoveAll(scratch)
	before, after := map[string]bool{}, map[string]bool{}
	for _, v := range m.Volumes {
		kept := filepath.Join(dir, "volumes", v.Name)
		got, err := s.compare(kept, v.Path, scratch)
		if err != nil {
			return out, err
		}
		add(&out, v.Name, got)
		dbs, err := s.databases(kept)
		if err != nil {
			return out, err
		}
		for _, side := range []struct {
			root string
			skip []database
			into map[string]bool
		}{{kept, dbs, before}, {v.Path, nil, after}} {
			names, err := plainFiles(side.root, side.skip)
			if err != nil {
				return out, err
			}
			for n := range names {
				side.into[v.Name+"/"+n] = true
			}
		}
	}
	out.Changes = append(out.Changes, missing(before, after)...)
	return out, nil
}

// add joins one volume's comparison to the rest. The volume's name goes with
// the database's, so that two volumes may hold files of one name.
func add(out *appdata.Comparison, volume string, c appdata.Comparison) {
	for _, t := range c.Changes {
		t.Database = volume + "/" + t.Database
		out.Changes = append(out.Changes, t)
	}
	for _, a := range c.Applied {
		a.Database = volume + "/" + a.Database
		out.Applied = append(out.Applied, a)
	}
}

func missing(before, after map[string]bool) []appdata.TableChange {
	var gone int64
	for n := range before {
		if !after[n] {
			gone++
		}
	}
	if gone == 0 {
		return nil
	}
	return []appdata.TableChange{{Table: appdata.Files, Before: int64(len(before)), Removed: gone}}
}

// plainFiles names the regular files under root, less the databases given
// and SQLite's own files beside any database.
func plainFiles(root string, dbs []database) (map[string]bool, error) {
	skip := map[string]bool{}
	for _, d := range dbs {
		skip[d.Path] = true
	}
	out := map[string]bool{}
	err := filepath.WalkDir(root, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if !d.Type().IsRegular() || skip[p] {
			return nil
		}
		for _, side := range []string{"-wal", "-shm", "-journal"} {
			if b, ok := strings.CutSuffix(p, side); ok && isDatabase(b) {
				return nil
			}
		}
		rel, err := filepath.Rel(root, p)
		if err != nil {
			return err
		}
		out[rel] = true
		return nil
	})
	return out, err
}

func isDatabase(p string) bool {
	fi, err := os.Lstat(p)
	if err != nil || !fi.Mode().IsRegular() {
		return false
	}
	f, err := os.Open(p)
	if err != nil {
		return false
	}
	defer f.Close()
	b := make([]byte, 16)
	_, err = io.ReadFull(f, b)
	return err == nil && string(b) == "SQLite format 3\x00"
}

// ---- the helper ----------------------------------------------------------

type database struct {
	Path  string `json:"path"`
	Bytes int64  `json:"bytes"`
}

func (s *Store) databases(root string) ([]database, error) {
	b, err := s.data("databases", root)
	if err != nil {
		return nil, err
	}
	var out []database
	err = json.Unmarshal(b, &out)
	return out, err
}

func (s *Store) compare(before, after, scratch string) (out appdata.Comparison, err error) {
	if err := os.MkdirAll(scratch, 0o700); err != nil {
		return out, err
	}
	b, err := s.data("compare", before, after, scratch)
	if err != nil {
		return out, err
	}
	err = json.Unmarshal(b, &out)
	return out, err
}

func (s *Store) data(args ...string) ([]byte, error) {
	return s.runInput(helper, s.Python, append([]string{"-I", "-"}, args...)...)
}

func (s *Store) run(name string, args ...string) ([]byte, error) {
	return s.runInput(nil, name, args...)
}

func (s *Store) runInput(in []byte, name string, args ...string) ([]byte, error) {
	ctx, cancel := context.WithTimeout(context.Background(), s.Timeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, name, args...)
	// SQLite's temporary files go to the store: /tmp may be memory.
	cmd.Env = []string{"PATH=/usr/bin:/bin", "LANG=C.UTF-8", "SQLITE_TMPDIR=" + s.Root}
	cmd.Dir = "/"
	cmd.Stdin = bytes.NewReader(in)
	var out, errb bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		if ctx.Err() != nil {
			return nil, fmt.Errorf("it did not finish within %s", s.Timeout)
		}
		msg := strings.TrimSpace(errb.String())
		if i := strings.LastIndex(msg, "\n"); i >= 0 {
			msg = msg[i+1:]
		}
		return nil, fmt.Errorf("%w: %s", err, msg)
	}
	return out.Bytes(), nil
}

// ---- files ---------------------------------------------------------------

// sameTree checks a copy against its source, entry by entry: kind, mode,
// owner, size, time and link target, and the contents of every SQLite
// database and its side files. It returns how much the tree holds.
func sameTree(src, dst string) (files, size int64, err error) {
	n := map[string]bool{}
	err = filepath.WalkDir(src, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		rel, err := filepath.Rel(src, p)
		if err != nil {
			return err
		}
		n[rel] = true
		a, err := os.Lstat(p)
		if err != nil {
			return err
		}
		q := filepath.Join(dst, rel)
		b, err := os.Lstat(q)
		if err != nil {
			return fmt.Errorf("a file is missing from the copy")
		}
		sa, sb := a.Sys().(*syscall.Stat_t), b.Sys().(*syscall.Stat_t)
		if a.Mode() != b.Mode() || sa.Uid != sb.Uid || sa.Gid != sb.Gid {
			return fmt.Errorf("a file's kind, owner or permissions differ in the copy")
		}
		if a.Mode()&os.ModeSymlink != 0 {
			la, _ := os.Readlink(p)
			lb, _ := os.Readlink(q)
			if la != lb {
				return fmt.Errorf("a link differs in the copy")
			}
			return nil
		}
		if !a.Mode().IsRegular() {
			return nil
		}
		files, size = files+1, size+a.Size()
		if a.Size() != b.Size() || !a.ModTime().Equal(b.ModTime()) {
			return fmt.Errorf("a file's size or time differs in the copy")
		}
		base := p
		for _, side := range []string{"-wal", "-shm", "-journal"} {
			base = strings.TrimSuffix(base, side)
		}
		if isDatabase(p) || base != p && isDatabase(base) {
			return sameContents(p, q)
		}
		return nil
	})
	if err != nil {
		return 0, 0, err
	}
	err = filepath.WalkDir(dst, func(p string, _ fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if rel, _ := filepath.Rel(dst, p); !n[rel] {
			return fmt.Errorf("the copy holds a file that the source does not")
		}
		return nil
	})
	return files, size, err
}

func sameContents(a, b string) error {
	fa, err := os.Open(a)
	if err != nil {
		return err
	}
	defer fa.Close()
	fb, err := os.Open(b)
	if err != nil {
		return err
	}
	defer fb.Close()
	ba, bb := make([]byte, 1<<18), make([]byte, 1<<18)
	for {
		na, ea := io.ReadFull(fa, ba)
		nb, eb := io.ReadFull(fb, bb)
		if na != nb || !bytes.Equal(ba[:na], bb[:nb]) {
			return fmt.Errorf("a database's contents differ in the copy")
		}
		if ea != nil || eb != nil {
			if (ea == io.EOF || ea == io.ErrUnexpectedEOF) && (eb == io.EOF || eb == io.ErrUnexpectedEOF) {
				return nil
			}
			return fmt.Errorf("a database could not be read whole: %v %v", ea, eb)
		}
	}
}

func exists(p string) (bool, error) {
	_, err := os.Lstat(p)
	if errors.Is(err, fs.ErrNotExist) {
		return false, nil
	}
	return err == nil, err
}

func writeMeta(dir string, m *Meta) error {
	b, err := json.MarshalIndent(m, "", "  ")
	if err != nil {
		return err
	}
	tmp := filepath.Join(dir, ".meta.json.tmp")
	f, err := os.OpenFile(tmp, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o600)
	if err != nil {
		return err
	}
	if _, err := f.Write(append(b, '\n')); err != nil {
		f.Close()
		return err
	}
	if err := f.Sync(); err != nil {
		f.Close()
		return err
	}
	if err := f.Close(); err != nil {
		return err
	}
	return os.Rename(tmp, filepath.Join(dir, "meta.json"))
}

// syncTree flushes every file and folder of a copy to disk, so that a power
// cut after the rename cannot leave a finished name over missing data.
func syncTree(root string) error {
	return filepath.WalkDir(root, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if !d.IsDir() && !d.Type().IsRegular() {
			return nil
		}
		f, err := os.OpenFile(p, os.O_RDONLY|syscall.O_NOFOLLOW, 0)
		if err != nil {
			return err
		}
		defer f.Close()
		return f.Sync()
	})
}

func syncDir(dir string) error {
	d, err := os.Open(dir)
	if err != nil {
		return err
	}
	defer d.Close()
	return d.Sync()
}
