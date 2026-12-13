#!/usr/bin/env python3
"""The review-tier file: its format, its validator and its matcher.

Each repository keeps a file `.backbar/review-tiers` that lists the paths whose
change needs an independent review (second tier in the charter's decision
tiers). Every other path is first tier, and the agent that made the change
decides it alone.

Format, one pattern per line:

  * A blank line is ignored. A line whose first character is `#` is a comment.
    A comment never follows a pattern on the same line.
  * Every other line is one glob, with no spaces in it. The glob is anchored at
    the repository root and uses `/` between folders.
  * `*` matches any run of characters inside one path segment, and `?` matches
    one character inside one segment. Neither crosses a `/`.
  * `**` must make up a whole segment. It matches zero or more folders, so
    `a/**/b.go` matches `a/b.go` and `a/x/y/b.go`, and `a/**` matches every file
    under `a/`.
  * A glob that ends in `/` means everything under that folder, as `dir/**` does.
  * There is no negation. A file is second tier when any pattern matches it.

The reviewer also treats these paths as second tier whatever the file says, so
that no change can switch review off for itself (see FLOOR).

Usage:
  tiers.py FILE [--root DIR]        validate the file; with --root, also refuse a
                                    pattern that matches no tracked file
  tiers.py FILE --classify PATH...  print first or second for the given paths

Exits 0 when the file is valid, 1 and prints "file:line: reason" otherwise.
Only the standard library is used.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys

FLOOR = (
    ".backbar/review-tiers",
    ".github/workflows/**",
    ".github/CODEOWNERS",
    "review/**",
)
MAX_PATTERNS = 200
MAX_LENGTH = 200


def _segment_regex(segment: str) -> str:
    out = []
    for ch in segment:
        if ch == "*":
            out.append("[^/]*")
        elif ch == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(ch))
    return "".join(out)


def compile_glob(pattern: str) -> "re.Pattern[str]":
    """The regular expression for one already-validated glob."""
    if pattern.endswith("/"):
        pattern += "**"
    parts = pattern.split("/")
    rx = ""
    for i, seg in enumerate(parts):
        last = i == len(parts) - 1
        if seg == "**":
            rx += ".+" if last else "(?:[^/]+/)*"
        else:
            rx += _segment_regex(seg) + ("" if last else "/")
    return re.compile(rx + r"\Z")


def problem_with(pattern: str) -> str | None:
    """Why a glob is not acceptable, or None when it is."""
    if len(pattern) > MAX_LENGTH:
        return f"longer than {MAX_LENGTH} characters"
    if re.search(r"\s", pattern):
        return "contains whitespace"
    if pattern.startswith("/"):
        return "starts with / (every glob is already anchored at the repository root)"
    if pattern.startswith("!"):
        return "negation is not supported"
    if "\\" in pattern:
        return "contains a backslash"
    if "[" in pattern or "]" in pattern or "{" in pattern or "}" in pattern:
        return "uses a bracket or brace (only * ? and ** are supported)"
    segments = pattern.rstrip("/").split("/")
    if "" in segments:
        return "contains an empty path segment"
    if ".." in segments or "." in segments:
        return "contains a . or .. segment"
    for seg in segments:
        if "**" in seg and seg != "**":
            return "** must be a whole path segment"
    return None


def parse(text: str) -> tuple[list[tuple[int, str]], list[str]]:
    """Return (patterns with line numbers, problems as 'line N: reason')."""
    patterns: list[tuple[int, str]] = []
    problems: list[str] = []
    seen: dict[str, int] = {}
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        why = problem_with(line)
        if why:
            problems.append(f"{number}: {line!r} {why}")
            continue
        if line in seen:
            problems.append(f"{number}: {line!r} repeats line {seen[line]}")
            continue
        seen[line] = number
        patterns.append((number, line))
    if not patterns and not problems:
        problems.append("1: the file lists no pattern")
    if len(patterns) > MAX_PATTERNS:
        problems.append(f"1: more than {MAX_PATTERNS} patterns")
    return patterns, problems


def matches(patterns: list[str], path: str) -> bool:
    return any(compile_glob(p).match(path) for p in patterns)


def classify(patterns: list[str], paths: list[str]) -> tuple[str, list[str]]:
    """('second', the paths that made it second tier) or ('first', [])."""
    rules = list(patterns) + list(FLOOR)
    hit = [p for p in paths if matches(rules, p)]
    return ("second", hit) if hit else ("first", [])


def tracked_files(root: str) -> list[str]:
    try:
        out = subprocess.run(
            ["git", "-C", root, "ls-files"], capture_output=True, text=True, check=True
        ).stdout
        return [line for line in out.splitlines() if line]
    except (subprocess.CalledProcessError, FileNotFoundError):
        found = []
        for base, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d != ".git"]
            for name in files:
                found.append(os.path.relpath(os.path.join(base, name), root).replace(os.sep, "/"))
        return found


def validate(text: str, root: str | None = None) -> list[str]:
    patterns, problems = parse(text)
    if root is not None and not problems:
        files = tracked_files(root)
        for number, pat in patterns:
            rx = compile_glob(pat)
            if not any(rx.match(f) for f in files):
                problems.append(f"{number}: {pat!r} matches no file in the repository")
    return problems


def main(argv: list[str]) -> int:
    args = argv[1:]
    root = None
    classify_paths: list[str] | None = None
    positional: list[str] = []
    i = 0
    while i < len(args):
        if args[i] == "--root" and i + 1 < len(args):
            root = args[i + 1]
            i += 2
        elif args[i] == "--classify":
            classify_paths = args[i + 1 :]
            break
        else:
            positional.append(args[i])
            i += 1
    if len(positional) != 1:
        print(__doc__.split("Usage:")[1].split("Exits")[0].strip(), file=sys.stderr)
        return 2
    path = positional[0]
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError as exc:
        print(f"{path}: cannot read: {exc}", file=sys.stderr)
        return 1
    problems = validate(text, root)
    for p in problems:
        print(f"{path}:{p}")
    if problems:
        return 1
    if classify_paths is not None:
        patterns = [p for _, p in parse(text)[0]]
        for p in classify_paths:
            print(f"{classify(patterns, [p])[0]}\t{p}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
