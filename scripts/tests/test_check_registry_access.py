#!/usr/bin/env python3
"""Tests for scripts/server/check-registry-access.py (run: python3 scripts/tests/test_check_registry_access.py).

The registry is a stand-in for http(): no network. Needs PyYAML."""

import base64
import importlib.util
import os
import shutil
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "server", "check-registry-access.py")
spec = importlib.util.spec_from_file_location("cra", SCRIPT)
cra = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cra)

LOGIN = ("bot", "github_pat_secret")


class FakeRegistry:
    """ghcr.io-like: public repos answer anonymously, private ones need the
    login. Records every request."""

    def __init__(self, public=(), private=(), realm="https://ghcr.io/token"):
        self.public, self.private, self.realm = set(public), set(private), realm
        self.calls = []

    def __call__(self, url, headers, method="GET"):
        self.calls.append((url, dict(headers), method))
        if "/token?" in url:
            auth = headers.get("Authorization", "")
            want = "Basic " + base64.b64encode(f"{LOGIN[0]}:{LOGIN[1]}".encode()).decode()
            return 200, {}, b'{"token": "%s"}' % (b"good" if auth == want else b"anon")
        repo = url.split("/v2/", 1)[1].split("/manifests/", 1)[0]
        bearer = headers.get("Authorization", "")
        if repo in self.public and bearer:
            return 200, {}, b""
        if repo in self.private and bearer == "Bearer good":
            return 200, {}, b""
        if repo in self.private and bearer:
            return 403, {}, b""
        return 401, {"www-authenticate": f'Bearer realm="{self.realm}",service="ghcr.io",scope="repository:{repo}:pull"'}, b""


class ParseTests(unittest.TestCase):
    def test_references(self):
        self.assertEqual(cra.parse_image("postgres:17"), ("docker.io", "library/postgres", "17"))
        self.assertEqual(cra.parse_image("caddy"), ("docker.io", "library/caddy", "latest"))
        self.assertEqual(cra.parse_image("ghcr.io/org/app:1@sha256:abc"), ("ghcr.io", "org/app", "sha256:abc"))
        self.assertEqual(cra.parse_image("localhost:5000/x/y"), ("localhost:5000", "x/y", "latest"))
        self.assertEqual(cra.parse_image("org/app:2"), ("docker.io", "org/app", "2"))


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.repo, "apps", "web"))
        os.makedirs(os.path.join(self.repo, "scaffold", "docker"))
        with open(os.path.join(self.repo, "docker-compose.yml"), "w") as f:
            f.write("include:\n  - scaffold/docker/caddy.yml\n  - path: apps/web/docker-compose.yml\n")
        with open(os.path.join(self.repo, "scaffold", "docker", "caddy.yml"), "w") as f:
            f.write("services:\n  caddy:\n    image: ghcr.io/org/caddy:2@sha256:aa\n")
        with open(os.path.join(self.repo, "apps", "web", "docker-compose.yml"), "w") as f:
            f.write("services:\n  web:\n    image: ghcr.io/org/web:1@sha256:bb\n  db:\n    image: postgres:17\n")

    def tearDown(self):
        shutil.rmtree(self.repo)

    def login_file(self):
        p = os.path.join(self.repo, "secrets", "registry", "ghcr.io.env.sops")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write("USERNAME=ENC[x]\nTOKEN=ENC[y]\n")
        return p

    def run_check(self, reg, decrypt=True, login=LOGIN):
        with mock.patch.object(cra, "http", reg), mock.patch.object(cra, "read_login", return_value=login):
            return cra.check(self.repo, decrypt)

    def test_public_images_pass(self):
        reg = FakeRegistry(public={"org/caddy", "org/web", "library/postgres"})
        lines, rc = self.run_check(reg)
        self.assertEqual(rc, 0)
        self.assertEqual({k for k, _, _ in lines}, {"OK"})
        self.assertEqual(len(lines), 3)

    def test_a_private_image_without_a_login_fails_and_names_the_fix(self):
        reg = FakeRegistry(public={"org/caddy", "library/postgres"}, private={"org/web"})
        lines, rc = self.run_check(reg)
        self.assertEqual(rc, 1)
        fail = [l for l in lines if l[0] == "FAIL"]
        self.assertEqual(len(fail), 1)
        self.assertIn("ghcr.io/org/web", fail[0][1])
        self.assertIn("set-app-secret.sh --registry ghcr.io USERNAME", fail[0][2])

    def test_a_private_image_with_a_working_login_passes(self):
        self.login_file()
        reg = FakeRegistry(public={"org/caddy", "library/postgres"}, private={"org/web"})
        lines, rc = self.run_check(reg)
        self.assertEqual(rc, 0, lines)
        self.assertTrue(any("can read it" in w for _, _, w in lines))

    def test_a_login_that_cannot_read_the_image_fails(self):
        self.login_file()
        reg = FakeRegistry(public={"org/caddy", "library/postgres"}, private={"org/web"})
        lines, rc = self.run_check(reg, login=("bot", "expired"))
        self.assertEqual(rc, 1)
        self.assertTrue(any(k == "FAIL" and "may have expired" in w for k, _, w in lines))

    def test_a_dry_run_only_checks_the_login_is_present(self):
        self.login_file()
        reg = FakeRegistry(public={"org/caddy", "library/postgres"}, private={"org/web"})
        with mock.patch.object(cra, "http", reg), mock.patch.object(cra, "read_login") as rl:
            lines, rc = cra.check(self.repo, False)
        self.assertEqual(rc, 0)
        rl.assert_not_called()
        self.assertTrue(any("not tried in a dry run" in w for _, _, w in lines))

    def test_the_login_goes_only_to_the_registrys_own_host(self):
        self.login_file()
        reg = FakeRegistry(public={"org/caddy", "library/postgres"}, private={"org/web"}, realm="https://evil.example/token")
        lines, rc = self.run_check(reg)
        sent = [h for u, h, _ in reg.calls if h.get("Authorization", "").startswith("Basic")]
        self.assertEqual(sent, [])
        self.assertTrue(any(k == "WARN" and "was not sent" in w for k, _, w in lines))

    def test_a_token_is_never_in_the_output(self):
        self.login_file()
        reg = FakeRegistry(public={"org/caddy", "library/postgres"}, private={"org/web"})
        for login in (LOGIN, ("bot", "github_pat_wrong")):
            lines, _ = self.run_check(reg, login=login)
            text = repr(lines)
            self.assertNotIn(login[1], text)

    def test_an_unreachable_registry_warns_and_does_not_fail(self):
        def down(url, headers, method="GET"):
            raise OSError("network is unreachable")
        lines, rc = self.run_check(down)
        self.assertEqual(rc, 0)
        self.assertEqual({k for k, _, _ in lines}, {"WARN"})

    def test_an_image_with_a_variable_is_not_checked(self):
        with open(os.path.join(self.repo, "apps", "web", "docker-compose.yml"), "w") as f:
            f.write("services:\n  web:\n    image: ghcr.io/org/web:${TAG}\n")
        reg = FakeRegistry(public={"org/caddy"})
        lines, rc = self.run_check(reg)
        self.assertEqual(rc, 0)
        self.assertTrue(any(k == "WARN" and "variable" in w for k, _, w in lines))

    def test_an_empty_stack_passes(self):
        with open(os.path.join(self.repo, "docker-compose.yml"), "w") as f:
            f.write("")
        lines, rc = self.run_check(FakeRegistry())
        self.assertEqual((lines, rc), ([], 0))


if __name__ == "__main__":
    unittest.main(verbosity=1)
