#!/usr/bin/env python3
"""Refuse a change that adds a retired term.

    check-retired-terms.py [--base REF] [--diff FILE|-] [--data FILE] [--root DIR]

Reads the lines that a change ADDS, and never the lines it leaves alone, so a
retired name that already stands in history or in an old record does not fail
a later change. By default the change is `git diff REF...HEAD` run in ROOT,
where REF is --base, else the pull request's base in CI, else origin/main.
`--diff -` reads a unified diff from standard input instead, which is how the
tests and other repositories drive it.

The data file (scripts/retired-terms.json by default) lists each retired term,
the word that replaces it and the paths the term applies to. A term may give a
"pattern", a regular expression matched in any case, in place of the word. A term matches
without regard to case, as a plural, and inside an identifier: WorkspaceID,
workspace_id, tenant-id and Tenants all match "workspace" and "tenant". A term
never matches inside a longer word, so "lieutenant" and "Bayesian" pass.

Two ways to allow a term, both deliberately narrow:

  * the marker named in the data file (retired-term-ok) on the same line, for
    a line that quotes the old name in order to map it to the new one;
  * the data file's exclude_paths, for vendored or third-party files and the
    changelog.

Another repository can use this script unchanged: keep the script at a pinned
commit, give that repository its own data file, and call
`check-retired-terms.py --data its-own-retired-terms.json`. Only the standard
library is used.

Exits 1 and prints "file:line: reason" for each added line at fault.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DATA = os.path.join(HERE, "retired-terms.json")


def glob_to_regex(glob: str) -> re.Pattern[str]:
    """A path glob in which ** crosses directories and * and ? stay in one."""
    out, i = "", 0
    while i < len(glob):
        c = glob[i]
        if glob.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
            continue
        if c == "*":
            if glob.startswith("**", i):
                out += ".*"
                i += 2
                continue
            out += "[^/]*"
        elif c == "?":
            out += "[^/]"
        else:
            out += re.escape(c)
        i += 1
    return re.compile("^" + out + "$")


def path_matches(path: str, globs: list[str]) -> bool:
    return any(glob_to_regex(g).match(path) for g in globs)


def split_identifiers(line: str) -> str:
    """Put a space at each camelCase boundary, so WorkspaceID reads as
    "Workspace ID". Underscores, hyphens and dots already separate words."""
    line = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", line)
    line = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", line)
    return line


def term_regex(term: str) -> re.Pattern[str]:
    """The term as whole words, with an optional plural, in any case. Spaces
    and hyphens inside the term match each other or an underscore."""
    words = re.split(r"[\s\-_]+", term.strip())
    body = r"[\s\-_]+".join(re.escape(w) for w in words)
    return re.compile(r"(?<![A-Za-z])" + body + r"(?:e?s)?(?![A-Za-z])", re.IGNORECASE)


def load(data_path: str) -> dict:
    with open(data_path, encoding="utf-8") as f:
        data = json.load(f)
    for t in data["terms"]:
        # A term with a pattern matches that regular expression, in any case,
        # in place of the word rules of term_regex.
        t["_re"] = re.compile(t["pattern"], re.IGNORECASE) if "pattern" in t else term_regex(t["term"])
    data.setdefault("marker", "retired-term-ok")
    data.setdefault("exclude_paths", [])
    return data


def added_lines(diff: str):
    """Yield (path, line number, text) for every added line of a unified diff."""
    path, new = None, 0
    for raw in diff.splitlines():
        if raw.startswith("+++ "):
            name = raw[4:].split("\t")[0]
            path = None if name == "/dev/null" else (name[2:] if name.startswith("b/") else name)
        elif raw.startswith("@@"):
            m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", raw)
            new = int(m.group(1)) if m else 0
        elif path is not None and raw.startswith("+") and not raw.startswith("+++"):
            yield path, new, raw[1:]
            new += 1
        elif path is not None and raw.startswith(" "):
            new += 1


def problems(diff: str, data: dict) -> list[str]:
    found: list[str] = []
    for path, number, text in added_lines(diff):
        if path_matches(path, data["exclude_paths"]) or data["marker"] in text:
            continue
        spaced = split_identifiers(text)
        for t in data["terms"]:
            if not path_matches(path, t.get("paths", ["**"])):
                continue
            hit = t["_re"].search(text) or t["_re"].search(spaced)
            if hit:
                found.append(
                    f'{path}:{number}: "{hit.group(0)}" is a retired term; write "{t["replacement"]}" '
                    f'(add {data["marker"]} to the line if it quotes the old name to map it)'
                )
    return found


def git_diff(root: str, base: str | None) -> str:
    ref = base or os.environ.get("RETIRED_TERMS_BASE") or "origin/main"
    cmd = ["git", "-C", root, "diff", "--unified=0", "--no-color", "--no-ext-diff", f"{ref}...HEAD"]
    out = subprocess.run(cmd, capture_output=True, text=True)
    if out.returncode != 0:
        sys.exit(f"check-retired-terms: cannot diff against {ref}: {out.stderr.strip()}")
    return out.stdout


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base", help="the ref to compare with (default origin/main)")
    ap.add_argument("--diff", help="read a unified diff from this file, or - for standard input")
    ap.add_argument("--data", default=DEFAULT_DATA, help="the data file of retired terms")
    ap.add_argument("--root", default=os.path.join(HERE, ".."), help="the repository root")
    args = ap.parse_args(argv[1:])
    data = load(args.data)
    if args.diff == "-":
        diff = sys.stdin.read()
    elif args.diff:
        with open(args.diff, encoding="utf-8") as f:
            diff = f.read()
    else:
        diff = git_diff(args.root, args.base)
    bad = problems(diff, data)
    for line in bad:
        print(line, file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
