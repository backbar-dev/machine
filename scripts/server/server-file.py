#!/usr/bin/env python3
"""server-file.py -- write one of a server repository's files to an ordinary path.

    server-file.py ROOT write PATH [--executable] < content
    server-file.py ROOT remove PATH
    server-file.py ROOT executable PATH

check-server-files.sh --fix makes every change through this file, and
render-server.py calls "replace" here for the rendered files. PATH is
relative to ROOT, the server repository. Each folder on the way must be a
folder itself and not a link, and PATH must be a regular file or absent;
anything else is refused and nothing is changed. A path in .git or in the
scaffold submodule is refused too. The content goes to a new file with a name
chosen here, in the same folder, which then takes the place of PATH, so a
reader sees the old file or the new one. An existing file keeps its mode.

Exit status: 0 done, 1 refused or failed, with one line on stderr, 2 usage.
"""
import os
import secrets
import stat
import sys


class Refused(Exception):
    """The path is not an ordinary file in ordinary folders."""


def _parts(rel):
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts) or parts[0].lower() in (".git", "scaffold"):
        raise Refused(f"{rel} is not a path that belongs to the server repository")
    return parts


def _folder(root, rel, create):
    """An open descriptor of the folder that holds REL, reached without a link."""
    here = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in _parts(rel)[:-1]:
            if create:
                try:
                    os.mkdir(part, dir_fd=here)
                except FileExistsError:
                    pass
            try:
                below = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=here)
            except OSError as exc:
                raise Refused(f"{rel} does not sit in ordinary folders") from exc
            os.close(here)
            here = below
        return here
    except BaseException:
        os.close(here)
        raise


def _mode(folder, rel):
    """The permissions of the regular file REL, or None when there is no file."""
    try:
        found = os.stat(rel.split("/")[-1], dir_fd=folder, follow_symlinks=False).st_mode
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(found):
        raise Refused(f"{rel} is a link, a folder or another special file")
    return stat.S_IMODE(found)


def replace(root, changes, executable=False):
    """Give each path in CHANGES its new content (bytes), or remove it (None).

    Every path is checked and every new file written before the first one takes
    its place, so a refused path or a full disk leaves all of them as they were."""
    folders, staged, gone = {}, [], []
    try:
        for rel, content in changes.items():
            parent, _, name = rel.rpartition("/")
            _parts(rel)
            if parent not in folders:
                folders[parent] = _folder(root, rel, create=content is not None)
            folder = folders[parent]
            mode = _mode(folder, rel)
            if content is None:
                if mode is not None:
                    gone.append((folder, name))
                continue
            if mode is None:
                umask = os.umask(0)
                os.umask(umask)
                mode = (0o777 if executable else 0o666) & ~umask
            new = f".{name}.{secrets.token_hex(16)}"
            fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)
            staged.append((folder, new, name))
            with os.fdopen(fd, "wb") as f:
                f.write(content)
                os.fchmod(f.fileno(), mode)
        while staged:
            folder, new, name = staged[0]
            os.rename(new, name, src_dir_fd=folder, dst_dir_fd=folder)
            staged.pop(0)
        for folder, name in gone:
            os.unlink(name, dir_fd=folder)
    finally:
        for folder, new, _ in staged:
            os.unlink(new, dir_fd=folder)
        for folder in folders.values():
            os.close(folder)


def write(root, rel, content, executable=False):
    """Put CONTENT (bytes) in REL."""
    replace(root, {rel: content}, executable)


def remove(root, rel):
    replace(root, {rel: None})


def make_executable(root, rel):
    folder = _folder(root, rel, create=False)
    try:
        _mode(folder, rel)
        fd = os.open(rel.split("/")[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=folder)
        try:
            os.fchmod(fd, stat.S_IMODE(os.fstat(fd).st_mode) | 0o111)
        finally:
            os.close(fd)
    finally:
        os.close(folder)


def main(argv):
    if len(argv) == 4 and argv[1:2] == ["write"] and argv[3] == "--executable":
        executable = True
    elif len(argv) == 3 and argv[1] in ("write", "remove", "executable"):
        executable = False
    else:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    root, action, rel = argv[:3]
    try:
        if action == "write":
            write(root, rel, sys.stdin.buffer.read(), executable)
        elif action == "remove":
            remove(root, rel)
        else:
            make_executable(root, rel)
    except (Refused, OSError) as exc:
        print(f"check-server-files: refused: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
