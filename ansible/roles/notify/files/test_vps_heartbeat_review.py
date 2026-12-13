#!/usr/bin/env python3
"""Independent review tests for vps-heartbeat, written from the
commissioning design before the script existed. Run from the repository root:

    python3 ansible/roles/notify/files/test_vps_heartbeat.py

The script is run against a local HTTP server that records the request; the
test recomputes the AWS Signature Version 4 itself (its own signer, checked
against the AWS test-suite vector get-vanilla) and holds the request to the
PutMetricData contract. No network is used.

CONTRACT (the builder matches these; the design leaves them open):

 1. vps-heartbeat is a Python 3 script, run here as `python3 vps-heartbeat`
    with no arguments.
 2. Its settings come from one dotenv file, $CREDENTIALS_DIRECTORY/heartbeat
    (systemd LoadCredential=heartbeat:...), with plain KEY=value lines:
        HEARTBEAT_AWS_ACCESS_KEY_ID, HEARTBEAT_AWS_SECRET_ACCESS_KEY,
        HEARTBEAT_REGION, HEARTBEAT_SERVER.
    The file is parsed, never sourced or evaluated. AWS_* variables in the
    environment are ignored. A missing directory, file or setting exits
    non-zero without a request.
 3. HEARTBEAT_ENDPOINT (environment) may name only a loopback URL
    (127.0.0.0/8, ::1, localhost), for tests; anything else is refused
    without a request. Unset, the endpoint is
    https://monitoring.<region>.amazonaws.com/.
 4. HEARTBEAT_REGION must look like an AWS region (for example
    ap-southeast-2); anything else is refused without a request, because the
    region forms the default endpoint's host name.
 5. The request is one POST to "/" with a form-encoded body:
        Action=PutMetricData, Version=2010-08-01, Namespace=Backbar/Heartbeat,
        MetricData.member.1.MetricName=Heartbeat,
        MetricData.member.1.Dimensions.member.1.Name=Server,
        MetricData.member.1.Dimensions.member.1.Value=<HEARTBEAT_SERVER>,
        MetricData.member.1.Value=1 (a Unit, if sent, is Count).
    It is signed with SigV4 for <region>/monitoring, over at least host and
    x-amz-date, with the Host header it actually sends.
 6. VPS_DRILL_MARKER names the drill-box marker (default
    /etc/vps-scaffold/drill-box); when it exists the script exits 0 and sends
    nothing.
 7. A non-2xx reply exits non-zero. The secret key never appears in stdout
    or stderr, whatever the reply.
"""

import datetime as dt
import hashlib
import hmac
import http.server
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE / "vps-heartbeat"

AKID = "AKIAHEARTBEAT0EXAMPLE"
SECRET = "hb/Secret+Key0123456789abcdefGHIJKLMNOPQR"  # gitleaks:allow (a made-up test value)
REGION = "ap-southeast-2"
SERVER = "club-prod"


# --- an independent SigV4 signer ---------------------------------------------

def _hmac(key, msg):
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _uri_encode(s, slash=True):
    safe = "-_.~" + ("" if slash else "/")
    return urllib.parse.quote(s, safe=safe)


def canonical_request(method, path, query, headers, signed, payload):
    """headers: dict of lower-case name -> value (as sent)."""
    cpath = "/".join(_uri_encode(seg) for seg in path.split("/")) or "/"
    pairs = urllib.parse.parse_qsl(query, keep_blank_values=True)
    cquery = "&".join(f"{_uri_encode(k)}={_uri_encode(v)}" for k, v in sorted(pairs))
    cheaders = "".join(f"{h}:{' '.join(headers[h].strip().split())}\n" for h in signed)
    return "\n".join([method, cpath, cquery, cheaders, ";".join(signed),
                      hashlib.sha256(payload).hexdigest()])


def signature(secret, amz_date, region, service, creq):
    date = amz_date[:8]
    scope = f"{date}/{region}/{service}/aws4_request"
    sts = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(creq.encode()).hexdigest()])
    k = _hmac(("AWS4" + secret).encode(), date)
    for part in (region, service, "aws4_request"):
        k = _hmac(k, part)
    return hmac.new(k, sts.encode(), hashlib.sha256).hexdigest()


class SignerVector(unittest.TestCase):
    """The AWS SigV4 test suite's get-vanilla, to validate the signer above."""

    def test_get_vanilla(self):
        creq = canonical_request("GET", "/", "", {"host": "example.amazonaws.com", "x-amz-date": "20150830T123600Z"},
                                 ["host", "x-amz-date"], b"")
        self.assertEqual(creq, "GET\n/\n\nhost:example.amazonaws.com\nx-amz-date:20150830T123600Z\n\n"
                               "host;x-amz-date\ne3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855")
        sig = signature("wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY", "20150830T123600Z", "us-east-1", "service", creq)
        self.assertEqual(sig, "5fa00fa31553b73ebf1942676e86291e8372ff2a2260956d9b8aae1d763fbf31")


