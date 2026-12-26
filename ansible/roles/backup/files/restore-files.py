#!/usr/bin/env python3
"""restore-files.py: put the files of a snapshot in place, for restore.sh.

restore.sh has restic write the snapshot into a private folder, stops the apps
and then calls this script, which moves each file into its live folder.

  restore-files.py folders HELD SQLITE PLAN < restic ls --json SQLITE
      What of the snapshot is restored: one line for each path, "restore" or
      "other" (in the snapshot and not in PLAN), a tab and the path.
  restore-files.py inner HELD SQLITE PLAN
      The paths of PLAN that are inside a path of the snapshot, for which
      "folders" needs the lines of "restic ls --json" too.
  restore-files.py check VOLUMES PATHS SQLITE PRIVATE DOCKER ASIDE PLAN < restic ls --json
      Before anything is stopped: whether every path can be restored and the
      disk has the space. It prints the live folders, one on each line, and
      then "missing" or "empty", a tab and the path for each path of PLAN
      that the snapshot does not hold: "empty" when the server has nothing
      there either. The reasons for a refusal go to standard error.
  restore-files.py copies PRIVATE SQLITE PATHS
      Whether each SQLite copy in the private folder is a database.
  restore-files.py place VOLUMES PATHS SQLITE PRIVATE DOCKER ASIDE [KEEP]
      Move the files into place. KEEP has a line for each live database that
      is also kept under another name: its path, a tab and that name.
  restore-files.py undo ASIDE
      After a restore that was killed: put back the side files (-wal, -shm and
      -journal) of each database that it had not replaced yet.

  restore-files.py unkeep VOLUMES DOCKER KEEP
      For a restore that is given up: a kept name that is still a second name
      of the live database is removed. The others are printed, one on a line.

VOLUMES is Docker's folder of volumes, HELD the snapshot's paths separated by
colons, PLAN the paths that the service backs up now, PATHS the paths to
restore, as "folders" prints them, SQLITE the folder in the snapshot that holds the copies of SQLite
databases, and PRIVATE the private folder. DOCKER has one JSON line for each
volume, [name, driver, options], and one for each folder that a container can
write to, "folder". ASIDE is a file that lists the folders where a restore gave files
other names for a moment.

A file that the snapshot does not hold stays where it is. Every live folder is
opened beneath the one before it. No link is followed at or beneath a restored
path, in Docker's volumes, in the folder of a volume's own device or in a
folder that a container can write to, whoever owns the link. Above those, a
link is followed if it belongs to root and only root can change the folders
above it. Run: python3 -I restore-files.py
"""
import errno
import hashlib
import json
import os
import re
import resource
import secrets
import stat
import sys

FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
SIDES = ("-wal", "-shm", "-journal")
LEFT = re.compile(r"(\.restore-[0-9a-f]{16})(-wal|-shm|-journal|-new)?")
HEADER = b"SQLite format 3\0"
ROOTS = {0, os.geteuid()}
SPARE = 100 << 20  # left free for the apps, which run while restic writes
TRIES = 20
DEEPEST = 1000  # folders inside each other: each one holds two open files
NOT_FOLLOWED = ("restore.sh does not follow a link that is at or below a path that is restored, "
                "that a container uses or that an account other than root can change")


class Refused(OSError):
    pass


def reason(e, path):
    """The words of an error, with the path that it names when that is another."""
    if not isinstance(e, OSError):
        return "its folders are too deep."
    at = f" ({e.filename!r})" if e.filename and e.filename != path else ""
    return f"{e.strerror}{at}."


class Folder:
    """An open live folder, its real path, and whether only root can change
    it or a folder above it."""

    def __init__(self, fd, path, trusted=True):
        self.fd, self.path = fd, path
        st = os.fstat(fd)
        self.trusted = trusted and st.st_uid in ROOTS and (not st.st_mode & 0o022 or bool(st.st_mode & stat.S_ISVTX))

    def __del__(self):
        os.close(self.fd)

    def lstat(self, name):
        try:
            return os.stat(name, dir_fd=self.fd, follow_symlinks=False)
        except FileNotFoundError:
            return None

    def open(self, name):
        return Folder(os.open(name, FOLDER, dir_fd=self.fd), os.path.join(self.path, name), self.trusted)


