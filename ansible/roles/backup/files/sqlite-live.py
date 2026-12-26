#!/usr/bin/env python3
"""sqlite-live.py: find the SQLite database that an app opens, for restore.sh,
restore-drill.sh and backup.sh.

Some apps make a copy of their database in a folder of its own, and some
services back up that folder alone. Restored to its own path, such a copy lies
beside the database that the app opens. This finds that database.

  sqlite-live.py find VOLUMES PATHS SQLITE NAME LIVE < restic ls --json
      One line for each copy that belongs somewhere else: the path of the
      database that the app opens, the path of the copy, and the time of the
      copy, with tabs between them. When SQLITE_LIVE names the database and
      nothing says which of several copies is meant, the line begins with
      "untouched" and a tab, and names the newest copy: a restore leaves that
      database as it is. Otherwise, when it cannot tell, the reasons go to
      standard error, and it exits 1.
  sqlite-live.py warn VOLUMES PATHS LIVE LIST
      For a new backup of the databases in LIST, each followed by a NUL: one
      line for each copy that a restore would treat in that way, or refuse. It
      holds the path of the copy, a tab, and the database or nothing. When
      LIVE is set, only databases that a restore would leave as they are have
      a line: "untouched", a tab, and the database.
  sqlite-live.py fold FILE
      Write what the -wal or -journal file beside a private copy of a database
      holds into the database, and check it. The copy's folder is private too.
  sqlite-live.py counts FILE
      The tables of a database and their numbers of rows, as JSON.

VOLUMES is Docker's folder of volumes, PATHS the paths to restore or to back
up, separated by colons, SQLITE the folder in the snapshot that holds the
copies that backup.sh made, NAME the service, and LIVE its setting SQLITE_LIVE.
The containers are read from Docker, whether they run or not. Their settings
hold secrets, so this prints nothing of them but the paths of databases.

What names the database, the first that applies:
  1. SQLITE_LIVE.
  2. A setting or an argument of a container that can write to the copy: a
     path with the same file name outside the folders for copies.
  3. When no setting names a database: a database of the same name in the
     folder above the copy's.
A database that the backup itself holds needs none of this. Every path found
is inside a volume or folder that the service's containers can write to, and
no link is followed. Run: python3 -I sqlite-live.py
"""
import datetime
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import time

HEADER = b"SQLite format 3\0"
JOURNAL_MAGIC = bytes.fromhex("d9d505f920a163d7")
WORDS = re.compile(r"(?i)(^|[^a-z0-9])(snapshots?|backups?|dumps?|cop(y|ies)|exports?|bak)([^a-z0-9]|$)")
DATABASE = re.compile(r"\.(db3?|sqlite3?)$")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def within(path, above):
    return above == "/" or path == above or path.startswith(above + "/")


def clean(path):
    return os.path.normpath("/" + path.lstrip("/"))


