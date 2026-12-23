#!/usr/bin/env python3
"""restore-files.py: put the files of a snapshot in place, for restore.sh.

restore.sh has restic write the snapshot into a private folder, stops the apps
and then calls this script, which moves each file into its live folder.

  restore-files.py check VOLUMES PATHS SQLITE PRIVATE DOCKER < restic ls --json
      Before anything is stopped: whether every path can be restored and the
      disk has the space. It prints the live folders, one on each line. The
      reasons for a refusal go to standard error.
  restore-files.py copies PRIVATE SQLITE
      Whether each SQLite copy in the private folder is a database.
  restore-files.py place VOLUMES PATHS SQLITE PRIVATE DOCKER
      Move the files into place.

VOLUMES is Docker's folder of volumes, PATHS the snapshot's paths separated by
colons, SQLITE the folder in the snapshot that holds the copies of SQLite
databases, PRIVATE the private folder, and DOCKER one JSON line for each
volume: [name, driver, options].

A file that the snapshot does not hold stays where it is. Every live folder is
opened beneath the one before it, and only a link that belongs to root, in
folders that only root can change, is followed. Run: python3 -I restore-files.py
"""
import errno
import json
import os
import re
import resource
import secrets
import shutil
import stat
import sys

FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
SIDES = ("-wal", "-shm", "-journal")
LEFT = re.compile(r"\.restore-[0-9a-f]{16}(-wal|-shm|-journal|-new)?")
HEADER = b"SQLite format 3\0"
ROOTS = {0, os.geteuid()}
SPARE = 100 << 20  # left free for the apps, which run while restic writes
TRIES = 20


class Refused(OSError):
    pass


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

    def follows(self, st):
        """Whether the link that ST describes can be followed from here."""
        return self.trusted and st.st_uid in ROOTS


def parts_of(path):
    return [p for p in path.split("/") if p not in ("", ".")]


