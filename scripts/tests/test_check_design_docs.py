#!/usr/bin/env python3
"""Tests for scripts/check-design-docs.py (run: python3 scripts/tests/test_check_design_docs.py)."""

import importlib.util
import os
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("designdocs", os.path.join(HERE, "..", "check-design-docs.py"))
designdocs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(designdocs)


def tree(files):
    root = tempfile.mkdtemp()
    for rel, text in files.items():
        full = os.path.join(root, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as f:
            f.write(text)
    return root


class CheckDesignDocs(unittest.TestCase):
    def test_valid_pages_pass(self):
        root = tree(
            {
                "design-docs/a.md": "---\ntitle: 'Caddy: kept'\nweight: 1\n---\nBody: with a colon.\n",
                "design-docs/sub/b.md": "No front matter here.\n",
                "docs/outside.md": "---\ntitle: bad: yaml\n---\n",
            }
        )
        self.assertEqual(designdocs.check(root), [])

    def test_unquoted_colon_names_file_and_line(self):
        root = tree(
            {
                "design-docs/decisions/x.md": "---\ntitle: Keeping Caddy and the bridge: nginx declined\nweight: 10\n---\nBody\n",
            }
        )
        bad = designdocs.check(root)
        self.assertEqual(len(bad), 1)
        self.assertTrue(bad[0].startswith("design-docs/decisions/x.md:2:"), bad[0])
        self.assertIn("not valid YAML", bad[0])

    def test_error_on_a_later_line_reports_that_line(self):
        root = tree({"design-docs/y.md": "---\ntitle: Fine\nsummary: A thing: and another\n---\n"})
        self.assertTrue(designdocs.check(root)[0].startswith("design-docs/y.md:3:"))

    def test_front_matter_must_be_a_mapping(self):
        root = tree({"design-docs/z.md": "---\n- one\n- two\n---\n"})
        self.assertIn("mapping", designdocs.check(root)[0])

    def test_main_exit_codes(self):
        good = tree({"design-docs/a.md": "---\ntitle: ok\n---\n"})
        bad = tree({"design-docs/a.md": "---\ntitle: a: b\n---\n"})
        self.assertEqual(designdocs.main(["x", good]), 0)
        self.assertEqual(designdocs.main(["x", bad]), 1)


def record(date="2026-12-08", status="accepted", supersedes="[]", by="''", body=None):
    body = body if body is not None else "## The decision\n\nX.\n\n## Alternatives considered\n\nY.\n\n## The reason\n\nZ.\n"
    return f"---\ntitle: T\ndate: {date}\nstatus: {status}\nsupersedes: {supersedes}\nsuperseded_by: {by}\n---\n{body}"


class DecisionRecords(unittest.TestCase):
    def check(self, files):
        return designdocs.check(tree({f"design-docs/decisions/{k}.md": v for k, v in files.items()}))

    def test_a_chain_of_records_passes(self):
        files = {
            "old": record("2026-12-01", "superseded", by="new"),
            "new": record("2026-12-08", supersedes="[old]"),
            "_index": "---\ntitle: Decisions\n---\nNo status needed here.\n",
        }
        self.assertEqual(self.check(files), [])

    def test_superseded_without_a_successor_fails(self):
        out = self.check({"old": record(status="superseded")})
        self.assertTrue(any("must name its successor" in m for m in out), out)

    def test_successor_that_does_not_exist_fails(self):
        out = self.check({"old": record(status="superseded", by="missing")})
        self.assertTrue(any("missing, which is not a record" in m for m in out), out)

    def test_link_must_be_matched_at_both_ends(self):
        out = self.check({"old": record("2026-12-01", "superseded", by="new"), "new": record()})
        self.assertTrue(any("does not list old in supersedes" in m for m in out), out)
        out = self.check({"old": record("2026-12-01"), "new": record(supersedes="[old]")})
        self.assertTrue(any("does not name new in superseded_by" in m for m in out), out)

    def test_accepted_record_cannot_have_a_successor(self):
        out = self.check({"old": record(by="new"), "new": record(supersedes="[old]")})
        self.assertTrue(any("cannot have a successor" in m for m in out), out)

    def test_status_date_and_headings_are_required(self):
        self.assertTrue(any("status must be" in m for m in self.check({"a": record(status="decided")})))
        self.assertTrue(any("YYYY-MM-DD" in m for m in self.check({"a": record(date="8 December")})))
        out = self.check({"a": record(body="## The decision\n\nOnly this.\n")})
        self.assertEqual(len(out), 2, out)

    def test_successor_cannot_be_older(self):
        out = self.check({"old": record("2026-12-08", "superseded", by="new"), "new": record("2026-12-01", supersedes="[old]")})
        self.assertTrue(any("dated before" in m for m in out), out)

    def test_pages_outside_decisions_need_none_of_it(self):
        self.assertEqual(designdocs.check(tree({"design-docs/a.md": "---\ntitle: ok\n---\n"})), [])


if __name__ == "__main__":
    unittest.main()
