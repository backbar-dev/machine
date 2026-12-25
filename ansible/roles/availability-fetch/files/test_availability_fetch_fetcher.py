#!/usr/bin/env python3
"""The availability fetcher: what it fetches, what it refuses, and that its
record is never greener than the public uptime history it reads.

Everything here runs in-process with a stub connection that serves a
backbar.uptime-history/2 file (and, for one release, a /1 file): no network, no root.

Run: python3 test_availability_fetch_fetcher.py
"""

import datetime as dt
import hashlib
import io
import json
import os
import socket
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import availability_fetch as af  # noqa: E402

VALIDATOR = af.load_validator(HERE)
NOW = dt.datetime(2026, 12, 8, 12, 7, tzinfo=dt.timezone.utc)
IV = 900
DAY = 96   # checks a day at 900 s
MONTH = 30 * DAY

HOST = "raw.history.example"
URL = "https://" + HOST + "/owner/uptime/data/history.json"
EVIDENCE = "https://history.example/owner/uptime"
TARGETS = ["club-site", "observatory"]
# Values in the history that must never reach the record or the output.
CANARIES = ["canary-page.example", "203.0.113.77", "424242"]

# The pinned copy of the examples repository's validate.py.
VALIDATE_SHA256 = "eba2ab182eddc91b17e0be7ce5320d61f5c0cfa725682427021e23570471e8ab"
VALIDATE_FROM = "backbar-dev/examples evidence/validate.py at 513d8232479554781a80d97a9d815b86c4607d82"


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def checks(n=MONTH, status=lambda i: 200, end=NOW, interval=IV):
    """Checks, oldest first, the newest at end."""
    return [[iso(end - dt.timedelta(seconds=interval * (n - 1 - i))), status(i), 424242]
            for i in range(n)]


def history(per_target, interval=IV, extra=None):
    h = {"schema": af.HISTORY_SCHEMA_V1, "interval_seconds": interval,
         "targets": {k: {"url": "https://canary-page.example/" + k, "checks": v} for k, v in per_target.items()}}
    if extra:
        h.update(extra)
    return h


def checks2(n=MONTH, status=lambda i: 200, found=lambda i: True, error=lambda i: None, end=NOW):
    """/2 checks: [time, status, latency, marker_found, read_error]."""
    return [c[:2] + [424242, found(i), error(i)] for i, c in enumerate(checks(n, status, end))]


def history2(per_target, interval=IV, **extra):
    h = {"schema": af.HISTORY_SCHEMA, "vantage": "GitHub's hosted runners",
         "interval_seconds": interval, "gaps": [],
         "targets": {k: {"url": "https://canary-page.example/" + k, "marker": "424242", "checks": v}
                     for k, v in per_target.items()}}
    h.update(extra)
    return h


def both(cs):
    return {TARGETS[0]: cs, TARGETS[1]: [list(c) for c in cs]}


def settings(evidence=EVIDENCE, source="the owner/uptime scheduled check"):
    return {"url": URL, "host": HOST, "path": "/owner/uptime/data/history.json", "targets": TARGETS,
            "interval": IV, "scope_name": "the server", "source_name": source, "evidence_url": evidence}


class FakeResponse:
    def __init__(self, status=200, body=b"", headers=None):
        self.status = status
        self._body = io.BytesIO(body)
        self._headers = {k.lower(): v for k, v in (headers if headers is not None
                                                   else {"Content-Type": "text/plain; charset=utf-8"}).items()}

    def getheader(self, name, default=None):
        return self._headers.get(name.lower(), default)

    def read(self, n=-1):
        return self._body.read(n)


class FakeConn:
    def __init__(self, response=None, raise_on=None):
        self.response = response
        self.raise_on = raise_on
        self.requests = []

    def request(self, method, path, headers=None):
        if self.raise_on == "request":
            raise OSError("connect to " + HOST + " failed: 203.0.113.77")
        self.requests.append((method, path, dict(headers or {})))

    def getresponse(self):
        if self.raise_on == "response":
            raise socket.timeout("timed out reading from " + HOST)
        return self.response

    def close(self):
        pass


