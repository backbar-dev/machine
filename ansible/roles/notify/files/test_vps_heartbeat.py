#!/usr/bin/env python3
"""Tests for vps-heartbeat: one signed PutMetricData call, sent to a local
HTTP server that stands in for CloudWatch.

The signature is checked twice: the signer is run against the AWS SigV4 test
suite's "get-vanilla" vector, and the test recomputes the signature of each
request the server receives with its own independent SigV4 code.

Run: python3 ansible/roles/notify/files/test_vps_heartbeat.py
"""

import hashlib
import hmac
import http.server
import importlib.machinery
import importlib.util
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "vps-heartbeat")
KEY_ID = "AKIAHEARTBEATTEST01"
SECRET = "hBq8+secret/Example0123456789abcdefGHIJ"


def load_module():
    loader = importlib.machinery.SourceFileLoader("vps_heartbeat", SCRIPT)
    spec = importlib.util.spec_from_loader("vps_heartbeat", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def independent_signature(method, path, query, headers, signed, body, secret, region, service):
    """SigV4 from the specification, written separately from the script's."""
    def enc(s):
        return urllib.parse.quote(s, safe="-_.~")

    names = signed.split(";")
    lower = {k.lower(): v for k, v in headers.items()}
    canon_headers = "".join(f"{n}:{' '.join(lower[n].split())}\n" for n in names)
    pairs = sorted(urllib.parse.parse_qsl(query, keep_blank_values=True))
    canon_query = "&".join(f"{enc(k)}={enc(v)}" for k, v in pairs)
    creq = f"{method}\n{path}\n{canon_query}\n{canon_headers}\n{signed}\n{hashlib.sha256(body).hexdigest()}"
    amz_date = lower["x-amz-date"]
    scope = f"{amz_date[:8]}/{region}/{service}/aws4_request"
    sts = f"AWS4-HMAC-SHA256\n{amz_date}\n{scope}\n{hashlib.sha256(creq.encode()).hexdigest()}"
    key = ("AWS4" + secret).encode()
    for part in (amz_date[:8], region, service, "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    return hmac.new(key, sts.encode(), hashlib.sha256).hexdigest()


class Recorder(http.server.BaseHTTPRequestHandler):
    status = 200
    reply = b"<PutMetricDataResponse/>"
    seen = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        Recorder.seen.append({"method": "POST", "path": self.path, "headers": dict(self.headers.items()), "body": body})
        self.send_response(Recorder.status)
        self.send_header("Content-Type", "text/xml")
        self.send_header("Content-Length", str(len(Recorder.reply)))
        self.end_headers()
        self.wfile.write(Recorder.reply)

    def log_message(self, *args):
        pass


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Recorder)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        Recorder.seen.clear()
        Recorder.status = 200
        Recorder.reply = b"<PutMetricDataResponse/>"
        self.tmp = tempfile.TemporaryDirectory()
        self.creds = os.path.join(self.tmp.name, "creds")
        os.mkdir(self.creds)
        self.write_creds()

    def tearDown(self):
        self.tmp.cleanup()

    def write_creds(self, **over):
        values = {"HEARTBEAT_AWS_ACCESS_KEY_ID": KEY_ID, "HEARTBEAT_AWS_SECRET_ACCESS_KEY": SECRET,
                  "HEARTBEAT_REGION": "ap-southeast-2", "HEARTBEAT_SERVER": "club-prod"}
        values.update(over)
        with open(os.path.join(self.creds, "heartbeat"), "w", encoding="utf-8") as fh:
            fh.write("# Managed by Ansible\n")
            for k, v in values.items():
                if v is not None:
                    fh.write(f"{k}={v}\n")

    def run_script(self, endpoint=None, marker=None, creds=True):
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
               "VPS_DRILL_MARKER": marker or os.path.join(self.tmp.name, "no-drill-box"),
               "HEARTBEAT_ENDPOINT": self.url if endpoint is None else endpoint}
        if creds:
            env["CREDENTIALS_DIRECTORY"] = self.creds
        p = subprocess.run([sys.executable, "-I", SCRIPT], env=env, capture_output=True, text=True, timeout=60)
        for secret in (SECRET, KEY_ID):
            self.assertNotIn(secret, p.stdout + p.stderr)
        return p


