package snapshot

import (
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"strings"
	"syscall"
	"time"
)

// A volume belongs to its app, which may change it while root reads it. So
// everything here goes through a handle of the folder it is in (os.Root),
// which no link can lead out of the volume, and whatever was opened is looked
// at again before it is used.

// sides are the files SQLite keeps beside a database.
var sides = []string{"-wal", "-shm", "-journal"}

// plain takes the file's name out of an error: the app chose it, and the
// error may reach a person's alert.
func plain(err error) error {
	var p *fs.PathError
	if errors.As(err, &p) {
		return fmt.Errorf("a file could not be used: %w", p.Err)
	}
	var l *os.LinkError
	if errors.As(err, &l) {
		return fmt.Errorf("a file could not be used: %w", l.Err)
	}
	return err
}

// openRegular opens a file for reading, and refuses anything else, such as a
// pipe or a device.
func openRegular(r *os.Root, name string) (*os.File, fs.FileInfo, error) {
	f, err := r.OpenFile(name, os.O_RDONLY|syscall.O_NONBLOCK, 0)
	if err != nil {
		return nil, nil, err
	}
	fi, err := f.Stat()
	if err == nil && !fi.Mode().IsRegular() {
		err = errors.New("something that is not a regular file is in the place of one")
	}
	if err != nil {
		f.Close()
		return nil, nil, err
	}
	return f, fi, nil
}

const header = "SQLite format 3\x00"

func hasHeader(f io.ReaderAt) bool {
	b := make([]byte, len(header))
	_, err := f.ReadAt(b, 0)
	return err == nil && string(b) == header
}

// databaseIn reports whether name is a SQLite database.
func databaseIn(r *os.Root, name string) bool {
	if fi, err := r.Lstat(name); err != nil || !fi.Mode().IsRegular() {
		return false
	}
	f, _, err := openRegular(r, name)
	if err != nil {
		return false
	}
	defer f.Close()
	return hasHeader(f)
}

// sideOf reports whether name is one of the files beside a database.
func sideOf(r *os.Root, name string) bool {
	for _, s := range sides {
		if b, ok := strings.CutSuffix(name, s); ok && b != "" && databaseIn(r, b) {
			return true
		}
	}
	return false
}

const keptBits = fs.ModePerm | fs.ModeSetuid | fs.ModeSetgid | fs.ModeSticky

func ownerOf(fi fs.FileInfo) (uid, gid int) {
	if st, ok := fi.Sys().(*syscall.Stat_t); ok {
		return int(st.Uid), int(st.Gid)
	}
	return -1, -1
}

// copyLive copies the volume of a running app into dst, which it makes.
// Every SQLite database is copied in one consistent state. A link is copied as
// a link, and a pipe, socket or device is left out.
func copyLive(src, dst string) error {
	from, err := os.OpenRoot(src)
	if err != nil {
		return plain(err)
	}
	defer from.Close()
	if err := os.Mkdir(dst, 0o700); err != nil {
		return err
	}
	to, err := os.OpenRoot(dst)
	if err != nil {
		return err
	}
	defer to.Close()
	return plain(copyFolder(from, to))
}

func copyFolder(from, to *os.Root) error {
	d, err := from.Open(".")
	if err != nil {
		return err
	}
	self, err := d.Stat()
	if err != nil {
		d.Close()
		return err
	}
	names, err := d.Readdirnames(-1)
	d.Close()
	if err != nil {
		return err
	}
	for _, n := range names {
		// The app may remove a file at any moment: one that is gone is left out.
		if err := copyEntry(from, to, n); err != nil && !errors.Is(err, fs.ErrNotExist) {
			return err
		}
	}
	// Last, because a folder may not let its owner write.
	return finish(to, ".", self)
}

func copyEntry(from, to *os.Root, name string) error {
	fi, err := from.Lstat(name)
	if err != nil {
		return err
	}
	switch {
	case fi.IsDir():
		in, err := from.OpenRoot(name)
		if err != nil {
			return err
		}
		defer in.Close()
		if now, err := in.Stat("."); err != nil || !os.SameFile(fi, now) {
			return errors.New("a folder was replaced while it was being copied")
		}
		if err := to.Mkdir(name, 0o700); err != nil {
			return err
		}
		out, err := to.OpenRoot(name)
		if err != nil {
			return err
		}
		defer out.Close()
		return copyFolder(in, out)
	case fi.Mode()&fs.ModeSymlink != 0:
		l, err := from.Readlink(name)
		if err != nil {
			return err
		}
		if err := to.Symlink(l, name); err != nil {
			return err
		}
		if uid, gid := ownerOf(fi); os.Geteuid() == 0 {
			return to.Lchown(name, uid, gid)
		}
		return nil
	case !fi.Mode().IsRegular():
		return nil
	}
	if sideOf(from, name) {
		return nil // copied with its database
	}
	if databaseIn(from, name) {
		return copyDatabase(from, to, name)
	}
	f, fi, err := openRegular(from, name)
	if err != nil {
		return err
	}
	defer f.Close()
	return copyOpen(f, fi, to, name)
}

