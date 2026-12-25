#!/usr/bin/env python3
"""Tests for scripts/check-doc-names.py (run: python3 scripts/tests/test_check_doc_names.py)."""

import importlib.util
import os
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "check-doc-names.py")
spec = importlib.util.spec_from_file_location("docnames", SCRIPT)
docnames = importlib.util.module_from_spec(spec)
spec.loader.exec_module(docnames)


def tree(paths):
    root = tempfile.mkdtemp()
    for p in paths:
        full = os.path.join(root, p)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as f:
            f.write("x\n")
    return root


class DocNames(unittest.TestCase):
    def test_existing_numbered_and_topic_docs_pass(self):
        root = tree(["docs/01-prerequisites.md", "docs/security-lab.md", "docs/maintainers/drill-boxes.md"])
        self.assertEqual(docnames.refused(root), [])
        self.assertEqual(docnames.main(["x", root]), 0)

    def test_next_number_is_refused(self):
        root = tree(["docs/24-post-quantum-plan.md"])
        self.assertEqual(docnames.refused(root), ["docs/24-post-quantum-plan.md"])
        self.assertEqual(docnames.main(["x", root]), 1)

    def test_a_second_doc_on_a_used_number_is_refused(self):
        root = tree(["docs/17-assurance-matrix.md", "docs/17-credential-rotation.md"])
        self.assertEqual(docnames.refused(root), ["docs/17-credential-rotation.md"])

    def test_a_numbered_doc_in_a_subdirectory_is_refused(self):
        root = tree(["docs/maintainers/01-start.md", "docs/assurance/2_notes.md"])
        self.assertEqual(docnames.refused(root), ["docs/assurance/2_notes.md", "docs/maintainers/01-start.md"])

    def test_a_date_or_number_inside_a_name_passes(self):
        root = tree(["docs/adversarial-security-audit-2026-07-05.md", "docs/asvs-5.md"])
        self.assertEqual(docnames.refused(root), [])

    def test_a_section_that_does_not_exist_is_refused(self):
        root = tree(["docs/13-secrets.md", "docs/assurance/register.yaml", "scripts/server/new-server-strings.yaml"])
        with open(os.path.join(root, "docs/13-secrets.md"), "w") as f:
            f.write("## `Whole` files\n\nSee docs/13, \"Whole\nfiles\", docs/99 and docs/assurance/register.yaml.\n")
        with open(os.path.join(root, "scripts/server/new-server-strings.yaml"), "w") as f:
            f.write("a: \"Follow 'Rotation' in scaffold/docs/13-secrets.md.\"\nb: \"Follow 'Whole files' in scaffold/docs/13-secrets.md.\"\n")
        self.assertEqual(docnames.missing_sections(root), [
            "docs/13-secrets.md: docs/99 does not exist",
            "scripts/server/new-server-strings.yaml: docs/13-secrets.md has no section 'Rotation'",
        ])
        self.assertEqual(docnames.main(["x", root]), 1)

    def test_this_repository_passes(self):
        self.assertEqual(docnames.missing_sections(os.path.join(HERE, "..", "..")), [])
        self.assertEqual(docnames.refused(os.path.join(HERE, "..", "..")), [])


if __name__ == "__main__":
    unittest.main()
