#!/usr/bin/env python3
"""The per-release performance baseline: write its results file, compare it with the last release's.

  baseline.py export RESULTS.jsonl PROVENANCE.txt --date YYYY-MM-DD --cost USD [--release TAG] [--dir DIR]
      Write DIR/results-DATE.json (results-DATE-2.json if that exists, as a release made the same day is
      tagged .2), schema backbar.perf-waterfall/1, from the records `driver.py baseline` wrote. Prints the
      path.

  baseline.py compare NEW.json [--dir DIR] [--previous PATH]
      Compare NEW with the previous results file in DIR (the latest other file that has the baseline's
      stages), print a report, and exit 0 whatever it finds (a regression is reported, never a block).
      Exit 2 only when NEW cannot be read.

The comparison, because one shared vCPU drifts by 15% to 20% over an afternoon and a new box is a new
neighbour:

  * Throughput is compared as a ratio to the native Go control (stage 1), measured in the same rounds on
    the same box, so a slow box lowers both and cancels out.
  * A change counts only when it is larger than the run-to-run spread: the largest of the spread of the
    previous runs, the spread of these runs (their range over their median), and a floor of 10%. A run
    with a single round before it has no spread of its own, so the floor stands. The waterfall's own
    repeats of one configuration differed by up to 14%.
  * CPU a request (all processes, microseconds) is compared the same way, against the same threshold,
    stage by stage, with the change in each process listed so that a regression can be placed.

Only a fall in the ratio, or a rise in CPU a request, beyond the threshold is reported as a regression.
"""
import argparse
import glob
import json
import os
import re
import statistics
import sys

SCHEMA = "backbar.perf-waterfall/1"
STAGES = ("s1", "s4", "s6", "s8", "s11")
NAMES = {
    "s1": "1. Go net/http, direct on the host (control)",
    "s4": "4. Caddy with TLS",
    "s6": "6. Production preamble: headers, compression, JSON access log",
    "s8": "8. Interlock forward_auth, Ed25519 signed identity",
    "s11": "11. Circuit page: indexed SQLite read, HTML",
}
FLOOR = 0.10


def load_records(path):
    by = {}
    for ln in open(path):
        r = json.loads(ln)
        by.setdefault(r["label"], []).append(r)
    return by


def proc_us(sut):
    out = {}
    for n, p in (sut or {}).get("proc", {}).items():
        out[n] = {"user_us": p["user_us_req"], "system_us": p["sys_us_req"],
                  "context_switches": round(p["vol_per_req"] + p["nonvol_per_req"], 3), "rss_mb": p["rss_mb"]}
    return out


def med(xs):
    return round(statistics.median(xs), 1)


