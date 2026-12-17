#!/usr/bin/env python3
"""Tests for scripts/check-retired-terms.py (run: python3 scripts/tests/test_check_retired_terms.py)."""

import importlib.util
import os
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("retired", os.path.join(HERE, "..", "check-retired-terms.py"))
retired = importlib.util.module_from_spec(spec)
spec.loader.exec_module(retired)
DATA = retired.load(os.path.join(HERE, "..", "retired-terms.json"))


def diff(path, *added, context=()):
    lines = [f"--- a/{path}", f"+++ b/{path}", f"@@ -1,{len(context)} +1,{len(context) + len(added)} @@"]
    lines += [" " + c for c in context] + ["+" + a for a in added]
    return "\n".join(lines) + "\n"


def bad(text, path="design-docs/x.md"):
    return retired.problems(diff(path, text), DATA)


class NegativeTests(unittest.TestCase):
    def test_each_term_fails_in_plain_prose(self):
        for text in [
            "A workspace holds its own records.",
            "Each tenant sees only its own rows.",
            "The bay lead appoints members.",
            "The domain group admits staff.",
            "An emergency brake lapses after a day.",
            "An administrator uses a self-grant.",
        ]:
            self.assertEqual(len(bad(text)), 1, text)

    def test_case_variants_fail(self):
        for text in ["WORKSPACE", "Workspace", "wOrKsPaCe", "Tenant", "TENANT", "Domain Group", "DOMAIN GROUP", "Emergency Brake", "Self-Grant"]:
            self.assertEqual(len(bad(text)), 1, text)

    def test_plurals_fail(self):
        for text in ["Two workspaces", "all tenants", "three bays", "domain groups", "emergency brakes", "self-grants"]:
            self.assertEqual(len(bad(text)), 1, text)

    def test_identifiers_fail(self):
        for text in [
            "type WorkspaceID string",
            "tenant_id TEXT NOT NULL",
            "tenantID := claims.Tenant",
            "workspaceId: string",
            "WORKSPACE_ID=1",
            "Remote-Tenant",
            "/v1/demo/workspaces/{id}",
            "func (s *Store) ListTenants()",
            "DomainGroup{}",
            "domain_group",
            "domain-groups",
            "EmergencyBrake",
            "emergency_brake_enabled",
            "SelfGrantUntil",
            "self_grant",
            "BayLead",
            "bay_id",
        ]:
            self.assertEqual(len(bad(text)), 1, text)

    def test_spacing_variants_of_a_phrase_fail(self):
        for text in ["self grant", "self  grant", "domain\tgroup", "emergency-brake"]:
            self.assertEqual(len(bad(text)), 1, repr(text))

    def test_the_message_names_the_file_line_and_replacement(self):
        out = retired.problems(diff("a/b.md", "fine", context=("one", "two")), DATA)
        self.assertEqual(out, [])
        out = retired.problems(diff("a/b.md", "a workspace here", context=("one", "two")), DATA)
        self.assertTrue(out[0].startswith("a/b.md:3:"), out)
        self.assertIn('write "a separate copy of the app"', out[0])


class PlanNumberTests(unittest.TestCase):
    TABLE = "spec/backbar-yaml/v1/coverage.tsv"

    def test_a_question_or_step_number_fails_in_the_coverage_table(self):
        for text in ["CV-001\tnote (owner, 15 Dec, question 3)", "awaits Interlock's step 6",
                     "Question 12 asks it", "STEP 2 of the plan"]:
            self.assertEqual(len(bad(text, self.TABLE)), 1, text)

    def test_other_words_and_other_files_pass(self):
        self.assertEqual(bad("awaits the owner (CV-072); not yet implemented in Interlock", self.TABLE), [])
        self.assertEqual(bad("a question about steps", self.TABLE), [])
        self.assertEqual(bad("step 4 of A10.3 checks the state cookie", "spec/backbar-yaml/v1/README.md"), [])


class PositiveTests(unittest.TestCase):
    def test_longer_words_pass(self):
        for text in ["The lieutenant", "Bayesian inference", "bayonet", "Tenantry"]:
            self.assertEqual(bad(text), [], text)

    def test_new_names_pass(self):
        for text in ["A team holds its own records.", "A trusted organisation admits staff.", "A group suspension lapses.", "A temporary role ends."]:
            self.assertEqual(bad(text), [], text)

    def test_unchanged_and_removed_lines_are_not_read(self):
        text = "--- a/x.md\n+++ b/x.md\n@@ -1,2 +1,2 @@\n a workspace in context\n-a tenant removed\n+a team added\n"
        self.assertEqual(retired.problems(text, DATA), [])

    def test_a_deleted_file_is_not_read(self):
        text = "--- a/x.md\n+++ /dev/null\n@@ -1,1 +0,0 @@\n-a workspace\n"
        self.assertEqual(retired.problems(text, DATA), [])


class AllowMechanismTests(unittest.TestCase):
    def test_marker_on_the_line_allows_it(self):
        self.assertEqual(bad("| Workspace | team | retired-term-ok |"), [])
        self.assertEqual(bad("A tenant, <!-- retired-term-ok -->"), [])

    def test_marker_on_another_line_does_not_allow_it(self):
        text = diff("design-docs/x.md", "retired-term-ok", "a workspace")
        self.assertEqual(len(retired.problems(text, DATA)), 1)

    def test_excluded_paths_pass(self):
        for path in ["CHANGELOG.md", "docs/CHANGELOG-2026.md", "vendor/x/y.go", "a/third_party/z.md", "x/node_modules/p/i.js", "go.sum", "scripts/retired-terms.json"]:
            self.assertEqual(bad("a workspace", path), [], path)

    def test_other_paths_are_not_excluded(self):
        for path in ["README.md", "ansible/roles/x/tasks/main.yml", "design-docs/vendored-notes.md"]:
            self.assertEqual(len(bad("a workspace", path)), 1, path)

    def test_a_term_with_its_own_paths_applies_only_there(self):
        data = dict(DATA, terms=[dict(DATA["terms"][0], paths=["design-docs/**"])])
        self.assertEqual(len(retired.problems(diff("design-docs/a/b.md", "workspace"), data)), 1)
        self.assertEqual(retired.problems(diff("scripts/a.py", "workspace"), data), [])


class GitTests(unittest.TestCase):
    def test_only_added_lines_of_a_branch_are_read(self):
        root = tempfile.mkdtemp()

        def git(*a):
            subprocess.run(["git", "-C", root, "-c", "user.name=t", "-c", "user.email=t@example.org", *a], check=True, capture_output=True)

        git("init", "-q", "-b", "main")
        with open(os.path.join(root, "old.md"), "w") as f:
            f.write("history mentions a workspace\n")
        git("add", ".")
        git("commit", "-q", "-m", "base")
        git("checkout", "-q", "-b", "change")
        with open(os.path.join(root, "old.md"), "a") as f:
            f.write("a new line\n")
        with open(os.path.join(root, "new.md"), "w") as f:
            f.write("a new tenant_id\n")
        git("add", ".")
        git("commit", "-q", "-m", "change")
        out = retired.problems(retired.git_diff(root, "main"), DATA)
        self.assertEqual(len(out), 1, out)
        self.assertTrue(out[0].startswith("new.md:1:"), out)


if __name__ == "__main__":
    unittest.main()
