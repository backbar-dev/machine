#!/usr/bin/env python3
"""Resolve the server's Compose project as old and new deploys would, without a daemon."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT / "ansible/roles/deploy-user/files/vps-compose-project"


class CaddyLimit(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name).resolve()
        self.scaffold = self.project / "scaffold/docker"
        self.scaffold.mkdir(parents=True)
        shutil.copy(ROOT / "docker/caddy.base.yml", self.scaffold)
        self.marker = self.scaffold / "caddy.host.yml"
        # Only presence opts this release in. Its contents have no authority.
        self.marker.write_text("invalid: [\n")
        self.host = self.project / "installed.yml"
        shutil.copy(ROOT / "docker/caddy.host.yml", self.host)
        self.meminfo = self.project / "meminfo"
        self.isolated = self.project / "restore-isolated"
        self.launcher = self.project / "launcher"
        self.launcher.write_text(LAUNCHER.read_text()
                                 .replace('"/etc/vps-scaffold"', repr(str(self.project)))
                                 .replace('"/usr/bin/docker"', repr(shutil.which("docker")))
                                 .replace('Path("/proc/meminfo")', f"Path({str(self.meminfo)!r})")
                                 .replace('"/usr/local/lib/vps-scaffold/caddy.host.yml"', repr(str(self.host))))
        self.compose = self.project / "docker-compose.yml"
        self.compose.write_text("include: [scaffold/docker/caddy.base.yml, networks.yml]\n")
        (self.project / "networks.yml").write_text("services: {caddy: {networks: [web]}}\nnetworks: {web: {}}\n")
        (self.project / ".env").write_text("DOMAIN=domain.test\nVPS_CADDY_MEM_LIMIT=16g\n")
        self.env = {**os.environ, "VPS_CADDY_MEM_LIMIT": "8g", "COMPOSE_PROJECT_NAME": "deploy"}

    def config(self, mib=None, *, legacy=False, checkout=False):
        self.meminfo.write_text("" if mib is None else f"MemTotal: {mib * 1024} kB\n")
        args = [] if legacy else ["python3", "-I", str(self.launcher),
                                  *(["--checkout-overrides"] if checkout else []), str(self.project)]
        return subprocess.check_output([*args, "docker", "compose", "config", "--format", "json"],
                                       cwd=self.project, env=self.env)

    def test_a_release_is_always_the_stack_named_deploy(self):
        """The live stack is a link to a folder named after its commit, and a
        caller that names no project must not make a second stack of it."""
        releases, link = self.project / "deploy-releases", self.project / "deploy"
        commit = "7dba6facf08a0807040e2f7a7650054b42c5c3d7"
        shutil.copytree(self.project, releases / commit, ignore=shutil.ignore_patterns("deploy-releases"))
        link.symlink_to(releases / commit)
        self.launcher.write_text(self.launcher.read_text().replace('"/opt/deploy-releases"', repr(str(releases))))
        self.meminfo.write_text("MemTotal: 4194304 kB\n")
        config = ["docker", "compose", "config", "--format", "json"]

        def name(argv, cwd, **env):
            env = {k: v for k, v in os.environ.items() if k != "COMPOSE_PROJECT_NAME"} | env
            return json.loads(subprocess.check_output(argv, cwd=cwd, env=env))["name"]
        launch = ["python3", "-I", str(self.launcher)]
        self.assertEqual(name(config, link), commit)  # what Compose does by itself
        for stack in (link, releases / commit):
            self.assertEqual(name([*launch, str(stack), *config], stack), "deploy")
        self.assertEqual(name([*launch, str(link), *config], link, COMPOSE_PROJECT_NAME="own"), "deploy")
        # A checkout, the older layout, keeps the name that Compose gives it.
        for args in ([], ["--checkout-overrides"]):
            self.assertEqual(name([*launch, *args, str(self.project), *config], self.project), name(config, self.project))
        main_file = self.project / "docker-compose.yml"
        main_file.write_text("name: chosen\n" + main_file.read_text())
        for args in ([], ["--checkout-overrides"]):
            self.assertEqual(name([*launch, *args, str(self.project), *config], self.project), "chosen")

    @staticmethod
    def memory(config):
        return int(json.loads(config)["services"]["caddy"]["mem_limit"]) // 1048576

    def test_only_the_host_chooses_recovery_tls(self):
        def setting(mib, checkout=False):
            return json.loads(self.config(mib, checkout=checkout))["services"]["caddy"]["environment"]["VPS_RESTORE_LOCAL_TLS"]

        with (self.project / ".env").open("a") as env:
            env.write("VPS_RESTORE_LOCAL_TLS=1\n")
        for mib in (956, 4096):
            self.assertEqual(setting(mib), "0")
            self.isolated.touch()
            self.assertEqual(setting(mib), "1")
            self.assertEqual(setting(mib, checkout=True), "0")
            self.isolated.unlink()
            self.assertEqual(setting(mib), "0")
            # A new server that waits for its DNS records asks for no public certificate.
            waiting = self.project / "dns-waiting"
            waiting.touch()
            self.assertEqual(setting(mib), "1")
            self.assertEqual(setting(mib, checkout=True), "0")
            waiting.unlink()

    def test_thresholds_and_project_networks(self):
        baseline = self.config(legacy=True)
        self.assertEqual(self.memory(baseline), 256)
        for mib, expected in [(100, 256), (956, 382), (1799, 384), (1800, 256), (1967, 256), (None, 256)]:
            with self.subTest(mib=mib):
                config = self.config(mib)
                self.assertEqual(self.memory(config), expected)
                normalized = json.loads(config)
                normalized["services"]["caddy"]["mem_limit"] = str(256 * 1048576)
                self.assertEqual(normalized, json.loads(baseline))
                if mib in (1800, 1967, None):
                    self.assertEqual(config, baseline)

    def test_project_env_alone_cannot_choose_limit(self):
        self.env.pop("VPS_CADDY_MEM_LIMIT")
        self.assertEqual(self.memory(self.config(legacy=True)), 256)
        self.assertEqual(self.memory(self.config(956)), 382)

    def test_rollback_to_release_before_host_sizing(self):
        self.assertEqual(self.memory(self.config(956)), 382)
        self.marker.unlink()
        self.assertEqual(self.config(956), self.config(legacy=True))

    def test_checkout_keeps_auto_override_and_custom_file_set(self):
        override = self.project / "docker-compose.override.yml"
        override.write_text("services: {caddy: {hostname: from-checkout, mem_limit: 512m}}\n")
        for custom in (False, True):
            if custom:
                override.rename(self.project / "custom.yml")
                with (self.project / ".env").open("a") as out:
                    out.write("COMPOSE_PATH_SEPARATOR=|\nCOMPOSE_FILE='docker-compose.yml|custom.yml'\n")
            with self.subTest(custom=custom):
                baseline = self.config(legacy=True)
                self.assertEqual(self.config(1800, checkout=True), baseline)
                result = json.loads(self.config(956, checkout=True))
                self.assertEqual(result["services"]["caddy"]["hostname"], "from-checkout")
                self.assertEqual(int(result["services"]["caddy"]["mem_limit"]), 382 * 1048576)

    def test_disabled_caddy(self):
        self.compose.write_text("services: {other: {image: scratch}}\n")
        self.assertEqual(self.config(956), self.config(legacy=True))


if __name__ == "__main__":
    unittest.main()
