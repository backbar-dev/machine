#!/usr/bin/env python3
"""urgent-note.py -- read the "Urgent: yes" mark in Machine's upgrade notes.

An upgrade note (upgrading.d/<YYYY-MM-DD>-<slug>.md) may carry one line
"Urgent: yes", outside fenced code. A server then takes the release that adds
the note without the 3-day wait (docs/12, "How a server follows Machine").

    urgent-note.py check [ROOT]
        Fail when a note carries any other line that starts with "Urgent:",
        in any case or indented, outside fenced code, or carries the mark
        twice. ROOT is the Machine checkout (default ".").

    urgent-note.py release PREVIOUS TARGET [HEADER]
        In the Machine repository in the current directory, print "yes" when
        a note added since the previous tag carries the mark and none are
        malformed. If more than one commit is covered, the first line
        from release-tag.sh must confirm the same two endpoints.

    urgent-note.py pending GIT_DIR APPLIED DEPLOYED
        Print the name of each note that carries the mark and was added
        between the two commits. vps-host-apply asks this while a change waits
        for its release to be old enough.

Nothing in a note is evaluated or passed to a shell.
"""
import pathlib
import re
import subprocess
import sys

LOOSE = re.compile(r"^\s*urgent\s*:", re.IGNORECASE)
MARK = "Urgent: yes"
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def marks(text):
    """The lines outside fenced code that look like an Urgent line."""
    out, fence = [], ""
    for line in text.splitlines():
        match = FENCE.match(line)
        if match:
            run, info = match.groups()
            if fence:
                if run.startswith(fence) and not info.strip(" \t"):
                    fence = ""
            elif run[0] == "~" or "`" not in info:
                fence = run
        elif not fence and LOOSE.match(line):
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


def release(previous, target, header=""):
    def git(*args):
        return subprocess.run(["git", *args], capture_output=True, text=True, check=True, timeout=60).stdout
    try:
        base = git("rev-parse", "--verify", f"refs/tags/{previous}^{{commit}}").strip()
        tip = git("rev-parse", "--verify", f"{target}^{{commit}}").strip()
        # A missing tag can silently widen a batch. Require the publisher
        # to agree with Git. Never select a tag or read marks from the body.
        if (base != git("rev-parse", f"{tip}^").strip()
                and header != f"Scaffold release at {tip[:12]}, after {previous}."):
            print("no")
            return 0
        added = git("diff", "--name-only", "--no-renames", "--diff-filter=A", base, tip,
                    "--", "upgrading.d/").split()
        seen = [urgent(git("show", f"{tip}:{name}")) for name in added]
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        seen = [None]
    print("yes" if seen and None not in seen and True in seen else "no")
    return 0


def pending(git_dir, applied, deployed):
    def git(*args):
        return subprocess.run(["git", "--git-dir", git_dir, *args], capture_output=True, text=True, check=True, timeout=60).stdout
    for name in git("diff", "--name-only", "--no-renames", "--diff-filter=A", applied, deployed,
                    "--", "upgrading.d/").split():
        if urgent(git("show", f"{deployed}:{name}")):
            print(pathlib.PurePath(name).stem)
    return 0


def main(argv):
    if argv and argv[0] == "check" and len(argv) <= 2:
        return check(argv[1] if len(argv) == 2 else ".")
    if len(argv) in (3, 4) and argv[0] == "release":
        return release(*argv[1:])
    if len(argv) == 4 and argv[0] == "pending":
        return pending(*argv[1:])
    print("usage: urgent-note.py check [ROOT] | release PREVIOUS TARGET [HEADER] | pending GIT_DIR APPLIED DEPLOYED", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