def body_of(h):
    return json.dumps(h).encode()


def build(per_target, now=NOW, s=None):
    s = s or settings()
    per = af.load_history(body_of(history(per_target)), dict(s, targets=list(per_target)))
    return af.build_record(IV, per, now, dict(s, targets=list(per_target)))


def measures(rec):
    return {m["name"]: m["value"] for m in rec.get("measures", [])}


def write_cred(d, **over):
    s = {"url": URL, "targets": TARGETS, "interval_seconds": IV, "scope_name": "the club's server",
         "source_name": "the owner/uptime scheduled check", "evidence_url": EVIDENCE}
    s.update(over)
    p = os.path.join(d, af.CREDENTIAL)
    with open(p, "w") as f:
        json.dump(s, f)
    return p


class Settings(unittest.TestCase):
    def test_url_rules(self):
        self.assertEqual(af.parse_url(URL), (HOST, "/owner/uptime/data/history.json"))
        for u in ("http://a.example/h", "https:///h", "https://user@a.example/h", "https://a.example/h?x=1",
                  "https://a.example/h#f", "https://a.example:8443/h", "https://a.example/h?", "", None, 5,
                  "https://a.example/ h", "https://a.example:notaport/h"):
            with self.assertRaises(af.Refused, msg=repr(u)):
                af.parse_url(u)

    def test_settings_file(self):
        d = tempfile.mkdtemp()
        for bad in ({"url": "http://x.example/"}, {"extra": 1}, {"targets": []}, {"targets": ["Upper"]},
                    {"targets": ["a", "a"]}, {"targets": ["a", "b", "c", "d", "e", "f"]}, {"targets": "a"},
                    {"interval_seconds": 60}, {"interval_seconds": 1000}, {"interval_seconds": True},
                    {"interval_seconds": "900"}, {"scope_name": "<b>"}, {"source_name": "x\ny"},
                    {"evidence_url": "http://insecure.example/"}, {"token": "x" * 20}):
            with self.assertRaises(af.Refused, msg=bad):
                af.read_settings(write_cred(d, **bad))
        s = af.read_settings(write_cred(d))
        self.assertEqual((s["host"], s["targets"], s["interval"], s["evidence_url"]), (HOST, TARGETS, IV, EVIDENCE))
        s = af.read_settings(write_cred(d, source_name="", evidence_url=""))
        self.assertEqual((s["source_name"], s["evidence_url"]), ("an independent availability checker", ""))


class Addresses(unittest.TestCase):
    def test_private_addresses_are_refused(self):
        for a in ("127.0.0.1", "10.1.2.3", "172.17.0.2", "192.168.1.1", "169.254.169.254", "100.64.0.1",
                  "0.0.0.0", "::1", "fe80::1", "fc00::1", "::ffff:127.0.0.1", "224.0.0.1", "240.0.0.1", "x"):
            self.assertFalse(af.public_address(a), a)
        for a in ("185.199.108.133", "2606:4700::1111"):
            self.assertTrue(af.public_address(a), a)

    def test_resolution(self):
        def gai(addrs):
            return lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port)) for a in addrs]
        with self.assertRaises(af.Refused) as e:
            af.resolve(HOST, gai(["185.199.108.133", "10.0.0.5"]))
        self.assertEqual(e.exception.key, "address")
        with self.assertRaises(af.Refused):
            af.fetch(settings(), getaddrinfo=gai(["169.254.169.254"]))

        def fail(*a, **k):
            raise socket.gaierror("no such host " + HOST)
        with self.assertRaises(af.Refused) as e:
            af.resolve(HOST, fail)
        self.assertEqual(e.exception.key, "reach")


