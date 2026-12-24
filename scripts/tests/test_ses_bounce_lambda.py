"""Tests for scripts/server/ses-bounce-lambda/lambda_function.py."""
import http.server
import json
import os
import sys
import threading
import traceback
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server", "ses-bounce-lambda"))
import lambda_function  # noqa: E402

TOKEN, TOPIC, PERSON = "tk_secret", "topic-secret", "patient@example.org"


def event():
    m = {"eventType": "Bounce", "mail": {"source": "app@example.org"},
         "bounce": {"bounceType": "Permanent", "bounceSubType": "General", "bouncedRecipients": [{"emailAddress": PERSON}]}}
    return {"Records": [{"Sns": {"Message": json.dumps(m)}}]}


class Ntfy(http.server.BaseHTTPRequestHandler):
    status, got = 200, []

    def do_POST(self):
        Ntfy.got.append(self.rfile.read(int(self.headers["Content-Length"])).decode())
        self.send_response(Ntfy.status)
        self.end_headers()

    def log_message(self, *a):
        pass


class Lambda(unittest.TestCase):
    def setUp(self):
        self.server = http.server.HTTPServer(("127.0.0.1", 0), Ntfy)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        Ntfy.status, Ntfy.got = 200, []
        self.settings(TOKEN)

    def settings(self, token, port=None):
        os.environ["NTFY_URL"] = "http://127.0.0.1:%d/%s" % (port or self.server.server_port, TOPIC)
        os.environ["NTFY_TOKEN"] = token

    def refused(self, says):
        try:
            lambda_function.lambda_handler(event(), None)
        except RuntimeError:
            text = traceback.format_exc()
        else:
            self.fail("AWS would not run it again")
        self.assertIn("ntfy did not accept the alert: " + says, text)
        for secret in (TOKEN, TOPIC, PERSON):
            self.assertNotIn(secret, text)

    def test_an_accepted_alert_is_sent_once(self):
        self.assertEqual(lambda_function.lambda_handler(event(), None), {"ok": True})
        self.assertEqual(len(Ntfy.got), 1)
        self.assertIn(PERSON, Ntfy.got[0])

    def test_a_refusal_fails(self):
        for Ntfy.status in (403, 429, 503):
            self.refused("HTTP status %d" % Ntfy.status)

    def test_no_answer_fails(self):
        closed = http.server.HTTPServer(("127.0.0.1", 0), Ntfy)
        closed.server_close()
        self.settings(TOKEN, closed.server_port)
        self.refused("URLError")

    def test_a_token_that_cannot_be_sent_is_not_shown(self):
        self.settings(TOKEN + "\nx")
        self.refused("ValueError")

    def test_what_is_not_an_event_is_passed_over(self):
        self.assertEqual(lambda_function.lambda_handler({"Records": [{"Sns": {"Message": "hello"}}]}, None), {"ok": True})


if __name__ == "__main__":
    unittest.main()
