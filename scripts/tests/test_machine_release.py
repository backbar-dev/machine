#!/usr/bin/env python3
"""Tests for scripts/server/machine-release.py: a release that could not be
read is told apart from one that was read and failed a rule. The rules
themselves are tested in test-check-server-files.sh and test_vps_host_apply.sh.
Run: python3 scripts/tests/test_machine_release.py"""
import http.client
import http.server
import json
import os
import runpy
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
from unittest.mock import patch

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "../server/machine-release.py")
machine = runpy.run_path(SCRIPT)
TAG = "v2026.01.05"
COMMIT = "a" * 40
GOOD = {"tag_name": TAG, "target_commitish": COMMIT, "draft": False, "prerelease": False, "immutable": True,
        "published_at": "2026-01-05T00:00:00Z",
        "author": {"login": "github-actions[bot]", "id": 41898282, "type": "Bot"}}


class Reply(http.server.BaseHTTPRequestHandler):
    code, body = 200, b""

    def do_GET(self):
        self.send_response(self.code)
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, *args):
        pass


class CouldNotCheck(unittest.TestCase):
    def serve(self, code=200, body=b"", tls=None):
        server = http.server.HTTPServer(("127.0.0.1", 0), type("R", (Reply,), {"code": code, "body": body}))
        server.handle_error = lambda *args: None
        if tls:
            server.socket = tls.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"{'https' if tls else 'http'}://127.0.0.1:{server.server_port}/"

    def stopped(self, api, status, words):
        with self.assertRaises(machine["Stop"]) as caught:
            machine["fetch"](TAG, api)
        self.assertEqual(caught.exception.status, status)
        self.assertIn(words, str(caught.exception))
        self.assertEqual("could not be checked" in str(caught.exception), status == machine["UNKNOWN"])

    def test_a_certificate_that_cannot_be_verified(self):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=127.0.0.1",
                            "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", d + "/k", "-out", d + "/c"],
                           check=True, capture_output=True)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(d + "/c", d + "/k")
        self.stopped(self.serve(body=json.dumps(GOOD).encode(), tls=context), machine["UNKNOWN"], "CERTIFICATE_VERIFY_FAILED")

    def test_an_answer_that_is_not_the_record(self):
        for code, body, words in ((403, b"", "status 403 (its request limit may be spent)"),
                                  (429, b"", "status 429 (its request limit may be spent)"),
                                  (503, b"", "status 503"), (200, b"<html>", "not JSON"), (200, b"\xff", "not JSON"),
                                  (200, b"[]", "not a release record"), (200, b"{}", "not a release record")):
            with self.subTest(code=code, body=body):
                self.stopped(self.serve(code, body), machine["UNKNOWN"], words)

    def test_no_answer(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            closed = f"http://127.0.0.1:{s.getsockname()[1]}/"
        self.stopped(closed, machine["UNKNOWN"], "refused")
        for err, words in ((urllib.error.URLError(socket.gaierror(-2, "Name or service not known")), "Name or service"),
                           (TimeoutError("timed out"), "timed out"),
                           (http.client.IncompleteRead(b""), "IncompleteRead")):
            with self.subTest(err=err), patch("urllib.request.urlopen", side_effect=err):
                self.stopped("https://example.invalid/", machine["UNKNOWN"], words)

    def test_a_tag_without_a_release_is_ineligible(self):
        self.stopped(self.serve(404), machine["REFUSED"], "not eligible: GitHub has no published release")

    def test_an_unreadable_publication_time_is_not_a_failed_rule(self):
        with self.assertRaises(machine["Stop"]) as caught:
            machine["published"]({**GOOD, "published_at": "yesterday"})
        self.assertEqual(caught.exception.status, machine["UNKNOWN"])

    def test_the_server_says_when_machines_tags_cannot_be_fetched(self):
        with tempfile.TemporaryDirectory() as d:
            copy = os.path.join(d, "machine-release.py")
            shutil.copy(os.path.join(os.path.dirname(SCRIPT), "presets.py"), d)
            with open(SCRIPT, encoding="utf-8") as f:
                text = f.read()
            changed = text.replace('MACHINE_URL = "https://github.com/backbar-dev/machine.git"',
                                   'MACHINE_URL = "https://127.0.0.1:1/machine.git"')
            self.assertNotEqual(text, changed)
            with open(copy, "w", encoding="utf-8") as f:
                f.write(changed)
            subprocess.run(["git", "init", "-q", "--bare", d + "/mirror"], check=True)
            run = subprocess.run([sys.executable, "-I", copy, "verify", "--git-dir", d + "/mirror", COMMIT],
                                 capture_output=True, text=True)
        self.assertEqual((run.returncode, run.stderr), (machine["UNKNOWN"], ""), run.stdout)
        self.assertIn("could not be checked", run.stdout)

    def test_certificates_are_always_verified(self):
        for path in (SCRIPT, os.path.join(os.path.dirname(SCRIPT), "check-server-files.sh")):
            with open(path, encoding="utf-8") as f:
                self.assertNotRegex(f.read(), r"_create_unverified|CERT_NONE|check_hostname|sslVerify|SSL_NO_VERIFY|--insecure")


if __name__ == "__main__":
    unittest.main()