class Fetch(unittest.TestCase):
    def fetch(self, resp=None, raise_on=None):
        conn = FakeConn(resp, raise_on)
        return af.fetch(settings(), connect=lambda: conn), conn

    def test_good_answer_and_headers(self):
        body, conn = self.fetch(FakeResponse(200, b'{"a": 1}'))
        self.assertEqual(body, b'{"a": 1}')
        method, path, headers = conn.requests[0]
        self.assertEqual((method, path), ("GET", "/owner/uptime/data/history.json"))
        self.assertNotIn("Authorization", headers)
        self.assertEqual(headers["Accept-Encoding"], "identity")
        body, _ = self.fetch(FakeResponse(200, b"{}", {"Content-Type": "application/json"}))
        self.assertEqual(body, b"{}")

    def test_every_redirect_and_error_status_is_refused(self):
        for status in (301, 302, 303, 307, 308, 204, 304, 401, 403, 404, 429, 500, 502):
            with self.assertRaises(af.Refused, msg=status):
                self.fetch(FakeResponse(status, b"{}", {"Content-Type": "text/plain",
                                                       "Location": "http://elsewhere.example:8080/"}))

    def test_type_encoding_and_size(self):
        for headers in ({"Content-Type": "text/html"}, {}, {"Content-Type": "text/plain", "Content-Encoding": "gzip"}):
            with self.assertRaises(af.Refused):
                self.fetch(FakeResponse(200, b"{}", headers))
        big = b" " * af.MAX_BODY + b"{}"
        for headers in ({"Content-Type": "text/plain", "Content-Length": "10"}, {"Content-Type": "text/plain"}):
            with self.assertRaises(af.Refused):
                self.fetch(FakeResponse(200, big, headers))
        body, _ = self.fetch(FakeResponse(200, b" " * (af.MAX_BODY - 2) + b"{}"))
        self.assertEqual(len(body), af.MAX_BODY)

    def test_a_month_of_three_pages_fits_the_bound(self):
        body = body_of(history({"a": checks(), "b": checks(), "c": checks()}))
        self.assertLess(len(body), af.MAX_BODY // 2)

    def test_network_errors_become_a_fixed_refusal(self):
        for where in ("request", "response"):
            with self.assertRaises(af.Refused) as e:
                self.fetch(FakeResponse(200, b"{}"), raise_on=where)
            self.assertEqual(e.exception.key, "reach")
            self.assertIsNone(e.exception.__cause__)

    def test_no_proxy_is_used(self):
        os.environ["HTTPS_PROXY"] = "http://198.51.100.9:3128"
        try:
            conn = af.PinnedHTTPSConnection(HOST, "185.199.108.133")
            self.assertIsNone(getattr(conn, "_tunnel_host", None))
            self.assertEqual((conn.host, conn.port), (HOST, 443))
        finally:
            del os.environ["HTTPS_PROXY"]
        with open(os.path.join(HERE, "availability_fetch.py")) as f:
            src = f.read()
        self.assertNotIn("urllib.request", src)
        self.assertNotIn("urlopen", src)


class History(unittest.TestCase):
    """The history is public, so it is untrusted."""

    def test_shape_refusals(self):
        s = settings()
        for bad in (b"not json", b"[" * 100000 + b"]" * 100000, b"[]",
                    body_of({"schema": "other/1", "interval_seconds": IV, "targets": {}}),
                    body_of(history({}, interval=300)), body_of(history({}, interval=True)),
                    body_of(history({}, extra={"targets": []})),
                    body_of(history({TARGETS[0]: {"not": "a list"}})),
                    body_of(history({TARGETS[0]: checks(n=af.MAX_CHECKS + 1)}))):
            with self.assertRaises(af.Refused, msg=bad[:60]):
                af.load_history(bad, s)

    def test_entries_are_typed_strictly(self):
        cs = [["2026-12-08T12:07:00Z", "200", 1], ["2026-12-08T12:07:00Z", True, 1],
              ["2026-12-08T12:07:00Z", 200.0, 1], ["2026-12-08 12:07:00Z", 200, 1],
              ["2026-12-08T12:07:00+00:00", 200, 1], ["2026-12-08T12:07:00Z", 200], "x", None,
              {"at": "2026-12-08T12:07:00Z"}, ["2026-12-08T12:07:00Z", 502, 1], ["2026-12-08T11:52:00Z", None, None],
              ["2026-12-08T11:37:00Z", 200, "fast"]]
        per = af.load_history(body_of(history({TARGETS[0]: cs})), settings())
        self.assertEqual(per[TARGETS[0]], [(dt.datetime(2026, 12, 8, 12, 7, tzinfo=dt.timezone.utc), False),
                                           (dt.datetime(2026, 12, 8, 11, 52, tzinfo=dt.timezone.utc), False),
                                           (dt.datetime(2026, 12, 8, 11, 37, tzinfo=dt.timezone.utc), True)])
        self.assertEqual(per[TARGETS[1]], [])

    def test_only_status_200_is_answered(self):
        for status in (201, 204, 301, 302, 404, 500, 503, None):
            per = af.load_history(body_of(history({TARGETS[0]: [[iso(NOW), status, 1]]})), settings())
            self.assertEqual(per[TARGETS[0]], [(NOW, False)], status)


class VersionTwo(unittest.TestCase):
    """backbar.uptime-history/2: the marker, the read error, the metadata."""

    def load(self, h, meta=None):
        return af.load_history(body_of(h), settings(), meta)

    def test_schema_constants(self):
        self.assertEqual(af.HISTORY_SCHEMA, "backbar.uptime-history/2")
        self.assertEqual(af.HISTORY_SCHEMA_V1, "backbar.uptime-history/1")

    def test_answered_needs_status_marker_and_a_clean_read(self):
        cs = [[iso(NOW - dt.timedelta(minutes=15 * k)), *rest] for k, rest in enumerate((
            [200, 5, True, None], [200, 5, False, None], [200, 5, None, None], [200, 5, True, "TimeoutError"],
            [500, 5, True, None], [None, None, None, None]))]
        meta = {}
        per = self.load(history2({TARGETS[0]: cs}), meta)[TARGETS[0]]
        self.assertEqual([ok for _, ok in per], [True, False, False, False, False, False])
        self.assertEqual((meta["marker_missing"], meta["read_errors"]), (2, 1))

    def test_malformed_v2_entries_are_dropped(self):
        t = iso(NOW)
        for bad in ([t, 200, 5], [t, 200, 5, "yes", None], [t, 200, 5, True, 7], [t, 200, 5, True], [t, "200", 5, True, None]):
            self.assertEqual(self.load(history2({TARGETS[0]: [bad]}))[TARGETS[0]], [], bad)

    def test_a_v1_check_in_a_v2_file_and_the_reverse_are_dropped(self):
        t = iso(NOW)
        self.assertEqual(self.load(history2({TARGETS[0]: [[t, 200, 5]]}))[TARGETS[0]], [])
        self.assertEqual(self.load(history({TARGETS[0]: [[t, 200, 5, True, None]]}))[TARGETS[0]], [])

    def test_v1_is_still_read(self):
        meta = {}
        per = self.load(history({TARGETS[0]: [[iso(NOW), 200, 5]]}), meta)
        self.assertEqual(per[TARGETS[0]], [(NOW, True)])
        self.assertEqual(meta, {"schema": af.HISTORY_SCHEMA_V1})
        rec = build(both(checks()))
        self.assertEqual(rec["outcome"], "pass")
        self.assertNotIn("marker_missing_checks", measures(rec))

    def test_unknown_schemas_are_refused(self):
        for schema in ("backbar.uptime-history/3", "backbar.uptime-history/0", None):
            with self.assertRaises(af.Refused):
                self.load(history2({}, schema=schema))

    def test_a_full_clean_v2_month_passes_and_carries_the_metadata(self):
        meta = {}
        per = self.load(history2(both(checks2()), gaps=[{"at": iso(NOW), "reason": "canary-page.example"}]), meta)
        rec = af.build_record(IV, per, NOW, settings(), meta)
        self.assertEqual(rec["outcome"], "pass")
        self.assertEqual(VALIDATOR.check(rec, now=NOW + dt.timedelta(days=1), denylist=[]), [])
        self.assertTrue(rec["method"].endswith(" The checks are run from one place only: GitHub's hosted runners."))
        self.assertIsNotNone(af.TEXT_RE.fullmatch("GitHub's hosted runners"))
        m = measures(rec)
        self.assertEqual((m["marker_missing_checks"], m["read_error_checks"], m["recorded_gaps"]), (0, 0, 1))
        self.assertNotIn("canary-page.example", json.dumps(rec))

    def test_a_200_without_the_marker_is_not_shown_as_answered(self):
        rec = build_v2(both(checks2(found=lambda i: i != 7)))
        self.assertEqual(rec["outcome"], "fail")
        m = measures(rec)
        self.assertEqual((m["failed_checks"], m["marker_missing_checks"], m["read_error_checks"]), (2, 2, 0))
        self.assertLess(m["availability"], 100)

    def test_a_200_with_a_read_error_is_not_shown_as_answered(self):
        rec = build_v2(both(checks2(error=lambda i: "IncompleteRead" if i == 9 else None)))
        self.assertEqual(rec["outcome"], "fail")
        m = measures(rec)
        self.assertEqual((m["failed_checks"], m["read_error_checks"], m["marker_missing_checks"]), (2, 2, 0))

    def test_a_bad_vantage_is_not_carried(self):
        meta = {}
        self.load(history2({}, vantage="<script>x</script>"), meta)
        self.assertIsNone(meta["vantage"])
        self.load(history2({}, vantage=7), meta)
        self.assertIsNone(meta["vantage"])
        rec = af.build_record(IV, {TARGETS[0]: [], TARGETS[1]: []}, NOW, settings(), meta)
        self.assertEqual(rec["method"], af.METHOD)

    def test_a_missing_gaps_list_counts_as_none(self):
        meta = {}
        h = history2({})
        del h["gaps"]
        self.load(h, meta)
        self.assertEqual(meta["gaps"], 0)


def build_v2(per_target, now=NOW, s=None):
    s = dict(s or settings(), targets=list(per_target))
    meta = {}
    per = af.load_history(body_of(history2(per_target)), s, meta)
    return af.build_record(IV, per, now, s, meta)


class Greener(unittest.TestCase):
    """The record is never greener than the history."""

    def assert_honest(self, rec):
        self.assertEqual(VALIDATOR.check(rec, now=NOW + dt.timedelta(days=1), denylist=[]), [], rec)
        m = measures(rec)
        if rec["outcome"] == "pass":
            self.assertGreaterEqual(m["coverage"], 95)
            self.assertEqual(m["failed_checks"], 0)
            self.assertGreaterEqual(m["period_days"], 7)
        if m.get("checks_expected"):
            answered = m["checks"] - m["failed_checks"]
            self.assertLessEqual(m["availability"], answered / m["checks_expected"] * 100 + 1e-9)
            self.assertLessEqual(m["coverage"], 100)

    def test_full_month_all_answered_passes(self):
        rec = build(both(checks()))
        self.assert_honest(rec)
        self.assertEqual(rec["outcome"], "pass")
        m = measures(rec)
        self.assertEqual((m["checks"], m["checks_expected"], m["availability"]), (2 * MONTH, 2 * MONTH, 100.0))
        self.assertTrue(rec["id"].startswith("external.availability."))
        self.assertEqual(rec["freshness"], {"limit_seconds": 3600})

    def test_one_page_failing_fails_the_record(self):
        rec = build({TARGETS[0]: checks(), TARGETS[1]: checks(status=lambda i: None if i in (10, 11) else 200)})
        self.assert_honest(rec)
        self.assertEqual(rec["outcome"], "fail")
        self.assertEqual(measures(rec)["longest_outage_minutes"], 30)
        self.assertEqual(rec["counts"]["fail"], 2)

    def test_missing_check_breaks_a_run_of_unanswered_checks(self):
        page = checks2(n=10, status=lambda i: None if i in (2, 3, 5) else 200)
        del page[4]
        rec = build_v2({TARGETS[0]: page})
        self.assert_honest(rec)
        self.assertEqual(rec["outcome"], "fail")
        self.assertEqual(rec["counts"]["fail"], 3)
        self.assertEqual(rec["counts"]["not_checked"], 1)
        self.assertEqual(measures(rec)["longest_outage_minutes"], 30)

    def test_skipped_runs_are_not_answers(self):
        gappy = checks()
        del gappy[100:400]   # GitHub skipped 300 runs
        rec = build({TARGETS[0]: checks(), TARGETS[1]: gappy})
        self.assert_honest(rec)
        self.assertEqual(rec["outcome"], "unknown")
        self.assertIn("too many checks are missing", rec["reason"])

    def test_late_runs_still_count(self):
        # Runs up to 7 minutes late, as GitHub's schedule often is.
        late = [[iso(dt.datetime.strptime(c[0], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
                     + dt.timedelta(seconds=(i * 37) % 420)), c[1], c[2]] for i, c in enumerate(checks())]
        rec = build(both(late))
        self.assert_honest(rec)
        self.assertEqual(rec["outcome"], "pass")

    def test_a_page_missing_from_the_history_is_not_a_pass(self):
        per = af.load_history(body_of(history({TARGETS[0]: checks()})), settings())
        rec = af.build_record(IV, per, NOW, settings())
        self.assert_honest(rec)
        self.assertEqual(rec["outcome"], "unknown")
        self.assertEqual(measures(rec)["checks_expected"], 2 * MONTH)

    def test_duplicates_and_padding_collapse(self):
        cs = checks(n=8 * DAY)
        rec = build(both(list(reversed([list(c) for c in cs] * 4))))
        self.assert_honest(rec)
        self.assertEqual(measures(rec)["checks"], 2 * 8 * DAY)
        cs.append([cs[50][0], 500, 1])
        self.assertEqual(build(both(cs))["outcome"], "fail")

    def test_a_lying_interval_is_refused(self):
        with self.assertRaises(af.Refused):
            build(both(checks(n=800)[::4]))

    def test_empty_and_all_future_histories(self):
        for cs in ([], checks(n=50, end=NOW + dt.timedelta(days=2)), checks(n=50, end=NOW - dt.timedelta(days=40))):
            rec = build(both(cs))
            self.assert_honest(rec)
            self.assertEqual(rec["outcome"], "unknown")
            self.assertEqual(rec["measures"][0]["status"], "not measured")

    def test_a_truncated_history_never_passes(self):
        outage = range(1000, 1100)
        full = checks(status=lambda i: 502 if i in outage else 200)
        self.assertEqual(build(both(full))["outcome"], "fail")
        for keep in (1, 4, DAY, DAY * 6):
            rec = build(both(full[-keep:]))
            self.assert_honest(rec)
            self.assertNotEqual(rec["outcome"], "pass", keep)

    def test_exactly_the_minimum_period_passes(self):
        n = int(af.MIN_PASS_PERIOD.total_seconds() // IV) + 1
        rec = build(both(checks(n=n)))
        self.assert_honest(rec)
        self.assertEqual(rec["outcome"], "pass")
        self.assertEqual(build(both(checks(n=n - 1)))["outcome"], "unknown")
        self.assertIn("less than seven days", build(both(checks(n=n - 1)))["reason"])

    def test_older_than_the_window_is_ignored(self):
        rec = build(both(checks(n=MONTH + 500)))
        self.assertLessEqual(measures(rec)["period_days"], 30)


def run_with(per_target, now=NOW, state=None):
    d = tempfile.mkdtemp()
    out = os.path.join(d, "out")
    os.mkdir(out)
    state = state or tempfile.mkdtemp()
    conn = FakeConn(FakeResponse(200, body_of(history(per_target))))
    rec = af.run(write_cred(d), out_dir=out, state_dir=state, now=now, connect=lambda: conn, validator=VALIDATOR)
    return rec, state


class KeptCopy(unittest.TestCase):
    """The public file can be rewritten; a failure once seen stays counted."""

    def outage_month(self):
        return checks(status=lambda i: 502 if 2000 <= i < 2008 else 200)

    def test_a_failure_later_dropped_is_still_counted(self):
        full = self.outage_month()
        rec, state = run_with(both(full))
        self.assertEqual(rec["outcome"], "fail")
        dropped = [c for c in full if c[1] == 200]
        rec, _ = run_with(both(dropped), now=NOW + dt.timedelta(minutes=5), state=state)
        self.assertEqual(rec["outcome"], "fail")
        self.assertEqual(rec["counts"]["fail"], 16)

    def test_a_failure_later_rewritten_to_200_is_still_counted(self):
        full = self.outage_month()
        rec, state = run_with(both(full))
        rewritten = [[c[0], 200, c[2]] for c in full]
        rec, _ = run_with(both(rewritten), now=NOW + dt.timedelta(minutes=5), state=state)
        self.assertEqual(rec["outcome"], "fail")

    def test_the_failure_ages_out_after_30_days(self):
        rec, state = run_with(both(self.outage_month()))
        later = NOW + dt.timedelta(days=31)
        rec, _ = run_with(both(checks(end=later)), now=later, state=state)
        self.assertEqual(rec["outcome"], "pass")

    def test_dense_or_padded_history_keeps_the_state_small(self):
        # Checks every 60 s against a 900 s interval, five pages, 30 days.
        kept = {}
        dense = [(dt.datetime.strptime(c[0], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc), True)
                 for c in checks(n=30 * 24 * 60, interval=60)]
        names = ["a", "b", "c", "d", "e"]
        for k in names:
            af.merge(kept, k, dense, NOW, IV)
        d = tempfile.mkdtemp()
        af.save_state(d, dict(settings(), targets=names), kept)
        size = os.path.getsize(os.path.join(d, af.STATE_NAME))
        self.assertLess(size, 512 * 1024, size)
        self.assertLessEqual(max(len(v) for v in kept.values()), MONTH + 2)

    def test_state_is_private_and_resets_on_new_settings(self):
        _, state = run_with(both(checks(n=10)))
        self.assertEqual(os.listdir(state), [af.STATE_NAME])
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(state, af.STATE_NAME)).st_mode), 0o600)
        self.assertEqual(af.load_state(state, dict(settings(), interval=600)), {})
        self.assertNotEqual(af.load_state(state, settings()), {})
        with open(os.path.join(state, af.STATE_NAME), "w") as f:
            f.write("[" * 100000)
        self.assertEqual(af.load_state(state, settings()), {})


