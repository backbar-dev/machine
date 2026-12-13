#!/usr/bin/env python3
"""summarise.py: reads a run's output folder.

  summarise.py verdict STEP.json    prints "pass" or "fail: reason" by the stop rule
  summarise.py report OUTDIR        prints the results tables as Markdown

The stop rule is the benchmark's: a step fails when the p95 of all requests
passes 1 s, when more than 1% of requests fail, or when k6 could not start
more than 1% of the iterations it should have (it ran out of virtual users,
which means the server was too slow to answer them).
"""
import json, os, sys

def vals(m):
    return m.get("values", m) if isinstance(m, dict) else {}

def load(path):
    with open(path) as f:
        return json.load(f)

def metric(d, name):
    return vals(d.get("metrics", {}).get(name, {}))

def stats(d):
    dur = metric(d, "http_req_duration")
    reqs = metric(d, "http_reqs")
    fail = metric(d, "http_req_failed")
    chk = metric(d, "checks")
    drop = metric(d, "dropped_iterations")
    iters = metric(d, "iterations")
    n = reqs.get("count", 0)
    # k6 reports http_req_failed as a rate, with passes = failed requests
    failed = fail.get("passes", 0) if "passes" in fail else fail.get("value", 0) * n
    badchecks = chk.get("fails", 0)
    return dict(n=n, rps=reqs.get("rate", 0), p50=dur.get("med", dur.get("p(50)", 0)), p95=dur.get("p(95)", 0),
                p99=dur.get("p(99)", 0), mx=dur.get("max", 0), failed=failed, badchecks=badchecks,
                dropped=drop.get("count", 0), iters=iters.get("count", 0))

def verdict(path):
    try:
        s = stats(load(path))
    except Exception as e:  # no summary: k6 did not finish
        return f"fail: no summary ({e})"
    why = []
    if s["p95"] > 1000: why.append(f"p95 {s['p95']:.0f} ms")
    bad = max(s["failed"], s["badchecks"])
    if s["n"] and bad / s["n"] > 0.01: why.append(f"errors {100*bad/s['n']:.1f}%")
    tot = s["iters"] + s["dropped"]
    if tot and s["dropped"] / tot > 0.01: why.append(f"dropped {100*s['dropped']/tot:.1f}% of iterations")
    return "fail: " + ", ".join(why) if why else "pass"

def sub(d, name, tag):
    return vals(d.get("metrics", {}).get(f"{name}{{{tag}}}", {}))

def samples(path):
    out = []
    for line in open(path):
        kv = dict(p.split("=", 1) for p in line.split() if "=" in p)
        try:
            kv["t"] = float(kv["t"]); out.append(kv)
        except (KeyError, ValueError):
            pass
    return out

def window(rows, t0, t1):
    return [r for r in rows if t0 <= r["t"] <= t1]

SVCS = ["caddy", "auth", "bench1", "bench2", "monitor"]

def window_stats(rows):
    if len(rows) < 2: return {}
    a, b = rows[0], rows[-1]
    dt = b["t"] - a["t"]
    cpu0 = [int(x) for x in a["cpu"].split(",")]; cpu1 = [int(x) for x in b["cpu"].split(",")]
    d = [y - x for x, y in zip(cpu0, cpu1)]
    total = sum(d) or 1
    st = {"busy": 100 * (total - d[3] - d[4]) / total, "iowait": 100 * d[4] / total, "steal": 100 * d[7] / total}
    for s in SVCS:
        st[s + "_cpu"] = 100 * (int(b[s + "_us"]) - int(a[s + "_us"])) / 1e6 / dt
        st[s + "_mem"] = max(int(r[s + "_mem"]) for r in rows) / 2**20
        st[s + "_oom"] = int(b[s + "_oom"]) - int(a[s + "_oom"])
    st["avail_min"] = min(int(r["avail_kb"]) for r in rows) / 1024
    st["swap_max"] = max(int(r["swap_kb"]) for r in rows) / 1024
    st["psi_max"] = max(float(r["psi_mem10"]) for r in rows)
    st["load_max"] = max(float(r["load"]) for r in rows)
    return st

def report(out):
    rows = samples(os.path.join(out, "samples.txt"))
    steps = [l.rstrip("\n").split("\t") for l in open(os.path.join(out, "steps.tsv"))]
    print("| Step (requests a second asked) | Answered a second | p50 ms | p95 ms | p99 ms | Gated p95 ms | Failed % | CPU busy % | Caddy / gateway / apps CPU % | Lowest memory available MiB | Swap MiB | Verdict |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for name, rate, t0, t1 in steps:
        p = os.path.join(out, "steps", name + ".json")
        if not os.path.exists(p) or os.path.getsize(p) == 0:
            print(f"| {name} | no summary | | | | | | | | | | |"); continue
        d = load(p); s = stats(d); g = sub(d, "http_req_duration", "gated:yes")
        w = window_stats(window(rows, float(t0), float(t1)))
        bad = max(s["failed"], s["badchecks"]); pct = 100 * bad / s["n"] if s["n"] else 0
        apps = sum(w.get(k + "_cpu", 0) for k in ("bench1", "bench2", "monitor")) if w else 0
        cpu = f"{w['caddy_cpu']:.0f} / {w['auth_cpu']:.0f} / {apps:.0f}" if w else ""
        print(f"| {name} ({rate}) | {s['rps']:.0f} | {s['p50']:.1f} | {s['p95']:.1f} | {s['p99']:.1f} | {g.get('p(95)', 0):.1f} | {pct:.2f} | "
              f"{w.get('busy', 0):.0f} | {cpu} | {w.get('avail_min', 0):.0f} | {w.get('swap_max', 0):.0f} | {verdict(p)} |")
    print()
    print("| Step | Caddy MiB | Gateway MiB | bench1 MiB | bench2 MiB | Monitor MiB | Memory pressure (some, avg10 %) | OOM kills | Load |")
    print("|---|---|---|---|---|---|---|---|---|")
    for name, rate, t0, t1 in steps:
        w = window_stats(window(rows, float(t0), float(t1)))
        if not w: continue
        ooms = sum(w[s + "_oom"] for s in SVCS)
        print(f"| {name} | {w['caddy_mem']:.0f} | {w['auth_mem']:.0f} | {w['bench1_mem']:.0f} | {w['bench2_mem']:.0f} | {w['monitor_mem']:.0f} | {w['psi_max']:.1f} | {ooms} | {w['load_max']:.1f} |")
    print()
    print("| Asked rate a second | Active people if each makes a request every 10 s | every 30 s | every 60 s |")
    print("|---|---|---|---|")
    for name, rate, t0, t1 in steps:
        if name.startswith("r"):
            r = float(rate); print(f"| {rate} | {r*10:.0f} | {r*30:.0f} | {r*60:.0f} |")

if __name__ == "__main__":
    if sys.argv[1] == "verdict": print(verdict(sys.argv[2]))
    elif sys.argv[1] == "report": report(sys.argv[2])
