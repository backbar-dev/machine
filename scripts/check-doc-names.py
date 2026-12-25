#!/usr/bin/env python3
"""Refuse a new numbered doc under docs/.

    check-doc-names.py [ROOT]

New docs are named by topic, such as docs/security-lab.md, and never take the
next number. Two pull requests written at the same time each claim the same
next number, and one of them must then be renamed and every link to it
rewritten. The numbered docs that existed when the rule began keep their
numbers, so no link to them breaks; they are listed in NUMBERED below, and the
list only ever shrinks. docs/maintainers/parallel-agents.md gives the reason.

The files in REFERRING tell a person which section of a doc to follow, so each
section that they name must exist. Write such a reference as
'Section' in docs/file.md, or as docs/file.md, "Section".

Exits 1 and names each file when a numbered file under docs/ is not in the
list, at any depth, or when a named doc or section does not exist. ROOT
defaults to the repository root.
"""

from __future__ import annotations

import os
import re
import sys

# The numbered docs on main when the rule began (2026-12-07). Never add to
# this list: a new doc takes a topic name instead.
NUMBERED = frozenset(
    {
        "docs/01-prerequisites.md",
        "docs/02-local-testing.md",
        "docs/03-provisioning-a-server.md",
        "docs/04-server-repo.md",
        "docs/05-access-model.md",
        "docs/06-auditing.md",
        "docs/07-auth.md",
        "docs/08-security-model.md",
        "docs/09-recovery.md",
        "docs/10-lts-migration.md",
        "docs/11-incident-response.md",
        "docs/12-applying-scaffold-updates.md",
        "docs/13-secrets.md",
        "docs/14-server-tooling.md",
        "docs/15-release-tree.md",
        "docs/16-working-on-a-server.md",
        "docs/17-assurance-matrix.md",
        "docs/20-essential-eight.md",
        "docs/21-asvs.md",
        "docs/22-quarantine.md",
        "docs/23-crypto-inventory.md",
    }
)

NUMBERED_NAME = re.compile(r"^\d+[-_.]")


def numbered_files(root: str) -> list[str]:
    """Every file under root/docs whose name starts with a number, as a
    repository path with forward slashes."""
    found = []
    base = os.path.join(root, "docs")
    for dirpath, _dirs, files in os.walk(base):
        for name in files:
            if NUMBERED_NAME.match(name):
                rel = os.path.relpath(os.path.join(dirpath, name), root)
                found.append(rel.replace(os.sep, "/"))
    return sorted(found)


def refused(root: str) -> list[str]:
    return [p for p in numbered_files(root) if p not in NUMBERED]


REFERRING = ("docs/13-secrets.md", "scripts/server/new-server-strings.yaml")
DOC = r"(?<![\w/.])(?:scaffold/)?(docs/[\w/-]+)(?:\.md)?"
SECTION = r"""["']([A-Z][^"'\n]{3,80})["']"""
REFERENCES = (re.compile(SECTION + r",? in " + DOC), re.compile(DOC + r",?\s+" + SECTION))


def missing_sections(root: str) -> list[str]:
    """Every reference in REFERRING to a doc or section that does not exist."""
    docs = {}
    for dirpath, _dirs, files in os.walk(os.path.join(root, "docs")):
        for name in files:
            if name.endswith(".md"):
                path = os.path.join(dirpath, name)
                with open(path, encoding="utf-8") as f:
                    headings = {h.replace("`", "").strip() for h in re.findall(r"(?m)^#+ (.+)$", f.read())}
                docs[os.path.relpath(path, root).replace(os.sep, "/")[:-3]] = headings
    found = []
    for path in REFERRING:
        if not os.path.exists(os.path.join(root, path)):
            continue
        with open(os.path.join(root, path), encoding="utf-8") as f:
            text = re.sub(r"\n[ #]*", " ", f.read())
        # A doc may be named by its number alone, such as docs/13.
        named = {d: next((h for p, h in docs.items() if p == d or p.startswith(d + "-") and d[-1].isdigit()), None)
                 for d in re.findall(DOC, text)}
        found += [f"{path}: {d} does not exist" for d, h in named.items() if h is None and not os.path.isdir(os.path.join(root, d))]
        for i, pattern in enumerate(REFERENCES):
            for m in pattern.finditer(text):
                section, doc = (m[1], m[2]) if i == 0 else (m[2], m[1])
                if named[doc] is not None and section.rstrip(",.") not in named[doc]:
                    found.append(f"{path}: {doc} has no section '{section}'")
    return found


def main(argv: list[str]) -> int:
    root = argv[1] if len(argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
    bad = refused(root)
    for path in bad:
        slug = NUMBERED_NAME.sub("", os.path.basename(path))
        print(
            f"{path}: new docs are named by topic, not by number. "
            f"Rename it, for example to {os.path.dirname(path)}/{slug}, and update the links to it "
            "(docs/maintainers/parallel-agents.md, \"Docs by topic\").",
            file=sys.stderr,
        )
    missing = missing_sections(root)
    for line in missing:
        print(line, file=sys.stderr)
    return 1 if bad or missing else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
