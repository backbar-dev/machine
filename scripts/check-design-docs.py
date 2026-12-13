#!/usr/bin/env python3
"""Refuse a design doc whose front matter is not valid YAML.

    check-design-docs.py [ROOT]

Reads every design-docs/**/*.md under ROOT (the repository root by default).
A page that opens with a "---" line has YAML front matter up to the next
"---" line, and it must parse as a mapping. An unquoted colon in a title,
such as "title: Keeping Caddy: nginx declined", is the usual fault: the docs
site cannot build the page, and its build then fails for the whole site.

A page under design-docs/decisions/ (apart from one whose name starts with an
underscore) is a decision record and must also carry the fields that
design-docs/decisions/_index.md describes: a date, a status of accepted or
superseded, and the links "supersedes" and "superseded_by", which name other
records by file name without ".md". The check refuses a superseded record that
names no successor or one that does not exist, a link that is not matched at
the other end, an accepted record that names a successor, and a record that
lacks the headings "The decision", "Alternatives considered" and "The reason".

Exits 1 and prints "file:line: reason" for each page at fault.
"""

from __future__ import annotations

import datetime
import os
import re
import sys

import yaml


def front_matter(text: str) -> tuple[str, int] | None:
    """The YAML between the opening and closing --- lines, and the line number
    (1-based) at which it starts; None when the page has no front matter."""
    lines = text.splitlines()
    if not lines or lines[0].rstrip() != "---":
        return None
    for i in range(1, len(lines)):
        if lines[i].rstrip() == "---":
            return "\n".join(lines[1:i]) + "\n", 2
    return "\n".join(lines[1:]) + "\n", 2


def problems(path: str, shown: str) -> list[str]:
    with open(path, encoding="utf-8") as f:
        found = front_matter(f.read())
    if found is None:
        return []
    block, first = found
    try:
        data = yaml.safe_load(block)
    except yaml.YAMLError as err:
        mark = getattr(err, "problem_mark", None)
        line = first + mark.line if mark else first
        reason = getattr(err, "problem", None) or str(err)
        context = getattr(err, "context", None)
        if context:
            reason = f"{context}: {reason}"
        return [f"{shown}:{line}: front matter is not valid YAML ({reason}); quote any value that contains a colon"]
    if data is not None and not isinstance(data, dict):
        return [f"{shown}:{first}: front matter must be a mapping of names to values"]
    return []


STATUSES = ("accepted", "superseded")
REQUIRED_HEADINGS = ("The decision", "Alternatives considered", "The reason")


def as_list(value) -> list | None:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [value]
    return value if isinstance(value, list) and all(isinstance(v, str) for v in value) else None


def decision_problems(root: str) -> list[str]:
    """The decision-record rules, over every record under design-docs/decisions/."""
    base = os.path.join(root, "design-docs", "decisions")
    if not os.path.isdir(base):
        return []
    records: dict[str, tuple[str, dict, str]] = {}
    for name in sorted(os.listdir(base)):
        if name.endswith(".md") and not name.startswith("_"):
            full = os.path.join(base, name)
            with open(full, encoding="utf-8") as f:
                text = f.read()
            found = front_matter(text)
            try:
                data = yaml.safe_load(found[0]) if found else None
            except yaml.YAMLError:
                continue  # the front-matter check reports it
            shown = f"design-docs/decisions/{name}"
            records[name[:-3]] = (shown, data if isinstance(data, dict) else {}, text)
    out: list[str] = []
    for slug, (shown, data, text) in records.items():
        status = data.get("status")
        date = data.get("date")
        if isinstance(date, datetime.date):
            date = date.isoformat()
        if not (isinstance(date, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", date)):
            out.append(f"{shown}:2: a decision record needs a date written as YYYY-MM-DD")
        if status not in STATUSES:
            out.append(f"{shown}:2: status must be accepted or superseded, not {status!r}")
        supersedes = as_list(data.get("supersedes"))
        by = as_list(data.get("superseded_by"))
        if supersedes is None or by is None or len(by) > 1:
            out.append(f"{shown}:2: supersedes is a list of record names and superseded_by is one record name")
            continue
        if status == "superseded" and not by:
            out.append(f"{shown}:2: a superseded record must name its successor in superseded_by")
        if status == "accepted" and by:
            out.append(f"{shown}:2: an accepted record cannot have a successor; mark it superseded, or remove superseded_by")
        for other in supersedes:
            if other not in records:
                out.append(f"{shown}:2: supersedes names {other}, which is not a record in design-docs/decisions/")
            elif slug not in (as_list(records[other][1].get("superseded_by")) or []):
                out.append(f"{shown}:2: supersedes {other}, but {other} does not name {slug} in superseded_by")
        for other in by:
            if other not in records:
                out.append(f"{shown}:2: superseded_by names {other}, which is not a record in design-docs/decisions/")
            else:
                if slug not in (as_list(records[other][1].get("supersedes")) or []):
                    out.append(f"{shown}:2: superseded_by names {other}, but {other} does not list {slug} in supersedes")
                if str(records[other][1].get("date")) < str(date):
                    out.append(f"{shown}:2: the successor {other} is dated before this record")
        headings = {m.group(1).strip() for m in re.finditer(r"^#{2,3} (.+)$", text, re.MULTILINE)}
        for need in REQUIRED_HEADINGS:
            if need not in headings:
                out.append(f"{shown}: a decision record needs a heading \"{need}\"")
    return out


def check(root: str) -> list[str]:
    found: list[str] = []
    base = os.path.join(root, "design-docs")
    for dirpath, dirs, files in os.walk(base):
        dirs.sort()
        for name in sorted(files):
            if name.endswith(".md"):
                full = os.path.join(dirpath, name)
                found += problems(full, os.path.relpath(full, root).replace(os.sep, "/"))
    return found + decision_problems(root)


def main(argv: list[str]) -> int:
    root = argv[1] if len(argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
    bad = check(root)
    for line in bad:
        print(line, file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
