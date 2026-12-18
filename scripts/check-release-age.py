#!/usr/bin/env python3
"""Read-only release check for the dedicated Machine update runner and its CI.

Run this from an independently pinned Machine tree with python3 -I. Supply
the server's protected base SHA from the trusted event. The runner supplies
the proposed Renovate file on stdin to --select, before resolving those
presets. Pin the runner to that file with config discovery off. CI uses
--verify with the proposed server commit, before checking
out or executing the proposed scaffold. Both read Git objects directly.

Success writes the tag and exact Machine commit as JSON. Use only that
commit in a clean checkout. The existing caller, shim, signature and
authority checks still apply. This command cannot enable adoption.
"""
import argparse
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
rings = runpy.run_path(str(HERE / "advance-rings.py"))
presets = rings["presets"]
MACHINE = "backbar-dev/machine"
URL = f"https://github.com/{MACHINE}.git"
CONFIGS = ("renovate.json5", "renovate.json", ".github/renovate.json5",
           ".github/renovate.json", ".renovaterc", ".renovaterc.json")
# The shared server checker supports CONFIGS. Other files a dedicated runner
# can discover must not shadow them or be introduced by a proposal.
ALTERNATIVES = ("renovate.jsonc", ".github/renovate.jsonc", ".renovaterc.jsonc", ".renovaterc.json5",
                ".gitlab/renovate.json", ".gitlab/renovate.jsonc", ".gitlab/renovate.json5")
DAYS = {"ring-3": 3, "ring-7": 7}


class Refused(ValueError):
    """A fixed diagnostic code, independent of proposed file contents."""


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args], timeout=180,
                                   stderr=subprocess.PIPE).decode("utf-8")


def entry(repo, rev, mode, *names):
    lines = git(repo, "ls-tree", rev, "--", *names).splitlines()
    require(len(lines) == 1 and lines[0].startswith(mode + " "), "tree")
    meta, name = lines[0].split("\t")
    return name, meta.split()[2]


def config_blob(server, rev):
    name, blob = entry(server, rev, "100644", *CONFIGS, *ALTERNATIVES)
    require(name in CONFIGS, "config path")
    return name, blob


def server_base(server, base):
    require(rings["SHA"].fullmatch(base) and git(server, "cat-file", "-t", base) == "commit\n", "base")
    _, modules = entry(server, base, "100644", ".gitmodules")
    fields = git(server, "config", "--no-includes", "--blob", modules, "-z", "--list").split("\0")
    values = [field.split("\n", 1) for field in fields if field]
    paths = [pair for pair in values if pair[0].endswith(".path") and
             (pair[0] == "submodule.scaffold.path" or os.path.normpath(pair[-1]) == "scaffold")]
    require(paths == [["submodule.scaffold.path", "scaffold"]], "mapping")

    def one(field):
        items = [pair for pair in values if pair[0] == "submodule.scaffold." + field]
        require(len(items) == 1 and len(items[0]) == 2, field)
        return items[0][1]

    require(re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
                         r"backbar-dev/machine(?:\.git)?", one("url")), "url")
    branch = one("branch")
    require(branch in DAYS, "ring")
    _, current = entry(server, base, "160000", "scaffold")
    name, blob = config_blob(server, base)
    return modules, DAYS[branch], current, name, git(server, "cat-file", "blob", blob)


def proposal(previous, proposed):
    """A suggestion may change only the matching Machine preset versions."""
    return presets["preset_change"](previous, proposed, ring=True)


def releases(directory):
    # gh follows the API pagination links. A failed page invalidates the run.
    raw = subprocess.check_output([
        "gh", "api", "--hostname", "github.com", "--paginate", "--slurp",
        "-H", "Cache-Control: no-cache", f"repos/{MACHINE}/releases?per_page=100",
    ], cwd=directory, timeout=120, stderr=subprocess.PIPE)
    pages = json.loads(raw, object_pairs_hook=presets["unique"])
    require(isinstance(pages, list) and pages, "pages")
    records = []
    for n, page in enumerate(pages):
        require(isinstance(page, list) and 0 < len(page) <= 100 and
                (n == len(pages) - 1 or len(page) == 100), "page")
        records.extend(page)
    return records


