"""Offline checks for the backup fixtures' Docker pulls."""

import contextlib
import io
from pathlib import Path
import runpy
import subprocess
import unittest
from unittest.mock import patch


IMAGE = "postgres:16-alpine"
INSPECT = ["docker", "image", "inspect", "--format", "{{.Id}}", IMAGE]
PULL = ["docker", "pull", "--quiet", IMAGE]
MISSING = f"Error response from daemon: No such image: {IMAGE}\n"
BLOB = ("unknown: failed to copy: httpReadSeeker: failed open: "
        "unexpected status from GET request to https://example.org/blob: ")
BAD_GATEWAY = BLOB + "502 Bad Gateway"
WEB_PAGE = ('Error response from daemon: Get "https://registry-1.docker.io/v2/library/golang/manifests/sha256:0a": denied: '
            "<!DOCTYPE html><html lang=\"en-US\"><head><title>Just a moment...</title>\n</head><body>x</body></html>\n")
PRIVATE = ("Error response from daemon: pull access denied for example/x, repository does not exist or may require "
           "'docker login': denied: requested access to the resource is denied")
SCRIPT = Path(__file__).resolve().parents[1] / "ci-pull-image.py"


class TestBackupPull(unittest.TestCase):
    def check(self, outcomes, expected, delays=()):
        calls = []

        def docker(args, **options):
            calls.append(args)
            self.assertLessEqual(options["timeout"], 120)
            outcome = outcomes[len(calls) - 1]
            if isinstance(outcome, Exception):
                raise outcome
            return subprocess.CompletedProcess(args, int(bool(outcome)), "", outcome)

        with patch("subprocess.run", side_effect=docker), patch("time.sleep") as sleep, \
                contextlib.redirect_stderr(io.StringIO()) as log:
            pull = runpy.run_path(str(SCRIPT))["ensure_image"]
            self.assertEqual(pull(IMAGE), expected)
        self.assertEqual(calls, [INSPECT] + [PULL] * (len(outcomes) - 1))
        self.assertEqual([call.args[0] for call in sleep.call_args_list], list(delays))
        self.assertNotIn("example.org/blob", log.getvalue())
        return log.getvalue()

    def test_cached_or_missing(self):
        self.check([""], 0)
        self.check([MISSING, ""], 0)

    def test_retry_a_registry_read_only(self):
        self.check([MISSING, BAD_GATEWAY, ""], 0, [3])
        self.check([MISSING, "docker: " + BAD_GATEWAY, ""], 0, [3])
        self.check([MISSING, BLOB + "503 Service Unavailable", BLOB + "504 Gateway Timeout", ""], 0, [3, 6])
        self.check([MISSING] + [BAD_GATEWAY] * 3, 1, [3, 6])

    def test_denied_with_a_web_page_is_tried_again(self):
        self.check([MISSING, WEB_PAGE, ""], 0, [30])
        self.check([MISSING, "docker: " + WEB_PAGE, BAD_GATEWAY, ""], 0, [30, 6])
        log = self.check([MISSING] + [WEB_PAGE] * 3, 1, [30, 90])
        self.assertIn("denied, and a web page titled 'Just a moment...'", log)

    def test_denied_by_the_registry_stops_at_once(self):
        for error in (PRIVATE, "Error response from daemon: denied: denied",
                      "Error response from daemon: Head \"https://ghcr.io/v2/example/x/manifests/1\": denied",
                      "invalid signature\n" + WEB_PAGE, "denied: see <a href='x'>the page</a>"):
            with self.subTest(error=error):
                self.check([MISSING, error], 1)

    def test_stop_on_other_errors(self):
        self.check(["Cannot connect to the Docker daemon"], 1)
        for error in ("denied", "manifest unknown", "digest mismatch", "untrusted signature",
                      "x509: certificate has expired", "exit 502", BLOB + "403 Forbidden",
                      "invalid signature\n" + BAD_GATEWAY, BAD_GATEWAY + "\ninvalid checksum"):
            with self.subTest(error=error):
                self.check([MISSING, error], 1)
        self.check([MISSING, BAD_GATEWAY, "digest mismatch"], 1, [3])
        self.check([subprocess.TimeoutExpired(INSPECT, 120)], 124)
        self.check([MISSING, subprocess.TimeoutExpired(PULL, 120)], 124)


if __name__ == "__main__":
    unittest.main()
