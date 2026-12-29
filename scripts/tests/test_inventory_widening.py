#!/usr/bin/env python3
"""Tests for scripts/server/inventory-widening.py."""
import os
import subprocess
import sys
import tempfile
import unittest

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server", "inventory-widening.py")
BASE = """all:
  hosts:
    myserver:
      deploy_admin_public_key: "ssh-ed25519 AAAAOLD admin@laptop"
      deploy_restricted_mode: true
      deploy_access_exceptions: []
"""


def judge(old, new):
    with tempfile.TemporaryDirectory() as d:
        a, b = os.path.join(d, "a.yml"), os.path.join(d, "b.yml")
        open(a, "w").write(old)
        open(b, "w").write(new)
        p = subprocess.run([sys.executable, TOOL, a, b], capture_output=True, text=True)
        return p.returncode, p.stdout


class Widening(unittest.TestCase):
    def test_other_changes_stay_automatic(self):
        self.assertEqual(judge(BASE, BASE + "      provision_data_class: health\n")[0], 0)

    def test_a_new_or_changed_admin_key_needs_a_person(self):
        rc, out = judge(BASE, BASE.replace("AAAAOLD", "AAAANEW"))
        self.assertEqual(rc, 1)
        self.assertIn("deploy_admin_public_key", out)

    def test_removing_a_key_is_a_reduction(self):
        self.assertEqual(judge(BASE, BASE.replace('"ssh-ed25519 AAAAOLD admin@laptop"', '""'))[0], 0)

    def test_restricted_mode_off_needs_a_person_and_on_does_not(self):
        self.assertEqual(judge(BASE, BASE.replace("restricted_mode: true", "restricted_mode: false"))[0], 1)
        self.assertEqual(judge(BASE.replace("restricted_mode: true", "restricted_mode: false"), BASE)[0], 0)

    def test_signature_verification_off_needs_a_person(self):
        self.assertEqual(judge(BASE, BASE + "      deploy_verify_signature: false\n")[0], 1)

    def test_an_access_exception_needs_a_person_and_removing_one_does_not(self):
        added = BASE.replace("deploy_access_exceptions: []", "deploy_access_exceptions:\n        - name: unsigned-deploy\n          reason: test")
        self.assertEqual(judge(BASE, added)[0], 1)
        self.assertEqual(judge(added, BASE)[0], 0)

    def test_a_stack_exception_needs_a_person(self):
        self.assertEqual(judge(BASE, BASE + '      deploy_stack_exceptions:\n        "x@y": [non_root]\n')[0], 1)

    def test_app_manage_commands_gained_need_a_person_and_dropped_do_not(self):
        one = BASE + "      deploy_allowed_app_manage_commands:\n        planka: [restart]\n"
        two = BASE + "      deploy_allowed_app_manage_commands:\n        planka: [restart, logs]\n"
        empty = BASE + "      deploy_allowed_app_manage_commands: {}\n"
        self.assertEqual(judge(empty, one)[0], 1)
        self.assertEqual(judge(BASE, one)[0], 1)
        self.assertEqual(judge(one, two)[0], 1)
        self.assertIn("deploy_allowed_app_manage_commands", judge(one, two)[1])
        self.assertEqual(judge(two, one)[0], 0)
        self.assertEqual(judge(one, empty)[0], 0)

    def test_direct_docker_for_admin_on_needs_a_person(self):
        self.assertEqual(judge(BASE, BASE + "      deploy_allow_direct_docker_for_admin: true\n")[0], 1)

    def test_a_new_source_or_checksum_for_a_root_tool_needs_a_person(self):
        for line in ("host_apply_galaxy_artifacts: https://example.org/a", "host_apply_ansible_core_artifacts: file:///srv/a",
                     "host_apply_ansible_core_wheel_sha256: abc", "host_apply_collections: [{name: a.b, version: '1', sha256: abc}]",
                     "deploy_secrets_sops_checksums: {amd64: abc}", "deploy_engine_release_urls: [https://example.org/a]"):
            with self.subTest(line):
                new = BASE + f"      {line}\n"
                self.assertEqual(judge(BASE, new)[0], 1)
                self.assertIn(line.split(":")[0], judge(BASE, new)[1])
                self.assertEqual(judge(new, new)[0], 0)
                self.assertEqual(judge(new, BASE)[0], 0)
        self.assertEqual(judge(BASE, BASE + "      host_apply_schedule: daily\n")[0], 0)

    def test_another_repository_or_branch_needs_a_person(self):
        for k, default in (("deploy_repo_url", ""), ("deploy_branch", "main")):
            with self.subTest(k):
                a, b = (BASE + f'      {k}: "{v}"\n' for v in ("one", "two"))
                for old, new in ((a, b), (BASE, a), (a, BASE)):
                    self.assertEqual(judge(old, new), (1, f"{k} changes\n"))
                self.assertEqual(judge(a, a)[0], 0)
                self.assertEqual(judge(BASE, BASE + f'      {k}: "{default}"\n')[0], 0)

    def test_a_change_to_trusting_github_merges_needs_a_person(self):
        on, off = (BASE + f"      deploy_trust_github_merges: {v}\n" for v in ("true", "false"))
        for old, new in ((on, off), (off, on), (BASE, off), (off, BASE)):
            self.assertEqual(judge(old, new), (1, "deploy_trust_github_merges changes\n"))
        self.assertEqual(judge(BASE, on)[0], 0)

    def test_two_signature_off_needs_a_person_and_on_does_not(self):
        on, off = (BASE + f"      deploy_two_signature: {v}\n" for v in ("true", "false"))
        for old, new in ((on, off), (on, BASE)):
            self.assertEqual(judge(old, new), (1, "deploy_two_signature is turned off\n"))
        for old, new in ((off, on), (BASE, on), (BASE, off), (off, BASE), (on, on)):
            self.assertEqual(judge(old, new)[0], 0)

    def test_a_shorter_wait_for_a_release_needs_a_person_and_a_longer_one_does_not(self):
        def says(*values):
            return BASE + "".join(f"      host_apply_release_wait_days: {v}\n" for v in values)
        asked = (1, "host_apply_release_wait_days may shorten the wait for a release\n")
        for old, new in ((BASE, says(0)), (says(3), says(0)), (says(2), says(1)), (says(7), BASE), (says("x"), says(2)),
                         (BASE, says("'{{ 0 }}'")), (BASE, says("false")), (BASE, says("0x0"))):
            with self.subTest(old=old, new=new):
                self.assertEqual(judge(old, new), asked)
        for old, new in ((says(0), says(0)), (says(0), BASE), (says(0), says(3)), (BASE, says(3)), (BASE, says(7)),
                         (says("x"), says("x"))):
            with self.subTest(old=old, new=new):
                self.assertEqual(judge(old, new)[0], 0)


if __name__ == "__main__":
    unittest.main()
