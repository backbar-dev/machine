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

Each database is opened as its owner, in a child process that can reach only
the database's folder. The copy's quick check runs in this process. A database
that its app replaces meanwhile is tried again. One that has gone is tried once
more at the end, and then listed as if it were copied, with a warning, so that
the caller never saves the live file. When opening databases has taken
OPENING_LIMIT seconds in all, the run exits 3 without trying the rest.

    sqlite-snapshot --check TOP DATABASE

runs a quick check on a live database at or under TOP, opened in the same way,
for vps-sqlite-watch. It prints the milliseconds that opening it took, and then
what it found. It exits 0 when the database is sound, 1 when it is corrupt, 3
when it could not be checked and 4 when the file is not a database.

SQLITE_SNAPSHOT_ODD_LIST, when set, names a file to which each database
backed up as it stands is appended, each followed by a NUL, so the caller can
alert about it.

SQLITE_SNAPSHOT_GONE_LIST does the same for each database that had gone.
SQLITE_SNAPSHOT_SPACE_FILE, when set, names a file for the number of MB that the
disk lacks, when there was no space for a copy.

A database whose copy would leave less than RESERVE bytes free on the staging
disk is not copied, and the run fails. The size is the database's number of
pages times its page size.

SQLITE_SNAPSHOT_EXCLUDE holds the service's BACKUP_EXCLUDE (colon-separated),
and a database it matches is not copied, as restic would leave it out: a
pattern with a slash matches the absolute path or any parent directory, one
without matches any single path component; globs as in fnmatch.

Exits non-zero if any copy fails or fails its quick check.
"""

import errno
import fnmatch
import json
import os
import re
import select
import signal
import sqlite3
import stat
import sys
import time
import urllib.parse

HEADER = b"SQLite format 3\x00"
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
SIDE = ("-wal", "-shm", "-journal")
# The seconds that opening a database may take, and then reading it.
OPEN_LIMIT, READ_LIMIT = 60, 1800
GRACE = 5  # how much later a child ends itself, if this process has not
OPENING_LIMIT = 180  # the seconds that opening all databases may take together
opening = 0.0  # what they have taken so far
OPENED = b"opened\n"
RESERVE = 1 << 30  # what the copies leave free on the disk
SMALL = 64 << 20   # but copies of this size in all are always made
in_reserve = 0     # the size of those copies so far
# SQLite's result codes: READONLY and CANTOPEN; CORRUPT and NOTADB.
NO_WRITE, CORRUPT = (8, 14), (11, 26)


class Failed(Exception):
    """A database could not be read. code is SQLite's result code, or None."""
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


class NoSpace(Exception):
    """The copy of a database, of size bytes, would leave too little space."""
    def __init__(self, size):
        super().__init__(f"its copy of {(size >> 20) + 1} MB would leave less than {RESERVE >> 20} MB free on the disk")
        self.size = size


class OutOfTime(Exception):
    """Opening databases has taken OPENING_LIMIT in all."""


class Gone(Exception):
    """A database that was found is no longer there."""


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


def open_folder(path, links, depth=0, make=False):
    """Open the folder at an absolute path one part at a time, each beneath the
    last. Returns its descriptor, and whether nobody but root (or the user
    running this) can write in any folder on the way. A link is followed only
    there, among the first `links` parts, such as /var/run, and never at or below
    a Docker volume's _data. With make, a folder that is missing is made."""
    fd, trusted = os.open("/", os.O_RDONLY | os.O_DIRECTORY), True
    parts = [p for p in path.split("/") if p]
    try:
        for i, part in enumerate(parts):
            here = os.fstat(fd)
            trusted = trusted and here.st_uid in (0, os.geteuid()) and not here.st_mode & 0o022
            if make:
                try:
                    os.mkdir(part, 0o755, dir_fd=fd)
                except FileExistsError:
                    pass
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


def look(folder, name):
    """The stat of the database called name in the open folder."""
    s = os.stat(name, dir_fd=folder, follow_symlinks=False)
    if not stat.S_ISREG(s.st_mode):
        raise RuntimeError("it is not a regular file")
    return s


def state(name):
    """What changes when the file called name in the current folder does."""
    try:
        s = os.stat(name, follow_symlinks=False)
        return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns
    except OSError:
        return None


def in_use(name):
    """Whether the database has a -wal or a -journal, whatever that is."""
    return any(os.path.lexists(name + side) for side in ("-wal", "-journal"))


def connect(name, options):
    """Open the database called name in the current folder, in a read
    transaction, so that SQLite opens every file it needs now."""
    # quote() of the name's bytes: a name that is not valid UTF-8 (held as
    # surrogates in a str) cannot be encoded as UTF-8, and SQLite decodes each
    # %XX back to the byte it stands for.
    src = sqlite3.connect("file:" + urllib.parse.quote(os.fsencode(name)) + options, uri=True, timeout=30,
                          isolation_level=None)
    src.execute("BEGIN")
    src.execute("SELECT count(*) FROM sqlite_master").fetchone()
    return src


