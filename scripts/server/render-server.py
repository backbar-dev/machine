#!/usr/bin/env python3
"""render-server.py -- render a server's app copies and Caddy files with this
scaffold's renderers, and compare or replace the committed ones.

    python3 -I -B scaffold/scripts/server/render-server.py [--root DIR] [--fix]

check-server-files.sh runs it. It renders in this order: the files of each
copy declared in backbar.yaml (render-backbar-compose.py), then
.generated/caddy (docker/render-caddy-routes.sh, which also writes the app
roles). A server with no docker-compose.yml and no copy has nothing to render.

With --fix this runs in Renovate's container, which holds a token that can
write to the server repositories, on files that other people can write to:

  - The programs run here are the scaffold's, which check-server-files.sh has
    just compared with its commit, each with python3 -I -B or a bash that
    reads no start-up file, in a clean environment and outside the server
    repository. Nothing here runs git, so no filter or hook can run.
  - render-links.py first refuses a link at any path a renderer uses.
  - The renderers work on a copy of the files that they read, in a temporary
    folder. The repository changes only when both have succeeded, so a refusal
    leaves every rendered file as it was.

Docker Compose is absent there, and it could fetch what a compose file names.
The restore guard check, which needs it, is therefore left to the server's CI
(check-generated-sync.sh).

Exit status: 0 when the files are current or were written, 4 when a file
differs (without --fix), 3 when this computer lacks PyYAML and the server has a
copy, so that nothing could be compared, and anything else when a renderer
refused. Python itself exits 1 or 2 on a fault, so neither can mean "differs".
"""
import argparse
import importlib.util
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROUTES = HERE.parents[1] / "docker" / "render-caddy-routes.sh"
CADDY = os.path.join(".generated", "caddy")
TIMEOUT = 300
MOST_LINES = 40


class Refused(Exception):
    pass


def plain(text, root, tmp=None):
    """TEXT on one line, with paths as the repository has them. It goes into a
    pull request, and a file's name can hold any character."""
    if tmp:
        text = text.replace(os.path.join(tmp, "out"), CADDY).replace(os.path.join(tmp, "repo") + os.sep, "")
        text = text.replace(tmp, "the temporary folder")
    text = text.replace(root + os.sep, "").replace(root, "the server repository")
    return "".join(c if c.isprintable() else " " for c in text)


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), HERE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def clean_path(root):
    """PATH without a relative folder or one inside the server repository."""
    keep = []
    for folder in os.environ.get("PATH", os.defpath).split(os.pathsep):
        real = os.path.realpath(folder)
        if os.path.isabs(folder) and os.path.commonpath([real, root]) != root:
            keep.append(folder)
    return os.pathsep.join(keep)


def run(cmd, root, tmp):
    """Run one renderer on the copy. Its paths are shown as the repository's."""
    env = {"PATH": clean_path(root), "LC_ALL": "C", "HOME": tmp, "TMPDIR": os.path.join(tmp, "tmp")}
    try:
        p = subprocess.run(cmd, env=env, cwd=tmp, stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, errors="replace", timeout=TIMEOUT, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Refused(f"{os.path.basename(cmd[3])} did not finish ({type(e).__name__})") from e
    lines = [plain(line, root, tmp) for line in p.stderr.split("\n") if line.strip()]
    if p.returncode:
        raise Refused(*(lines[-MOST_LINES:] or [f"{os.path.basename(cmd[3])} failed and gave no reason"]))
    return lines


def read(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except (FileNotFoundError, NotADirectoryError):
        return None


def files_under(base):
    return {os.path.relpath(os.path.join(d, f), base) for d, _, names in os.walk(base) for f in names}


def fresh(root, links, copies, tmp):
    """({path: new content, or None to remove it}, warnings) for each file that differs."""
    repo, out = os.path.join(tmp, "repo"), os.path.join(tmp, "out")
    for folder in (repo, out, os.path.join(tmp, "tmp")):
        os.mkdir(folder)
    for rel in links.inputs(root):
        target = os.path.join(repo, rel)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copyfile(os.path.join(root, rel), target)
    said = []
    if copies:
        said += run([sys.executable, "-I", "-B", str(HERE / "render-backbar-compose.py"), "--root", repo], root, tmp)
    said += run(["bash", "--noprofile", "--norc", str(ROUTES), "--without-compose", repo, out], root, tmp)

    changes = {}
    # A copy's own files. A renderer writes nothing else under apps/.
    before = set(links.app_files(root))
    for rel in sorted(before | set(links.app_files(repo))):
        new = read(os.path.join(repo, rel))
        if new != read(os.path.join(root, rel)):
            changes[rel] = new
    # The Caddy files go to an empty folder, as in check-generated-sync.sh, so
    # a file that the renderer no longer writes is removed.
    for name in sorted(files_under(out) | files_under(os.path.join(root, CADDY))):
        new = read(os.path.join(out, name))
        if new != read(os.path.join(root, CADDY, name)):
            changes[os.path.join(CADDY, name)] = new
    return changes, said


def install(root, changes):
    """Write every new file beside its target, then move them all into place."""
    staged = []
    try:
        for rel, new in changes.items():
            if new is None:
                continue
            target = os.path.join(root, rel)
            if os.path.isdir(target):
                raise Refused(f"{rel} is a folder, where the renderer writes a file. Remove the folder.")
            os.makedirs(os.path.dirname(target), exist_ok=True)
            fd, name = tempfile.mkstemp(prefix=".render-", dir=os.path.dirname(target))
            staged.append((name, target))
            with os.fdopen(fd, "wb") as f:
                f.write(new)
            os.chmod(name, stat.S_IMODE(os.stat(target).st_mode) if os.path.exists(target) else 0o644)
        while staged:
            os.replace(*staged[0])
            staged.pop(0)
        for rel in (r for r, new in changes.items() if new is None):
            os.unlink(os.path.join(root, rel))
            folder = os.path.dirname(os.path.join(root, rel))
            if rel.startswith(CADDY) and not os.listdir(folder):
                os.rmdir(folder)
    except OSError as e:
        raise Refused(f"a rendered file could not be written ({e.strerror})") from e
    finally:
        for name, _ in staged:
            os.unlink(name)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", maxsplit=1)[0])
    ap.add_argument("--root", default=".")
    ap.add_argument("--fix", action="store_true")
    args = ap.parse_args()
    root = os.path.realpath(args.root)
    links = load("render-links")
    try:
        found = links.problems(root)
        if found:
            raise Refused(*found)
        copies = [p for p in links.app_files(root) if os.path.basename(p) == "backbar.yaml"]
        if not copies and not os.path.isfile(os.path.join(root, "docker-compose.yml")):
            return 0
        if copies and importlib.util.find_spec("yaml") is None:
            print("reading backbar.yaml needs PyYAML, which this Python does not have (apt install python3-yaml, "
                  "or pip install pyyaml)")
            return 3
        with tempfile.TemporaryDirectory(prefix="render-server-") as tmp:
            changes, said = fresh(root, links, copies, os.path.realpath(tmp))
        for line in said:
            print(f"warning: {line}")
        if args.fix:
            install(root, changes)
    except Refused as e:
        for line in e.args:
            print(plain(line, root))
        return 2
    except OSError as e:
        print(plain(f"{e.filename or 'a file'} could not be used ({e.strerror})", root))
        return 2
    for rel, new in changes.items():
        print(f"differs: {plain(rel, root)} is not what this scaffold renders")
        if args.fix:
            print("  removed" if new is None else "  written")
    return 4 if changes and not args.fix else 0


if __name__ == "__main__":
    sys.exit(main())
