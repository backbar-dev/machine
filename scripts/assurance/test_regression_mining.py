#!/usr/bin/env python3
"""Tests for scripts/assurance/regression_mining.py: the register as
committed passes, and each rule refuses the entry that breaks it.

Run: python3 scripts/assurance/test_regression_mining.py
"""
import copy
import importlib.util
import os
import shutil
import tempfile
import unittest

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("regression_mining", os.path.join(HERE, "regression_mining.py"))
rm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rm)

GOOD = {
    "id": "CRM-900",
    "title": "t",
    "status": "no-defect-found",
    "severity": None,
    "upstream": [{"project": "p", "advisory": "a", "affected": "x", "fixed_in": "y", "fixing_commits": [],
                  "url": "https://example.invalid", "licence": "MIT", "read_on": "2026-12-07"}],
    "invariant": "i",
    "components": [{"component": "Machine", "part": "p", "applicability": "applies", "reason": "r"}],
    "control": None,
    "control_pending": "BB-X",
    "verification": {"documented_in_source": [], "test_present": [{"path": "x"}],
                     "test_executed_against": [{"target": "Machine@abc1234", "result": "pass", "date": "2026-12-07", "how": "h"}]},
    "verification_level": "test_executed",
    "findings": [],
    "owner": "o",
    "next": [],
}


class RegisterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def errs(self, entry, name="CRM-900.yaml"):
        p = os.path.join(self.tmp, name)
        with open(p, "w") as f:
            yaml.safe_dump(entry, f)
        return rm.check_entry(p)

    def mutate(self, fn):
        e = copy.deepcopy(GOOD)
        fn(e)
        return self.errs(e)

    def test_committed_register_passes(self):
        self.assertEqual(rm.main(["x", rm.DEFAULT_DIR]), 0)

    def test_good_entry_passes(self):
        self.assertEqual(self.errs(GOOD), [])

    def test_id_must_match_file(self):
        self.assertTrue(self.errs(GOOD, "CRM-901.yaml"))

    def test_severity_only_for_defects(self):
        self.assertTrue(self.mutate(lambda e: e.update(severity="low")))
        self.assertTrue(self.mutate(lambda e: e.update(status="defect-confirmed")))
        self.assertEqual(self.mutate(lambda e: e.update(status="defect-confirmed", severity="low")), [])

    def test_level_follows_evidence(self):
        self.assertTrue(self.mutate(lambda e: e.update(verification_level="test_present")))
        def drop_run(e):
            e["verification"]["test_executed_against"] = []
        self.assertTrue(self.mutate(drop_run))  # no-defect-found with no run

    def test_run_names_a_commit(self):
        def bad(e):
            e["verification"]["test_executed_against"][0]["target"] = "Machine main"
        self.assertTrue(self.mutate(bad))

    def test_fix_verified_by_someone_else(self):
        def same(e):
            e.update(status="fix-verified", severity="low", fix={"fixed_by": "a", "verified_by": "a"})
        self.assertTrue(self.mutate(same))
        def other(e):
            e.update(status="fix-verified", severity="low", fix={"fixed_by": "a", "verified_by": "b"})
        self.assertEqual(self.mutate(other), [])

    def test_control_or_pending(self):
        self.assertTrue(self.mutate(lambda e: e.pop("control_pending")))
        self.assertTrue(self.mutate(lambda e: e.update(control="ID-01")))

    def test_not_applicable_needs_reasoned_components(self):
        def na(e):
            e.update(status="not-applicable")
        self.assertTrue(self.mutate(na))

    def test_upstream_fields(self):
        self.assertTrue(self.mutate(lambda e: e["upstream"][0].pop("licence")))


class HandbookMapTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def errs(self, cases):
        with open(os.path.join(self.tmp, "handbook-map.yaml"), "w") as f:
            yaml.safe_dump({"cases": cases}, f)
        return rm.check_handbook_map(self.tmp, {"CRM-001"})

    def full(self):
        return [{"hb": f"HB-{i:03d}", "wave": "A", "crm": [], "outcome": "not_checked"} for i in range(1, 33)]

    def test_full_map_passes(self):
        self.assertEqual(self.errs(self.full()), [])

    def test_missing_case_refused(self):
        self.assertTrue(self.errs(self.full()[:-1]))

    def test_unknown_crm_refused(self):
        c = self.full()
        c[0]["crm"] = ["CRM-999"]
        self.assertTrue(self.errs(c))

    def test_run_needs_a_date(self):
        c = self.full()
        c[0]["outcome"] = "pass"
        self.assertTrue(self.errs(c))
        c[0]["observed"] = "2026-12-07"
        self.assertEqual(self.errs(c), [])

    def test_outcome_vocabulary(self):
        c = self.full()
        c[0]["outcome"] = "passed"
        self.assertTrue(self.errs(c))


if __name__ == "__main__":
    unittest.main()
