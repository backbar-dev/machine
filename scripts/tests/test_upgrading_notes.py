#!/usr/bin/env python3
"""Tests for scripts/upgrading-notes.py (run: python3 scripts/tests/test_upgrading_notes.py)."""

import ast
import importlib.util
import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "upgrading-notes.py")
spec = importlib.util.spec_from_file_location("notes", SCRIPT)
notes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(notes)

# The old layout: every entry in UPGRADING.md, after the introduction.
H = "# Upgrading\n\nIntro.\n\n---\n\n"

GOOD = """# Upgrading

## How to upgrade

Auto-apply lines are not needed here.

---

## 2026-12-05 — Two

Auto-apply: no — move the inventory into the repo

## 2026-12-04 — One

Auto-apply: yes

```
Auto-apply: ignored inside a fence
```
"""

INDEX = "# Upgrading\n\n## How to upgrade\n\nRead the notes in upgrading.d/.\n"
ONE = "## 2026-12-04 — One\n\nAuto-apply: yes\n"
TWO = "## 2026-12-05 — Two\n\nAuto-apply: yes\n"
TWO_NO = "## 2026-12-05 — Two\n\nAuto-apply: no — do the thing\n"


def frag(files, index=INDEX):
    return notes.from_fragments(files, index)


class OldLayout(unittest.TestCase):
    """The single-file parser, still used for scaffolds from before the move."""

    def test_good(self):
        entries, errors = notes.parse(GOOD)
        self.assertEqual(errors, [])
        self.assertEqual([e["auto_apply"] for e in entries], [False, True])
        self.assertEqual(entries[0]["action"], "move the inventory into the repo")

    def test_missing_line(self):
        _, errors = notes.parse(H + "## 2026-12-04 — One\n\ntext\n")
        self.assertTrue(any("no 'Auto-apply:' line" in e for e in errors))

    def test_twice(self):
        _, errors = notes.parse(H + "## 2026-12-04 — One\n\nAuto-apply: yes\nAuto-apply: yes\n")
        self.assertTrue(any("more than one" in e for e in errors))

    def test_bad_values(self):
        for v in ("Yes", "no", "no - hyphen", "no —", "maybe"):
            _, errors = notes.parse(H + f"## 2026-12-04 — One\n\nAuto-apply: {v}\n")
            self.assertTrue(errors, v)

    def test_a_line_in_the_introduction_fails(self):
        _, errors = notes.parse("# U\n\nAuto-apply: yes\n\n---\n\n## 2026-12-04 — One\n\nAuto-apply: yes\n")
        self.assertTrue(any("introduction" in e for e in errors))

    def test_duplicate_heading(self):
        _, errors = notes.parse(H + ONE + "\n" + ONE)
        self.assertTrue(any("appears twice" in e for e in errors))


class Fragments(unittest.TestCase):
    def test_good_and_newest_first(self):
        n = frag({"2026-12-04-one.md": ONE, "2026-12-05-two.md": TWO_NO})
        self.assertEqual(n.errors, [])
        self.assertEqual([e["heading"] for e in n.entries], ["2026-12-05 — Two", "2026-12-04 — One"])
        self.assertEqual(n.entries[0]["action"], "do the thing")

    def test_numbered_names_keep_their_order(self):
        n = frag({"2026-12-04-01-a.md": "## 2026-12-04 — Older\n\nAuto-apply: yes\n",
                  "2026-12-04-02-z.md": "## 2026-12-04 — Newer\n\nAuto-apply: yes\n"})
        self.assertEqual([e["heading"] for e in n.entries], ["2026-12-04 — Newer", "2026-12-04 — Older"])

    def test_the_old_parser_and_the_new_agree(self):
        old, _ = notes.parse(H + TWO_NO + "\n---\n\n" + ONE)
        new = frag({"2026-12-04-one.md": ONE, "2026-12-05-two.md": TWO_NO}).entries
        self.assertEqual(old, new)

    def test_fence_lines_are_ignored(self):
        n = frag({"2026-12-04-one.md": ONE + "\n```\nAuto-apply: no — not this\n## 2026-12-04 — not a heading\n```\n"})
        self.assertEqual(n.errors, [])

    def test_missing_and_bad_lines(self):
        for text in ("## 2026-12-04 — One\n\ntext\n",
                     "## 2026-12-04 — One\n\nAuto-apply: yes\nAuto-apply: yes\n",
                     "## 2026-12-04 — One\n\nAuto-apply: maybe\n"):
            self.assertTrue(frag({"2026-12-04-one.md": text}).errors, text)

    def test_bad_names(self):
        for name in ("2026-12-04.md", "2026-12-04-One.md", "one.md", "2026-12-04-one.txt", "2026-12-04-a b.md"):
            self.assertTrue(frag({name: ONE}).errors, name)

    def test_heading_date_must_match_the_name(self):
        self.assertTrue(any("file name's date" in e for e in frag({"2026-12-05-one.md": ONE}).errors))

    def test_text_before_the_heading(self):
        self.assertTrue(frag({"2026-12-04-one.md": "Intro\n\n" + ONE}).errors)
        self.assertTrue(frag({"2026-12-04-one.md": "Auto-apply: yes\n" + ONE}).errors)
        self.assertTrue(frag({"2026-12-04-one.md": ""}).errors)

    def test_two_headings_in_one_file(self):
        n = frag({"2026-12-04-one.md": ONE + "\n## 2026-12-04 — B\n\nAuto-apply: yes\n"})
        self.assertTrue(any("second" in e for e in n.errors))

    def test_a_heading_in_two_files(self):
        n = frag({"2026-12-04-a.md": ONE, "2026-12-04-b.md": ONE})
        self.assertTrue(any("appears twice" in e for e in n.errors))

    def test_not_a_regular_file(self):
        self.assertTrue(frag({"2026-12-04-one.md": None}).errors)

    def test_an_entry_left_in_the_index_fails(self):
        n = frag({"2026-12-04-one.md": ONE}, INDEX + "\n---\n\n" + TWO)
        self.assertTrue(any("upgrade note in UPGRADING.md" in e for e in n.errors))
        n = frag({"2026-12-04-one.md": ONE}, INDEX + "\n```\n" + TWO + "```\n")
        self.assertEqual(n.errors, [])


