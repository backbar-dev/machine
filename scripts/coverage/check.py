#!/usr/bin/env python3
"""Compare the coverage table with the code, in both directions, and fail
closed.

    python3 scripts/coverage/check.py --interlock PATH [--machine PATH]
                                      [--table PATH] [--require-outcomes]
    python3 scripts/coverage/check.py --print-pin

The table is spec/backbar-yaml/v1/coverage.tsv. The check fails when:
  - a mechanism extract.py finds in the code has no row;
  - a row with check "code" names something extract.py cannot find;
  - a route row whose name ends in "* [N]" does not stand for exactly N
    routes under its prefix that have no row of their own; no other kind of
    row stands for more than one thing (a * elsewhere is part of the name);
  - extract.py reports a use of a mechanism outside its home
    (scripts/coverage/homes.tsv), a line the tripwire caught, or a scaffold-
    name outside the marker registry; none of these can be excused;
  - extract.py reports a name it could not resolve inside a home, and no row
    with check "dynamic" names that file and function (path#function); a
    dynamic row that names nothing extract.py reports fails too;
  - a row with check "spec-only" names something the code does have;
  - a row with check "outside" names a place that does not exist, or a row
    with check "external" does not name a repository and a path in it;
  - a row cites a section that README.md does not have;
  - the table itself is malformed: a missing column, an unknown value, or an
    id used twice;
  - a row whose outcome is secure, owner or out has no note;
  - with --require-outcomes, a row's outcome is still "undecided".

The surfaces that are not kept in one place are listed as a report; each
thing in them that the extractor cannot resolve is one of the failures above.

--print-pin checks the new server seed, the containment fixture and the
security lab against pins/interlock.json and prints the commit CI fetches.
With --interlock, it also verifies the fetched guard catalogue and contract.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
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
OUTCOMES = {"undecided", "describe", "secure", "owner", "out", "done"}
# An outcome that changes the live mechanism, waits on the owner or leaves it
# out must say what, why or what is recommended in the note.
OUTCOMES_NEEDING_NOTE = {"secure", "owner", "out"}
CHECKS = {"code", "spec-only", "outside", "external", "dynamic"}
ROUTE_GLOB = re.compile(r"^(\*|[A-Z]+) (/[^*\[\] ]*)\* \[(\d+)\]$")
WHERE_FUNC = re.compile(r"^[A-Za-z0-9_./-]+#[A-Za-z0-9_.-]+$")
EXTERNAL = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+:[^\s:]+$")
EXTRACTED_KINDS = {"marker", "manifest-line", "generated-file", "snippet", "network", "mail-header",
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


def validate(rows: list[dict[str, str]], sections: set[str], require_outcomes: bool,
             roots: dict[str, Path] | None = None) -> list[str]:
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
            problems.append(f"{at}: kind \"{r['kind']}\" is not one the extractor lists, so the row's check must be outside or external")
        # Only a route row may stand for several things. A * in any other row
        # is part of the name, as in the catalogue's request_header -*_*,
        # and is matched exactly.
        if r["kind"] == "route" and "*" in r["name"] and r["check"] in ("code", "spec-only"):
            gm = ROUTE_GLOB.match(r["name"])
            if gm and int(gm.group(3)) < 1:
                problems.append(f"{at}: a route wildcard must stand for one route or more")
            if not gm:
                problems.append(f"{at}: a route wildcard must read \"METHOD /prefix* [N]\" (or \"* /prefix* [N]\"), "
                                f"with a prefix and the number of routes it stands for")
        if r["check"] == "dynamic" and not WHERE_FUNC.match(r["where"]):
            problems.append(f"{at}: a dynamic row must name the file and the function, as path#function "
                            f"(Type.Method for a method, - at package level)")
        if r["check"] == "external" and not EXTERNAL.match(r["where"]):
            problems.append(f"{at}: an external row must name a repository and a path in it, as owner/repo:path")
        if r["check"] == "outside":
            if not r["where"]:
                problems.append(f"{at}: an outside row must say where the mechanism lives")
            elif roots is not None:
                root = roots.get(r["component"])
                for w in (x.strip() for x in r["where"].split(",")):
                    if root is not None and not (root / w).exists():
                        problems.append(f"{at}: {w} does not exist in {r['component']}; correct it, or mark the "
                                        f"row external with owner/repo:path")
        key = (r["component"], r["kind"], r["name"]) if r["check"] != "dynamic" else \
            (r["component"], "dynamic", r["where"] + " " + r["name"])
        if key in keys:
            problems.append(f"{at}: {key[0]} {key[1]} \"{key[2]}\" also has row {keys[key]}")
        keys[key] = r["id"]
        for sec in filter(None, (x.strip() for x in r["spec"].split(","))):
            if sec not in sections:
                problems.append(f"{at}: section {sec} is not in {SPEC}")
        if r["outcome"] in OUTCOMES_NEEDING_NOTE and not r["note"].strip():
            problems.append(f"{at}: outcome {r['outcome']} needs a note: the replacement, the recommendation or the reason")
        if require_outcomes and r["outcome"] == "undecided":
            problems.append(f"{at}: the outcome is still undecided")
    return problems


def compare(rows: list[dict[str, str]], found: dict[tuple[str, str, str], set[str]],
            unresolved: list[dict[str, str]] | None = None) -> list[str]:
    problems = []
    code_rows = [r for r in rows if r["check"] == "code"]
    exact = {(r["component"], r["kind"], r["name"]): r for r in code_rows
             if not (r["kind"] == "route" and ROUTE_GLOB.match(r["name"]))}
    globs = []
    for r in code_rows:
        m = ROUTE_GLOB.match(r["name"]) if r["kind"] == "route" else None
        if m:
            globs.append((r, m.group(1), m.group(2), int(m.group(3))))
    glob_hits: dict[str, list[str]] = {r["id"]: [] for r, *_ in globs}
    for (c, k, n), where in sorted(found.items()):
        if (c, k, n) in exact:
            continue
        best = None
        if k == "route" and " " in n:
            method, path = n.split(" ", 1)
            for g in globs:
                r, gm, prefix, _ = g
                if r["component"] == c and (gm == "*" or gm == method) and path.startswith(prefix):
                    if best is None or len(prefix) > len(best[2]):
                        best = g
        if best is not None:
            glob_hits[best[0]["id"]].append(n)
            continue
        problems.append(f"the code has {c} {k} \"{n}\" ({sorted(where)[0]}), and the table has no row for it")
    for key, r in exact.items():
        if key not in found:
            problems.append(f"{TABLE}:{r['line']} ({r['id']}): the code has no {r['component']} {r['kind']} "
                            f"\"{r['name']}\"; remove the row, or mark it spec-only if the specification still names it")
    for r, _, prefix, count in globs:
        got = glob_hits[r["id"]]
        if len(got) != count:
            problems.append(f"{TABLE}:{r['line']} ({r['id']}): \"{r['name']}\" stands for {count} routes, and "
                            f"{len(got)} routes under {prefix} have no row of their own; give a new route its own "
                            f"row, or correct the count")
    for r in rows:
        if r["check"] == "spec-only" and (r["component"], r["kind"], r["name"]) in found:
            problems.append(f"{TABLE}:{r['line']} ({r['id']}): marked spec-only, but the code has "
                            f"{r['component']} {r['kind']} \"{r['name']}\"; set check to code")
    dynamic: dict[tuple[str, str], list[dict[str, str]]] = {}
    for r in rows:
        if r["check"] == "dynamic":
            dynamic.setdefault((r["component"], r["where"]), []).append(r)
    used = set()
    for p in unresolved or []:
        key = (p["component"], p["where"])
        if any(r["kind"] == p["kind"] for r in dynamic.get(key, ())):
            used.add(key)
            continue
        fix = ("resolve it, or add a dynamic row that names this file and function"
               if "#" in p["where"] else "resolve it; no dynamic row can excuse it")
        problems.append(f"{p['component']} {p['where']}: {p['what']} ({p['kind']}); {fix}")
    for key, rs in dynamic.items():
        if key not in used:
            for r in rs:
                problems.append(f"{TABLE}:{r['line']} ({r['id']}): the dynamic row names {r['where']}, where the "
                                f"extractor reports nothing; remove the row or correct it")
    return problems


def pinned_interlock(machine: Path, interlock: Path | None = None) -> str:
    """One reviewed source, image and guard contract for new servers and tests."""
    data = json.loads((machine / "pins/interlock.json").read_text())
    pin, digest, version = data["commit"], data["image_digest"], data["guard_contract"]
    if not (re.fullmatch("[0-9a-f]{40}", pin) and re.fullmatch("sha256:[0-9a-f]{64}", digest)
            and type(version) is int and version > 0):
        raise SystemExit("check: invalid pins/interlock.json")

    def line(path, prefix):
        matches = [s.strip() for s in (machine / path).read_text().splitlines() if s.strip().startswith(prefix)]
        if len(matches) != 1:
            raise SystemExit(f"check: expected one {prefix} in {path}")
        return matches[0]

    seed = "server-files/.scaffold-server.yml"
    if (line(seed, "gateway_repo:") != "gateway_repo: backbar-dev/interlock"
            or line(seed, "gateway_ref:") != f"gateway_ref: {pin}"):
        raise SystemExit(f"check: {seed} must select Interlock at {pin}")
    fixture = "scripts/containment/fixture/apps/auth/docker-compose.yml"
    if line(fixture, "image:") != f"image: ghcr.io/backbar-dev/interlock:sha-{pin}@{digest}":
        raise SystemExit(f"check: {fixture} must use the pinned Interlock image")
    module = "scripts/security-lab/labctl/go.mod"
    if not line(module, "require github.com/backbar-dev/interlock ").endswith("-" + pin[:12]):
        raise SystemExit(f"check: {module} must use Interlock at {pin}")
    sources = "scripts/containment/sources.tsv"
    row = line(sources, "apps/auth/auth.caddy\t").split("\t")
    url = f"https://raw.githubusercontent.com/backbar-dev/interlock/{pin}/deploy/auth.caddy"
    if len(row) != 3 or row[1] != url or not re.fullmatch("[0-9a-f]{64}", row[2]):
        raise SystemExit(f"check: {sources} must use the catalogue at {pin}")
    if interlock is not None:
        catalogue = (interlock / "deploy/auth.caddy").read_bytes()
        if not catalogue.startswith(f"# guard-contract: {version}\n".encode()):
            raise SystemExit(f"check: expected guard contract {version} in the pinned Interlock catalogue")
        if hashlib.sha256(catalogue).hexdigest() != row[2]:
            raise SystemExit(f"check: wrong catalogue digest in {sources}")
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
        print(pinned_interlock(machine, a.interlock))
        return 0
    if a.interlock is None:
        ap.error("--interlock is required")
    table = a.table or machine / TABLE
    rows, problems = read_table(table)
    sections = spec_sections(machine / SPEC)
    problems += validate(rows, sections, a.require_outcomes,
                         {"machine": machine, "interlock": a.interlock.resolve()})
    ex = load_extract()
    if not (a.interlock / "internal/config").is_dir():
        print(f"check: {a.interlock} is not an Interlock checkout", file=sys.stderr)
        return 2
    found = ex.extract(machine, a.interlock.resolve())
    problems += compare(rows, found.items, found.problems)

    by_check = {}
    for r in rows:
        by_check[r["check"]] = by_check.get(r["check"], 0) + 1
    print(f"coverage: {len(rows)} rows, {len(found.items)} mechanisms found in the code; rows by check: "
          + ", ".join(f"{k} {by_check[k]}" for k in sorted(by_check)))
    counts = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    print("coverage: status " + ", ".join(f"{k} {counts[k]}" for k in sorted(counts)))
    undecided = sum(r["outcome"] == "undecided" for r in rows)
    if undecided:
        print(f"coverage: {undecided} rows have no outcome yet")
    outcomes = {}
    for r in rows:
        outcomes[r["outcome"]] = outcomes.get(r["outcome"], 0) + 1
    print("coverage: outcome " + ", ".join(f"{k} {outcomes[k]}" for k in sorted(outcomes)))
    owner = outcomes.get("owner", 0)
    if owner:
        print(f"coverage: {owner} rows wait on the owner's decision")
    for c in found.consolidate:
        print(f"coverage: report, not kept in one place: {c['component']} {c['surface']}: {c['why']}")
    if problems:
        for p in problems:
            print(f"FAIL: {p}", file=sys.stderr)
        print(f"coverage: {len(problems)} problems", file=sys.stderr)
        return 1
    print("coverage: the table and the code agree")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
