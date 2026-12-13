#!/usr/bin/env python3
"""Tests for check-estate-terms.py, with made-up terms passed through the
environment. Run: python3 scripts/tests/test_check_estate_terms.py"""

import os
import subprocess
import sys
import tempfile
import unittest

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "check-estate-terms.py")
TERMS = "# made-up terms only\nzorbo\nquix-app\nzorbo.example.net\nfennel works\n"


def diff(path, *lines, start=1):
    body = "".join(f"+{l}\n" for l in lines)
    return f"--- a/{path}\n+++ b/{path}\n@@ -0,0 +{start},{len(lines)} @@\n{body}"


def run(d, env_terms=TERMS, extra=(), env=None):
    e = {k: v for k, v in os.environ.items() if not k.startswith("ESTATE_TERMS")}
    if env_terms is not None:
        e["ESTATE_TERMS"] = env_terms
    e.update(env or {})
    p = subprocess.run([sys.executable, SCRIPT, "--diff", "-", *extra], input=d, capture_output=True, text=True, env=e)
    return p.returncode, p.stdout + p.stderr


class EstateTerms(unittest.TestCase):
    def refused(self, d):
        code, out = run(d)
        self.assertEqual(code, 1, out)
        for secret in ("zorbo", "quix", "fennel"):
            self.assertNotIn(secret, out.lower(), "the output names a term")
        return out

    def passed(self, d):
        code, out = run(d)
        self.assertEqual(code, 0, out)

    def test_each_form_of_a_term_is_refused(self):
        for line in ["at Zorbo", "ZORBO", "zorbo.example.net", "zorbo-fellows:", "zorbo_admin",
                     "ZorboFellows", "the quix-app", "quix_app", "quix app", "Fennel-Works", "x@zorbo.org"]:
            with self.subTest(line=line):
                out = self.refused(diff("docs/x.md", "ok", line, start=40))
                self.assertIn("docs/x.md:41: names a private term", out)

    def test_a_term_inside_a_longer_word_passes(self):
        for line in ["zorbonic", "unzorbo", "quix", "the app", "fennel", "works"]:
            with self.subTest(line=line):
                self.passed(diff("docs/x.md", line))

    def test_the_marker_allows_a_line(self):
        self.passed(diff("docs/x.md", "zorbo <!-- estate-ok: quoted on purpose -->"))

    def test_a_path_that_names_a_term_is_refused_and_not_printed(self):
        out = self.refused(diff("apps/zorbo/README.md", "harmless"))
        self.assertIn("path names a private term", out)
        out = self.refused(diff("apps/zorbo/README.md", "zorbo"))
        self.assertIn("a file whose path names a private term:1: names a private term", out)

    def test_removed_and_context_lines_are_not_read(self):
        d = "--- a/x.md\n+++ b/x.md\n@@ -1,2 +1,2 @@\n-zorbo\n zorbo context\n+clean\n"
        self.passed(d)

    def test_without_a_list_the_check_says_so_and_passes(self):
        code, out = run(diff("x.md", "zorbo"), env_terms=None)
        self.assertEqual(code, 0)
        self.assertIn("did not run", out)
        code, out = run(diff("x.md", "zorbo"), env_terms=None, extra=["--require"])
        self.assertEqual(code, 1)
        code, out = run(diff("x.md", "zorbo"), env_terms="\n# only a comment\n")
        self.assertIn("did not run", out)

    def test_a_file_list_works_like_the_secret(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write(TERMS)
        try:
            code, out = run(diff("x.md", "zorbo"), env_terms=None, env={"ESTATE_TERMS_FILE": f.name})
            self.assertEqual(code, 1, out)
            code, out = run(diff("x.md", "clean"), env_terms=None, env={"ESTATE_TERMS_FILE": f.name})
            self.assertEqual(code, 0, out)
        finally:
            os.unlink(f.name)

    def test_a_term_with_regex_characters_is_literal(self):
        code, out = run(diff("x.md", "zorboXexampleXnet"), env_terms="zorbo.example.net\n")
        self.assertEqual(code, 0, out)


if __name__ == "__main__":
    unittest.main()
