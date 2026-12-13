#!/usr/bin/env python3
"""sqlite-snapshot — consistent copies of the SQLite databases under some paths.

restic reads a live database, its -wal and its -shm at different moments, so a
copy of a busy database can be torn and fail to open. This finds every SQLite
database under the given paths (by its file header) and copies it with
SQLite's online backup API, which reads one consistent state, into
STAGE/<original absolute path>. It prints each live database's path, one per
line, so the caller can leave the live files out of the snapshot and back up
the staged copies instead. restore.sh moves the copies back into place, and the
restore drill runs an integrity check on them.

    sqlite-snapshot STAGE PATH [PATH ...]

SQLITE_SNAPSHOT_EXCLUDE holds the service's BACKUP_EXCLUDE (colon-separated),
and a database it matches is not copied, as restic would leave it out: a
pattern with a slash matches the absolute path or any parent directory, one
without matches any single path component; globs as in fnmatch.

Exits non-zero if any copy fails or fails its quick check.
"""

import fnmatch
import os
import sqlite3
import sys
import urllib.parse

HEADER = b"SQLite format 3\x00"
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
        if p.endswith(SIDE) or os.path.islink(p) or not os.path.isfile(p):
            continue
        try:
            with open(p, "rb") as f:
                if f.read(16) == HEADER:
                    yield os.path.abspath(p)
        except OSError:
            continue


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


def snapshot(src_path, dest):
    os.makedirs(os.path.dirname(dest), mode=0o700, exist_ok=True)
    tmp = dest + ".partial"
    if os.path.exists(tmp):
        os.remove(tmp)
    # Read-only: the copy never writes to the live database.
    src = sqlite3.connect("file:" + urllib.parse.quote(src_path) + "?mode=ro", uri=True, timeout=30)
    dst = sqlite3.connect(tmp)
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
    for path in sys.argv[2:]:
        for db in databases(path):
            if excluded(db, patterns):
                continue
            dest = stage + db
            try:
                if os.path.realpath(dest) == os.path.realpath(db):
                    raise RuntimeError("the copy's destination is the live database itself")
                snapshot(db, dest)
                print(db)
            except Exception as e:  # report every database, then fail
                print(f"sqlite-snapshot: could not copy {db}: {e}", file=sys.stderr)
                failed += 1
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