# --- a recording endpoint ----------------------------------------------------

class Recorder:
    def __init__(self, host="127.0.0.1"):
        self.requests = []
        self.status = 200
        self.body = (b'<PutMetricDataResponse xmlns="http://monitoring.amazonaws.com/doc/2010-08-01/">'
                     b"<ResponseMetadata><RequestId>r1</RequestId></ResponseMetadata></PutMetricDataResponse>")
        rec = self

        class H(http.server.BaseHTTPRequestHandler):
            def _handle(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                rec.requests.append({"method": self.command, "path": self.path,
                                     "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
                reply = rec.body.replace(b"{AUTH}", (self.headers.get("Authorization") or "").encode())
                self.send_response(rec.status)
                self.send_header("Content-Type", "text/xml")
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

            do_POST = do_GET = do_PUT = _handle

            def log_message(self, *a):
                pass

        self.httpd = http.server.HTTPServer((host, 0), H)
        self.url = f"http://{host}:{self.httpd.server_address[1]}/"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class Heartbeat(unittest.TestCase):
    def setUp(self):
        if not SCRIPT.is_file():
            self.fail(f"{SCRIPT} does not exist")
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)
        self.creds = self.d / "creds"
        self.creds.mkdir()
        self.write_creds()
        self.rec = Recorder()
        self.addCleanup(self.rec.close)

    def tearDown(self):
        self.tmp.cleanup()

    def write_creds(self, **over):
        vals = {"HEARTBEAT_AWS_ACCESS_KEY_ID": AKID, "HEARTBEAT_AWS_SECRET_ACCESS_KEY": SECRET,
                "HEARTBEAT_REGION": REGION, "HEARTBEAT_SERVER": SERVER}
        vals.update(over)
        lines = [f"{k}={v}" for k, v in vals.items() if v is not None]
        (self.creds / "heartbeat").unlink(missing_ok=True)
        (self.creds / "heartbeat").write_text("\n".join(lines) + "\n")
        (self.creds / "heartbeat").chmod(0o400)

    def run_hb(self, **env_over):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AWS_", "HEARTBEAT_"))}
        env.update({"CREDENTIALS_DIRECTORY": str(self.creds), "HEARTBEAT_ENDPOINT": self.rec.url,
                    "VPS_DRILL_MARKER": str(self.d / "no-drill-marker"),
                    # Decoys: the script must not use these.
                    "AWS_ACCESS_KEY_ID": "AKIADECOYDECOYDECOY0", "AWS_SECRET_ACCESS_KEY": "decoy-secret",
                    "AWS_REGION": "us-west-2", "AWS_DEFAULT_REGION": "us-west-2"})
        for k, v in env_over.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
        p = subprocess.run([sys.executable, str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
        self.assertNotIn(SECRET, p.stdout + p.stderr, "vps-heartbeat printed the secret key")
        return p

    def verify(self, req, server=SERVER, region=REGION, akid=AKID, secret=SECRET):
        self.assertEqual(req["method"], "POST")
        path, _, query = req["path"].partition("?")
        self.assertEqual(path, "/")
        h = req["headers"]
        self.assertTrue(h.get("content-type", "").startswith("application/x-www-form-urlencoded"),
                        h.get("content-type"))
        form = dict(urllib.parse.parse_qsl(req["body"].decode(), keep_blank_values=True, strict_parsing=True))
        want = {"Action": "PutMetricData", "Version": "2010-08-01", "Namespace": "Backbar/Heartbeat",
                "MetricData.member.1.MetricName": "Heartbeat",
                "MetricData.member.1.Dimensions.member.1.Name": "Server",
                "MetricData.member.1.Dimensions.member.1.Value": server}
        for k, v in want.items():
            self.assertEqual(form.get(k), v, f"{k} = {form.get(k)!r}")
        self.assertEqual(float(form.get("MetricData.member.1.Value", "nan")), 1.0)
        if "MetricData.member.1.Unit" in form:
            self.assertEqual(form["MetricData.member.1.Unit"], "Count")
        extra = [k for k in form if not (k in want or k.startswith("MetricData.member.1."))]
        self.assertEqual(extra, [], "the request carries more than one metric's settings")
        self.assertNotIn("MetricData.member.2.MetricName", form)

        auth = h.get("authorization", "")
        self.assertTrue(auth.startswith("AWS4-HMAC-SHA256 "), auth)
        parts = dict(p.strip().split("=", 1) for p in auth[len("AWS4-HMAC-SHA256 "):].split(","))
        amz_date = h.get("x-amz-date", "")
        self.assertRegex(amz_date, r"^\d{8}T\d{6}Z$")
        sent = dt.datetime.strptime(amz_date, "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)
        self.assertLess(abs((dt.datetime.now(dt.timezone.utc) - sent).total_seconds()), 300, "x-amz-date is not now")
        self.assertEqual(parts["Credential"], f"{akid}/{amz_date[:8]}/{region}/monitoring/aws4_request")
        signed = parts["SignedHeaders"].split(";")
        self.assertEqual(signed, sorted(signed), "SignedHeaders is not sorted")
        for must in ("host", "x-amz-date"):
            self.assertIn(must, signed)
        for s in signed:
            self.assertIn(s, h, f"signed header {s} was not sent")
        if "x-amz-content-sha256" in h:
            self.assertEqual(h["x-amz-content-sha256"], hashlib.sha256(req["body"]).hexdigest())
        creq = canonical_request("POST", path, query, h, signed, req["body"])
        self.assertEqual(parts["Signature"], signature(secret, amz_date, region, "monitoring", creq),
                         "the signature does not verify")
        self.assertNotIn(secret, auth)
        self.assertNotIn(secret.encode(), req["body"])

    def test_signed_put_metric_data(self):
        p = self.run_hb()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(self.rec.requests), 1, "want exactly one request")
        self.verify(self.rec.requests[0])

    def test_server_name_outside_the_pattern_is_refused(self):
        # The design restricts a server name to the template's ServerName
        # pattern (a-z, 0-9 and -), so a name that would need encoding is
        # refused before any request is sent.
        self.write_creds(HEARTBEAT_SERVER="club prod&x=1")
        p = self.run_hb()
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.rec.requests, [])

    def test_non_2xx_fails_and_keeps_secret(self):
        for status in (403, 400, 500):
            self.rec.requests.clear()
            self.rec.status = status
            self.rec.body = (b"<ErrorResponse><Error><Code>SignatureDoesNotMatch</Code><Message>auth was {AUTH}"
                             b"</Message></Error></ErrorResponse>")
            p = self.run_hb()
            self.assertNotEqual(p.returncode, 0, f"a {status} reply exited 0")

    def test_drill_marker(self):
        marker = self.d / "drill-box"
        marker.write_text("")
        p = self.run_hb(VPS_DRILL_MARKER=str(marker))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.rec.requests, [], "a drill box sent the heartbeat")

    def test_endpoint_must_be_loopback(self):
        for bad in ("https://example.com/", "http://10.0.0.1/", "http://127.0.0.1.nip.io/",
                    "https://monitoring.ap-southeast-2.amazonaws.com.evil.example/", "file:///etc/passwd"):
            p = self.run_hb(HEARTBEAT_ENDPOINT=bad)
            self.assertNotEqual(p.returncode, 0, f"HEARTBEAT_ENDPOINT={bad} was accepted")
        # The strong case: a reachable server on this machine's non-loopback address.
        addr = None
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("192.0.2.1", 9))  # no packet is sent; this only picks a source address
            addr = s.getsockname()[0]
            s.close()
        except OSError:
            pass
        if addr and not addr.startswith("127."):
            try:
                other = Recorder(addr)
            except OSError:
                other = None
            if other:
                self.addCleanup(other.close)
                p = self.run_hb(HEARTBEAT_ENDPOINT=other.url)
                self.assertNotEqual(p.returncode, 0, f"a non-loopback endpoint {other.url} was accepted")
                self.assertEqual(other.requests, [], "a request went to a non-loopback endpoint")
        self.assertEqual(self.rec.requests, [])

    def test_bad_region_refused(self):
        for region in ("example.com#", "ap-southeast-2.evil.example", "", "AP-SOUTHEAST-2", "ap-southeast-2/x"):
            self.write_creds(HEARTBEAT_REGION=region)
            p = self.run_hb()
            self.assertNotEqual(p.returncode, 0, f"HEARTBEAT_REGION={region!r} was accepted")
        self.assertEqual(self.rec.requests, [])

    def test_missing_settings_refused(self):
        for key in ("HEARTBEAT_AWS_ACCESS_KEY_ID", "HEARTBEAT_AWS_SECRET_ACCESS_KEY", "HEARTBEAT_REGION",
                    "HEARTBEAT_SERVER"):
            self.write_creds(**{key: None})
            p = self.run_hb()
            self.assertNotEqual(p.returncode, 0, f"ran without {key} (the AWS_* decoys must not stand in)")
        self.write_creds()
        p = self.run_hb(CREDENTIALS_DIRECTORY=None)
        self.assertNotEqual(p.returncode, 0, "ran without CREDENTIALS_DIRECTORY")
        p = self.run_hb(CREDENTIALS_DIRECTORY=str(self.d / "nowhere"))
        self.assertNotEqual(p.returncode, 0, "ran without the credential file")
        self.assertEqual(self.rec.requests, [])

    def test_credential_file_is_not_evaluated(self):
        flag = self.d / "evaluated"
        self.write_creds(HEARTBEAT_SERVER=f"$(touch {flag})")
        self.run_hb()
        self.assertFalse(flag.exists(), "the credential file was run through a shell")


if __name__ == "__main__":
    unittest.main()
