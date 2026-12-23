#!/usr/bin/env python3
"""sqlite-snapshot — consistent copies of the SQLite databases under some paths.

restic reads a live database, its -wal and its -shm at different moments, so a
copy of a busy database can be torn and fail to open. This finds every SQLite
database under the given paths (by its file header) and copies it with
SQLite's online backup API, which reads one consistent state, into
STAGE/<original absolute path>. It prints each live database's path, each
followed by a NUL, so the caller can leave the live files out of the snapshot
and back up the staged copies instead. A database whose name holds a control
character is not copied, and a warning says it is backed up as it stands.
Paths are handled as bytes, so a name that is not valid UTF-8 is copied like
any other; if such a name still cannot be copied, a warning says it is backed
up as it stands, and the run does not fail. restore.sh moves the copies back into place, and the
restore drill runs an integrity check on them.

    sqlite-snapshot STAGE PATH [PATH ...]

Each database is opened without following links: the files that SQLite opened
must be the regular files at that path, or nothing is copied from them.

SQLITE_SNAPSHOT_ODD_LIST, when set, names a file to which each database
backed up as it stands is appended, each followed by a NUL, so the caller can
alert about it.

SQLITE_SNAPSHOT_EXCLUDE holds the service's BACKUP_EXCLUDE (colon-separated),
and a database it matches is not copied, as restic would leave it out: a
pattern with a slash matches the absolute path or any parent directory, one
without matches any single path component; globs as in fnmatch.

Exits non-zero if any copy fails or fails its quick check.
"""

import fnmatch
import os
import re
import sqlite3
import stat
import sys
import time
import urllib.parse

HEADER = b"SQLite format 3\x00"
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
SIDE = ("-wal", "-shm", "-journal")


def databases(path):
    """Yield every SQLite database file at or under path."""
    if os.path.islink(path):
        return
    if os.path.isfile(path):
        candidates = [path]
    else:
        candidates = []
        for root, dirs, files in os.walk(path):
            dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
            candidates.extend(os.path.join(root, f) for f in files)
    for p in candidates:
        if os.path.islink(p) or not os.path.isfile(p):
            continue
        # X-wal, X-shm and X-journal are SQLite's own files only beside a
        # database X; any other file of such a name is judged by its header
        # like the rest (r17 A2.2, round 19 B1).
        side = next((s for s in SIDE if p.endswith(s)), None)
        if side and is_database(p[: -len(side)]):
            continue
        if is_database(p):
            yield os.path.abspath(p)


def is_database(p):
    """Whether p is a plain file that begins with the SQLite header."""
    if os.path.islink(p) or not os.path.isfile(p):
        return False
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with open(fd, "rb") as f:
            return stat.S_ISREG(os.fstat(fd).st_mode) and f.read(16) == HEADER
    except OSError:
        return False


def utf8(path):
    """Whether path's bytes are valid UTF-8."""
    try:
        os.fsencode(path).decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def excluded(db, patterns):
    """Whether restic would leave db out under these --exclude patterns."""
    parts = db.split("/")
    prefixes = ["/".join(parts[:i]) for i in range(2, len(parts) + 1)]
    for pat in patterns:
        if "/" in pat:
            pat = pat.rstrip("/")
            if any(fnmatch.fnmatchcase(p, pat) for p in prefixes):
                return True
        elif any(fnmatch.fnmatchcase(c, pat) for c in parts if c):
            return True
    return False


def open_folder(path, links, depth=0):
    """Open the folder at an absolute path one part at a time, each beneath the
    last. Returns its descriptor, and whether nobody but root (or the user
    running this) can write in any folder on the way. A link is followed only
    there, among the first `links` parts, such as /var/run, and never at or below
    a Docker volume's _data."""
    fd, trusted = os.open("/", os.O_RDONLY | os.O_DIRECTORY), True
    parts = [p for p in path.split("/") if p]
    try:
        for i, part in enumerate(parts):
            here = os.fstat(fd)
            trusted = trusted and here.st_uid in (0, os.geteuid()) and not here.st_mode & 0o022
            if stat.S_ISLNK(os.stat(part, dir_fd=fd, follow_symlinks=False).st_mode):
                if not trusted or i >= links or depth > 8:
                    raise RuntimeError("a link is in its path")
                target = os.path.join("/", *parts[:i], os.readlink(part, dir_fd=fd))
                below, trusted = open_folder(target, target.count("/"), depth + 1)
            else:
                below = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = below
            trusted = trusted and part != "_data"
        return fd, trusted
    except BaseException:
        os.close(fd)
        raise


def open_files():
    """The files this process has open: {descriptor: its fstat}."""
    listing = "/proc/self/fd" if os.path.isdir("/proc/self/fd") else "/dev/fd"
    found = {}
    for name in os.listdir(listing):
        try:
            found[int(name)] = os.fstat(int(name))
        except OSError:
            pass  # the listing's own descriptor, closed by now
    return found


