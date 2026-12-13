#!/usr/bin/env python3
"""Checks the comparative regression-mining register
(docs/assurance/regression-mining/CRM-NNN.yaml) against its schema
(_schema.yaml in the same folder).

Each entry must name its upstream source, its invariant, the components it
applies to with a reason, and its verification kept in three parts:
documented in source, test present, test executed against a component at a
commit. The verification level must be the highest part that holds an
item. Severity is set only once a defect is confirmed. An entry marked
fix-verified must name a verifier other than the person who fixed it.

Run: python3 scripts/assurance/regression_mining.py [DIR]
"""
import os
import re
import sys

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DIR = os.path.join(HERE, "..", "..", "docs", "assurance", "regression-mining")

STATUSES = {"candidate", "investigating", "not-applicable", "inconclusive", "no-defect-found",
            "defect-confirmed", "fix-proposed", "fix-verified"}
DEFECT = {"defect-confirmed", "fix-proposed", "fix-verified"}
SEVERITIES = {"critical", "high", "medium", "low"}
LEVELS = ["none", "documented_in_source", "test_present", "test_executed"]
COMPONENTS = {"Machine", "Interlock", "Circuit", "Gas", "Theatre", "Caddy"}
APPLICABILITY = {"applies", "partly", "not-applicable", "unknown"}
RESULTS = {"pass", "fail", "inconclusive"}
REQUIRED = ["id", "title", "status", "severity", "upstream", "invariant", "components", "control",
            "verification", "verification_level", "findings", "owner", "next"]
UPSTREAM_REQUIRED = ["project", "advisory", "affected", "fixed_in", "fixing_commits", "url", "licence", "read_on"]


def check_entry(path):
    errs = []
    name = os.path.basename(path)
    with open(path) as f:
        e = yaml.safe_load(f)
    if not isinstance(e, dict):
        return [f"{name}: not a mapping"]
    for k in REQUIRED:
        if k not in e:
            errs.append(f"{name}: missing {k}")
    if errs:
        return errs
    if e["id"] + ".yaml" != name:
        errs.append(f"{name}: id {e['id']} does not match the file name")
    if e["status"] not in STATUSES:
        errs.append(f"{name}: status {e['status']!r} is not one of {sorted(STATUSES)}")
    if e["status"] in DEFECT:
        if e["severity"] not in SEVERITIES:
            errs.append(f"{name}: a confirmed defect needs a severity from {sorted(SEVERITIES)}")
    elif e["severity"] is not None:
        errs.append(f"{name}: severity is set only once a defect is confirmed (status {e['status']})")
    if e["status"] == "not-applicable" and not all(c.get("applicability") == "not-applicable" for c in e["components"]):
        errs.append(f"{name}: not-applicable needs every component recorded as not-applicable, with its reason")
    if not e["upstream"]:
        errs.append(f"{name}: needs at least one upstream source")
    for i, u in enumerate(e["upstream"] or []):
        for k in UPSTREAM_REQUIRED:
            if k not in u:
                errs.append(f"{name}: upstream[{i}] missing {k}")
    if not str(e["invariant"]).strip():
        errs.append(f"{name}: the invariant is empty")
    for i, c in enumerate(e["components"] or []):
        if c.get("component") not in COMPONENTS:
            errs.append(f"{name}: components[{i}].component {c.get('component')!r} is not one of {sorted(COMPONENTS)}")
        if c.get("applicability") not in APPLICABILITY:
            errs.append(f"{name}: components[{i}].applicability {c.get('applicability')!r} is not one of {sorted(APPLICABILITY)}")
        if not str(c.get("reason", "")).strip():
            errs.append(f"{name}: components[{i}] needs a reason")
    if e["control"] is not None and not re.fullmatch(r"BB-[A-Z]+-\d{2}", str(e["control"])):
        errs.append(f"{name}: control {e['control']!r} is not a BB- control id")
    if e["control"] is None and not str(e.get("control_pending", "")).strip():
        errs.append(f"{name}: with no control, control_pending says which control the entry would serve")
    v = e["verification"] or {}
    for k in ("documented_in_source", "test_present", "test_executed_against"):
        if k not in v or not isinstance(v[k], list):
            errs.append(f"{name}: verification.{k} must be a list (empty if nothing)")
    if errs:
        return errs
    for i, run in enumerate(v["test_executed_against"]):
        for k in ("target", "result", "date", "how"):
            if k not in run:
                errs.append(f"{name}: test_executed_against[{i}] missing {k}")
        if run.get("result") not in RESULTS:
            errs.append(f"{name}: test_executed_against[{i}].result must be one of {sorted(RESULTS)}")
        if not re.search(r"\S@\S", str(run.get("target", ""))):
            errs.append(f"{name}: test_executed_against[{i}].target must name component@commit")
    level = "none"
    for k, lv in (("documented_in_source", "documented_in_source"), ("test_present", "test_present"),
                  ("test_executed_against", "test_executed")):
        if v[k]:
            level = lv
    if e["verification_level"] != level:
        errs.append(f"{name}: verification_level is {e['verification_level']!r} but the evidence supports {level!r}")
    if e["status"] in {"no-defect-found", "inconclusive"} and not v["test_executed_against"]:
        errs.append(f"{name}: {e['status']} needs a test executed against the component")
    if e["status"] == "fix-verified":
        fx = e.get("fix") or {}
        if not fx.get("fixed_by") or not fx.get("verified_by"):
            errs.append(f"{name}: fix-verified needs fix.fixed_by and fix.verified_by")
        elif fx["fixed_by"] == fx["verified_by"]:
            errs.append(f"{name}: the fix must be verified by someone other than its author")
    for i, fd in enumerate(e["findings"] or []):
        for k in ("id", "severity", "summary", "routed_to", "state"):
            if k not in fd:
                errs.append(f"{name}: findings[{i}] missing {k}")
    return errs


