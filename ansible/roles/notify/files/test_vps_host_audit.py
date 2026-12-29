#!/usr/bin/env python3
"""Tests of the weekly host audit: the tool, its limits and its hour."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
ROLE = os.path.dirname(HERE)
ANSIBLE = os.path.dirname(os.path.dirname(ROLE))


def text(*parts):
    with open(os.path.join(*parts)) as f:
        return f.read()


@unittest.skipUnless(shutil.which("jq"), "needs jq")
class Tool(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = self.dir.name
        self.state = os.path.join(self.root, "state")
        os.makedirs(os.path.join(self.root, "bin"))
        os.makedirs(os.path.join(self.root, "bench"))

    def tearDown(self):
        self.dir.cleanup()

    def audit(self, lynis, bench):
        # Each stands in for its tool, and exits with an error as a tool that
        # found something may.
        with open(os.path.join(self.root, "bin", "lynis"), "w") as f:
            f.write(f"#!/bin/bash\nwhile [ $# -gt 0 ]; do [ \"$1\" = --report-file ] && out=$2; shift; done\nprintf '{lynis}' > \"$out\"\nexit 78\n")
        os.chmod(os.path.join(self.root, "bin", "lynis"), 0o755)
        with open(os.path.join(self.root, "bench", "docker-bench-security.sh"), "w") as f:
            f.write(f"echo \"$@\" > '{self.root}/args'\nprintf '{bench}' > \"$3.json\"\nexit 1\n")
        return subprocess.run(["bash", os.path.join(HERE, "vps-host-audit")], capture_output=True, text=True, env=dict(
            os.environ, PATH=os.path.join(self.root, "bin") + ":" + os.environ["PATH"], DOCKER_BENCH_USERS="admin",
            VPS_HOST_AUDIT_DIR=self.state, VPS_HOST_AUDIT_BENCH=os.path.join(self.root, "bench")))

    def test_results_are_kept_and_a_tool_without_one_keeps_the_last(self):
        p = self.audit("hardening_index=70\\n", '{"end":5,"tests":[{}]}')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("-u admin", text(self.root, "args"))
        self.assertEqual(sorted(os.listdir(self.state)), ["docker-bench.json", "lynis-report.dat"])
        p = self.audit("lynis_version=3\\n", '{"end":9,"tests":[{}]}')
        self.assertEqual(p.returncode, 1)
        self.assertIn("Lynis gave no result", p.stderr)
        self.assertIn("70", text(self.state, "lynis-report.dat"))
        self.assertIn('"end":9', text(self.state, "docker-bench.json"))
        p = self.audit("hardening_index=71\\n", '{"tests":[')
        self.assertEqual(p.returncode, 1)
        self.assertIn('"end":9', text(self.state, "docker-bench.json"))
        self.assertIn("71", text(self.state, "lynis-report.dat"))


class Units(unittest.TestCase):
    def setUp(self):
        self.defaults = yaml.safe_load(text(ROLE, "defaults", "main.yml"))
        self.tasks = text(ROLE, "tasks", "host-audit.yml")

    def test_off_by_default_and_on_another_day_than_the_cis_scan(self):
        self.assertIs(self.defaults["notify_host_audit_enabled"], False)
        cis, audit = (self.defaults[k].split() for k in ("notify_cis_scan_schedule", "notify_host_audit_schedule"))
        self.assertNotEqual(cis[0], audit[0])
        self.assertEqual(cis[1:], audit[1:])

    def test_held_back_like_the_cis_scan(self):
        def limits(name):
            return set(re.findall(r"^(?:Slice|Nice|CPUScheduling\w+|IOScheduling\w+|NoNewPrivileges|TimeoutStartSec)=.*$",
                                  text(ROLE, "templates", name), re.M))
        self.assertEqual(limits("vps-host-audit.service.j2"), limits("vps-cis-scan.service.j2"))
        self.assertIn("MemoryMax=", text(ROLE, "templates", "vps-host-audit.service.j2"))

    def test_ubuntus_own_unlimited_run_is_masked_before_the_package(self):
        for t in (self.tasks, text(ANSIBLE, "audit-lynis.yml")):
            self.assertLess(t.index("path: /etc/systemd/system/lynis.timer"), t.index("ansible.builtin.apt:"))

    def test_the_benchmark_is_pinned_once(self):
        self.assertRegex(yaml.safe_load(text(ANSIBLE, "docker-bench.yml"))["docker_bench_commit"], r"^[0-9a-f]{40}$")
        self.assertIn("docker-bench.yml", text(ANSIBLE, "audit-docker.yml"))
        self.assertNotRegex(self.tasks + text(ANSIBLE, "audit-docker.yml"), r"[0-9a-f]{40}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
