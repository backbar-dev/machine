"""Exercise the update pipeline record reader without network access."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

MACHINE = Path(__file__).resolve().parents[2]
SHIM = MACHINE / "server-files/scripts/check-update-pipeline.sh"
REPOSITORY = "fixture-owner/fixture-server"
APP = {
    "repo": "fixture-owner/fixture-app",
    "image": "ghcr.io/fixture-owner/fixture-app",
    "weekly_rebuild": True,
}


class UpdatePipelineRecordTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.record = self.root / "scripts/update-pipeline-state.json"
        self.record.parent.mkdir()
        self.checker = self.record.parent / SHIM.name
        shutil.copyfile(SHIM, self.checker)
        (self.root / "scaffold").symlink_to(MACHINE, target_is_directory=True)
        binaries = self.root / "bin"
        binaries.mkdir()
        (binaries / "bash").symlink_to("/bin/bash")
        (binaries / "dirname").symlink_to(shutil.which("dirname"))
        (binaries / "python3").symlink_to(Path(sys.executable).resolve())
        self.env = {
            "PATH": str(binaries),
            "GITHUB_REPOSITORY": REPOSITORY,
            "GITHUB_OUTPUT": str(self.root / "output"),
        }
        self.state = {
            "server_repo": REPOSITORY,
            "max_days_since_renovate_activity": 14,
            "renovate_bots": ["fixture-fleet[bot]"],
            "renovate_runner_repo": "fixture-owner/fixture-runner",
            "app_repos": [],
        }

    def run_check(self, *args):
        return subprocess.run(
            ["/bin/bash", str(self.checker), *args],
            cwd=self.root,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=5,
        )

    def assert_rejected(self, diagnostic):
        result = self.run_check("--check-record")
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertNotIn("Traceback", output)
        self.assertIn(diagnostic, output)

    def write_record(self):
        self.record.write_text(json.dumps(self.state, indent=2), encoding="utf-8")

    def test_missing_record(self):
        self.assert_rejected("update-pipeline-state.json")

    def test_malformed_record(self):
        self.record.write_text("{", encoding="utf-8")
        self.assert_rejected("update-pipeline-state.json")

    def test_template_record(self):
        self.state.update(
            server_repo="<owner>/<this-server-repo>",
            renovate_bots=["<fleet-app-slug>[bot]"],
            renovate_runner_repo="<owner>/renovate-runner",
            app_repos=[{
                "repo": "<owner>/<app-repo>",
                "image": "ghcr.io/<owner>/<app>",
                "weekly_rebuild": True,
            }],
        )
        self.write_record()
        self.assert_rejected("server_repo")

    def test_mismatched_server(self):
        self.state["server_repo"] = "fixture-owner/other-server"
        self.write_record()
        self.assert_rejected("server_repo")

    def test_unfilled_fields(self):
        unfilled = {
            "renovate_bots": ["<fleet-app-slug>[bot]"],
            "renovate_runner_repo": "<owner>/renovate-runner",
            "app_repos": [{
                "repo": "<owner>/<app-repo>",
                "image": "ghcr.io/<owner>/<app>",
                "weekly_rebuild": True,
            }],
        }
        original = self.state.copy()
        for field, value in unfilled.items():
            with self.subTest(field=field):
                self.state = {**original, field: value}
                self.write_record()
                self.assert_rejected(field)

    def test_wrong_inactivity_period(self):
        for period in (0, -1, "14", True):
            with self.subTest(period=period):
                self.state["max_days_since_renovate_activity"] = period
                self.write_record()
                self.assert_rejected("max_days_since_renovate_activity")

    def test_valid_record_with_zero_apps(self):
        self.write_record()
        result = self.run_check("--check-record")
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertNotIn("SKIP", output)

    def test_valid_record_with_concrete_app(self):
        self.state["app_repos"] = [APP]
        self.write_record()
        result = self.run_check("--check-record")
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertNotIn("SKIP", output)

    def test_instance_checks_pinned_record_before_accessing_fleet(self):
        workflow = MACHINE / "server-files/.github/workflows/update-pipeline-freshness.yml"
        job = yaml.safe_load(workflow.read_text())["jobs"]["update-pipeline-freshness"]
        self.assertIn("backbar-dev/theatre", job["if"])
        steps = job["steps"]
        pos = {step["id"]: i for i, step in enumerate(steps) if "id" in step}
        self.assertLess(pos["record"], pos["app"])
        self.assertEqual(steps[-1]["if"], "failure() && steps.check.outputs.drift == 'true'")
        record = steps[pos["record"]]
        self.assertFalse(record.get("continue-on-error", False))
        run = record["run"]
        self.assertLess(run.index("git submodule update --init -- scaffold"),
                        run.index("bash scripts/check-update-pipeline.sh --check-record"))
        self.assertNotIn("steps.record.outputs.ready", workflow.read_text())

    def install_gh_stub(self):
        binaries = self.root / "bin"
        for command in ("tr", "grep"):
            (binaries / command).symlink_to(shutil.which(command))
        stub = binaries / "gh"
        stub.write_text(
            r"""#!/usr/bin/env python3
