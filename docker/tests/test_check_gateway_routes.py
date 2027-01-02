#!/usr/bin/env python3
"""Tests for docker/check-gateway-routes.py, on small route files and on the
shapes of the production server repos.

Run: python3 docker/tests/test_check_gateway_routes.py
"""
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

DOCKER = Path(__file__).resolve().parent.parent
SHAPES = DOCKER / "tests" / "fixtures" / "server-shapes"

GATED = """app.example.org {
\thandle /admin* {
\t\timport role "app" "admin" app:8080
\t}
\thandle {
%s
\t}
}
"""
WRITTEN_OUT = """\t\troute {
\t\t\timport strip_client_identity
%s\t\t\timport auth_gate_role "app" "user"
\t\t\treverse_proxy app:8080
\t\t}"""
OPEN = """\t\treverse_proxy app:8080 {
\t\t\timport strip_public
\t\t}"""


class Routes(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="gateway-routes-"))
        self.addCleanup(shutil.rmtree, self.root, True)

    def write(self, app, text):
        (self.root / "apps" / app).mkdir(parents=True, exist_ok=True)
        (self.root / "apps" / app / f"{app}.caddy").write_text(text)

    def check(self, text=None, contract=7, catalogue=""):
        self.write("auth", (f"# guard-contract: {contract}\n" if contract else "") + catalogue)
        if text is not None:
            self.write("app", text)
        p = subprocess.run([sys.executable, "-I", "-B", str(DOCKER / "check-gateway-routes.py"), str(self.root)],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 1 if p.stderr else 0, p.stderr)
        return p.stderr.replace(f"{self.root}/", "").splitlines()

    def test_open_catch_all(self):
        found = self.check(GATED % OPEN)
        self.assertEqual(len(found), 1)
        self.assertIn("apps/app/app.caddy:5:", found[0])
        self.assertIn('"import public_route"', found[0])
        inside = "\t\troute {\n\t\t\timport public_route\n" + OPEN + "\n\t\t}"
        self.assertEqual(self.check(GATED % inside), [])

    def test_guard_written_out_in_a_route(self):
        self.assertEqual(len(self.check(GATED % (WRITTEN_OUT % ""))), 1)
        self.assertEqual(self.check(GATED % (WRITTEN_OUT % "\t\t\timport backbar_paths\n")), [])

    def test_the_sites_that_pass(self):
        for text in (
                GATED % '\t\timport role "app" "user" app:8080',
                'app.example.org {\n\timport role "app" "user" app:8080\n}\n',
                'app.example.org {\n\timport role_gate "app" "user"\n\tfile_server\n}\n',
                "app.example.org {\n\treverse_proxy app:8080\n}\n",  # nobody signs in here
                "app.example.org {\n\thandle /_backbar* {\n\t\treverse_proxy auth:8080\n\t}\n"
                "\thandle /x {\n\t\timport role \"app\" \"user\" app:8080\n\t}\n\thandle {\n\t\trespond 404\n\t}\n}\n",
                '(mine) {\n\timport public_route\n\treverse_proxy {args[0]}\n}\n' + GATED % "\t\timport mine app:8080"):
            self.assertEqual(self.check(text), [], text)

    def test_a_site_with_no_catch_all(self):
        found = self.check('app.example.org {\n\thandle /x {\n\t\timport role "app" "user" app:8080\n\t}\n}\n')
        self.assertEqual(len(found), 1)
        self.assertIn("apps/app/app.caddy:1:", found[0])

    def test_old_cookie(self):
        site = 'app.example.org {\n%s\n\timport role "app" "user" app:8080\n}\n'
        for line in ("\t@in header Cookie *vps_auth_session=*", '\t@in header_regexp Cookie "__Secure-vps_auth_session"',
                     "\t@in {\n\t\tnot header Cookie *vps_auth_session=*\n\t}",
                     '\t@in expression {http.request.cookie.vps_auth_session} != ""'):
            found = self.check(site % line)
            self.assertEqual(len(found), 1, line)
            self.assertIn(f"apps/app/app.caddy:{3 if 'not header' in line else 2}:", found[0])
            self.assertIn("*backbar-session=*", found[0])
        for line in ("\t# looks for vps_auth_session=*", "\t@in header Cookie *backbar-session=*",
                     '\trequest_header Cookie "vps_auth_session=[^;]*" ""',
                     "\t@in {\n\t\theader Cookie *vps_auth_session=*\n\t\theader Cookie *backbar-session=*\n\t}"):
            self.assertEqual(self.check(site % line), [], line)

    def test_only_from_contract_6(self):
        text = GATED % OPEN + "# x\n(y) {\n\t@in header Cookie *vps_auth_session=*\n}\n"
        for contract in (None, 1, 5):
            self.assertEqual(self.check(text, contract), [])
        for contract in (6, 7, 10):
            self.assertEqual(len(self.check(text, contract)), 2)

    def test_the_gateways_own_folders_are_left_alone(self):
        self.write("auth-two", "(y) {\n\t@in header Cookie *vps_auth_session=*\n}\n")
        self.assertEqual(self.check(catalogue="(x) {\n\t@in header Cookie *vps_auth_session=*\n}\n"), [])

    def test_the_renderer_refuses_and_writes_nothing(self):
        self.check(GATED.replace("\thandle {", "\t# scaffold-lint: open-path -- *: the app's own pages\n\thandle {") % OPEN)
        p = subprocess.run(["bash", str(DOCKER / "render-caddy-routes.sh"), str(self.root)], capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        self.assertIn("nobody can sign in on app.example.org", p.stderr)
        self.assertFalse((self.root / ".generated").exists())

    def test_server_shapes(self):
        """The shapes have older gateways, so they pass as they are. With a newer
        contract, exactly the blocks that would break are named."""
        expected = {"server1": ["app05:21", "app09:69", "app10:25"], "server2": ["app02:21", "app03:53", "app04:44"],
                    "server3": [], "server4": ["app02:9", "app03:3", "app03:21", "app03:22", "app03:89", "app03:119"],
                    "template": []}
        self.assertEqual(sorted(expected), sorted(p.name for p in SHAPES.iterdir() if p.is_dir()))
        for name, want in expected.items():
            with self.subTest(name):
                shutil.rmtree(self.root / "apps", True)
                shutil.copytree(SHAPES / name / "apps", self.root / "apps")
                catalogue = self.root / "apps/auth/auth.caddy"
                text = catalogue.read_text() if catalogue.exists() else ""
                self.assertEqual(self.check(contract=None, catalogue=text), [])
                found = self.check(contract=7, catalogue=text)
                self.assertEqual([re.sub(r"ERROR: apps/(\w+)/\w+\.caddy(:\d+):.*", r"\1\2", f) for f in found], want)


if __name__ == "__main__":
    unittest.main()