class Restore:
    def __init__(self, volumes, paths, sqlite, private, docker):
        self.volumes = os.path.normpath(volumes)
        self.forms = {self.volumes, os.path.realpath(volumes)}
        self.sqlite = os.path.normpath(sqlite)
        self.private = private
        self.paths = [p for p in dict.fromkeys(os.path.normpath("/" + p.lstrip("/")) for p in paths.split(":") if p)
                      if p != self.sqlite]
        self.devices, self.unmounted = {}, {}
        for line in filter(None, docker.splitlines()):
            name, driver, options = json.loads(line)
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
        self.failed = []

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
        return any(path.startswith(form + "/") and "/" in path[len(form) + 1:] for form in self.forms) \
            or any(path.startswith(device + "/") for device in self.devices.values())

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
                if here.follows(st) and links <= 40:
                    target = os.readlink(name, dir_fd=here.fd)
                    if target.startswith("/"):
                        here = Folder(os.open("/", FOLDER), "/")
                    parts = parts_of(target) + parts
                    continue
                if st.st_uid in ROOTS or not self.in_volume(at):
                    raise Refused(errno.ELOOP, "restore.sh does not follow this link, because an account other than root can change it or the folder that holds it", at)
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
            self.failed.append(f"{path!r}: {e}")

    # -- before anything is stopped -----------------------------------------

    def check(self, listing):
        roots = sorted(self.paths, key=len, reverse=True)
        need, largest, folders, total = dict.fromkeys(roots, 0), dict.fromkeys(roots, 0), set(), 0
        single, unmounted, over = file_mounts(), set(), []
        names = {os.path.basename(p) for p in single}
        for line in listing:
            entry = json.loads(line)
            if "unread" in entry:
                self.failed.append("restic could not list what the snapshot holds")
            path = entry.get("path")
            if not path or entry.get("struct_type") == "snapshot":
                continue
            size = -(-(entry.get("size") or 0) // 4096) * 4096
            total += size
            for data, name in self.unmounted.items():
                if path.startswith(data + "/"):
                    unmounted.add(name)
            root = next((r for r in roots if r == "/" or path == r or path.startswith(r + "/")), None)
            if root is None or self.left_alone(path):
                continue
            need[root] += size
            largest[root] = max(largest[root], size)
            if entry.get("type") == "dir":
                if path == root:
                    folders.add(root)
            elif os.path.basename(path) in names:
                over.append((root, path))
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
                self.failed.append(f"{at!r} is a mount of a single file, which cannot be replaced")
        for name in sorted(unmounted):
            self.failed.append(f"the volume {name!r} is mounted from a device or a server that restore.sh does not know how to write to. Restore its files by hand (docs/09-recovery.md)")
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
                self.failed.append(f"the disk of {asks[on].path} has {mb(free)} MB free, and the restore needs {mb(size + SPARE)} MB, so {mb(size + SPARE - free)} MB is missing")
        if not self.failed:
            print("\n".join(real.values()))

    # -- the moves -----------------------------------------------------------

    def place(self):
        for path in self.paths:
            if not self.left_alone(path):
                self.attempt(self.place_path, path, path)
        for root, _, files in os.walk(self.private + self.sqlite):
            for name in files:
                copy = os.path.join(root, name)
                path = copy[len(self.private + self.sqlite):]
                if not self.left_alone(path) and self.attempt(self.place_copy, path, copy, path):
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
        """Remove what file() set aside here, in this run or in one that was
        killed."""
        for name in os.listdir(here.fd):
            if LEFT.fullmatch(name):
                try:
                    (os.rmdir if name.endswith("-new") else os.unlink)(name, dir_fd=here.fd)
                except OSError:
                    pass  # not one of ours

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
        whole = not any(p.startswith(path + "/") for p in (self.sqlite, *self.devices, *self.unmounted, *self.forms)) \
            and path not in self.forms
        for _ in range(TRIES):
            st = here.lstat(name)
            try:
                if st is None and whole:
                    os.rename(name, name, src_dir_fd=source, dst_dir_fd=here.fd)
                    return None
                if st is None:
                    os.mkdir(name, 0o700, dir_fd=here.fd)
                elif stat.S_ISLNK(st.st_mode) and here.follows(st):
                    return self.walk(os.path.join(here.path, name))[0]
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
        tmp, aside, taken = ".restore-" + secrets.token_hex(8), [], False
        sides = [side for side in SIDES if here.lstat(name + side)] if is_database(source, name) else []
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
                            os.rename(name + side, tmp + side, src_dir_fd=here.fd, dst_dir_fd=here.fd)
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
                os.rename(tmp + side, name + side, src_dir_fd=here.fd, dst_dir_fd=here.fd)
            if taken and here.lstat(tmp):
                os.unlink(tmp, dir_fd=here.fd)
            raise
        if aside:
            os.fsync(here.fd)

    def bring(self, source, here, name, tmp):
        """Give the file the name TMP in the live folder: moved, or copied
        when the folder is on another mount."""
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
                    shutil.copyfileobj(fin, fout, 1 << 20)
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


def is_database(source, name):
    if not stat.S_ISREG(os.stat(name, dir_fd=source, follow_symlinks=False).st_mode):
        return False
    if name.endswith(".db"):
        return True
    with open(os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=source), "rb") as f:
        return f.read(len(HEADER)) == HEADER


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


def copies(private, sqlite):
    bad = []
    for root, _, files in os.walk(private + os.path.normpath(sqlite)):
        for name in files:
            path = os.path.join(root, name)
            with open(path, "rb") as f:
                if f.read(len(HEADER)) != HEADER:
                    bad.append(f"the copy of {path[len(private + os.path.normpath(sqlite)):]!r} is not an SQLite database")
    return bad


def main():
    mode, *args = sys.argv[1:]
    os.umask(0)  # every mode is given in full
    if mode == "copies":
        failed = copies(*args)
    else:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if soft < hard and hard != resource.RLIM_INFINITY:
            resource.setrlimit(resource.RLIMIT_NOFILE, (hard, hard))
        restore = Restore(*args)
        if mode == "check":
            restore.check(sys.stdin)
        else:
            restore.place()
        failed = restore.failed
    for line in failed[:20]:
        print(line.encode("utf-8", "backslashreplace").decode(), file=sys.stderr)
    if len(failed) > 20:
        print(f"and {len(failed) - 20} more", file=sys.stderr)
    sys.exit(bool(failed))


if __name__ == "__main__":
    main()