def export(args):
    recs = load_records(args.results)
    with open(args.provenance) as f:
        # the build directory is a path on the maintainer's computer; keep only the binary's name
        prov = re.sub(r"(?m)^/\S*/ctx/", "", f.read())
    cfgs = []
    for k in STAGES:
        rounds = []
        for i in (1, 2, 3):
            rounds += recs.get(f"{k}.r{i}", [])
        rounds = [r for r in rounds if r.get("sut")]
        if not rounds:
            continue
        rps = [r["load"]["rps"] for r in rounds]
        totals = [1e6 * r["sut"]["host"]["busy_pct"] / 100 / r["load"]["rps"] for r in rounds]
        names = sorted({n for r in rounds for n in r["sut"]["proc"]})
        by = {}
        for n in names:
            have = [proc_us(r["sut"]).get(n) for r in rounds]
            have = [h for h in have if h]
            by[n] = {f: med([h[f] for h in have]) for f in ("user_us", "system_us", "context_switches", "rss_mb")}
        last = rounds[-1]
        cfgs.append({
            "id": k, "name": NAMES[k], "kind": "stage", "diagnostic_only": False,
            "max_rps": {"median": med(rps), "min": round(min(rps), 1), "max": round(max(rps), 1), "runs": [round(x, 1) for x in rps]},
            "flat_out_last_run": {"p50_ms": round(last["load"]["p50_ms"], 2), "p99_ms": round(last["load"]["p99_ms"], 2)},
            "cpu_per_request_flat_out": {
                "total_us": med(totals), "total_us_runs": [round(x, 1) for x in totals], "by_process": by,
                "host_steal_pct": med([r["sut"]["host"]["steal_pct"] for r in rounds]),
            },
        })
    if not cfgs:
        sys.exit("baseline.py: no stage has a measured run in " + args.results)
    n = len(next(iter(cfgs))["max_rps"]["runs"])
    out = {
        "schema": SCHEMA, "date": args.date, "release": args.release, "baseline": True, "cost_usd": args.cost,
        "cost_note": "Billed per started hour for both boxes, from the drillbox ledger.",
        "boxes": {"server": {"type": "cpx12", "provider": "hetzner", "location": "hel1", "vcpus": 1},
                  "load_generator": {"type": "cpx22", "provider": "hetzner", "location": "hel1", "vcpus": 2}},
        "provenance": {"text": prov},
        "method": {"driver": "bench/waterfall/lg/driver.py baseline",
                   "rounds": n, "order": "interleaved: every stage once a round, in stage order, for each round",
                   "flat_out": "32 connections, counted window after a short warm-up; the server's counters are read inside it",
                   "comparison": "bench/waterfall/baseline.py compare (ratio to stage 1; threshold the largest of both spreads and 10%)"},
        "configurations": cfgs, "special_measurements": {},
    }
    d = args.dir
    path = os.path.join(d, f"results-{args.date}.json")
    i = 2
    while os.path.exists(path):
        path = os.path.join(d, f"results-{args.date}-{i}.json")
        i += 1
    with open(path, "w") as f:
        json.dump(out, f, indent=1)
        f.write("\n")
    print(path)


def key(path):
    m = re.search(r"results-(\d{4}-\d{2}-\d{2})(?:-(\d+))?\.json$", path)
    return (m.group(1), int(m.group(2) or 1)) if m else None


def stage_map(doc):
    return {c["id"]: c for c in doc["configurations"] if c["id"] in STAGES}


def spread(runs):
    if len(runs) < 2:
        return 0.0
    m = statistics.median(runs)
    return (max(runs) - min(runs)) / m if m else 0.0


def previous_file(new, d, explicit):
    if explicit:
        return explicit
    nk = key(new)
    best = None
    for p in glob.glob(os.path.join(d, "results-*.json")):
        k = key(p)
        if not k or os.path.abspath(p) == os.path.abspath(new) or (nk and k >= nk):
            continue
        try:
            doc = json.load(open(p))
        except ValueError:
            continue
        if doc.get("schema") == SCHEMA and "s1" in stage_map(doc) and (best is None or k > best[0]):
            best = (k, p)
    return best[1] if best else None


