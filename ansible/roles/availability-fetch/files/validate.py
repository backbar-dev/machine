#!/usr/bin/env python3
"""Validate backbar.evidence/1 records, and judge how each one is shown.

Standard library only, so the scaffold, the build journal and drill scripts
can all run it. record-1.schema.json describes the shape; this file enforces
the shape and the rules a schema cannot express (README.md lists them).

  validate.py FILE...                    check records
  validate.py --previous OLD.json NEW.json   also refuse a lost failure
  validate.py --show FILE...             print how a renderer must show each

A FILE holds one record, a list of records, an object with "records", or a
build record (backbar.build/1) whose "evidence" list holds records.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys

SCHEMA = "backbar.evidence/1"
OUTCOMES = ("pass", "fail", "unknown", "not_checked")
SOURCE_KINDS = ("ci", "host", "drill", "local-run", "build-journal", "review", "external")
SCOPE_KINDS = ("app", "site", "host", "server", "gateway", "platform", "build")
ENVIRONMENTS = ("production", "demo", "drill", "ci", "local")
TRAFFIC = ("organic", "synthetic", "none")
COUNT_KEYS = ("pass", "fail", "error", "not_checked", "not_applicable", "accepted_exception")
TOP_KEYS = {
    "schema", "id", "subject", "source", "observed_at", "scope", "release", "outcome",
    "reason", "expected", "method", "counts", "freshness", "evidence", "excerpt",
    "reconstructed", "supersedes", "corrections", "topic", "category", "measures",
}
# Where a record belongs in Observatory. A security claim names one of the
# owner's eight categories; a drill is always a recovery claim.
TOPICS = ("security", "drill", "benchmark", "availability", "rejected-build", "build", "other")
CATEGORIES = ("host-hardening", "container-isolation", "authentication", "app-authorisation",
              "supply-chain", "cryptographic-readiness", "secrets", "recovery")
MEASURE_STATUS = ("measured", "not measured")
MAX_MEASURES = 20
REQUIRED = ("schema", "id", "subject", "source", "observed_at", "scope", "release",
            "outcome", "method", "freshness", "evidence")
URL_PREFIXES = ("https://", "evidence/", "sessions/", "rejected-builds/")
CLOCK_SKEW = dt.timedelta(minutes=5)

# Generic leak patterns. Names of real people and organisations are not kept
# here, because this file is published; they come from a deny list outside
# the repository (BACKBAR_DENYLIST, default ~/.config/backbar/denylist.txt).
LEAKS = [
    # example.invalid and its subdomains (such as club.example.invalid) are
    # reserved and allowed; the domain must end there, so
    # example.invalid.evil.com and notexample.invalid are still refused.
    ("an email address that is not example.invalid",
     re.compile(r"[A-Za-z0-9._%+-]+@(?!(?:[A-Za-z0-9-]+\.)*example\.invalid(?![A-Za-z0-9-]|\.[A-Za-z0-9]))"
                r"[A-Za-z0-9.-]+\.[A-Za-z]{2,}", re.I)),
    ("an IPv4 address", re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")),
    ("a home directory path", re.compile(r"(?:/Users/|/home/|/private/tmp/|C:\\\\Users)")),
    ("something shaped like a credential",
     re.compile(r"(?:AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY|xox[abp]-[A-Za-z0-9-]{10,}|sk-[A-Za-z0-9]{20,})")),
]


def load_denylist() -> list[str]:
    path = os.environ.get("BACKBAR_DENYLIST", os.path.expanduser("~/.config/backbar/denylist.txt"))
    try:
        with open(path, encoding="utf-8") as f:
            return [ln.strip() for ln in f if ln.strip() and not ln.startswith("#")]
    except OSError:
        return []


def parse_time(s: str) -> dt.datetime:
    if not isinstance(s, str) or not s.endswith("Z"):
        raise ValueError("must be RFC 3339 in UTC, ending in Z")
    return dt.datetime.fromisoformat(s[:-1] + "+00:00")


def _strings(v, path=""):
    if isinstance(v, str):
        yield path, v
    elif isinstance(v, dict):
        for k, x in v.items():
            yield from _strings(x, f"{path}.{k}" if path else k)
    elif isinstance(v, list):
        for i, x in enumerate(v):
            yield from _strings(x, f"{path}[{i}]")


def leak_problems(obj, denylist: list[str]) -> list[str]:
    out = []
    for path, s in _strings(obj):
        for what, rx in LEAKS:
            if rx.search(s):
                out.append(f"{path}: holds {what}")
        low = s.lower()
        for name in denylist:
            if re.search(r"(?<![a-z0-9])" + re.escape(name.lower()) + r"(?![a-z0-9])", low):
                out.append(f"{path}: names an entry on the deny list")
    return out


def check(rec, now: dt.datetime | None = None, denylist: list[str] | None = None) -> list[str]:
    """Return every problem with one record; an empty list means valid."""
    now = now or dt.datetime.now(dt.timezone.utc)
    p: list[str] = []
    if not isinstance(rec, dict):
        return ["a record must be an object"]
    if rec.get("schema") == COST_SCHEMA:
        return check_cost(rec, now, denylist)
    for k in REQUIRED:
        if k not in rec:
            p.append(f"missing {k}")
    for k in rec:
        if k not in TOP_KEYS:
            p.append(f"unknown field {k}")
    if p:
        return p
    if rec["schema"] != SCHEMA:
        p.append(f"schema must be {SCHEMA}")
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,119}", str(rec["id"])):
        p.append("id must be 3 to 120 lower-case letters, digits, dots, hyphens or underscores")
    if rec["id"] == "index":
        p.append("id index is reserved for the collection's index")
    if not isinstance(rec["subject"], str) or len(rec["subject"]) < 3:
        p.append("subject must be a sentence")

    src = rec["source"]
    if not isinstance(src, dict) or src.get("kind") not in SOURCE_KINDS or not src.get("name"):
        p.append(f"source needs a kind ({', '.join(SOURCE_KINDS)}) and a name")
    sc = rec["scope"]
    if not isinstance(sc, dict) or sc.get("kind") not in SCOPE_KINDS or not sc.get("name") \
            or sc.get("environment") not in ENVIRONMENTS:
        p.append("scope needs a kind, a name and an environment")
    elif "traffic" in sc and sc["traffic"] not in TRAFFIC:
        p.append(f"scope.traffic must be one of {', '.join(TRAFFIC)}")
    rel = rec["release"]
    if not isinstance(rel, dict) or not rel.get("component") or "version" not in rel or "commit" not in rel:
        p.append("release needs a component, a version and a commit (null when unknown)")
    else:
        c = rel.get("commit")
        if c is not None and not re.fullmatch(r"[0-9a-f]{7,40}", c):
            p.append("release.commit must be a hex commit or null")
        d = rel.get("image_digest")
        if d is not None and not re.fullmatch(r"sha256:[0-9a-f]{64}", d):
            p.append("release.image_digest must be sha256:<64 hex> or null")

    outcome = rec["outcome"]
    if outcome not in OUTCOMES:
        p.append(f"outcome must be one of {', '.join(OUTCOMES)}")
    has_result = outcome in ("pass", "fail")
    if not has_result and not (isinstance(rec.get("reason"), str) and len(rec["reason"]) >= 10):
        p.append("an unknown or not_checked outcome needs a reason saying why there is no result")
    if not has_result and "counts" in rec:
        p.append("counts belong only to a pass or a fail; a missing result is never a count of zero")
    if "expected" in rec and rec["expected"] not in ("pass", "fail"):
        p.append("expected must be pass or fail")

    obs = rec["observed_at"]
    if obs is None:
        if outcome != "not_checked":
            p.append("observed_at may be null only when the outcome is not_checked")
    else:
        try:
            t = parse_time(obs)
            if t > now + CLOCK_SKEW:
                p.append("observed_at is in the future")
        except ValueError as e:
            p.append(f"observed_at {e}")

    if "counts" in rec:
        cn = rec["counts"]
        if not isinstance(cn, dict) or set(cn) != set(COUNT_KEYS) or not all(
                isinstance(cn[k], int) and cn[k] >= 0 for k in COUNT_KEYS):
            p.append("counts needs all six categories as whole numbers")
        else:
            bad = cn["fail"] + cn["error"]
            if outcome == "pass" and bad:
                p.append("a pass cannot carry failed or errored results")
            if outcome == "fail" and not bad:
                p.append("a fail must carry at least one failed or errored result in its counts")

    fr = rec["freshness"]
    if not isinstance(fr, dict) or not (
            (set(fr) == {"limit_seconds"} and isinstance(fr["limit_seconds"], int) and fr["limit_seconds"] >= 60)
            or fr == {"historical": True}):
        p.append("freshness is either {limit_seconds: N >= 60} or {historical: true}")

    ev = rec["evidence"]
    if not isinstance(ev, list) or not ev:
        p.append("evidence needs at least one link or a stated reason it is withheld")
    else:
        for i, e in enumerate(ev):
            if not isinstance(e, dict) or not e.get("label"):
                p.append(f"evidence[{i}] needs a label")
                continue
            if bool(e.get("url")) == bool(e.get("withheld")):
                p.append(f"evidence[{i}] needs exactly one of url or withheld")
            if e.get("url") and not str(e["url"]).startswith(URL_PREFIXES):
                p.append(f"evidence[{i}].url must be https or a path inside this collection")
            if e.get("withheld") and len(e["withheld"]) < 3:
                p.append(f"evidence[{i}].withheld must say why")
            for k in e:
                if k not in ("label", "url", "withheld", "sha256"):
                    p.append(f"evidence[{i}] has unknown field {k}")

    if "reconstructed" in rec:
        r = rec["reconstructed"]
        if not isinstance(r, dict) or not isinstance(r.get("from"), list) or not r["from"]:
            p.append("reconstructed needs from: the records it was rebuilt from")
    for i, c in enumerate(rec.get("corrections", [])):
        if not isinstance(c, dict) or not all(k in c for k in ("at", "field", "was", "now", "because")):
            p.append(f"corrections[{i}] needs at, field, was, now and because")

    if "topic" in rec and rec["topic"] not in TOPICS:
        p.append(f"topic must be one of {', '.join(TOPICS)}")
    if "category" in rec and rec["category"] not in CATEGORIES:
        p.append(f"category must be one of {', '.join(CATEGORIES)}")
    if rec.get("topic") == "security" and "category" not in rec:
        p.append("a security claim needs one of the eight categories")
    if rec.get("topic") == "drill" and rec.get("category", "recovery") != "recovery":
        p.append("a drill is a recovery claim; its category, when given, is recovery")
    if "measures" in rec:
        p.extend(measure_problems(rec["measures"]))

    p.extend(leak_problems(rec, denylist if denylist is not None else load_denylist()))
    return p


COST_SCHEMA = "backbar.cost/1"
COST_LINES = ("vps", "backup-storage", "email", "domain", "monitoring", "drill-infrastructure", "ci", "backbar")
LEDGERS = ("ordinary", "demonstration")
COST_BASES = ("invoice", "billing", "list-price", "usage", "amortised", "no cost", "not recorded")
# The source kinds each basis may have on a recorded line, so that no figure
# can claim to be an invoice, a bill or a price unless its source is one.
BASIS_SOURCES = {
    "invoice": ("invoice",),
    "billing": ("provider-billing", "ledger"),
    "list-price": ("price-list",),
    "usage": ("usage", "provider-billing"),
    "amortised": ("invoice", "registrar"),
    "no cost": ("licence",),
}
COST_SOURCE_KINDS = ("invoice", "provider-billing", "price-list", "usage", "registrar", "licence", "ledger", "none")
COST_KEYS = {
    "schema", "id", "period", "line", "ledger", "subject", "status", "amount", "currency",
    "basis", "reason", "observed_at", "source", "method", "evidence", "freshness",
    "supersedes", "corrections",
}
COST_REQUIRED = ("schema", "id", "period", "line", "ledger", "subject", "status", "amount",
                 "currency", "basis", "observed_at", "source", "method", "evidence", "freshness")


def check_cost(rec, now: dt.datetime, denylist: list[str] | None) -> list[str]:
    """backbar.cost/1: one line of one month's costs, from an invoice.

    A line nobody has entered is "not recorded": its amount and currency are
    null and it says why, so no page can total it as nothing. A recorded
    amount carries the invoice (or a stated reason the link is withheld). A
    zero is a recorded figure like any other, and only the free software
    line has the basis "no cost".
    """
    p: list[str] = []
    for k in COST_REQUIRED:
        if k not in rec:
            p.append(f"missing {k}")
    for k in rec:
        if k not in COST_KEYS:
            p.append(f"unknown field {k}")
    if p:
        return p
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,119}", str(rec["id"])) or rec["id"] == "index":
        p.append("id must be 3 to 120 lower-case letters, digits, dots, hyphens or underscores, and not index")
    if not isinstance(rec["period"], str) or not re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", rec["period"]):
        p.append("period must be a month, YYYY-MM")
    if rec["line"] not in COST_LINES:
        p.append(f"line must be one of {', '.join(COST_LINES)}")
    if rec["ledger"] not in LEDGERS:
        p.append(f"ledger must be one of {', '.join(LEDGERS)}")
    if not isinstance(rec["subject"], str) or len(rec["subject"]) < 3:
        p.append("subject must be a sentence")
    if rec["basis"] not in COST_BASES:
        p.append(f"basis must be one of {', '.join(COST_BASES)}")
    src = rec["source"]
    if not isinstance(src, dict) or src.get("kind") not in COST_SOURCE_KINDS or not src.get("name"):
        p.append(f"source needs a kind ({', '.join(COST_SOURCE_KINDS)}) and a name")
    amount, cur, status = rec["amount"], rec["currency"], rec["status"]
    if status == "not recorded":
        if amount is not None or cur is not None:
            p.append("a line not recorded has a null amount and currency; a missing cost is never zero")
        if rec["basis"] != "not recorded":
            p.append("a line not recorded has the basis not recorded")
        if not (isinstance(rec.get("reason"), str) and len(rec["reason"]) >= 10):
            p.append("a line not recorded needs a reason")
    elif status == "recorded":
        if isinstance(amount, bool) or not isinstance(amount, (int, float)) or amount < 0:
            p.append("a recorded line needs an amount of zero or more")
        if not isinstance(cur, str) or not re.fullmatch(r"[A-Z]{3}", cur):
            p.append("a recorded line needs a three-letter currency code")
        if rec["basis"] == "not recorded":
            p.append("a recorded line needs its basis: invoice, usage, amortised or no cost")
        # A published price is not a charge: it must cite the page it was
        # read from, so the record never reads as an invoice.
        if rec["basis"] == "list-price" and not any(
                isinstance(e, dict) and str(e.get("url", "")).startswith("https://") for e in rec["evidence"]):
            p.append("a list price cites the https page it was read from")
        allowed = BASIS_SOURCES.get(rec["basis"], ())
        if isinstance(src, dict) and src.get("kind") not in allowed:
            p.append(f"a recorded line with the basis {rec['basis']} has the source kind {' or '.join(allowed)}")
        if rec["basis"] == "no cost" and (amount != 0 or rec["line"] != "backbar"):
            p.append("only the free software line (backbar) has the basis no cost, and its amount is 0")
        if rec["observed_at"] is None:
            p.append("a recorded line needs observed_at: when the figure was taken from its source")
    else:
        p.append("status must be recorded or not recorded")
    if rec["observed_at"] is not None:
        try:
            if parse_time(rec["observed_at"]) > now + CLOCK_SKEW:
                p.append("observed_at is in the future")
        except ValueError as e:
            p.append(f"observed_at {e}")
    ev = rec["evidence"]
    if not isinstance(ev, list) or not ev:
        p.append("evidence needs at least one link or a stated reason it is withheld")
    else:
        for i, e in enumerate(ev):
            if not isinstance(e, dict) or not e.get("label") or bool(e.get("url")) == bool(e.get("withheld")):
                p.append(f"evidence[{i}] needs a label and exactly one of url or withheld")
            elif e.get("url") and not str(e["url"]).startswith(URL_PREFIXES):
                p.append(f"evidence[{i}].url must be https or a path inside this collection")
    fr = rec["freshness"]
    if not isinstance(fr, dict) or not (
            (set(fr) == {"limit_seconds"} and isinstance(fr["limit_seconds"], int) and fr["limit_seconds"] >= 60)
            or fr == {"historical": True}):
        p.append("freshness is either {limit_seconds: N >= 60} or {historical: true}")
    p.extend(leak_problems(rec, denylist if denylist is not None else load_denylist()))
    return p


def measure_problems(ms) -> list[str]:
    """A measure is a named number with its unit, or a stated gap: a null
    value is never read as zero, and a number is never shown without a
    status of measured."""
    p = []
    if not isinstance(ms, list) or len(ms) > MAX_MEASURES:
        return [f"measures must be a list of at most {MAX_MEASURES}"]
    names = set()
    for i, m in enumerate(ms):
        if not isinstance(m, dict):
            p.append(f"measures[{i}] must be an object")
            continue
        for k in m:
            if k not in ("name", "label", "unit", "value", "status", "reason"):
                p.append(f"measures[{i}] has unknown field {k}")
        name = m.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", name):
            p.append(f"measures[{i}].name must be a lower-case identifier")
        elif name in names:
            p.append(f"measures[{i}].name {name} is used twice")
        names.add(name)
        if not isinstance(m.get("label"), str) or len(m["label"]) < 2:
            p.append(f"measures[{i}] needs a label")
        if not isinstance(m.get("unit"), str):
            p.append(f"measures[{i}] needs a unit (an empty string for a count)")
        st, v = m.get("status"), m.get("value", "absent")
        if st not in MEASURE_STATUS:
            p.append(f"measures[{i}].status must be one of {', '.join(MEASURE_STATUS)}")
        elif st == "measured":
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                p.append(f"measures[{i}] is measured but has no number")
        else:
            if v is not None:
                p.append(f"measures[{i}] is not measured, so its value must be null, never a stand-in")
            if not (isinstance(m.get("reason"), str) and len(m["reason"]) >= 10):
                p.append(f"measures[{i}] is not measured and needs a reason")
    return p


def display(rec, now: dt.datetime | None = None) -> dict:
    """How a renderer must show a valid record. Renderers do not decide this.

    state is one of: pass, fail, stale, unknown, not checked, refused as
    intended, not refused. A stale pass is shown as stale, never as a pass;
    a fail stays a fail however old; a missing count is "not counted".
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    if rec.get("schema") == COST_SCHEMA:
        return {"id": rec["id"], "state": rec["status"], "good": None,
                "amount": rec["amount"] if rec["status"] == "recorded" else "not recorded",
                "currency": rec["currency"], "ledger": rec["ledger"], "period": rec["period"]}
    outcome = rec["outcome"]
    historical = rec["freshness"].get("historical", False)
    age = None
    stale = False
    if rec["observed_at"]:
        age = int((now - parse_time(rec["observed_at"])).total_seconds())
        if not historical:
            stale = age > rec["freshness"]["limit_seconds"]
    if "expected" in rec and outcome in ("pass", "fail"):
        state = "refused as intended" if outcome == rec["expected"] else "not refused"
        good = outcome == rec["expected"]
    elif outcome == "pass":
        state, good = ("stale", None) if stale else ("pass", True)
    elif outcome == "fail":
        state, good = "fail", False
    elif outcome == "unknown":
        state, good = "unknown", None
    else:
        state, good = "not checked", None
    return {
        "id": rec["id"],
        "state": state,
        # good is True only for a current pass or a defect refused as intended;
        # a renderer may colour only these as success.
        "good": good,
        "stale": stale,
        "historical": historical,
        "age_seconds": age,
        "counts": rec.get("counts", "not counted"),
        "reconstructed": "reconstructed" in rec,
        "corrected": bool(rec.get("corrections")),
    }


