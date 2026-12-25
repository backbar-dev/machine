#!/usr/bin/env python3
"""Tests for scripts/server/heartbeat-setup.py, with stand-ins for aws, sops
and set-app-secret.sh, and a loopback HTTP server in place of ntfy.sh.

The stand-in aws keeps its state in a JSON file and logs every command line;
deploying the stack posts SNS's confirmation request to the stand-in topic,
and setting the alarm to ALARM posts the alarm's message, as the real
services would through the subscription's templates.

Run: python3 scripts/tests/test_heartbeat_setup.py
"""

import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SCRIPT = os.path.join(ROOT, "scripts", "server", "heartbeat-setup.py")
SECRET = "wJalrXUtnFEMIheartbeatSECRETkey0123456789"  # gitleaks:allow (a made-up test value)
KEY_ID = "AKIAHEARTBEATNEW0001"
TOKEN = "2336412f37fb687f5d51e6e241d09c805a5a57b30d712f79"  # gitleaks:allow (a made-up test value)

FAKE_AWS = r'''
import json, os, sys, time
args = sys.argv[1:]
state_path = os.environ["FAKE_AWS_STATE"]
state = json.load(open(state_path))
with open(os.environ["FAKE_AWS_LOG"], "a") as log:
    log.write(json.dumps(args) + "\n")
def save():
    json.dump(state, open(state_path, "w"))
def post(topic, title, message):
    with open(os.environ["FAKE_NTFY_MESSAGES"], "a") as f:
        f.write(json.dumps({"id": os.urandom(6).hex(), "topic": topic, "time": int(time.time()) + state.get("clock", 0), "event": "message",
                            "title": title, "message": message}) + "\n")
def opt(name):
    return args[args.index(name) + 1] if name in args else None
while args and args[0] in ("--profile", "--region", "--output"):
    args = args[2:]
cmd = [a for a in args if not a.startswith("--")][:2]
rest = args
if args[:2] == ["configure", "export-credentials"]:
    print(json.dumps(state["creds"])); sys.exit(0)
# drop global options anywhere
clean = []
skip = False
for a in args:
    if skip: skip = False; continue
    if a in ("--region", "--output", "--profile"): skip = True; continue
    clean.append(a)
args = clean
svc, op = args[0], args[1]
arn = "arn:aws:sns:ap-southeast-2:123456789012:backbar-heartbeat-" + state["server"]
if (svc, op) == ("cloudformation", "describe-stacks"):
    if not state.get("stack"):
        print("An error occurred (ValidationError): Stack with id x does not exist", file=sys.stderr); sys.exit(254)
    print(json.dumps({"Stacks": [state["stack"]]})); sys.exit(0)
if (svc, op) == ("cloudformation", "deploy"):
    assert opt("--parameter-overrides") == "file:///dev/stdin"
    params = {p["ParameterKey"]: p["ParameterValue"] for p in json.loads(sys.stdin.read())}
    state["params"] = params
    if not state.get("stack"):
        user = "backbar-heartbeat-" + params["ServerName"]
        state["stack"] = {"StackName": user, "StackStatus": "CREATE_COMPLETE", "Outputs": [
            {"OutputKey": "TopicArn", "OutputValue": arn},
            {"OutputKey": "AlarmName", "OutputValue": user},
            {"OutputKey": "HeartbeatUserName", "OutputValue": user}]}
        state["sub"] = {"Protocol": "https", "SubscriptionArn": "PendingConfirmation"}
        if state.get("send_confirmation", True):
            post(params["NtfyTopicUrl"].rsplit("/", 1)[1], "Amazon SNS asks to confirm the heartbeat",
                 "heartbeat-setup.py confirms this subscription with the token below, so the link needs no action. "
                 "Token: %s SubscribeURL: https://sns.ap-southeast-2.amazonaws.com/?Action=ConfirmSubscription"
                 "&TopicArn=%s&Token=%s" % (state["token"], arn, state["token"]))
    state["topic"] = params["NtfyTopicUrl"].rsplit("/", 1)[1]
    save(); print(""); sys.exit(0)
if (svc, op) == ("iam", "list-access-keys"):
    print(json.dumps({"AccessKeyMetadata": [{"AccessKeyId": k} for k in state["keys"]]})); sys.exit(0)
if (svc, op) == ("iam", "create-access-key"):
    state["keys"].append(state["new_key"][0]); save()
    print(json.dumps({"AccessKey": {"UserName": opt("--user-name"), "AccessKeyId": state["new_key"][0],
                                    "SecretAccessKey": state["new_key"][1], "Status": "Active"}})); sys.exit(0)
if (svc, op) == ("sns", "list-subscriptions-by-topic"):
    print(json.dumps({"Subscriptions": [state["sub"]] if state.get("sub") else []})); sys.exit(0)
if (svc, op) == ("sns", "confirm-subscription"):
    if opt("--token") != state["token"]:
        print("An error occurred (InvalidParameter): bad token", file=sys.stderr); sys.exit(254)
    state["sub"]["SubscriptionArn"] = arn + ":1111"
    state["authenticated"] = opt("--authenticate-on-unsubscribe") == "true"
    save(); print(json.dumps({"SubscriptionArn": arn + ":1111"})); sys.exit(0)
if (svc, op) == ("sns", "get-subscription-attributes"):
    print(json.dumps({"Attributes": {"ConfirmationWasAuthenticated": "true" if state.get("authenticated") else "false",
                                     "RawMessageDelivery": "true"}})); sys.exit(0)
if (svc, op) == ("cloudwatch", "describe-alarms"):
    print(json.dumps({"MetricAlarms": [{"AlarmName": opt("--alarm-names"), "StateValue": state["alarm"]}]})); sys.exit(0)
if (svc, op) == ("cloudwatch", "describe-alarm-history"):
    if state.get("history_refused"):
        print("An error occurred (AccessDenied): not authorized", file=sys.stderr); sys.exit(254)
    assert opt("--history-item-type") == "Action"
    print(json.dumps({"AlarmHistoryItems": [
        {"Timestamp": t, "HistorySummary": "Successfully executed action " + arn} for t in state.get("history", [])]})); sys.exit(0)
if (svc, op) == ("cloudwatch", "set-alarm-state"):
    new = opt("--state-value")
    if new == "ALARM" and state.get("raises_first") and state["alarm"] != "ALARM":
        # CloudWatch's own evaluation comes first, so the test changes nothing.
        state["alarm"] = "ALARM"
        if state["raises_first"] != "forged":
            state.setdefault("history", []).append("2026-12-25T01:00:0%dZ" % len(state.get("history", [])))
        post(state["topic"], state["server"] + " has stopped sending its heartbeat",
             "CloudWatch recorded this reason: no datapoints were received")
    changed = new != state["alarm"]
    state["alarm"] = new; save()
    if changed and new == "ALARM" and state.get("deliver", True):
        post(state["topic"], state["server"] + " has stopped sending its heartbeat",
             "AWS has received no heartbeat from %s. CloudWatch recorded this reason: %s"
             % (state["server"], opt("--state-reason")))
    sys.exit(0)
print("fake aws: unexpected " + " ".join(args), file=sys.stderr); sys.exit(2)
'''

