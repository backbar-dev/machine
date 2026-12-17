#!/usr/bin/env python3
"""Compare the coverage table with the code, in both directions.

    python3 scripts/coverage/check.py --interlock PATH [--machine PATH]
                                      [--table PATH] [--require-outcomes]
    python3 scripts/coverage/check.py --print-pin

The table is spec/backbar-yaml/v1/coverage.tsv. The check fails when:
  - a mechanism extract.py finds in the code has no row;
  - a row with check "code" names something extract.py cannot find;
  - a row with check "spec-only" names something the code does have, so the
    row is out of date;
  - a row cites a section that README.md does not have;
  - the table itself is malformed: a missing column, an unknown value, or an
    id used twice;
  - with --require-outcomes, a row's outcome is still "undecided".

A row with check "outside" names a mechanism no extractor reaches yet. The
check lists those rows, with the places extract.py says it cannot be sure
of, so that the gaps stay in view; neither fails the check.

--print-pin prints the Interlock commit Machine pins: the commit of the
guard catalogue in scripts/containment/sources.tsv, which the containment
fixture's image and the security lab also use. CI fetches Interlock there.
"""

from __future__ import annotations

import argparse
import fnmatch
import importlib.util
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve()
MACHINE_DEFAULT = HERE.parent.parent.parent
TABLE = "spec/backbar-yaml/v1/coverage.tsv"
SPEC = "spec/backbar-yaml/v1/README.md"

COLUMNS = ("id", "component", "kind", "name", "where", "live", "status", "spec",
           "outcome", "check", "audit", "note")
COMPONENTS = {"machine", "interlock"}
LIVE = {"yes", "built-in", "no"}
STATUS = {"covered", "differs", "missing", "out"}
OUTCOMES = {"undecided", "describe", "change", "leave-out"}
CHECKS = {"code", "spec-only", "outside"}
EXTRACTED_KINDS = {"marker", "manifest-line", "generated-file", "snippet", "network",
                   "setting", "setting-retired", "route", "header", "cookie"}


