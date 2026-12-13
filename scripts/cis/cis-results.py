#!/usr/bin/env python3
"""cis-results: compare a CIS scan with the expected results.

RESULTS is either an OpenSCAP XCCDF results file (RESULTS.xml), keyed by
ComplianceAsCode rule id, or the JSON report of Ansible Lockdown's CIS
Ubuntu 24.04 v2.0.0 audit run by syver (RESULTS.json), keyed by the
benchmark's recommendation number. A syver report has many checks per
recommendation; they fold into one result for the number: "fail" when any
check fails, "pass" when none fails and at least one passes, and "skip" when
every check was skipped.

    cis-results.py compare RESULTS.xml EXPECTED.tsv [--arch ARCH] [--overrides FILE] [--json]
        Print every rule whose result differs from EXPECTED.tsv, and exit 1
        when there is at least one. ARCH is the scanned machine's
        architecture; OpenSCAP does not record it, so it defaults to the
        architecture of the machine running this script. Rows in FILE
        (same format) replace EXPECTED.tsv's rows for their rules; `make
        cis-scan` uses ansible/cis/expected-lima.tsv for the Lima VM's own
        differences from a server.

    cis-results.py update RESULTS.xml EXPECTED.tsv [--arch ARCH] [--overrides FILE]
        Rewrite EXPECTED.tsv so that it matches RESULTS.xml for ARCH. Rows for
        the other architecture, and every note, are kept. Rules that FILE
        overrides on ARCH are left as they are, because the scan shows the
        test VM's result for them, not a server's.

    cis-results.py summary RESULTS.xml
        Print the count of each result, then the failing and erroring rules.

EXPECTED.tsv has one row per rule, with tab-separated columns: the rule id
(without the xccdf_org.ssgproject.content_rule_ prefix), the expected result,
the architecture the row applies to ("any", "x86_64" or "aarch64") and a
note. A rule may have one "any" row, or one row per architecture. A rule
whose only row names the other architecture cannot be judged on this one and
is skipped. Lines starting with "#" are comments. Rules the tailoring
deselects ("notselected") are not listed.

Only the standard library is used, so the same file runs on a server.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import sys
import xml.etree.ElementTree as ET

XCCDF = "{http://checklists.nist.gov/xccdf/1.2}"
PREFIX = "xccdf_org.ssgproject.content_rule_"
ARCHES = ("any", "x86_64", "aarch64")
HEADER = """\
# The OpenSCAP result each selected rule of the tailored CIS Level 2 profile
# is expected to give on a server built by this scaffold. `make cis-scan`
# and the weekly scan on each server compare a scan with this file; any
# difference is reported. A pull request that changes the hardening updates
# this file in the same pull request (docs/06, "Expected results").
#
# Columns, tab-separated: rule id, expected result, architecture ("any",
# "x86_64" or "aarch64"), note. A rule whose only row names one architecture
# can be judged only there. Regenerate the rows for one architecture with
#   python3 scripts/cis/cis-results.py update RESULTS.xml ansible/cis/expected-results.tsv
# which keeps the notes and the other architecture's rows.
"""


def read_syver(path: str) -> dict[str, str]:
    with open(path, encoding="utf-8") as fh:
        report = json.load(fh)
    seen: dict[str, set[str]] = {}
    for check in report.get("results", []):
        ids = (check.get("meta") or {}).get("CIS_ID")
        if ids is None:
            continue  # the audit's own metadata checks carry no number
        for cis_id in [ids] if isinstance(ids, (str, int, float)) else ids:
            state = "skip" if check.get("skipped") else ("pass" if check.get("successful") else "fail")
            seen.setdefault(str(cis_id), set()).add(state)
    if not seen:
        raise SystemExit(f"cis-results: {path} has no results with a CIS_ID")
    return {k: "fail" if "fail" in v else ("pass" if "pass" in v else "skip") for k, v in seen.items()}

HEADER_V2 = """\
# The result Ansible Lockdown's CIS Ubuntu 24.04 v2.0.0 audit (run by syver)
# is expected to give for each recommendation, by number, on a server built by
# this scaffold. `make cis-scan` scores its VM with that audit and compares the
# result with this file; the audit never runs on a production server. Results
# are pass, fail or skip. A row that expects fail says why in its note: a
# docs/08 exception, or a check that is stricter than the benchmark's own
# audit (the benchmark's wording, not the audit's, is the standard).
#
# Columns, tab-separated: recommendation number, expected result,
# architecture ("any", "x86_64" or "aarch64"), note. Regenerate the rows for
# one architecture with
#   python3 scripts/cis/cis-results.py update RESULTS.json ansible/cis/expected-results-v2.tsv
# which keeps the notes and the other architecture's rows.
"""


def read_results(path: str) -> dict[str, str]:
    if path.endswith(".json"):
        return read_syver(path)
    root = ET.parse(path).getroot()
    test = root.find(f".//{XCCDF}TestResult")
    if test is None:
        raise SystemExit(f"cis-results: {path} has no TestResult")
    results = {}
    for rr in test.findall(f"{XCCDF}rule-result"):
        rule = rr.get("idref", "")
        if rule.startswith(PREFIX):
            rule = rule[len(PREFIX):]
        res = rr.find(f"{XCCDF}result")
        if res is not None and res.text != "notselected":
            results[rule] = res.text
    return results


def read_expected(path: str) -> list[list[str]]:
    rows = []
    with open(path, encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            line = line.rstrip("\n")
            if not line or line.startswith("#"):
                continue
            cols = line.split("\t")
            if len(cols) < 3 or cols[2] not in ARCHES:
                raise SystemExit(f"cis-results: {path}:{n}: expected rule, result, architecture[, note]")
            rows.append((cols + [""])[:4])
    seen = {}
    for rule, _, arch, _ in rows:
        seen.setdefault(rule, []).append(arch)
    for rule, arches in seen.items():
        if len(arches) != len(set(arches)) or ("any" in arches and len(arches) > 1):
            raise SystemExit(f"cis-results: {path}: {rule} has conflicting rows {arches}")
    return rows


def expected_for(rows: list[list[str]], arch: str) -> tuple[dict[str, tuple[str, str]], set[str]]:
    """The expected result per rule on ARCH, and the rules judged only elsewhere."""
    want, elsewhere = {}, set()
    for rule, result, row_arch, note in rows:
        if row_arch in ("any", arch):
            want[rule] = (result, note)
    for rule, _, row_arch, _ in rows:
        if rule not in want and row_arch != arch:
            elsewhere.add(rule)
    return want, elsewhere


def norm_arch(arch: str | None) -> str:
    arch = (arch or platform.machine()).lower()
    return {"arm64": "aarch64", "amd64": "x86_64"}.get(arch, arch)


def compare(args) -> int:
    results = read_results(args.results)
    arch = norm_arch(args.arch)
    want, elsewhere = expected_for(read_expected(args.expected), arch)
    if args.overrides:
        o_want, o_elsewhere = expected_for(read_expected(args.overrides), arch)
        for rule in o_want:
            want[rule] = o_want[rule]
            elsewhere.discard(rule)
        elsewhere |= o_elsewhere - set(want)
    diffs = []
    for rule in sorted(set(results) | set(want)):
        if rule in elsewhere:
            continue
        got = results.get(rule, "absent")
        exp, note = want.get(rule, ("unlisted", ""))
        if got != exp:
            diffs.append({"rule": rule, "expected": exp, "actual": got, "note": note})
    if args.json:
        json.dump({"arch": arch, "rules": len(results), "skipped": sorted(elsewhere & set(results)),
                   "differences": diffs}, sys.stdout, indent=1)
        print()
    else:
        judged = len([r for r in results if r not in elsewhere])
        print(f"cis-results: {judged} rules judged on {arch}, {len(diffs)} differ from the expected results"
              + (f", {len(elsewhere & set(results))} judged on another architecture only" if elsewhere & set(results) else ""))
        for d in diffs:
            print(f"  {d['rule']}: expected {d['expected']}, got {d['actual']}" + (f" ({d['note']})" if d["note"] else ""))
    return 1 if diffs else 0


def update(args) -> int:
    results = read_results(args.results)
    header = HEADER_V2 if args.results.endswith(".json") else HEADER
    arch = norm_arch(args.arch)
    rows = read_expected(args.expected) if os.path.exists(args.expected) else []
    if args.overrides:
        skip, _ = expected_for(read_expected(args.overrides), arch)
        results = {k: v for k, v in results.items() if k not in skip}
    by_rule: dict[str, dict[str, tuple[str, str]]] = {}
    for rule, result, row_arch, note in rows:
        by_rule.setdefault(rule, {})[row_arch] = (result, note)
    other = "aarch64" if arch == "x86_64" else "x86_64"
    for rule in set(by_rule) - set(results) - (set(skip) if args.overrides else set()):
        by_rule[rule].pop(arch, None)
        if "any" in by_rule[rule]:
            by_rule[rule][other] = by_rule[rule].pop("any")
        if not by_rule[rule]:
            del by_rule[rule]
    for rule, got in results.items():
        cur = by_rule.setdefault(rule, {})
        if "any" in cur:
            res, note = cur["any"]
            if res != got:
                del cur["any"]
                cur[other] = (res, note)
                cur[arch] = (got, note)
        elif arch in cur:
            cur[arch] = (got, cur[arch][1])
        elif other in cur and cur[other][0] == got:
            cur["any"] = cur.pop(other)
        elif not cur:
            cur["any"] = (got, "")
        else:
            cur[arch] = (got, cur.get(other, ("", ""))[1])
    with open(args.expected, "w", encoding="utf-8") as fh:
        fh.write(header)
        for rule in sorted(by_rule):
            for row_arch in ARCHES:
                if row_arch in by_rule[rule]:
                    res, note = by_rule[rule][row_arch]
                    fh.write("\t".join([rule, res, row_arch, note]).rstrip("\t") + "\n")
    print(f"cis-results: wrote {args.expected} ({len(results)} rules from {arch})")
    return 0


def summary(args) -> int:
    results = read_results(args.results)
    counts: dict[str, int] = {}
    for r in results.values():
        counts[r] = counts.get(r, 0) + 1
    print(" ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    for kind in ("fail", "error"):
        names = sorted(k for k, v in results.items() if v == kind)
        if names:
            print(f"{kind}: " + " ".join(names))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("compare", "update"):
        p = sub.add_parser(name)
        p.add_argument("results")
        p.add_argument("expected")
        p.add_argument("--arch")
        if name == "compare":
            p.add_argument("--json", action="store_true")
        p.add_argument("--overrides")
    p = sub.add_parser("summary")
    p.add_argument("results")
    args = ap.parse_args()
    return {"compare": compare, "update": update, "summary": summary}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