def child(folder, name, found, work, prepare, answer):
    """In the child process: open the database as its owner, with its folder as
    the root folder, and return [kind, value, code] for the parent."""
    try:
        # The alarm ends this process if its parent has gone.
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        signal.alarm(OPEN_LIMIT + GRACE)
        ready = prepare()
        os.fchdir(folder)
        # Another user can only read what is theirs, so nothing changes.
        if os.geteuid() == 0:
            os.chroot(".")
            os.setgroups([])
            os.setgid(found.st_gid)
            os.setuid(found.st_uid)
        still = None
        try:
            src = connect(name, "?mode=ro")
        except sqlite3.OperationalError as e:
            # A WAL database whose folder its owner cannot write in, and that no
            # app has open: there is no -wal, and SQLite cannot make one. It is
            # read as it stands, and must be the same file afterwards.
            if getattr(e, "sqlite_errorcode", 14) & 0xFF not in NO_WRITE:
                raise
            if in_use(name):  # perhaps an app has just opened it
                return ["again", str(e), None]
            still = state(name)
            src = connect(name, "?mode=ro&immutable=1")
        if (state(name) or ())[:2] != (found.st_dev, found.st_ino):
            return ["again", "it was replaced while it was being opened", None]
        signal.alarm(READ_LIMIT + GRACE)
        os.write(answer, OPENED)
        value = work(src, ready)
        if still and (state(name) != still or in_use(name)):
            return ["again", "it changed while it was being read", None]
        return ["done", value, None]
    except BaseException as e:
        same = (state(name) or ())[:2] == (found.st_dev, found.st_ino)
        return ["failed" if same else "again", str(e) or type(e).__name__, getattr(e, "sqlite_errorcode", None)]


def read_once(db, links, work, prepare):
    if opening >= OPENING_LIMIT:
        raise OutOfTime(f"opening databases has taken more than {OPENING_LIMIT} seconds")
    name = os.path.basename(db)
    folder, _ = open_folder(os.path.dirname(db), links)
    try:
        found = look(folder, name)
        answers, answer = os.pipe()
        pid = os.fork()
        if pid == 0:
            try:
                os.write(answer, json.dumps(child(folder, name, found, work, prepare, answer)).encode())
            finally:
                os._exit(0)
        os.close(answer)
        try:
            said = listen(answers)
        finally:
            # It has finished, or it must.
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
            os.close(answers)
    finally:
        os.close(folder)
    kind, value, code = json.loads(said or b'["failed", "reading it ended early", null]')
    if kind == "again":
        raise RuntimeError(value)
    if kind == "failed":
        raise Failed(value, code)
    return value


def listen(answers):
    """What the child process says, until it ends or its time is up. It says
    OPENED first, once the database is open."""
    global opening
    start, said, opened = time.monotonic(), b"", False
    deadline = start + OPEN_LIMIT
    try:
        while True:
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([answers], [], [], left)[0]:
                raise Failed("it took too long to read" if opened else "it took too long to open")
            part = os.read(answers, 65536)
            if not part:
                return said.removeprefix(OPENED)
            said += part
            if not opened and said.startswith(OPENED):
                opened = True
                opening += time.monotonic() - start
                deadline = time.monotonic() + READ_LIMIT
    finally:
        if not opened:
            opening += time.monotonic() - start


def read(db, top, work, prepare=lambda: None):
    """Return work(connection, prepare()) for the database at db, found at or
    under top. Both run in a child process: prepare as this user, and work as the
    database's owner, with the database's folder as the root folder."""
    # Only the folders above top may be reached through a link.
    links = len([p for p in top.split("/") if p]) - 1
    # An app may replace its database by renaming a new one over it.
    for attempt in range(3):
        if attempt:
            time.sleep(0.2)
        try:
            return read_once(db, links, work, prepare)
        except (RuntimeError, OSError) as e:
            error = e
    raise Gone("it is no longer there") if isinstance(error, FileNotFoundError) else error


