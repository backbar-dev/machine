#!/usr/bin/env python3
"""render-links.py -- refuse a link anywhere that the renderers read or write.

render-backbar-compose.py and render-caddy-routes.sh read a server
repository's files by fixed names and write their results beside them. The
scaffold update runs both with a token that can write to the server
repositories (docs/12, "What the scaffold bump runs"). A symbolic link at one
of those names could put a file from outside the repository into a pull
request, or send a write outside the repository. Both scripts therefore call
this check before they write anything.

    python3 -I -B scaffold/scripts/server/render-links.py [SERVER_ROOT [OUT_DIR]]

It prints one line for each link, or for each entry that is neither a file nor
a folder where a file is read, and exits 1. inputs() is also the list of files
that render-server.py copies before it renders. A renderer that starts to read
another file needs that file's name here.

Standard library only.
"""
import os
import re
import stat
import sys

ROOT_FILES = ("docker-compose.yml", "Caddyfile", ".scaffold-server.yml", "ansible/inventory.yml")
# The files of apps/<app>/ that a renderer reads or writes.
APP_FILE = re.compile(r".*\.(caddy|ya?ml|environment)\Z|\.env\.example\Z|backup\.plan\Z|settings\.defaults\Z|"
                      r"environment\.plan\Z|signing-keys\.pub\Z", re.S)
GENERATED = ".generated"


def _mode(path):
    try:
        return os.lstat(path).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return None


def _names(path):
    mode = _mode(path)
    return sorted(os.listdir(path)) if mode is not None and stat.S_ISDIR(mode) else []


def _walk(base, rel):
    """Every entry under base/rel, itself included, never through a link."""
    yield rel
    for name in _names(os.path.join(base, rel)):
        yield from _walk(base, os.path.join(rel, name))


def app_files(root):
    for app in _names(os.path.join(root, "apps")):
        for name in _names(os.path.join(root, "apps", app)):
            if APP_FILE.match(name):
                yield os.path.join("apps", app, name)


def inputs(root):
    """The files that the renderers read or replace, as paths under root."""
    names = [*ROOT_FILES, *app_files(root), *_walk(root, GENERATED)]
    return [n for n in names if (mode := _mode(os.path.join(root, n))) is not None and stat.S_ISREG(mode)]


def problems(root, out_dir=None):
    """One sentence for each entry that must not be read or written through."""
    root, out = os.fspath(root), []
    folders = ["ansible", "apps", *(os.path.join("apps", a) for a in _names(os.path.join(root, "apps")))]
    files = [*ROOT_FILES, *app_files(root)]
    places = [(root, n) for n in [*folders, *files, *_walk(root, GENERATED)]]
    if out_dir is not None:
        places += [(os.fspath(out_dir), n) for n in _walk(out_dir, "")]
    for base, name in dict.fromkeys(places):
        path = os.path.join(base, name) if name else base
        shown = name if base == root else path
        mode = _mode(path)
        if mode is None:
            continue
        if stat.S_ISLNK(mode):
            out.append(f"{shown} is a link. Replace it with the file or folder itself.")
        elif not stat.S_ISREG(mode) and not stat.S_ISDIR(mode):
            out.append(f"{shown} is neither a file nor a folder.")
    return out


if __name__ == "__main__":
    found = problems(*(sys.argv[1:3] or ["."]))
    for line in found:
        print(f"render-links: refused: {line}", file=sys.stderr)
    sys.exit(1 if found else 0)
