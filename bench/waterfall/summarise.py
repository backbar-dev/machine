#!/usr/bin/env python3
"""Turn results.jsonl into the report's tables (markdown on stdout).

  summarise.py results.jsonl [prof-dir]
"""
import json
import sys

NAMES = {
    "s1": "1. Go net/http, direct on the host", "s2": "2. In Docker, bridge, published port",
    "s3": "3. Behind Caddy, plain HTTP", "s4": "4. With TLS", "s5": "5. With security headers",
    "s5b": "5b. With compression (zstd, gzip)", "s6": "6. With JSON access log (production preamble)",
    "s7": "7. Interlock forward_auth, unsigned", "s8": "8. Ed25519 signed identity",
    "s9": "9. Ed25519 and ML-DSA-87", "s10a": "10a. Circuit app, assertion not checked",
    "s10": "10. Circuit app verifies the signature", "s11": "11. Indexed SQLite read, HTML page",
    "s12": "12. Durable SQLite write",
    "v0": "Stage 7 again (variant baseline)", "v1": "Docker userland proxy on", "v2": "Caddy on the host network",
    "v3": "Upstream keep-alive 512 idle connections", "v4": "Access log off", "v5": "Compression off",
    "v6": "Log off, compression off, keep-alive 512",
    "v7": "Upstream keep-alive 8 idle connections", "v8": "Literal gateway address in the guards",
    "v9": "Gateway container limited to 0.5 CPU", "v10": "Reduced-field access log",
    "v11": "encode minimum_length 2048",
    "e0": "Stage 11 with compression", "e1": "Stage 11 without compression", "m1": "Stage 7 on Caddy 2.11.7", "m2": "Stage 7 on Caddy 2.11.9", "d1": "Dummy forward-auth (trivial Go handler)", "d2": "Dummy forward-auth, access log off",
    "t1": "Dummy and echo over unix sockets", "t2": "Dummy and echo on host loopback (diagnostic)",
    "t3": "Dummy and echo over h2c", "n1": "nginx auth_request, no access log (control)",
    "n2": "nginx auth_request, JSON access log (control)",
}


ALL_RECS = {}  # every record of a label, in the order it was written


def load(path):
    recs = {}
    for ln in open(path):
        r = json.loads(ln)
        recs[r["label"]] = r
        ALL_RECS.setdefault(r["label"], []).append(r)
    return recs


def runs(k):
    """Every flat-out run of a configuration, in the order it was made: the first pass, a later pass, and the repeats."""
    out = []
    for lab in (f"{k}.max", f"{k}.max2", f"{k}.max3", f"{k}.r1", f"{k}.r2", f"{k}.r3"):
        out += [r["load"]["rps"] for r in ALL_RECS.get(lab, [])]
    return out