def snapshot(src_path, dest, top):
    """Copy the database at src_path, found at or under top, to dest."""
    global in_reserve
    os.makedirs(os.path.dirname(dest), mode=0o700, exist_ok=True)
    tmp = dest + ".partial"

    def discard():
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass

    def prepare():
        discard()
        dst = sqlite3.connect(os.fsencode(tmp))
        # The copy needs no file but the one that is open now.
        dst.execute("PRAGMA journal_mode=off")
        disk = os.statvfs(os.path.dirname(tmp))
        return dst, disk.f_bavail * disk.f_frsize

    def copy(src, ready):
        dst, free = ready
        size = src.execute("PRAGMA page_count").fetchone()[0] * src.execute("PRAGMA page_size").fetchone()[0]
        beyond = size > free - RESERVE
        if beyond and (in_reserve + size > SMALL or size > free):
            return "no space", size
        src.backup(dst)
        dst.close()
        return "copied", size if beyond else 0

    try:
        said, size = read(src_path, top, copy, prepare)
        if said == "no space":
            raise NoSpace(size)
        in_reserve += size
        # immutable: the copy is one whole file, so nothing is made beside it.
        dst = sqlite3.connect("file:" + urllib.parse.quote(os.fsencode(tmp)) + "?mode=ro&immutable=1", uri=True)
        try:
            ok = dst.execute("PRAGMA quick_check").fetchone()[0]
        finally:
            dst.close()
        if ok != "ok":
            raise RuntimeError("quick_check on the copy said: " + str(ok)[:200])
    except BaseException:
        discard()
        raise
    os.chmod(tmp, 0o600)
    # A database can itself be a copy that its app made. A restore says when.
    # The time is read after the copying, so that it is never too early.
    try:
        saved = os.lstat(src_path).st_mtime
        os.utime(tmp, (saved, saved))
    except FileNotFoundError:
        pass  # the app has removed it since
    os.replace(tmp, dest)


def check(top, db):
    """Print the milliseconds spent on opening the live database at db, and then
    what a quick check of it finds. Return the exit status that --check documents."""
    try:
        if is_database(db):
            rows = read(db, os.path.abspath(top),
                        lambda src, _: [r[0] for r in src.execute("PRAGMA quick_check(10)")])
            status, said = 0 if rows == ["ok"] else 1, "\n".join(rows)
        else:
            status, said = 4, "not a database"
    except Exception as e:  # never Python's own status 1, which means corrupt here
        code = getattr(e, "code", None)
        status, said = 1 if code is not None and code & 0xFF in CORRUPT else 3, str(e) or type(e).__name__
    print(f"{round(opening * 1000)}\n" + said.encode("utf-8", "backslashreplace").decode())
    return status


def main():
    if len(sys.argv) == 4 and sys.argv[1] == "--check":
        sys.exit(check(sys.argv[2], os.path.abspath(sys.argv[3])))
    if len(sys.argv) < 3:
        sys.exit("usage: sqlite-snapshot STAGE PATH [PATH ...] | --check TOP DATABASE")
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
    refused = 0  # the size of the databases for which there was no space
    full = False  # whether the disk was full already

    def note(db, setting):
        """Add db to the list that the setting names, if it names one."""
        if os.environ.get(setting):
            with open(os.environ[setting], "ab") as f:
                f.write(os.fsencode(db) + b"\0")

    def backed_up_as_it_stands(db):
        note(db, "SQLITE_SNAPSHOT_ODD_LIST")

    def listed(db):
        # NUL-separated: a path may hold any byte but NUL. Written as bytes, so
        # a name that is not UTF-8 reaches the caller exactly.
        sys.stdout.buffer.write(os.fsencode(db) + b"\0")
        sys.stdout.buffer.flush()

    def copy(db, top):
        """Copy db and list it, and return 1 if that failed."""
        nonlocal refused, full
        dest = stage + db
        try:
            if os.path.realpath(dest) == os.path.realpath(db):
                raise RuntimeError("the copy's destination is the live database itself")
            snapshot(db, dest, top)
            listed(db)
        except (Gone, OutOfTime):
            raise
        except Exception as e:  # report every database, then fail
            if isinstance(e, NoSpace):
                refused += e.size
            elif getattr(e, "errno", None) == errno.ENOSPC or getattr(e, "code", None) == 13:  # SQLITE_FULL
                full = True
            if not utf8(db):
                print(f"sqlite-snapshot: warning: {db!r} has a name that is not valid UTF-8 and could not be "
                      f"copied ({e}), so it is backed up as it stands, not through SQLite's online backup",
                      file=sys.stderr)
                backed_up_as_it_stands(db)
                return 0
            print(f"sqlite-snapshot: could not copy {db!r}: {e}", file=sys.stderr)
            return 1
        return 0

    gone = []
    try:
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
                try:
                    failed += copy(db, os.path.abspath(path))
                except Gone:
                    gone.append((db, os.path.abspath(path)))
        for db, top in gone:
            try:
                failed += copy(db, top)
            except Gone as e:
                print(f"sqlite-snapshot: warning: {db!r} was not copied: {e}", file=sys.stderr)
                listed(db)
                note(db, "SQLITE_SNAPSHOT_GONE_LIST")
    except OutOfTime as e:
        print(f"sqlite-snapshot: {e}, so the rest of these databases were not copied", file=sys.stderr)
        sys.exit(3)
    if (refused or full) and os.environ.get("SQLITE_SNAPSHOT_SPACE_FILE"):
        disk = os.statvfs(stage)
        missing = refused + RESERVE - disk.f_bavail * disk.f_frsize
        if missing > 0:  # not when the disk lacks only inodes
            with open(os.environ["SQLITE_SNAPSHOT_SPACE_FILE"], "w") as f:
                f.write(str((missing >> 20) + 1))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