def parts_of(path):
    return [p for p in path.split("/") if p not in ("", ".")]


def beneath(path, above):
    return above == "/" or path.startswith(above + "/")


def clean_paths(paths):
    return list(dict.fromkeys(os.path.normpath("/" + p.lstrip("/")) for p in paths.split(":") if p))


def within(path, paths):
    return any(path == p or beneath(path, p) for p in paths)


def named(path, inner):
    """PATH as a person reads it, when what is INNER is treated differently."""
    inner = [p for p in inner if p != path and beneath(p, path)]
    return path + (", apart from " + " and ".join(inner) if inner else "")


def inner_paths(held, sqlite, plan):
    """The paths of PLAN that are inside a path which the snapshot holds. The
    snapshot can lack them all the same."""
    held = [p for p in clean_paths(held) if p != os.path.normpath(sqlite)]
    return [p for p in clean_paths(plan) if p not in held and within(p, held)]


def folders(held, sqlite, plan, listing):
    """The paths are compared as they are written. An app can change what a
    link points to, so a real path must not add to what is replaced."""
    sqlite = os.path.normpath(sqlite)
    inner = inner_paths(held, sqlite, plan)
    held, plan = [p for p in clean_paths(held) if p != sqlite], clean_paths(plan)
    copied, there = [], set()
    for line in filter(str.strip, listing):
        entry = json.loads(line)
        path = entry.get("path") or ""
        there.add(path)
        if entry.get("type") == "file" and path.startswith(sqlite + "/"):
            copied.append(path[len(sqlite):])
    # A database that the plan names itself is in the snapshot as a copy only.
    restore = [p for p in plan if p in held or p in inner and p in there or p in copied]
    restore += [h for h in held if h not in restore and within(h, plan)]
    other = [named(h, restore) for h in held if not within(h, plan)]
    other += [c for c in copied if not within(c, plan) and not within(c, held)]
    for word, paths in ("restore", restore), ("other", other):
        for path in paths:
            sys.stdout.buffer.write(word.encode() + b"\t" + os.fsencode(path) + b"\n")