def published_by_actions(release):
    # release.yml only publishes stable releases. A prerelease created
    # by hand can keep its earlier publication time when promoted.
    # The bot identifies the publisher, not a particular workflow run.
    author = release.get("author")
    return (isinstance(author, dict) and type(author.get("id")) is int
            and author["id"] == 41898282 and author.get("login") == "github-actions[bot]"
            and author.get("type") == "Bot")


def eligible(repo, records, current, days, now):
    """Validate before applying the same first-parent order as advance-rings."""
    pinned = {}
    tags = set()
    for r in records:
        require(isinstance(r, dict) and isinstance(r.get("tag_name"), str), "release")
        tag = r["tag_name"]
        if not presets["TAG"].fullmatch(tag):
            continue
        require(tag not in tags, "duplicate tag")
        tags.add(tag)
        require(all(type(r.get(k)) is bool for k in ("draft", "prerelease", "immutable")), "flags")
        if r["draft"] or r["prerelease"] or not r["immutable"]:
            continue
        stamp = r.get("published_at")
        target = r.get("target_commitish")
        require(isinstance(stamp, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", stamp),
                "publication")
        require(isinstance(target, str) and rings["SHA"].fullmatch(target)
                and target not in pinned, "target")
        require(presets["release_tag_key"](tag), "calendar")
        pinned[target] = r
    ordered = rings["released"](repo, "refs/heads/main", pinned.values())
    require(len(ordered) == len(pinned), "tag or first parent")
    return [(pinned[sha]["tag_name"], sha) for sha, when in ordered
            if when <= now - days * 86400 and sha != current and published_by_actions(pinned[sha])]


def upstream(directory):
    # No tags, remote aliases or shallow boundary from a candidate checkout.
    git(directory, "init", "--bare", "--quiet")
    git(directory, "fetch", "--quiet", "--no-recurse-submodules", "--no-tags",
        "--filter=tree:0", URL, "refs/heads/main:refs/heads/main", "refs/tags/v*:refs/tags/v*")
    return releases(directory)


def check(server, base, candidate, suggestion):
    modules, days, current, filename, previous = server_base(server, base)
    if candidate is not None:
        require(rings["SHA"].fullmatch(candidate) and
                git(server, "cat-file", "-t", candidate) == "commit\n", "candidate")
        git(server, "merge-base", "--is-ancestor", base, candidate)
        require(entry(server, candidate, "100644", ".gitmodules")[1] == modules, "policy change")
        name, blob = config_blob(server, candidate)
        require(name == filename, "config path")
        suggestion = git(server, "cat-file", "blob", blob)
        _, target = entry(server, candidate, "160000", "scaffold")
    tag = proposal(previous, suggestion)
    now = int(time.time())
    with tempfile.TemporaryDirectory() as repo:
        choices = eligible(repo, upstream(repo), current, days, now)
        if candidate is None:
            require(choices, "age")
            require(choices[0][0] == tag, "selection")
            target = choices[0][1]
        else:
            # A later release during review does not disqualify the exact pin.
            require((tag, target) in choices, "pin")
        git(repo, "merge-base", "--is-ancestor", current, target)
        return {"tag": tag, "commit": target}


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--server", type=Path, required=True)
    parser.add_argument("--base", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--select", action="store_true")
    mode.add_argument("--verify", metavar="COMMIT")
    args = parser.parse_args()
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    os.environ.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                      GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="https", GIT_NO_REPLACE_OBJECTS="1",
                      GIT_NO_LAZY_FETCH="1")
    try:
        result = check(args.server.resolve(strict=True), args.base, args.verify,
                       sys.stdin.buffer.read().decode() if args.select else None)
    except Refused as exc:
        print(f"release-age: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, subprocess.SubprocessError, RecursionError):
        print("release-age: evidence", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