class Repo(unittest.TestCase):
    """A scratch git repository, in either layout."""

    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.work = self.d.name
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "t@example.invalid")
        self.git("config", "user.name", "t")

    def tearDown(self):
        self.d.cleanup()

    def git(self, *a):
        return subprocess.run(["git", *a], cwd=self.work, check=True, capture_output=True, text=True).stdout

    def write(self, rel, text):
        p = os.path.join(self.work, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)

    def old_layout(self, *entries):
        self.write("UPGRADING.md", H + "\n---\n\n".join(entries))

    def notes(self, **files):
        for name, text in files.items():
            self.write(f"upgrading.d/{name}.md", text)

    def migrate(self):
        """The move: UPGRADING.md becomes an introduction."""
        self.write("UPGRADING.md", INDEX)

    def commit(self, msg):
        self.git("add", "-A")
        self.git("commit", "-qm", msg)
        return self.git("rev-parse", "HEAD").strip()

    def run_script(self, *args, env=None):
        return subprocess.run([sys.executable, SCRIPT, *args], cwd=self.work, capture_output=True, text=True, env=env)

    def plan(self, applied, deployed):
        r = self.run_script("plan", "--git-dir", os.path.join(self.work, ".git"),
                            "--applied", applied, "--deployed", deployed, "--scaffold", self.work)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)


class LoadRev(Repo):
    @property
    def gd(self):
        return os.path.join(self.work, ".git")

    def test_either_layout_and_a_link(self):
        self.old_layout(TWO, ONE)
        a = self.commit("old")
        self.migrate()
        self.notes(**{"2026-12-04-one": ONE, "2026-12-05-two": TWO})
        os.symlink("/etc/passwd", os.path.join(self.work, "upgrading.d", "2026-12-06-link.md"))
        b = self.commit("new")
        self.assertEqual(notes.load_rev(a, self.gd).layout, "file")
        nb = notes.load_rev(b, self.gd)
        self.assertEqual(nb.layout, "fragments")
        self.assertEqual(notes.load_rev(a, self.gd).headings(), nb.headings())
        self.assertTrue(any("not a regular file" in e for e in nb.errors))
        self.assertTrue(any("not a regular file" in e for e in notes.load_dir(self.work).errors))

    def test_utf8_and_sizes(self):
        self.migrate()
        self.notes(**{"2026-12-04-one": "## 2026-12-04 — Één ✓\n\nAuto-apply: no — café — ünïcode\n",
                      "2026-12-05-two": TWO})
        n = notes.load_rev(self.commit("utf8"), self.gd)
        self.assertEqual(n.errors, [])
        self.assertEqual(n.entries[1]["action"], "café — ünïcode")