def nothing_at(path):
    try:
        return not os.listdir(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False


def aside_name(name, st):
    """The name for the side files of the live database NAME while it is being
    replaced. It is made from the database itself, so that a later run can tell
    whether that is still in place."""
    of = f"{st.st_dev}:{st.st_ino}:".encode() + os.fsencode(name)
    return ".restore-" + hashlib.sha256(of).hexdigest()[:16]


class Restore:
    def __init__(self, volumes, paths, sqlite, private, docker, aside, plan=""):
        self.volumes = os.path.normpath(volumes)
        self.forms = {self.volumes, os.path.realpath(volumes)}
        self.sqlite = os.path.normpath(sqlite)
        self.private, self.aside, self.listed = private, aside, set()
        self.paths = [p for p in clean_paths(paths) if p != self.sqlite]
        self.plan, self.keep = clean_paths(plan), plan
        self.devices, self.unmounted, folders = {}, {}, set()
        for line in filter(None, docker.splitlines()):
            line = json.loads(line)
            if isinstance(line, str):
                folders.add(os.path.normpath(line))
                continue
            name, driver, options = line
            options = options or {}
            if driver != "local" or not (options.get("device") or options.get("type")):
                continue
            bind = {"bind", "rbind"} & set((options.get("o") or "").split(","))
            for form in self.forms:
                data = f"{form}/{name}/_data"
                if bind and (options.get("device") or "").startswith("/"):
                    self.devices[data] = os.path.normpath(options["device"])
                else:
                    self.unmounted[data] = name
        self.device_forms = {form for d in self.devices.values() for form in (d, os.path.realpath(d))}
        # An app can change what a real path leads to. So real paths only add
        # to what is refused, and never to what may be replaced (in_volume).
        # No link is followed beneath the first, nor at or beneath the second.
        self.closed = self.forms | self.device_forms | folders | {os.path.realpath(f) for f in folders}
        self.restored = {form for p in self.paths for form in
                         (p, os.path.normpath(os.path.join(os.path.realpath(os.path.dirname(p)), os.path.basename(p))))}
        self.failed, self.kept, self.open = [], [], {}

    def left_alone(self, path):
        """Docker's own records, a gateway's guard, the copies of databases,
        which are placed on their own, and a volume that is not mounted now."""
        if path == self.sqlite or any(path == data or path.startswith(data + "/") for data in self.unmounted):
            return True
        for form in self.forms:
            if path.startswith(form + "/"):
                first = path[len(form) + 1:].split("/")[0]
                return first.endswith("_guard") or path in (form + "/metadata.db", form + "/backingFsBlockDev")
        return False

    def live(self, path):
        """PATH, or the folder that a volume's own device has for it."""
        for data, device in self.devices.items():
            if path == data or path.startswith(data + "/"):
                return device + path[len(data):]
        return path

    def in_volume(self, path):
        """Whether PATH is something that an app keeps in a volume."""
        return any(path.startswith(form + "/") and path[len(form) + 1:].count("/") > 1 for form in self.forms) \
            or any(beneath(path, device) for device in self.devices.values())

    def follows(self, here, st, at):
        """Whether the link AT, which ST describes, can be followed."""
        return here.trusted and st.st_uid in ROOTS and at not in self.restored \
            and not any(beneath(at, above) for above in self.closed | self.restored)

    def holds(self, path):
        """Whether PATH is, or points to, a place that this script knows by
        its path: it is merged, and never replaced."""
        return path in self.forms or any(p.startswith(path + "/") for p in (self.sqlite, *self.devices, *self.unmounted, *self.forms))

    def walk(self, path, make=False):
        """Open the folder PATH. With MAKE a missing part is made. Without it
        the last folder that exists is opened, and the rest of the path is
        returned."""
        here, parts, links = Folder(os.open("/", FOLDER), "/"), parts_of(path), 0
        while parts:
            name = parts.pop(0)
            if name == "..":
                here, parts = Folder(os.open("/", FOLDER), "/"), parts_of(os.path.dirname(here.path)) + parts
                continue
            st = here.lstat(name)
            if st is None:
                if not make:
                    return here, [name] + parts
                self.make(here, name)
            elif stat.S_ISLNK(st.st_mode):
                links += 1
                at = os.path.join(here.path, name)
                if self.follows(here, st, at) and links <= 40:
                    target = os.readlink(name, dir_fd=here.fd)
                    if target.startswith("/"):
                        here = Folder(os.open("/", FOLDER), "/")
                    parts = parts_of(target) + parts
                    continue
                if not self.in_volume(at):
                    raise Refused(errno.ELOOP, NOT_FOLLOWED, at)
                if not make:
                    return here, [name] + parts
                os.unlink(name, dir_fd=here.fd)
                self.make(here, name)
            elif not stat.S_ISDIR(st.st_mode):
                if not make:
                    return here, [name] + parts
                os.unlink(name, dir_fd=here.fd)
                self.make(here, name)
            here = here.open(name)
        return here, []

    def make(self, here, name):
        """A missing folder on the way to a path of the snapshot, with the
        owner of the folder that holds it."""
        try:
            os.mkdir(name, 0o755, dir_fd=here.fd)
        except FileExistsError:
            return
        new, owner = here.open(name), os.fstat(here.fd)
        if os.fstat(new.fd).st_uid == os.geteuid():
            os.fchown(new.fd, owner.st_uid, owner.st_gid)

    def attempt(self, what, path, *args):
        try:
            return what(*args)
        except (OSError, RecursionError) as e:
            self.failed.append(f"{path!r} cannot be restored: {reason(e, path)}")

    # -- before anything is stopped -----------------------------------------

    def check(self, listing):
        roots = sorted(self.paths, key=len, reverse=True)
        need, largest, folders, total = dict.fromkeys(roots, 0), dict.fromkeys(roots, 0), set(), 0
        single, unmounted, over = file_mounts(), set(), []
        names, deepest = {os.path.basename(p) for p in single}, None
        absent = {p for p in self.plan if not self.left_alone(p)} - {"/"}
        for line in listing:
            try:
                entry = json.loads(line)
            except ValueError:
                entry = {"unread": True}
            if "unread" in entry:
                self.failed.append("The files of the snapshot could not be listed.")
                break
            path = entry.get("path")
            if not path or entry.get("struct_type") == "snapshot":
                continue
            size = -(-(entry.get("size") or 0) // 4096) * 4096
            total += size
            root = next((r for r in roots if r == "/" or path == r or path.startswith(r + "/")), None)
            if path.startswith(self.sqlite + "/") and entry.get("type") == "file":
                copy = path[len(self.sqlite):]
                absent.discard(copy)
                if within(copy, roots):
                    self.attempt(self.in_the_way, path, copy, "file", True)
            if root is None:
                continue
            absent.discard(path)
            for data, name in self.unmounted.items():
                if path.startswith(data + "/"):
                    unmounted.add(name)
            if self.left_alone(path):
                continue
            if path.count("/") > DEEPEST:
                deepest = deepest or path
                continue
            self.attempt(self.in_the_way, path, path, entry.get("type"), path.endswith(".db"))
            need[root] += size
            largest[root] = max(largest[root], size)
            if entry.get("type") == "dir":
                if path == root:
                    folders.add(root)
            elif os.path.basename(path) in names:
                over.append((root, path))
        if deepest:
            self.failed.append(f"{deepest[:200]!r}... is more than {DEEPEST} folders deep, which restore.sh cannot restore.")
        ends, real = {}, {}
        for path in roots:
            if self.left_alone(path):
                continue
            folder = path == "/" or path in folders
            found = self.attempt(self.walk, path, self.live(path if folder else os.path.dirname(path)))
            if found:
                ends[path] = found[0]
                real[path] = os.path.join(found[0].path, *found[1], *([] if folder else [os.path.basename(path)]))
        for root, path in over:
            at = self.live(path)
            if at == path and root in real:
                at = os.path.normpath(real[root] + path[len(root.rstrip("/")):])
            if at in single:
                self.failed.append(f"{at!r} is a mount of a single file, which cannot be replaced.")
        for name in sorted(unmounted):
            self.failed.append(f"The volume {name!r} is mounted from a device or a server that restore.sh does not know how to write to. Restore its files by hand (docs/09-recovery.md).")
        holder = self.private
        while not os.path.isdir(holder):
            holder = os.path.dirname(holder)
        private = Folder(os.open(holder, FOLDER), holder)
        disk, mount = os.fstat(private.fd).st_dev, mount_of(private.fd)
        wanted, asks = {disk: total}, {disk: private}
        copied = 0
        for path, here in ends.items():
            on = os.fstat(here.fd).st_dev
            if on != disk:
                wanted[on] = wanted.get(on, 0) + need[path]
                asks[on] = here
            elif mount_of(here.fd) != mount:
                copied = max(copied, largest[path])
        wanted[disk] += copied
        for on, size in wanted.items():
            v = os.fstatvfs(asks[on].fd)
            free = v.f_bavail * v.f_frsize
            if size and size + SPARE > free:
                self.failed.append(f"The disk of {asks[on].path} has {mb(free)} MB free, and the restore needs {mb(size + SPARE)} MB, so {mb(size + SPARE - free)} MB is missing.")
        if not self.failed:
            sys.stdout.buffer.write(b"\n".join(map(os.fsencode, real.values())) + b"\n")
            for path in self.plan:
                if path in absent:
                    word = b"empty\t" if nothing_at(self.live(path)) else b"missing\t"
                    sys.stdout.buffer.write(word + os.fsencode(named(path, roots)) + b"\n")

    def in_the_way(self, path, kind, database):
        """Find what would stop the move of one entry of the snapshot."""
        here, name = self.near(os.path.dirname(self.live(path))), os.path.basename(path)
        st = here and here.lstat(name)
        if kind == "dir":
            if st and stat.S_ISLNK(st.st_mode) and self.holds(path):
                raise Refused(errno.ELOOP, NOT_FOLLOWED, path)
            return
        found = []
        if st and stat.S_ISDIR(st.st_mode):
            full = here.open(name)
            if os.listdir(full.fd):
                found.append(name)
        for side in SIDES if here and kind == "file" else ():
            other = here.lstat(name + side)
            if other and stat.S_ISDIR(other.st_mode) and (database or st and is_database(here.fd, name, st)):
                found.append(name + side)
        for n in found:
            self.failed.append(f"{os.path.join(here.path, n)!r} is a folder, and the restore needs the name for a file. Move the folder away, and restore again.")

    def near(self, path):
        """The live folder PATH, or None. The last few stay open, since
        restic lists the files of a folder together."""
        if path not in self.open:
            while len(self.open) > 50:
                del self.open[next(iter(self.open))]
            try:
                here, rest = self.walk(path)
            except Refused:
                rest = True  # replaced, or refused with the restored path
            self.open[path] = None if rest else here
        return self.open[path]

    # -- the moves -----------------------------------------------------------

    def undo(self):
        """Look again at the folders where an earlier run set side files aside.
        Their paths hold no link, so none is followed."""
        try:
            with open(self.aside, "rb") as f:
                folders = dict.fromkeys(filter(None, f.read().split(b"\0")))
        except FileNotFoundError:
            return
        for path in map(os.fsdecode, folders):
            self.attempt(self.undo_folder, path, path)

    def undo_folder(self, path):
        here = Folder(os.open("/", FOLDER), "/")
        for name in parts_of(path):
            try:
                here = here.open(name)
            except (FileNotFoundError, NotADirectoryError):
                return
            except OSError as e:
                if e.errno == errno.ELOOP:
                    return
                raise
        self.sweep(here)

    def keep_live(self, path, name):
        """Give the live database PATH the second name NAME, with the side files
        that hold its newest rows. A repeat does not keep what was restored."""
        here, rest = self.walk(self.live(os.path.dirname(path)))
        base = os.path.basename(path)
        if rest or here.lstat(base) is None:
            return
        kept = here.lstat(name)
        if kept and not same_file(kept, here.lstat(base)):
            return
        # The app can have written to the database since an earlier run was
        # killed, so side files that were kept then need not fit it now.
        self.remove_sides(here, name)
        for side in ("", "-wal", "-journal"):
            if not (kept and not side) and here.lstat(base + side):
                os.link(base + side, name + side, src_dir_fd=here.fd, dst_dir_fd=here.fd, follow_symlinks=False)
        os.fsync(here.fd)

    def remove_sides(self, here, name):
        for side in SIDES:
            if here.lstat(name + side):
                os.unlink(name + side, dir_fd=here.fd)

    def unkeep(self):
        """Two names of one database are dangerous once the app uses it again:
        SQLite finds the -wal file by the name, so opening the second name
        would write old rows into the live database."""
        for line in filter(None, self.keep.split("\n")):
            path, name = line.split("\t")
            self.attempt(self.unkeep_live, path, path, name)

    def unkeep_live(self, path, name):
        here, rest = self.walk(self.live(os.path.dirname(path)))
        kept = None if rest else here.lstat(name)
        if kept is None:
            return
        live = here.lstat(os.path.basename(path))
        if live and same_file(kept, live):
            self.remove_sides(here, name)
            os.unlink(name, dir_fd=here.fd)
            os.fsync(here.fd)
        else:
            self.kept.append(os.path.join(os.path.dirname(path), name))

    def place(self):
        self.undo()
        for line in filter(None, self.keep.split("\n")) if not self.failed else ():
            self.attempt(self.keep_live, line.split("\t")[0], *line.split("\t"))
        if self.failed:
            return
        for path in self.paths:
            if not self.left_alone(path):
                self.attempt(self.place_path, path, path)
        for root, _, files in os.walk(self.private + self.sqlite):
            for name in files:
                copy = os.path.join(root, name)
                path = copy[len(self.private + self.sqlite):]
                if within(path, self.paths) and not self.left_alone(path) and self.attempt(self.place_copy, path, copy, path):
                    # As bytes: a name that is not UTF-8 would stop print() part way.
                    sys.stdout.buffer.write(b"placed " + os.fsencode(path) + b"\n")
        sys.stdout.flush()
        os.sync()

    def place_path(self, path):
        held = self.private + path
        try:
            st = os.lstat(held)
        except FileNotFoundError:
            return  # moved already, with a path above it
        if path == "/" or (stat.S_ISDIR(st.st_mode) and self.live(path) != path):
            source = os.open(held, FOLDER)
            try:
                here, _ = self.walk(self.live(path), make=True)
                self.merge(source, here, path)
            finally:
                os.close(source)
            return
        source = os.open(os.path.dirname(held), FOLDER)
        try:
            above, _ = self.walk(self.live(os.path.dirname(path)), make=True)
            self.one(source, above, os.path.basename(path), path)
            self.sweep(above)
        finally:
            os.close(source)

    def merge(self, source, here, path):
        st = os.fstat(source)  # before the moves change its times
        for name in sorted(os.listdir(source)):
            below = os.path.join(path, name)
            if not self.left_alone(below):
                self.attempt(self.one, below, source, here, name, below)
        self.sweep(here)
        same_attributes(source, here.fd, st)

    def sweep(self, here):
        """Remove what file() left here, in this run or in one that was killed.
        The side files of a database that is still in place are its newest
        rows, so they are put back."""
        names = os.listdir(here.fd)
        left = {name: LEFT.fullmatch(name) for name in names if LEFT.fullmatch(name)}
        if not left:
            return
        live = {}
        for name in names:
            st = here.lstat(name)
            if st and not stat.S_ISDIR(st.st_mode):
                live[aside_name(name, st)] = name, st
        for aside, m in sorted(left.items(), key=lambda i: i[0].endswith("-shm")):
            if m[2] in SIDES and m[1] in live:
                self.put_back(here, aside, m[2], *live[m[1]])
                continue
            try:
                if m[2] == "-new":
                    self.remove_new(here, aside, m[1])
                else:
                    os.unlink(aside, dir_fd=here.fd)
            except OSError:
                pass  # not one of ours

    def remove_new(self, here, folder, tmp):
        """Remove the folder that bring() made, with the one entry it can hold."""
        new = here.open(folder)
        if os.fstat(new.fd).st_uid == os.geteuid() and new.lstat(tmp):
            os.unlink(tmp, dir_fd=new.fd)
        os.rmdir(folder, dir_fd=here.fd)

    def put_back(self, here, aside, side, name, st):
        """Give the side file ASIDE its own name again, unless an app has used
        the database without it: it no longer fits then, and is kept."""
        if here.lstat(name + side) or st.st_mtime_ns > here.lstat(aside).st_ctime_ns:
            if side != "-shm":
                self.kept.append(f"{os.path.join(here.path, name)!r} was used after the restore stopped, so its {side} file could not be put back. That file is kept as {os.path.join(here.path, aside)!r}.")
            return
        os.rename(aside, name + side, src_dir_fd=here.fd, dst_dir_fd=here.fd)
        os.fsync(here.fd)

    def list_folder(self, here):
        """Name the folder in ASIDE, before file() gives a file there another
        name."""
        if here.path in self.listed:
            return
        with open(self.aside, "ab") as f:
            f.write(os.fsencode(here.path) + b"\0")
            f.flush()
            os.fsync(f.fileno())
        self.listed.add(here.path)

    def one(self, source, here, name, path):
        if not stat.S_ISDIR(os.stat(name, dir_fd=source, follow_symlinks=False).st_mode):
            self.file(source, here, name)
            return
        inner = os.open(name, FOLDER, dir_fd=source)
        try:
            live = self.folder(source, inner, here, name, path)
            if live:
                self.merge(inner, live, path)
        finally:
            os.close(inner)

    def folder(self, source, inner, here, name, path):
        """The live folder for NAME, or None once the restored folder has
        been moved in whole."""
        if path in self.devices:
            return self.walk(self.devices[path], make=True)[0]
        holds = self.holds(path)
        whole = not holds
        for _ in range(TRIES):
            st = here.lstat(name)
            try:
                if st is None and whole:
                    os.rename(name, name, src_dir_fd=source, dst_dir_fd=here.fd)
                    return None
                if st is None:
                    os.mkdir(name, 0o700, dir_fd=here.fd)
                elif stat.S_ISLNK(st.st_mode) and holds:
                    raise Refused(errno.EPERM, NOT_FOLLOWED, os.path.join(here.path, name))
                elif not stat.S_ISDIR(st.st_mode):
                    os.unlink(name, dir_fd=here.fd)
                    continue
                return here.open(name)
            except OSError as e:
                if e.errno == errno.EXDEV:
                    whole = False
                elif e.errno not in (errno.EEXIST, errno.ENOTEMPTY, errno.ENOTDIR, errno.EISDIR, errno.ELOOP, errno.ENOENT):
                    raise
        raise Refused(errno.EBUSY, "another process keeps changing this folder", os.path.join(here.path, name))

    def place_copy(self, copy, path):
        """A copy of a database takes the owner and mode of the file that it
        replaces, or else its folder's owner."""
        here, _ = self.walk(self.live(os.path.dirname(path)), make=True)
        name = os.path.basename(path)
        st = here.lstat(name)
        if st is not None and stat.S_ISREG(st.st_mode):
            mode = st.st_mode & 0o777
        else:
            st, mode = os.fstat(here.fd), 0o644
        os.chown(copy, st.st_uid, st.st_gid)
        os.chmod(copy, mode)
        source = os.open(os.path.dirname(copy), FOLDER)
        try:
            self.file(source, here, name)
            self.sweep(here)
        finally:
            os.close(source)
        return True

    def file(self, source, here, name):
        """Move the file NAME into the live folder HERE. A database's side
        files belong to its old contents, so they are set aside first."""
        tmp, aside, taken, st = ".restore-" + secrets.token_hex(8), [], False, here.lstat(name)
        sides = [side for side in SIDES if here.lstat(name + side)] if is_database(source, name) else []
        kept = aside_name(name, st) if st else tmp
        try:
            for _ in range(TRIES):
                try:
                    if sides and not aside:
                        # On another mount the copy comes first, so that the
                        # database lacks its side files only for a moment.
                        taken = taken or self.bring(source, here, name, tmp)
                        for side in sides:
                            if stat.S_ISDIR(here.lstat(name + side).st_mode):
                                raise Refused(errno.EISDIR, "a folder has the name of a side file", name + side)
                            os.rename(name + side, kept + side, src_dir_fd=here.fd, dst_dir_fd=here.fd)
                            aside.append(side)
                    if taken:
                        os.rename(tmp, name, src_dir_fd=here.fd, dst_dir_fd=here.fd)
                    else:
                        os.rename(name, name, src_dir_fd=source, dst_dir_fd=here.fd)
                    break
                except IsADirectoryError as e:
                    if isinstance(e, Refused):
                        raise
                    os.rmdir(name, dir_fd=here.fd)
                except OSError as e:
                    if e.errno != errno.EXDEV or taken:
                        raise
                    taken = self.bring(source, here, name, tmp)
            else:
                raise Refused(errno.EBUSY, "another process keeps changing this file", os.path.join(here.path, name))
        except BaseException:
            for side in aside:
                os.rename(kept + side, name + side, src_dir_fd=here.fd, dst_dir_fd=here.fd)
            if taken and here.lstat(tmp):
                os.unlink(tmp, dir_fd=here.fd)
            raise
        if aside:
            os.fsync(here.fd)

    def bring(self, source, here, name, tmp):
        """Give the file the name TMP in the live folder: moved, or copied
        when the folder is on another mount."""
        self.list_folder(here)
        try:
            os.rename(name, tmp, src_dir_fd=source, dst_dir_fd=here.fd)
            return True
        except OSError as e:
            if e.errno != errno.EXDEV:
                raise
        st = os.stat(name, dir_fd=source, follow_symlinks=False)
        if stat.S_ISREG(st.st_mode):
            old = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=source)
            new = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=here.fd)
            try:
                with open(old, "rb") as fin, open(new, "wb") as fout:
                    for part in iter(lambda: fin.read(1 << 20), b""):
                        if part.count(0) == len(part):
                            fout.seek(len(part), 1)  # a hole
                        else:
                            fout.write(part)
                    fout.truncate()
                    fout.flush()
                    same_attributes(fin.fileno(), new, st)
                    os.fsync(new)
            except BaseException:
                os.unlink(tmp, dir_fd=here.fd)
                raise
        else:
            # A link or a special file is given its owner by its name, so it
            # is made in a folder that only root can enter.
            os.mkdir(tmp + "-new", 0o700, dir_fd=here.fd)
            new = here.open(tmp + "-new")
            if os.fstat(new.fd).st_uid != os.geteuid():
                raise Refused(errno.EBUSY, "another process changed this folder", os.path.join(here.path, tmp + "-new"))
            if stat.S_ISLNK(st.st_mode):
                os.symlink(os.readlink(name, dir_fd=source), tmp, dir_fd=new.fd)
            else:
                os.mknod(tmp, st.st_mode, st.st_rdev, dir_fd=new.fd)
            os.chown(tmp, st.st_uid, st.st_gid, dir_fd=new.fd, follow_symlinks=False)
            os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns), dir_fd=new.fd, follow_symlinks=False)
            os.rename(tmp, tmp, src_dir_fd=new.fd, dst_dir_fd=here.fd)
        os.unlink(name, dir_fd=source)
        return True


