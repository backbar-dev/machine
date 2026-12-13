#!/usr/bin/env python3
"""Dedicated runner ring selection against local Git repositories, without network access."""
import json
import os
import runpy
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
CHECK = ROOT / "scripts/server/check-renovate-config.py"
MACHINE = "backbar-dev/machine"
URL = f"https://github.com/{MACHINE}"
CALLERS = (".github/workflows/ci.yml", ".github/workflows/secret-scan.yml")
TAGS = ("v2026.01.01", "v2026.01.02", "v2026.01.03")


class RingTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.up = root / "machine"
        self.server = root / "server"
        self.scaffold = self.server / "scaffold"
        self.config = self.server / "renovate.json5"
        self.env = {**os.environ, "GIT_CONFIG_GLOBAL": str(root / "gitconfig"),
                    "GIT_CONFIG_NOSYSTEM": "1", "GIT_ALLOW_PROTOCOL": "file",
                    "GIT_AUTHOR_NAME": "Fixture", "GIT_COMMITTER_NAME": "Fixture",
                    "GIT_AUTHOR_EMAIL": "fixture@example.org", "GIT_COMMITTER_EMAIL": "fixture@example.org"}
        self.env.pop("SCAFFOLD_BASE_COMMIT", None)
        self.env["SERVER_ROOT"] = str(self.server)
        self.up.mkdir()
        self.server.mkdir()
        self.git(self.up, "config", "--global", f"url.{self.up.as_uri()}.insteadOf", URL)
        self.git(self.up, "init", "-qb", "main")
        shutil.copytree(ROOT / "renovate", self.up / "renovate")
        shutil.copytree(ROOT / "server-files", self.up / "server-files")
        shutil.copytree(ROOT / "scripts/server", self.up / "scripts/server")
        self.commits = []
        for tag in TAGS:
            (self.up / "server-files/scripts/server-push").write_text(f"# shared file for {tag}\n")
            self.git(self.up, "add", ".")
            self.git(self.up, "commit", "-qm", tag)
            self.git(self.up, "tag", "-a", tag, "-m", tag)
            self.commits.append(self.git(self.up, "rev-parse", "HEAD"))
        self.git(self.up, "branch", "ring-3", self.commits[1])
        self.git(self.server, "init", "-qb", "main")
        self.git(self.server, "submodule", "add", "-b", "ring-3", URL, "scaffold")
        self.git(self.scaffold, "checkout", "-q", self.commits[0])
        self.write_config()
        self.git(self.server, "add", ".")
        self.git(self.server, "commit", "-qm", "server at old release")

    def git(self, cwd, *args):
        p = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, env=self.env)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip()

    def write_config(self, **options):
        refs = [f"github>{MACHINE}//renovate/{name}.json5#{TAGS[0]}" for name in ("server", "server-ring")]
        self.config.write_text(json.dumps({"extends": refs, **options}))

    def check(self, *args, ok=True, shell=False):
        cmd = ["bash", self.scaffold / "scripts/server/check-server-files.sh"] if shell else [
            sys.executable, "-I", CHECK, "renovate.json5", "--scaffold-dir", "scaffold",
            "--bumped-workflow", CALLERS[0], "--bumped-workflow", CALLERS[1]]
        p = subprocess.run([*cmd, *args], cwd=self.server, env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode == 0, ok, p.stdout + p.stderr)
        return p.stdout + p.stderr

    def test_forward_update_real_fix_and_recheck(self):
        self.git(self.scaffold, "checkout", "-q", self.commits[1])
        self.assertIn("staged scaffold gitlink", self.check(ok=False))
        self.check("--fix", shell=True)
        for caller in CALLERS:
            self.assertIn("@" + self.commits[1], (self.server / caller).read_text())
        self.assertEqual(self.config.read_text().count("#" + TAGS[1]), 2)
        self.assertEqual((self.server / "scripts/server-push").read_bytes(),
                         (self.scaffold / "server-files/scripts/server-push").read_bytes())
        self.git(self.server, "add", ".")
        self.check(shell=True)
        self.git(self.up, "branch", "-f", "ring-3", self.commits[2])
        self.check("--fix", shell=True)
        self.assertEqual(self.git(self.server, "diff", "--name-only"), "")
        caller = self.server / CALLERS[1]
        caller.write_text(caller.read_text().replace(self.commits[1], self.commits[2]))
        self.assertIn("its scaffold ref is not the submodule commit", self.check(shell=True, ok=False))

    def test_server_push_staged_export_checks_the_real_base(self):
        self.git(self.scaffold, "checkout", "-q", self.commits[1])
        self.check("--fix", shell=True)
        self.git(self.server, "add", ".")
        tool = runpy.run_path(str(ROOT / "scripts/server/server-push"))
        with tempfile.TemporaryDirectory() as export, patch.dict(os.environ, self.env):
            repo = tool["Repo"](str(self.server))
            base = tool["export_tree"](repo, self.git(self.server, "write-tree"), self.commits[1],
                                       self.git(self.server, "rev-parse", "HEAD"), export)
            self.assertEqual(self.git(export, "ls-tree", base, "scaffold").split()[2], self.commits[0])
            self.server = Path(export)
            self.scaffold = self.server / "scaffold"
            self.env.update(SERVER_ROOT=export, SCAFFOLD_BASE_COMMIT=base)
            self.check(shell=True)

    def test_rejects_target_past_ring_and_backward_from_server_base(self):
        self.git(self.scaffold, "checkout", "-q", self.commits[2])
        self.assertIn("not on ring-3", self.check("--fix", ok=False))
        self.git(self.scaffold, "checkout", "-q", self.commits[1])
        self.git(self.server, "add", "scaffold")
        self.git(self.server, "commit", "-qm", "base already at ring")
        self.env["SCAFFOLD_BASE_COMMIT"] = self.git(self.server, "rev-parse", "HEAD")
        self.git(self.scaffold, "checkout", "-q", self.commits[0])
        self.git(self.server, "add", "scaffold")
        self.git(self.server, "commit", "-qm", "candidate moves backwards")
        self.assertIn("backward or sideways", self.check(ok=False))

    def test_missing_remote_tag_even_when_cached(self):
        self.git(self.scaffold, "checkout", "-q", self.commits[1])
        self.git(self.up, "tag", "-d", TAGS[1])
        self.assertEqual(self.git(self.scaffold, "tag", "-l", TAGS[1]), TAGS[1])
        before = self.config.read_bytes()
        self.assertIn("no exact Machine release tag", self.check("--fix", shell=True, ok=False))
        self.assertEqual(before, self.config.read_bytes())

    def test_policy_rejects_partial_task_or_conflicting_overrides(self):
        cases = (
            ({"git-submodules": {"enabled": False}}, "enable the scaffold git-submodules"),
            ({"enabledManagers": ["docker-compose"]}, "enable the scaffold git-submodules"),
            ({"enabledManagers": ["git-submodules"]}, "enable the custom.regex"),
            ({"regex": {"enabled": False}}, "enable the custom.regex"),
            ({"custom.regex": {"enabled": False}}, "enable the custom.regex"),
            ({"packageRules": [{"matchManagers": ["custom.regex"], "enabled": False}]}, "ordinary custom.regex"),
            ({"packageRules": [{"matchManagers": ["github-actions"], "enabled": False}]}, "ordinary github-actions"),
            ({"packageRules": [{"matchManagers": ["docker-compose"], "enabled": False}]}, "ordinary docker-compose"),
            ({"packageRules": [{"matchManagers": ["github-actions"], "matchDepNames": [MACHINE],
                                "enabled": True}]}, "gitlink alone"),
            ({"packageRules": [{"matchManagers": ["custom.regex"], "matchDatasources": ["git-refs"],
                                 "matchFileNames": [".github/workflows/{ci,secret-scan}.yml"],
                                 "enabled": True}]}, "cannot verify"),
            ({"packageRules": [{"matchManagers": ["custom.regex"], "matchDatasources": ["git-refs"],
                                 "matchDepNames": ["/vps-base-template/"], "enabled": True}]}, "cannot verify"),
            ({"packageRules": [{"matchManagers": ["custom.regex"], "matchDatasources": ["git-refs"],
                                 "matchFileNames": ["!Dockerfile"], "enabled": True}]}, "gitlink alone"),
            ({"packageRules": [{"matchManagers": ["custom.regex"], "matchDatasources": ["git-refs"],
                                 "matchFileNames": ["!*"], "enabled": True}]}, "gitlink alone"),
            ({"ignorePaths": [".gitmodules"]}, "enable the scaffold git-submodules"),
            ({"ignorePaths": ["modules"]}, "leave .gitmodules visible"),
            ({"includePaths": ["apps/**"]}, "leave .gitmodules visible"),
            ({"git-submodules": {"includePaths": [".GITMODULES"]}}, "leave .gitmodules visible"),
            ({"packageRules": [{"matchDepNames": ["scaffold"], "postUpgradeTasks": {
                "commands": ["different"], "executionMode": "branch", "fileFilters": ["**/*"]}}]}, "verified"),
            ({"packageRules": [{"matchManagers": ["git-submodules"],
                 "postUpgradeTasks": {"fileFilters": ["renovate.json5"]}}]}, "complete fileFilters"),
            ({"packageRules": [{"matchPackageNames": [URL], "enabled": False}]}, "verified"),
            ({"packageRules": [{"matchDepNames": [MACHINE], "enabled": True}]}, "gitlink alone"),
            ({"packageRules": [{"matchManagers": ["git-submodules"], "matchCurrentValue": "ring-3",
                                 "enabled": False}]}, "cannot verify"),
        )
        for config, expected in cases:
            with self.subTest(config=config):
                self.write_config(**config)
                self.assertIn(expected, self.check("--fix", ok=False))

    def test_overlay_is_scoped_to_machine_dependencies(self):
        checker = runpy.run_path(str(CHECK))
        read = lambda name: json.loads(checker["strip_json5"]((ROOT / "renovate" / name).read_text()))
        base = read("server.json5")["packageRules"]
        overlay = read("server-ring.json5")["packageRules"]
        for query in (
                ("custom.regex", "docker", CALLERS[0], "digest", "example/scanner", "example/scanner"),
                ("github-actions", "github-tags", ".github/workflows/test.yml", "patch", "actions/checkout", "actions/checkout"),
                ("docker-compose", "docker", "apps/auth/docker-compose.yml", "digest",
                 "ghcr.io/backbar-dev/interlock", "ghcr.io/backbar-dev/interlock")):
            original = checker["ring_settings"](base, *query)
            self.assertEqual(checker["ring_settings"](base + overlay, *query), original)

    def test_explicit_supported_branch_and_release_preset_pair(self):
        for branch in ("main", "ring-2", "."):
            self.git(self.server, "config", "--file", ".gitmodules", "submodule.scaffold.branch", branch)
            self.assertIn("explicit scaffold branch", self.check(ok=False))
        self.git(self.up, "branch", "ring-7", self.commits[0])
        self.git(self.server, "config", "--file", ".gitmodules", "submodule.scaffold.branch", "ring-7")
        self.check()
        self.write_config(packageRules=[{"matchManagers": ["docker-compose"], "matchPackageNames": ["postgres"],
                                         "enabled": False}])
        self.check()
        self.write_config(extends=[f"github>{MACHINE}//renovate/server.json5#{TAGS[0]}"])
        self.assertIn("followed by server-ring", self.check(ok=False))


if __name__ == "__main__":
    unittest.main()