class New(Repo):
    def test_only_new_entries_across_the_move(self):
        self.old_layout(ONE)
        a = self.commit("old")
        self.migrate()
        self.notes(**{"2026-12-04-one": ONE, "2026-12-05-two": TWO})
        b = self.commit("new")
        r = self.run_script("new", a, b)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([e["heading"] for e in json.loads(r.stdout)], ["2026-12-05 — Two"])
        self.assertEqual(len(json.loads(self.run_script("new", "-", b).stdout)), 2)

    def test_an_unclassified_old_file_still_names_its_entries(self):
        self.old_layout("## 2026-12-04 — One\n\ntext without a line\n")
        a = self.commit("old")
        self.migrate()
        self.notes(**{"2026-12-04-one": ONE, "2026-12-05-two": TWO})
        b = self.commit("new")
        self.assertNotIn("2026-12-04", self.run_script("new", a, b).stdout)

    def test_invalid_new_notes_fail(self):
        self.migrate()
        self.notes(**{"2026-12-04-one": "## 2026-12-04 — One\n"})
        self.assertEqual(self.run_script("new", "-", self.commit("bad")).returncode, 1)


class Check(Repo):
    def test_check_and_show(self):
        self.migrate()
        self.notes(**{"2026-12-04-one": ONE, "2026-12-05-two": TWO})
        r = self.run_script("check")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("2 notes", r.stdout)
        self.assertEqual(self.run_script("show", "--since", "2026-12-05", self.work).stdout, TWO + "\n")
        self.assertEqual(self.run_script("show").stdout, TWO + "\n" + ONE + "\n")

    def test_check_without_the_directory_fails(self):
        self.migrate()
        self.assertEqual(self.run_script("check").returncode, 1)


class PrCheck(Repo):
    def setUp(self):
        super().setUp()
        self.migrate()
        self.notes(**{"2026-12-04-one": ONE})
        self.write("ansible/roles/x/tasks/main.yml", "---\n")
        self.commit("base")
        self.git("checkout", "-qb", "topic")

    def check(self, author="someone"):
        env = dict(os.environ, PR_AUTHOR=author, RENOVATE_AUTHORS="renovate[bot] fleet-bot[bot]")
        return self.run_script("pr-check", "main", env=env)

    def role_change(self):
        self.write("ansible/roles/x/tasks/main.yml", "---\n# changed\n")

    def test_role_change_without_a_note_fails(self):
        self.role_change()
        self.commit("role")
        r = self.check()
        self.assertEqual(r.returncode, 1)
        self.assertIn("upgrading.d/<YYYY-MM-DD>-<slug>.md", r.stderr)

    def test_role_change_with_a_new_note_passes(self):
        self.role_change()
        self.notes(**{"2026-12-05-two": TWO})
        self.commit("role")
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("2026-12-05 — Two", r.stdout)

    def test_an_entry_in_the_index_does_not_count_and_fails(self):
        self.role_change()
        self.write("UPGRADING.md", INDEX + "\n---\n\n" + TWO)
        self.commit("role")
        r = self.check()
        self.assertEqual(r.returncode, 1)
        self.assertIn("is an upgrade note in UPGRADING.md", r.stderr)

    def test_editing_an_existing_note_is_not_a_new_note(self):
        self.role_change()
        self.write("upgrading.d/2026-12-04-one.md", ONE + "\nMore words.\n")
        self.commit("role")
        self.assertEqual(self.check().returncode, 1)

    def test_a_changed_heading_fails(self):
        self.write("upgrading.d/2026-12-04-one.md", "## 2026-12-04 — One, renamed\n\nAuto-apply: yes\n")
        self.commit("rename")
        r = self.check()
        self.assertEqual(r.returncode, 1)
        self.assertIn("heading changed", r.stderr)

    def test_renovate_author_exempt_and_branch_name_is_not(self):
        self.role_change()
        self.git("checkout", "-qb", "renovate/digests")
        self.commit("pin")
        self.assertEqual(self.check("fleet-bot[bot]").returncode, 0)
        self.assertEqual(self.check("someone").returncode, 1)

    def test_docs_change_needs_no_note(self):
        self.write("docs/x.md", "x\n")
        self.write("ansible/roles/x/files/test_x.sh", "x\n")
        self.commit("docs")
        self.assertEqual(self.check().returncode, 0)

    def test_unclassified_note_fails(self):
        self.notes(**{"2026-12-05-two": "## 2026-12-05 — Two\n"})
        self.commit("notes")
        self.assertEqual(self.check().returncode, 1)