class Signer(unittest.TestCase):
    def test_get_vanilla_vector(self):
        mod = load_module()
        auth = mod.sign("GET", "https://example.amazonaws.com/",
                        {"Host": "example.amazonaws.com", "X-Amz-Date": "20150830T123600Z"}, b"",
                        "AKIDEXAMPLE", "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY", "us-east-1", "service",
                        "20150830T123600Z")
        self.assertEqual(auth, "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20150830/us-east-1/service/aws4_request, "
                               "SignedHeaders=host;x-amz-date, "
                               "Signature=5fa00fa31553b73ebf1942676e86291e8372ff2a2260956d9b8aae1d763fbf31")

    def test_matches_the_independent_signer(self):
        mod = load_module()
        headers = {"Host": "monitoring.ap-southeast-2.amazonaws.com", "X-Amz-Date": "20261207T093000Z",
                   "Content-Type": "application/x-www-form-urlencoded; charset=utf-8"}
        body = mod.body_for("club-prod")
        auth = mod.sign("POST", "https://monitoring.ap-southeast-2.amazonaws.com/", headers, body,
                        KEY_ID, SECRET, "ap-southeast-2", "monitoring", "20261207T093000Z")
        want = independent_signature("POST", "/", "", headers, "content-type;host;x-amz-date", body, SECRET,
                                     "ap-southeast-2", "monitoring")
        self.assertTrue(auth.endswith("Signature=" + want))


