#!/usr/bin/env python3
"""urgent-note.py -- read the "Urgent: yes" mark in Machine's upgrade notes.

An upgrade note (upgrading.d/<YYYY-MM-DD>-<slug>.md) may carry one line
"Urgent: yes", outside fenced code. A server then takes the release that adds
the note without the 3-day wait (docs/12, "How a server follows Machine").

    urgent-note.py check [ROOT]
        Fail when a note carries any other line that starts with "Urgent:",
        in any case or indented, outside fenced code, or carries the mark
        twice. ROOT is the Machine checkout (default ".").

    urgent-note.py release PREVIOUS TARGET
        In the Machine repository in the current directory, print "yes" when
        a note added between the two commits carries the mark, and "no"
        otherwise, including when any note added there is malformed.

Nothing in a note is evaluated or passed to a shell.
"""
import pathlib
import re
import subprocess
import sys

LOOSE = re.compile(r"^\s*urgent\s*:", re.IGNORECASE)
MARK = "Urgent: yes"


def marks(text):
    """The lines outside fenced code that look like an Urgent line."""
    out, fenced = [], False
    for line in text.splitlines():
        if line.startswith("```"):
            fenced = not fenced
        elif not fenced and LOOSE.match(line):
            out.append(line.rstrip())
    return out


def urgent(text):
    """True for a well-formed mark, False for none, None for a malformed one."""
    found = marks(text)
    if not found:
        return False
    return True if found == [MARK] else None


def check(root):
    bad = [p for p in sorted(pathlib.Path(root, "upgrading.d").glob("*.md"))
           if urgent(p.read_text(encoding="utf-8")) is None]
    for p in bad:
        print(f"urgent-note: {p.name}: a note may carry one line '{MARK}', exactly so, "
              "and no other Urgent line outside fenced code", file=sys.stderr)
    return 1 if bad else 0


def release(previous, target):
    def git(*args):
        return subprocess.run(["git", *args], capture_output=True, text=True, check=True, timeout=60).stdout
    try:
        added = git("diff", "--name-only", "--no-renames", "--diff-filter=A", previous, target,
                    "--", "upgrading.d/").split()
        seen = [urgent(git("show", f"{target}:{name}")) for name in added]
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        seen = [None]
    print("yes" if seen and None not in seen and True in seen else "no")
    return 0


def main(argv):
    if argv and argv[0] == "check" and len(argv) <= 2:
        return check(argv[1] if len(argv) == 2 else ".")
    if len(argv) == 3 and argv[0] == "release":
        return release(argv[1], argv[2])
    print("usage: urgent-note.py check [ROOT] | release PREVIOUS TARGET", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