class PrCheckTrustFiles(Repo):
    """A TRUST_FILE needs a note, added access needs a person, and a note asks a person only for a real action."""

    HOST_APPLY = ("#!/bin/bash\nTRUST_FILES=(\n  ansible/roles/deploy-user/files/vps-release\n"
                  "  # a comment\n  'ansible/roles/docker/defaults/*'\n  ansible/group_vars/all.yml\n  scripts/upgrading-notes.py\n)\n")

    def setUp(self):
        super().setUp()
        self.migrate()
        self.notes(**{"2026-12-04-one": ONE})
        self.write("ansible/roles/host-apply/files/vps-host-apply", self.HOST_APPLY)
        self.write("ansible/roles/docker/defaults/main.yml", "a: 1\n")
        self.write("ansible/roles/x/tasks/main.yml", "---\n")
        self.commit("base")
        self.git("checkout", "-qb", "topic")

    def check(self):
        return self.run_script("pr-check", "main", env=dict(os.environ, PR_AUTHOR="someone"))

    CLASSIFIER = "ansible/roles/deploy-user/files/vps-change-class"
    INPUTS = {
        "backbarlib.py": "scripts/server/backbarlib.py",
        "presets.py": "scripts/server/presets.py",
        "server-files-manifest": "server-files/MANIFEST",
    }

    def installed_classifier(self):
        root = Path(HERE).resolve().parents[1]
        installed = Path(self.work) / "installed"
        installed.mkdir()
        for name, path in {"vps-change-class": self.CLASSIFIER, **self.INPUTS}.items():
            (installed / name).write_bytes((root / path).read_bytes())
        return installed

    def check_relative_paths(self, path):
        # A dormant branch may build a path without opening it on this run.
        # Keep local paths relative to HERE and require literal input names.
        tree = ast.parse(path.read_text(encoding="utf-8"))
        allowed = sys.stdlib_module_names | ({"yaml"} if path.name == "backbarlib.py" else set())
        roots, joins = [], []
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                if node.id in ("__file__", "HERE"):
                    roots.append(node.id)
            if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Name):
                if node.args[0].id == "HERE":
                    self.assertEqual(ast.unparse(node.func), "os.path.join")
                    self.assertEqual(len(node.args), 2)
                    joins.append(ast.literal_eval(node.args[1]))
            if isinstance(node, ast.Import):
                for item in node.names:
                    self.assertIn(item.name.split(".")[0], allowed)
            if isinstance(node, ast.ImportFrom):
                self.assertFalse(node.level)
                self.assertIn(node.module.split(".")[0], allowed)
        expected = ["__file__"] if path.name in ("vps-change-class", "backbarlib.py") else []
        if path.name == "vps-change-class":
            self.assertCountEqual(joins, self.INPUTS)
            expected += ["HERE"] * len(self.INPUTS)
        self.assertCountEqual(roots, expected)

    def test_classifier_has_only_listed_local_inputs(self):
        installed = self.installed_classifier()
        for name in ("vps-change-class", "backbarlib.py", "presets.py"):
            self.check_relative_paths(installed / name)

        # Run the installed classifier against a real pin and preset move.
        # The isolated child records its own imports and file opens.
        self.git("commit", "--allow-empty", "-qm", "old pin")
        old = self.git("rev-parse", "HEAD").strip()
        self.git("commit", "--allow-empty", "-qm", "new pin")
        new = self.git("rev-parse", "HEAD").strip()
        self.git("update-ref", "refs/backbar/machine/tags/v2026.12.16", new)

        def server(pin, tag):
            self.write("renovate.json5", json.dumps({"extends": [
                f"github>backbar-dev/machine//renovate/server.json5#{tag}"]}))
            self.git("add", "renovate.json5")
            self.git("update-index", "--add", "--cacheinfo", "160000,{},scaffold".format(pin))
            self.git("commit", "-qm", tag)
            return self.git("rev-parse", "HEAD").strip()

        base = server(old, "v2026.12.15")
        tip = server(new, "v2026.12.16")

        def image(digit):
            path = "apps/example/backbar-decisions.yaml"
            self.write(path, "image: registry.example/app:v1@sha256:" + digit * 64 + "\n")
            self.git("add", path)
            self.git("commit", "-qm", "image " + digit)
            return self.git("rev-parse", "HEAD").strip()

        first, second = image("a"), image("b")

        def record():
            probe = subprocess.run([sys.executable, "-IB", os.path.abspath(__file__),
                                    "--inputs", base, tip, first, second],
                                   cwd=installed, capture_output=True, text=True)
            self.assertEqual(probe.returncode, 0, probe.stdout + probe.stderr)
            pin, digest, record = probe.stdout.splitlines()
            self.assertEqual((pin, digest), ("platform-update", "routine"))
            paths, imports = json.loads(record)
            self.assertEqual(imports, ["yaml"])
            return set(paths)

        expected = {"vps-change-class", *self.INPUTS}
        self.assertEqual(record(), expected)
        # An open that uses no HERE reference must still show up, including
        # in either of the two modules that the classifier loads.
        (installed / "additional").touch()
        (installed / "bytes-name").touch()
        for name in ("vps-change-class", "backbarlib.py", "presets.py"):
            with self.subTest(name=name):
                path = installed / name
                original = path.read_bytes()
                probe = b'\nopen("additional").close()\nopen(b"bytes-name").close()\n'
                guard = b'if __name__ == "__main__":'
                if name == "vps-change-class":
                    path.write_bytes(original.replace(guard, probe + guard))
                else:
                    path.write_bytes(original + probe)
                try:
                    self.assertEqual(record(), expected | {"additional", "bytes-name"})
                finally:
                    path.write_bytes(original)

    def test_unlisted_paths_are_not_allowed_even_if_not_opened(self):
        path = self.installed_classifier() / "vps-change-class"
        original = path.read_text(encoding="utf-8")
        for expression in ('os.path.join(HERE, "extra.py")',
                           'os.path.join(os.path.dirname(os.path.realpath(__file__)), "extra.py")',
                           'HERE + "/extra.py"', 'f"{HERE}/extra.py"', 'Path(HERE) / "extra.py"',
                           'os.path.join(HERE, "lib", "extra.py")'):
            with self.subTest(expression=expression):
                path.write_text(original + f"\nfrom pathlib import Path\nX = {expression}\n", encoding="utf-8")
                with self.assertRaises(AssertionError):
                    self.check_relative_paths(path)

    def test_preset_tag_must_peel_to_the_new_descendant_in_the_machine_mirror(self):
        classifier = runpy.run_path(str(self.installed_classifier() / "vps-change-class"))
        mirror = classifier["Repo"](os.path.join(self.work, ".git"))
        self.git("commit", "--allow-empty", "-qm", "base")
        a = self.git("rev-parse", "HEAD").strip()
        self.git("commit", "--allow-empty", "-qm", "first branch")
        b = self.git("rev-parse", "HEAD").strip()
        self.git("checkout", "-q", "--detach", a)
        self.git("commit", "--allow-empty", "-qm", "second branch")
        c = self.git("rev-parse", "HEAD").strip()
        self.git("tag", "-a", "inner", "-m", "inner", b)
        self.git("tag", "-a", "outer", "-m", "outer", "inner")
        for day, ref in ((15, b), (16, c), (17, "outer"), (18, b + "^{tree}")):
            self.git("update-ref", f"refs/backbar/machine/tags/v2026.12.{day}", ref)
        self.git("update-ref", "refs/tags/v2026.12.19", b)
        self.git("update-ref", "refs/backbar/machine-old/tags/v2026.12.20", b)

        for day, old, new, want in ((15, a, b, True), (16, a, c, True), (16, b, c, False),
                                    (17, a, b, True), (18, a, b, False), (19, a, b, False),
                                    (20, a, b, False), (15, b, a, False), (16, a, b, False)):
            with self.subTest(day=day, old=old, new=new):
                self.assertEqual(classifier["preset_matches"](mirror, f"v2026.12.{day}", old, new), want)
        self.assertFalse(classifier["preset_matches"](mirror, "../../heads/main", a, b))

    def test_each_installed_classifier_file_requires_a_note(self):
        # Exercise the actual boundary list. Change only one policy file at a time.
        with open(os.path.join(HERE, "../..", notes.HOST_APPLY), encoding="utf-8") as f:
            self.write(notes.HOST_APPLY, f.read())
        base = self.commit("installed rules")
        for path in (self.CLASSIFIER, *self.INPUTS.values(), "scripts/server/machine-release.py",
                     "scripts/server/inventory-widening.py", "scripts/host/access-widening.py"):
            with self.subTest(path=path):
                self.write(path, "# new policy\n")
                head = self.commit("silent update")
                r = self.run_script("pr-check", base, head, env=dict(os.environ, PR_AUTHOR="someone"))
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn(path, r.stderr)
                self.git("checkout", "-q", "--detach", base)

    def test_a_trust_file_may_promise_an_unattended_apply(self):
        self.write("ansible/roles/docker/defaults/main.yml", "a: 2\n")
        self.notes(**{"2026-12-05-two": TWO})
        self.commit("change")
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_trust_file_outside_ansible_needs_a_note(self):
        self.write("scripts/upgrading-notes.py", "# changed\n")
        self.commit("script")
        r = self.check()
        self.assertEqual(r.returncode, 1)
        self.assertIn("scripts/upgrading-notes.py", r.stderr)
        self.notes(**{"2026-12-05-two": TWO})
        self.commit("note")
        self.assertEqual(self.check().returncode, 0)

    def test_a_pull_request_cannot_shorten_the_list_for_itself(self):
        self.write("ansible/roles/host-apply/files/vps-host-apply", "#!/bin/bash\nTRUST_FILES=(\n  a/b\n)\n")
        base = self.commit("shorter list")
        self.assertEqual(notes.on_boundary_list("scripts/upgrading-notes.py", ["a/b"]), False)
        self.write("scripts/upgrading-notes.py", "# changed\n")
        self.commit("script")
        r = self.check()
        self.assertEqual(r.returncode, 1)
        self.assertIn("scripts/upgrading-notes.py", r.stderr)
        self.assertNotIn("scripts/upgrading-notes.py", self.run_script("pr-check", base).stderr)

    ACCESS = "---\n- name: Let deploy use Docker\n  ansible.builtin.user:\n    name: deploy\n    groups: docker\n"

    def test_added_access_needs_a_person(self):
        self.write("ansible/roles/x/tasks/main.yml", self.ACCESS)
        self.notes(**{"2026-12-05-two": TWO})
        self.commit("grant")
        r = self.check()
        self.assertEqual(r.returncode, 1)
        self.assertIn("Let deploy use Docker", r.stderr)
        self.notes(**{"2026-12-06-three": "## 2026-12-06 — Three\n\nAuto-apply: no — approve Docker for deploy\n"})
        self.commit("ask")
        self.assertEqual(self.check().returncode, 0)

    def test_a_change_that_cannot_be_judged_needs_a_person(self):
        self.write("ansible/roles/x/tasks/main.yml", "a: [\n")
        self.notes(**{"2026-12-05-two": TWO})
        self.commit("broken")
        r = self.check()
        self.assertEqual(r.returncode, 1)
        self.assertIn("could not be read", r.stderr)

    def test_a_note_that_only_asks_for_a_review_is_refused(self):
        self.write("ansible/roles/x/tasks/main.yml", "---\n# changed\n")
        self.notes(**{"2026-12-05-two": TWO.replace(
            "yes", "no — Review the change to `backbarlib.py`, then run `sudo vps-host-apply --notes-done`.")})
        self.commit("idle")
        r = self.check()
        self.assertEqual(r.returncode, 1)
        self.assertIn("only a person can do", r.stderr)

    def test_which_actions_are_only_a_review(self):
        # The real notes: each of the first set asked for nothing else, and
        # each of the second gave a person something to do.
        idle = ("2026-12-15-auto-deploy-skips", "2026-12-16-backbar-copies-settings", "2026-12-18-a-local-port",
                "2026-12-18-numbered-releases", "2026-12-19-copy-private", "2026-12-19-retry-pinned",
                "2026-12-20-retained-ansible", "2026-12-21-restore-before", "2026-12-22-keep-application")
        real = ("2026-12-19-check-app-and-copy", "2026-12-20-use-the-servers-mail", "2026-12-21-apps-check-webhook",
                "2026-12-21-empty-host-variables", "2026-12-08-docker-numbers", "2026-12-06-17-pam-faillock")
        folder = Path(HERE).resolve().parents[1] / "upgrading.d"
        for wanted, names in ((True, idle), (False, real)):
            for name in names:
                with self.subTest(name=name):
                    (path,) = folder.glob(name + "*")
                    action = notes.from_fragments({path.name: path.read_text(encoding="utf-8")}, None).entries[0]["action"]
                    self.assertEqual(notes.idle_action(action), wanted, action)

    def test_a_real_step_beside_a_review_is_kept(self):
        for action in ("rotate the key before running `sudo vps-host-apply --notes-done`",
                       "Review the change and rotate the key. Then run `sudo vps-host-apply --notes-done`.",
                       "check the mail relay role still answers", "check the update password",
                       "it must be restarted from the provider's console", "the owner chooses the relay",
                       "this server needs a new key", "this changes the plan you pay for",
                       "review the change, which changes your bill", "after it deploys rotate the key",
                       "run `sudo vps-host-apply --notes-done` and add the new variable"):
            with self.subTest(action=action):
                self.assertFalse(notes.idle_action(action))

    def test_an_old_note_that_only_asks_for_a_review_still_stands(self):
        self.git("checkout", "-q", "main")
        self.notes(**{"2026-12-05-two": TWO.replace("yes", "no — run `sudo vps-host-apply --notes-done`")})
        self.commit("old note")
        self.git("checkout", "-qB", "topic")
        self.write("docs/x.md", "words\n")
        self.commit("docs")
        self.assertEqual(self.check().returncode, 0)

    def test_yes_without_a_trust_file_passes(self):
        self.write("ansible/roles/x/tasks/main.yml", "---\n# changed\n")
        self.notes(**{"2026-12-05-two": TWO})
        self.commit("change")
        self.assertEqual(self.check().returncode, 0)

    def test_a_list_that_does_not_parse_fails_loudly(self):
        for body in ("#!/bin/bash\nTRUST_FILES=a,b\n", "#!/bin/bash\nTRUST_FILES=(\n)\n"):
            self.write("ansible/roles/host-apply/files/vps-host-apply", body)
            self.write("docs/x.md", body)
            self.commit("break the list")
            r = self.check()
            self.assertEqual(r.returncode, 1, body)
            self.assertIn("TRUST_FILES", r.stderr)

    def test_an_absent_list_is_not_an_error(self):
        self.git("rm", "-q", "ansible/roles/host-apply/files/vps-host-apply")
        self.notes(**{"2026-12-05-two": TWO})
        self.commit("no list")
        self.assertEqual(self.check().returncode, 0)


