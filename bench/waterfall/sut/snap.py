#!/usr/bin/env python3
"""Counters of the server under test, for the waterfall.

  snap.py take            print the counters now, as one JSON object
  snap.py diff A B REQS   print the difference between two snapshots, per
                          process and for the host, with REQS requests
                          counted between them

Processes are found by name: the three containers of the stack (caddy, auth,
app), a native "echo" for stage 1, and the host's docker daemon, containerd,
its shims and the userland proxy. CPU times come from /proc/PID/stat (all
threads), context switches from each thread's status, and the host's CPU,
interrupt, soft interrupt and conntrack counters from /proc.
"""
import json
import os
import subprocess
import sys
import time

TICK = os.sysconf("SC_CLK_TCK")


def sh(*a):
    try:
        return subprocess.run(a, capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:
        return ""


def pids():
    d = {}
    for name, ctr in (("caddy", "bench-caddy-1"), ("auth", "bench-auth-1"), ("app", "bench-starterapp-1"), ("app", "wf-echo2"),
                      ("caddy", "wf-nginx"), ("auth", "wf-auth"), ("app", "wf-app")):
        p = sh("docker", "inspect", "-f", "{{.State.Pid}}", ctr)
        if p.isdigit() and int(p) > 0 and name not in d:
            # a container with an init (Caddy's) is the init and its children
            kids = sh("pgrep", "-P", p).split()
            d[name] = [int(p)] + [int(k) for k in kids]
    for name, comm in (("echo", "echo"), ("dockerd", "dockerd"), ("containerd", "containerd"),
                       ("shim", "containerd-shim"), ("dockerproxy", "docker-proxy")):
        out = sh("pgrep", "-x", comm if comm != "containerd-shim" else "containerd-shim-")
        if comm == "containerd-shim":
            out = sh("pgrep", "-f", "containerd-shim-runc-v2")
        if out:
            d[name] = [int(x) for x in out.split()]
    return d


def proc(pid):
    try:
        st = open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()
        ut, stt = int(st[11]) / TICK, int(st[12]) / TICK
        vol = nonvol = 0
        for t in os.listdir(f"/proc/{pid}/task"):
            try:
                for ln in open(f"/proc/{pid}/task/{t}/status"):
                    if ln.startswith("voluntary_ctxt_switches"):
                        vol += int(ln.split()[1])
                    elif ln.startswith("nonvoluntary_ctxt_switches"):
                        nonvol += int(ln.split()[1])
            except OSError:
                pass
        rss = hwm = 0
        threads = 0
        for ln in open(f"/proc/{pid}/status"):
            if ln.startswith("VmRSS"):
                rss = int(ln.split()[1]) / 1024
            elif ln.startswith("VmHWM"):
                hwm = int(ln.split()[1]) / 1024
            elif ln.startswith("Threads"):
                threads = int(ln.split()[1])
        thr = {"nr_throttled": 0, "throttled_usec": 0, "nr_periods": 0}
        try:
            cg = open(f"/proc/{pid}/cgroup").read().strip().split("::")[-1]
            for ln in open(f"/sys/fs/cgroup{cg}/cpu.stat"):
                k, v = ln.split()
                if k in thr:
                    thr[k] = int(v)
        except OSError:
            pass
        return {"user": ut, "sys": stt, "vol": vol, "nonvol": nonvol, "rss_mb": rss, "hwm_mb": hwm, "threads": threads, **thr}
    except OSError:
        return None


def tcp(path):
    try:
        rows = [l.split() for l in open(path) if l.startswith("Tcp:")]
        h, v = rows[0][1:], rows[1][1:]
        d = dict(zip(h, map(int, v)))
        return {k: d[k] for k in ("ActiveOpens", "PassiveOpens", "RetransSegs", "InSegs", "OutSegs", "CurrEstab") if k in d}
    except Exception:
        return {}


def take():
    ps = pids()
    out = {"t": time.time(), "proc": {}, "net": {}}
    for name, lst in ps.items():
        agg = None
        for p in lst:
            r = proc(p)
            if not r:
                continue
            if agg is None:
                agg = r
            else:
                for k in r:
                    agg[k] += r[k]
        if agg:
            out["proc"][name] = agg
    cpu = open("/proc/stat").readline().split()[1:]
    names = ["user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal", "guest", "guest_nice"]
    out["host"] = {k: int(v) / TICK for k, v in zip(names, cpu)}
    for ln in open("/proc/stat"):
        if ln.startswith("ctxt "):
            out["host"]["ctxt"] = int(ln.split()[1])
        elif ln.startswith("intr "):
            out["host"]["intr"] = int(ln.split()[1])
    for ln in open("/proc/softirqs"):
        f = ln.split()
        if f and f[0] in ("NET_RX:", "NET_TX:", "TIMER:", "SCHED:", "RCU:"):
            out["host"][f[0].rstrip(":")] = sum(int(x) for x in f[1:])
    out["net"]["host_tcp"] = tcp("/proc/net/snmp")
    for name in ("caddy", "auth", "app"):
        if name in ps:
            out["net"][name + "_tcp"] = tcp(f"/proc/{ps[name][0]}/net/snmp")
            try:
                for ln in open(f"/proc/{ps[name][0]}/net/sockstat"):
                    if ln.startswith("TCP:"):
                        f = ln.split()
                        out["net"][name + "_timewait"] = int(f[f.index("tw") + 1])
            except (OSError, ValueError):
                pass
    try:
        out["net"]["conntrack_count"] = int(open("/proc/sys/net/netfilter/nf_conntrack_count").read())
        ins = dr = 0
        for i, ln in enumerate(open("/proc/net/stat/nf_conntrack")):
            if i == 0:
                continue
            f = ln.split()
            ins += int(f[8], 16)
            dr += int(f[10], 16)
        out["net"]["conntrack_insert"] = ins
        out["net"]["conntrack_drop"] = dr
    except OSError:
        pass
    return out


def diff(a, b, reqs):
    dt = b["t"] - a["t"]
    r = {"seconds": round(dt, 2), "requests": reqs, "proc": {}, "host": {}, "net": {}}
    for name, y in b["proc"].items():
        x = a["proc"].get(name)
        if not x:
            continue
        du, ds = y["user"] - x["user"], y["sys"] - x["sys"]
        r["proc"][name] = {
            "cpu_pct": round(100 * (du + ds) / dt, 1), "user_pct": round(100 * du / dt, 1), "sys_pct": round(100 * ds / dt, 1),
            "user_us_req": round(1e6 * du / reqs, 1), "sys_us_req": round(1e6 * ds / reqs, 1),
            "vol_per_req": round((y["vol"] - x["vol"]) / reqs, 2), "nonvol_per_req": round((y["nonvol"] - x["nonvol"]) / reqs, 2),
            "rss_mb": round(y["rss_mb"], 1), "threads": y["threads"]}
    hx, hy = a["host"], b["host"]
    tot = sum(hy[k] - hx[k] for k in ("user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal"))
    for k in ("user", "system", "idle", "iowait", "irq", "softirq", "steal"):
        r["host"][k + "_pct"] = round(100 * (hy[k] - hx[k]) / tot, 1)
    r["host"]["ctxt_per_req"] = round((hy["ctxt"] - hx["ctxt"]) / reqs, 2)
    r["host"]["intr_per_req"] = round((hy["intr"] - hx["intr"]) / reqs, 2)
    for k in ("NET_RX", "NET_TX"):
        if k in hy:
            r["host"][k.lower() + "_per_req"] = round((hy[k] - hx[k]) / reqs, 2)
    attributed = sum(p["cpu_pct"] for p in r["proc"].values())
    r["host"]["busy_pct"] = round(100 - r["host"]["idle_pct"] - r["host"]["iowait_pct"], 1)
    r["host"]["unattributed_pct"] = round(r["host"]["busy_pct"] - attributed, 1)
    for n, y in b["proc"].items():
        x = a["proc"].get(n)
        if x and n in r["proc"]:
            r["proc"][n]["throttled_periods"] = y["nr_throttled"] - x["nr_throttled"]
            r["proc"][n]["throttled_ms"] = round((y["throttled_usec"] - x["throttled_usec"]) / 1000, 1)
    for k, y in b["net"].items():
        x = a["net"].get(k)
        if isinstance(y, dict) and x:
            r["net"][k] = {f: round((y[f] - x[f]) / reqs, 4) for f in ("ActiveOpens", "PassiveOpens", "RetransSegs", "InSegs", "OutSegs") if f in y}
            r["net"][k]["CurrEstab"] = y.get("CurrEstab")
    for k, y in b["net"].items():
        if k.endswith("_timewait"):
            r["net"][k] = y
    for f in ("conntrack_insert", "conntrack_drop"):
        if f in b["net"] and f in a["net"]:
            r["net"][f + "_per_req"] = round((b["net"][f] - a["net"][f]) / reqs, 4)
    if "conntrack_count" in b["net"]:
        r["net"]["conntrack_count"] = b["net"]["conntrack_count"]
    return r


if __name__ == "__main__":
    if sys.argv[1] == "take":
        json.dump(take(), sys.stdout)
    else:
        a, b = json.load(open(sys.argv[2])), json.load(open(sys.argv[3]))
        json.dump(diff(a, b, max(1, int(float(sys.argv[4])))), sys.stdout)
