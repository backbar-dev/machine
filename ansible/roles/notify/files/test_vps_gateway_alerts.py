#!/usr/bin/env python3
"""Tests for vps-gateway-alerts, against a fake docker that models ntfy's users,
access rules and tokens. Run: python3 ansible/roles/notify/files/test_vps_gateway_alerts.py
"""
import json
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE / "vps-gateway-alerts"
URL = "https://ntfy.clinic.example.org/alerts"

FAKE_DOCKER = r'''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
st_path = os.environ["FAKE_NTFY_STATE"]
st = json.load(open(st_path))
open(os.environ["FAKE_NTFY_ARGV"], "a").write(json.dumps(a) + "\n")
def save(): json.dump(st, open(st_path, "w"))
if a[:1] == ["ps"]:
    if st.get("running", True): print("abc123")
    sys.exit(0)
assert a[0] == "exec"
i = 1
env_names = []
while a[i] == "-e":
    env_names.append(a[i + 1]); i += 2
cmd = a[i + 2:]  # after the container id and "ntfy"
if " ".join(cmd[:2]) in st.get("fail", []):
    print("simulated failure"); sys.exit(1)
if cmd[:2] == ["user", "list"]:
    for u, d in st["users"].items():
        print("user %s (role: %s, tier: none)" % (u, d.get("role", "user")))
        if d.get("role") == "admin":
            print("- read-write access to all topics (admin role)")
        for t, p in d["access"].items():
            print("- %s access to topic %s" % (p, t))
elif cmd[:2] == ["user", "add"]:
    assert env_names == ["NTFY_PASSWORD"] and os.environ.get("NTFY_PASSWORD"), "password must come from the environment"
    assert os.environ["NTFY_PASSWORD"] not in " ".join(a)
    st["users"][cmd[-1]] = {"role": "user", "access": {}, "tokens": []}; save()
elif cmd[:2] == ["user", "change-role"]:
    st["users"][cmd[2]]["role"] = cmd[3]; save()
elif cmd[0] == "access" and cmd[1] == "--reset":
    st["users"][cmd[2]]["access"] = {}; save()
elif cmd[0] == "access":
    st["users"][cmd[1]]["access"][cmd[2]] = cmd[3]; save()
elif cmd[:2] == ["token", "list"]:
    for t in st["users"].get(cmd[2], {}).get("tokens", []): print("- " + t + " (no expiry)")
elif cmd[:2] == ["token", "add"]:
    st["counter"] = st.get("counter", 0) + 1
    t = "tk_" + ("%08d" % st["counter"]) + "abcdefghijklmnopqrstuvwxyz"[:20]
    st["users"][cmd[2]]["tokens"].append(t); save()
    print("token " + t + " created for user " + cmd[2])
elif cmd[:2] == ["token", "remove"]:
    st["users"][cmd[2]]["tokens"].remove(cmd[3]); save()
else:
    sys.exit(1)
'''


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = pathlib.Path(self.tmp.name)
        self.docker = d / "docker"
        self.docker.write_text(FAKE_DOCKER)
        self.docker.chmod(0o755)
        self.state = d / "state.json"
        self.argv = d / "argv.log"
        self.out = d / "etc" / "gateway-alerts.env"
        self.set_state({"users": {"admin": {"access": {}, "tokens": ["tk_adminadminadmin0000"]}}})  # gitleaks:allow (a made-up test value)

    def tearDown(self):
        self.tmp.cleanup()

    def set_state(self, st):
        self.state.write_text(json.dumps(st))

    def st(self):
        return json.loads(self.state.read_text())

    def run_script(self, url=URL):
        env = dict(os.environ, GATEWAY_ALERTS_FILE=str(self.out), GATEWAY_ALERTS_DOCKER=str(self.docker),
                   FAKE_NTFY_STATE=str(self.state), FAKE_NTFY_ARGV=str(self.argv), GATEWAY_ALERTS_URL=url)
        return subprocess.run([sys.executable, str(SCRIPT)], env=env, capture_output=True, text=True)

    def values(self):
        return dict(l.split("=", 1) for l in self.out.read_text().splitlines() if "=" in l and not l.startswith("#"))

    def test_makes_a_write_only_user_and_token_and_keeps_it(self):
        p = self.run_script()
        self.assertEqual(p.returncode, 0, p.stderr)
        user = self.st()["users"]["gateway-bot"]
        self.assertEqual(user["access"], {"alerts": "write-only"}, "write-only to one topic, nothing else")
        v = self.values()
        self.assertEqual(v["NTFY_URL"], URL)
        self.assertEqual(v["NTFY_TOKEN"], user["tokens"][0])
        self.assertNotEqual(v["NTFY_TOKEN"], "tk_adminadminadmin0000", "never the admin token")  # gitleaks:allow (a made-up test value)
        self.assertNotIn(v["NTFY_TOKEN"], p.stdout + p.stderr)
        self.assertEqual(stat.S_IMODE(self.out.stat().st_mode), 0o600)
        # A token never reaches a command line, and the user has no read rule.
        self.assertNotIn(v["NTFY_TOKEN"], self.argv.read_text())
        self.assertNotIn("read", json.dumps(user["access"]).replace("write-only", ""))
        # A second run changes nothing.
        before = self.argv.read_text().count("token\", \"add")
        p = self.run_script()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(self.st()["users"]["gateway-bot"]["tokens"]), 1)
        self.assertEqual(self.values()["NTFY_TOKEN"], v["NTFY_TOKEN"])
        self.assertEqual(self.argv.read_text().count("token\", \"add"), before)

    def test_only_this_user_and_this_topic_are_ever_touched(self):
        self.run_script()
        for line in self.argv.read_text().splitlines():
            a = json.loads(line)
            if "access" in a:
                self.assertIn(a[a.index("access") + 1:], (["gateway-bot", "alerts", "write-only"], ["--reset", "gateway-bot"]))
            if "user" in a and "add" in a:
                self.assertIn("gateway-bot", a)
                self.assertNotIn("--role=admin", a)
            self.assertNotIn("admin", a)

    def test_a_token_ntfy_no_longer_lists_is_replaced(self):
        self.run_script()
        self.set_state({"users": {"gateway-bot": {"access": {"alerts": "write-only"}, "tokens": []}}})
        p = self.run_script()
        self.assertEqual(p.returncode, 0, p.stderr)
        tokens = self.st()["users"]["gateway-bot"]["tokens"]
        self.assertEqual(len(tokens), 1)
        self.assertEqual(self.values()["NTFY_TOKEN"], tokens[0])

    def test_an_existing_user_gets_its_access_set_again(self):
        self.set_state({"users": {"gateway-bot": {"access": {"alerts": "read-write", "other": "read-write"}, "tokens": []}}})
        self.run_script()
        self.assertEqual(self.st()["users"]["gateway-bot"]["access"]["alerts"], "write-only")

    def test_extra_tokens_are_pruned_and_only_one_remains(self):
        self.run_script()
        keep = self.values()["NTFY_TOKEN"]
        # Someone minted more through the account API.
        st = self.st(); st["users"]["gateway-bot"]["tokens"] += ["tk_minted1aaaaaaaaaaaa", "tk_minted2aaaaaaaaaaaa"]; self.set_state(st)  # gitleaks:allow (made-up test values)
        p = self.run_script()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.st()["users"]["gateway-bot"]["tokens"], [keep])
        self.assertEqual(self.values()["NTFY_TOKEN"], keep)

    def test_a_replaced_token_leaves_no_old_ones_behind(self):
        for _ in range(3):
            st = self.st() if self.state.exists() else {}
            self.run_script()
            st = self.st(); st["users"]["gateway-bot"]["tokens"] = ["tk_oldoneaaaaaaaaaaaaaa", "tk_oldtwoaaaaaaaaaaaaaa"]; self.set_state(st)  # gitleaks:allow (made-up test values)
            p = self.run_script()
            self.assertEqual(p.returncode, 0, p.stderr)
            tokens = self.st()["users"]["gateway-bot"]["tokens"]
            self.assertEqual(len(tokens), 1)
            self.assertEqual(self.values()["NTFY_TOKEN"], tokens[0])

    def test_a_promoted_user_is_returned_to_a_plain_write_only_user(self):
        self.run_script()
        st = self.st(); st["users"]["gateway-bot"]["role"] = "admin"
        st["users"]["gateway-bot"]["access"] = {"alerts": "write-only", "everything": "read-write"}; self.set_state(st)
        p = self.run_script()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("repaired", p.stdout)
        u = self.st()["users"]["gateway-bot"]
        self.assertEqual((u["role"], u["access"]), ("user", {"alerts": "write-only"}))

    def test_an_extra_grant_alone_is_removed(self):
        self.run_script()
        st = self.st(); st["users"]["gateway-bot"]["access"]["other"] = "read-only"; self.set_state(st)
        self.run_script()
        self.assertEqual(self.st()["users"]["gateway-bot"]["access"], {"alerts": "write-only"})

    def test_a_transient_failure_never_blanks_a_working_token(self):
        self.run_script()
        before = self.out.read_text()
        for failing in (["user list"], ["token list"], ["user list", "token list"]):
            st = self.st(); st["fail"] = failing; self.set_state(st)
            p = self.run_script()
            self.assertNotEqual(p.returncode, 0, failing)
            self.assertEqual(self.out.read_text(), before, failing)
            self.assertEqual(len(self.st()["users"]["gateway-bot"]["tokens"]), 1)

    def test_a_failure_before_any_file_exists_writes_the_address_only(self):
        self.set_state({"fail": ["user list"], "users": {}})
        p = self.run_script()
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.values(), {"NTFY_URL": URL})

    def test_without_ntfy_running_only_the_address_is_written(self):
        self.set_state({"running": False, "users": {}})
        p = self.run_script()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.values(), {"NTFY_URL": URL})

    def test_an_address_that_is_not_https_is_refused(self):
        p = self.run_script("http://ntfy.example.org/alerts")
        self.assertEqual(p.returncode, 2)
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
