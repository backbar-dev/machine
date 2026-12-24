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
	"slices"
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

// BeforeRestore is the reason of a snapshot that a restore took of the data it
// replaced.
const BeforeRestore = "before-restore"

// Meta describes a snapshot. It holds names and counts, and nothing from
// inside the data.
type Meta struct {
	Schema  int       `json:"schema"`
	ID      string    `json:"id"`
	Service string    `json:"service"`
	Deploy  string    `json:"deploy"`
	Reason  string    `json:"reason"` // before-update or BeforeRestore
	Taken   time.Time `json:"taken"`
	Image   string    `json:"image"`    // the version that made the data
	ImageID string    `json:"image_id"` // that image's local ID
	Data    string    `json:"data"`     // its run.backbar.data value, or unknown
	Commit  string    `json:"commit,omitempty"`
	Volumes []Volume  `json:"volumes"`
	Files   int64     `json:"files"`
	Bytes   int64     `json:"bytes"`
	// Without names the service's data that is not in this snapshot, because it
	// could not be copied and a person has gone on without it.
	Without []string `json:"without,omitempty"`
	// Opened: the update went on to serve people. Only a person may restore
	// this snapshot from then on.
	Opened bool `json:"opened,omitempty"`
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

// Size is what a set of volumes holds on disk, and how much of that is its
// largest database with its logs.
func Size(vols []Volume) (size, largest int64, err error) {
	for _, v := range vols {
		r, err := os.OpenRoot(v.Path)
		if err != nil {
			return 0, 0, plain(err)
		}
		err = sizeOf(r, &size, &largest)
		r.Close()
		if err != nil {
			return 0, 0, plain(err)
		}
	}
	return size, largest, nil
}

func sizeOf(r *os.Root, size, largest *int64) error {
	d, err := r.Open(".")
	if err != nil {
		return err
	}
	names, err := d.Readdirnames(-1)
	d.Close()
	if err != nil {
		return err
	}
	on := func(name string) int64 {
		fi, err := r.Lstat(name)
		if err != nil {
			return 0 // a live app may remove a file at any moment
		}
		// The larger of the two: a copy may fill the holes of a sparse file,
		// and a small file still takes a block.
		n := fi.Size()
		if st, ok := fi.Sys().(*syscall.Stat_t); ok && st.Blocks*512 > n {
			n = st.Blocks * 512
		}
		return n
	}
	for _, n := range names {
		*size += on(n)
		fi, err := r.Lstat(n)
		switch {
		case err != nil:
		case fi.IsDir():
			in, err := r.OpenRoot(n)
			if errors.Is(err, fs.ErrNotExist) {
				continue
			}
			if err != nil {
				return err
			}
			err = sizeOf(in, size, largest)
			in.Close()
			if err != nil {
				return err
			}
		case databaseIn(r, n):
			*largest = max(*largest, on(n)+on(n+"-wal")+on(n+"-journal"))
		}
	}
	return nil
}

// Take copies the volumes of a stopped app and returns only once the copy is
// complete, checked and on disk. A copy that was cut short stays under its
// .partial name, which nothing restores.
func (s *Store) Take(m Meta) (*Meta, error) {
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
	// A second try, without a volume that failed, keeps what is copied already.
	// The app is still stopped, and every copy is checked below.
	if err := dropOthers(filepath.Join(tmp, "volumes"), m.Volumes); err != nil {
		return nil, err
	}
	if err := eachVolume(m.Volumes, filepath.Join(tmp, "volumes"), func(from, to string) error {
		if have, err := exists(to); err != nil || have {
			return err
		}
		if err := s.copyStopped(from, to); err != nil {
			return errors.Join(err, os.RemoveAll(to))
		}
		return nil
	}); err != nil {
		return nil, err
	}
	// Made now, so that a restore creates nothing and works on a full disk.
	if err := os.MkdirAll(filepath.Join(tmp, "replaced"), 0o700); err != nil {
		return nil, err
	}
	for _, v := range m.Volumes {
		n, size, err := sameTree(v.Path, filepath.Join(tmp, "volumes", v.Name))
		if err != nil {
			_ = os.RemoveAll(filepath.Join(tmp, "volumes", v.Name))
			return nil, &VolumeError{v.Name, fmt.Errorf("the snapshot of the volume %s is not complete: %w", v.Name, plain(err))}
		}
		m.Files, m.Bytes = m.Files+n, m.Bytes+size
	}
	if err := writeMeta(tmp, &m); err != nil {
		return nil, err
	}
	if err := syncTree(tmp); err != nil {
		return nil, plain(err)
	}
	// The name is the statement that the copy is whole.
	if err := os.Rename(tmp, final); err != nil {
		return nil, err
	}
	return &m, syncDir(s.Root)
}

// dropOthers removes the copies in a folder that are of none of these volumes.
func dropOthers(dir string, vols []Volume) error {
	ents, err := os.ReadDir(dir)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	for _, e := range ents {
		if !slices.ContainsFunc(vols, func(v Volume) bool { return v.Name == e.Name() }) {
			err = errors.Join(err, os.RemoveAll(filepath.Join(dir, e.Name())))
		}
	}
	return err
}

// VolumeError is a copy that failed because of one volume.
type VolumeError struct {
	Volume string
	Err    error
}

func (e *VolumeError) Error() string { return e.Err.Error() }
func (e *VolumeError) Unwrap() error { return e.Err }

// eachVolume makes dest and copies every volume to a folder of its name there.
func eachVolume(vols []Volume, dest string, copy func(from, to string) error) error {
	if err := os.MkdirAll(dest, 0o700); err != nil {
		return err
	}
	for _, v := range vols {
		if v.Name == "" || strings.ContainsAny(v.Name, "/\x00") || v.Name == "." || v.Name == ".." {
			return fmt.Errorf("snapshot: bad volume name %q", v.Name)
		}
		if err := copy(v.Path, filepath.Join(dest, v.Name)); err != nil {
			return &VolumeError{v.Name, fmt.Errorf("the volume %s could not be copied: %w", v.Name, err)}
		}
	}
	return nil
}

// copyStopped copies a folder that nothing is writing to. -a keeps owners,
// modes, times, links, access lists and extended attributes, and copies a
// link as a link.
func (s *Store) copyStopped(from, to string) error {
	ctx, cancel := context.WithTimeout(context.Background(), s.Timeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, s.CP, "-a", from, to)
	cmd.Env, cmd.Dir = []string{"PATH=/usr/bin:/bin", "LANG=C.UTF-8"}, "/"
	return s.finished(ctx, cmd.Run())
}

func (s *Store) finished(ctx context.Context, err error) error {
	if err != nil && ctx.Err() != nil {
		return fmt.Errorf("it did not finish within %s", s.Timeout)
	}
	return err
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
// refused unless byPerson is set. A snapshot without some of the data is always
// refused, because the rest would then be from another time.
func (s *Store) Restore(id string, byPerson bool) error {
	m, err := s.Load(id)
	if err != nil {
		return err
	}
	if m.Opened && !byPerson {
		return fmt.Errorf("snapshot: %s is from before an update that has opened, so only a person may restore it", id)
	}
	if len(m.Without) > 0 {
		return fmt.Errorf("snapshot: %s does not hold all of the data, because these could not be copied: %s", id, strings.Join(m.Without, ", "))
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

// Incoming copies a kept snapshot's volumes, so that putting them in place later
// is a rename and the snapshot itself stays whole.
func (s *Store) Incoming(from, deploy, service string) (*Work, error) {
	m, err := s.Load(from)
	if err != nil {
		return nil, err
	}
	src, _ := s.dir(from)
	w := &Work{s: s, Dir: filepath.Join(s.Root, "work-"+ID(deploy, service))}
	if err := os.RemoveAll(w.Dir); err != nil {
		return nil, err
	}
	for _, v := range m.Volumes {
		kept := Volume{Name: v.Name, Path: filepath.Join(src, "volumes", v.Name)}
		if err := eachVolume([]Volume{kept}, filepath.Join(w.Dir, "volumes"), s.copyStopped); err != nil {
			return w, plain(err)
		}
		to := filepath.Join(w.Dir, "volumes", v.Name)
		if _, _, err := sameTree(kept.Path, to); err != nil {
			return w, fmt.Errorf("the copy of the volume %s is not complete: %w", v.Name, plain(err))
		}
		w.Volumes = append(w.Volumes, Volume{Name: v.Name, Path: to})
	}
	return w, plain(syncTree(w.Dir))
}

// PutInPlace moves the live folders of the volumes aside, into the snapshot id
// that was just taken of them, and the prepared copies into their place. Cut
// short at any point, it is undone by Restore of id.
func (s *Store) PutInPlace(id string, w *Work) error {
	m, err := s.Load(id)
	if err != nil {
		return err
	}
	dir, _ := s.dir(id)
	aside := filepath.Join(dir, "replaced")
	for _, in := range w.Volumes {
		i := slices.IndexFunc(m.Volumes, func(v Volume) bool { return v.Name == in.Name })
		if i < 0 {
			return fmt.Errorf("snapshot: %s does not hold the volume %s", id, in.Name)
		}
		live, old := m.Volumes[i].Path, filepath.Join(aside, in.Name)
		if err := os.RemoveAll(old); err != nil {
			return err
		}
		if err := os.Rename(live, old); err != nil {
			return fmt.Errorf("the present data of the volume %s could not be moved aside: %w", in.Name, err)
		}
		s.step("aside " + in.Name)
		if err := os.Rename(in.Path, live); err != nil {
			return fmt.Errorf("the volume %s could not be put in place: %w", in.Name, err)
		}
		s.step("in place " + in.Name)
		for _, d := range []string{filepath.Dir(live), filepath.Dir(in.Path), aside} {
			if err := syncDir(d); err != nil {
				return err
			}
		}
	}
	return nil
}

// ForgetReplaced deletes what PutInPlace moved aside. The snapshot itself holds
// the same data.
func (s *Store) ForgetReplaced(id string) error {
	dir, err := s.dir(id)
	if err != nil {
		return err
	}
	aside := filepath.Join(dir, "replaced")
	ents, err := os.ReadDir(aside)
	for _, e := range ents {
		err = errors.Join(err, os.RemoveAll(filepath.Join(aside, e.Name())))
	}
	return err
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
// of each service, and never the one named in spare. The count does not delete
// a service's newest snapshot that lacks nothing. It goes by the time in
// the snapshot's name when its description cannot be read, so that damage
// never keeps personal data for longer. The count leaves out the snapshots from
// before a restore, because each of them is a person's way back.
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
		metas = append(metas, &Meta{ID: id, Service: svc, Taken: t, Without: []string{"its description"}})
	}
	sort.SliceStable(metas, func(i, j int) bool { return metas[i].Taken.After(metas[j].Taken) })
	seen, whole := map[string]int{}, map[string]bool{}
	now := s.Now()
	for _, m := range metas {
		if spare[m.ID] {
			continue
		}
		counted, newestWhole := m.Reason != BeforeRestore, false
		if counted {
			seen[m.Service]++
			newestWhole = len(m.Without) == 0 && !whole[m.Service]
			whole[m.Service] = whole[m.Service] || newestWhole
		}
		// A clock that has jumped back makes a snapshot look newer than now;
		// the count still limits it.
		if now.Sub(m.Taken) < maxAge && (!counted || seen[m.Service] <= keep || newestWhole) {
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

// Rehearsal copies the volumes of a running app, each database in one
// consistent state. The live volume is only read (live.go).
func (s *Store) Rehearsal(deploy, service string, vols []Volume) (*Work, error) {
	if !idRe.MatchString(ID(deploy, service)) {
		return nil, fmt.Errorf("snapshot: bad rehearsal name")
	}
	w := &Work{s: s, Dir: filepath.Join(s.Root, "work-"+ID(deploy, service)), files: map[string]bool{}}
	if err := os.RemoveAll(w.Dir); err != nil {
		return nil, err
	}
	if err := eachVolume(vols, filepath.Join(w.Dir, "volumes"), copyLive); err != nil {
		return w, err
	}
	// From here on nothing reads the live volume. What was there before is
	// what the finished copy holds.
	for _, v := range vols {
		at := filepath.Join(w.Dir, "volumes", v.Name)
		w.Volumes = append(w.Volumes, Volume{Name: v.Name, Path: at})
		if err := w.keepBefore(v.Name, at); err != nil {
			return w, plain(err)
		}
	}
	return w, nil
}

// keepBefore keeps the databases, and the names of the other files, as they
// were before the new version touched the copy.
func (w *Work) keepBefore(volume, at string) error {
	dbs, names, err := contents(at)
	if err != nil {
		return err
	}
	for n := range names {
		w.files[volume+"/"+n] = true
	}
	kept := filepath.Join(w.Dir, "before", volume)
	if err := os.MkdirAll(kept, 0o700); err != nil {
		return err
	}
	for _, rel := range dbs {
		if err := os.MkdirAll(filepath.Join(kept, filepath.Dir(rel)), 0o700); err != nil {
			return err
		}
		if err := copyQuiet(at, rel, kept, rel); err != nil {
			return err
		}
	}
	return nil
}

// Changes compares the copy with what it was before the new version ran.
func (w *Work) Changes() (out appdata.Comparison, err error) {
	after := map[string]bool{}
	for _, v := range w.Volumes {
		dbs, _, err := contents(filepath.Join(w.Dir, "before", v.Name))
		if err != nil {
			return out, plain(err)
		}
		if err := w.s.compare(&out, v.Name, filepath.Join(w.Dir, "before", v.Name), dbs, v.Path, w.Dir); err != nil {
			return out, err
		}
		if err := filesOf(after, v.Name, v.Path); err != nil {
			return out, plain(err)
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
	work := filepath.Join(s.Root, "work-"+id)
	defer os.RemoveAll(work)
	before, after := map[string]bool{}, map[string]bool{}
	for _, v := range m.Volumes {
		kept := filepath.Join(dir, "volumes", v.Name)
		dbs, names, err := contents(kept)
		if err != nil {
			return out, plain(err)
		}
		for n := range names {
			before[v.Name+"/"+n] = true
		}
		if err := s.compare(&out, v.Name, kept, dbs, v.Path, work); err != nil {
			return out, err
		}
		if err := filesOf(after, v.Name, v.Path); err != nil {
			return out, plain(err)
		}
	}
	out.Changes = append(out.Changes, missing(before, after)...)
	return out, nil
}

// filesOf adds the name of every file in a volume that no app is writing to,
// databases included, less SQLite's own files beside one.
func filesOf(into map[string]bool, volume, root string) error {
	dbs, names, err := contents(root)
	for _, d := range dbs {
		into[volume+"/"+d] = true
	}
	for n := range names {
		into[volume+"/"+n] = true
	}
	return err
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

// contents lists a folder that no app is writing to: its databases, in order,
// and its other regular files. SQLite's files beside a database are left out,
// and no link is followed.
func contents(root string) (dbs []string, others map[string]bool, err error) {
	r, err := os.OpenRoot(root)
	if err != nil {
		return nil, nil, err
	}
	defer r.Close()
	others = map[string]bool{}
	// Not fs.WalkDir, which refuses a name that is not UTF-8.
	var walk func(r *os.Root, at string) error
	walk = func(r *os.Root, at string) error {
		d, err := r.Open(".")
		if err != nil {
			return err
		}
		names, err := d.Readdirnames(-1)
		d.Close()
		if err != nil {
			return err
		}
		for _, n := range names {
			fi, err := r.Lstat(n)
			switch {
			case err != nil:
				return err
			case fi.IsDir():
				in, err := r.OpenRoot(n)
				if err != nil {
					return err
				}
				err = walk(in, at+n+"/")
				in.Close()
				if err != nil {
					return err
				}
			case !fi.Mode().IsRegular() || sideOf(r, n):
			case databaseIn(r, n):
				dbs = append(dbs, at+n)
			default:
				others[at+n] = true
			}
		}
		return nil
	}
	err = walk(r, "")
	sort.Strings(dbs)
	return dbs, others, err
}

// copyQuiet copies a database that nothing has open, with its logs, from one
// folder to another.
func copyQuiet(src, name, dst, as string) error {
	from, err := os.OpenRoot(src)
	if err != nil {
		return err
	}
	defer from.Close()
	to, err := os.OpenRoot(dst)
	if err != nil {
		return err
	}
	defer to.Close()
	for _, s := range []string{"", "-wal", "-journal"} {
		f, fi, err := openRegular(from, name+s)
		if s != "" && errors.Is(err, fs.ErrNotExist) {
			continue
		}
		if err != nil {
			return err
		}
		err = copyOpen(f, fi, to, as+s)
		f.Close()
		if err != nil {
			return err
		}
	}
	return nil
}

func isDatabase(p string) bool {
	r, err := os.OpenRoot(filepath.Dir(p))
	if err != nil {
		return false
	}
	defer r.Close()
	return databaseIn(r, filepath.Base(p))
}

// ---- the helper ----------------------------------------------------------

// compare adds to out what became of each of a volume's databases. The helper
// sees one pair at a time, as copies of its own.
func (s *Store) compare(out *appdata.Comparison, volume, before string, dbs []string, after, work string) error {
	r, err := os.OpenRoot(after)
	if err != nil {
		return plain(err)
	}
	defer r.Close()
	for _, rel := range dbs {
		scratch, root := filepath.Join(work, "scratch"), filepath.Join(work, "root")
		for _, d := range []string{scratch, root} {
			if err := os.RemoveAll(d); err != nil {
				return err
			}
			if err := os.MkdirAll(d, 0o700); err != nil {
				return err
			}
		}
		if err := copyQuiet(before, rel, scratch, "before.db"); err != nil {
			return plain(err)
		}
		if databaseIn(r, rel) {
			if err := copyQuiet(after, rel, scratch, "after.db"); err != nil {
				return plain(err)
			}
		}
		if err := give(scratch); err != nil {
			return plain(err)
		}
		got, err := s.help(root, scratch)
		if err != nil {
			return fmt.Errorf("a database of the volume %s could not be compared: %w", volume, err)
		}
		// The volume's name goes with the database's, so that two volumes may
		// hold files of one name.
		for _, t := range got.Changes {
			t.Database = volume + "/" + rel
			out.Changes = append(out.Changes, t)
		}
		for _, a := range got.Applied {
			a.Database = volume + "/" + rel
			out.Applied = append(out.Applied, a)
		}
		if err := os.RemoveAll(scratch); err != nil {
			return err
		}
	}
	return nil
}

// give hands the scratch folder to the helper's account, for it alone.
func give(scratch string) error {
	ents, err := os.ReadDir(scratch)
	if err != nil {
		return err
	}
	for _, e := range ents {
		p := filepath.Join(scratch, e.Name())
		if err := os.Chmod(p, 0o600); err != nil {
			return err
		}
		if os.Geteuid() == 0 {
			if err := os.Lchown(p, helperUID, helperUID); err != nil {
				return err
			}
		}
	}
	if os.Geteuid() == 0 {
		return os.Lchown(scratch, helperUID, helperUID)
	}
	return nil
}

// What the helper may print: far more than any app's tables need.
const helperOutput = 16 << 20

// limited keeps at most max bytes. The buffer is a named field, because its own
// ReadFrom, which io.Copy prefers, has no limit.
type limited struct {
	buf bytes.Buffer
	max int
}

func (l *limited) Write(b []byte) (int, error) {
	if l.buf.Len()+len(b) > l.max {
		return 0, errors.New("too much output")
	}
	return l.buf.Write(b)
}

var failedRe = regexp.MustCompile(`^(failed|confine): [A-Za-z0-9 _:/.-]{1,120}$`)

func (s *Store) help(root, scratch string) (out appdata.Comparison, err error) {
	ctx, cancel := context.WithTimeout(context.Background(), s.Timeout)
	defer cancel()
	cmd := confined(ctx, root, scratch, s.Python, "-I", "-")
	// SQLite's temporary files stay in the scratch folder: "." is that folder
	// inside and outside.
	cmd.Env = []string{"PATH=/usr/bin:/bin", "LANG=C.UTF-8", "SQLITE_TMPDIR=."}
	cmd.Stdin = bytes.NewReader(helper)
	stdout, stderr := &limited{max: helperOutput}, &limited{max: 64 << 10}
	cmd.Stdout, cmd.Stderr = stdout, stderr
	if err := s.finished(ctx, cmd.Run()); err != nil {
		// Only words of our own: the rest may be the app's.
		if msg := strings.TrimSpace(stderr.buf.String()); failedRe.MatchString(msg) {
			return out, fmt.Errorf("%w (%s)", err, msg)
		}
		return out, err
	}
	err = json.Unmarshal(stdout.buf.Bytes(), &out)
	return out, err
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
		for _, side := range sides {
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
