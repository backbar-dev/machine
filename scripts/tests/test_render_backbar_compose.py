#!/usr/bin/env python3
"""Tests for scripts/server/render-backbar-compose.py, which writes a copy's
compose file and .env.example from its backbar.yaml and backbar-decisions.yaml.

    python3 scripts/tests/test_render_backbar_compose.py

The valid pairs in spec/backbar-yaml/v1/examples/ are the fixtures, copied
into a throwaway server repo. When docker is on PATH, the rendered stack is
also resolved with docker compose config, which shows that a service's
${NAME} is filled from the copy's own .env and reaches that service alone.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
EXAMPLES = REPO / "spec" / "backbar-yaml" / "v1" / "examples" / "valid"
RENDER = REPO / "scripts" / "server" / "render-backbar-compose.py"
PAIRS = ("complete", "services", "third-party", "third-party-public", "cards", "webhooks", "network-readers", "browser")


def yaml_load(text):
    import yaml
    return yaml.safe_load(text)


class Render(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        # The copies the examples' framing grants name.
        # The server's data class: copies above none need it (A8).
        (self.root / "ansible").mkdir()
        (self.root / "ansible" / "inventory.yml").write_text("all:\n  vars:\n    provision_data_class: health\n")
        for other in ("frontdesk", "wardboard"):
            (self.root / "apps" / other).mkdir(parents=True)
            (self.root / "apps" / other / "docker-compose.yml").write_text("services: {}\n")

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, name, edit=None):
        d = self.root / "apps" / name
        d.mkdir(parents=True, exist_ok=True)
        decl = (EXAMPLES / f"{name}.backbar.yaml").read_text()
        if edit:
            decl = edit(decl)
        (d / "backbar.yaml").write_text(decl)
        shutil.copy(EXAMPLES / f"{name}.backbar-decisions.yaml", d / "backbar-decisions.yaml")
        return d

    def run_render(self, *args):
        return subprocess.run([sys.executable, str(RENDER), "--root", str(self.root), *args],
                              capture_output=True, text=True)

    def compose(self, name):
        return yaml_load((self.root / "apps" / name / "docker-compose.yml").read_text())

    def test_every_valid_pair_renders_with_the_hardening_on_every_container(self):
        for name in PAIRS:
            self.add(name)
        r = self.run_render()
        self.assertEqual(r.returncode, 0, r.stderr)
        for name in PAIRS:
            with self.subTest(copy=name):
                c = self.compose(name)
                self.assertIn(name, c["services"])
                for svc, body in c["services"].items():
                    self.assertEqual(body["user"], "65532:65532", svc)
                    self.assertEqual(body["cap_drop"], ["ALL"], svc)
                    self.assertEqual(body["security_opt"], ["no-new-privileges:true"], svc)
                    self.assertIs(body["read_only"], True, svc)
                    self.assertIn("mem_limit", body)
                    self.assertEqual(body["pids_limit"], 128)
                    self.assertNotIn("ports", body)
                    self.assertRegex(body["image"], r"@sha256:[0-9a-f]{64}$")
                    for v in body.get("volumes", []):
                        self.assertTrue(v["volume"]["nocopy"], svc)
                        self.assertTrue(v["source"].startswith(name + "_"), v)
                text = (self.root / "apps" / name / "docker-compose.yml").read_text()
                self.assertIn("# scaffold-app-uid -- ", text)
                self.assertRegex(text, r"(?m)^# scaffold-data: (none|personal|health) -- \S")

    def test_the_complete_example(self):
        self.add("complete")
        self.assertEqual(self.run_render().returncode, 0)
        web = self.compose("complete")["services"]["complete"]
        self.assertEqual(web["mem_limit"], "512m")
        # A memory size passes to Docker unchanged, as binary units (A2.6).
        self.assertEqual(web["tmpfs"], ["/tmp:size=64m"])
        # A setting's default is its value when the copy's .env sets none.
        self.assertEqual(web["environment"]["REPORT_FOOTER"], "${REPORT_FOOTER:-Printed by the equipment store}")
        self.assertEqual([v["target"] for v in web["volumes"]], ["/data", "/uploads"])
        self.assertEqual(web["environment"]["PUBLIC_URL"], "https://requests-north.${DOMAIN}")
        self.assertEqual(web["environment"]["PORT"], "8080")
        self.assertIn("SIGN_OUT_URL", web["environment"])
        self.assertEqual(web["labels"]["vps-scaffold.deploy.migration"], "compatible")
        self.assertEqual(web["cgroup_parent"], "vps-noswap.slice")
        self.assertNotIn("networks", web)
        text = (self.root / "apps" / "complete" / "docker-compose.yml").read_text()
        self.assertIn("# scaffold-egress: api.bom.gov.au -- the forecast", text)
        env = (self.root / "apps" / "complete" / ".env.example").read_text()
        self.assertIn("\nSECRET_KEY=\n", env)
        self.assertIn("\nSMTP_HOST=\n", env)

    def test_services_share_a_private_network_and_only_the_database_takes_its_setting(self):
        self.add("services")
        self.assertEqual(self.run_render().returncode, 0)
        c = self.compose("services")
        web, db, nightly = (c["services"][s] for s in ("services", "services--db", "services--nightly"))
        self.assertEqual(web["networks"], ["services_private"])
        self.assertEqual(db["networks"]["services_private"]["aliases"], ["db"])
        self.assertEqual(nightly["networks"]["services_private"]["aliases"], ["nightly"])
        self.assertIs(c["networks"]["services_private"]["internal"], True)
        self.assertEqual(db["environment"], {"POSTGRES_DB": "audits", "POSTGRES_PASSWORD": "${DATABASE_PASSWORD}"})
        self.assertNotIn("env_file", db)
        self.assertEqual(db["image"], "postgres:16-alpine@sha256:"
                         "03108ec8c8b3dae112df9d3b807246ab57a4dcd2c67dbf7ded43d2da7dae33cf")
        self.assertEqual(db["tmpfs"], ["/var/run/postgresql:size=64m", "/tmp:size=64m"])
        # Every container has a health check: pg_isready for postgres, and
        # each other service's own (A5).
        self.assertEqual(db["healthcheck"]["test"], ["CMD", "pg_isready", "-q", "-h", "127.0.0.1"])
        self.assertEqual(nightly["healthcheck"]["test"], ["CMD", "/app/nightly-mail", "--check"])
        for body in c["services"].values():
            self.assertNotIn("ports", body)
        # A service on the app's image mounts the app's storage and settings.
        self.assertEqual(nightly["image"], web["image"])
        self.assertEqual(nightly["volumes"], web["volumes"])
        self.assertEqual(nightly["env_file"], web["env_file"])
        self.assertEqual(nightly["command"], ["/app/nightly-mail"])

    def test_a_service_on_the_apps_image_takes_the_apps_outbound(self):
        d = self.add("services", lambda s: s.replace("email: {", 'outbound: [{ host: api.example.org }]\nemail: {'))
        dec = d / "backbar-decisions.yaml"
        dec.write_text(dec.read_text().replace("grants:\n", 'grants:\n  outbound: [{ host: api.example.org, why: "x" }]\n'))
        r = self.run_render()
        self.assertEqual(r.returncode, 0, r.stderr)
        text = (d / "docker-compose.yml").read_text()
        self.assertIn("# scaffold-egress-services: services--nightly -- ", text)

    def test_a_third_party_product(self):
        self.add("third-party")
        self.add("third-party-public")
        self.assertEqual(self.run_render().returncode, 0)
        web = self.compose("third-party")["services"]["third-party"]
        self.assertEqual(web["entrypoint"], ["/usr/bin/entrypoint"])
        self.assertEqual(web["cgroup_parent"], "vps-batch.slice")
        self.assertEqual(web["labels"]["vps-scaffold.deploy.strategy"], "blue-green")
        self.assertEqual(web["labels"]["vps-scaffold.deploy.readiness"], "/api/healthz")
        self.assertEqual(web["environment"]["GITEA__SECURITY__REVERSE_PROXY_AUTHENTICATION_USER"], "Remote-User")
        text = (self.root / "apps" / "third-party-public" / "docker-compose.yml").read_text()
        self.assertIn("# scaffold-egress-open -- the product reads many outside data sources", text)
        self.assertNotIn("SIGN_OUT_URL", self.compose("third-party-public")["services"]["third-party-public"]["environment"])

    def test_a_dollar_in_a_value_reaches_the_container_as_written(self):
        self.add("third-party", lambda s: s.replace('GITEA__SERVICE__ENABLE_REVERSE_PROXY_AUTHENTICATION: "true"',
                                                    'GITEA__SERVICE__ENABLE_REVERSE_PROXY_AUTHENTICATION: "a$b"'))
        self.assertEqual(self.run_render().returncode, 0)
        text = (self.root / "apps" / "third-party" / "docker-compose.yml").read_text()
        self.assertIn('"a$$b"', text)

    def test_a_copy_without_a_health_command_is_refused(self):
        d = self.root / "apps" / "minimal"
        d.mkdir()
        text = (EXAMPLES / "minimal.backbar.yaml").read_text()
        (d / "backbar.yaml").write_text(re.sub(r"(?m)^  health: .*\n", "", text))
        (d / "backbar-decisions.yaml").write_text(
            "backbar-decisions: 1\nimage: ghcr.io/example-org/minimal:main@sha256:" + "a" * 64 + "\n")
        r = self.run_render("minimal")
        self.assertEqual(r.returncode, 1)
        self.assertIn("'health' is required", r.stderr)
        self.assertFalse((d / "docker-compose.yml").exists())

    def test_a_copy_that_fails_its_checks_is_not_rendered(self):
        d = self.add("complete")
        (d / "backbar-decisions.yaml").write_text(
            (d / "backbar-decisions.yaml").read_text().replace("  email:     { why: \"tells a requester the request was answered\" }\n", ""))
        r = self.run_render()
        self.assertEqual(r.returncode, 1)
        self.assertIn("asks for email", r.stderr)
        self.assertFalse((d / "docker-compose.yml").exists())

    def test_check_finds_a_hand_edit_and_a_second_render_changes_nothing(self):
        self.add("services")
        self.assertEqual(self.run_render().returncode, 0)
        self.assertEqual(self.run_render("--check").returncode, 0)
        again = self.run_render()
        self.assertNotIn("wrote", again.stdout)
        path = self.root / "apps" / "services" / "docker-compose.yml"
        path.write_text(path.read_text().replace("mem_limit: 256m", "mem_limit: 2g", 1))
        r = self.run_render("--check")
        self.assertEqual(r.returncode, 1)
        self.assertIn("differs from what backbar.yaml", r.stderr)

    @unittest.skipUnless(shutil.which("docker"), "docker is not on PATH")
    def test_compose_fills_a_services_setting_from_the_copys_own_env(self):
        self.add("services")
        self.assertEqual(self.run_render().returncode, 0)
        (self.root / ".env").write_text("DOMAIN=example.org\n")
        (self.root / "apps" / "services" / ".env").write_text("DATABASE_PASSWORD=from-the-copy\nREPORT_FOOTER=x\n")
        (self.root / "docker-compose.yml").write_text("include:\n  - apps/services/docker-compose.yml\n")
        r = subprocess.run(["docker", "compose", "-p", "t", "config", "--format", "json"], cwd=self.root,
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        cfg = json.loads(r.stdout)
        self.assertEqual(cfg["services"]["services--db"]["environment"], {"POSTGRES_DB": "audits", "POSTGRES_PASSWORD": "from-the-copy"})
        self.assertNotIn("DATABASE_PASSWORD", cfg["services"]["services--db"]["environment"])
        self.assertEqual(cfg["services"]["services"]["environment"]["PUBLIC_URL"], "https://audits.example.org")
        self.assertEqual(cfg["services"]["services"]["environment"]["DATABASE_PASSWORD"], "from-the-copy")


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=1).result
    sys.exit(0 if result.wasSuccessful() else 1)
