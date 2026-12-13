#!/usr/bin/env python3
"""Tests for scripts/host/gated-changes.py. Run: python3 scripts/tests/test_gated_changes.py

fixtures/gated-check-ansible-2.16.log is the real output of
`ansible-playbook --check -v` (ansible-core 2.16.3, Ubuntu 24.04) on a role
with a file that would change, a command that runs only outside check mode, a
false condition, a loop with a false condition, a read-only probe and a
command loop.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "host", "gated-changes.py")
FIXTURE = os.path.join(HERE, "fixtures", "gated-check-ansible-2.16.log")


def run(log, roles):
    r = subprocess.run([sys.executable, SCRIPT, "--log", log, "--roles", roles], capture_output=True, text=True)
    return r.returncode, (json.loads(r.stdout) if r.returncode == 0 else r.stderr)


class GatedChangesTests(unittest.TestCase):
    def test_the_real_check_log(self):
        rc, out = run(FIXTURE, "gated")
        self.assertEqual(rc, 0)
        self.assertEqual(out["changed"], ["gated : A file that would change"])
        self.assertEqual(out["unproven"], ["gated : A command that runs only outside check mode",
                                           "gated : A command loop in check mode"])
        self.assertEqual(out["tasks"], 6)

    def test_other_roles_are_not_counted(self):
        rc, out = run(FIXTURE, "ssh-hardening")
        self.assertEqual((rc, out), (0, {"changed": [], "unproven": [], "tasks": 0}))

    def test_all_takes_every_task(self):
        rc, out = run(FIXTURE, "ALL")
        self.assertEqual(out["tasks"], 6)

    def write(self, text):
        f = tempfile.NamedTemporaryFile("w", suffix=".log", delete=False)
        f.write(text)
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    def test_a_clean_role_is_proven(self):
        log = self.write(
            "TASK [docker : Write daemon.json] ****\n"
            "ok: [h] => {\"changed\": false}\n"
            "TASK [docker : Only on a fresh box] ****\n"
            "skipping: [h] => {\"changed\": false, \"false_condition\": \"x\", \"skip_reason\": \"Conditional result was False\"}\n"
            "RUNNING HANDLER [docker : restart docker] ****\n")
        self.assertEqual(run(log, "docker")[1], {"changed": [], "unproven": [], "tasks": 2})

    def test_a_failed_or_unreadable_skip_is_unproven(self):
        log = self.write(
            "TASK [firewall : Probe] ****\n"
            "fatal: [h]: FAILED! => {\"msg\": \"x\"}\n"
            "TASK [firewall : Odd] ****\n"
            "skipping: [h]\n")
        self.assertEqual(run(log, "firewall")[1]["unproven"], ["firewall : Probe", "firewall : Odd"])

    def test_a_fatal_line_is_unproven(self):
        log = self.write(
            "TASK [firewall : Fine] ****\n"
            "ok: [h] => {\"changed\": false}\n"
            "TASK [firewall : Probe] ****\n"
            "fatal: [h]: FAILED! => {\"msg\": \"x\"}\n"
            "...ignoring\n"
            "TASK [firewall : Loop] ****\n"
            "failed: [h] (item=a) => {\"msg\": \"x\"}\n")
        self.assertEqual(run(log, "firewall")[1],
                         {"changed": [], "unproven": ["firewall : Probe", "firewall : Loop"], "tasks": 3})

    def test_an_included_collection_role_counts_as_the_gated_role(self):
        # ssh-hardening writes sshd_config through devsec.hardening.ssh_hardening,
        # whose tasks and handlers the log names by that role (ansible-core
        # 2.11 and later give the full name).
        log = self.write(
            "TASK [ssh-hardening : Install SSH login banner] ****\n"
            "ok: [h] => {\"changed\": false}\n"
            "TASK [devsec.hardening.ssh_hardening : Create sshd_config and set permissions to root/600] ****\n"
            "changed: [h] => {\"changed\": true}\n"
            "RUNNING HANDLER [devsec.hardening.ssh_hardening : Restart sshd] ****\n"
            "skipping: [h] => {\"changed\": false, \"msg\": \"skipped, running in check mode\"}\n"
            "TASK [devsec.hardening.os_hardening : Set sysctl] ****\n"
            "changed: [h] => {\"changed\": true}\n")
        out = run(log, "ssh-hardening")[1]
        self.assertEqual(out["changed"], ["devsec.hardening.ssh_hardening : Create sshd_config and set permissions to root/600"])
        self.assertEqual(out["unproven"], ["devsec.hardening.ssh_hardening : Restart sshd"])
        self.assertEqual(out["tasks"], 3)
        self.assertEqual(run(log, "os-hardening")[1]["changed"], ["devsec.hardening.os_hardening : Set sysctl"])
        self.assertEqual(run(log, "devsec.hardening.ssh_hardening")[0], 0)

    def test_every_role_a_gated_role_includes_is_mapped(self):
        import fnmatch
        import importlib.util
        import re
        import yaml
        spec = importlib.util.spec_from_file_location("gated", SCRIPT)
        gated = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gated)
        root = os.path.join(HERE, "..", "..")
        tsv = os.path.join(root, "ansible", "host-apply-needs-person.tsv")
        globs = [l.split("\t", 1)[0] for l in open(tsv, encoding="utf-8") if l.strip() and not l.startswith("#")]
        roles_dir = os.path.join(root, "ansible", "roles")
        gated_roles = {r for r in os.listdir(roles_dir)
                       if any(fnmatch.fnmatch(f"ansible/roles/{r}/tasks/main.yml", g) for g in globs)}
        # The list is empty by the owner's decision of 2026-12-08 (the access
        # guard replaces the gate), so there is nothing to map until a path is
        # added again, and the check applies to whatever roles it names.
        if not gated_roles:
            self.skipTest("ansible/host-apply-needs-person.tsv names no role")
        found = 0

        def walk(node, role):
            nonlocal found
            if isinstance(node, dict):
                for key in ("ansible.builtin.include_role", "ansible.builtin.import_role", "include_role", "import_role"):
                    if key in node and isinstance(node[key], dict):
                        name = node[key].get("name", "")
                        found += 1
                        self.assertIn(name, gated.INCLUDED.get(role, ()) + (role,),
                                      f"{role} includes {name}: add it to INCLUDED in scripts/host/gated-changes.py")
                for v in node.values():
                    walk(v, role)
            elif isinstance(node, list):
                for v in node:
                    walk(v, role)

        for role in sorted(gated_roles):
            tasks = os.path.join(roles_dir, role, "tasks")
            for name in sorted(os.listdir(tasks)) if os.path.isdir(tasks) else []:
                if re.search(r"\.ya?ml$", name):
                    with open(os.path.join(tasks, name), encoding="utf-8") as fh:
                        walk(yaml.safe_load(fh), role)
        self.assertGreaterEqual(found, 2)

    def test_usage_errors(self):
        self.assertEqual(run(FIXTURE, "")[0], 2)
        self.assertEqual(run(FIXTURE, "bad role")[0], 2)
        self.assertEqual(run(FIXTURE, "../x")[0], 2)
        self.assertEqual(run("/nonexistent", "gated")[0], 2)


if __name__ == "__main__":
    unittest.main()