class PrCheckAcrossTheMove(Repo):
    def setUp(self):
        super().setUp()
        self.old_layout(TWO, ONE)
        self.write("ansible/roles/x/tasks/main.yml", "---\n")
        self.commit("base")
        self.git("checkout", "-qb", "topic")
        self.migrate()

    def test_the_move_itself_passes(self):
        self.notes(**{"2026-12-04-one": ONE, "2026-12-05-two": TWO})
        self.commit("move")
        r = self.run_script("pr-check", "main")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_heading_lost_in_the_move_fails(self):
        self.notes(**{"2026-12-05-two": TWO})
        self.commit("move")
        self.assertEqual(self.run_script("pr-check", "main").returncode, 1)


class Plan(Repo):
    """plan: what vps-host-apply asks before an unattended apply."""

    def setUp(self):
        super().setUp()
        self.migrate()
        self.notes(**{"2026-12-04-one": ONE})
        self.write("ansible/roles/x/tasks/main.yml", "---\n")
        self.write("ansible/host-apply-needs-person.tsv", "# c\nansible/roles/ssh-hardening/*\tSSH settings\n")
        self.base = self.commit("base")

    def test_a_classified_yes_change_may_apply(self):
        self.write("ansible/roles/x/tasks/main.yml", "---\n# c\n")
        self.notes(**{"2026-12-05-two": TWO})
        self.assertEqual(self.plan(self.base, self.commit("two")),
                         {"reasons": [], "actions": [], "gated": [], "gated_roles": []})

    def test_a_no_note_needs_a_person_and_names_the_action(self):
        self.notes(**{"2026-12-05-two": TWO_NO})
        out = self.plan(self.base, self.commit("two"))
        self.assertEqual(out["reasons"], ["UPGRADING.md asks a person to act before the play"])
        self.assertEqual(out["actions"], ["2026-12-05 — Two: do the thing"])

    def test_actions_are_newest_first(self):
        self.notes(**{"2026-12-05-01-a": "## 2026-12-05 — A\n\nAuto-apply: no — first\n",
                      "2026-12-05-02-b": "## 2026-12-05 — B\n\nAuto-apply: no — second\n"})
        out = self.plan(self.base, self.commit("two"))
        self.assertEqual(out["actions"], ["2026-12-05 — B: second", "2026-12-05 — A: first"])

    def test_a_host_change_without_a_note_needs_a_person(self):
        self.write("ansible/roles/x/tasks/main.yml", "---\n# c\n")
        d = self.commit("silent")
        self.assertTrue(any("no new upgrade note" in r for r in self.plan(self.base, d)["reasons"]))

    def test_a_listed_path_needs_a_person_whatever_the_note(self):
        self.write("ansible/roles/ssh-hardening/tasks/main.yml", "---\n")
        self.notes(**{"2026-12-05-two": TWO})
        d = self.commit("ssh")
        out = self.plan(self.base, d)
        self.assertTrue(any("SSH settings" in r for r in out["reasons"]))
        # The reason is gated only, and names the role a check run is asked about.
        self.assertEqual(out["gated"], out["reasons"])
        self.assertEqual(out["gated_roles"], ["ssh-hardening"])

    def test_a_gated_file_outside_a_role_asks_about_every_role(self):
        self.write("ansible/host-apply-needs-person.tsv", "# c\nansible/group_vars/all.yml\tplay-wide settings\n")
        self.base = self.commit("list")
        self.write("ansible/group_vars/all.yml", "---\nx: 1\n")
        self.notes(**{"2026-12-05-two": TWO})
        d = self.commit("vars")
        self.assertEqual(self.plan(self.base, d)["gated_roles"], ["ALL"])

    def test_a_no_note_beside_a_gated_file_is_not_gated_only(self):
        self.write("ansible/roles/ssh-hardening/tasks/main.yml", "---\n")
        self.notes(**{"2026-12-05-two": TWO_NO})
        d = self.commit("both")
        out = self.plan(self.base, d)
        self.assertEqual(len(out["gated"]), 1)
        self.assertGreater(len(out["reasons"]), len(out["gated"]))

    def test_a_rollback_needs_a_person(self):
        self.write("docs.md", "x\n")
        d = self.commit("later")
        self.assertTrue(any("does not descend" in r for r in self.plan(d, self.base)["reasons"]))

    def test_an_unclassified_deployed_note_needs_a_person(self):
        self.notes(**{"2026-12-05-two": "## 2026-12-05 — Two\n"})
        d = self.commit("bad")
        self.assertTrue(any("does not classify" in r for r in self.plan(self.base, d)["reasons"]))

    def test_an_entry_left_in_the_deployed_index_needs_a_person(self):
        self.write("UPGRADING.md", INDEX + "\n---\n\n" + TWO)
        d = self.commit("bad")
        self.assertTrue(any("does not classify" in r for r in self.plan(self.base, d)["reasons"]))


