#!/usr/bin/env python3
"""Each container's health in vps-monitor-record's status record, against a
real Docker: healthy, unhealthy, starting, without a health check, replaced,
started again, and Docker not answering. Fixtures cannot stand in for this:
Docker keeps health in memory, not in its files.

Needs Docker. Without it the test is skipped, except in CI, where it fails.

Run: python3 test_monitor_collector_health.py
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_monitor_collector_record import load  # noqa: E402

IMAGE = os.environ.get("HEALTH_TEST_IMAGE", "busybox:1.38.0")
LINE = "echo secret-noise; echo gateway-assertion=enforce"


def docker(*argv):
    return subprocess.run(["docker", *argv], check=True, capture_output=True, text=True).stdout.strip()


def answers():
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@unittest.skipUnless(os.environ.get("CI") or answers(), "needs Docker")
class RealDocker(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.mod = load(tmp.name)
        real = self.mod.run
        # Docker answers for real; there need not be a systemd or a fail2ban here.
        self.mod.run = lambda argv, timeout=60: real(argv, timeout) if argv[0] == "docker" else (
            "[]" if argv[0] == "systemctl" else None)

    def start(self, *options, command=("sleep", "600")):
        cid = docker("run", "-d", *options, IMAGE, *command)
        self.addCleanup(subprocess.run, ["docker", "rm", "-f", cid], capture_output=True)
        return cid

    def check(self, command, *more):
        return self.start("--health-cmd", command, "--health-interval", "1s", "--health-retries", "1", *more)

    def record(self):
        self.mod.status()
        with open(os.path.join(self.mod.OUT, "status.json")) as f:
            text = f.read()
        self.assertNotIn("secret-noise", text)
        return json.loads(text)

    def rows(self):
        return {c["id"]: c for c in self.record()["containers"]}

    def wait(self, cid, health):
        for _ in range(60):
            row = self.rows().get(cid, {})
            if row.get("health") == health:
                return row
            time.sleep(1)
        self.fail(f"never {health}: {row}")

    def test_each_state(self):
        good, bad = self.check(LINE), self.check(LINE + "; exit 1")
        slow = self.start("--health-cmd", "true", "--health-interval", "10m")
        plain = self.start()
        row = self.wait(good, "healthy")
        self.assertEqual((row["identity"], row["started"]), ("enforce", docker("inspect", "-f", "{{json .State.StartedAt}}", good).strip('"')))
        self.assertTrue(row["identity_at"])
        # A failing check still names the mode of the app's router.
        self.assertEqual(self.wait(bad, "unhealthy")["identity"], "enforce")
        rows = self.rows()
        self.assertEqual((rows[slow]["health"], rows[slow]["identity"]), ("starting", None))
        self.assertEqual((rows[plain]["health"], rows[plain]["identity"]), ("none", None))
        d = self.record()
        self.assertEqual(d["every"], 300)
        self.assertLess(abs(d["containers_at"] - time.time()), 60)

    def test_a_new_start_is_told_from_the_old_one(self):
        old = self.check("true")
        before = self.wait(old, "healthy")["started"]
        docker("restart", "-t", "0", old)
        self.assertNotEqual(self.rows()[old]["started"], before)
        docker("rm", "-f", old)
        new = self.check("true")
        rows = self.rows()
        self.assertNotIn(old, rows)
        self.assertIn(new, rows)

    def test_no_answer_is_not_an_empty_server(self):
        os.environ["DOCKER_HOST"] = "unix:///nonexistent/docker.sock"
        self.addCleanup(os.environ.pop, "DOCKER_HOST")
        self.assertIsNone(self.record()["containers"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