FAKE_SOPS = r'''
import sys, os
args = sys.argv[1:]
assert args[0] == "--decrypt", args
sys.stdout.write(open(args[-1]).read())
'''

FAKE_SET_SECRET = r'''#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$*" >> "$FAKE_SECRET_LOG"
case "$1" in --recovery) file=secrets/recovery.sops ;; --host) file=secrets/host/vars.env.sops ;; *) exit 2 ;; esac
value="$(cat)"
mkdir -p "$(dirname "$file")"
touch "$file"
grep -v "^$2=" "$file" > "$file.tmp" || true
printf '%s=%s\n' "$2" "$value" >> "$file.tmp"
mv "$file.tmp" "$file"
echo "set-app-secret: $2 set in $file"
'''


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def write_json(path, value):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(value, fh)


class Ntfy(http.server.BaseHTTPRequestHandler):
    messages_path = None
    requests = []

    def do_GET(self):
        Ntfy.requests.append(self.path)
        url = urllib.parse.urlsplit(self.path)
        topic = url.path.strip("/").split("/")[0]
        q = dict(urllib.parse.parse_qsl(url.query))
        lines = []
        if os.path.exists(Ntfy.messages_path):
            for line in read(Ntfy.messages_path).splitlines():
                m = json.loads(line)
                since = q.get("since", "")
                if m["topic"] == topic and (not since.isdigit() or m["time"] >= int(since)):
                    lines.append(json.dumps(m))
        body = ("\n".join(lines) + "\n").encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class Setup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Ntfy)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.repo = os.path.join(d, "repo")
        self.bin = os.path.join(d, "bin")
        os.makedirs(os.path.join(self.repo, "scripts"))
        os.makedirs(os.path.join(self.repo, "secrets", "host"))
        os.makedirs(self.bin)
        write_json(os.path.join(self.repo, ".sops.yaml"), {})
        for name, body in (("aws", FAKE_AWS), ("sops", FAKE_SOPS)):
            path = os.path.join(self.bin, name)
            with open(path, "w") as fh:
                fh.write(f"#!{sys.executable}\n" + body)
            os.chmod(path, 0o755)
        path = os.path.join(self.repo, "scripts", "set-app-secret.sh")
        with open(path, "w") as fh:
            fh.write(FAKE_SET_SECRET)
        os.chmod(path, 0o755)
        self.state_path = os.path.join(d, "state.json")
        self.log = os.path.join(d, "aws.log")
        self.secret_log = os.path.join(d, "secret.log")
        self.messages = os.path.join(d, "messages.jsonl")
        Ntfy.messages_path = self.messages
        self.state({"server": "club-prod", "alarm": "INSUFFICIENT_DATA", "keys": [], "token": TOKEN,
                    "new_key": [KEY_ID, SECRET],
                    "creds": {"Version": 1, "AccessKeyId": "ASIATEMPORARY0001", "SecretAccessKey": "tmpsecret",
                              "SessionToken": "tok", "Expiration": "2026-12-07T10:00:00Z"}})

    def tearDown(self):
        self.tmp.cleanup()

    def state(self, value=None, **over):
        if value is None:
            value = json.loads(read(self.state_path))
        value.update(over)
        write_json(self.state_path, value)
        return value

    def run_cmd(self, *args, env_over=None):
        env = {"PATH": self.bin + ":/usr/bin:/bin", "HOME": self.tmp.name, "SERVER_ROOT": self.repo,
               "FAKE_AWS_STATE": self.state_path, "FAKE_AWS_LOG": self.log, "FAKE_SECRET_LOG": self.secret_log,
               "FAKE_NTFY_MESSAGES": self.messages, "NTFY_BASE": self.base, "HEARTBEAT_POLL_SECS": "0.05",
               "HEARTBEAT_WAIT_SECS": "2"}
        env.update(env_over or {})
        return subprocess.run([sys.executable, SCRIPT, *args], cwd=self.repo, env=env, capture_output=True,
                              text=True, timeout=120)

    def aws_calls(self):
        if not os.path.exists(self.log):
            return []
        return [json.loads(line) for line in read(self.log).splitlines()]

    def ops(self):
        out = []
        for c in self.aws_calls():
            words = [a for i, a in enumerate(c) if not a.startswith("--") and (i == 0 or c[i - 1] not in
                     ("--region", "--output", "--profile"))]
            out.append(" ".join(words[:2]))
        return out

    def recovery(self):
        path = os.path.join(self.repo, "secrets", "recovery.sops")
        return dict(l.split("=", 1) for l in read(path).splitlines()) if os.path.exists(path) else {}

    def host_vars(self):
        path = os.path.join(self.repo, "secrets", "host", "vars.env.sops")
        return dict(l.split("=", 1) for l in read(path).splitlines()) if os.path.exists(path) else {}

    def assert_quiet(self, p, url):
        out = p.stdout + p.stderr
        topic = url.rsplit("/", 1)[1]
        for value in (url, topic, SECRET, KEY_ID, TOKEN):
            self.assertNotIn(value, out)

    def test_long_lived_key_is_refused(self):
        self.state(creds={"Version": 1, "AccessKeyId": "AKIALONGLIVED0001", "SecretAccessKey": "x"})
        p = self.run_cmd("setup", "--server", "club-prod")
        self.assertEqual(p.returncode, 1)
        self.assertIn("aws login", p.stderr)
        self.assertEqual(self.ops(), ["configure export-credentials"])
        self.assertNotIn("x", p.stdout.replace("aws login", "").split("heartbeat-setup:")[0])

    def test_temporary_key_without_expiry_is_refused(self):
        self.state(creds={"Version": 1, "AccessKeyId": "ASIANOEXPIRY0001", "SecretAccessKey": "x"})
        p = self.run_cmd("setup", "--server", "club-prod")
        self.assertEqual(p.returncode, 1)
        self.assertIn("aws login", p.stderr)
        self.assertEqual(self.ops(), ["configure export-credentials"])

    def test_full_setup_then_a_second_run_changes_nothing(self):
        p = self.run_cmd("setup", "--server", "club-prod")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        url = self.recovery()["HEARTBEAT_NTFY_URL"]
        self.assertRegex(url, r"^https://ntfy\.sh/[A-Za-z0-9_-]{32}$")
        self.assert_quiet(p, url)
        hv = self.host_vars()
        self.assertEqual(hv["notify_heartbeat_aws_access_key_id"], KEY_ID)
        self.assertEqual(hv["notify_heartbeat_aws_secret_access_key"], SECRET)
        # The URL, the key and the secret were never on a command line.
        argv_text = read(self.log) + read(self.secret_log)
        for value in (url, url.rsplit("/", 1)[1], SECRET):
            self.assertNotIn(value, argv_text)
        st = self.state()
        self.assertEqual(st["params"]["NtfyTopicUrl"], url)
        self.assertEqual(st["params"]["ServerName"], "club-prod")
        self.assertTrue(st["authenticated"])
        confirm = [c for c in self.aws_calls() if "confirm-subscription" in c][0]
        self.assertEqual(confirm[confirm.index("--authenticate-on-unsubscribe") + 1], "true")
        alarm = [c for c in self.aws_calls() if "set-alarm-state" in c]
        self.assertEqual(alarm[-1][alarm[-1].index("--state-value") + 1], "ALARM")
        self.assertTrue(alarm[-1][alarm[-1].index("--state-reason") + 1].startswith("Backbar commissioning test"))
        ev_path = os.path.join(self.repo, "commissioning", "evidence", "heartbeat.json")
        text = read(ev_path)
        ev = json.loads(text)
        self.assertEqual((ev["schema"], ev["step"], ev["holds"]), (1, "heartbeat", True))
        for value in (url, url.rsplit("/", 1)[1], SECRET, KEY_ID, TOKEN, "ntfy.sh/"):
            self.assertNotIn(value, text)
        self.assertTrue(any(o["check"] == "test-alarm" and o["arrived"] for o in ev["observations"]))
        # The token was looked for in the last hour.
        self.assertTrue(any("since=1h" in r for r in Ntfy.requests))

        secrets_before = read(self.secret_log)
        p = self.run_cmd("setup", "--server", "club-prod")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assert_quiet(p, url)
        self.assertEqual(read(self.secret_log), secrets_before)
        self.assertEqual(self.recovery()["HEARTBEAT_NTFY_URL"], url)
        self.assertEqual(self.ops().count("iam create-access-key"), 1)
        self.assertEqual(self.ops().count("sns confirm-subscription"), 1)

        status = self.run_cmd("status", "--server", "club-prod", "--json")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertEqual(json.loads(status.stdout)["state"], "done")

    def test_status_before_setup_is_todo(self):
        p = self.run_cmd("status", "--server", "club-prod", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        got = json.loads(p.stdout)
        self.assertEqual((got["step"], got["state"]), ("heartbeat", "todo"))
        self.assertNotIn("cloudformation deploy", self.ops())

    def test_dry_run_changes_nothing(self):
        p = self.run_cmd("setup", "--server", "club-prod", "--dry-run")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertFalse(os.path.exists(self.secret_log))
        self.assertNotIn("cloudformation deploy", self.ops())
        self.assertFalse(os.path.exists(os.path.join(self.repo, "commissioning")))

    def test_a_key_the_repo_does_not_hold_is_left_alone(self):
        self.state(keys=["AKIAFOREIGNKEY00001"])
        p = self.run_cmd("setup", "--server", "club-prod")
        self.assertEqual(p.returncode, 1)
        self.assertIn("IAM console", p.stderr)
        self.assertNotIn("iam create-access-key", self.ops())
        self.assertNotIn("delete", " ".join(self.ops()))

    def test_a_key_id_without_its_secret_is_not_held(self):
        # A key whose secret never reached the repo cannot be recovered, so a
        # resumed run must not report it as held (final review, 2026-12-07).
        path = os.path.join(self.repo, "secrets", "host", "vars.env.sops")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(f"notify_heartbeat_aws_access_key_id={KEY_ID}\n")
        self.state(keys=[KEY_ID])
        p = self.run_cmd("setup", "--server", "club-prod")
        self.assertEqual(p.returncode, 1)
        self.assertIn("IAM console", p.stderr)
        self.assertNotIn("iam create-access-key", self.ops())

    def test_a_proven_path_with_the_alarm_ok_is_not_retested(self):
        p = self.run_cmd("setup", "--server", "club-prod")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.state(alarm="OK")
        before = len([c for c in self.aws_calls() if "set-alarm-state" in c])
        p = self.run_cmd("setup", "--server", "club-prod")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        after = len([c for c in self.aws_calls() if "set-alarm-state" in c])
        self.assertEqual(before, after, "a proven, OK heartbeat was tested again")
        # The proof of another server's alarm, from before the alias changed.
        path = os.path.join(self.repo, "commissioning", "evidence", "heartbeat.json")
        proof = read(path).replace("backbar-heartbeat-club-prod", "backbar-heartbeat-club-old")
        with open(path, "w") as fh:
            fh.write(proof)
        p = self.run_cmd("setup", "--server", "club-prod")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertGreater(len([c for c in self.aws_calls() if "set-alarm-state" in c]), after)

    def test_alarm_already_in_alarm_is_reset_silently_first(self):
        self.state(alarm="ALARM")
        p = self.run_cmd("setup", "--server", "club-prod")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        states = [c[c.index("--state-value") + 1] for c in self.aws_calls() if "set-alarm-state" in c]
        self.assertEqual(states, ["INSUFFICIENT_DATA", "ALARM"])

    def test_test_alarm_that_never_arrives_does_not_hold(self):
        self.state(deliver=False)
        p = self.run_cmd("enable", "--server", "club-prod", "--no-commit", env_over={"HEARTBEAT_PROGRESS_SECS": "0.1"})
        self.assertEqual(p.returncode, 4, p.stdout + p.stderr)
        self.assertIn("still waiting for the message", p.stdout)
        ev = json.loads(read(os.path.join(self.repo, "commissioning", "evidence", "heartbeat.json")))
        self.assertFalse(ev["holds"])

    def test_cloudwatch_raising_the_alarm_before_the_test_is_a_proof_too(self):
        self.state(raises_first=True, clock=-3600)  # and this computer's clock is an hour ahead
        p = self.run_cmd("setup", "--server", "club-prod")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        ev = json.loads(read(os.path.join(self.repo, "commissioning", "evidence", "heartbeat.json")))
        test = [o for o in ev["observations"] if o["check"] == "test-alarm"][0]
        self.assertEqual((ev["holds"], test["arrived"], test["raised_by_test"]), (True, True, False))
        # The same message, still on the topic, proves nothing the next time.
        self.state(deliver=False, raises_first=False)
        p = self.run_cmd("setup", "--server", "club-prod", "--retest")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)

    def test_a_message_that_the_alarm_did_not_send_is_no_proof(self):
        for name, state in (("the history shows nothing sent", {"raises_first": "forged"}),
                            ("the history cannot be read", {"raises_first": True, "history_refused": True})):
            with self.subTest(name):
                self.tearDown(); self.setUp()
                self.state(**state)
                p = self.run_cmd("setup", "--server", "club-prod")
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                ev = json.loads(read(os.path.join(self.repo, "commissioning", "evidence", "heartbeat.json")))
                self.assertFalse(ev["holds"])
        # This run's own code is enough where the history cannot be read.
        self.tearDown(); self.setUp()
        self.state(history_refused=True)
        p = self.run_cmd("setup", "--server", "club-prod")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_missing_confirmation_stops_for_a_person(self):
        self.state(send_confirmation=False)
        p = self.run_cmd("setup", "--server", "club-prod")
        self.assertEqual(p.returncode, 1)
        self.assertIn("SNS console", p.stderr)
        self.assertNotIn("sns confirm-subscription", self.ops())

    def test_existing_url_is_reused(self):
        url = "https://ntfy.sh/" + "Q" * 30
        with open(os.path.join(self.repo, "secrets", "recovery.sops"), "w") as fh:
            fh.write(f"BINARYLANE_TOKEN=x\nHEARTBEAT_NTFY_URL={url}\n")
        p = self.run_cmd("setup", "--server", "club-prod")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.state()["params"]["NtfyTopicUrl"], url)
        self.assertNotIn("--recovery", read(self.secret_log))
        self.assert_quiet(p, url)

    def test_bad_stored_url_is_refused(self):
        with open(os.path.join(self.repo, "secrets", "recovery.sops"), "w") as fh:
            fh.write("HEARTBEAT_NTFY_URL=https://ntfy.sh/short\n")
        p = self.run_cmd("setup", "--server", "club-prod")
        self.assertEqual(p.returncode, 1)
        self.assertNotIn("cloudformation deploy", self.ops())

    def test_ntfy_base_must_be_loopback(self):
        p = self.run_cmd("setup", "--server", "club-prod", env_over={"NTFY_BASE": "https://ntfy.example.com"})
        self.assertEqual(p.returncode, 1)
        self.assertIn("loopback", p.stderr)

    def test_bad_names_are_refused(self):
        for args in (["--server", "Club"], ["--server", "club-prod", "--region", "x;y"],
                     ["--server", "club-prod", "--profile", "a b"]):
            p = self.run_cmd("setup", *args)
            self.assertEqual(p.returncode, 1, args)
        self.assertEqual(self.ops(), [])

    def test_qr_shows_the_url_as_text_without_qrencode(self):
        url = "https://ntfy.sh/" + "Z" * 32
        with open(os.path.join(self.repo, "secrets", "recovery.sops"), "w") as fh:
            fh.write(f"HEARTBEAT_NTFY_URL={url}\n")
        p = self.run_cmd("qr")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(url, p.stdout)
        self.assertIn("type this topic URL", p.stdout)
        self.assertNotIn("QR code", p.stdout)
        self.assertNotIn("ntfy app", self.run_cmd("qr", "--address-only").stdout)

    # --- enable: the one command for a server without the heartbeat ---------

    INVENTORY = ("all:\n  children:\n    servers:\n      hosts:\n        club-prod:\n"
                 "          ansible_host: 192.0.2.10\n          provision_data_class: public\n")

    def git_repo(self, ini=False):
        def git(*a):
            return subprocess.run(["git", *a], cwd=self.repo, capture_output=True, text=True, check=True).stdout
        os.makedirs(os.path.join(self.repo, "ansible"))
        with open(os.path.join(self.repo, "ansible", "inventory.yml"), "w") as fh:
            fh.write(self.INVENTORY)
        if ini:
            with open(os.path.join(self.repo, "ansible", "hosts"), "w") as fh:
                fh.write("[servers]\n# a comment ansible_host=x\nclub-prod ansible_host=192.0.2.10 ansible_user=deploy\n\n[servers:vars]\nfoo=1\n")
            with open(os.path.join(self.repo, "secrets", "recovery.sops"), "w") as fh:
                fh.write("ANSIBLE_HOSTS_B64=old\n")
        git("init", "-q", "-b", "main")
        git("config", "user.email", "t@example.org")
        git("config", "user.name", "T")
        git("config", "commit.gpgsign", "false")
        git("add", "-A")
        git("commit", "-q", "-m", "start")
        return git

    def test_enable_sets_up_turns_on_and_commits_once(self):
        git = self.git_repo()
        p = self.run_cmd("enable")  # no --server: the inventory names the host
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.state()["params"]["ServerName"], "club-prod")
        self.assertIn('notify_heartbeat_region: "ap-southeast-2"', read(os.path.join(self.repo, "ansible", "inventory.yml")))
        self.assertIn("notify_heartbeat_cloudwatch: true", read(os.path.join(self.repo, "ansible", "inventory.yml")))
        files = git("show", "--name-only", "--format=%s", "HEAD").splitlines()
        self.assertEqual(files[0], "heartbeat: CloudWatch dead-man for club-prod")
        for f in ("ansible/inventory.yml", "secrets/host/vars.env.sops", "secrets/recovery.sops",
                  "commissioning/evidence/heartbeat.json"):
            self.assertIn(f, files)
        self.assertEqual(git("status", "--porcelain").strip(), "")
        commits = git("rev-list", "--count", "HEAD").strip()
        # A second run is silent: no new key, no test alarm, no commit.
        alarms = len([c for c in self.aws_calls() if "set-alarm-state" in c])
        p = self.run_cmd("enable")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(git("rev-list", "--count", "HEAD").strip(), commits, git("show", "--stat", "HEAD"))
        self.assertEqual(len([c for c in self.aws_calls() if "set-alarm-state" in c]), alarms)
        self.assertEqual(self.ops().count("iam create-access-key"), 1)

    def test_enable_no_commit_leaves_the_files_changed(self):
        git = self.git_repo()
        before = git("rev-list", "--count", "HEAD").strip()
        p = self.run_cmd("enable", "--no-commit")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(git("rev-list", "--count", "HEAD").strip(), before)
        self.assertIn("ansible/inventory.yml", git("status", "--porcelain"))

    def test_enable_also_updates_the_ini_inventory_and_reseals_it(self):
        self.git_repo(ini=True)
        p = self.run_cmd("enable", "--region", "eu-north-1")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        ini = read(os.path.join(self.repo, "ansible", "hosts"))
        self.assertIn("club-prod ansible_host=192.0.2.10 ansible_user=deploy notify_heartbeat_region=eu-north-1 notify_heartbeat_cloudwatch=true", ini)
        self.assertIn("# a comment ansible_host=x\n", ini)
        import base64
        self.assertEqual(self.recovery()["ANSIBLE_HOSTS_B64"], base64.b64encode(ini.encode()).decode())

    def test_enable_uses_notify_heartbeat_server_for_the_stack_name(self):
        self.git_repo()
        path = os.path.join(self.repo, "ansible", "inventory.yml")
        with open(path, "a") as fh:
            fh.write("          notify_heartbeat_server: other-name\n")
        self.state(server="other-name")
        p = self.run_cmd("enable", "--no-commit")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.state()["params"]["ServerName"], "other-name")

    def test_enable_does_not_turn_on_when_the_test_alarm_never_arrives(self):
        self.git_repo()
        self.state(deliver=False)
        p = self.run_cmd("enable")
        self.assertEqual(p.returncode, 4)
        self.assertNotIn("notify_heartbeat_cloudwatch", read(os.path.join(self.repo, "ansible", "inventory.yml")))

    def test_enable_dry_run_changes_nothing(self):
        git = self.git_repo()
        p = self.run_cmd("enable", "--dry-run")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(git("status", "--porcelain").strip(), "")
        self.assertNotIn("cloudformation deploy", self.ops())


if __name__ == "__main__":
    unittest.main()