class PlanAcrossTheMove(Repo):
    """A server that last applied a scaffold in the old layout and has
    deployed one in the new: the notes it applied are known by heading."""

    def setUp(self):
        super().setUp()
        self.write("ansible/roles/x/tasks/main.yml", "---\n")
        self.write("ansible/host-apply-needs-person.tsv", "# c\n")

    def test_notes_already_applied_are_not_asked_again(self):
        three = "## 2026-12-06 — Three\n\nAuto-apply: no — rotate the key\n"
        self.old_layout(TWO_NO, ONE)
        a = self.commit("old, two applied")
        self.migrate()
        self.notes(**{"2026-12-04-one": ONE, "2026-12-05-two": TWO_NO, "2026-12-06-three": three})
        self.write("ansible/roles/x/tasks/main.yml", "---\n# c\n")
        out = self.plan(a, self.commit("moved, three new"))
        self.assertEqual(out["actions"], ["2026-12-06 — Three: rotate the key"])

    def test_a_scaffold_without_any_notes_cannot_be_compared(self):
        self.write("README.md", "x\n")
        a = self.commit("no notes")
        self.migrate()
        self.notes(**{"2026-12-04-one": ONE})
        d = self.commit("notes")
        self.assertTrue(any("could not be read" in r for r in self.plan(a, d)["reasons"]))