def files_at(db, links):
    """(device, inode) of the database at db, and the set of those of it and its
    -wal and -shm. Only regular files count, and no link is followed. They are
    not opened, because closing one would drop SQLite's locks on it."""
    folder, _ = open_folder(os.path.dirname(db), links)
    found = {}
    try:
        for side in ("", "-wal", "-shm"):
            try:
                s = os.stat(os.path.basename(db) + side, dir_fd=folder, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if stat.S_ISREG(s.st_mode):
                found[side] = (s.st_dev, s.st_ino)
    finally:
        os.close(folder)
    return found.get(""), set(found.values())


def connect(db, links):
    """Open db read-only, in a read transaction, and check that the files that
    SQLite has open are the ones at db. SQLite opens by name, so the check is on
    its descriptors. The transaction keeps the -wal and -shm in place while they
    are compared."""
    before = {fd: (s.st_dev, s.st_ino) for fd, s in open_files().items()}
    # Read-only: the copy never writes to the live database.
    # quote() of the path's bytes: a name that is not valid UTF-8 (held as
    # surrogates in a str) cannot be encoded as UTF-8, and SQLite decodes each
    # %XX back to the byte it stands for.
    src = sqlite3.connect("file:" + urllib.parse.quote(os.fsencode(db)) + "?mode=ro", uri=True, timeout=30,
                          isolation_level=None)
    try:
        src.execute("BEGIN")
        src.execute("SELECT count(*) FROM sqlite_master").fetchone()
        opened = {(s.st_dev, s.st_ino) for fd, s in open_files().items()
                  if stat.S_ISREG(s.st_mode) and before.get(fd) != (s.st_dev, s.st_ino)}
        main_file, allowed = files_at(db, links)
        if main_file not in opened or not opened <= allowed:
            raise RuntimeError("the files that were opened are not the ones at its path")
        return src
    except BaseException:
        src.close()
        raise


def snapshot(src_path, dest, top):
    """Copy the database at src_path, found at or under top, to dest."""
    # Only the folders above top may be reached through a link.
    links = len([p for p in top.split("/") if p]) - 1
    os.makedirs(os.path.dirname(dest), mode=0o700, exist_ok=True)
    tmp = dest + ".partial"
    if os.path.exists(tmp):
        os.remove(tmp)
    # An app may replace its database by renaming a new one over it, so a
    # mismatch is tried again.
    for attempt in range(3):
        try:
            src = connect(src_path, links)
            break
        except (RuntimeError, OSError):
            if attempt == 2:
                raise
            time.sleep(0.2)
    dst = sqlite3.connect(os.fsencode(tmp))
    try:
        src.backup(dst)
        ok = dst.execute("PRAGMA quick_check").fetchone()[0]
        if ok != "ok":
            raise RuntimeError("quick_check on the copy said: " + str(ok)[:200])
    finally:
        dst.close()
        src.close()
    os.chmod(tmp, 0o600)
    os.replace(tmp, dest)


def main():
    if len(sys.argv) < 3:
        sys.exit(__doc__.strip().splitlines()[-3])
    raw = sys.argv[1]
    # The stage must be a real absolute directory other than /. An empty or
    # relative stage once resolved to the current directory, and / would make
    # each copy's destination the live database itself (2026-12-04).
    if not raw or not os.path.isabs(raw):
        sys.exit("sqlite-snapshot: the staging directory must be an absolute path")
    stage = os.path.realpath(raw)
    if stage == "/" or not os.path.isdir(stage):
        sys.exit(f"sqlite-snapshot: {raw} is not a usable staging directory")
    patterns = [p for p in os.environ.get("SQLITE_SNAPSHOT_EXCLUDE", "").split(":") if p]
    failed = 0
    odd_list = os.environ.get("SQLITE_SNAPSHOT_ODD_LIST", "")

    def backed_up_as_it_stands(db):
        if odd_list:
            with open(odd_list, "ab") as f:
                f.write(os.fsencode(db) + b"\0")

    for path in sys.argv[2:]:
        for db in databases(path):
            if excluded(db, patterns):
                continue
            # A name with a line break or other control character cannot be
            # named to restic exactly, so the database is backed up as it
            # stands, not through the online backup.
            if CONTROL.search(db):
                print(f"sqlite-snapshot: warning: {db!r} has a control character in its name, so it is backed "
                      "up as it stands, not through SQLite's online backup", file=sys.stderr)
                backed_up_as_it_stands(db)
                continue
            dest = stage + db
            try:
                if os.path.realpath(dest) == os.path.realpath(db):
                    raise RuntimeError("the copy's destination is the live database itself")
                snapshot(db, dest, os.path.abspath(path))
                # NUL-separated: a path may hold any byte but NUL.
                # Written as bytes, so a name that is not UTF-8 reaches the
                # caller exactly.
                sys.stdout.buffer.write(os.fsencode(db) + b"\0")
                sys.stdout.buffer.flush()
            except Exception as e:  # report every database, then fail
                if not utf8(db):
                    print(f"sqlite-snapshot: warning: {db!r} has a name that is not valid UTF-8 and could not be "
                          f"copied ({e}), so it is backed up as it stands, not through SQLite's online backup",
                          file=sys.stderr)
                    # The failed copy leaves nothing in staging.
                    try:
                        os.remove(os.fsencode(dest) + b".partial")
                    except FileNotFoundError:
                        pass
                    backed_up_as_it_stands(db)
                    continue
                print(f"sqlite-snapshot: could not copy {db!r}: {e}", file=sys.stderr)
                failed += 1
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
