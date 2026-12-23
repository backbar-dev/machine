#!/usr/bin/env python3
"""The required Compose Smoke job runs the update test of each changed app.

    python3 scripts/tests/test_run_app_update_tests.py
"""
import pathlib
import subprocess
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
RUNNER = ROOT / "scripts/server/run-app-update-tests.sh"


class RunAppUpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.git("init", "-q")
        for app in ("alerts", "notes", "plain"):
            (self.root / "apps" / app).mkdir(parents=True)
            (self.root / "apps" / app / "docker-compose.yml").write_text("a\n")
        self.write_test("alerts", 0)
        self.write_test("notes", 0)
        self.base = self.commit()

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@example.org",
                               "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, text=True).stdout

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "x")
        return self.git("rev-parse", "HEAD").strip()

    def write_test(self, app, code):
        # Each reads its stdin, as docker compose does, so that a loop which
        # shares its list with the test would stop after the first app.
        (self.root / "apps" / app / "test-update.sh").write_text(f"cat >/dev/null\necho ran-{app}\nexit {code}\n")

    def change(self, *apps):
        for app in apps:
            (self.root / "apps" / app / "docker-compose.yml").write_text("b\n")
        self.git("add", ".")
        self.git("commit", "-qm", "x", "--allow-empty")

    def run_tests(self, *args):
        run = subprocess.run(["bash", str(RUNNER), *args], env={"PATH": "/usr/local/bin:/usr/bin:/bin",
                             "SERVER_ROOT": str(self.root)}, capture_output=True, text=True)
        return run.returncode, [line[4:] for line in run.stdout.splitlines() if line.startswith("ran-")], run.stderr

    def test_only_changed_apps_run(self):
        self.change("notes", "plain")
        self.assertEqual(self.run_tests(self.base)[:2], (0, ["notes"]))

    def test_every_changed_app_runs_and_one_failure_fails(self):
        self.write_test("alerts", 1)
        self.change("alerts", "notes")
        code, ran, err = self.run_tests(self.base)
        self.assertEqual((code, ran), (1, ["alerts", "notes"]))
        self.assertIn("failed for: alerts", err)

    def test_a_test_without_a_command_fails(self):
        for text in ("", "\n \n", "#!/usr/bin/env bash\n  # later\n"):
            (self.root / "apps/alerts/test-update.sh").write_text(text)
            self.change("alerts", "notes")
            code, ran, err = self.run_tests(self.base)
            self.assertEqual((code, ran), (1, ["notes"]), text)
            self.assertIn("apps/alerts/test-update.sh holds no command", err)
            self.assertIn("failed for: alerts", err)

    def test_an_unknown_base_runs_them_all(self):
        for args in ((), ("0" * 40,)):
            code, ran, _ = self.run_tests(*args)
            self.assertEqual((code, sorted(ran)), (0, ["alerts", "notes"]))

    def test_the_required_job_runs_it(self):
        job = yaml.safe_load((ROOT / ".github/workflows/server-ci.yml").read_text())["jobs"]["compose-smoke"]
        checkout, = [s for s in job["steps"] if "checkout" in s.get("uses", "")]
        self.assertEqual(checkout["with"]["fetch-depth"], 0)
        step, = [s for s in job["steps"] if "run-app-update-tests.sh" in s.get("run", "")]
        self.assertEqual(step["if"], "github.event_name == 'pull_request'")
        self.assertNotIn("continue-on-error", step)
        gate = yaml.safe_load((ROOT / "server-files/.github/workflows/renovate-automerge.yml").read_text())
        merge = next(s for s in gate["jobs"]["merge"]["steps"] if "REQUIRED_CHECKS" in s.get("env", {}))
        self.assertIn(f"ci / {job['name']} | .github/workflows/ci.yml\n", merge["env"]["REQUIRED_CHECKS"])


if __name__ == "__main__":
    unittest.main()