def same_file(one, other):
    return (one.st_dev, one.st_ino) == (other.st_dev, other.st_ino)


def is_database(source, name, st=None):
    st = st or os.stat(name, dir_fd=source, follow_symlinks=False)
    if not stat.S_ISREG(st.st_mode):
        return False
    if name.endswith(".db"):
        return True
    return has_header(name, source)


def has_header(name, source=None):
    """Whether the file begins as an SQLite database. An app can put something
    else in its place at any time, so the open never waits, and what was opened
    is looked at again."""
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=source)
    try:
        return stat.S_ISREG(os.fstat(fd).st_mode) and os.read(fd, len(HEADER)) == HEADER
    finally:
        os.close(fd)


def same_attributes(source, live, st):
    """Owner, extended attributes (the access list is one), mode and times."""
    now = os.fstat(live)
    if (st.st_uid, st.st_gid) != (now.st_uid, now.st_gid):
        os.fchown(live, st.st_uid, st.st_gid)
    if hasattr(os, "listxattr"):
        wanted = {n: os.getxattr(source, n) for n in os.listxattr(source)}
        for name in os.listxattr(live):
            if name not in wanted and name.startswith(("user.", "system.posix_acl_")):
                os.removexattr(live, name)
        for name, value in wanted.items():
            os.setxattr(live, name, value)
    os.fchmod(live, stat.S_IMODE(st.st_mode))
    os.utime(live, ns=(st.st_atime_ns, st.st_mtime_ns))