// copyOpen writes what an open file holds to a new file of the same owner,
// mode and time. A file that grows is copied as long as it was at first.
func copyOpen(f *os.File, fi fs.FileInfo, to *os.Root, name string) error {
	w, err := to.OpenFile(name, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o600)
	if err != nil {
		return err
	}
	_, err = io.Copy(w, io.NewSectionReader(f, 0, fi.Size()))
	if cerr := w.Close(); err == nil {
		err = cerr
	}
	if err != nil {
		return err
	}
	return finish(to, name, fi)
}

func finish(to *os.Root, name string, fi fs.FileInfo) error {
	if uid, gid := ownerOf(fi); os.Geteuid() == 0 {
		if err := to.Lchown(name, uid, gid); err != nil {
			return err
		}
	}
	if err := to.Chmod(name, fi.Mode()&keptBits); err != nil {
		return err
	}
	return to.Chtimes(name, fi.ModTime(), fi.ModTime())
}

// ---- a database in use ---------------------------------------------------

// The bytes SQLite's connections lock, from its file format (os.h, wal.c and
// "WAL-mode File Format"). They are never written.
const (
	pendingByte  = 0x40000000
	sharedFirst  = pendingByte + 2
	sharedSize   = 510
	shmCheckpt   = 121 // WAL_CKPT_LOCK
	shmLastRead  = 127 // the last WAL_READ_LOCK
	databaseWait = 30 * time.Second
)

// errBusy: another connection holds a lock, or the files were changed for
// others, so the copy is tried again.
var errBusy = errors.New("the database was in use for the whole time")

// readLock takes a shared lock for this process. Closing any handle of the
// file lets go of it.
func readLock(f *os.File, start, length int64) error {
	l := syscall.Flock_t{Type: syscall.F_RDLCK, Whence: io.SeekStart, Start: start, Len: length}
	err := syscall.FcntlFlock(f.Fd(), syscall.F_SETLK, &l)
	if errors.Is(err, syscall.EAGAIN) || errors.Is(err, syscall.EACCES) {
		return errBusy
	}
	return err
}

func copyDatabase(from, to *os.Root, name string) error {
	for deadline := time.Now().Add(databaseWait); ; time.Sleep(50 * time.Millisecond) {
		err := tryDatabase(from, to, name)
		if !errors.Is(err, errBusy) || time.Now().After(deadline) {
			return err
		}
	}
}

// tryDatabase copies a database and its logs as SQLite would find them after
// a power cut at one moment, without running SQLite on them.
//
// While it holds a reader's lock on the database, no connection changes the
// file, except to move the write-ahead log into it (a checkpoint). While it
// holds a shared lock where a checkpoint and a restart of the log each need
// an exclusive one, neither happens: the log only grows, and a copy that ends
// inside a commit is a copy without that commit. The app goes on reading and
// writing.
func tryDatabase(from, to *os.Root, name string) error {
	for _, s := range append([]string{""}, sides...) {
		if err := to.Remove(name + s); err != nil && !errors.Is(err, fs.ErrNotExist) {
			return err
		}
	}
	db, fi, err := openRegular(from, name)
	if err != nil {
		return err
	}
	defer db.Close()
	// As a reader does: PENDING says that a writer is waiting for readers.
	if err := readLock(db, pendingByte, 1); err != nil {
		return err
	}
	if err := readLock(db, sharedFirst, sharedSize); err != nil {
		return err
	}
	free := syscall.Flock_t{Type: syscall.F_UNLCK, Whence: io.SeekStart, Start: pendingByte, Len: 1}
	if err := syscall.FcntlFlock(db.Fd(), syscall.F_SETLK, &free); err != nil {
		return err
	}
	shm, sfi, err := openRegular(from, name+"-shm")
	if err != nil && !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	if shm != nil {
		defer shm.Close()
		for _, b := range []int64{shmCheckpt, shmLastRead} {
			if err := readLock(shm, b, 1); err != nil {
				return err
			}
		}
	}
	if fi, err = db.Stat(); err != nil {
		return err
	}
	if err := copyOpen(db, fi, to, name); err != nil {
		return err
	}
	for _, s := range []string{"-journal", "-wal"} {
		f, lfi, err := openRegular(from, name+s)
		if errors.Is(err, fs.ErrNotExist) {
			continue
		}
		if err != nil {
			return err
		}
		err = copyOpen(f, lfi, to, name+s)
		f.Close()
		if err != nil {
			return err
		}
	}
	// A connection that came meanwhile, where there was no index to lock, or
	// an app that put another file in place, may have changed what was read.
	now, err := from.Lstat(name)
	if err != nil {
		return err
	}
	if !os.SameFile(now, fi) {
		return errBusy
	}
	now, err = from.Lstat(name + "-shm")
	switch {
	case errors.Is(err, fs.ErrNotExist):
		if shm != nil {
			return errBusy
		}
	case err != nil:
		return err
	case shm == nil || !os.SameFile(now, sfi):
		return errBusy
	}
	return nil
}