def records_in(obj) -> list:
    if isinstance(obj, list):
        return obj
    if isinstance(obj, dict) and obj.get("schema") in (SCHEMA, COST_SCHEMA):
        return [obj]
    if isinstance(obj, dict) and isinstance(obj.get("records"), list):
        return obj["records"]
    if isinstance(obj, dict) and isinstance(obj.get("evidence"), list):
        return obj["evidence"]
    raise ValueError("no evidence records found")


def collection_problems(records: list, previous: list | None = None) -> list[str]:
    """Rules across records: unique ids, supersedes resolves, and no failure lost."""
    p = []
    ids = [r.get("id") for r in records if isinstance(r, dict)]
    seen = set()
    for i in ids:
        if i in seen:
            p.append(f"id {i} is used twice")
        seen.add(i)
    for r in records:
        s = r.get("supersedes") if isinstance(r, dict) else None
        if s and s not in seen:
            p.append(f"{r.get('id')} supersedes {s}, which is not in the collection; keep the old record")
    # A cost line appears once per month and ledger; a correction supersedes.
    superseded = {r.get("supersedes") for r in records if isinstance(r, dict) and r.get("supersedes")}
    lines = {}
    for r in records:
        if isinstance(r, dict) and r.get("schema") == COST_SCHEMA and r.get("id") not in superseded:
            key = (r.get("period"), r.get("ledger"), r.get("line"))
            if key in lines:
                p.append(f"{r.get('id')} repeats the {key[2]} line of {key[0]} in the {key[1]} ledger, "
                         f"which {lines[key]} already holds; supersede it instead")
            lines.setdefault(key, r.get("id"))
    if previous:
        now_by_id = {r.get("id"): r for r in records if isinstance(r, dict)}
        for old in previous:
            oid = old.get("id")
            if oid not in now_by_id:
                if old.get("outcome") == "fail":
                    p.append(f"the failure {oid} was removed; failures are kept, and superseded instead")
                else:
                    p.append(f"{oid} was removed; records are kept, and superseded instead")
                continue
            new = now_by_id[oid]
            fixed = {c.get("field") for c in new.get("corrections", []) if isinstance(c, dict)}
            if new.get("outcome") != old.get("outcome") and "outcome" not in fixed:
                p.append(f"{oid} changed its outcome without a correction entry")
            if old.get("schema") == COST_SCHEMA and old.get("status") == "recorded" and (
                    new.get("amount") != old.get("amount") or new.get("currency") != old.get("currency")) \
                    and "amount" not in fixed:
                p.append(f"{oid} changed a recorded amount without a correction entry")
    return p


