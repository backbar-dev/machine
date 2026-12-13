#!/usr/bin/env python3
"""The move of the upgrade notes from UPGRADING.md into upgrading.d/ changed
nothing a server reads (run: python3 scripts/tests/test_upgrading_migration.py).

The test finds the commit that first added upgrading.d/ (M) and its parent
(P, the last commit with every note in UPGRADING.md). It then checks, for
every entry in P's UPGRADING.md:

  - the parser as it was at P, run on P's UPGRADING.md, gives the same
    heading, classification and action, in the same order, as today's parser
    run on the notes at M (the notes M added on top come first, as newer);
  - the note's file at M holds the entry's text byte for byte, apart from
    the blank lines and "---" rules that separated the entries;
  - today's notes still carry every one of those headings, since a server
    identifies a note by its heading.

Before upgrading.d/ is committed, M is the working tree and P is HEAD. The
test needs the history (CI checks out with fetch-depth 0), and skips in a
shallow clone that lacks P.
"""

import importlib.util
import os
import subprocess
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
SCRIPT = os.path.join(ROOT, "scripts", "upgrading-notes.py")


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


new = load(SCRIPT, "notes_now")


def git(*args):
    return subprocess.run(["git", "-C", ROOT, *args], check=True, capture_output=True).stdout.decode("utf-8")


def find_move():
    """(P, M): M is None when the move is not yet committed."""
    added = git("log", "--format=%H", "--diff-filter=A", "--reverse", "--", "upgrading.d/").split()
    if added:
        return git("rev-parse", f"{added[0]}^").strip(), added[0]
    return git("rev-parse", "HEAD").strip(), None


def old_chunks(text):
    """The text before the first entry, and each entry's lines up to the next
    entry, cut where the old parser saw a heading."""
    lines = text.split("\n")
    starts, intro, fence = [], True, False
    for i, line in enumerate(lines):
        if line.startswith("```"):
            fence = not fence
        elif fence:
            continue
        elif intro:
            intro = line.strip() != "---"
        elif line.startswith("## "):
            starts.append(i)
    chunks = [lines[s:(starts[k + 1] if k + 1 < len(starts) else len(lines))] for k, s in enumerate(starts)]
    return lines[:starts[0]], chunks


class Move(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.p, cls.m = find_move()
            cls.old_text = git("show", f"{cls.p}:UPGRADING.md")
            old_script = git("show", f"{cls.p}:scripts/upgrading-notes.py")
        except subprocess.CalledProcessError:
            raise unittest.SkipTest("the commit before the move is not in this clone")
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as f:
            f.write(old_script)
        try:
            cls.old = load(f.name, "notes_then")
        finally:
            os.unlink(f.name)
        if cls.m:
            cls.moved = new.load_rev(cls.m, git("rev-parse", "--absolute-git-dir").strip())
            cls.read_note = staticmethod(lambda name: git("show", f"{cls.m}:upgrading.d/{name}"))
        else:
            cls.moved = new.load_dir(ROOT)
            cls.read_note = staticmethod(lambda name: open(os.path.join(ROOT, "upgrading.d", name), encoding="utf-8").read())
        cls.old_entries, cls.old_errors = cls.old.parse(cls.old_text)

    def test_the_old_file_was_clean(self):
        self.assertEqual(self.old_errors, [])
        self.assertGreater(len(self.old_entries), 100)

    def test_the_moved_notes_are_clean(self):
        self.assertEqual(self.moved.errors, [])

    def test_the_old_and_new_parsers_agree_on_every_entry(self):
        old_heads = {e["heading"] for e in self.old_entries}
        added = [e for e in self.moved.entries if e["heading"] not in old_heads]
        self.assertEqual(self.moved.entries, added + self.old_entries)
        self.assertLessEqual(len(added), 1, "the move commit should add at most its own note")

    def test_today_reads_the_old_file_as_it_was_read(self):
        self.assertEqual(new.parse(self.old_text), (self.old_entries, self.old_errors))
        self.assertEqual(new.headings(self.old_text), self.old.headings(self.old_text))

    def test_every_note_holds_its_entry_byte_for_byte(self):
        intro, chunks = old_chunks(self.old_text)
        self.assertEqual("\n".join(intro + [l for c in chunks for l in c]), self.old_text)
        self.assertEqual(len(chunks), len(self.old_entries))
        for chunk, entry in zip(chunks, self.old_entries):
            body = list(chunk)
            while body and body[-1].strip() in ("", "---"):
                body.pop()
            tail = chunk[len(body):]
            self.assertTrue(all(l.strip() in ("", "---") for l in tail))
            name = self.moved.files[entry["heading"]]
            self.assertEqual(self.read_note(name), "\n".join(body) + "\n", name)

    def test_today_still_carries_every_heading(self):
        now = new.load_dir(ROOT)
        missing = {e["heading"] for e in self.old_entries} - now.headings()
        self.assertEqual(missing, set(), "a server identifies a note by its heading; restore these headings")


if __name__ == "__main__":
    unittest.main()
