#!/usr/bin/env python3
"""Tests for `setup.sh deploy-trigger`, with a stand-in sops that reads plain
files and a stand-in set-app-secret.sh that writes them.

Run: python3 scripts/tests/test_setup_deploy_trigger.py
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
APP, HOST = "secrets/apps/ntfy/.env.sops", "secrets/host/vars.env.sops"
ADMIN = "admin:$2a$10$" + "a" * 53 + ":admin"
SOPS = "#!/bin/sh\nfor f; do :; done\nexec cat \"$f\"\n"
SET = """#!/usr/bin/env python3
import os, sys
host = sys.argv[1] == "--host"
path, key = (os.environ["H"] if host else os.environ["F"]), sys.argv[2]
lines = [x for x in open(path).read().splitlines() if not x.startswith(key + "=")]
open(path, "w").write("\\n".join(lines + [key + "=" + sys.stdin.read()]) + "\\n")
"""


class DeployTrigger(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)
        shutil.copytree(ROOT + "/scripts/server/lib", self.d + "/s/lib")
        shutil.copy(ROOT + "/scripts/server/setup.sh", self.d + "/s/setup.sh")
        # setup.sh runs it as "bash set-app-secret.sh".
        self.write("s/set.py", SET)
        self.write("s/set-app-secret.sh", 'exec python3 "$(dirname "$0")/set.py" "$@"\n')
        self.write("bin/sops", SOPS, 0o755)
        # A hash in the form ntfy reads, so that the test needs no bcrypt.
        self.write("bin/htpasswd", "#!/bin/sh\ncat >/dev/null\necho 'admin:$2y$10$" + "b" * 53 + "'\n", 0o755)
        self.write("repo/docker-compose.yml", "include: []\n")
        for d in ("scaffold", "scripts", "apps/ntfy"):
            os.makedirs(self.d + "/repo/" + d)
        self.write("repo/" + APP, f"NTFY_AUTH_USERS='{ADMIN}'\nNTFY_AUTH_TOKENS=admin:tk_host\n")
        self.write("repo/" + HOST, "notify_ntfy_token=tk_host\n")

    def write(self, path, text, mode=0o644):
        path = os.path.join(self.d, path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, mode)

    def read(self, path):
        with open(os.path.join(self.d, "repo", path)) as f:
            return dict(line.split("=", 1) for line in f.read().splitlines())

    def run_it(self, code=0):
        env = dict(os.environ, SERVER_ROOT=self.d + "/repo", PATH=self.d + "/bin:" + os.environ["PATH"],
                   F=self.d + "/repo/" + APP, H=self.d + "/repo/" + HOST)
        r = subprocess.run(["bash", self.d + "/s/setup.sh", "deploy-trigger"], env=env, text=True,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertEqual(r.returncode, code, r.stdout)
        return r.stdout

    def test_it_declares_the_user_its_topic_and_its_token(self):
        out = self.run_it()
        app, host = self.read(APP), self.read(HOST)
        topic, token = host["deploy_push_trigger_url"].rsplit("/", 1)[1], host["deploy_push_trigger_token"]
        self.assertRegex(host["deploy_push_trigger_url"], r"^http://127\.0\.0\.1:8080/deploy-[0-9a-f]{16}$")
        self.assertRegex(token, r"^tk_[a-z0-9]{29}$")
        self.assertEqual(app["NTFY_AUTH_USERS"], f"'{ADMIN},deploy-trigger:$2a$10${'b' * 53}:user'")
        self.assertEqual(app["NTFY_AUTH_TOKENS"], "admin:tk_host,deploy-trigger:" + token)
        self.assertEqual(app["NTFY_AUTH_ACCESS"], f"deploy-trigger:{topic}:rw")
        self.assertEqual(host["notify_ntfy_token"], "tk_host")
        for secret in (token, topic, "b" * 53):
            self.assertNotIn(secret, out)

    def test_a_second_run_changes_nothing(self):
        self.run_it()
        before = self.read(APP), self.read(HOST)
        self.run_it()
        self.assertEqual((self.read(APP), self.read(HOST)), before)

    def test_it_keeps_a_topic_and_token_the_server_already_uses(self):
        self.write("repo/" + HOST, "deploy_push_trigger_url=http://127.0.0.1:8080/mine\ndeploy_push_trigger_token=tk_mine\n")
        self.run_it()
        self.assertEqual(self.read(HOST), {"deploy_push_trigger_url": "http://127.0.0.1:8080/mine", "deploy_push_trigger_token": "tk_mine"})
        self.assertEqual(self.read(APP)["NTFY_AUTH_ACCESS"], "deploy-trigger:mine:rw")
        self.assertIn("deploy-trigger:tk_mine", self.read(APP)["NTFY_AUTH_TOKENS"])

    def test_a_changed_token_or_topic_replaces_the_earlier_one(self):
        self.run_it()
        app = open(self.d + "/repo/" + APP).read()
        app = app.replace("NTFY_AUTH_ACCESS=", "NTFY_AUTH_ACCESS=reader:news:ro,").replace("tk_host,", "tk_host,reader:tk_reader,")
        self.write("repo/" + APP, app)
        for url, token in (("http://127.0.0.1:8080/mine", "tk_first"), ("http://127.0.0.1:8080/mine", "tk_second"),
                           ("http://127.0.0.1:8080/other", "tk_second")):
            self.write("repo/" + HOST, f"deploy_push_trigger_url={url}\ndeploy_push_trigger_token={token}\n")
            self.run_it()
            app = self.read(APP)
            self.assertEqual(app["NTFY_AUTH_TOKENS"], "admin:tk_host,reader:tk_reader,deploy-trigger:" + token)
            self.assertEqual(app["NTFY_AUTH_ACCESS"], f"reader:news:ro,deploy-trigger:{url.rsplit('/', 1)[1]}:rw")
            self.assertEqual(app["NTFY_AUTH_USERS"].count("deploy-trigger:"), 1)

    def test_it_stops_at_a_list_in_quotation_marks(self):
        for line in ("NTFY_AUTH_TOKENS='admin:tk_host'", "NTFY_AUTH_TOKENS=admin:tk_host\nNTFY_AUTH_ACCESS=\"reader:news:ro\""):
            self.write("repo/" + APP, f"NTFY_AUTH_USERS='{ADMIN}'\n{line}\n")
            before = self.read(APP), self.read(HOST)
            self.assertIn("starts with a quotation mark, so nothing was written", self.run_it(1))
            self.assertEqual((self.read(APP), self.read(HOST)), before)

    def test_it_asks_for_the_admin_user_first(self):
        self.write("repo/" + APP, "NTFY_ALERT_TOPIC=alerts\n")
        self.assertTrue(re.search("run bash scripts/setup.sh ntfy-password first", self.run_it(1)))
        self.assertEqual(self.read(APP), {"NTFY_ALERT_TOPIC": "alerts"})


if __name__ == "__main__":
    unittest.main()