def month_total(records: list, period: str, ledger: str, now=None) -> dict:
    """The total of one ledger for one month, or why there is none.

    A total exists only when the month has at least one line, every line is
    recorded, and every line is in one currency. Otherwise the result names
    what is missing, so a page never totals a gap as nothing.
    """
    lines = [r for r in records if isinstance(r, dict) and r.get("schema") == COST_SCHEMA
             and r.get("period") == period and r.get("ledger") == ledger]
    superseded = {r.get("supersedes") for r in lines if r.get("supersedes")}
    lines = [r for r in lines if r.get("id") not in superseded]
    repeated = sorted({r.get("line") for r in lines if [x.get("line") for x in lines].count(r.get("line")) > 1})
    if repeated:
        return {"total": None, "reason": "a line appears more than once", "repeated": repeated}
    missing = [r["id"] for r in lines if r.get("status") != "recorded"]
    currencies = sorted({r.get("currency") for r in lines if r.get("status") == "recorded"})
    if not lines:
        return {"total": None, "reason": "no lines"}
    if missing:
        return {"total": None, "reason": "not recorded", "missing": missing}
    if now is not None:
        y, m = (int(x) for x in period.split("-"))
        end = dt.datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=dt.timezone.utc)
        if now < end:
            return {"total": None, "reason": "the month has not ended"}
    if len(currencies) != 1:
        return {"total": None, "reason": "more than one currency", "currencies": currencies}
    cents = sum(round(r["amount"] * 100) for r in lines)
    return {"total": cents / 100, "currency": currencies[0], "lines": len(lines)}


def main(argv: list[str]) -> int:
    show = "--show" in argv
    argv = [a for a in argv if a != "--show"]
    previous = None
    if "--previous" in argv:
        i = argv.index("--previous")
        with open(argv[i + 1], encoding="utf-8") as f:
            previous = records_in(json.load(f))
        del argv[i:i + 2]
    if not argv:
        print(__doc__.strip())
        return 2
    deny = load_denylist()
    if not deny:
        print("warning: no deny list of real names; set BACKBAR_DENYLIST", file=sys.stderr)
    failed = 0
    all_records = []
    for path in argv:
        try:
            with open(path, encoding="utf-8") as f:
                recs = records_in(json.load(f))
        except (OSError, ValueError) as e:
            print(f"{path}: {e}")
            failed += 1
            continue
        for r in recs:
            probs = check(r, denylist=deny)
            rid = r.get("id", "?") if isinstance(r, dict) else "?"
            for pr in probs:
                print(f"{path}: {rid}: {pr}")
            failed += bool(probs)
            if show and not probs:
                print(json.dumps(display(r)))
        all_records.extend(recs)
    for pr in collection_problems(all_records, previous):
        print(f"collection: {pr}")
        failed += 1
    if not failed:
        print(f"{len(all_records)} records valid", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