class Record(unittest.TestCase):
    def test_validate_copy_is_pinned(self):
        with open(os.path.join(HERE, "validate.py"), "rb") as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(), VALIDATE_SHA256,
                             "validate.py must be the copy of " + VALIDATE_FROM)
        src = os.environ.get("BACKBAR_EXAMPLES_SRC")
        if src:
            with open(os.path.join(src, "evidence", "validate.py"), "rb") as f:
                self.assertEqual(hashlib.sha256(f.read()).hexdigest(), VALIDATE_SHA256,
                                 "the examples repository's validate.py has changed: refresh the copy")

    def test_source_and_evidence_link(self):
        rec = build(both(checks()))
        af.check_record(rec, settings(), NOW, VALIDATOR)
        self.assertEqual(rec["source"], {"kind": "external", "name": "the owner/uptime scheduled check",
                                         "version": None})
        self.assertEqual(rec["evidence"], [{"label": "The checker's history", "url": EVIDENCE}])
        self.assertNotIn(URL, json.dumps(rec))
        self.assertNotIn("category", rec)
        self.assertNotIn("supersedes", rec)

    def test_unnamed_when_no_link_is_set(self):
        s = settings(evidence="", source="an independent availability checker")
        rec = af.build_record(IV, af.load_history(body_of(history(both(checks()))), s), NOW, s)
        self.assertEqual(rec["source"]["name"], "an independent availability checker")
        self.assertIn("withheld", rec["evidence"][0])

    def test_nothing_from_the_history_is_copied(self):
        text = json.dumps(build(both(checks())))
        for c in CANARIES:
            self.assertNotIn(c, text)

    def test_a_record_holding_the_raw_url_is_refused(self):
        rec = build(both(checks()))
        rec["subject"] = "Read from " + URL
        with self.assertRaises(af.Refused):
            af.check_record(rec, settings(), NOW, VALIDATOR)

    def test_approved_and_provisional_words(self):
        rec = build(both(checks()))
        self.assertEqual(rec["subject"], "The public pages, checked from outside the server.")
        self.assertEqual([m["label"] for m in rec["measures"]],
                         ["Period covered", "Checks expected", "Checks made", "Checks not answered",
                          "Share of expected checks made", "Share of expected checks answered",
                          "Longest run of checks not answered", "Check interval"])
        self.assertTrue(af.REASON_SHORT.startswith("The public pages answered every recorded check"))


