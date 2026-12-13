#!/usr/bin/env python3
"""Tests for cis-results.py: compare, update, overrides and architecture rows."""

import json
import os
import subprocess
import sys
import tempfile

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cis-results.py")
P = "xccdf_org.ssgproject.content_rule_"


def results_xml(d: str, results: dict) -> str:
    rr = "".join(f'<rule-result idref="{P}{k}"><result>{v}</result></rule-result>' for k, v in results.items())
    path = os.path.join(d, "results.xml")
    with open(path, "w") as fh:
        fh.write('<Benchmark xmlns="http://checklists.nist.gov/xccdf/1.2"><TestResult>'
                 f"{rr}</TestResult></Benchmark>")
    return path


def results_json(d: str, checks: list) -> str:
    """A syver report: (CIS_ID or list of them, successful, skipped) per check."""
    path = os.path.join(d, "results.json")
    with open(path, "w") as fh:
        json.dump({"results": [{"meta": {"CIS_ID": i}, "successful": ok, "skipped": sk, "title": "t"}
                               for i, ok, sk in checks] + [{"meta": {}, "successful": False, "skipped": False}],
                   "summary": {}}, fh)
    return path


def tsv(d: str, name: str, rows: list) -> str:
    path = os.path.join(d, name)
    with open(path, "w") as fh:
        fh.write("# comment\n" + "".join("\t".join(r) + "\n" for r in rows))
    return path


def run(*args) -> tuple[int, str]:
    r = subprocess.run([sys.executable, "-I", TOOL, *args], capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def main() -> int:
    bad = 0

    def expect(name, cond, out=""):
        nonlocal bad
        print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"\n{out}"))
        bad += 0 if cond else 1

    with tempfile.TemporaryDirectory() as d:
        xml = results_xml(d, {"a": "pass", "b": "fail", "c": "notapplicable", "skip": "notselected", "lima": "fail"})
        exp = tsv(d, "exp.tsv", [("a", "pass", "any"), ("b", "fail", "any", "known"), ("c", "pass", "x86_64"),
                                 ("c", "notapplicable", "aarch64"), ("lima", "pass", "any"), ("x86only", "pass", "x86_64")])
        ovr = tsv(d, "ovr.tsv", [("lima", "fail", "any", "rig")])

        code, out = run("compare", xml, exp, "--arch", "aarch64", "--overrides", ovr)
        expect("a matching scan passes", code == 0, out)
        code, out = run("compare", xml, exp, "--arch", "aarch64")
        expect("a rig difference without overrides fails", code == 1 and "lima: expected pass, got fail" in out, out)
        code, out = run("compare", xml, exp, "--arch", "x86_64", "--overrides", ovr)
        expect("an x86_64 row is judged on x86_64", code == 1 and "c: expected pass, got notapplicable" in out
               and "x86only: expected pass, got absent" in out, out)

        xml2 = results_xml(d, {"a": "fail", "b": "fail", "c": "notapplicable", "lima": "fail", "new": "pass"})
        code, out = run("compare", xml2, exp, "--arch", "aarch64", "--overrides", ovr)
        expect("a changed and an unlisted rule are reported", code == 1 and "a: expected pass, got fail" in out
               and "new: expected unlisted, got pass" in out, out)

        code, out = run("update", xml2, exp, "--arch", "aarch64", "--overrides", ovr)
        text = open(exp).read()
        expect("update writes the new results",
               "a\tfail\taarch64" in text and "a\tpass\tx86_64" in text and "new\tpass\tany" in text, text)
        expect("update keeps notes and other-architecture rows",
               "b\tfail\tany\tknown" in text and "x86only\tpass\tx86_64" in text and "c\tpass\tx86_64" in text, text)
        expect("update leaves overridden rules alone", "lima\tpass\tany" in text, text)
        code, out = run("compare", xml2, exp, "--arch", "aarch64", "--overrides", ovr)
        expect("the updated file matches the scan", code == 0, out)

        js = results_json(d, [("1.1.1", True, False), ("1.1.1", False, False), ("1.2", True, False),
                              ("1.2", False, True), ("1.3", False, True), (["2.1", "2.2"], True, False)])
        code, out = run("summary", js)
        expect("syver checks fold by number: any failure fails, all skipped skips",
               code == 0 and "fail=1 pass=3 skip=1" in out and "fail: 1.1.1" in out, out)
        v2 = tsv(d, "v2.tsv", [("1.1.1", "fail", "any", "stricter than the benchmark"), ("1.2", "pass", "any"),
                               ("1.3", "skip", "any"), ("2.1", "pass", "any"), ("2.2", "pass", "any")])
        code, out = run("compare", js, v2, "--arch", "x86_64")
        expect("a syver report compares by recommendation number", code == 0, out)
        code, out = run("update", js, os.path.join(d, "new-v2.tsv"), "--arch", "x86_64")
        text = open(os.path.join(d, "new-v2.tsv")).read()
        expect("update writes a v2 file with the v2 header", "Lockdown" in text and "1.1.1\tfail\tany" in text, text)

        bad_tsv = tsv(d, "bad.tsv", [("a", "pass", "any"), ("a", "fail", "x86_64")])
        code, out = run("compare", xml, bad_tsv)
        expect("an 'any' row beside an architecture row is refused", code != 0 and "conflicting rows" in out, out)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
