#!/usr/bin/env python3
"""Tests for vps-pam-normalise-faillock. Run: python3 ansible/roles/baseline-hardening/files/test_vps_pam_normalise_faillock.py

Each test copies a fixture into a temporary directory and points the script
at the copy, so nothing needs root.
"""
import glob
import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "vps-pam-normalise-faillock")
FIXTURES = os.path.join(HERE, "pam-fixtures")


def load_script():
    loader = importlib.machinery.SourceFileLoader("pam_normalise", SCRIPT)
    spec = importlib.util.spec_from_loader("pam_normalise", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def fixture(name):
    with open(os.path.join(FIXTURES, name)) as f:
        return f.read()


class NormaliseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "common-auth")
        self.backup = os.path.join(self.tmp.name, "backup")

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self, *extra):
        return subprocess.run(
            [sys.executable, SCRIPT, "--path", self.path, "--backup-dir", self.backup, *extra],
            capture_output=True, text=True)

    def run_on(self, name, *extra):
        shutil.copy(os.path.join(FIXTURES, name), self.path)
        return self.run_script(*extra)

    def read(self):
        with open(self.path) as f:
            return f.read()

    def test_duplicate_fixture_file_loses_the_duplicate_and_lands_on_permit(self):
        r = self.run_on("common-auth.duplicate")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "changed"), r.stderr)
        text = self.read()
        self.assertEqual(text.count("pam_faillock.so authfail"), 1)
        self.assertEqual(text.count("pam_faillock.so preauth"), 1)
        self.assertIn("success=2", text)
        self.assertNotIn("success=3", text)
        self.assertIn("# end of pam-auth-update config", text)

    def test_previous_file_is_kept(self):
        self.run_on("common-auth.duplicate")
        kept = glob.glob(os.path.join(self.backup, "common-auth.*.previous"))
        self.assertEqual(len(kept), 1)
        with open(kept[0]) as f:
            self.assertEqual(f.read(), fixture("common-auth.duplicate"))

    def test_only_the_last_five_backups_are_kept(self):
        for _ in range(8):
            self.run_on("common-auth.duplicate")
        self.assertEqual(len(glob.glob(os.path.join(self.backup, "common-auth.*.previous"))), 5)

    def test_second_run_changes_nothing(self):
        self.run_on("common-auth.duplicate")
        first = self.read()
        r = self.run_script()
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "unchanged"))
        self.assertEqual(self.read(), first)

    def test_clean_shape_is_left_alone(self):
        r = self.run_on("common-auth.clean")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "unchanged"), r.stderr)
        self.assertEqual(self.read(), fixture("common-auth.clean"))
        self.assertFalse(os.path.exists(self.backup))

    def test_a_wrong_jump_is_counted_again(self):
        r = self.run_on("common-auth.wrong-jump")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("success=2", self.read())

    def test_missing_preauth_is_refused_and_left_alone(self):
        r = self.run_on("common-auth.no-preauth")
        self.assertEqual(r.returncode, 3)
        self.assertEqual(self.read(), fixture("common-auth.no-preauth"))
        self.assertFalse(os.path.exists(self.backup))

    def test_dry_run_reports_but_writes_nothing(self):
        r = self.run_on("common-auth.duplicate", "--dry-run")
        self.assertEqual(r.stdout.strip(), "changed")
        self.assertEqual(self.read(), fixture("common-auth.duplicate"))
        self.assertFalse(os.path.exists(self.backup))

    def test_unknown_module_is_refused(self):
        with open(self.path, "w") as f:
            f.write(fixture("common-auth.duplicate") + "auth\toptional\tpam_sss.so\n")
        self.assertEqual(self.run_script().returncode, 2)

    def test_no_permit_after_unix_is_refused(self):
        with open(self.path, "w") as f:
            f.write("auth requisite pam_faillock.so preauth\n"
                    "auth [success=1 default=ignore] pam_unix.so\n"
                    "auth [default=die] pam_faillock.so authfail\n"
                    "auth [default=die] pam_faillock.so authfail\n"
                    "auth requisite pam_deny.so\n")
        self.assertEqual(self.run_script().returncode, 2)

    def refused_untouched(self, name, code):
        r = self.run_on(name)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        self.assertEqual(self.read(), fixture(name))
        self.assertFalse(os.path.exists(self.backup))
        return r

    def test_duplicate_preauth_with_a_different_control_is_refused(self):
        self.refused_untouched("common-auth.dup-preauth-different-control", 2)

    def test_duplicate_authfail_with_a_different_control_is_refused(self):
        self.refused_untouched("common-auth.dup-authfail-different-control", 2)

    def test_identical_duplicate_with_other_spacing_is_still_dropped(self):
        r = self.run_on("common-auth.duplicate")
        self.assertEqual(r.returncode, 0)

    def test_a_preauth_that_does_not_stop_a_locked_account_is_refused(self):
        r = self.refused_untouched("common-auth.preauth-ignored", 4)
        self.assertIn("locked", r.stderr)

    def test_a_wrong_password_that_skips_authfail_is_refused(self):
        r = self.refused_untouched("common-auth.wrong-password-skips-authfail", 4)
        self.assertIn("authfail", r.stderr)

    def test_a_deny_that_ends_in_ok_after_permit_refuses_everyone(self):
        r = self.refused_untouched("common-auth.deny-ok-after-permit", 4)
        self.assertIn("correct password would be refused", r.stderr)

    def test_a_bad_action_before_preauth_leaves_no_positive_impression(self):
        r = self.refused_untouched("common-auth.bad-before-preauth", 4)
        self.assertIn("correct password would be refused", r.stderr)

    def test_a_bad_action_after_permit_refuses_everyone(self):
        r = self.refused_untouched("common-auth.bad-after-permit", 4)
        self.assertIn("correct password would be refused", r.stderr)


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.mod = load_script()

    def walk(self, text, scenario):
        return self.mod.walk(text.splitlines(), scenario)[0]

    def test_success_zero_is_ignore(self):
        text = fixture("common-auth.clean").replace("success=2", "success=0")
        self.assertFalse(self.walk(text, "correct"))

    def test_numeric_jump_carries_the_real_return_value(self):
        # A wrong password jumps (auth_err=1) over authfail, then pam_deny stops it.
        text = fixture("common-auth.clean").replace("success=2", "success=2 auth_err=1")
        self.assertFalse(self.walk(text, "wrong"))
        self.assertNotIn("pam_faillock.so authfail", self.mod.walk(text.splitlines(), "wrong")[1])


if __name__ == "__main__":
    unittest.main()
