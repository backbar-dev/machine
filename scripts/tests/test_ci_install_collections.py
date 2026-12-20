#!/usr/bin/env python3
"""CI must retry failed reads without retrying a refusal or a bad archive."""
import contextlib
import io
from pathlib import Path
import runpy
import subprocess
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "ci-install-collections.py"
install = runpy.run_path(str(SCRIPT))
ARCHIVE = "[ERROR]: Failed to download collection tar from 'default': "
TEMPORARY = ARCHIVE + "HTTP Error 503: Service Unavailable\n"
REFUSED = ARCHIVE + "HTTP Error 403: Forbidden\n"
LOOKUP = ("Unknown error when attempting to call Galaxy at "
          "'https://galaxy.ansible.com/api/v3/collections/sample/fixture/versions/1.0.0/': ")
WARNING = ("[WARNING]: Skipping Galaxy server https://galaxy.ansible.com/api/. Got an unexpected error "
           "when getting available versions of collection sample.fixture: ")
DNS = LOOKUP + "<urlopen error [Errno -3] Temporary failure in name resolution>"
METADATA = ("[ERROR]: Error when getting collection version metadata for sample.fixture:1.0.0 "
            "from default (https://galaxy.ansible.com/api/) ")


READ_ERROR = "[ERROR]: Failed to download collection tar from 'default' due to the following unforeseen error: "


class Install(unittest.TestCase):
    def check(self, responses, status, waits):
        calls = [subprocess.CompletedProcess([], code, stderr=text) for code, text in responses]
        with patch("subprocess.run", side_effect=calls) as run, patch("time.sleep") as sleep, \
                contextlib.redirect_stderr(io.StringIO()) as log:
            self.assertEqual(install["main"](), status)
        self.assertEqual(run.call_count, len(calls))
        self.assertEqual([c.args[0] for c in sleep.call_args_list], waits)
        for call, result in zip(run.call_args_list, calls):
            self.assertEqual(call.args[0], ["ansible-galaxy", "collection", "install", "--no-cache",
                                            "--clear-response-cache", "-r", "ansible/requirements.yml"])
            self.assertEqual(call.kwargs["timeout"], 300)
            self.assertEqual(call.kwargs["env"]["ANSIBLE_NOCOLOR"], "1")
            self.assertIn(result.stderr, log.getvalue())

    def test_transient_reads_recover(self):
        errors = (
            TEMPORARY, ARCHIVE + "HTTP Error 408: Request Timeout",
            ARCHIVE + "HTTP Error 429: Too Many Requests", ARCHIVE + "HTTP Error 502: Bad Gateway",
            ARCHIVE + "HTTP Error 504: Gateway Timeout", ARCHIVE + "<urlopen error timed out>",
            ARCHIVE + "<urlopen error The read operation timed out>",
            ARCHIVE + "<urlopen error [Errno 104] Connection reset by peer>",
            ARCHIVE + "<urlopen error [Errno -3] Temporary failure in name resolution>",
            "[WARNING]: sample.fixture:1.0.0 does not have requires_ansible metadata.\n" + TEMPORARY,
            METADATA + "(HTTP Code: 503, Message: Service Unavailable Code: Unknown)",
            "[ERROR]: Error when finding available api versions from default (https://galaxy.ansible.com) "
            "(HTTP Code: 504, Message: Gateway Timeout)",
            "[ERROR]: Error when getting available collection versions for sample.fixture "
            "from default (https://galaxy.ansible.com/api/) (HTTP Code: 503, Message: Service Unavailable Code: Unknown)",
            WARNING + DNS + "\n[ERROR]: " + DNS,
            WARNING.replace("/api/", "") + DNS + "\n[ERROR]: " + DNS,
            (WARNING.replace("/api/", "") + DNS + "\n[ERROR]: " + DNS).replace(
                "[Errno -3] Temporary failure in name resolution", "[Errno 104] Connection reset by peer"),
            READ_ERROR + "The read operation timed out", READ_ERROR + "timed out",
            READ_ERROR + "[Errno 104] Connection reset by peer",
        )
        for error in errors:
            with self.subTest(error=error):
                self.check([(1, error), (0, "")], 0, [3])

    def test_fail_closed(self):
        for error in (
            REFUSED, "", ARCHIVE + "HTTP Error 401: Unauthorized", ARCHIVE + "HTTP Error 404: Not Found",
            ARCHIVE + "<urlopen error [SSL: CERTIFICATE_VERIFY_FAILED]>",
            "[ERROR]: Failed to download collection tar from 'default' due to the following unforeseen error: "
            "Mismatch artifact hash with downloaded file",
            "[ERROR]: Signature verification failed\n" + TEMPORARY, TEMPORARY + REFUSED,
            REFUSED + TEMPORARY, "[WARNING]: Keyring is missing\n" + TEMPORARY,
            "[ERROR]: Unrecognised error. HTTP Error 503: Service Unavailable",
            "[ERROR]: " + LOOKUP + "<urlopen error The read operation timed out>",
            METADATA + "(HTTP Code: 502, Message: Bad Gateway Code: Unknown)",
            METADATA + "(HTTP Code: 403, Message: Service Unavailable Code: Unknown)",
            WARNING + "bad digest\n[ERROR]: " + DNS,
            WARNING.replace("ansible.com", "example.org") + DNS + "\n[ERROR]: " + DNS,
            WARNING.replace("/api/", "") + "bad digest\n[ERROR]: " + DNS,
            READ_ERROR + "timed out while checking signature", READ_ERROR + "Mismatch artifact hash with downloaded file",
            METADATA + "(HTTP Code: 429, Message: Too Many Requests Code: Unknown)",
            METADATA + "(HTTP Code: 520, Message: Unknown Code: Unknown)",
        ):
            with self.subTest(error=error):
                self.check([(1, error)], 1, [])

    def test_install_timeout_preserves_partial_diagnostics_without_retry(self):
        error = subprocess.TimeoutExpired("ansible-galaxy", 300, stderr=TEMPORARY.encode() + b"\xf0")
        with patch("subprocess.run", side_effect=error) as run, patch("time.sleep") as sleep, \
                contextlib.redirect_stderr(io.StringIO()) as log:
            self.assertEqual(install["main"](), 124)
        run.assert_called_once()
        sleep.assert_not_called()
        self.assertIn(TEMPORARY, log.getvalue())
        self.assertIn("300 seconds", log.getvalue())

    def test_retry_budget_and_exit_codes(self):
        self.check([(0, "")], 0, [])
        self.check([(2, TEMPORARY)], 2, [])
        self.check([(1, TEMPORARY)] * 3, 1, [3, 6])
        self.check([(1, TEMPORARY), (1, REFUSED)], 1, [3])
        self.check([(1, TEMPORARY), (1, TEMPORARY), (0, "")], 0, [3, 6])


if __name__ == "__main__":
    unittest.main()