HB_OUTCOMES = {"pass", "fail", "error", "not_checked", "not_applicable", "accepted_exception", "pending"}


def check_handbook_map(d, crm_ids):
    """The handbook's cases, HB-001 to HB-032, each once, each mapped only
    to entries that exist, with an outcome from the handbook's semantics and
    a date for every case that ran."""
    path = os.path.join(d, "handbook-map.yaml")
    if not os.path.exists(path):
        return []
    errs = []
    with open(path) as f:
        cases = (yaml.safe_load(f) or {}).get("cases") or []
    seen = set()
    for c in cases:
        hb = c.get("hb", "")
        if not re.fullmatch(r"HB-\d{3}", hb) or hb in seen:
            errs.append(f"handbook-map.yaml: {hb!r} is not a new HB-NNN id")
        seen.add(hb)
        for x in c.get("crm") or []:
            if x not in crm_ids:
                errs.append(f"handbook-map.yaml: {hb} maps to {x}, which the register does not hold")
        if c.get("outcome") not in HB_OUTCOMES:
            errs.append(f"handbook-map.yaml: {hb} outcome {c.get('outcome')!r} is not one of {sorted(HB_OUTCOMES)}")
        if c.get("outcome") in {"pass", "fail", "error", "pending"} and not c.get("observed"):
            errs.append(f"handbook-map.yaml: {hb} ran, so it needs the date it was observed")
        if c.get("wave") not in {"A", "B", "C", "D"}:
            errs.append(f"handbook-map.yaml: {hb} needs a wave, A to D")
    want = {f"HB-{i:03d}" for i in range(1, 33)}
    if seen != want:
        errs.append(f"handbook-map.yaml: missing {sorted(want - seen)}")
    return errs


def main(argv):
    d = argv[1] if len(argv) > 1 else DEFAULT_DIR
    files = sorted(f for f in os.listdir(d) if re.fullmatch(r"CRM-\d{3}\.yaml", f))
    stray = sorted(f for f in os.listdir(d) if f.endswith(".yaml") and f not in ("_schema.yaml", "handbook-map.yaml") and f not in files)
    errs = [f"{f}: not named CRM-NNN.yaml" for f in stray]
    for f in files:
        errs += check_entry(os.path.join(d, f))
    errs += check_handbook_map(d, {f[:-5] for f in files})
    for e in errs:
        print("regression-mining:", e, file=sys.stderr)
    if errs:
        return 1
    print(f"regression-mining: {len(files)} entries are well formed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
