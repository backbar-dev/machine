#!/usr/bin/env python3
"""Temporary old-to-new Machine proof and durable one-pair apply journal.

The installed host wrapper supplies signature/fresh-fetch verification before
the applied planner calls prove(). This module never fetches or runs a play.
Remove with the repository move bridge after all instances have crossed.
"""
import argparse
import json
import os
from pathlib import Path
import re
import stat
import tempfile

OLD = "uppertoe/vps-base-template"
NEW = "backbar-dev/machine"
SHA = re.compile(r"[0-9a-f]{40}\Z")
KEYS = {"applied", "deployed", "applied_server", "deployed_server", "seed"}


class IncompleteOutcome(ValueError):
    pass


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def pair(value):
    if not isinstance(value, dict) or set(value) != KEYS or not all(
            isinstance(v, str) and SHA.fullmatch(v) for v in value.values()):
        raise ValueError("invalid handover pair")
    return value


def state_read(path):
    path = Path(path)
    parent = path.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.geteuid() or stat.S_IMODE(parent.st_mode) != 0o700:
        raise ValueError("handover state directory is not private")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "r", encoding="utf-8") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_nlink != 1 or stat.S_IMODE(st.st_mode) != 0o600 or st.st_size > 4096:
            raise ValueError("invalid handover state file")
        data = json.load(f, object_pairs_hook=unique_object)
    if set(data) != {"schema", "phase", "pair"} or type(data["schema"]) is not int or data["schema"] != 1 or data["phase"] not in ("pending", "complete"):
        raise ValueError("invalid handover state")
    pair(data["pair"])
    return data


def state_write(path, value):
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix=".machine-handover-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(value, f, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        dfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def source(git, gd, commit):
    raw = git("config", "--blob", f"{commit}:.gitmodules", "--get-all", "submodule.scaffold.url", git_dir=gd).splitlines()
    paths = git("config", "--blob", f"{commit}:.gitmodules", "--get-all", "submodule.scaffold.path", git_dir=gd).splitlines()
    if len(raw) != 1 or paths != ["scaffold"]:
        raise ValueError("ambiguous scaffold source")
    url = raw[0]
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)", url)
    if not match:
        raise ValueError("unapproved scaffold source")
    repo = match.group(1).removesuffix(".git").lower()
    row = git("ls-tree", commit, "--", "scaffold", git_dir=gd).strip().split()
    if len(row) != 4 or row[:2] != ["160000", "commit"] or row[3] != "scaffold" or not SHA.fullmatch(row[2]):
        raise ValueError("invalid scaffold gitlink")
    return repo, row[2]


def canonical(notes):
    if notes.errors or notes.layout != "fragments" or not notes.entries:
        raise ValueError("handover requires complete classified note fragments")
    return {notes.files[e["heading"]]: e for e in notes.entries}


def prove(opts, git, load_rev):
    gd = opts["git-dir"]
    a, d = opts["applied"], opts["deployed"]
    sg, sa, sd = opts["server-git-dir"], opts["applied-server"], opts["deployed-server"]
    if not all(SHA.fullmatch(x) for x in (a, d, sa, sd)):
        raise ValueError("invalid handover commit")
    if source(git, sg, sa) != (OLD, a) or source(git, sg, sd) != (NEW, d):
        raise ValueError("handover server source does not bind the applied/deployed pair")
    git("merge-base", "--is-ancestor", sa, sd, git_dir=sg)
    # This ref is refreshed from the fixed new authority by the wrapper before
    # plan. Never accept the historical shared ref as evidence for old Machine.
    git("merge-base", "--is-ancestor", d, "refs/remotes/machine/main", git_dir=gd)
    roots = git("rev-list", "--max-parents=0", d, git_dir=gd).splitlines()
    if len(roots) != 1 or not SHA.fullmatch(roots[0]):
        raise ValueError("handover needs one new-history root")
    seed = roots[0]
    row = git("ls-tree", seed, "--", "machine-handover.json", git_dir=gd).strip().split()
    if len(row) != 4 or row[:2] != ["100644", "blob"] or row[3] != "machine-handover.json":
        raise ValueError("missing root handover metadata")
    if int(git("cat-file", "-s", row[2], git_dir=gd)) > 4096:
        raise ValueError("root metadata is too large")
    metadata = json.loads(git("show", f"{seed}:machine-handover.json", git_dir=gd), object_pairs_hook=unique_object)
    if not isinstance(metadata, dict) or type(metadata.get("schema")) is not int or metadata != {"schema": 1, "from_repository": OLD, "from_commit": a, "to_repository": NEW}:
        raise ValueError("root metadata does not bind the applied predecessor")
    old = canonical(load_rev(a, git_dir=gd))
    # The root itself and the deployed descendant must retain every prior
    # path, heading, classification and action. Prose is reviewed separately.
    for rev in (seed, d):
        new = canonical(load_rev(rev, git_dir=gd))
        if any(new.get(path) != entry for path, entry in old.items()):
            raise ValueError("retained canonical upgrade notes differ")
    bound = pair(dict(applied=a, deployed=d, applied_server=sa, deployed_server=sd, seed=seed))
    previous = state_read(opts["handover-state"])
    if previous and (previous["phase"] == "complete" or previous["pair"] != bound):
        raise ValueError("handover is consumed or reserved for another pair")
    return bound


def transition(path, phase, bound=None, applied=None, applied_server=None):
    current = state_read(path)
    if phase == "pending":
        pair(bound)
        if current:
            if current != {"schema": 1, "phase": "pending", "pair": bound}:
                raise ValueError("handover already consumed or reserved")
            return
        state_write(path, {"schema": 1, "phase": "pending", "pair": bound})
    elif phase in ("complete", "recover"):
        if not current:
            if phase == "recover":
                return
            raise ValueError("handover has no pending record")
        if current["phase"] == "complete":
            return
        expected = current["pair"]
        if phase == "recover":
            # Stamps precede final post_tasks. They alone cannot establish
            # that the real play returned success. An unchanged predecessor
            # can retry; advanced/partial stamps require explicit recovery.
            if applied != expected["applied"] or applied_server != expected["applied_server"]:
                raise IncompleteOutcome("pending handover has an incomplete outcome")
            return
        if applied != expected["deployed"] or applied_server != expected["deployed_server"]:
            raise ValueError("successful applied stamps do not match handover")
        if bound is not None and bound != expected:
            raise ValueError("completion pair differs")
        state_write(path, dict(current, phase="complete"))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("phase", choices=("pending", "complete", "recover"))
    p.add_argument("--state", required=True)
    p.add_argument("--plan")
    p.add_argument("--applied")
    p.add_argument("--applied-server")
    args = p.parse_args()
    try:
        bound = None
        if args.plan:
            with open(args.plan, encoding="utf-8") as f:
                bound = pair(json.load(f)["handover"])
        transition(args.state, args.phase, bound, args.applied, args.applied_server)
    except IncompleteOutcome:
        p.exit(1, "machine-handover: pending record with changed applied stamps; incomplete outcome requires explicit recovery\n")
    except (OSError, ValueError, KeyError, TypeError):
        p.exit(1, "machine-handover: state transition refused\n")


if __name__ == "__main__":
    main()