def mount_of(fd):
    try:
        with open(f"/proc/self/fdinfo/{fd}") as f:
            return next(line for line in f if line.startswith("mnt_id"))
    except (OSError, StopIteration):
        return None


def file_mounts():
    """The mounts of single files."""
    found = set()
    try:
        with open("/proc/self/mountinfo", "rb") as f:
            for line in f:
                at = line.split()[4]
                for code in (b"040", b"011", b"012", b"134"):
                    at = at.replace(b"\\" + code, bytes([int(code, 8)]))
                if not os.path.isdir(at):
                    found.add(os.fsdecode(at))
    except OSError:
        pass
    return found


def mb(size):
    return -(-size // (1 << 20))


def copies(private, sqlite, paths):
    bad, paths = [], clean_paths(paths)
    for root, _, files in os.walk(private + os.path.normpath(sqlite)):
        for name in files:
            path = os.path.join(root, name)
            if within(path[len(private + os.path.normpath(sqlite)):], paths) and not has_header(path):
                bad.append(f"The copy of {path[len(private + os.path.normpath(sqlite)):]!r} is not an SQLite database.")
    return bad


def main():
    mode, *args = sys.argv[1:]
    os.umask(0)  # every mode is given in full
    if mode == "inner":
        for path in inner_paths(*args):
            sys.stdout.buffer.write(os.fsencode(path) + b"\n")
        return
    if mode == "folders":
        folders(*args, sys.stdin)
        return
    if mode == "copies":
        failed = copies(*args)
    else:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if soft < hard and hard != resource.RLIM_INFINITY:
            resource.setrlimit(resource.RLIMIT_NOFILE, (hard, hard))
        sys.setrecursionlimit(DEEPEST * 10)
        if mode == "undo":
            restore = Restore("/", "", "/", "", "", *args)
        elif mode == "unkeep":
            restore = Restore(args[0], "", "/", "", args[1], "", args[2])
        else:
            restore = Restore(*args)
        if mode == "check":
            restore.check(sys.stdin)
        elif mode == "undo":
            restore.undo()
        elif mode == "unkeep":
            restore.unkeep()
        else:
            restore.place()
        for line in dict.fromkeys(restore.kept):
            sys.stdout.buffer.write(line.encode("utf-8", "backslashreplace") + b"\n")
        failed = restore.failed
    for line in failed[:20]:
        print(line.encode("utf-8", "backslashreplace").decode(), file=sys.stderr)
    if len(failed) > 20:
        print(f"and {len(failed) - 20} more", file=sys.stderr)
    sys.exit(bool(failed))


if __name__ == "__main__":
    main()