class Main(unittest.TestCase):
    """The whole run: fixed messages only, and nothing from the history in
    the output."""

    def run_main(self, response=None, raise_on=None, getaddrinfo=None):
        d = tempfile.mkdtemp()
        out = os.path.join(d, "out")
        os.mkdir(out)
        write_cred(d)
        conn = FakeConn(response, raise_on)
        o, e = io.StringIO(), io.StringIO()
        orig = af.run
        af.run = lambda path: orig(path, out_dir=out, state_dir=d, now=NOW,
                                   connect=None if getaddrinfo else (lambda: conn),
                                   getaddrinfo=getaddrinfo or socket.getaddrinfo, validator=VALIDATOR)
        os.environ["CREDENTIALS_DIRECTORY"] = d
        try:
            with redirect_stdout(o), redirect_stderr(e):
                rc = af.main()
        finally:
            af.run = orig
            del os.environ["CREDENTIALS_DIRECTORY"]
        text = o.getvalue() + e.getvalue()
        for name in os.listdir(out):
            with open(os.path.join(out, name)) as f:
                text += f.read()
        for c in CANARIES + [URL]:
            self.assertNotIn(c, text)
        self.assertNotIn("Traceback", text)
        return rc, text

    def test_good_run(self):
        rc, text = self.run_main(FakeResponse(200, body_of(history(both(checks())))))
        self.assertEqual(rc, 0)
        self.assertIn('"pass"', text)

    def test_every_failure_prints_one_fixed_sentence(self):
        def gai_private(host, port, type=0):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", port))]
        cases = [dict(response=FakeResponse(302, b"{}", {"Location": "https://elsewhere.example/"})),
                 dict(response=FakeResponse(200, b"<html>", {"Content-Type": "text/html"})),
                 dict(response=FakeResponse(200, b"{broken")), dict(raise_on="request"),
                 dict(raise_on="response"), dict(getaddrinfo=gai_private)]
        for c in cases:
            rc, text = self.run_main(**c)
            self.assertEqual(rc, 1, c)
            self.assertIn(text.strip(), list(af.MSG.values()) + ["The availability fetch failed unexpectedly."])


