#!/usr/bin/env python3
"""Tests for scripts/server/register-app.py.

The fixture, fixtures/handover-rota.json, is what vps-app-template's
make handover wrote for an app made with init.sh (testdata/check-handover.sh
there). Each test writes into a temporary server repo.
"""
import contextlib
import copy
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("register_app", HERE.parent / "server" / "register-app.py")
ra = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ra)
FIXTURE = json.loads((HERE / "fixtures" / "handover-rota.json").read_text())


class RegisterApp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "apps").mkdir()
        (self.root / "docker-compose.yml").write_text("include:\n  - apps/auth/docker-compose.yml\n")

    def tearDown(self):
        self.tmp.cleanup()

    def run_with(self, h, *args):
        path = self.root / "handover.json"
        path.write_text(json.dumps(h) if not isinstance(h, str) else h)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ra.main([str(path), "--root", str(self.root), *args])
        return code, out.getvalue(), err.getvalue()

    def h(self):
        return copy.deepcopy(FIXTURE)

    def test_writes_the_app(self):
        code, out, err = self.run_with(self.h())
        self.assertEqual(code, 0, err)
        app = self.root / "apps" / "rota"
        self.assertEqual(sorted(p.name for p in app.iterdir()),
                         [".env.example", "accounts.yaml", "backup.env.example", "docker-compose.yml", "rota.caddy"])
        compose = (app / "docker-compose.yml").read_text()
        self.assertIn(f"    image: {FIXTURE['image']}\n", compose)
        self.assertNotIn("Copy this folder", compose)
        self.assertEqual((app / "rota.caddy").read_text(), FIXTURE["bundle"]["rota.caddy"])
        self.assertEqual((app / ".env.example").read_text(), FIXTURE["bundle"][".env.example"])
        accounts = (app / "accounts.yaml").read_text()
        self.assertIn("accounts: []", accounts)
        self.assertIn("generated: []", accounts)
        self.assertIn('Add "  - apps/rota/docker-compose.yml" to the include: list', out)
        self.assertIn("bash scripts/set-app-secret.sh rota PUBLIC_URL --prompt", out)
        self.assertIn("render-caddy-routes.sh", out)
        self.assertIn("    admin: Check Person (check@example.org)", out)
        self.assertIn("Nothing has been committed", out)

    def test_compose_matches_the_bundle_apart_from_the_pin(self):
        h = self.h()
        compose = h["bundle"]["docker-compose.yml"].replace("  rota:\n", '  "rota":\n', 1)
        h["bundle"]["docker-compose.yml"] = compose
        code, _, err = self.run_with(h)
        self.assertEqual(code, 0, err)
        got = (self.root / "apps/rota/docker-compose.yml").read_text().splitlines()
        want = compose.splitlines()
        body = lambda ls: [l for l in ls[next(i for i, l in enumerate(ls) if l == "services:"):] if "image:" not in l]
        self.assertEqual(body(got), body(want))

    def test_accounts_carry_the_authors_facts_only(self):
        h = self.h()
        h["accounts"] = [{"provider": "Amazon SES", "purpose": "Sends the weekly email", "settings": ["SMTP_USER", "SMTP_PASS"]}]
        code, _, err = self.run_with(h)
        self.assertEqual(code, 0, err)
        text = (self.root / "apps/rota/accounts.yaml").read_text()
        self.assertIn('  - provider: "Amazon SES"\n', text)
        self.assertIn("    settings: [SMTP_USER, SMTP_PASS]\n", text)
        self.assertIn("    owner: unknown", text)
        self.assertIn("# GATEWAY_MEMBERS_TOKEN.", text)

    def test_already_included_skips_that_step(self):
        (self.root / "docker-compose.yml").write_text("include:\n  - apps/rota/docker-compose.yml\n")
        _, out, _ = self.run_with(self.h())
        self.assertNotIn("to the include: list", out)

    def test_existing_app_needs_force(self):
        (self.root / "apps" / "rota").mkdir()
        (self.root / "apps" / "rota" / "keep.txt").write_text("x")
        code, _, err = self.run_with(self.h())
        self.assertEqual(code, 1)
        self.assertIn("already exists", err)
        self.assertFalse((self.root / "apps/rota/docker-compose.yml").exists())
        code, _, _ = self.run_with(self.h(), "--force")
        self.assertEqual(code, 0)
        self.assertTrue((self.root / "apps/rota/keep.txt").exists())

    def test_check_writes_nothing(self):
        code, out, _ = self.run_with(self.h(), "--check")
        self.assertEqual(code, 0)
        self.assertIn("is sound", out)
        self.assertFalse((self.root / "apps/rota").exists())

    def test_data_class_above_the_server(self):
        (self.root / "ansible").mkdir()
        (self.root / "ansible/inventory.yml").write_text("all:\n  vars:\n    provision_data_class: public\n")
        h = self.h()
        h["declaration"]["data_class"] = "personal"
        _, out, _ = self.run_with(h)
        self.assertIn("declares personal information", out)

    def test_app_names(self):
        def handover(name):
            return json.loads(json.dumps(FIXTURE).replace("rota", name))

        for name in ("deploy", "deployment", "egress2", "rota-uid", "init", "initial"):
            with self.subTest(name=name):
                code, _, err = self.run_with(handover(name), "--check")
                self.assertEqual(code, 0, err)
        for name in ("two--parts", "trailing-"):
            with self.subTest(name=name):
                self.refused(handover(name), "app may not end in - or hold --")
        for name in ("deploy-worker", "auth", "caddy-ui", "ci-smoke", "egress-mail",
                     "egress", "rota-init", "rota-uid-init"):
            with self.subTest(name=name):
                self.refused(handover(name), f"the app name {name} belongs to the platform")
                self.assertFalse((self.root / "apps" / name).exists())

    def refused(self, h, want):
        code, _, err = self.run_with(h)
        self.assertEqual(code, 1, err)
        self.assertIn(want, err)
        self.assertFalse((self.root / "apps/rota").exists(), "a refused handover wrote files")

    def test_refusals(self):
        def edit(f):
            h = self.h()
            f(h)
            return h

        def bundle(name, old, new):
            return lambda h: h["bundle"].__setitem__(name, h["bundle"][name].replace(old, new))

        cases = [
            (edit(lambda h: h["declaration"].__setitem__("hard_unconfirmed", ["design-docs/_index.md: personal"])),
             "hard-to-undo decisions that nobody has confirmed"),
            (edit(lambda h: h["roles"].pop("admin")), "no answer for: admin"),
            (edit(lambda h: h["roles"].__setitem__("editor", "x")), "not declared: editor"),
            (edit(lambda h: h.__setitem__("image", "ghcr.io/example-owner/rota:main")), "image is not"),
            (edit(lambda h: h.__setitem__("image", h["image"].replace("example-owner/rota", "someone/else"))),
             "must name ghcr.io/someone/else:main"),
            (edit(lambda h: h.__setitem__("extra", 1)), "unknown extra"),
            (edit(lambda h: h.__setitem__("handover", 2)), "this script reads version 1"),
            (edit(lambda h: h["declaration"].__setitem__("name", "other")), "the declaration names other"),
            (edit(bundle(".env.example", "#SMTP_PASS=CHANGE_ME", "#SMTP_PASS=hunter2")), "gives SMTP_PASS a value"),
            (edit(bundle("rota.caddy", "# Generated", "# Generated {")), "brace in a comment"),
            (edit(bundle("docker-compose.yml", "    restart:", "    ports:\n      - 80:80\n    restart:")),
             "publishes ports"),
            (edit(bundle("docker-compose.yml", "  rota:\n", "  other:\n")), "no service named rota"),
            (edit(lambda h: h["settings"]["required"].append("EXTRA")), "differ from the names"),
            (edit(lambda h: h["accounts"].append({"provider": "X", "purpose": "Y", "settings": ["X_API_KEY"]})),
             "does not list"),
            (edit(lambda h: h["bundle"].__setitem__("Dockerfile", "FROM x")), "nothing else"),
            ('{"handover": 1, "handover": 1}', "appears twice"),
            ("not json", "not valid JSON"),
        ]
        for h, want in cases:
            with self.subTest(want=want):
                self.refused(h, want)


if __name__ == "__main__":
    unittest.main()
