#!/usr/bin/env python3
"""Tests for scripts/moved-tag-review.py, with a fake GitHub API.

    python3 scripts/tests/test_moved_tag_review.py
"""
import importlib.util
import pathlib
import sys
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("mtr", ROOT / "scripts/moved-tag-review.py")
mtr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mtr)

OLD, NEW, OTHER = "a" * 40, "b" * 40, "c" * 40


def patch(old, new, version="v7", old_version=None):
    return (f"@@ -1,3 +1,3 @@\n"
            f"-      - uses: actions/checkout@{old} # {old_version or version}\n"
            f"+      - uses: actions/checkout@{new} # {version}\n")


def fake(table):
    return lambda path: table.get(path.split("?")[0] if "releases" not in path else path)


def good_api():
    return fake({
        "repos/actions/checkout": {"default_branch": "main"},
        f"repos/actions/checkout/compare/{OLD}...{NEW}": {"status": "ahead", "ahead_by": 4, "behind_by": 0},
        f"repos/actions/checkout/compare/main...{NEW}": {"status": "behind"},
        "repos/actions/checkout/git/ref/tags/v7": {"object": {"type": "commit", "sha": NEW}},
        "repos/actions/checkout/git/ref/tags/v7.1.0": {"object": {"type": "tag", "sha": "t" * 40}},
        f"repos/actions/checkout/git/tags/{'t' * 40}": {"object": {"sha": NEW}},
        "repos/actions/checkout/releases?per_page=30": [
            {"tag_name": "v7.1.0", "body": f"Fixes things. Commit {NEW[:7]}."},
            {"tag_name": "v6.0.0", "body": "old"},
        ],
    })


class Parse(unittest.TestCase):
    def test_moved_tag_found(self):
        self.assertEqual(mtr.moved_tags([{"patch": patch(OLD, NEW)}]), [("actions/checkout", "v7", OLD, NEW)])

    def test_version_bump_is_not_a_moved_tag(self):
        self.assertEqual(mtr.moved_tags([{"patch": patch(OLD, NEW, "v7.1.0", "v7.0.1")}]), [])

    def test_unchanged_and_reusable_workflow_lines(self):
        p = (f"-    uses: backbar-dev/machine/.github/workflows/server-ci.yml@{OLD} # main\n"
             f"+    uses: backbar-dev/machine/.github/workflows/server-ci.yml@{NEW} # main\n")
        self.assertEqual(mtr.moved_tags([{"patch": p}]),
                         [("backbar-dev/machine", "main", OLD, NEW)])
        self.assertEqual(mtr.moved_tags([{"patch": f" uses: a/b@{OLD} # v1\n"}]), [])

    def test_same_move_in_two_files_is_listed_once(self):
        self.assertEqual(len(mtr.moved_tags([{"patch": patch(OLD, NEW)}, {"patch": patch(OLD, NEW)}])), 1)


class Facts(unittest.TestCase):
    def test_a_clean_move(self):
        f = mtr.facts("actions/checkout", "v7", OLD, NEW, good_api())
        self.assertTrue(f["on_default"])
        self.assertEqual(f["compare_status"], "ahead")
        self.assertEqual(f["tag_now"], NEW)
        self.assertEqual(f["releases_pointing"], ["v7.1.0"])
        self.assertEqual(f["releases_mentioning"], ["v7.1.0"])
        text = mtr.render([f])
        self.assertIn("we escalate it (level 4), don't automate it", text)
        self.assertNotIn("Look closely", text)
        self.assertIn(mtr.MARKER, text)

    def test_a_commit_off_the_default_branch(self):
        api = good_api()
        def get(path):
            if path == f"repos/actions/checkout/compare/main...{OTHER}":
                return {"status": "diverged"}
            if path == f"repos/actions/checkout/compare/{OLD}...{OTHER}":
                return {"status": "diverged", "ahead_by": 1, "behind_by": 3}
            return api(path)
        f = mtr.facts("actions/checkout", "v7", OLD, OTHER, get)
        self.assertFalse(f["on_default"])
        self.assertEqual(f["releases_pointing"], [])
        self.assertEqual(f["releases_mentioning"], [])
        text = mtr.render([f])
        self.assertIn("**Look closely:**", text)
        self.assertIn("not in the default branch's history", text)
        self.assertIn("not a descendant of the old one (diverged)", text)
        self.assertIn("no release points at the new commit or mentions it", text)

    def test_api_unavailable(self):
        f = mtr.facts("actions/checkout", "v7", OLD, NEW, lambda path: None)
        self.assertIsNone(f["on_default"])
        self.assertIn("unknown", mtr.render([f]))


class Overdue(unittest.TestCase):
    def test_seven_days(self):
        now = time.time()
        stamp = lambda days: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - days * 86400))
        prs = [{"number": 1, "createdAt": stamp(8), "title": "x"},
               {"number": 2, "createdAt": stamp(6.9), "title": "y"}]
        late = mtr.overdue(prs, 7, now)
        self.assertEqual([n for n, *_ in late], [1])
        self.assertEqual(late[0][1], 8)


if __name__ == "__main__":
    unittest.main(verbosity=2)
