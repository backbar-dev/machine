#!/usr/bin/env python3
"""graceful.py: tables for a run of graceful ramps (see run.sh, phase ramp).

  graceful.py OUTDIR TAG...   one table row per step file steps/TAG*.json

A row gives the rate asked, requests answered a second, the p95 of the
accepted (status 200) requests, how the rest ended (503 and 429 are quick
refusals, status 0 is no answer within the client's timeout), and the OOM kills
the sampler saw in each container during the step.
"""
import json, os, re, sys, calendar, time

def vals(m): return m.get("values", m) if isinstance(m, dict) else {}

def row(d):
    """Counts are of iterations (one person's action each), because k6 counts a
    followed redirect as a request of its own."""
    M = d.get("metrics", {})
    def met(n): return vals(M.get(n, {}))
    it = met("iterations").get("count", 0)
    drop = met("dropped_iterations").get("count", 0)
    total = it + drop
    def cnt(st): return met(f"http_reqs{{status:{st}}}").get("count", 0)
    ok = met("checks").get("passes", 0)
    r503, r429, r0 = cnt(503), cnt(429), cnt(0)
    other = max(0, it - ok - r503 - r429 - r0)
    p95 = met("http_req_duration{status:200}").get("p(95)", float("nan"))
    p95r = met("http_req_duration{status:503}").get("p(95)", float("nan"))
    return total, ok, r503, r429, r0, other, drop, p95, p95r, met("http_reqs").get("rate", 0)

def samples(path):
    out = []
    for line in open(path):
        kv = dict(p.split("=", 1) for p in line.split() if "=" in p)
        try: kv["t"] = float(kv["t"]); out.append(kv)
        except (KeyError, ValueError): pass
    return out

def kills(path):
    """(epoch, process name) for each 'Killed process' line in oom.txt, which
    run.sh collect makes from dmesg -T (the box keeps UTC)."""
    out = []
    if not os.path.exists(path): return out
    for line in open(path):
        m = re.match(r"\[\w+ (\w+ +\d+ [\d:]+ \d+)\].*Killed process \d+ \((\S+)\)", line)
        if m:
            out.append((calendar.timegm(time.strptime(re.sub(r" +", " ", m.group(1)), "%b %d %H:%M:%S %Y")), m.group(2)))
    return out

def main():
    out, tags = sys.argv[1], sys.argv[2:]
    tsv = {l.split("\t")[0]: l.rstrip("\n").split("\t") for l in open(os.path.join(out, "steps.tsv"))}
    kl = kills(os.path.join(out, 'oom.txt'))
    smp = samples(os.path.join(out, "samples.txt")) if os.path.exists(os.path.join(out, "samples.txt")) else []
    print("| Step | Answered/s | Accepted p95 ms | Accepted % | 503 % | 429 % | No answer or other % | Not started % | Refusal p95 ms | OOM kills | Lowest avail MiB |")
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    for name in sorted(tsv, key=lambda k: float(tsv[k][2])):
        if not any(name.startswith(t) for t in tags): continue
        f = os.path.join(out, "steps", name + ".json")
        if not os.path.exists(f): continue
        n, ok, a, b, z, o, dr, p95, p95r, rps = row(json.load(open(f)))
        t0, t1 = float(tsv[name][2]), float(tsv[name][3])
        w = [s for s in smp if t0 <= s["t"] <= t1]
        names = [nm for (t, nm) in kl if t0 <= t <= t1 + 20]
        oom = len(names)
        low = min((int(s["avail_kb"]) for s in w), default=0) // 1024
        pc = lambda x: 100 * x / n if n else 0
        print(f"| {name} | {rps:.0f} | {p95:.0f} | {pc(ok):.1f} | {pc(a):.1f} | {pc(b):.1f} | {pc(z+o):.1f} | {pc(dr):.1f} | {p95r:.0f} | {oom} | {low} |")
main()
