#!/usr/bin/env python3
"""Tests of check-continuity.py, on small made-up runs.

    python3 deployd/e2e/test_check_continuity.py

Each case writes a request log, a records dump and a journal, runs the
checker and checks its result and the lines that explain it.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import unittest

CHECKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "check-continuity.py")
T0 = dt.datetime(2026, 12, 8, tzinfo=dt.timezone.utc)


def at(s: float) -> str:
    return (T0 + dt.timedelta(seconds=s)).isoformat().replace("+00:00", "Z")


def base_log() -> list[dict]:
    log = [dict(start=at(i), end=at(i + 0.1), kind="write", target="r/records", client="w0", seq=i, status=201, release="r1")
           for i in range(1, 101)]
    log.append(dict(start=at(101), end=at(101.1), kind="read", target="r/records", client="w0", status=200,
                    seq_max=100, seq_count=100, seq_gaps=0))
    log.append(dict(start=at(50), end=at(70), kind="stream", target="r/stream", status=200, lines=20, complete=True))
    return log


def good_dump() -> dict:
    return {"records": [["w0", i, "r1"] for i in range(1, 101)],
            "job_runs": [["w0:50", "r1", "x"], ["w0:100", "r1", "x"]]}


class Checker(unittest.TestCase):
    def run_case(self, log, dump=None, journal=None, *args):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "log.jsonl"), "w") as f:
                f.write("\n".join(json.dumps(e) for e in log) + "\n")
            with open(os.path.join(d, "dump.json"), "w") as f:
                json.dump(dump if dump is not None else good_dump(), f)
            jdir = os.path.join(d, "journal")
            os.mkdir(jdir)
            for i, rec in enumerate(journal or []):
                with open(os.path.join(jdir, f"{i}.json"), "w") as f:
                    json.dump(rec, f)
            p = subprocess.run([sys.executable, "-I", CHECKER, "--log", os.path.join(d, "log.jsonl"),
                                "--dump", os.path.join(d, "dump.json"), "--journal", jdir, *args],
                               capture_output=True, text=True, check=False)
            return p.returncode, p.stdout

    def test_a_clean_run_passes(self):
        rc, out = self.run_case(base_log())
        self.assertEqual(rc, 0, out)
        self.assertIn("RESULT PASS", out)

    def test_a_cut_stream_and_a_502_fail_availability(self):
        log = base_log() + [dict(start=at(80), end=at(85), kind="stream", target="r/stream", status=200, lines=7),
                            dict(start=at(90), end=at(90.1), kind="get", target="r/healthz", status=502)]
        rc, out = self.run_case(log)
        self.assertEqual(rc, 1)
        self.assertIn("FAIL 1. availability", out)
        self.assertIn("stream cut after 7 lines", out)

    def test_lost_writes_and_jobs_fail(self):
        dump = {"records": [["w0", i, "r1"] for i in range(1, 90)],
                "job_runs": [["w0:50", "r1", "x"], ["w0:50", "r2", "y"]]}
        rc, out = self.run_case(base_log(), dump)
        self.assertEqual(rc, 1)
        self.assertIn("FAIL 3. acknowledged writes: 100 acknowledged, 89 stored, 11 missing", out)
        self.assertIn("1 ran twice, 1 never ran", out)

    def test_an_unreadable_dump_fails(self):
        rc, out = self.run_case(base_log(), {"error": "no such column: seq", "records": [], "job_runs": []})
        self.assertEqual(rc, 1)
        self.assertIn("the app could not list its records: no such column: seq", out)

    def test_a_read_with_a_gap_fails(self):
        log = base_log() + [dict(start=at(102), end=at(102.1), kind="read", target="r/records", client="w0",
                                 status=200, seq_max=100, seq_count=99, seq_gaps=1)]
        rc, out = self.run_case(log)
        self.assertEqual(rc, 1)
        self.assertIn("1 reads with numbers missing", out)

    def test_a_failure_inside_a_declared_stop_first_window_is_excused(self):
        journal = [{"id": "d1", "plan": {"services": [{"name": "records", "strategy": "stop-first"}]},
                    "history": [{"at": at(88), "name": "recreate-start", "note": "records"},
                                {"at": at(92), "name": "recreate-end", "note": "records"}]}]
        log = base_log() + [dict(start=at(90), end=at(90.1), kind="get", target="r/healthz", status=502)]
        rc, out = self.run_case(log, None, journal)
        self.assertEqual(rc, 0, out)
        self.assertIn("1 failures inside them, 0 outside", out)

    def test_only_the_time_an_app_is_closed_for_its_data_is_excused(self):
        steps = lambda app: [{"at": at(a), "name": "data-update", "note": f"{app} {p}"}
                             for a, p in ((80, "rehearsing"), (88, "closing"), (90, "opening"), (92, "opened"))]
        for app, when, want in (("records", 90, 0), ("records", 84, 1), ("records", 96, 1), ("web", 90, 1)):
            journal = [{"id": "d1", "plan": {"services": [{"name": "records", "strategy": "safe-update"}]}, "history": steps(app)}]
            log = base_log() + [dict(start=at(when), end=at(when + 0.1), kind="get", target="r/healthz", status=503)]
            rc, out = self.run_case(log, None, journal)
            self.assertEqual(rc, want, (app, when, out))

    def test_a_blue_green_recreate_is_not_a_window(self):
        journal = [{"id": "d1", "plan": {"services": [{"name": "records", "strategy": "blue-green"}]},
                    "history": [{"at": at(88), "name": "recreate-start", "note": "records"},
                                {"at": at(92), "name": "recreate-end", "note": "records"}]}]
        log = base_log() + [dict(start=at(90), end=at(90.1), kind="get", target="r/healthz", status=502)]
        rc, _ = self.run_case(log, None, journal)
        self.assertEqual(rc, 1)

    def eof(self, client, start):
        return dict(start=at(start), end=at(start + 0.1), kind="write", target="r/records", client=client,
                    seq=999, status=0, error='Post "https://r/records": EOF')

    RELOAD = [{"id": "d1", "history": [{"at": at(40), "name": "plan"},
                                       {"at": at(51), "name": "caddy-reload", "note": "records -> 172.19.0.4"},
                                       {"at": at(60), "name": "committed"}]}]

    def test_the_http1_post_race_is_a_known_limit_at_a_caddy_reload(self):
        rc, out = self.run_case(base_log() + [self.eof("w0", 50)], None, self.RELOAD)
        self.assertEqual(rc, 0, out)
        self.assertIn("FAIL 1a. known limit, not blocking: 1 HTTP/1.1 POSTs met EOF", out)
        self.assertIn("RESULT PASS", out)

    def test_an_http2_eof_is_never_excused(self):
        rc, out = self.run_case(base_log() + [self.eof("h2w0", 50)], None, self.RELOAD)
        self.assertEqual(rc, 1)
        self.assertNotIn("known limit", out)

    def test_an_http1_eof_away_from_a_reload_is_not_excused(self):
        # Inside the deploy's span, but eight seconds after its only reload.
        rc, out = self.run_case(base_log() + [self.eof("w0", 59)], None, self.RELOAD)
        self.assertEqual(rc, 1)
        self.assertNotIn("known limit", out)

    def test_a_stale_read_fails(self):
        # Write 100 was acknowledged at 100.1 s; a read that began at 102 s
        # returned only up to 60, with no gaps: an older copy of the data.
        log = base_log() + [dict(start=at(102), end=at(102.1), kind="read", target="r/records", client="w0",
                                 status=200, seq_max=60, seq_count=60, seq_gaps=0)]
        rc, out = self.run_case(log)
        self.assertEqual(rc, 1)
        self.assertIn("1 stale reads", out)
        self.assertIn("returned up to 60, but 100 had been acknowledged before it began", out)

    def clock_case(self, end_wall_shift):
        with tempfile.TemporaryDirectory() as d:
            clock = os.path.join(d, "clock.jsonl")
            with open(clock, "w") as f:
                f.write(json.dumps({"mark": "start", "wall": 1000.0, "mono": 50.0, "offset": "+120us"}) + "\n")
                f.write(json.dumps({"mark": "end", "wall": 1600.0 + end_wall_shift, "mono": 650.0, "offset": "+90us"}) + "\n")
            return self.run_case(base_log(), None, None, "--clock", clock)

    def test_a_steady_clock_passes(self):
        rc, out = self.clock_case(0.02)
        self.assertEqual(rc, 0, out)
        self.assertIn("PASS 0. clock", out)

    def test_a_clock_step_fails_the_run(self):
        rc, out = self.clock_case(3.0)
        self.assertEqual(rc, 1)
        self.assertIn("FAIL 0. clock", out)
        self.assertIn("was +3.000 s", out)

    def test_a_step_out_and_back_fails_the_run(self):
        # The wall clock jumps 5 s ahead before the first deploy and back
        # again before the second: the first and last marks agree.
        with tempfile.TemporaryDirectory() as d:
            clock = os.path.join(d, "clock.jsonl")
            marks = [("start", 1000.0, 50.0), ("before deploy-1", 1105.0, 150.0),
                     ("before deploy-2", 1200.0, 250.0), ("end", 1300.0, 350.0)]
            with open(clock, "w") as f:
                for m, w, mo in marks:
                    f.write(json.dumps({"mark": m, "wall": w, "mono": mo, "offset": "+1ms"}) + "\n")
            rc, out = self.run_case(base_log(), None, None, "--clock", clock)
        self.assertEqual(rc, 1)
        self.assertIn("FAIL 0. clock", out)
        self.assertIn('between "start" and "before deploy-1"', out)

    def test_a_forbidden_release_fails(self):
        log = base_log() + [dict(start=at(95), end=at(95.1), kind="get", target="r/healthz", status=200, release="e2e-rbad")]
        rc, out = self.run_case(log, None, None, "--forbid-release", "e2e-rbad")
        self.assertEqual(rc, 1)
        self.assertIn("1 answers from a forbidden release", out)


if __name__ == "__main__":
    unittest.main(verbosity=1)