def compare(args):
    new_doc = json.load(open(args.new))
    if new_doc.get("schema") != SCHEMA:
        print(f"baseline.py: {args.new} is not {SCHEMA}", file=sys.stderr)
        return 2
    prev_path = previous_file(args.new, args.dir, args.previous)
    new = stage_map(new_doc)
    lines, regress = [], []
    label = new_doc.get("release") or new_doc["date"]
    if "s1" not in new:
        print("The baseline has no native Go control, so nothing can be compared.")
        return 0
    if not prev_path:
        print(f"Performance baseline {label}: first baseline on record, nothing to compare with.")
        for k in STAGES:
            if k in new:
                lines.append(f"  {NAMES[k]}: {new[k]['max_rps']['median']:,.0f} req/s, {new[k]['cpu_per_request_flat_out']['total_us']:,.0f} us CPU a request")
        print("\n".join(lines))
        return 0
    prev_doc = json.load(open(prev_path))
    prev = stage_map(prev_doc)
    plabel = prev_doc.get("release") or prev_doc["date"]
    if "s1" not in prev:
        print(f"Performance baseline {label}: {prev_path} has no native Go control, nothing to compare with.")
        return 0
    n1, p1 = new["s1"]["max_rps"], prev["s1"]["max_rps"]
    print(f"Performance baseline {label} against {plabel} ({os.path.basename(prev_path)})")
    print(f"  control (stage 1) {n1['median']:,.0f} req/s against {p1['median']:,.0f} (box speed {100 * (n1['median'] / p1['median'] - 1):+.0f}%); stages are compared as a share of it")
    for k in STAGES:
        if k == "s1" or k not in new or k not in prev:
            continue
        nr = new[k]["max_rps"]["median"] / n1["median"]
        pr = prev[k]["max_rps"]["median"] / p1["median"]
        thr = max(FLOOR, spread(new[k]["max_rps"]["runs"]), spread(prev[k]["max_rps"]["runs"]),
                  spread(n1["runs"]), spread(p1["runs"]))
        change = nr / pr - 1
        verdict = "within the spread"
        if change < -thr:
            verdict = "REGRESSION"
            regress.append(f"{NAMES[k]}: throughput {100 * change:+.0f}% against {plabel}, spread {100 * thr:.0f}%")
        elif change > thr:
            verdict = "faster than the spread"
        ncpu, pcpu = new[k]["cpu_per_request_flat_out"], prev[k]["cpu_per_request_flat_out"]
        # CPU a request moves with the box's speed, so it is scaled by the control's CPU the same way
        n_c1 = new["s1"]["cpu_per_request_flat_out"]["total_us"] or 1
        p_c1 = prev["s1"]["cpu_per_request_flat_out"]["total_us"] or 1
        ncr, pcr = ncpu["total_us"] / n_c1, pcpu["total_us"] / p_c1
        cchange = ncr / pcr - 1 if pcr else 0
        cverdict = ""
        if cchange > thr:
            cverdict = " REGRESSION"
            regress.append(f"{NAMES[k]}: CPU a request {100 * cchange:+.0f}% (as a multiple of the control) against {plabel}, spread {100 * thr:.0f}%")
        print(f"  {NAMES[k]}: {new[k]['max_rps']['median']:,.0f} req/s ({100 * change:+.0f}% as a share of the control; {verdict}); "
              f"CPU {ncpu['total_us']:,.0f} us a request ({100 * cchange:+.0f}%{cverdict})")
        parts = []
        for pn in sorted(ncpu["by_process"]):
            a = ncpu["by_process"][pn]
            b = pcpu["by_process"].get(pn)
            if not b:
                continue
            na, pb = a["user_us"] + a["system_us"], b["user_us"] + b["system_us"]
            if na + pb >= 4:
                parts.append(f"{pn} {na:,.0f} ({100 * ((na / n_c1) / (pb / p_c1) - 1) if pb else 0:+.0f}%)")
        if parts:
            print("      by process, us a request: " + ", ".join(parts))
    if regress:
        print(f"REGRESSION: {len(regress)} stage measure(s) worse than the run-to-run spread")
        for r in regress:
            print("  - " + r)
    else:
        print("No regression beyond the run-to-run spread.")
    return 0


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export")
    e.add_argument("results")
    e.add_argument("provenance")
    e.add_argument("--date", required=True)
    e.add_argument("--cost", type=float, required=True)
    e.add_argument("--release")
    e.add_argument("--dir", default=os.path.dirname(os.path.abspath(__file__)))
    c = sub.add_parser("compare")
    c.add_argument("new")
    c.add_argument("--dir", default=os.path.dirname(os.path.abspath(__file__)))
    c.add_argument("--previous")
    a = ap.parse_args()
    if a.cmd == "export":
        export(a)
        return 0
    return compare(a)


if __name__ == "__main__":
    sys.exit(main())