def record_inputs(base, tip, first, second):
    """Run in a child so the audit hook cannot affect other tests."""
    import sysconfig

    stdlib = Path(sysconfig.get_path("stdlib")).resolve()
    yaml = Path(importlib.util.find_spec("yaml").origin).parent.resolve()
    opened, imported = set(), set()

    def observe(event, args):
        if event == "open" and isinstance(args[0], (str, bytes)):
            opened.add(os.fsdecode(args[0]))
        elif event == "import":
            imported.add(args[0].split(".")[0])

    sys.addaudithook(observe)
    git = str(Path.cwd().parent / ".git")
    for old, new in ((base, tip), (first, second)):
        sys.argv = ["vps-change-class", "--git-dir", git, "--scaffold-git-dir", git,
                    "--base", old, "--tip", new]
        try:
            runpy.run_path("vps-change-class", run_name="__main__")
        except SystemExit as e:
            if e.code:
                raise
    paths = set()
    for filename in opened:
        path = Path(filename).resolve()
        if path.parent.name == "__pycache__":
            path = Path(importlib.util.source_from_cache(str(path)))
        if path == Path(os.devnull) or path.is_relative_to(yaml):
            continue
        if path.is_relative_to(stdlib) and "site-packages" not in path.parts:
            continue
        paths.add(os.path.relpath(path))
    print(json.dumps([sorted(paths), sorted(imported - sys.stdlib_module_names)]))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--inputs"]:
        record_inputs(*sys.argv[2:])
    else:
        unittest.main()
