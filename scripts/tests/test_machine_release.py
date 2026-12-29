#!/usr/bin/env python3
"""Tests for scripts/server/machine-release.py: a release that could not be
read is told apart from one that was read and failed a rule. The rules
themselves are tested in test-check-server-files.sh and test_vps_host_apply.sh.
Run: python3 scripts/tests/test_machine_release.py"""
import datetime
import email.utils
import http.client
import http.server
import io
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


PUBLISHED = datetime.datetime(2026, 1, 5, tzinfo=datetime.timezone.utc)
RUN = {"id": 7, "path": ".github/workflows/release.yml", "head_sha": COMMIT, "head_branch": "main",
       "event": "workflow_run", "conclusion": "success"}


def jobs(conclusion="success", job="Tag a release", step="Create the release"):
    return listing("jobs", {"name": "ci", "steps": []}, {"name": job, "steps": [{"name": step, "conclusion": conclusion}]})


def listing(key, *entries, total=None):
    return {"total_count": len(entries) if total is None else total, key: list(entries)}


class Reply(http.server.BaseHTTPRequestHandler):
    code, body, left = 200, b"", None

    def do_GET(self):
        self.send_response(self.code)
        if self.left:
            self.send_header("x-ratelimit-remaining", self.left)
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, *args):
        pass