from datetime import datetime, timezone
import os
from pathlib import Path
import sys

with Path("gh-requests").open("a") as requests:
    requests.write(" ".join(sys.argv[1:3]) + "\n")

verb, endpoint = sys.argv[1:3]
if verb != "api" or endpoint.endswith(os.environ.get("FIXTURE_UNREADABLE", "\0")):
    sys.exit(1)
if endpoint.endswith("/contents/renovate.json"):
    print("renovate.json")
elif endpoint.endswith("/contents/config.js"):
    if sys.argv[3:] != ["-H", "Accept: application/vnd.github.raw+json"]:
        sys.exit(1)
    print("module.exports = {}" if "FIXTURE_RUNNER_DRIFT" in os.environ else "process.env.GHCR_READ_TOKEN")
elif "/issues?" in endpoint:
    if "--paginate" not in sys.argv:
        sys.exit(1)
    # gh emits matching timestamps one per line across response pages.
    print("2000-01-01T00:00:00Z")
    if "FIXTURE_LATER_PAGE_ERROR" in os.environ:
        sys.exit(1)
    print(datetime.now(timezone.utc).isoformat())
    print("2001-01-01T00:00:00Z")
elif not endpoint.endswith("/actions/workflows"):
    sys.exit(1)
""",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        return self.root / "gh-requests"

    def test_normal_check_reads_declared_repositories(self):
        requests = self.install_gh_stub()
        for apps in ([], [APP]):
            with self.subTest(apps=apps):
                requests.write_text("", encoding="utf-8")
                self.state["app_repos"] = apps
                self.write_record()
                result = self.run_check()
                output = result.stdout + result.stderr
                self.assertEqual(result.returncode, 0, output)
                self.assertNotIn("SKIP", output)
                expected = [f"api repos/{self.state['renovate_runner_repo']}/contents/config.js"]
                for repo in [REPOSITORY, *(app["repo"] for app in apps)]:
                    expected.extend([
                        f"api repos/{repo}/contents/renovate.json",
                        f"api repos/{repo}/actions/workflows",
                        f"api repos/{repo}/issues?creator=fixture-fleet%5Bbot%5D&state=open&per_page=100",
                    ])
                self.assertCountEqual(requests.read_text(encoding="utf-8").splitlines(), expected)

    def test_normal_check_rejects_unfilled_record_before_gh(self):
        requests = self.install_gh_stub()
        self.state["renovate_runner_repo"] = "<owner>/renovate-runner"
        self.write_record()
        result = self.run_check()
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("renovate_runner_repo", output)
        self.assertFalse(requests.exists())


    def test_unreadable_resources_are_partial(self):
        self.install_gh_stub()
        self.write_record()
        for endpoint in ("/contents/config.js", "/actions/workflows", "&per_page=100"):
            with self.subTest(endpoint=endpoint):
                self.env["FIXTURE_UNREADABLE"] = endpoint
                result = self.run_check()
                output = result.stdout + result.stderr
                self.assertIn("SKIP", output)
                self.assertNotIn("DRIFT", output)
                self.assertEqual(result.returncode, 2, output)
                self.assertFalse((self.root / "output").exists())

    def test_later_dashboard_page_failure_is_partial(self):
        self.install_gh_stub()
        self.write_record()
        self.env["FIXTURE_LATER_PAGE_ERROR"] = "1"
        result = self.run_check()
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 2, output)
        self.assertIn("SKIP", output)
        self.assertNotIn("DRIFT", output)

    def test_confirmed_drift_takes_precedence_over_partial_verification(self):
        self.install_gh_stub()
        self.write_record()
        self.env["FIXTURE_UNREADABLE"] = "/actions/workflows"
        self.env["FIXTURE_RUNNER_DRIFT"] = "1"
        result = self.run_check()
        output = result.stdout + result.stderr
        self.assertIn("SKIP", output)
        self.assertIn("DRIFT", output)
        self.assertEqual(result.returncode, 1, output)
        self.assertEqual((self.root / "output").read_text(), "drift=true\n")


if __name__ == "__main__":
    unittest.main()