class Heartbeat(Base):
    def test_one_signed_put_metric_data(self):
        p = self.run_script()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(Recorder.seen), 1)
        req = Recorder.seen[0]
        self.assertEqual(req["path"], "/")
        h = {k.lower(): v for k, v in req["headers"].items()}
        self.assertTrue(h["content-type"].startswith("application/x-www-form-urlencoded"))
        form = dict(urllib.parse.parse_qsl(req["body"].decode(), strict_parsing=True))
        self.assertEqual(form, {
            "Action": "PutMetricData", "Version": "2010-08-01", "Namespace": "Backbar/Heartbeat",
            "MetricData.member.1.MetricName": "Heartbeat", "MetricData.member.1.Value": "1",
            "MetricData.member.1.Unit": "Count",
            "MetricData.member.1.Dimensions.member.1.Name": "Server",
            "MetricData.member.1.Dimensions.member.1.Value": "club-prod",
        })
        auth = h["authorization"]
        prefix = "AWS4-HMAC-SHA256 Credential="
        self.assertTrue(auth.startswith(prefix))
        cred, signed, sig = [part.strip() for part in auth[len(prefix):].split(",")]
        self.assertEqual(cred, f"{KEY_ID}/{h['x-amz-date'][:8]}/ap-southeast-2/monitoring/aws4_request")
        signed = signed[len("SignedHeaders="):]
        self.assertIn("host", signed.split(";"))
        self.assertIn("x-amz-date", signed.split(";"))
        want = independent_signature("POST", "/", "", req["headers"], signed, req["body"], SECRET,
                                     "ap-southeast-2", "monitoring")
        self.assertEqual(sig, "Signature=" + want)

    def test_quoted_values_are_read(self):
        self.write_creds(HEARTBEAT_AWS_SECRET_ACCESS_KEY=f"'{SECRET}'", HEARTBEAT_SERVER='"club-prod"')
        p = self.run_script()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(Recorder.seen), 1)

    def test_drill_box_sends_nothing(self):
        marker = os.path.join(self.tmp.name, "drill-box")
        open(marker, "w").close()
        p = self.run_script(marker=marker)
        self.assertEqual(p.returncode, 0)
        self.assertEqual(Recorder.seen, [])

    def test_refusal_prints_status_and_code_only(self):
        Recorder.status = 403
        Recorder.reply = (b"<ErrorResponse><Error><Type>Sender</Type><Code>InvalidClientTokenId</Code>"
                          b"<Message>The security token included in the request is invalid for " +
                          KEY_ID.encode() + b"</Message></Error></ErrorResponse>")
        p = self.run_script()
        self.assertEqual(p.returncode, 1)
        self.assertIn("403", p.stderr)
        self.assertIn("InvalidClientTokenId", p.stderr)
        self.assertNotIn("security token included", p.stderr)

    def test_server_error_without_a_code(self):
        Recorder.status = 500
        Recorder.reply = b"oops"
        p = self.run_script()
        self.assertEqual(p.returncode, 1)
        self.assertIn("500", p.stderr)

    def test_non_loopback_endpoint_is_refused(self):
        for bad in ("https://example.com/", "http://10.0.0.1:8080/", "http://127.0.0.1.example.com/",
                    "file:///etc/passwd", "http://user:pw@127.0.0.1/"):
            p = self.run_script(endpoint=bad)
            self.assertEqual(p.returncode, 1, bad)
            self.assertIn("loopback", p.stderr, bad)
        self.assertEqual(Recorder.seen, [])

    def test_unreachable_endpoint_fails(self):
        s = http.server.HTTPServer(("127.0.0.1", 0), Recorder)
        port = s.server_address[1]
        s.server_close()
        p = self.run_script(endpoint=f"http://127.0.0.1:{port}/")
        self.assertEqual(p.returncode, 1)
        self.assertIn("could not reach", p.stderr)

    def test_missing_or_bad_settings_fail_without_a_request(self):
        p = self.run_script(creds=False)
        self.assertEqual(p.returncode, 1)
        for over in ({"HEARTBEAT_AWS_SECRET_ACCESS_KEY": None}, {"HEARTBEAT_AWS_ACCESS_KEY_ID": ""},
                     {"HEARTBEAT_REGION": "evil.example.com/"}, {"HEARTBEAT_SERVER": "Club Prod"},
                     {"HEARTBEAT_AWS_ACCESS_KEY_ID": "akia lower"}):
            self.write_creds(**over)
            p = self.run_script()
            self.assertEqual(p.returncode, 1, over)
        self.assertEqual(Recorder.seen, [])

    def test_aws_endpoint_by_default(self):
        mod = load_module()
        saved = os.environ.pop("HEARTBEAT_ENDPOINT", None)
        try:
            self.assertEqual(mod.endpoint("ap-southeast-2"), "https://monitoring.ap-southeast-2.amazonaws.com/")
        finally:
            if saved is not None:
                os.environ["HEARTBEAT_ENDPOINT"] = saved


class Units(unittest.TestCase):
    def read(self, *parts):
        with open(os.path.join(HERE, *parts), encoding="utf-8") as fh:
            return fh.read()

    def test_service_is_sandboxed(self):
        unit = self.read("vps-heartbeat.service")
        for line in ("DynamicUser=yes", "LoadCredential=heartbeat:/etc/vps-scaffold/heartbeat.env",
                     "ProtectSystem=strict", "PrivateTmp=yes", "NoNewPrivileges=yes",
                     "RestrictAddressFamilies=AF_INET AF_INET6", "CapabilityBoundingSet=",
                     "ConditionPathExists=!/etc/vps-scaffold/drill-box"):
            self.assertIn("\n" + line + "\n", unit)
        self.assertNotIn("OnFailure", unit.replace("# No OnFailure", ""))

    def test_timer(self):
        timer = self.read("..", "templates", "vps-heartbeat.timer.j2")
        body = "\n".join(l for l in timer.splitlines() if not l.startswith("#"))
        self.assertIn("OnBootSec=2min", body)
        self.assertIn("OnUnitActiveSec=5min", body)
        self.assertIn("Unit=vps-heartbeat.service", body)
        self.assertNotIn("Requires=", body)


if __name__ == "__main__":
    unittest.main()