class CouldNotCheck(unittest.TestCase):
    def serve(self, code=200, body=b"", tls=None, left=None):
        server = http.server.HTTPServer(("127.0.0.1", 0), type("R", (Reply,), {"code": code, "body": body, "left": left}))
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
                                  (200, b"[" * 200000, "not JSON"),
                                  (200, json.dumps({**GOOD, "author": "x"}).encode(), "not a release record"),
                                  (200, json.dumps({**GOOD, "author": ["x"]}).encode(), "not a release record"),
                                  (200, b"[]", "not a release record"), (200, b"{}", "not a release record")):
            with self.subTest(code=code, body=body):
                self.stopped(self.serve(code, body), machine["UNKNOWN"], words)

    def test_the_message_says_when_the_request_limit_is_spent(self):
        for code in (403, 429):
            for left, words in (("0", "(its request limit is spent)"), ("41", "(its request limit may be spent)")):
                with self.subTest(code=code, left=left):
                    self.stopped(self.serve(code, left=left), machine["UNKNOWN"], words)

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
        for when in ("yesterday", "9999-12-31T00:00:00Z"):
            with self.subTest(when=when), self.assertRaises(machine["Stop"]) as caught:
                machine["require"]({**GOOD, "published_at": when}, TAG, COMMIT, 3,
                                   datetime.datetime.now(datetime.timezone.utc))
            self.assertEqual(caught.exception.status, machine["UNKNOWN"])

    def test_a_fault_in_the_checker_is_not_an_answer(self):
        # Python exits 1 on an uncaught exception, and 2 is a usage error.
        self.assertFalse({1, 2} & {machine[k] for k in ("OFFICIAL", "RECENT", "UNKNOWN", "REFUSED")})

    def test_one_good_release_among_several_tags_is_enough(self):
        now = datetime.datetime.now(datetime.timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")
        gone = urllib.error.HTTPError("u", 404, "", {}, None)
        recent = {**GOOD, "published_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        for stray, older, status, words in (
                (gone, GOOD, "OFFICIAL", f"{TAG} is an official"), ({**GOOD, "immutable": False}, GOOD, "OFFICIAL", TAG),
                (gone, recent, "RECENT", "less than 3 days"), (gone, TimeoutError("timed out"), "UNKNOWN", "could not be checked"),
                (gone, {**GOOD, "draft": True}, "REFUSED", "not eligible")):
            answers = {TAG + ".2": stray, TAG: older}

            def answer(url, timeout):
                record = answers[url.rsplit("/", 1)[1]]
                if isinstance(record, Exception):
                    raise record
                reply = io.BytesIO(json.dumps(record).encode())
                reply.headers = {"Date": now}
                return reply
            with self.subTest(status=status), patch("urllib.request.urlopen", answer), \
                    patch.dict(machine["judge"].__globals__, released_from_main=lambda *a: None), \
                    patch.dict(machine["verify"].__globals__, release_tags=lambda *a: ([TAG + ".2", TAG], "")):
                got, sentence = machine["verify"]("x", COMMIT)
                self.assertEqual(got, machine[status], sentence)
                self.assertIn(words, sentence)

    def released(self, runs, answer=None, days=10):
        """released_from_main's status and sentence DAYS after the release, when
        GitHub gives these answers. RUNS may be a list of pages."""
        asked = []

        def reply(url, timeout):
            asked.append(url.partition("/actions/")[2])
            page = int(url.rpartition("&page=")[2])
            pages = runs if isinstance(runs, list) else [runs]
            given = (pages[page - 1] if page <= len(pages) else listing("workflow_runs", total=10**6)) \
                if "/workflows/" in url else jobs() if answer is None else answer
            if given == 404:
                raise urllib.error.HTTPError(url, 404, "", {}, None)
            body = io.BytesIO(json.dumps(given).encode())
            body.headers = {}
            return body
        with patch("urllib.request.urlopen", reply):
            try:
                machine["released_from_main"](GOOD, COMMIT, PUBLISHED + datetime.timedelta(days=days))
            except machine["Stop"] as stop:
                return stop.status, str(stop), asked
        return machine["OFFICIAL"], "", asked

    def test_the_release_workflow_on_main_released_the_commit(self):
        for run in (RUN, {**RUN, "event": "workflow_dispatch"}, {**RUN, "conclusion": "failure"}):
            with self.subTest(run=run):
                status, _, asked = self.released(listing("workflow_runs", {**RUN, "conclusion": "skipped", "id": 6}, run))
                self.assertEqual(status, machine["OFFICIAL"])
                self.assertEqual(asked, [f"workflows/release.yml/runs?head_sha={COMMIT}&per_page=100&page=1",
                                         "runs/7/jobs?filter=all&per_page=100&page=1"])

    def test_only_a_run_of_the_release_workflow_on_main_counts(self):
        # Each of these runs has the right path, job and step otherwise.
        for change in ({"event": "push"}, {"event": "pull_request"}, {"event": "pull_request_target"},
                       {"event": "workflow_dispatch", "head_branch": "x"}, {"head_sha": "b" * 40},
                       {"path": ".github/workflows/other.yml"}):
            with self.subTest(change=change):
                status, sentence, asked = self.released(listing("workflow_runs", {**RUN, **change}))
                self.assertEqual((status, len(asked)), (machine["REFUSED"], 1))
                self.assertIn("no record that the Release workflow on Machine's main released", sentence)

    def test_a_run_that_released_nothing_is_not_enough(self):
        for answer in (jobs("skipped"), jobs("failure"), jobs(job="other"), jobs(step="other"), listing("jobs"), 404):
            with self.subTest(answer=answer):
                self.assertEqual(self.released(listing("workflow_runs", RUN), answer)[0], machine["REFUSED"])
        self.assertEqual(self.released(listing("workflow_runs"))[0], machine["REFUSED"])

    def test_a_release_step_that_has_not_ended_decides_nothing(self):
        for days in (0, 200):
            status, sentence, _ = self.released(listing("workflow_runs", {**RUN, "conclusion": None}), jobs(None), days=days)
            self.assertEqual(status, machine["UNKNOWN"])
            self.assertIn("the Release workflow has not finished creating it", sentence)
        # Another run that released the commit still counts, before or after it.
        both = listing("jobs", *[{"name": "Tag a release", "steps": [{"name": "Create the release", "conclusion": c}]} for c in (None, "success")])
        self.assertEqual(self.released(listing("workflow_runs", RUN), both)[0], machine["OFFICIAL"])

    def test_a_record_that_github_no_longer_keeps_decides_nothing(self):
        gone = listing("jobs", {"name": "Tag a release", "steps": []})
        for runs, answer in ((listing("workflow_runs"), None), (404, None), (listing("workflow_runs", RUN), gone)):
            with self.subTest(runs=runs):
                self.assertEqual(self.released(runs, answer, days=89)[0], machine["REFUSED"])
                status, sentence, _ = self.released(runs, answer, days=90)
                self.assertEqual(status, machine["UNKNOWN"])
                self.assertIn("GitHub keeps this record for 90 days, and this release is about that old or older", sentence)
        # A record that is still there counts, however old it is.
        self.assertEqual(self.released(listing("workflow_runs", RUN), days=200)[0], machine["OFFICIAL"])

    def test_a_long_list_is_read_in_pages_and_never_taken_for_whole(self):
        skipped = {**RUN, "conclusion": "skipped"}
        full = listing("workflow_runs", *[skipped] * 100, total=101)
        status, _, asked = self.released([full, listing("workflow_runs", RUN, total=101)])
        self.assertEqual((status, len(asked)), (machine["OFFICIAL"], 3))
        self.assertEqual(self.released([full, listing("workflow_runs", skipped, total=101)])[0], machine["REFUSED"])
        status, sentence, asked = self.released([listing("workflow_runs", *[skipped] * 100, total=501)] * 5)
        self.assertEqual((status, len(asked)), (machine["UNKNOWN"], 5))
        self.assertIn("longer than this check reads", sentence)
        # A list that ends before its own count is not whole either.
        self.assertEqual(self.released([full])[0], machine["UNKNOWN"])
        self.assertEqual(self.released(listing("workflow_runs", RUN), {**jobs("skipped"), "total_count": 600})[0],
                         machine["UNKNOWN"])

    def test_an_unreadable_record_of_runs_decides_nothing(self):
        for runs, answer in (({}, None), ([[]], None), ({"workflow_runs": None}, None), (listing("workflow_runs", {}), None),
                             ({"workflow_runs": []}, None), (listing("workflow_runs", total="1"), None),
                             (listing("workflow_runs", RUN), {}), (listing("workflow_runs", RUN), listing("jobs", {"name": "Tag a release"}))):
            with self.subTest(runs=runs, answer=answer):
                self.assertEqual(self.released(runs, answer)[0], machine["UNKNOWN"])

    def test_the_answer_about_a_release_includes_its_run(self):
        def answer(url, timeout):
            reply = io.BytesIO(json.dumps(GOOD).encode())
            reply.headers = {"Date": email.utils.format_datetime(PUBLISHED + datetime.timedelta(days=4))}
            return reply

        def refuse(release, commit, now):
            self.assertEqual((release, commit, now), (GOOD, COMMIT, PUBLISHED + datetime.timedelta(days=4)))
            raise machine["Stop"](machine["REFUSED"], "the run says no")
        with patch("urllib.request.urlopen", answer), patch.dict(machine["judge"].__globals__, released_from_main=refuse):
            self.assertEqual(machine["judge"](TAG, COMMIT), (machine["REFUSED"], "the run says no"))

    def test_only_a_plain_number_of_days_replaces_the_wait(self):
        asked = []

        def verify(git_dir, commit, days):
            asked.append((git_dir, commit, days))
            return 0, "said"
        with patch.dict(machine["main"].__globals__, verify=verify), patch("sys.stdout"), patch("sys.stderr"):
            for given, days in (((), 3), (("--wait-days", "0"), 0), (("--wait-days", "30"), 30)):
                self.assertEqual(machine["main"](["verify", "--git-dir", "d", *given, COMMIT]), 0)
                self.assertEqual(asked.pop(), ("d", COMMIT, days))
            for given in (("--wait-days",), ("--wait-days", ""), ("--wait-days", "-1"), ("--wait-days", "0.5"),
                          ("--wait-days", "00"), ("--wait-days", "31"), ("--other", "0")):
                self.assertEqual(machine["main"](["verify", "--git-dir", "d", *given, COMMIT]), 2)
        self.assertEqual(asked, [])

    def test_no_wait_leaves_every_other_rule(self):
        self.assertIsNone(machine["require"](GOOD, TAG, COMMIT, 0, PUBLISHED))
        for more in ({"immutable": False}, {"prerelease": True}, {"author": None}, {"target_commitish": "b" * 40}):
            with self.subTest(more), self.assertRaises(machine["Stop"]) as caught:
                machine["require"]({**GOOD, **more}, TAG, COMMIT, 0, PUBLISHED + datetime.timedelta(days=9))
            self.assertEqual(caught.exception.status, machine["REFUSED"])

    def test_the_names_match_the_release_workflow(self):
        never = ("Do not rename this file, its release job or its release step. Installed servers look for these names in "
                 "GitHub's record of the run, and would refuse every later release.")
        path = os.path.join(os.path.dirname(SCRIPT), "../..", ".github/workflows/release.yml")
        self.assertTrue(os.path.exists(path), never)
        with open(path, encoding="utf-8") as f:
            text = f.read()
        release = text.partition("\n  release:\n")[2]
        self.assertTrue(release.startswith("    name: Tag a release\n"), never)
        self.assertEqual(release.count("- name: Create the release\n"), 1, never)
        self.assertEqual((machine["RELEASE_WORKFLOW"], machine["RELEASE_JOB"], machine["RELEASE_STEP"]),
                         (".github/workflows/release.yml", "Tag a release", "Create the release"), never)
        self.assertIn("needs.upgrade.result == 'success'", release)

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