def med(xs):
    xs = sorted(xs)
    return xs[len(xs) // 2] if len(xs) % 2 else (xs[len(xs) // 2 - 1] + xs[len(xs) // 2]) / 2


def spread(k):
    xs = runs(k)
    if len(xs) == 1:
        return f"{xs[0]:,.0f} (1 run)"
    return f"{med(xs):,.0f} ({min(xs):,.0f} to {max(xs):,.0f}, {len(xs)} runs)"


def cpu(sut, who):
    p = sut["proc"].get(who)
    return None if not p else p["user_us_req"] + p["sys_us_req"]


def row(recs, k):
    mx, r3 = recs.get(f"{k}.max"), recs.get(f"{k}.r300")
    sm = recs.get(f"{k}.summary")
    st = recs.get(f"{k}.strace")
    if not mx:
        return None
    out = {"k": k, "max": med(runs(k)), "first": mx["load"]["rps"], "runs": runs(k), "p50max": mx["load"]["p50_ms"], "p99max": mx["load"]["p99_ms"],
           "ok": sm["p99_under_50ms_rps"] if sm else None, "gen": mx["load"]["gen_cpu_user_s"] + mx["load"]["gen_cpu_sys_s"]}
    if r3:
        out.update(p50=r3["load"]["p50_ms"], p99=r3["load"]["p99_ms"])
    for tag, rec in (("m", mx), ("r", r3)):
        if not rec or not rec["sut"]:
            continue
        s = rec["sut"]
        procs = {n: cpu(s, n) for n in ("caddy", "auth", "app", "echo", "dockerd", "containerd", "shim", "dockerproxy")}
        busy = s["host"]["busy_pct"]
        rps = rec["load"]["rps"]
        tot = 1e6 * busy / 100 / rps
        named = sum(v for v in procs.values() if v)
        out[tag] = dict(procs=procs, total=tot, kernel=max(0.0, tot - named), host=s["host"], net=s["net"], p=s["proc"])
    if st:
        out["strace"] = st["strace"]
    return out


def f(v, d=0):
    return "-" if v is None else f"{v:,.{d}f}"


def main():
    recs = load(sys.argv[1])
    keys = [k for k in NAMES if f"{k}.max" in recs]
    print("### Summary\n")
    print("| Stage | Max req/s, median and range | Req/s at p99 under 50 ms | p50 / p99 at 300 req/s (ms) | CPU per request at 300 req/s (µs) | CPU per request flat out (µs) |")
    print("|---|---:|---:|---|---:|---:|")
    for k in keys:
        r = row(recs, k)
        print(f"| {NAMES[k]} | {spread(k)} | {f(r['ok'])} | {f(r.get('p50'), 2)} / {f(r.get('p99'), 2)} | {f(r.get('r', {}).get('total'))} | {f(r.get('m', {}).get('total'))} |")
    print("\n### Per stage\n")
    for k in keys:
        r = row(recs, k)
        m, rr = r.get("m"), r.get("r")
        print(f"#### {NAMES[k]}\n")
        print("| Measure | Value |\n|---|---|")
        print(f"| Maximum throughput (32 connections, flat out) | median {f(r['max'])} req/s over {len(r['runs'])} runs ({min(r['runs']):,.0f} to {max(r['runs']):,.0f}); last run p50 {f(r['p50max'], 2)} ms, p99 {f(r['p99max'], 1)} ms |")
        print(f"| Highest rate with p99 under 50 ms (steps of 10% of maximum) | {f(r['ok'])} req/s |")
        if rr:
            print(f"| At 300 req/s | p50 {f(r['p50'], 2)} ms, p99 {f(r['p99'], 2)} ms |")
        for tag, label in (("r", "CPU per request at 300 req/s (user + system, µs)"), ("m", "CPU per request flat out (user + system, µs)")):
            d = r.get(tag)
            if not d:
                continue
            parts = [f"{n} {f(v, 0)}" for n, v in d["procs"].items() if v is not None and v >= 1]
            print(f"| {label} | {'; '.join(parts)}; kernel network work not charged to a process {f(d['kernel'])}; total {f(d['total'])} |")
        if m:
            h = m["host"]
            print(f"| Host CPU flat out | user {h['user_pct']}%, system {h['system_pct']}%, soft interrupts {h['softirq_pct']}%, steal {h['steal_pct']}%, idle {h['idle_pct']}% |")
            print(f"| Context switches per request flat out | host {h['ctxt_per_req']}; " + "; ".join(f"{n} {p['vol_per_req'] + p['nonvol_per_req']:.2f}" for n, p in m["p"].items() if n in ("caddy", "auth", "app", "echo") and (p['vol_per_req'] + p['nonvol_per_req']) > 0) + " |")
            print(f"| Memory (resident) | " + "; ".join(f"{n} {p['rss_mb']:.0f} MB" for n, p in m["p"].items() if n in ("caddy", "auth", "app", "echo")) + " |")
            n = m["net"]
            ao = {a: n[a + "_tcp"]["ActiveOpens"] for a in ("caddy", "auth", "app") if a + "_tcp" in n}
            if ao:
                print(f"| New TCP connections opened per request (flat out) | " + "; ".join(f"{a} {v:.3f}" for a, v in ao.items()) + f"; conntrack entries {n.get('conntrack_count')} |")
        if r.get("strace"):
            print("| System calls per request (strace -c -f, 300 req/s) | " + "; ".join(f"{p} {v['per_req']}" for p, v in r["strace"].items()) + " |")
        print(f"| Load generator CPU during the flat-out run | {r['gen']:.1f} s over 20 s (two vCPUs available) |")
        print()
    # deltas
    print("### Deltas between stages (maximum throughput, and CPU per request flat out)\n")
    print("| From | To | Max req/s | Change | CPU per request (µs) | Change |")
    print("|---|---|---:|---:|---:|---:|")
    order = [k for k in ["s1", "s2", "s3", "s4", "s5", "s5b", "s6", "s7", "s8", "s9", "s10a", "s10", "s11", "s12"] if k in keys]
    chain = [("s1", "s2"), ("s2", "s3"), ("s3", "s4"), ("s4", "s5"), ("s5", "s5b"), ("s5b", "s6"), ("s6", "s7"), ("s7", "s8"), ("s8", "s9"), ("s8", "s10a"), ("s10a", "s10"), ("s10", "s11"), ("s11", "s12")]
    for a, b in chain:
        if a in keys and b in keys:
            ra, rb = row(recs, a), row(recs, b)
            ca, cb = ra["m"]["total"], rb["m"]["total"]
            print(f"| {NAMES[a]} | {NAMES[b]} | {f(ra['max'])} to {f(rb['max'])} | {100 * (rb['max'] / ra['max'] - 1):+.0f}% | {f(ca)} to {f(cb)} | {cb - ca:+.0f} |")
    def table(title, ks, base_key):
        ks = [k for k in ks if k in keys]
        if not ks:
            return
        print(f"\n### {title}\n")
        print("| Configuration | Max req/s | Change from baseline | Req/s at p99 under 50 ms | CPU per request flat out (µs) | Proxy | Gateway | App | New connections to upstreams per request | Throttled periods, gateway |")
        print("|---|---:|---:|---:|---:|---:|---:|---:|---|---:|")
        base = row(recs, base_key)["max"] if base_key in keys else None
        for k in ks:
            r = row(recs, k)
            ch = f"{100 * (r['max'] / base - 1):+.0f}%" if base else "-"
            m = r["m"]["procs"]
            n = r["m"]["net"]
            ao = "; ".join(f"{a} {n[a + '_tcp']['ActiveOpens']:.3f}" for a in ("caddy",) if a + "_tcp" in n)
            th = r["m"]["p"].get("auth", {}).get("throttled_periods")
            print(f"| {NAMES[k]} | {spread(k)} | {ch} | {f(r['ok'])} | {f(r['m']['total'])} | {f(m.get('caddy'))} | {f(m.get('auth'))} | {f(m.get('app') or m.get('echo'))} | {ao or '-'} | {f(th)} |")

    table("Stage 7 variants (Interlock unsigned, 1 KiB echo app)", ["v0", "v1", "v2", "v3", "v4", "v5", "v6", "v7", "v8", "v9", "v10", "v11"], "v0")
    table("Dummy forward-auth, transports and the nginx control", ["d1", "d2", "t1", "t2", "t3", "n1", "n2"], "d1")
    sp = []
    for k in ("s6", "s7", "s8", "s10", "s11", "s12"):
        mx = [recs[l]["load"]["rps"] for l in (f"{k}.max", f"{k}.max2", f"{k}.max3") if l in recs]
        sm = recs.get(f"{k}.summary")
        if len(mx) < 2 or not sm or not sm["p99_under_50ms_rps"]:
            continue
        r = sm["p99_under_50ms_rps"]
        first = recs.get(f"{k}.ladder{r}")["load"]["p99_ms"]
        p99 = [first] + [recs[l]["load"]["p99_ms"] for l in (f"{k}.ok2", f"{k}.ok3") if l in recs]
        sp.append(f"| {NAMES[k]} | {len(mx)} | {min(mx):,.0f} to {max(mx):,.0f} (median {sorted(mx)[len(mx) // 2]:,.0f}) | {r:,} | {min(p99):.1f} to {max(p99):.1f} |")
    if sp:
        print("\n### Spread of the headline numbers\n")
        print("| Stage | Flat-out runs | Max req/s, range | Rate tried for p99 under 50 ms | p99 at that rate over its runs (ms) |")
        print("|---|---:|---|---:|---|")
        print("\n".join(sp))


if __name__ == "__main__":
    main()