def load_extract():
    spec = importlib.util.spec_from_file_location("coverage_extract", HERE.parent / "extract.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def read_table(path: Path) -> tuple[list[dict[str, str]], list[str]]:
    rows, problems = [], []
    header_seen = False
    for n, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        fields = line.split("\t")
        if not header_seen:
            if tuple(fields) != COLUMNS:
                problems.append(f"{path.name}:{n}: the header must be: " + "\\t".join(COLUMNS))
                return rows, problems
            header_seen = True
            continue
        if len(fields) != len(COLUMNS):
            problems.append(f"{path.name}:{n}: {len(fields)} fields, not {len(COLUMNS)}")
            continue
        row = dict(zip(COLUMNS, fields))
        row["line"] = str(n)
        rows.append(row)
    if not header_seen:
        problems.append(f"{path.name}: no header row")
    return rows, problems


def spec_sections(path: Path) -> set[str]:
    out = set()
    for line in path.read_text().splitlines():
        m = re.match(r"^#{2,3} (A\d+(?:\.\d+)?)[. ]", line)
        if m:
            out.add(m.group(1))
    return out


def validate(rows: list[dict[str, str]], sections: set[str], require_outcomes: bool) -> list[str]:
    problems = []
    ids = {}
    keys = {}
    for r in rows:
        at = f"{TABLE}:{r['line']} ({r['id']})"
        if not re.fullmatch(r"CV-\d{3,}", r["id"]):
            problems.append(f"{at}: the id must read CV- and three or more digits")
        if r["id"] in ids:
            problems.append(f"{at}: id {r['id']} is also used on line {ids[r['id']]}")
        ids[r["id"]] = r["line"]
        for col, allowed in (("component", COMPONENTS), ("live", LIVE), ("status", STATUS),
                             ("outcome", OUTCOMES), ("check", CHECKS)):
            if r[col] not in allowed:
                problems.append(f"{at}: {col} \"{r[col]}\" is not one of {', '.join(sorted(allowed))}")
        if not re.fullmatch(r"(\d+(,\d+)*)?", r["audit"]):
            problems.append(f"{at}: audit must be item numbers separated by commas, or empty")
        if not r["name"]:
            problems.append(f"{at}: the row names nothing")
        if r["check"] in ("code", "spec-only") and r["kind"] not in EXTRACTED_KINDS:
            problems.append(f"{at}: kind \"{r['kind']}\" is not one the extractor lists, so the row's check must be outside")
        if r["check"] == "outside" and not r["where"]:
            problems.append(f"{at}: an outside row must say where the mechanism lives")
        key = (r["component"], r["kind"], r["name"])
        if key in keys:
            problems.append(f"{at}: {r['component']} {r['kind']} \"{r['name']}\" also has row {keys[key]}")
        keys[key] = r["id"]
        for s in filter(None, (x.strip() for x in r["spec"].split(","))):
            if s not in sections:
                problems.append(f"{at}: section {s} is not in {SPEC}")
        if require_outcomes and r["outcome"] == "undecided":
            problems.append(f"{at}: the outcome is still undecided")
    return problems


def compare(rows: list[dict[str, str]], found: dict[tuple[str, str, str], set[str]]) -> list[str]:
    problems = []
    code_rows = [r for r in rows if r["check"] == "code"]
    exact = {(r["component"], r["kind"], r["name"]): r for r in code_rows if "*" not in r["name"]}
    globs = [r for r in code_rows if "*" in r["name"]]
    glob_hits = {r["id"]: 0 for r in globs}
    for (c, k, n), where in sorted(found.items()):
        if (c, k, n) in exact:
            continue
        best = None
        for r in globs:
            if r["component"] == c and r["kind"] == k and fnmatch.fnmatchcase(n, r["name"]):
                if best is None or len(r["name"]) > len(best["name"]):
                    best = r
        if best is not None and "*" not in n:
            glob_hits[best["id"]] += 1
            continue
        if best is not None and n == best["name"]:
            glob_hits[best["id"]] += 1
            continue
        problems.append(f"the code has {c} {k} \"{n}\" ({sorted(where)[0]}), and the table has no row for it")
    for key, r in exact.items():
        if key not in found:
            problems.append(f"{TABLE}:{r['line']} ({r['id']}): the code has no {r['component']} {r['kind']} "
                            f"\"{r['name']}\"; remove the row, or mark it spec-only if the specification still names it")
    for r in globs:
        if glob_hits[r["id"]] == 0 and (r["component"], r["kind"], r["name"]) not in found:
            problems.append(f"{TABLE}:{r['line']} ({r['id']}): \"{r['name']}\" matches nothing in the code")
    for r in rows:
        if r["check"] == "spec-only" and (r["component"], r["kind"], r["name"]) in found:
            problems.append(f"{TABLE}:{r['line']} ({r['id']}): marked spec-only, but the code has "
                            f"{r['component']} {r['kind']} \"{r['name']}\"; set check to code")
    return problems


def pinned_interlock(machine: Path) -> str:
    """The Interlock commit Machine pins, from the containment sources, and
    the same commit wherever else Machine names one for its own tests."""
    src = (machine / "scripts/containment/sources.tsv").read_text()
    m = re.search(r"^apps/auth/auth\.caddy\thttps://raw\.githubusercontent\.com/backbar-dev/interlock/([0-9a-f]{40})/", src, re.M)
    if not m:
        raise SystemExit("check: scripts/containment/sources.tsv names no Interlock commit for apps/auth/auth.caddy")
    pin = m.group(1)
    lab = (machine / "scripts/security-lab/lab.sh").read_text()
    lm = re.search(r"^GATEWAY_COMMIT=([0-9a-f]{40})$", lab, re.M)
    if lm and lm.group(1) != pin:
        raise SystemExit(f"check: the security lab pins Interlock {lm.group(1)}, and the containment sources pin {pin}")
    return pin


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--machine", type=Path, default=MACHINE_DEFAULT)
    ap.add_argument("--interlock", type=Path)
    ap.add_argument("--table", type=Path)
    ap.add_argument("--require-outcomes", action="store_true",
                    help="fail while any row's outcome is undecided")
    ap.add_argument("--print-pin", action="store_true")
    a = ap.parse_args(argv)
    machine = a.machine.resolve()
    if a.print_pin:
        print(pinned_interlock(machine))
        return 0
    if a.interlock is None:
        ap.error("--interlock is required")
    table = a.table or machine / TABLE
    rows, problems = read_table(table)
    sections = spec_sections(machine / SPEC)
    problems += validate(rows, sections, a.require_outcomes)
    ex = load_extract()
    if not (a.interlock / "internal/config").is_dir():
        print(f"check: {a.interlock} is not an Interlock checkout", file=sys.stderr)
        return 2
    found = ex.extract(machine, a.interlock.resolve())
    problems += compare(rows, found.items)

    outside = [r for r in rows if r["check"] == "outside"]
    print(f"coverage: {len(rows)} rows, {len(found.items)} mechanisms found in the code, "
          f"{sum(r['check'] == 'spec-only' for r in rows)} spec-only rows, {len(outside)} rows no extractor reaches")
    counts = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    print("coverage: status " + ", ".join(f"{k} {counts[k]}" for k in sorted(counts)))
    undecided = sum(r["outcome"] == "undecided" for r in rows)
    if undecided:
        print(f"coverage: {undecided} rows have no outcome yet")
    for c in found.consolidate:
        print(f"coverage: not kept in one place: {c['component']} {c['surface']}: {c['why']}")
    if problems:
        for p in problems:
            print(f"FAIL: {p}", file=sys.stderr)
        print(f"coverage: {len(problems)} problems", file=sys.stderr)
        return 1
    print("coverage: the table and the code agree")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
