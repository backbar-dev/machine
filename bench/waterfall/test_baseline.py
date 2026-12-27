#!/usr/bin/env python3
"""Tests for baseline.py: the results file and the comparison with the previous release.

    python3 bench/waterfall/test_baseline.py
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
BASELINE = os.path.join(HERE, "baseline.py")
sys.path.insert(0, HERE)
import baseline  # noqa: E402


def rec(stage, rnd, rps, cpu_us=100.0, procs=None):
    procs = procs or {"caddy": (cpu_us * 0.6, cpu_us * 0.4)}
    return {"label": f"{stage}.r{rnd}", "load": {"rps": rps, "p50_ms": 1.0, "p99_ms": 3.0},
            "sut": {"host": {"busy_pct": 100.0 * rps * cpu_us / 1e6, "steal_pct": 0.0},
                    "proc": {n: {"user_us_req": u, "sys_us_req": s, "vol_per_req": 1.0, "nonvol_per_req": 0.5, "rss_mb": 20.0}
                             for n, (u, s) in procs.items()}}}


def write_run(d, rates, cpu=None):
    """rates: stage -> [rps by round]; a results.jsonl with the interleaved rounds."""
    lines = []
    for rnd in (1, 2, 3):
        for st, rs in rates.items():
            lines.append(json.dumps(rec(st, rnd, rs[rnd - 1], (cpu or {}).get(st, 100.0))))
    p = os.path.join(d, "results.jsonl")
    with open(p, "w") as f:
        f.write("\n".join(lines) + "\n")
    prov = os.path.join(d, "provenance.txt")
    with open(prov, "w") as f:
        f.write("date: test\n")
    return p, prov


GOOD = {"s1": [20000, 20400, 19800], "s4": [3500, 3600, 3450], "s6": [2500, 2550, 2450], "s8": [1300, 1320, 1280], "s11": [420, 425, 415]}


def export(d, date, rates, release="v1", cpu=None):
    p, prov = write_run(d, rates, cpu)
    out = subprocess.run([sys.executable, "-I", BASELINE, "export", p, prov, "--date", date, "--cost", "0.06", "--release", release, "--dir", d],
                         capture_output=True, text=True, check=True).stdout.strip()
    return out


def compare(new, d):
    r = subprocess.run([sys.executable, "-I", BASELINE, "compare", new, "--dir", d], capture_output=True, text=True)
    return r.returncode, r.stdout


class Baseline(unittest.TestCase):
    def test_export_schema(self):
        with tempfile.TemporaryDirectory() as d:
            path = export(d, "2026-12-09", GOOD)
            self.assertTrue(path.endswith("results-2026-12-09.json"))
            with open(path) as f:
                doc = json.load(f)
            self.assertEqual(doc["schema"], "backbar.perf-waterfall/1")
            self.assertEqual([c["id"] for c in doc["configurations"]], ["s1", "s4", "s6", "s8", "s11"])
            c = doc["configurations"][0]
            self.assertEqual(c["max_rps"]["runs"], [20000, 20400, 19800])
            self.assertEqual(c["max_rps"]["median"], 20000)
            self.assertIn("caddy", c["cpu_per_request_flat_out"]["by_process"])
            self.assertEqual(doc["method"]["rounds"], 3)
            # a second release on the same day gets its own file
            self.assertTrue(export(d, "2026-12-09", GOOD).endswith("results-2026-12-09-2.json"))

    def test_first_baseline_has_nothing_to_compare(self):
        with tempfile.TemporaryDirectory() as d:
            code, out = compare(export(d, "2026-12-09", GOOD), d)
            self.assertEqual(code, 0)
            self.assertIn("nothing to compare", out)

    def test_same_speed_is_not_a_regression(self):
        with tempfile.TemporaryDirectory() as d:
            export(d, "2026-12-09", GOOD)
            code, out = compare(export(d, "2026-12-16", {k: [x * 1.03 for x in v] for k, v in GOOD.items()}), d)
            self.assertEqual(code, 0)
            self.assertNotIn("REGRESSION", out)
            self.assertIn("No regression", out)

    def test_a_slower_box_is_not_a_regression(self):
        # the whole box is 30% slower, control included: every stage holds its share of the control
        with tempfile.TemporaryDirectory() as d:
            export(d, "2026-12-09", GOOD)
            code, out = compare(export(d, "2026-12-16", {k: [x * 0.7 for x in v] for k, v in GOOD.items()}, cpu={k: 140.0 for k in GOOD}), d)
            self.assertNotIn("REGRESSION", out, out)

    def test_a_stage_that_loses_a_quarter_is_reported_and_does_not_fail(self):
        with tempfile.TemporaryDirectory() as d:
            export(d, "2026-12-09", GOOD)
            slow = dict(GOOD, s8=[x * 0.72 for x in GOOD["s8"]])
            code, out = compare(export(d, "2026-12-16", slow), d)
            self.assertEqual(code, 0)
            self.assertIn("REGRESSION", out)
            self.assertIn("8. Interlock forward_auth", out.split("REGRESSION:")[1])
            self.assertNotIn("4. Caddy with TLS", out.split("REGRESSION:")[1])

    def test_a_cpu_rise_is_reported(self):
        with tempfile.TemporaryDirectory() as d:
            export(d, "2026-12-09", GOOD)
            code, out = compare(export(d, "2026-12-16", GOOD, cpu={"s6": 150.0}), d)
            self.assertEqual(code, 0)
            self.assertIn("CPU a request", out.split("REGRESSION:")[1])

    def test_a_wide_spread_widens_the_threshold(self):
        # a drop of 15% is inside the spread when the previous runs themselves differed by 20%
        with tempfile.TemporaryDirectory() as d:
            noisy = dict(GOOD, s8=[1100, 1300, 1500])
            export(d, "2026-12-09", noisy)
            code, out = compare(export(d, "2026-12-16", dict(GOOD, s8=[1105, 1110, 1120])), d)
            self.assertNotIn("REGRESSION:", out, out)

    def test_previous_is_the_latest_earlier_file(self):
        with tempfile.TemporaryDirectory() as d:
            export(d, "2026-12-01", GOOD, release="old")
            export(d, "2026-12-09", GOOD, release="prev")
            code, out = compare(export(d, "2026-12-16", GOOD, release="new"), d)
            self.assertIn("against prev", out)

    def test_a_new_release_compares_with_the_committed_results(self):
        with tempfile.TemporaryDirectory() as d:
            code, out = compare(export(d, "2999-01-01", GOOD), HERE)
            self.assertEqual(code, 0)
            self.assertIn("11. Circuit page", out)
            self.assertNotIn("nothing to compare", out)


if __name__ == "__main__":
    unittest.main()
