#!/usr/bin/env python3
"""Tests for register-app.py's image handover (docs/adding-an-existing-image.md).

The fixture, fixtures/handover-uptime-kuma.yaml, is the guide's worked
example. Each test writes into a temporary server repo. The adversarial
cases written before the implementation are in
test_register_app_image_adversarial.py; these check what the script writes,
and that each refusal names its fix.
"""
import contextlib
import copy
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("register_app", HERE.parent / "server" / "register-app.py")
ra = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ra)
FIXTURE_TEXT = (HERE / "fixtures" / "handover-uptime-kuma.yaml").read_text()
FIXTURE = yaml.safe_load(FIXTURE_TEXT)
DOC = (HERE.parent.parent / "docs" / "adding-an-existing-image.md").read_text()


class RegisterImage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "apps").mkdir()
        (self.root / "docker-compose.yml").write_text("include:\n  - apps/auth/docker-compose.yml\n")

    def tearDown(self):
        self.tmp.cleanup()

    def run_with(self, h, *args, name="handover.yaml"):
        path = self.root / name
        path.write_text(h if isinstance(h, str) else yaml.safe_dump(h, sort_keys=False))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ra.main([str(path), "--root", str(self.root), *args])
        return code, out.getvalue(), err.getvalue()

    def h(self):
        return copy.deepcopy(FIXTURE)

    def app(self, name="uptime-kuma.caddy"):
        return (self.root / "apps" / "uptime-kuma" / name).read_text()

    def test_the_doc_and_the_fixture_agree(self):
        body = FIXTURE_TEXT.split("handover: 1\n", 1)[1]
        self.assertIn("```yaml\nhandover: 1\n" + body + "```", DOC)

    def test_writes_the_worked_example(self):
        code, out, err = self.run_with(FIXTURE_TEXT)
        self.assertEqual(code, 0, err)
        folder = self.root / "apps" / "uptime-kuma"
        self.assertEqual(sorted(p.name for p in folder.iterdir()),
                         [".env.example", "accounts.yaml", "backup.env.example", "docker-compose.yml",
                          "uptime-kuma.caddy"])
        compose = yaml.safe_load(self.app("docker-compose.yml"))
        svc = compose["services"]["uptime-kuma"]
        self.assertEqual(svc["image"], FIXTURE["image"])
        self.assertEqual(svc["user"], "10050:10050")
        self.assertEqual(svc["cap_drop"], ["ALL"])
        self.assertEqual(svc["security_opt"], ["no-new-privileges:true"])
        self.assertIs(svc["read_only"], True)
        self.assertEqual(svc["tmpfs"], ["/tmp:size=64m"])
        self.assertEqual(svc["mem_limit"], "256m")
        self.assertEqual(svc["pids_limit"], 128)
        self.assertEqual(svc["cgroup_parent"], "vps-noswap.slice")
        self.assertEqual(svc["healthcheck"]["test"], ["CMD", "extra/healthcheck"])
        self.assertEqual(svc["healthcheck"]["start_period"], "180s")
        self.assertEqual(svc["labels"], {"vps-scaffold.deploy.migration": "incompatible"})
        self.assertEqual(svc["entrypoint"], ["/usr/bin/dumb-init", "--"])
        self.assertEqual(svc["volumes"], [{"type": "volume", "source": "uptime-kuma_data", "target": "/app/data",
                                           "volume": {"nocopy": True}}])
        self.assertNotIn("ports", svc)
        init = compose["services"]["uptime-kuma--init"]
        self.assertEqual(init["network_mode"], "none")
        self.assertEqual(init["cap_add"], ["CHOWN", "DAC_OVERRIDE"])
        self.assertEqual(init["labels"], ["vps-scaffold.audit=init-volume-owner"])
        self.assertIn("chown -R 10050:10050 /app/data", init["entrypoint"][2])
        self.assertEqual(svc["depends_on"], {"uptime-kuma--init": {"condition": "service_completed_successfully"}})
        self.assertEqual(list(compose["volumes"]), ["uptime-kuma_data"])
        caddy = self.app()
        self.assertIn('# scaffold-app-label: "Uptime Kuma"\n', caddy)
        self.assertIn("# scaffold-egress-open -- the monitors check", caddy)
        self.assertIn("# scaffold-data: none -- ", caddy)
        self.assertIn('\t\timport role "uptime-kuma" "user" uptime-kuma:3001\n', caddy)
        self.assertIn("# scaffold-lint: open-path -- /api/push/*: monitors post", caddy)
        self.assertIn("BACKUP_PATHS=/var/lib/docker/volumes/deploy_uptime-kuma_data/_data\n",
                      self.app("backup.env.example"))
        self.assertIn('Add "  - apps/uptime-kuma/docker-compose.yml" to the include: list', out)
        self.assertIn("    user: the on-call team", out)
        self.assertIn("# --prompt --backup,", self.app("backup.env.example"))
        self.assertRegex(
            out, r"(?s)set-app-secret\.sh --prompt --backup uptime-kuma <NAME>.*"
                 r"Push a signed commit to a branch and open a pull request\. "
                 r"Wait for its Compose Smoke check to pass before merging\..*Once the app is deployed"
        )
        self.assertNotIn("ci-compose-smoke-test.sh", out)
        self.assertIn("note from the author's handover: The first person", out)

    def test_snippet_braces_balance_and_comments_hold_none(self):
        self.run_with(FIXTURE_TEXT)
        depth = 0
        for line in self.app().splitlines():
            if line.strip().startswith("#"):
                self.assertNotRegex(line, r"[{}]")
                continue
            depth += line.count("{") - line.count("}")
            self.assertGreaterEqual(depth, 0)
        self.assertEqual(depth, 0)

    def test_a_public_site(self):
        h = self.h()
        h["guard"] = {"site": "public", "reason": "the status page is for everyone"}
        h["roles"] = {}
        code, _, err = self.run_with(h)
        self.assertEqual(code, 0, err)
        caddy = self.app()
        self.assertIn("# scaffold-lint: public -- the status page is for everyone\nstatus.{$DOMAIN} {\n", caddy)
        self.assertIn("import strip_public", caddy)
        self.assertNotIn("import role", caddy)

    def test_a_public_site_with_a_role_path(self):
        h = self.h()
        h["guard"] = {"site": "public", "reason": "the pages are for everyone",
                      "paths": [{"match": "/manage /manage/*", "role": "admin"}]}
        h["roles"] = {"admin": {"label": "Administrator", "who": "the two owners"}}
        code, out, err = self.run_with(h)
        self.assertEqual(code, 0, err)
        caddy = self.app()
        self.assertIn('# scaffold-roles: admin "Administrator"\n', caddy)
        self.assertIn('import role "uptime-kuma" "admin" uptime-kuma:3001', caddy)
        self.assertIn("# scaffold-lint: open-path -- /*: the pages are for everyone", caddy)
        self.assertIn("    admin: the two owners", out)

    def test_hosts_settings_and_accounts(self):
        h = self.h()
        h["image"] = "registry.example.test/" + h["image"]
        h["outbound"] = {"hosts": ["api.pushover.net", "email-smtp.ap-southeast-2.amazonaws.com:587"],
                         "reason": "alerts by Pushover and email"}
        h["settings"] = {"required": ["PUSHOVER_TOKEN"], "optional": ["SMTP_PASS"]}
        h["accounts"] = [{"provider": "Pushover", "purpose": "Sends the alerts", "settings": ["PUSHOVER_TOKEN"]}]
        h["environment"] = {"BASE_URL": "https://status.${DOMAIN}", "LITERAL": "costs $$5"}
        code, out, err = self.run_with(h)
        self.assertEqual(code, 0, err)
        self.assertIn("# scaffold-egress: api.pushover.net email-smtp.ap-southeast-2.amazonaws.com:587 -- alerts",
                      self.app())
        self.assertEqual(self.app(".env.example").splitlines()[-2:], ["PUSHOVER_TOKEN=", "#SMTP_PASS="])
        self.assertIn('provider: "Pushover"', self.app("accounts.yaml"))
        self.assertIn("# SMTP_PASS.", self.app("accounts.yaml"))
        self.assertIn('      BASE_URL: "https://status.${DOMAIN}"\n', self.app("docker-compose.yml"))
        self.assertIn("set-app-secret.sh uptime-kuma PUSHOVER_TOKEN --prompt", out)
        self.assertRegex(
            out, r"(?s)If the image on registry\.example\.test is private.*before the first deploy.*"
                 r"Compose Smoke check to pass before merging.*Once the app is deployed"
        )

    def test_dollars_in_commands_reach_the_container_as_written(self):
        h = self.h()
        h["health"]["test"] = ["CMD-SHELL", 'wget -qO- "http://127.0.0.1:$PORT/" || exit 1']
        self.run_with(h)
        svc = yaml.safe_load(self.app("docker-compose.yml"))["services"]["uptime-kuma"]
        self.assertEqual(svc["healthcheck"]["test"][1], 'wget -qO- "http://127.0.0.1:$$PORT/" || exit 1')

    def test_cache_and_tmpfs_only(self):
        h = self.h()
        h["writable"] = [{"path": "/app/cache", "as": "cache", "volume": "cache"},
                         {"path": "/tmp", "as": "tmpfs"}]
        code, out, err = self.run_with(h)
        self.assertEqual(code, 0, err)
        self.assertFalse((self.root / "apps/uptime-kuma/backup.env.example").exists())
        self.assertIn('"uptime-kuma_cache  a cache the app fills again" to backup/exempt-volumes.txt', out)

    def test_image_owner_does_not_claim_another_apps_uid_helper(self):
        # A normal copy named "rota" may already use "rota-uid-init".
        h = self.h()
        h["app"] = "rota-uid"
        code, _, err = self.run_with(h)
        self.assertEqual(code, 0, err)
        services = yaml.safe_load((self.root / "apps/rota-uid/docker-compose.yml").read_text())["services"]
        self.assertEqual(set(services), {"rota-uid", "rota-uid--init"})
        self.assertEqual(set(services["rota-uid"]["depends_on"]), {"rota-uid--init"})

    def test_no_writable_paths_means_no_init(self):
        h = self.h()
        del h["writable"]
        code, _, err = self.run_with(h)
        self.assertEqual(code, 0, err)
        compose = yaml.safe_load(self.app("docker-compose.yml"))
        self.assertEqual(list(compose["services"]), ["uptime-kuma"])
        self.assertNotIn("volumes", compose)

    def test_the_json_path_is_unchanged(self):
        code, out, err = self.run_with((HERE / "fixtures" / "handover-rota.json").read_text(), name="handover.json")
        self.assertEqual(code, 0, err)
        self.assertTrue((self.root / "apps/rota/rota.caddy").exists())
        self.assertIn("then commit signed and push.", out)
        self.assertNotIn("Compose Smoke", out)

    def test_a_symlinked_app_folder_is_refused(self):
        outside = Path(self.tmp.name + "-outside")
        outside.mkdir()
        try:
            (self.root / "apps" / "uptime-kuma").symlink_to(outside)
            code, _, err = self.run_with(FIXTURE_TEXT, "--force")
            self.assertEqual(code, 1)
            self.assertIn("symbolic link", err)
            self.assertEqual(list(outside.iterdir()), [])
        finally:
            for p in outside.iterdir():
                p.unlink()
            outside.rmdir()

    def test_deploy_is_free_but_deploy_prefix_is_reserved(self):
        code, _, err = self.run_with(dict(FIXTURE, app="deploy"), "--check")
        self.assertEqual(code, 0, err)
        self.refused(dict(FIXTURE, app="deploy-worker"), "the app name deploy-worker belongs to the platform")
        self.assertFalse((self.root / "apps/deploy-worker").exists())

    def refused(self, h, *want):
        code, _, err = self.run_with(h)
        self.assertEqual(code, 1, f"accepted; stderr: {err}")
        for w in want:
            self.assertIn(w, err)
        self.assertFalse((self.root / "apps/uptime-kuma").exists(), "a refused handover wrote files")

    def test_each_refusal_names_the_fix(self):
        def edit(f):
            h = self.h()
            f(h)
            return h

        cases = [
            (edit(lambda h: h.__setitem__("image", "louislam/uptime-kuma:1.23.16")),
             "not pinned by digest", "docker buildx imagetools inspect"),
            (edit(lambda h: h.__setitem__("image", "louislam/uptime-kuma@sha256:" + "a" * 64)),
             "both the tag"),
            (edit(lambda h: h.__setitem__("user", "0:0")), "which is root", "10000 to 59999"),
            (edit(lambda h: h.__setitem__("user", "1000:1000")), "deploy account"),
            (edit(lambda h: h.__setitem__("user", "node")), "numeric uid"),
            (edit(lambda h: h.__setitem__("port", 80)), "below 1024", "1024 or above"),
            (edit(lambda h: h["health"].__setitem__("test", ["NONE"])), "health.test must be", "A health check"),
            (edit(lambda h: h["writable"].append({"path": "/etc", "as": "tmpfs"})), "system directory"),
            (edit(lambda h: h["writable"].append({"path": "/app/data/sub", "as": "tmpfs"})), "one inside the other"),
            (edit(lambda h: h.__setitem__("ports", ["3001:3001"])), "ports", "cannot be asked for"),
            (edit(lambda h: h.__setitem__("environment", {"API_KEY": "x"})),
             "looks like a credential", "set-app-secret.sh uptime-kuma API_KEY --prompt"),
            (edit(lambda h: h.__setitem__("environment", {"URL": "${HOME}/x"})), "only substitution"),
            (edit(lambda h: h["roles"].pop("user")), "no answer for: user"),
            (edit(lambda h: h["guard"]["paths"].append({"match": "/x", "role": "admin"})), "no answer for: admin"),
            (edit(lambda h: h["roles"].__setitem__("admin", "x")), "guard names no admin"),
            (edit(lambda h: h.__setitem__("label", "Kuma {x}")), "without braces"),
            (edit(lambda h: h["guard"]["paths"][0].__setitem__("public", "a\nb")), "one line"),
            (edit(lambda h: h.__setitem__("migration", "none")), "Remove migration from the handover file"),
            (edit(lambda h: h.__setitem__("app", "auth")), "belongs to the platform"),
            (edit(lambda h: h.pop("data_class")), "missing data_class"),
            (edit(lambda h: h.__setitem__("outbound", {"hosts": ["api.example.org"]})), "outbound.reason"),
            ("a: &x 1\nb: *x\n", "anchor"),
            ("a: 1\na: 2\n", "appears twice"),
            ("a: !!binary aGk=\n", "YAML tag"),
            ("---\na: 1\n---\nb: 2\n", "more than one YAML document"),
        ]
        for h, *want in cases:
            with self.subTest(want=want[0]):
                self.refused(h, *want)

    def test_a_uid_another_app_uses(self):
        (self.root / "apps" / "other").mkdir()
        (self.root / "apps/other/docker-compose.yml").write_text('services:\n  other:\n    user: "10050:10050"\n')
        self.refused(self.h(), "already used by apps/other", "such as 10000")

    def test_a_large_memory_ceiling_is_a_warning(self):
        h = self.h()
        h["memory"] = "1536m"
        code, out, _ = self.run_with(h)
        self.assertEqual(code, 0)
        self.assertIn("warning: memory is 1536m", out)


if __name__ == "__main__":
    unittest.main()