def is_database(path):
    """Whether the path is a regular file that begins as an SQLite database. A
    setting can name anything: a folder, a device, or nothing that is here."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        return stat.S_ISREG(os.fstat(fd).st_mode) and os.read(fd, len(HEADER)) == HEADER
    except OSError:
        return False
    finally:
        os.close(fd)


def paths_in(environment, words):
    """Each absolute path that a container's settings hold, with the name of
    its setting."""
    named = [e.partition("=")[::2] for e in environment or []]
    before = ""
    for word in words or []:
        key, equals, value = word.partition("=")
        named.append((key, value) if equals else (before, word))
        before = word if word.startswith("-") else ""
    for key, value in named:
        value = re.sub(r"^[A-Za-z][A-Za-z0-9+.-]*:(//)?", "", value).partition("?")[0]
        if value.startswith("/") and ".." not in value.split("/") and not CONTROL.search(value):
            yield key, clean(value)


class Service:
    def __init__(self, volumes, paths, live, containers):
        self.volumes = os.path.normpath(volumes)
        self.paths = [clean(p) for p in paths.split(":") if p]
        self.live = [p for p in live.split(":") if p]
        self.containers = []
        self.uncertain = set()  # the reasons for which only a person can tell
        for mounts, environment, entrypoint, arguments in containers:
            found = {}
            for m in mounts or []:
                source = f"{self.volumes}/{m['Name']}/_data" if m.get("Type") == "volume" and m.get("Name") else m.get("Source")
                if source and m.get("Destination"):
                    found[clean(m["Destination"])] = clean(source), m.get("RW", False)
            self.containers.append((found, list(paths_in(environment, (entrypoint or []) + (arguments or [])))))

    def data_folder(self, copy):
        """The volume or the mounted folder that holds the copy."""
        if within(copy, self.volumes) and copy != self.volumes:
            return "/".join([self.volumes, copy[len(self.volumes) + 1:].split("/")[0], "_data"])
        sources = [s for found, _ in self.containers for s, _ in found.values() if s != "/" and within(copy, s)]
        return max(sources, key=len, default=os.path.dirname(next(p for p in self.paths if within(copy, p))))

    def of(self, copy):
        """The containers that can write to the copy."""
        return [(found, named) for found, named in self.containers
                if any(write and within(copy, source) for source, write in found.values())]

    def folders(self, copy):
        """Where the service can keep the database that the copy is of."""
        return {self.data_folder(copy)} | {source for found, _ in self.of(copy) for source, write in found.values() if write and source != "/"}

    def settings(self, copy):
        """What the settings of those containers name: the setting, the path on
        this server, and whether the name or the folder is one for copies."""
        for found, named in self.of(copy):
            for key, path in named:
                at = max((d for d in found if within(path, d)), key=len, default=None)
                if at and found[at][1]:
                    yield key, clean(found[at][0] + "/" + path[len(at.rstrip("/")):]), bool(WORDS.search(key) or WORDS.search(os.path.dirname(path)))

    def is_copy(self, path):
        """Whether a file of the backup is in a folder for copies."""
        return bool(WORDS.search(os.path.dirname(path[len(self.data_folder(path)):])))

    def refusal(self, target, copy):
        """Why a restore may not write to TARGET, or nothing."""
        folder = max((f for f in self.folders(copy) if within(target, f) and target != f), key=len, default=None)
        if not target.startswith("/") or clean(target) != target or CONTROL.search(target) or folder is None \
                or within(target, self.volumes) and target[len(self.volumes) + 1:].split("/")[0].endswith("_guard"):
            return "is not in a folder that the service keeps its data in"
        path = folder
        for part in target[len(folder.rstrip("/")) + 1:].split("/"):
            path = os.path.join(path, part)
            try:
                kind = os.lstat(path).st_mode
            except (FileNotFoundError, NotADirectoryError):
                return None
            except OSError as e:
                return f"cannot be restored, because {path!r} cannot be read ({e.strerror})"
            if stat.S_ISLNK(kind):
                return f"cannot be restored, because {path!r} is a link"
        return None if stat.S_ISREG(kind) else "is not a regular file"

    def judge(self, copy, held):
        """The databases that the copy can be of: None when the copy has its
        own place, and an empty set when there is one that is not known."""
        name, settings = os.path.basename(copy), list(self.settings(copy))
        if copy in self.live:
            return None
        chosen = {p for p in self.live if os.path.basename(p) == name} or (set(self.live) if len(self.live) == 1 and [p for p in held if self.is_copy(p)] == [copy] else set())
        if chosen:
            return None if chosen & held else chosen
        own = {path for _, path, for_copies in settings if not for_copies}
        if copy in {path for key, path, _ in settings if not WORDS.search(key)}:
            return None
        found = {p for p in own if os.path.basename(p) == name and p != copy}
        above = os.path.join(os.path.dirname(os.path.dirname(copy)), name)
        if not found and not any(DATABASE.search(p) or is_database(p) for p in own) and within(above, self.data_folder(copy)) \
                and (above in held or is_database(above)):
            found = {above}
        if found & held:
            return None
        copied = self.is_copy(copy) or any(path == copy for _, path, _ in settings)
        return (found if copied else set()) if found or copied else None

    def find(self, copies, held):
        """What belongs where, {database: copy}, [(copy, reason)] for what
        cannot be told, and {database: copies} for each database of
        SQLITE_LIVE that a restore leaves alone, as one of several copies
        would have to be chosen."""
        wanted, unknown, places, refused = {}, [], {}, []
        unsure = []
        for copy in sorted(copies):
            found = self.judge(copy, held)
            if found is not None and len(found) == 1:
                wanted.setdefault(found.pop(), []).append(copy)
            elif found is not None:
                unknown.append(copy)
        for target, of in wanted.items():
            named = [c for c in of if any(path == c for _, path, _ in self.settings(c))]
            of = named if len(of) > 1 and len(named) == 1 else of
            why = f"The file {target!r} {self.refusal(target, of[0])}." if self.refusal(target, of[0]) else None
            if len(of) > 1 and not why and target in self.live:
                unsure += of
                continue
            if len(of) > 1:
                why = f"Each of these files can be a copy of {target!r}: {', '.join(map(repr, of))}."
                self.uncertain.add(why)
            if why:
                refused.append((of[0], why))
            else:
                places[target] = of[0]
        for copy in unknown:
            folder = self.data_folder(copy)
            beside = [p for p in held if self.data_folder(p) == folder]
            # A folder of old copies beside the database itself is only a folder.
            if any(not self.is_copy(p) and p not in unknown for p in beside) and self.is_copy(copy):
                continue
            named = {p for _, p, for_copies in self.settings(copy) if DATABASE.search(p) and not for_copies}
            if any(p in places.values() for p in beside) and not named - set(places):
                continue
            if self.live:
                unsure.append(copy)
                continue
            why = (f"The backup holds {copy!r}, which seems to be a copy that the app makes of its database, and nothing says for certain which file the app opens."
                   + (f" The settings of its containers name {', '.join(map(repr, sorted(named)))}." if named else ""))
            self.uncertain.add(why)
            refused.append((copy, why))
        untouched = {}
        for target in self.live if unsure else ():
            # A database that the backup holds needs no copy.
            if target in held or target in places:
                continue
            of = [c for c in unsure if os.path.basename(c) == os.path.basename(target)] or unsure
            if self.refusal(target, of[0]):
                refused.append((of[0], f"The file {target!r} {self.refusal(target, of[0])}."))
            else:
                untouched[target] = of
        return places, refused, untouched


def containers():
    """[mounts, environment, entrypoint, arguments] of each container."""
    if not shutil.which("docker"):
        return []
    wanted = "[{{json .Mounts}},{{json .Config.Env}},{{json .Config.Entrypoint}},{{json .Config.Cmd}}]"
    for attempt in range(3):  # one can be removed between the two commands
        time.sleep(attempt)
        try:
            ids = subprocess.run(["docker", "ps", "--all", "--quiet", "--no-trunc"], capture_output=True, text=True, timeout=60, check=True).stdout.split()
            found = subprocess.run(["docker", "inspect", "--type", "container", "--format", wanted, "--", *ids],
                                   capture_output=True, text=True, timeout=60, check=True).stdout if ids else ""
            return [json.loads(line) for line in found.splitlines() if line.strip()]
        except (subprocess.SubprocessError, ValueError):
            pass
    sys.exit("Docker did not list its containers.")


def find(volumes, paths, sqlite, name, live):
    service, sqlite, times, plain = Service(volumes, paths, live, containers()), os.path.normpath(sqlite), {}, {}
    for entry in map(json.loads, filter(str.strip, sys.stdin)):
        path = entry.get("path") or ""
        if entry.get("type") != "file":
            continue
        if path.startswith(sqlite + "/"):
            times[path[len(sqlite):]] = entry.get("mtime") or ""
        elif DATABASE.search(path):
            plain[path] = entry.get("mtime") or ""
    copies = {p for p in times if any(within(p, above) for above in service.paths)}
    held = copies | {p for p in plain if any(within(p, above) for above in service.paths)}
    # An old snapshot, or one with SQLITE_SNAPSHOT=false, holds the files as
    # they stood. Whether such a file is a database is seen once it is read, so
    # it is only given a place, and never the reason for a refusal.
    places, refused, untouched = service.find(copies or held, held)
    refused, times = [r for r in refused if copies], {**plain, **times}
    for target in [*places, *untouched]:
        if ":" in target:
            refused.append((target, f"The path {target!r} holds a colon."))
    # On a new server no database of the app can be lost, so a file that only a
    # person can place does not keep the others from coming back.
    if os.environ.get("RESTORE_START_DATABASES") == "true" and all(why in service.uncertain and not CONTROL.search(c) for c, why in refused):
        for copy, _ in refused:
            sys.stdout.buffer.write(os.fsencode(f"unsure\t{copy}\t{utc(times[copy]) or 'an unknown time'}\n"))
        refused = []
    if refused:
        for _, why in refused:
            print(why.encode("utf-8", "backslashreplace").decode(), file=sys.stderr)
        print(f"Set SQLITE_LIVE in the settings of {name!r} to the file that the app opens (docs/09-recovery.md, \"A backup of the app's own copy\"), and restore again.", file=sys.stderr)
        sys.exit(1)
    for target, copy in places.items():
        sys.stdout.buffer.write(os.fsencode(f"{target}\t{copy}\t{utc(times[copy]) or 'an unknown time'}\n"))
    for target, of in untouched.items():
        copy = max(of, key=lambda c: (utc(times[c]), c))
        sys.stdout.buffer.write(os.fsencode(f"untouched\t{target}\t{copy}\t{utc(times[copy]) or 'an unknown time'}\n"))


def utc(time_of_file):
    at = re.match(r"(\d{4}-\d\d-\d\d)T(\d\d:\d\d:\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d)$", time_of_file)
    if not at:
        return ""
    day, clock, zone = at.groups()
    at = datetime.datetime.fromisoformat(f"{day}T{clock}{zone.replace('Z', '+00:00')}")
    return at.astimezone(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def warn(volumes, paths, live, names):
    with open(names, "rb") as f:
        held = {os.fsdecode(n) for n in f.read().split(b"\0") if n}
    places, refused, untouched = Service(volumes, paths, live, containers()).find(held, held)
    if live:
        sys.stdout.buffer.writelines(os.fsencode(f"untouched\t{t}\n") for t in untouched)
        return
    for copy, target in [(c, t) for t, c in places.items()] + [(c, "") for c, _ in refused]:
        sys.stdout.buffer.write(os.fsencode(f"{copy}\t{target}\n"))


def counts(path):
    c = sqlite3.connect(f"file:{path.replace('%', '%25').replace('?', '%3f').replace('#', '%23')}?mode=ro&immutable=1", uri=True)
    c.execute("PRAGMA trusted_schema = OFF")
    found = {}
    for (table,) in c.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name").fetchall():
        try:
            found[table] = c.execute('SELECT count(*) FROM "' + table.replace('"', '""') + '"').fetchone()[0]
        except sqlite3.OperationalError:
            found[table] = None  # a virtual table whose module is not here
    print(json.dumps(found))


def fold(path):
    # At its end a -journal file can name another file, which SQLite deletes
    # once the changes are taken back. The app wrote that name.
    if os.path.lexists(path + "-journal"):
        if not stat.S_ISREG(os.lstat(path + "-journal").st_mode):
            sys.exit("The -journal file is not a regular file.")
        with open(os.open(path + "-journal", os.O_RDONLY | os.O_NOFOLLOW), "rb") as f:
            f.seek(max(0, os.fstat(f.fileno()).st_size - 8))
            if f.read() == JOURNAL_MAGIC:
                sys.exit("The -journal file names another file, as for a change to several databases at once.")
    # SQLite can then reach nothing outside the folder of the copy.
    if os.geteuid() == 0:
        os.chroot(os.path.dirname(os.path.abspath(path)))
        os.chdir("/")
        path = "/" + os.path.basename(path)
    c = sqlite3.connect(path, isolation_level=None)
    c.execute("PRAGMA temp_store = MEMORY")
    c.execute("PRAGMA trusted_schema = OFF")
    c.execute("SELECT count(*) FROM sqlite_master").fetchone()  # rolls a -journal back
    if c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
        sys.exit("The -wal file could not be written into the database.")
    result = c.execute("PRAGMA quick_check(1)").fetchone()[0]
    c.close()
    if result != "ok":
        sys.exit(f"The database is damaged: {result}")
    for side in "-wal", "-shm", "-journal":
        if os.path.lexists(path + side):
            os.unlink(path + side)


if __name__ == "__main__":
    {"find": find, "warn": warn, "counts": counts, "fold": fold}[sys.argv[1]](*sys.argv[2:])
