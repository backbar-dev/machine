"""Exercise the server smoke command's port selection before it starts containers."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "server/ci-compose-smoke-test.sh"


class ComposeSmokePorts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        tools = self.root / "bin"
        tools.mkdir()
        docker = tools / "docker"
        docker.write_text("#!/bin/sh\ntouch docker-called\n")
        docker.chmod(0o755)
        self.env = {"PATH": f"{tools}{os.pathsep}{os.defpath}", "SERVER_ROOT": str(self.root),
                    "TMPDIR": str(self.root)}

        # Stop at the first route render after the smoke override is written.
        renderer = self.root / "scaffold/docker/render-caddy-routes.sh"
        renderer.parent.mkdir(parents=True)
        renderer.write_text(
            'if [ -f docker-compose.ci.override.yml ]; then\n'
            '  cp docker-compose.ci.override.yml captured-override\n'
            '  echo "$COMPOSE_PROJECT_NAME" > captured-project\n'
            '  exit 23\n'
            'fi\n'
        )

    def run_smoke(self, **overrides):
        return subprocess.run(
            ["bash", str(SCRIPT)], cwd=self.root, env={**self.env, **overrides},
            text=True, capture_output=True, check=False,
        )

    def test_mappings(self):
        for overrides, http, https in [
            ({}, "18080", "18443"),
            ({"CI_SMOKE_HTTP_PORT": "28080"}, "28080", "18443"),
            ({"CI_SMOKE_HTTPS_PORT": "28443"}, "18080", "28443"),
            ({"CI_SMOKE_HTTP_PORT": "00001", "CI_SMOKE_HTTPS_PORT": "65535"}, "1", "65535"),
        ]:
            with self.subTest(overrides=overrides):
                result = self.run_smoke(**overrides)
                self.assertEqual(result.returncode, 23, result.stderr)
                mappings = [
                    line.strip() for line in (self.root / "captured-override").read_text().splitlines()
                    if line.strip().startswith("- ")
                ]
                self.assertEqual(mappings, [f'- "{http}:80"', f'- "{https}:443"', f'- "{https}:443/udp"'])

    def test_existing_work_stops_before_cleanup(self):
        for name in (".env", "docker-compose.override.yml", "docker-compose.ci.override.yml",
                     "docker-compose.rehearsal.yml", "apps/ci-smoke"):
            with self.subTest(name=name):
                path = self.root / name
                if name == "apps/ci-smoke":
                    path.mkdir(parents=True)
                    path = path / "keep"
                path.write_text("local work")
                result = self.run_smoke()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(name, result.stderr)
                self.assertEqual(path.read_text(), "local work")
                self.assertFalse((self.root / "docker-called").exists())
                self.assertFalse((self.root / "captured-override").exists())
                path.unlink()

    def test_smoke_uses_its_own_project(self):
        projects = set()
        for _ in range(2):
            result = self.run_smoke(COMPOSE_PROJECT_NAME="operator")
            self.assertEqual(result.returncode, 23, result.stderr)
            project = (self.root / "captured-project").read_text().strip()
            self.assertRegex(project, r"^ci-smoke-[a-z0-9]+$")
            projects.add(project)
        self.assertEqual(len(projects), 2)
        self.assertFalse((self.root / "docker-called").exists())

    def test_invalid_values_fail_before_setup(self):
        marker = self.root / ".env"
        marker.write_text("existing fixture\n")
        invalid = [
            {"CI_SMOKE_HTTP_PORT": value} for value in ("", "0", "-1", "65536", "123456", "1.5", "abc")
        ] + [
            {"CI_SMOKE_HTTPS_PORT": "no"}, {"CI_SMOKE_HTTP_PORT": "18443"},
            {"CI_SMOKE_HTTP_PORT": "18000", "CI_SMOKE_HTTPS_PORT": "018000"},
        ]
        for overrides in invalid:
            with self.subTest(overrides=overrides):
                result = self.run_smoke(**overrides)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("CI_SMOKE_", result.stderr)
                self.assertFalse((self.root / "docker-called").exists())
                self.assertEqual(marker.read_text(), "existing fixture\n")


if __name__ == "__main__":
    unittest.main()
