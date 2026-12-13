#!/usr/bin/env python3
"""Tests for scripts/assurance/matrix.py: the page matches its registers, a
missing evidence path, an unknown field and the forbidden word are refused,
and the gateway's register is counted when it exists and marked pending when
it does not. The ASVS map is checked entry by entry, and the generated parts
of docs/21-asvs.md match it.

Run: python3 scripts/assurance/test_matrix.py
"""
import importlib.util
import json
import os
import shutil
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("matrix", os.path.join(HERE, "matrix.py"))
matrix = importlib.util.module_from_spec(spec)
spec.loader.exec_module(matrix)


class MatrixTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.saved = (matrix.COMPONENTS, matrix.EXTERNAL, matrix.ASVS_MAP)
        self.components = os.path.join(self.tmp, "components.yaml")
        self.external = os.path.join(self.tmp, "external.json")
        self.asvs = os.path.join(self.tmp, "asvs.yaml")
        shutil.copy(self.saved[0], self.components)
        shutil.copy(self.saved[1], self.external)
        shutil.copy(self.saved[2], self.asvs)
        matrix.COMPONENTS, matrix.EXTERNAL, matrix.ASVS_MAP = self.components, self.external, self.asvs

    def tearDown(self):
        matrix.COMPONENTS, matrix.EXTERNAL, matrix.ASVS_MAP = self.saved
        shutil.rmtree(self.tmp)

    def edit_asvs(self, old, new):
        with open(self.asvs, encoding="utf-8") as f:
            s = f.read()
        self.assertIn(old, s)
        with open(self.asvs, "w", encoding="utf-8") as f:
            f.write(s.replace(old, new, 1))

    def edit(self, old, new):
        with open(self.components, encoding="utf-8") as f:
            s = f.read()
        self.assertIn(old, s)
        with open(self.components, "w", encoding="utf-8") as f:
            f.write(s.replace(old, new, 1))

    def test_committed_page_is_current(self):
        matrix.COMPONENTS, matrix.EXTERNAL, matrix.ASVS_MAP = self.saved
        with open(matrix.PAGE, encoding="utf-8") as f:
            self.assertEqual(f.read(), matrix.render())

    def test_committed_asvs_page_is_current(self):
        matrix.COMPONENTS, matrix.EXTERNAL, matrix.ASVS_MAP = self.saved
        current, page = matrix.render_asvs_page()
        self.assertEqual(current, page)

    def test_asvs_map_counts_reach_the_matrix(self):
        fields = matrix.asvs_map_fields()
        self.assertIn(f"Requirements mapped in docs/21: {fields['kit_asvs_total']} ", matrix.render())

    def test_asvs_map_refusals(self):
        cases = [
            ("- id: V1.2.4\n", "- id: V99.1.1\n", "not an ASVS 5.0.0 requirement ID"),
            ("- id: V1.2.4\n", "- id: V1.2.1\n", "listed twice"),
            ("status: app-duty\n", "status: done\n", "unknown status"),
            ("      - file docs/13-secrets.md\n", "      - file docs/no-such-file.md\n", "no-such-file"),
            ("      - kit mail, TestHeaderInjectionRefused\n", "      - somewhere else\n", "not file, kit or gateway"),
            ("    duty: Keep personal details out of the app's own log lines.\n", "", "states no duty"),
            ("    note: The mail package refuses a line break in any header.\n", "", "no note"),
            ("    note: The mail package refuses a line break in any header.\n",
             "    note: Certified safe.\n", "forbidden"),
        ]
        for old, new, msg in cases:
            with self.subTest(msg=msg):
                shutil.copy(self.saved[2], self.asvs)
                self.edit_asvs(old, new)
                with self.assertRaisesRegex(matrix.MatrixError, msg):
                    matrix.load_asvs_map()

    def test_construction_needs_evidence(self):
        self.edit_asvs("      - kit mail, TestHeaderInjectionRefused\n", "")
        self.edit_asvs("    status: construction\n    evidence:\n    note: The mail", "    status: construction\n    evidence: []\n    note: The mail")
        with self.assertRaisesRegex(matrix.MatrixError, "names no evidence"):
            matrix.load_asvs_map()

    def test_asvs_sections(self):
        ext = {"gateway": {"commit": "a" * 40, "by_chapter": {"V3": {"automated": 2, "fail": 1}}}}
        sec = matrix.asvs_sections(ext)
        self.assertIn("| V3 Web Frontend Security | 2 automated, 1 fail |", sec["summary"])
        self.assertIn("| V10 OAuth and OIDC | Not read yet. | None mapped. | None mapped. |", sec["summary"])
        self.assertIn("- [ ] Keep personal details out of the app's own log lines. (V16.2.5)", sec["duties"])
        self.assertIn("| V1.3.11 | by construction |", sec["kit"])
        text = "a\n<!-- asvs:kit:begin -->\nold\n<!-- asvs:kit:end -->\nb"
        self.assertEqual(matrix.apply_sections(text, {"kit": "new"}),
                         "a\n<!-- asvs:kit:begin -->\nnew\n<!-- asvs:kit:end -->\nb")
        with self.assertRaisesRegex(matrix.MatrixError, "exactly one"):
            matrix.apply_sections("no markers", {"kit": "new"})

    def test_rule_map_numbers_are_filled_in(self):
        fields = matrix.cis_fields()
        self.assertIn(f"each of the {fields['cis_total']} rules", matrix.render())

    def test_missing_evidence_path_is_refused(self):
        self.edit("- ansible/cis/rule-map.tsv", "- ansible/cis/no-such-file.tsv")
        with self.assertRaisesRegex(matrix.MatrixError, "no-such-file"):
            matrix.render()

    def test_unknown_field_is_refused(self):
        self.edit("{cis_excepted}", "{cis_nonsense}")
        with self.assertRaisesRegex(matrix.MatrixError, "cis_nonsense"):
            matrix.render()

    def test_forbidden_word_is_refused(self):
        self.edit("standard: Restore drills and rebuild drills", "standard: Certified restore drills")
        with self.assertRaisesRegex(matrix.MatrixError, "forbidden"):
            matrix.render()

    def test_gateway_register_counted_or_pending(self):
        with open(self.external, "w", encoding="utf-8") as f:
            json.dump({"gateway": {"commit": "a" * 40}}, f)
        self.assertIn("Pending: the gateway's ASVS register", matrix.render())
        with open(self.external, "w", encoding="utf-8") as f:
            json.dump({"gateway": {"commit": "a" * 40, "statuses": {"automated": 7, "reviewed": 2, "fail": 1}}}, f)
        page = matrix.render()
        self.assertIn("7 of the 10 requirements", page)
        self.assertIn("2 requirements reviewed by a person; the rest are 1 fail", page)

    def test_register_entries_found_wherever_they_sit(self):
        doc = {"version": "5.0.0", "requirements": [{"id": "V1.1.1", "status": "automated"}, {"id": "x"}]}
        self.assertEqual(len(matrix.asvs_entries(doc)), 1)
        self.assertEqual(len(matrix.asvs_entries([{"status": "reviewed"}])), 1)


if __name__ == "__main__":
    unittest.main()