class Write(unittest.TestCase):
    def test_atomic_0644_and_only_availability_json(self):
        d = tempfile.mkdtemp()
        af.write(build(both(checks())), d)
        self.assertEqual(os.listdir(d), ["availability.json"])
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(d, "availability.json")).st_mode), 0o644)

    def test_failure_leaves_the_previous_file(self):
        d = tempfile.mkdtemp()
        af.write(build(both(checks())), d)
        with open(os.path.join(d, "availability.json"), "rb") as f:
            before = f.read()
        os.chmod(d, 0o555)
        try:
            if os.access(d, os.W_OK):
                self.skipTest("running as root")
            with self.assertRaises(af.Refused):
                af.write(build(both(checks(status=lambda i: 500))), d)
        finally:
            os.chmod(d, 0o755)
        with open(os.path.join(d, "availability.json"), "rb") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(os.listdir(d), ["availability.json"])

    def test_a_failed_run_writes_nothing(self):
        d = tempfile.mkdtemp()
        af.write(build(both(checks())), d)
        with open(os.path.join(d, "availability.json"), "rb") as f:
            before = f.read()
        with self.assertRaises(af.Refused):
            af.run(write_cred(tempfile.mkdtemp()), out_dir=d, state_dir=tempfile.mkdtemp(), now=NOW,
                   connect=lambda: FakeConn(FakeResponse(500, b"")), validator=VALIDATOR)
        with open(os.path.join(d, "availability.json"), "rb") as f:
            self.assertEqual(f.read(), before)


if __name__ == "__main__":
    unittest.main(verbosity=1)
