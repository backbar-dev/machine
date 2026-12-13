#!/usr/bin/env python3
"""Tests for vps-intervention. Run: python3 ansible/roles/notify/files/test_vps_intervention.py

The ledger and the pstore directories are moved into a temporary directory
through VPS_INTERVENTION_LEDGER and VPS_INTERVENTION_PSTORE, so the tests
need neither root nor a real crash record.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "vps-intervention")


class InterventionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = os.path.join(self.tmp.name, "notify", "interventions.jsonl")
        self.sys_pstore = os.path.join(self.tmp.name, "sys-pstore")
        self.archive = os.path.join(self.tmp.name, "archive")
        os.makedirs(self.sys_pstore)
        os.makedirs(self.archive)

    def tearDown(self):
        self.tmp.cleanup()

    def run_it(self, *args, env=None):
        e = {"PATH": os.environ["PATH"], "VPS_INTERVENTION_LEDGER": self.ledger,
             # A "/sys/" prefix marks the live pstore, whose every entry counts.
             "VPS_INTERVENTION_PSTORE": f"{self.archive}"}
        e.update(env or {})
        return subprocess.run([sys.executable, SCRIPT, *args], env=e, capture_output=True, text=True)

    def lines(self):
        with open(self.ledger) as f:
            return [json.loads(l) for l in f]

    def test_record_appends_one_line_with_the_person(self):
        self.assertEqual(self.run_it("record", "host-apply-retry", "vps-host-apply --retry", env={"SUDO_USER": "eamonn"}).returncode, 0)
        self.assertEqual(self.run_it("record", "site-lock-force").returncode, 0)
        got = self.lines()
        self.assertEqual([g["kind"] for g in got], ["host-apply-retry", "site-lock-force"])
        self.assertEqual(got[0]["by"], "eamonn")
        self.assertEqual(got[0]["detail"], "vps-host-apply --retry")
        self.assertRegex(got[0]["time"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(os.stat(self.ledger).st_mode & 0o777, 0o640)

    def test_an_unknown_kind_is_refused_and_nothing_written(self):
        r = self.run_it("record", "made-up")
        self.assertEqual(r.returncode, 2)
        self.assertFalse(os.path.exists(self.ledger))

    def test_detail_is_reduced_to_plain_characters(self):
        self.run_it("record", "deploy-by-hand", "a\nb;$(rm -rf /)`x`" + "y" * 500)
        d = self.lines()[0]["detail"]
        self.assertNotIn("\n", d)
        self.assertNotIn("$", d)
        self.assertNotIn("`", d)
        self.assertLessEqual(len(d), 200)

    def unclean(self):
        self.assertEqual(self.run_it("unclean-boot", "--pending").returncode, 0)
        self.assertFalse(os.path.exists(self.ledger), "--pending wrote to the ledger")
        self.assertEqual(self.run_it("unclean-boot").returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(self.ledger), "unclean-boot-pending")))

    def test_unclean_boot_without_a_crash_record_is_recorded(self):
        self.unclean()
        self.assertEqual([g["kind"] for g in self.lines()], ["unclean-boot"])

    def test_unclean_boot_with_a_crash_record_from_this_boot_is_not(self):
        os.makedirs(os.path.join(self.archive, "1733500000"))
        self.unclean()
        self.assertFalse(os.path.exists(self.ledger))

    def test_an_old_archived_crash_record_does_not_count(self):
        old = os.path.join(self.archive, "1600000000")
        os.makedirs(old)
        long_ago = time.time() - 400 * 86400
        os.utime(old, (long_ago, long_ago))
        self.unclean()
        self.assertEqual([g["kind"] for g in self.lines()], ["unclean-boot"])

    def test_no_note_means_no_record(self):
        self.assertEqual(self.run_it("unclean-boot").returncode, 0)
        self.assertFalse(os.path.exists(self.ledger))

    def test_list_and_summary(self):
        for k in ("deploy-by-hand", "deploy-by-hand", "site-play"):
            self.run_it("record", k)
        listed = [json.loads(l) for l in self.run_it("list", "--kind", "deploy-by-hand").stdout.splitlines()]
        self.assertEqual(len(listed), 2)
        s = json.loads(self.run_it("summary").stdout)
        self.assertEqual(s["total"], 3)
        self.assertEqual(s["by_kind"], {"deploy-by-hand": 2, "site-play": 1})
        later = json.loads(self.run_it("summary", "--since", "2999-01-01").stdout)
        self.assertEqual(later["total"], 0)
        self.assertEqual(self.run_it("summary", "--since", "yesterday").returncode, 2)

    def test_summary_of_no_ledger_is_zero(self):
        s = json.loads(self.run_it("summary").stdout)
        self.assertEqual((s["total"], s["first"], s["last"]), (0, None, None))

    def test_a_damaged_line_is_skipped(self):
        self.run_it("record", "site-play")
        with open(self.ledger, "a") as f:
            f.write("not json\n")
        self.run_it("record", "site-play")
        self.assertEqual(json.loads(self.run_it("summary").stdout)["total"], 2)


if __name__ == "__main__":
    unittest.main()
