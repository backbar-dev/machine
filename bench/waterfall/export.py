#!/usr/bin/env python3
"""Write a run's results as one JSON file, schema backbar.perf-waterfall/1.

  export.py RESULTS.jsonl PROVENANCE.txt COST_USD DATE > results-DATE.json

The field names are plain and stay put, so that a later tool can compare
releases. Rates are requests a second, times are milliseconds and CPU is
microseconds a request. A field with no measurement is null. Every repeat of a
flat-out run is listed under runs, in the order it was made.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import summarise  # noqa: E402  (its main() runs only when called as a script)

NAMES = summarise.NAMES
APPLY = {
    "s3": 'caddy="" app=echo auth=none http=1', "s4": 'caddy="" app=echo auth=none',
    "s5": 'caddy="--headers" app=echo auth=none', "s5b": 'caddy="--headers --encode" app=echo auth=none',
    "s6": 'caddy="--encode --log --headers" app=echo auth=none',
    "s7": 'caddy="--encode --log --headers" app=echo auth=unsigned', "s8": 'caddy="--encode --log --headers" app=echo auth=ed',
    "s9": 'caddy="--encode --log --headers" app=echo auth=dual',
    "s10a": 'caddy="--encode --log --headers" app=kit auth=ed assertion=off',
    "s10": 'caddy="--encode --log --headers" app=kit auth=ed assertion=enforce',
    "s11": 'caddy="--encode --log --headers" app=kit auth=ed assertion=enforce', "s12": 'as stage 11, POST /notes',
    "v0": "as stage 7", "v1": "as stage 7 userland=1", "v2": "as stage 7 iface=host", "v3": "as stage 7 keepalive=512",
    "v4": 'caddy="--encode --headers" auth=unsigned', "v5": 'caddy="--log --headers" auth=unsigned',
    "v6": 'caddy="--headers" auth=unsigned keepalive=512', "v7": "as stage 7 keepalive=8", "v8": "as stage 7 literal=1",
    "v9": "as stage 7 authcpus=0.5", "v10": "as stage 7 logmode=reduced", "v11": "as stage 7 encodemin=2048",
    "d1": "as stage 7 with auth=dummy", "d2": 'caddy="--encode --headers" auth=dummy', "t1": "d1 transport=unix",
    "t2": "d1 transport=loopback", "t3": "d1 h2c=1", "m1": "as stage 7 caddyver=2.11.7", "m2": "as stage 7 caddyver=2.11.9",
    "e0": "as stage 11", "e1": 'as stage 11 with caddy="--log --headers"', "n1": "nginx.sh", "n2": "nginx.sh log",
}
DIAGNOSTIC_ONLY = {"v2", "t2", "v4", "v5", "v6", "d2", "v10", "e1", "n1", "n2"}
FIELDS = ("user_us_req", "sys_us_req")


def kind(k):
    return {"s": "stage", "v": "variant", "d": "diagnostic", "t": "variant", "m": "variant", "e": "variant", "n": "control"}[k[0]]


def procs(sut):
    out = {}
    for n, p in (sut or {}).get("proc", {}).items():
        out[n] = {"user_us": p["user_us_req"], "system_us": p["sys_us_req"],
                  "context_switches": round(p["vol_per_req"] + p["nonvol_per_req"], 3),
                  "rss_mb": p["rss_mb"], "throttled_periods": p.get("throttled_periods")}
    return out


def cpu(rec):
    if not rec or not rec.get("sut"):
        return None
    s, h = rec["sut"], rec["sut"]["host"]
    return {"total_us": round(1e6 * h["busy_pct"] / 100 / rec["load"]["rps"], 1), "by_process": procs(s),
            "host_user_pct": h["user_pct"], "host_system_pct": h["system_pct"], "host_softirq_pct": h["softirq_pct"],
            "host_steal_pct": h["steal_pct"], "host_context_switches": h["ctxt_per_req"],
            "new_connections": {n[:-4]: v["ActiveOpens"] for n, v in s["net"].items() if n.endswith("_tcp")}}


def main():
    res, prov, cost, date = sys.argv[1:5]
    summarise.load(res)
    allr = summarise.ALL_RECS
    last = {k: v[-1] for k, v in allr.items()}
    keys = [k for k in NAMES if f"{k}.max" in allr or f"{k}.r1" in allr]
    secs = {k: sum(r["load"].get("seconds", 0) for lab, rs in allr.items() if lab.split(".")[0] == k for r in rs if "load" in r) for k in keys}
    total_secs = sum(secs.values()) or 1
    cfgs = []
    for k in keys:
        runs = summarise.runs(k)
        mx = last.get(f"{k}.max") or last.get(f"{k}.r1")
        sm = last.get(f"{k}.summary")
        r3 = last.get(f"{k}.r300")
        st = last.get(f"{k}.strace")
        okp99 = []
        if sm and sm.get("p99_under_50ms_rps"):
            lad = last.get(f"{k}.ladder{sm['p99_under_50ms_rps']}")
            okp99 = [lad["load"]["p99_ms"]] if lad else []
            okp99 += [r["load"]["p99_ms"] for lab in (f"{k}.ok2", f"{k}.ok3") for r in allr.get(lab, [])]
        cfgs.append({
            "id": k, "name": NAMES[k], "kind": kind(k), "diagnostic_only": k in DIAGNOSTIC_ONLY,
            "configuration": {"apply_args": APPLY.get(k, "stage 1 or 2: no compose stack"), "caddyfile_bundle_sha256": CADDY_SHA if k not in ("s1", "s2", "n1", "n2") else None},
            "max_rps": {"median": round(summarise.med(runs), 1), "min": round(min(runs), 1), "max": round(max(runs), 1), "runs": [round(x, 1) for x in runs]},
            "rps_at_p99_under_50ms": sm["p99_under_50ms_rps"] if sm else None,
            "p99_ms_at_that_rate_by_run": [round(x, 1) for x in okp99],
            "flat_out_last_run": {"p50_ms": round(mx["load"]["p50_ms"], 2), "p99_ms": round(mx["load"]["p99_ms"], 2)} if mx else None,
            "at_300_rps": {"p50_ms": round(r3["load"]["p50_ms"], 2), "p99_ms": round(r3["load"]["p99_ms"], 2)} if r3 else None,
            "cpu_per_request_flat_out": cpu(mx), "cpu_per_request_at_300_rps": cpu(r3),
            "syscalls_per_request": {p: v["per_req"] for p, v in st["strace"].items()} if st else None,
            "cost_usd_allocated": round(float(cost) * secs[k] / total_secs, 4),
        })
    special = {}
    for lab, what in (("m4.keepalive", "tls_keepalive_stage6_echo"), ("m4.max", "tls_fresh_connection_every_request_stage6_echo"),
                      ("m6.direct.max", "interlock_verify_alone_no_caddy_no_tls_generator_on_same_core")):
        r = last.get(lab)
        if r:
            ld = r["load"]
            special[what] = {"rps": round(ld["rps"], 1), "p50_ms": round(ld["p50_ms"], 2), "p99_ms": round(ld["p99_ms"], 2),
                             "new_connections_dialled": ld.get("dials"), "cpu_per_request": cpu(r)}
    import re
    for who in ("caddy", "auth"):
        g = last.get(f"m5.gctrace.{who}")
        if g and g["lines"]:
            pct = [int(m.group(1)) for ln in g["lines"] for m in [re.search(r"@[\d.]+s (\d+)%", ln)] if m]
            ms = [float(m.group(1)) for ln in g["lines"] for m in [re.search(r"\d+\.\d+\+([\d.]+)\+", ln)] if m]
            special[f"gctrace_{who}_stage7"] = {"lines": len(g["lines"]), "gc_cpu_share_percent_last": pct[-1] if pct else None,
                                                "concurrent_mark_ms_median": sorted(ms)[len(ms) // 2] if ms else None}
    ptxt = open(prov).read()
    out = {
        "schema": "backbar.perf-waterfall/1", "date": date, "cost_usd": float(cost),
        "cost_note": "Billed per started hour for both boxes. Each configuration's cost is the run's cost shared by the seconds of load it received.",
        "boxes": {"server": {"type": "cpx12", "provider": "hetzner", "location": "hel1", "vcpus": 1, "ram_mb": 1914},
                  "load_generator": {"type": "cpx22", "provider": "hetzner", "location": "hel1", "vcpus": 2, "ram_mb": 3814}},
        "provenance": {"caddyfile_bundle_sha256": CADDY_SHA, "text": ptxt},
        "method": {"load_generator": "bench/waterfall/wfload, HTTP/1.1 keep-alive, TLS where the configuration says so",
                   "flat_out": "32 connections, 20 s counted after a short warm-up",
                   "p99_search": "open loop, 256 connections, 20 s, at steps of 10% of the flat-out rate downwards; the first step with p99 under 50 ms and no errors"},
        "configurations": cfgs, "special_measurements": special,
    }
    json.dump(out, sys.stdout, indent=1)
    print()


# the hash of the production-shaped route bundle, as provenance.sh printed it
CADDY_SHA = next((ln.split()[0] for ln in open(sys.argv[2]) if ln.rstrip().endswith("apps.caddy.full")), None)
main()
