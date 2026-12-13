#!/usr/bin/env python3
"""Refuse a change that names the private estate.

    check-estate-terms.py [--base REF] [--diff FILE|-] [--root DIR] [--require]

The public Backbar repositories must not name the private servers, their
organisations, domains or apps. The list of those names is itself private, so
no repository holds it: the check reads it from the environment, one term to a
line, from ESTATE_TERMS (an Actions secret in CI) or else from the file named
by ESTATE_TERMS_FILE (on a maintainer's own machine). Blank lines and lines
starting with # are ignored.

When neither is set, as on a pull request from a fork, the check prints a
notice that it did not run and passes; with --require it fails instead.

It reads only the lines that a change ADDS, so a name already in history does
not fail a later change. By default the change is `git diff REF...HEAD` run in
ROOT, where REF is --base, else ESTATE_TERMS_BASE, else origin/main.
`--diff -` reads a unified diff from standard input instead.

A term matches in any case as a whole word or a dotted run: "zorbo" matches
"ZORBO", "zorbo.example.org", "zorbo-fellows", "zorbo_admin" and
"ZorboFellows", and never "zorbonic" or "unzorbo". Spaces, hyphens and underscores inside a term match
each other. The path of each added file is checked as well as its lines.

A line that must name a term, which should be rare, carries the marker
estate-ok. The check never prints a term or the text of a line, because a log
is public and masking cannot be trusted with a substring: it prints
"file:line: names a private term", and for a file whose own path names a term
it leaves the path out.

Exits 1 when an added line or path names a term. Only the standard library is
used, so another repository can copy this script unchanged.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

MARKER = "estate-ok"


def read_terms() -> list[str] | None:
    """The terms, or None when no list is set."""
    raw = os.environ.get("ESTATE_TERMS")
    if not raw:
        path = os.environ.get("ESTATE_TERMS_FILE")
        if not path:
            return None
        try:
            with open(path, encoding="utf-8") as f:
                raw = f.read()
        except OSError:
            sys.exit("check-estate-terms: ESTATE_TERMS_FILE cannot be read")
    terms = [t.strip() for t in raw.splitlines()]
    terms = [t for t in terms if t and not t.startswith("#")]
    return terms or None


def term_regex(term: str) -> re.Pattern[str]:
    words = [w for w in re.split(r"[\s\-_]+", term) if w]
    body = r"[\s\-_]+".join(re.escape(w) for w in words)
    return re.compile(r"(?<![A-Za-z0-9])" + body + r"(?![A-Za-z0-9])", re.IGNORECASE)


def split_identifiers(text: str) -> str:
    """A space at each camelCase boundary, so ZorboFellows reads as Zorbo Fellows."""
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", text)


def names_a_term(text: str, patterns: list[re.Pattern[str]]) -> bool:
    spaced = split_identifiers(text)
    return any(p.search(text) or p.search(spaced) for p in patterns)


def added(diff: str):
    """Yield (path, None, None) once for each file a diff adds lines to, then
    (path, number, text) for each added line."""
    path, new = None, 0
    for raw in diff.splitlines():
        if raw.startswith("+++ "):
            name = raw[4:].split("\t")[0]
            path = None if name == "/dev/null" else (name[2:] if name.startswith("b/") else name)
            if path is not None:
                yield path, None, None
        elif raw.startswith("@@"):
            m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", raw)
            new = int(m.group(1)) if m else 0
        elif path is not None and raw.startswith("+") and not raw.startswith("+++"):
            yield path, new, raw[1:]
            new += 1
        elif path is not None and raw.startswith(" "):
            new += 1


def problems(diff: str, terms: list[str]) -> list[str]:
    patterns = [term_regex(t) for t in terms]
    found: list[str] = []
    hidden: set[str] = set()
    for path, number, text in added(diff):
        if number is None:
            if names_a_term(path, patterns):
                hidden.add(path)
                found.append("an added or changed file's path names a private term")
            continue
        if MARKER in text or not names_a_term(text, patterns):
            continue
        where = "a file whose path names a private term" if path in hidden else path
        found.append(f"{where}:{number}: names a private term")
    return found


def git_diff(root: str, base: str | None) -> str:
    ref = base or os.environ.get("ESTATE_TERMS_BASE") or "origin/main"
    cmd = ["git", "-C", root, "diff", "--unified=0", "--no-color", "--no-ext-diff", f"{ref}...HEAD"]
    out = subprocess.run(cmd, capture_output=True, text=True)
    if out.returncode != 0:
        sys.exit(f"check-estate-terms: cannot diff against {ref}")
    return out.stdout


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base", help="the ref to compare with (default origin/main)")
    ap.add_argument("--diff", help="read a unified diff from this file, or - for standard input")
    ap.add_argument("--root", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    ap.add_argument("--require", action="store_true", help="fail when no term list is set")
    args = ap.parse_args(argv[1:])
    terms = read_terms()
    if terms is None:
        msg = "check-estate-terms: no term list is set (ESTATE_TERMS or ESTATE_TERMS_FILE), so the check did not run"
        print(msg, file=sys.stderr)
        return 1 if args.require else 0
    if args.diff == "-":
        diff = sys.stdin.read()
    elif args.diff:
        with open(args.diff, encoding="utf-8") as f:
            diff = f.read()
    else:
        diff = git_diff(args.root, args.base)
    bad = problems(diff, terms)
    for line in bad:
        print(line, file=sys.stderr)
    if not bad:
        print(f"check-estate-terms: no added line names any of the {len(terms)} private terms", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
