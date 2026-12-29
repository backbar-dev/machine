#!/usr/bin/env python3
"""Tests of the weekly host audit: the tool, its limits and its hour."""
import json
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

    def audit(self, lynis, bench, docker="exit 0", policy='{"containers":{"deploy-web-1":{"privileged":"WARN"}}}',
              ssh='{"kex":[1],"enc":[1]}'):
        with open(os.path.join(self.root, "policy.py"), "w") as f:
            f.write(f"import json, sys\nopen({self.root!r} + '/policy.args', 'w').write(json.dumps(sys.argv[1:]))\n"
                    f"open({self.root!r} + '/accepted', 'w').write(open(sys.argv[4]).read())\n"
                    f"if {bool(policy)}: open(sys.argv[2], 'w').write({policy!r})\nsys.exit(1)\n")
        for name, body in (("ssh-audit", f"echo '{ssh}'; exit 3"), ("sshd", "echo port 2222")):
            with open(os.path.join(self.root, "bin", name), "w") as f:
                f.write(f"#!/bin/sh\necho \"$@\" > '{self.root}/{name}.args'\n{body}\n")
            os.chmod(os.path.join(self.root, "bin", name), 0o755)
        with open(os.path.join(self.root, "bin", "docker"), "w") as f:
            f.write(f"#!/bin/sh\n[ \"$1\" = ps ] && echo c1\n{docker}\n")
        os.chmod(os.path.join(self.root, "bin", "docker"), 0o755)
        # Each stands in for its tool, and exits with an error as a tool that
        # found something may.
        with open(os.path.join(self.root, "bin", "lynis"), "w") as f:
            f.write(f"#!/bin/bash\nwhile [ $# -gt 0 ]; do [ \"$1\" = --report-file ] && out=$2; shift; done\nprintf '{lynis}' > \"$out\"\nexit 78\n")
        os.chmod(os.path.join(self.root, "bin", "lynis"), 0o755)
        with open(os.path.join(self.root, "bench", "docker-bench-security.sh"), "w") as f:
            f.write(f"mkdir -p log; echo \"$@\" > '{self.root}/args'\nprintf '{bench}' > \"$3.json\"\nexit 1\n")
        return subprocess.run(["bash", os.path.join(HERE, "vps-host-audit")], capture_output=True, text=True, env=dict(
            os.environ, PATH=os.path.join(self.root, "bin") + ":" + os.environ["PATH"], DOCKER_BENCH_USERS="admin",
            VPS_HOST_AUDIT_EXCEPTIONS=os.path.join(self.root, "audit-exceptions.yml"),
            VPS_HOST_AUDIT_POLICY=os.path.join(self.root, "policy.py"), VPS_HOST_AUDIT_DIR=self.state, VPS_HOST_AUDIT_BENCH=os.path.join(self.root, "bench")))

    def test_results_are_kept_and_a_tool_without_one_keeps_the_last(self):
        p = self.audit("hardening_index=70\\n", '{"end":5,"tests":[{}]}')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("-u admin", text(self.root, "args"))
        self.assertEqual(sorted(os.listdir(self.state)), ["container-policy.json", "docker-bench.json", "lynis-report.dat", "ssh-audit.json"])
        p = self.audit("lynis_version=3\\n", '{"end":9,"tests":[{}]}')
        self.assertEqual(p.returncode, 1)
        self.assertIn("Lynis gave no result", p.stderr)
        self.assertIn("70", text(self.state, "lynis-report.dat"))
        self.assertIn('"end":9', text(self.state, "docker-bench.json"))
        p = self.audit("hardening_index=71\\n", '{"tests":[')
        self.assertEqual(p.returncode, 1)
        self.assertIn('"end":9', text(self.state, "docker-bench.json"))
        self.assertIn("71", text(self.state, "lynis-report.dat"))


    def test_a_docker_that_does_not_answer_gives_no_result(self):
        good = '{"end":5,"tests":[{}]}'
        self.assertEqual(self.audit("hardening_index=70\\n", good).returncode, 0)
        # "ps" and "version" answer, and nothing else does; or Docker stops
        # answering while the benchmark runs.
        ran = os.path.join(self.root, "args")
        for docker in ("case $1 in ps|version) exit 0;; esac; exit 1", "[ $1 = inspect ] && exit 1; exit 0",
                       f"[ $1 = inspect ] && [ -e {ran} ] && exit 1; exit 0"):
            os.unlink(ran) if os.path.exists(ran) else None
            p = self.audit("hardening_index=70\\n", '{"end":9,"tests":[{}]}', docker)
            self.assertEqual(p.returncode, 1, docker)
            self.assertIn("the Docker benchmark gave no result", p.stderr)
            self.assertIn('"end":5', text(self.state, "docker-bench.json"))

    def test_the_container_check_and_ssh_audit_keep_their_findings(self):
        good = ("hardening_index=70\\n", '{"end":5,"tests":[{}]}')
        self.assertEqual(self.audit(*good).returncode, 0)
        d = json.loads(text(self.state, "container-policy.json"))
        self.assertEqual((d["schema"], d["report"]["containers"]["deploy-web-1"]), ("backbar.host-audit/1", {"privileged": "WARN"}))
        self.assertLessEqual(d["start"], d["end"])
        self.assertIn("-p 2222 127.0.0.1", text(self.root, "ssh-audit.args"))
        for bad in ({"policy": ""}, {"policy": '{"containers":{}}'}):
            p = self.audit(*good, **bad)
            self.assertEqual(p.returncode, 1)
            self.assertIn("the container check gave no result", p.stderr)
        p = self.audit(*good, ssh="")
        self.assertIn("ssh-audit gave no result", p.stderr)
        self.assertEqual(json.loads(text(self.state, "ssh-audit.json"))["report"]["kex"], [1])
        self.assertEqual(json.loads(text(self.state, "container-policy.json"))["report"]["containers"]["deploy-web-1"], {"privileged": "WARN"})

    def test_every_container_is_checked_and_the_servers_exceptions_count(self):
        good = ("hardening_index=70\\n", '{"end":5,"tests":[{}]}')
        register = os.path.join(self.root, "audit-exceptions.yml")
        self.assertEqual(self.audit(*good).returncode, 0)
        args = json.loads(text(self.root, "policy.args"))
        self.assertNotIn("--compose-project", args)
        self.assertNotIn("--forbid-uid", args)
        self.assertEqual(json.loads(text(self.root, "accepted")), {})
        with open(register, "w") as f:
            f.write("audit_compose_forbidden_uids: [1000]\naudit_compose_exceptions:\n  deploy-db-1: [read_only]\n")
        self.assertEqual(self.audit(*good).returncode, 0)
        args = json.loads(text(self.root, "policy.args"))
        self.assertEqual(args[args.index("--forbid-uid") + 1], "1000")
        self.assertEqual(json.loads(text(self.root, "accepted")), {"deploy-db-1": ["read_only"]})
        for broken in ("a: [", "audit_compose_exceptions: {deploy-db-1: read_only}\n"):
            with open(register, "w") as f:
                f.write(broken)
            p = self.audit(*good)
            self.assertEqual(p.returncode, 1)
            self.assertIn("audit-exceptions.yml could not be read", p.stderr)

    def test_the_benchmark_writes_nothing_beside_itself(self):
        self.audit("hardening_index=70\\n", '{"end":5,"tests":[{}]}')
        self.assertEqual(os.listdir(os.path.join(self.root, "bench")), ["docker-bench-security.sh"])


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
            self.assertLess(t.index("lynis-timer.yml"), t.index("ansible.builtin.apt:"))
        # Molecule's default scenario starts from a server where it runs.
        t = text(ROLE, "tasks", "lynis-timer.yml")
        self.assertLess(t.index("state: stopped"), t.index("state: link"))

    def test_switching_off_removes_the_results(self):
        off = self.tasks[self.tasks.index("Remove the weekly host audit's files"):]
        self.assertIn("- /var/lib/vps-notify/host-audit\n", off)

    def test_molecule_runs_the_tasks_for_real_and_dry(self):
        for path in ("default/converge.yml", "check-fresh/molecule.yml"):
            t = text(os.path.dirname(ANSIBLE), "molecule", *path.split("/"))
            self.assertIn("notify_host_audit_enabled: true", t)
            self.assertIn("notify_host_audit_in_containers: true", t)

    def test_the_benchmark_is_pinned_once(self):
        self.assertRegex(yaml.safe_load(text(ANSIBLE, "docker-bench.yml"))["docker_bench_commit"], r"^[0-9a-f]{40}$")
        self.assertIn("docker-bench.yml", text(ANSIBLE, "audit-docker.yml"))
        self.assertNotRegex(self.tasks + text(ANSIBLE, "audit-docker.yml"), r"[0-9a-f]{40}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
