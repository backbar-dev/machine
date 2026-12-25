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
import os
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
PAIRS = ("complete", "services", "third-party", "third-party-public", "card-role-pages", "kuma", "redis-cache-unbacked", "webhooks", "network-readers", "browser")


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

    def add(self, name, edit=None, edit_decisions=None):
        d = self.root / "apps" / name
        d.mkdir(parents=True, exist_ok=True)
        decl = (EXAMPLES / f"{name}.backbar.yaml").read_text()
        if edit:
            decl = edit(decl)
        (d / "backbar.yaml").write_text(decl)
        dec = (EXAMPLES / f"{name}.backbar-decisions.yaml").read_text()
        if edit_decisions:
            dec = edit_decisions(dec)
        (d / "backbar-decisions.yaml").write_text(dec)
        return d

    # MongoDB that starts as root and steps down to its own user, granted.
    def add_mongo_root(self, relax="relax: [root]\n    capabilities: [CHOWN, SETUID, SETGID]",
                       grant="relax: [root], capabilities: [CHOWN, SETUID, SETGID]", health=True):
        def edit(text):
            text = text.replace("    health:", f"    {relax}\n    health:", 1)
            return text if health else text.replace(
                "    health: { command: [CMD, mongosh, --quiet, --eval, \"db.adminCommand('ping')\"] }\n", "")
        return self.add("mongo-unbacked", edit,
                        lambda t: t + f"  relax: [{{ service: db, {grant}, why: \"the image steps down\" }}]\n")

    def run_render(self, *args):
        return subprocess.run([sys.executable, str(RENDER), "--root", str(self.root), *args],
                              capture_output=True, text=True)

    def compose(self, name):
        return yaml_load((self.root / "apps" / name / "docker-compose.yml").read_text())

    def test_local_publishers_only_reach_the_named_web_container(self):
        name = "local-publishers"
        folder = self.add(name, lambda t: t + (
            "services:\n  - { name: worker, image: app, command: [/app/worker], "
            "health: { command: [CMD, /app/healthcheck] } }\n"))
        r = self.run_render(name)
        self.assertEqual(r.returncode, 0, r.stderr)
        services = self.compose(name)["services"]
        self.assertNotIn("ports", services[name])
        self.assertEqual(services[name]["labels"]["vps-scaffold.deploy.strategy"], "stop-first")
        self.assertNotIn("ports", services[name + "--worker"])
        self.assertEqual(self.run_render("--check", name).returncode, 0)
        compose = folder / "docker-compose.yml"
        compose.write_text(compose.read_text().replace('    # No ports:', '    ports: ["0.0.0.0:18090:8090"]  #'))
        self.assertNotEqual(self.run_render("--check", name).returncode, 0)
        dec = folder / "backbar-decisions.yaml"
        dec.write_text(dec.read_text().split("grants:")[0])
        r = self.run_render(name)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("ports", self.compose(name)["services"][name])
        self.assertNotIn("vps-scaffold.deploy.strategy", self.compose(name)["services"][name]["labels"])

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

    def test_each_copy_has_a_proxy_subnet_of_its_own_and_is_told_the_proxys_address(self):
        (self.root / "apps" / "frontdesk" / "docker-compose.yml").write_text(
            "# scaffold-proxy-subnet: 10.232.1.0/24\nservices: {}\n")
        for name in ("complete", "services"):
            self.add(name)
        r = self.run_render()
        self.assertEqual(r.returncode, 0, r.stderr)
        got = {}
        for name in ("complete", "services"):
            text = (self.root / "apps" / name / "docker-compose.yml").read_text()
            got[name] = re.findall(r"(?m)^# scaffold-proxy-subnet: (10\.232\.\d+)\.0/24$", text)
            self.assertEqual(len(got[name]), 1, name)
            self.assertEqual(self.compose(name)["services"][name]["environment"]["BACKBAR_PROXY_ADDRESS"],
                             got[name][0] + ".2")
        self.assertEqual(sorted(v[0] for v in got.values()), ["10.232.2", "10.232.3"])
        # A second render keeps each copy's subnet, even with a lower one free.
        (self.root / "apps" / "frontdesk" / "docker-compose.yml").write_text("services: {}\n")
        r = self.run_render("--check")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_product_is_told_the_proxys_address_as_its_trusted_source(self):
        self.add("trusted-header-product")
        r = self.run_render()
        self.assertEqual(r.returncode, 0, r.stderr)
        folder = self.root / "apps" / "trusted-header-product"
        text = (folder / "docker-compose.yml").read_text()
        address = re.search(r"(?m)^# scaffold-proxy-subnet: (10\.232\.\d+)\.0/24$", text).group(1) + ".2"
        literal = (folder / "trusted-header-product.environment").read_text()
        self.assertIn(f"GF_AUTH_PROXY_WHITELIST={address}", literal)
        self.assertNotIn("BACKBAR_PROXY_ADDRESS}", literal + text)
        plan = folder / "environment.plan"
        self.assertFalse(plan.exists() and "GF_AUTH_PROXY_WHITELIST" in plan.read_text())

    def test_a_relaxed_service_keeps_only_what_its_grant_allows(self):
        self.add_mongo_root()
        r = self.run_render()
        self.assertEqual(r.returncode, 0, r.stderr)
        c = self.compose("mongo-unbacked")["services"]
        db = c["mongo-unbacked--db"]
        self.assertEqual(db["user"], "0:0")
        self.assertEqual(db["cap_drop"], ["ALL"])
        self.assertEqual(db["cap_add"], ["CHOWN", "SETGID", "SETUID"])
        self.assertIs(db["read_only"], True)
        self.assertIn("healthcheck", db)
        web = c["mongo-unbacked"]
        self.assertEqual(web["user"], "65532:65532")
        self.assertNotIn("cap_add", web)
        self.assertNotIn("vps-scaffold.relax", web["labels"])
        self.assertEqual(db["labels"], {"vps-scaffold.relax": "CHOWN SETGID SETUID root"})
        for svc, body in c.items():
            self.assertNotIn("init", body, svc)

    def test_the_web_service_keeps_its_granted_relax_and_shares_it(self):
        # A product's web service that starts as root (A5), and a service
        # with image: app, which shares the web service's relax.
        def edit(text):
            return text + ("services:\n  - { name: worker, image: app, command: [/app/worker], "
                           "health: { command: [CMD, /app/healthcheck] } }\n")
        self.add("web-root", edit)
        r = self.run_render()
        self.assertEqual(r.returncode, 0, r.stderr)
        c = self.compose("web-root")["services"]
        for name in ("web-root", "web-root--worker"):
            with self.subTest(container=name):
                body = c[name]
                self.assertEqual(body["user"], "0:0")
                self.assertEqual(body["cap_add"], ["CHOWN", "SETGID", "SETUID"])
                self.assertIs(body["read_only"], True)
                self.assertIn("healthcheck", body)
                self.assertEqual(body["labels"]["vps-scaffold.relax"], "CHOWN SETGID SETUID root")

    def test_the_stack_gate_accepts_the_granted_relax_and_nothing_more(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "cch", REPO / "ansible" / "files" / "compose-audit" / "check-compose-hardening.py")
        cch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cch)
        self.add_mongo_root()
        self.add("web-root", lambda t: t + ("services:\n  - { name: worker, image: app, command: [/w], "
                                            "health: { command: [CMD, /w] } }\n"))
        r = self.run_render()
        self.assertEqual(r.returncode, 0, r.stderr)
        cch.RELEASE[:] = [str(self.root)]
        try:
            for copy, container, grant in (("mongo-unbacked", "mongo-unbacked--db", "[CHOWN, SETUID, SETGID]"),
                                           ("web-root", "web-root", "[SETGID, SETUID, CHOWN]"),
                                           ("web-root", "web-root--worker", "[SETGID, SETUID, CHOWN]")):
                with self.subTest(container=container):
                    doc = self.compose(copy)
                    c = cch.inspected_from_compose(doc, "deploy")[f"deploy-{container}-1"]
                    res = cch.evaluate(c)
                    self.assertTrue(res["non_root"] and res["cap_add_minimal"], res)
                    dec = self.root / "apps" / copy / "backbar-decisions.yaml"
                    before = dec.read_text()
                    dec.write_text(before.replace(grant, "[CHOWN, SETUID]"))
                    res = cch.evaluate(c)
                    self.assertFalse(res["non_root"] and res["cap_add_minimal"], res)
                    dec.write_text(before)
        finally:
            cch.RELEASE[:] = []

    @unittest.skipUnless(shutil.which("docker") and subprocess.run(
        ["docker", "compose", "version"], capture_output=True).returncode == 0, "needs docker compose")
    def test_the_stack_gate_knows_every_setting_as_compose_resolves_them(self):
        names = ("container-settings", "complete", "services")
        for name in names:
            self.add(name)
        (self.root / "docker-compose.yml").write_text(
            "include:\n" + "".join(f"  - apps/{name}/docker-compose.yml\n" for name in names))
        r = self.run_render()
        self.assertEqual(r.returncode, 0, r.stderr)
        for name in names:
            with self.subTest(copy=name):
                folder = self.root / "apps" / name
                (folder / ".env").touch()
                doc = self.compose(name)
                # The scaffold's overlay puts a web service on its proxy network.
                doc["services"][name].setdefault("networks", [f"{name}_proxy"])
                for extra in ("networks", "volumes"):
                    used = {n for s in doc["services"].values() for n in s.get("networks") or [] if extra == "networks"}
                    doc[extra] = {**{n: {"internal": True} if n.endswith(("_private", "_members")) else None for n in used}, **(doc.get(extra) or {})}
                cfg = self.root / f"{name}.json"
                p = subprocess.run(["docker", "compose", "-p", "deploy", "--project-directory", str(folder), "-f", "-",
                                    "config", "--format", "json"], input=json.dumps(doc), capture_output=True, text=True)
                self.assertEqual(p.returncode, 0, p.stderr)
                cfg.write_text(p.stdout)
                p = subprocess.run([sys.executable, "-I", "-B",
                                    str(REPO / "ansible/files/compose-audit/check-compose-hardening.py"), "--only", "settings",
                                    "--compose-config", str(cfg), "--compose-project", "deploy", "--release", str(self.root)],
                                   capture_output=True, text=True)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_the_stack_gate_accepts_init_the_data_tier_and_the_members_network_as_rendered(self):
        # The release audit and the renderer agree on init: true (A5), the
        # data tier (A7) and the members network (A10.5), and the audit stops
        # accepting each one once its declaration or grant is gone.
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "cch", REPO / "ansible" / "files" / "compose-audit" / "check-compose-hardening.py")
        cch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cch)
        self.add("container-settings")
        self.add("complete")
        r = self.run_render()
        self.assertEqual(r.returncode, 0, r.stderr)

        def merged(copy):
            # The copy's compose file as `docker compose config` gives it,
            # with what render-caddy-routes.sh adds for a copy granted the
            # directory: the members network, the web service on it, and the
            # gateway on it as auth-members.
            doc = self.compose(copy)
            for v, body in (doc.get("volumes") or {}).items():
                doc["volumes"][v] = {**(body or {}), "name": f"deploy_{v}"}
            for body in doc["services"].values():
                if isinstance(body.get("networks"), list):
                    body["networks"] = {n: None for n in body["networks"]}
            web = doc["services"][copy]
            if "scaffold-members:" in (self.root / "apps" / copy / f"{copy}.caddy").read_text():
                web["networks"] = {**(web.get("networks") or {}), f"{copy}_proxy": None, f"{copy}_members": None}
                doc.setdefault("networks", {})[f"{copy}_members"] = {
                    "internal": True, "name": f"deploy_{copy}_members", "ipam": {}}
                doc["services"]["auth"] = {"image": "auth:1", "networks": {
                    "auth_proxy": None, f"{copy}_members": {"aliases": ["auth-members"]}}}
            return doc

        def allowed(copy, container):
            c = cch.inspected_from_compose(merged(copy), "deploy")[f"deploy-{container}-1"]
            return cch.evaluate(c)["copy_compose_allowed"], c.get("_copy_refusal", "")

        cch.RELEASE[:] = [str(self.root)]
        try:
            for copy, container in (("container-settings", "container-settings"),
                                    ("container-settings", "container-settings--worker"),
                                    ("container-settings", "container-settings--cache"),
                                    ("complete", "complete")):
                with self.subTest(container=container):
                    self.assertEqual(allowed(copy, container), (True, ""))
            settings = self.root / "apps" / "container-settings"
            for name, old, new, container in (
                    ("backbar.yaml", "  init: true\n", "", "container-settings"),
                    ("backbar.yaml", "    init: true\n", "", "container-settings--worker"),
                    ("backbar-decisions.yaml", "deploy: { tiers: { cache: data } }\n", "",
                     "container-settings--cache")):
                with self.subTest(withdrawn=container):
                    f = settings / name
                    before = f.read_text()
                    self.assertIn(old, before)
                    f.write_text(before.replace(old, new, 1))
                    try:
                        self.assertFalse(allowed("container-settings", container)[0])
                    finally:
                        f.write_text(before)
            dec = self.root / "apps" / "complete" / "backbar-decisions.yaml"
            before = dec.read_text()
            dec.write_text("".join(line for line in before.splitlines(True)
                                 if not line.lstrip().startswith("directory:")))
            try:
                self.assertFalse(allowed("complete", "complete")[0])
            finally:
                dec.write_text(before)
        finally:
            cch.RELEASE[:] = []

    def test_writable_root_and_an_absent_health_drop_only_their_own_lines(self):
        # relax: [writable_root] drops read_only. Omitting the MongoDB
        # health command leaves the image's check unchanged (A5).
        self.add_mongo_root("relax: [writable_root]", "relax: [writable_root]", health=False)
        r = self.run_render()
        self.assertEqual(r.returncode, 0, r.stderr)
        db = self.compose("mongo-unbacked")["services"]["mongo-unbacked--db"]
        self.assertEqual(db["user"], "65532:65532")
        self.assertNotIn("read_only", db)
        self.assertNotIn("healthcheck", db)
        self.assertNotIn("cap_add", db)

    def test_the_apex_uses_the_server_domain_for_both_links(self):
        self.add("apex")
        result = self.run_render()
        self.assertEqual(result.returncode, 0, result.stderr)
        env = self.compose("apex")["services"]["apex"]["environment"]
        self.assertEqual(env["PUBLIC_URL"], "https://${DOMAIN}")
        self.assertEqual(env["SIGN_OUT_URL"], "https://${DOMAIN}/_backbar/sign-out")

    def test_the_complete_example(self):
        self.add("complete")
        self.assertEqual(self.run_render().returncode, 0)
        web = self.compose("complete")["services"]["complete"]
        self.assertEqual(web["mem_limit"], "512m")
        # A memory size passes to Docker unchanged, as binary units (A2.6).
        self.assertEqual(web["tmpfs"], ["/tmp:size=64m"])
        # A setting's default is in settings.defaults, never in the compose file.
        self.assertNotIn("REPORT_FOOTER", web["environment"])
        self.assertEqual((self.root / "apps" / "complete" / "settings.defaults").read_text(),
                         "REPORT_FOOTER=Printed by the equipment store\n")
        self.assertEqual([v["target"] for v in web["volumes"]], ["/data", "/uploads"])
        self.assertEqual(web["environment"]["PUBLIC_URL"], "https://requests-north.${DOMAIN}")
        self.assertEqual(web["environment"]["PORT"], "8080")
        self.assertIn("SIGN_OUT_URL", web["environment"])
        self.assertEqual(web["labels"]["vps-scaffold.deploy.migration"], "incompatible")
        self.assertEqual(web["cgroup_parent"], "vps-noswap.slice")
        self.assertNotIn("networks", web)
        text = (self.root / "apps" / "complete" / "docker-compose.yml").read_text()
        self.assertIn("# scaffold-egress: api.bom.gov.au -- the forecast", text)
        env = (self.root / "apps" / "complete" / ".env.example").read_text()
        self.assertIn("\nSECRET_KEY=\n", env)
        self.assertIn("\nSMTP_HOST=\n", env)

    def test_email_uses_the_servers_relay_for_the_app_and_its_workers(self):
        inventory = self.root / "ansible/inventory.yml"
        host = ("all:\n  children:\n    servers:\n      hosts:\n        test:\n"
                "          provision_data_class: health\n          reviewed: 2026-12-18\n"
                "          notes: |\n            first\n            second\n          mail_relay: smtp.example.org:")
        inventory.write_text(host + "587\n")
        club, jobs, charts = (self.add(n) for n in ("complete", "services", "browser"))
        r = self.run_render()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("# scaffold-egress: api.bom.gov.au smtp.example.org:587 -- the forecast; ",
                      (club / "docker-compose.yml").read_text())
        text = (jobs / "docker-compose.yml").read_text()
        self.assertIn("# scaffold-egress: smtp.example.org:587 -- the nightly summary", text)
        self.assertIn("# scaffold-egress-services: services--nightly -- ", text)
        services = self.compose("services")["services"]
        for name in ("services", "services--nightly"):
            env = services[name]["environment"]
            self.assertEqual((env["SMTP_HOST"], env["SMTP_PORT"]), ("smtp.example.org", "587"))
        self.assertNotIn("SMTP_HOST", services["services--db"].get("environment", {}))
        self.assertNotIn("smtp.example.org", (charts / "docker-compose.yml").read_text())
        example = (jobs / ".env.example").read_text().splitlines()
        self.assertEqual([v for v in example if v.startswith(("SMTP_", "MAIL_"))],
                         ["SMTP_USERNAME=", "SMTP_PASSWORD=", "MAIL_FROM="])
        self.assertEqual(self.run_render("--check").returncode, 0)
        inventory.write_text(host + "465\n")
        stale = self.run_render("--check", "services")
        self.assertEqual(stale.returncode, 1)
        self.assertIn("ansible/inventory.yml", stale.stderr)
        self.assertIn("python3 scaffold/scripts/server/render-backbar-compose.py services", stale.stderr)
        self.assertEqual(self.run_render("--check", "browser").returncode, 0)
        for invalid in (host + "443", host.replace("smtp.example.org", "192.0.2.10") + "587"):
            inventory.write_text(invalid + "\n")
            r = self.run_render("services")
            self.assertEqual(r.returncode, 1)
            self.assertIn("mail_relay", r.stderr)
            self.assertEqual((jobs / "docker-compose.yml").read_text(), text)

    def test_the_container_settings_live_apps_use(self):
        # A2.1, A5, A6: a process limit, the health check's interval and start
        # period, an init process, the app's own time zone, a folder whose
        # name begins with a dot, and the data tier.
        self.add("container-settings")
        r = self.run_render()
        self.assertEqual(r.returncode, 0, r.stderr)
        c = self.compose("container-settings")["services"]
        web, worker = c["container-settings"], c["container-settings--worker"]
        self.assertEqual(web["pids_limit"], 512)
        self.assertEqual(worker["pids_limit"], 64)
        self.assertIs(web["init"], True)
        self.assertIs(worker["init"], True)
        self.assertEqual((web["healthcheck"]["interval"], web["healthcheck"]["start_period"]), ("15s", "360s"))
        self.assertEqual((worker["healthcheck"]["interval"], worker["healthcheck"]["start_period"]), ("30s", "60s"))
        self.assertEqual(web["healthcheck"]["timeout"], "5s")
        # Only the cache service is in the data tier; the web service, which
        # Caddy reaches, and the worker stay in noswap (A7).
        self.assertEqual(web["cgroup_parent"], "vps-noswap.slice")
        self.assertEqual(worker["cgroup_parent"], "vps-noswap.slice")
        self.assertEqual(c["container-settings--cache"]["cgroup_parent"], "vps-data.slice")
        self.assertNotIn("TZ", web["environment"])
        self.assertIn("TZ=Australia/Perth\n",
                      (self.root / "apps" / "container-settings" / "container-settings.environment").read_text())
        self.assertIn("/app/.tmp", [v["target"] for v in web["volumes"]])

    def test_without_them_the_defaults_hold(self):
        self.add("complete")
        self.assertEqual(self.run_render().returncode, 0)
        web = self.compose("complete")["services"]["complete"]
        self.assertEqual(web["pids_limit"], 128)
        self.assertNotIn("init", web)
        self.assertEqual((web["healthcheck"]["interval"], web["healthcheck"]["start_period"]), ("30s", "120s"))
        self.assertIn("TZ", web["environment"])

    def test_the_directory_gives_the_members_url_and_names_the_token(self):
        # A6, A10.5: the complete example is granted the directory. Machine
        # supplies the members endpoint's address, and the administrator sets
        # the token, the same value as the sign-in service's reader token.
        self.add("complete")
        self.assertEqual(self.run_render().returncode, 0)
        web = self.compose("complete")["services"]["complete"]
        self.assertEqual(web["environment"]["GATEWAY_MEMBERS_URL"], "http://auth-members:8081")
        self.assertNotIn("GATEWAY_MEMBERS_TOKEN", web["environment"])
        env = (self.root / "apps" / "complete" / ".env.example").read_text()
        self.assertIn("\nGATEWAY_MEMBERS_TOKEN=\n", env)
        self.assertIn("MEMBER_READER_TOKEN_COMPLETE", env)
        snippet = (self.root / "apps" / "complete" / "complete.caddy").read_text()
        self.assertIn("\n# scaffold-members: volunteers -- granted in backbar-decisions.yaml\n", snippet)

    def test_a_copy_without_the_directory_has_no_members_setting_or_marker(self):
        self.add("complete", lambda t: t.replace("directory: [{ group: volunteers }]\n", ""),
                 lambda t: "".join(l for l in t.splitlines(True) if not l.lstrip().startswith("directory:")))
        self.assertEqual(self.run_render().returncode, 0)
        web = self.compose("complete")["services"]["complete"]
        self.assertNotIn("GATEWAY_MEMBERS_URL", web["environment"])
        self.assertNotIn("GATEWAY_MEMBERS_TOKEN", (self.root / "apps" / "complete" / ".env.example").read_text())
        self.assertNotIn("scaffold-members", (self.root / "apps" / "complete" / "complete.caddy").read_text())

    def test_services_share_a_private_network_and_only_the_database_takes_its_setting(self):
        self.add("services")
        self.assertEqual(self.run_render().returncode, 0)
        c = self.compose("services")
        web, db, nightly = (c["services"][s] for s in ("services", "services--db", "services--nightly"))
        self.assertEqual(web["networks"], ["services_private"])
        self.assertEqual(db["networks"]["services_private"]["aliases"], ["db"])
        self.assertEqual(nightly["networks"]["services_private"]["aliases"], ["nightly"])
        self.assertIs(c["networks"]["services_private"]["internal"], True)
        # The database's setting is filled at deploy from environment.plan, never by compose.
        # The service's values are in env files read raw: its literal ones,
        # and the one the deploy fills from environment.plan.
        self.assertNotIn("environment", db)
        self.assertEqual(db["env_file"], [{"path": "./services--db.environment", "format": "raw"},
                                          {"path": "./services--db.env", "format": "raw", "required": False}])
        self.assertEqual((self.root / "apps" / "services" / "services--db.environment").read_text(),
                         "POSTGRES_DB=audits\n")
        plan = [json.loads(l) for l in (self.root / "apps" / "services" / "environment.plan").read_text().splitlines()
                if not l.startswith("#")]
        self.assertEqual(plan, [{"key": "POSTGRES_PASSWORD", "service": "services--db", "value": "${DATABASE_PASSWORD}"}])
        # It reads its own file only, never the copy's .env.
        self.assertNotIn("./.env", json.dumps(db["env_file"]))
        self.assertEqual(db["image"], "postgres:16-alpine@sha256:"
                         "03108ec8c8b3dae112df9d3b807246ab57a4dcd2c67dbf7ded43d2da7dae33cf")
        self.assertEqual(db["tmpfs"], ["/var/run/postgresql:size=64m", "/tmp:size=64m"])
        # Every container has a health check: pg_isready for postgres, and
        # each other service's own (A5).
        self.assertEqual(db["healthcheck"]["test"], ["CMD", "pg_isready", "-q", "-h", "127.0.0.1", "-U", "postgres"])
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
        self.assertEqual(web["cgroup_parent"], "vps-noswap.slice")
        self.assertEqual(web["labels"]["vps-scaffold.deploy.strategy"], "blue-green")
        self.assertEqual(web["labels"]["vps-scaffold.deploy.readiness"], "/api/healthz")
        values = (self.root / "apps" / "third-party" / "third-party.environment").read_text()
        self.assertIn("\nGITEA__SECURITY__REVERSE_PROXY_AUTHENTICATION_USER=Remote-User\n", "\n" + values)
        self.assertNotIn("GITEA__SECURITY__REVERSE_PROXY_AUTHENTICATION_USER", web["environment"])
        text = (self.root / "apps" / "third-party-public" / "docker-compose.yml").read_text()
        self.assertIn("# scaffold-egress-open -- the product reads many outside data sources", text)
        self.assertNotIn("SIGN_OUT_URL", self.compose("third-party-public")["services"]["third-party-public"]["environment"])

    def test_a_dollar_in_a_value_reaches_the_container_as_written(self):
        self.add("third-party", lambda s: s.replace('GITEA__SERVICE__ENABLE_REVERSE_PROXY_AUTHENTICATION: "true"',
                                                    'GITEA__SERVICE__ENABLE_REVERSE_PROXY_AUTHENTICATION: "a$b"'))
        self.assertEqual(self.run_render().returncode, 0)
        # The value is in a file compose reads raw, exactly as written.
        values = (self.root / "apps" / "third-party" / "third-party.environment").read_text()
        self.assertIn("GITEA__SERVICE__ENABLE_REVERSE_PROXY_AUTHENTICATION=a$b\n", values)
        self.assertNotIn("a$b", (self.root / "apps" / "third-party" / "docker-compose.yml").read_text())

    def test_a_copy_without_a_health_command_is_waited_on_by_its_answer(self):
        # With no health command, Compose inherits the image's check.
        # The labels tell deployd which path and port to request (A2.1).
        for path, want in ((None, "/"), ("/healthz", "/healthz")):
            with self.subTest(path=path):
                d = self.root / "apps" / "minimal"
                d.mkdir(exist_ok=True)
                text = (EXAMPLES / "minimal.backbar.yaml").read_text()
                text = re.sub(r"(?m)^  health: .*\n", "" if path is None else f"  health: {{ path: {path} }}\n", text)
                text = re.sub(r"(?m)^  port: .*\n", "", text)
                text = re.sub(r"(?m)^site:\n(?!  )", "site: {}\n", text)
                (d / "backbar.yaml").write_text(text)
                (d / "backbar-decisions.yaml").write_text(
                    "backbar-decisions: 1\nimage: ghcr.io/example-org/minimal:main@sha256:" + "a" * 64 + "\n")
                r = self.run_render("minimal")
                self.assertEqual(r.returncode, 0, r.stderr)
                web = self.compose("minimal")["services"]["minimal"]
                self.assertNotIn("healthcheck", web)
                self.assertEqual(web["labels"]["vps-scaffold.deploy.answers"], want)
                self.assertEqual(web["labels"]["vps-scaffold.deploy.port"], "8080")
                self.assertEqual(web["environment"]["PORT"], "8080")

    def test_a_copy_with_a_health_command_carries_no_answers_label(self):
        self.add("complete")
        self.assertEqual(self.run_render().returncode, 0)
        web = self.compose("complete")["services"]["complete"]
        self.assertIn("healthcheck", web)
        self.assertNotIn("vps-scaffold.deploy.answers", web["labels"])

    def test_a_copy_that_fails_its_checks_is_not_rendered(self):
        d = self.add("complete")
        (d / "backbar-decisions.yaml").write_text(
            (d / "backbar-decisions.yaml").read_text().replace("  email:     { why: \"tells a requester the request was answered\" }\n", ""))
        r = self.run_render()
        self.assertEqual(r.returncode, 1)
        self.assertIn("asks for email", r.stderr)
        self.assertFalse((d / "docker-compose.yml").exists())

    def plan(self, name):
        path = self.root / "apps" / name / "backup.plan"
        return path.read_text() if path.exists() else None

    def test_the_backup_plan_takes_each_data_folder_and_the_database_dump(self):
        self.add("complete")
        self.add("services")
        self.assertEqual(self.run_render().returncode, 0)
        lines = [l for l in self.plan("complete").splitlines() if not l.startswith("#")]
        self.assertEqual(lines, ["SERVICE_NAME=complete",
                                 "BACKUP_PATHS=/var/lib/docker/volumes/deploy_complete_app_data/_data:"
                                 "/var/lib/docker/volumes/deploy_complete_app_uploads/_data",
                                 "SQLITE_SNAPSHOT=true",
                                 # backup: sqlite also fails a night that finds no database there.
                                 "SQLITE_REQUIRED=/var/lib/docker/volumes/deploy_complete_app_data/_data",
                                 "BACKUP_EXCLUDE=", "OPTIONAL=false"])
        lines = [l for l in self.plan("services").splitlines() if not l.startswith("#")]
        # The cache is listed so that the coverage check counts it, and is never backed up.
        # The container is named exactly, never as a pattern another copy's could match.
        self.assertEqual(lines, ["SERVICE_NAME=services", "BACKUP_EXCLUDE=", "OPTIONAL=false",
                                 "BACKUP_DUMPS=postgres:deploy-services--db-1:postgres:audits",
                                 "CACHE_VOLUMES=services_app_cache"])
        # The plan's folder names the volume compose creates for project "deploy".
        vols = self.compose("complete")["volumes"]
        self.assertIn("complete_app_data", vols)

    def test_the_database_user_and_name_come_from_the_services_environment(self):
        self.add("services", lambda s: s.replace('POSTGRES_DB: audits', 'POSTGRES_USER: records, POSTGRES_DB: wards'))
        r = self.run_render()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("\nBACKUP_DUMPS=postgres:deploy-services--db-1:records:wards\n", self.plan("services"))

    def test_a_database_user_from_a_setting_is_refused(self):
        self.add("services", lambda s: s.replace('POSTGRES_DB: audits', 'POSTGRES_DB: audits, POSTGRES_USER: "${DATABASE_PASSWORD}"'))
        r = self.run_render()
        self.assertEqual(r.returncode, 1)
        self.assertIn("must set POSTGRES_DB, and any POSTGRES_USER, to a plain name", r.stderr)

    def test_a_database_a_restore_cannot_replace_is_refused(self):
        for name in ("postgres", "template0", "template1"):
            with self.subTest(name=name):
                self.add("services", lambda s: s.replace('POSTGRES_DB: audits', f'POSTGRES_DB: {name}'))
                r = self.run_render()
                self.assertEqual(r.returncode, 1)
                # #30's schema refuses these names before the tool check does.
                self.assertIn("POSTGRES_DB", r.stderr)
                self.assertFalse((self.root / "apps" / "services" / "backup.plan").exists())

    def test_a_dump_needs_a_plain_database_name(self):
        for value in ('"-a"', '"9lives"', '"a b"', 'Records'):
            with self.subTest(value=value):
                self.add("services", lambda s: s.replace('POSTGRES_DB: audits', f'POSTGRES_DB: {value}'))
                self.assertEqual(self.run_render().returncode, 1)

    # The valid examples with a database, each rendered alone, because two of
    # them share a subdomain. Version 1 has four methods (owner, 2026-12-16):
    # each PostgreSQL service is one dump of the plan, and a volume whose
    # method is none, mariadb or stopped is listed as not backed up.
    DATABASE_PLANS = {
        "two-postgres": ["SERVICE_NAME=two-postgres", "BACKUP_EXCLUDE=", "OPTIONAL=false",
                         "BACKUP_DUMPS=postgres:deploy-two-postgres--db-1:postgres:notices,"
                         "postgres:deploy-two-postgres--reports-1:postgres:reports"],
        "other-database": ["UNBACKED_VOLUMES=other-database_db_var_lib_mysql"],
        "mongo-unbacked": ["UNBACKED_VOLUMES=mongo-unbacked_db_data_db"],
    }

    def test_every_valid_example_with_a_database_renders_a_backup_plan(self):
        for name, expected in self.DATABASE_PLANS.items():
            with self.subTest(copy=name):
                for other in self.DATABASE_PLANS:
                    shutil.rmtree(self.root / "apps" / other, ignore_errors=True)
                self.add(name)
                r = self.run_render()
                self.assertEqual(r.returncode, 0, r.stderr)
                text = self.plan(name)
                lines = [l for l in text.splitlines() if not l.startswith("#")]
                self.assertEqual(lines, expected)
                # Each volume the plan names is one the compose file creates.
                vols = set(self.compose(name).get("volumes", {}))
                for line in lines:
                    if line.startswith("UNBACKED_VOLUMES="):
                        for vol in line.split("=", 1)[1].split(":"):
                            self.assertIn(vol, vols)
                            self.assertIn(f"({vol}), by the owner's grant.", text)

    def test_a_data_folder_with_no_backup_is_copied_as_files_and_the_report_says_so(self):
        # r17 A2.2: files is the default; A11: each SQLite database is copied
        # at its own moment.
        self.add("complete")
        self.assertEqual(self.run_render().returncode, 0)
        text = self.plan("complete")
        self.assertIn("/var/lib/docker/volumes/deploy_complete_app_uploads/_data", text)
        self.assertNotIn("UNBACKED_VOLUMES", text)
        self.assertIn("# The files in /uploads are copied each night, with any SQLite database in them copied "
                      "safely. Each database is copied at its own moment, so databases the app writes together "
                      "may not agree with each other in a copy.", text)
        self.assertIn("# The SQLite databases in /data are copied each night, each at its own moment; a night "
                      "with none to copy is reported as a failure.", text)

    def test_a_files_folder_of_a_container_with_its_own_image_says_the_platform_cannot_tell(self):
        d = self.add("two-postgres")
        decl = (d / "backbar.yaml").read_text()
        decl += ("  - name: store\n    image: minio/minio:latest\n"
                 "    health: { command: [CMD, /bin/true] }\n    storage: [{ path: /data, kind: data }]\n"
                 "  - { name: cache, image: redis:7.4 }\n")
        (d / "backbar.yaml").write_text(decl)
        dec = (d / "backbar-decisions.yaml").read_text().replace(
            "services: { ", 'services: { store: "minio/minio:latest@sha256:' + "2" * 64 + '", '
            'cache: "redis:7.4@sha256:' + "3" * 64 + '", ')
        (d / "backbar-decisions.yaml").write_text(dec)
        r = self.run_render()
        self.assertEqual(r.returncode, 0, r.stderr)
        text = self.plan("two-postgres")
        self.assertIn("# The files in /data of container store are copied each night while it runs, with any "
                      "SQLite database in them copied safely, each at its own moment. The platform cannot tell "
                      "whether another kind of database is kept there.", text)
        self.assertIn("/var/lib/docker/volumes/deploy_two-postgres_store_data/_data", text)
        # An engine with no data folder keeps nothing, and is not refused (A2.2, A11).
        self.assertIn("# Container cache keeps nothing between restarts.", text)

    def test_an_engine_with_no_data_folder_keeps_nothing(self):
        d = self.root / "apps" / "notices"
        d.mkdir(parents=True)
        (d / "backbar.yaml").write_text((EXAMPLES / "redis-no-volume.backbar.yaml").read_text())
        (d / "backbar-decisions.yaml").write_text(
            "backbar-decisions: 1\nimage: ghcr.io/backbar-dev/notices:main@sha256:" + "8" * 64 + "\n"
            'services: { cache: "redis:7.4@sha256:' + "3" * 64 + '" }\n')
        r = self.run_render()
        self.assertEqual(r.returncode, 0, r.stderr)
        # Nothing to back up, so no plan; the compose file gives it no volume.
        self.assertIsNone(self.plan("notices"))
        self.assertNotIn("volumes:", (d / "docker-compose.yml").read_text())

    def test_postgres_db_is_at_most_34_characters(self):
        # The restore's names, <db>_pre_restore_<UTC time>, must fit in
        # PostgreSQL's 63, which would otherwise cut them back to the live
        # name (#34 review, H1).
        for value, ok in (("a" * 34, True), ("a" * 35, False), ("a" * 63, False)):
            with self.subTest(length=len(value)):
                shutil.rmtree(self.root / "apps", ignore_errors=True)
                self.add("two-postgres", lambda s: s.replace("POSTGRES_DB: notices", f"POSTGRES_DB: {value}"))
                r = self.run_render()
                self.assertEqual(r.returncode == 0, ok, r.stderr)

    def test_a_service_may_not_be_named_files_or_hold_a_double_hyphen(self):
        # files is the restore's name for the folders (M2); a double hyphen
        # would make x--db's dumps and db's one family (M1).
        for name in ("files", "x--db", "db-"):
            with self.subTest(name=name):
                shutil.rmtree(self.root / "apps", ignore_errors=True)
                self.add("two-postgres", lambda s: s.replace("  - name: reports", f"  - name: {name}"))
                r = self.run_render()
                self.assertNotEqual(r.returncode, 0)
                self.assertFalse((self.root / "apps" / "two-postgres" / "backup.plan").exists())

    def test_copy_names_stay_strings_in_compose(self):
        names = ("null", "true", "on")
        for name in names:
            self.add("browser").rename(self.root / "apps" / name)
        result = self.run_render()
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in names:
            with self.subTest(copy=name):
                self.assertIn(name, self.compose(name)["services"])

    def test_a_copy_may_not_be_named_deploy_something(self):
        # deploy-<copy>--<service>-1 would read as another copy's container (H2).
        d = self.add("two-postgres")
        d.rename(self.root / "apps" / "deploy-x")
        r = self.run_render()
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((self.root / "apps" / "deploy-x" / "backup.plan").exists())

    def test_a_copy_with_nothing_to_keep_has_no_plan_and_loses_an_old_one(self):
        self.add("browser")
        stale = self.root / "apps" / "browser" / "backup.plan"
        stale.write_text("SERVICE_NAME=browser\n")
        self.assertEqual(self.run_render().returncode, 0)
        self.assertIsNone(self.plan("browser"))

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
    def compose_config(self, copy, root_env, copy_env):
        """docker compose config for one rendered copy, after the deploy's
        step: vps-secrets-render fills environment.plan from the copy's .env."""
        if shutil.which("docker") is None:
            self.skipTest("docker is not on PATH")
        (self.root / ".env").write_text(root_env)
        folder = self.root / "apps" / copy
        (folder / ".env").write_text(copy_env)
        plan = folder / "environment.plan"
        if plan.exists():
            vsr = load_secrets_render()
            defaults = folder / "settings.defaults"
            env = {**(vsr.dotenv_values(defaults.read_bytes()) if defaults.exists() else {}),
                   **vsr.dotenv_values(copy_env.encode())}
            files = vsr.environment_files(copy, plan.read_bytes(), env)
            for target, body in files.items():
                (self.root / target).write_bytes(body)
        (self.root / "docker-compose.yml").write_text(f"include:\n  - apps/{copy}/docker-compose.yml\n")
        r = subprocess.run(["docker", "compose", "-p", "t", "config", "--format", "json"], cwd=self.root,
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_a_service_receives_its_setting_from_the_copys_own_env_only(self):
        self.add("services")
        self.assertEqual(self.run_render().returncode, 0)
        # The server's own .env sets the same name; the copy's value must win,
        # and the server's must reach no container.
        cfg = self.compose_config("services", "DOMAIN=example.org\nDATABASE_PASSWORD=server-canary-1\n",
                                  "DATABASE_PASSWORD=from-the-copy\nREPORT_FOOTER=x\n")
        self.assertEqual(cfg["services"]["services--db"]["environment"],
                         {"POSTGRES_DB": "audits", "POSTGRES_PASSWORD": "from-the-copy"})
        self.assertEqual(cfg["services"]["services"]["environment"]["PUBLIC_URL"], "https://services.example.org")
        self.assertEqual(cfg["services"]["services"]["environment"]["DATABASE_PASSWORD"], "from-the-copy")
        self.assertNotIn("server-canary-1", json.dumps(cfg))

    def test_no_dollar_from_backbar_yaml_reaches_the_servers_settings(self):
        # G8: compose substitutes $ forms from the server's .env; every $ the
        # files give must reach the container as written.
        canary = "platform-gateway-secret-0123456789"
        sec = "$" + "CMS_AUTH_GATEWAY_SECRET"

        def edit(text):
            old_health = 'health: { command: [CMD-SHELL, "wget -q -O /dev/null http://127.0.0.1:8080/ || exit 1"] }'
            assert old_health in text
            text = text.replace(old_health, 'health: { command: [CMD-SHELL, "wget -qO- http://127.0.0.1:$PORT/h?k=' + sec + '"] }')
            old_setting = "  - { name: REPORT_FOOTER, secret: false, required: false }"
            assert old_setting in text
            text = text.replace(old_setting, '  - { name: REPORT_FOOTER, secret: false, required: false, default: "Printed '
                                + sec + ' ${CMS_AUTH_GATEWAY_SECRET:-x}" }')
            text += ("\nrun:\n  environment:\n"
                                '    BANNER: "' + sec + '"\n'
                                '    GREETING: "${X:-' + sec + '}"\n'
                                '    PRICE: "$$5"\n'
                                '    DATABASE_URL: "postgres://app:${DATABASE_PASSWORD}@db/audits?k=' + sec + '"\n')
            assert "POSTGRES_DB: audits," in text
            return text.replace("POSTGRES_DB: audits,", 'POSTGRES_DB: audits, POSTGRES_INITDB_ARGS: "--auth=' + sec + '",')

        self.add("services", edit)
        r = self.run_render()
        self.assertEqual(r.returncode, 0, r.stderr)
        root_env = (f"DOMAIN=example.org\nCMS_AUTH_GATEWAY_SECRET={canary}\nX={canary}\n"
                    f"DATABASE_PASSWORD={canary}\nPORT={canary}\nHOME={canary}\n")
        cfg = self.compose_config("services", root_env, "DATABASE_PASSWORD=pw$HOME\n")
        self.assertNotIn(canary, json.dumps(cfg))
        web = cfg["services"]["services"]
        env = web["environment"]
        # compose config prints a literal $ as $$.
        self.assertEqual(env["BANNER"], "$$CMS_AUTH_GATEWAY_SECRET")
        self.assertEqual(env["GREETING"], "$${X:-$$CMS_AUTH_GATEWAY_SECRET}")
        self.assertEqual(env["PRICE"], "$$$$5")
        self.assertEqual(env["DATABASE_URL"], "postgres://app:pw$$HOME@db/audits?k=$$CMS_AUTH_GATEWAY_SECRET")
        self.assertEqual(env["REPORT_FOOTER"], "Printed $$CMS_AUTH_GATEWAY_SECRET $${CMS_AUTH_GATEWAY_SECRET:-x}")
        self.assertEqual(web["healthcheck"]["test"],
                         ["CMD-SHELL", "wget -qO- http://127.0.0.1:$$PORT/h?k=$$CMS_AUTH_GATEWAY_SECRET"])
        db = cfg["services"]["services--db"]["environment"]
        self.assertEqual(db["POSTGRES_INITDB_ARGS"], "--auth=$$CMS_AUTH_GATEWAY_SECRET")
        self.assertEqual(db["POSTGRES_PASSWORD"], "pw$$HOME")

    def test_a_setting_the_copy_leaves_unset_never_falls_back_to_the_server(self):
        # The review's acceptance test for G8: the server's .env holds a canary
        # under names the app declares, and the copy's .env sets neither.
        def edit(text):
            text = text.replace("  - { name: REPORT_FOOTER, secret: false, required: false }",
                                "  - { name: REPORT_FOOTER, secret: false, required: false }\n"
                                '  - { name: CANARY_ROOT, secret: false, required: false, default: "d" }\n'
                                "  - { name: RESTIC_PASSWORD, secret: true, required: false }")
            text += ("\nrun:\n  environment:\n"
                                '    VIA_REF: "${RESTIC_PASSWORD}"\n'
                                '    LITERAL: "${CANARY_ROOT}x"\n')
            return text.replace("POSTGRES_DB: audits,", 'POSTGRES_DB: audits, FROM_ROOT: "${RESTIC_PASSWORD}",')
        d = self.add("services", edit)
        r = self.run_render()
        self.assertEqual(r.returncode, 0, r.stderr)
        compose = (d / "docker-compose.yml").read_text()
        self.assertEqual([m for m in re.findall(r"\$\{[^}]*\}", compose) if m != "${DOMAIN}"], [])
        cfg = self.compose_config("services", "DOMAIN=example.org\nCANARY_ROOT=canary-root-secret-1\n"
                                  "RESTIC_PASSWORD=canary-root-secret-2\n", "")
        for name, body in cfg["services"].items():
            with self.subTest(service=name):
                self.assertNotIn("canary-root-secret", json.dumps(body))
        web = cfg["services"]["services"]["environment"]
        self.assertEqual(web["CANARY_ROOT"], "d")
        self.assertEqual(web["VIA_REF"], "")
        # R2-L1: a reference to a setting with a default takes the default.
        self.assertEqual(web["LITERAL"], "dx")
        self.assertEqual(cfg["services"]["services--db"]["environment"]["FROM_ROOT"], "")

    def test_the_database_becomes_healthy_and_takes_a_dollar_password_byte_for_byte(self):
        # N1: pg_isready needs -U when the container's uid has no passwd entry.
        # H6: a $ in the copy's .env, and a default written as ${NAME}, reach
        # the containers as written, and PostgreSQL accepts that password.
        image = "postgres:16-alpine"
        if shutil.which("docker") is None:
            self.skipTest("docker is not on PATH")
        r = subprocess.run(["docker", "image", "inspect", "--format", "{{index .RepoDigests 0}}", image],
                           capture_output=True, text=True)
        if r.returncode != 0 or "@sha256:" not in r.stdout:
            self.skipTest(f"{image} is not pulled")
        digest = r.stdout.strip().split("@", 1)[1]
        password = "k9$Qx27"
        gateway = "${CMS_AUTH_GATEWAY_SECRET}"
        canary = "gateway-canary-h6"

        def edit(text):
            old = "  - { name: REPORT_FOOTER, secret: false, required: false }"
            assert old in text
            text = text.replace(old, "  - { name: REPORT_FOOTER, secret: false, required: false, default: '" + gateway + "' }")
            return text + "\nrun:\n  environment:\n    FOOTER_COPY: '${REPORT_FOOTER}'\n"
        d = self.add("services", edit)
        dec = d / "backbar-decisions.yaml"
        dec.write_text(re.sub(r"postgres:16-alpine@sha256:[0-9a-f]{64}", f"postgres:16-alpine@{digest}", dec.read_text()))
        r = self.run_render()
        self.assertEqual(r.returncode, 0, r.stderr)
        project = f"brc{os.getpid()}"
        cfg = self.compose_config("services", f"DOMAIN=example.org\nCMS_AUTH_GATEWAY_SECRET={canary}\n",
                                  f"DATABASE_PASSWORD={password}\n")
        self.assertNotIn(canary, json.dumps(cfg))
        # compose config prints a literal $ as $$; the container receives one $.
        web = {k: v.replace("$$", "$") for k, v in cfg["services"]["services"]["environment"].items()}
        self.assertEqual(web["DATABASE_PASSWORD"], password)
        self.assertEqual(web["REPORT_FOOTER"], gateway)
        self.assertEqual(web["FOOTER_COPY"], gateway)
        compose = (d / "docker-compose.yml").read_text().replace("    cgroup_parent: vps-noswap.slice\n", "")
        (d / "docker-compose.yml").write_text(compose)
        vol = f"{project}_services_db_var_lib_postgresql_data"
        try:
            subprocess.run(["docker", "volume", "create", "--label", f"{project}=1", vol], check=True, capture_output=True)
            subprocess.run(["docker", "run", "--rm", "--label", f"{project}=1", "--mount",
                            f"type=volume,src={vol},dst=/d,volume-nocopy", "--entrypoint", "chown", image,
                            "65532:65532", "/d"], check=True, capture_output=True)
            up = subprocess.run(["docker", "compose", "-p", project, "up", "-d", "--wait", "--wait-timeout", "120",
                                 "services--db"], cwd=self.root, capture_output=True, text=True, timeout=240)
            self.assertEqual(up.returncode, 0, up.stderr[-2000:])
            name = f"{project}-services--db-1"
            st = subprocess.run(["docker", "inspect", "--format", "{{.State.Health.Status}} {{.Config.User}}", name],
                                capture_output=True, text=True)
            self.assertEqual(st.stdout.split(), ["healthy", "65532:65532"])
            env = subprocess.run(["docker", "inspect", "--format", "{{json .Config.Env}}", name],
                                 capture_output=True, text=True)
            self.assertIn(f"POSTGRES_PASSWORD={password}", json.loads(env.stdout))
            self.assertNotIn(canary, env.stdout)

            def connect(pw):
                # Through the service's alias on its network, not loopback,
                # which the image's pg_hba.conf trusts without a password.
                return subprocess.run(["docker", "exec", "-e", f"PGPASSWORD={pw}", name, "psql", "-h", "db",
                                       "-U", "postgres", "-d", "audits", "-tAc", "select 1"],
                                      capture_output=True, text=True, timeout=60)
            ok = connect(password)
            self.assertEqual((ok.returncode, ok.stdout.strip()), (0, "1"), ok.stderr)
            # The password is checked: one character short is refused.
            self.assertNotEqual(connect(password[:-1]).returncode, 0)
        finally:
            subprocess.run(["docker", "compose", "-p", project, "down", "-v", "--remove-orphans"], cwd=self.root,
                           capture_output=True, timeout=240)
            subprocess.run(["docker", "volume", "rm", "-f", vol], capture_output=True)

    def test_a_default_applies_only_when_the_copy_sets_none(self):
        self.add("complete")
        self.assertEqual(self.run_render().returncode, 0)
        cfg = self.compose_config("complete", "DOMAIN=example.org\nREPORT_FOOTER=server-canary-2\n", "SECRET_KEY=k\n")
        self.assertEqual(cfg["services"]["complete"]["environment"]["REPORT_FOOTER"], "Printed by the equipment store")
        cfg = self.compose_config("complete", "DOMAIN=example.org\nREPORT_FOOTER=server-canary-2\n",
                                  "SECRET_KEY=k\nREPORT_FOOTER=Ours\n")
        self.assertEqual(cfg["services"]["complete"]["environment"]["REPORT_FOOTER"], "Ours")
        self.assertNotIn("server-canary-2", json.dumps(cfg))


def load_secrets_render():
    from importlib.machinery import SourceFileLoader
    import importlib.util
    path = REPO / "ansible" / "roles" / "deploy-user" / "files" / "vps-secrets-render"
    loader = SourceFileLoader("vps_secrets_render", str(path))
    spec = importlib.util.spec_from_loader("vps_secrets_render", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=1).result
    sys.exit(0 if result.wasSuccessful() else 1)
