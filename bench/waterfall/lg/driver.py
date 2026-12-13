#!/usr/bin/env python3
"""The waterfall's driver. Runs on the load-generator box, drives the server
under test over SSH, and writes one JSON object a line to RESULTS.

  driver.py stages [NAME...]     the twelve stages and their extra steps
  driver.py variants             the stage 7 variants
  driver.py profiles             pprof and perf at stages 7 and 11
  driver.py baseline             the per-release baseline: five stages in interleaved rounds

Environment: SUT (its address), KEY (the SSH key), RESULTS (default
/root/results.jsonl). Nothing here changes anything but the server under
test, which is disposable.
"""
import json
import os
import re
import subprocess
import sys
import time

SUT = os.environ["SUT"]
KEY = os.environ.get("KEY", "/root/sut_key")
RESULTS = os.environ.get("RESULTS", "/root/results.jsonl")
DUR = int(os.environ.get("DUR", "15"))
WARM = 3
HOST = "starter.bench.test"
COOKIE = "__Secure-vps_auth_session"
SSH = ["ssh", "-i", KEY, "-o", "StrictHostKeyChecking=no", "-o", "BatchMode=yes", "-o", "ControlMaster=auto",
       "-o", "ControlPath=/tmp/cm-sut", "-o", "ControlPersist=10m", "-o", "ServerAliveInterval=15", f"root@{SUT}"]


def S(cmd, check=True, timeout=600):
    r = subprocess.run(SSH + [cmd], capture_output=True, text=True, timeout=timeout)
    if check and r.returncode:
        raise RuntimeError(f"ssh {cmd!r}: {r.stderr[-500:]}")
    return r.stdout


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, file=sys.stderr, flush=True)


def emit(rec):
    with open(RESULTS, "a") as f:
        f.write(json.dumps(rec) + "\n")


class Target:
    """Where and how a stage is requested."""

    def __init__(self, port, tls, path="/", cookies=False, method="GET", body="", hdrs=()):
        self.port, self.tls, self.path, self.cookies, self.method, self.body, self.hdrs = port, tls, path, cookies, method, body, list(hdrs)

    def args(self):
        a = ["/root/wfload", "-addr", f"{SUT}:{self.port}", "-host", HOST, "-path", self.path, "-method", self.method]
        if self.tls:
            a += ["-tls", "-sni", HOST]
        if self.cookies:
            a += ["-cookies", "/root/tokens.txt", "-cookie-name", COOKIE]
        if self.method == "POST":
            a += ["-body", self.body]
        for h in self.hdrs:
            a += ["-hdr", h]
        return a


def run_load(t, label, extra, dur=DUR, warm=WARM):
    cmd = t.args() + ["-label", label, "-d", f"{dur}s", "-warm", f"{warm}s"] + extra
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=dur + warm + 60)
    return json.loads(out.stdout.strip().splitlines()[-1])


def measure(t, label, extra, dur=DUR, snap=True):
    """One load run with the server's counters read inside its counted window."""
    warm = WARM
    cmd = t.args() + ["-label", label, "-d", f"{dur}s", "-warm", f"{warm}s"] + extra
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True)
    sut = None
    if snap:
        time.sleep(0.2 + warm + 0.4)
        a = json.loads(S("python3 /srv/out/tools/snap.py take"))
        time.sleep(max(0.5, dur - 1.6))
        b = json.loads(S("python3 /srv/out/tools/snap.py take"))
    out, _ = p.communicate(timeout=dur + warm + 60)
    load = json.loads(out.strip().splitlines()[-1])
    if snap:
        reqs = load["rps"] * (b["t"] - a["t"])
        sut = diff(a, b, reqs)
    rec = {"label": label, "load": load, "sut": sut, "t": time.strftime("%H:%M:%S")}
    emit(rec)
    return rec


def diff(a, b, reqs):
    open("/tmp/a.json", "w").write(json.dumps(a))
    open("/tmp/b.json", "w").write(json.dumps(b))
    subprocess.run(["scp", "-q", "-i", KEY, "-o", "StrictHostKeyChecking=no", "-o", "ControlPath=/tmp/cm-sut", "/tmp/a.json", "/tmp/b.json", f"root@{SUT}:/tmp/"], check=True)
    return json.loads(S(f"python3 /srv/out/tools/snap.py diff /tmp/a.json /tmp/b.json {reqs}"))


def brief(rec):
    l = rec["load"]
    return f'{rec["label"]}: {l["rps"]:.0f}/s p50 {l["p50_ms"]:.2f} p99 {l["p99_ms"]:.1f} err {l["errors"]} non2xx {l["non_2xx"]} drop {l["dropped"]} gen {l["gen_cpu_user_s"] + l["gen_cpu_sys_s"]:.1f}s'


def check(t, name):
    r = run_load(t, f"{name}.check", ["-c", "1", "-rate", "0"], dur=2, warm=0)
    if r["completed"] == 0 or r["non_2xx"] or r["errors"]:
        raise RuntimeError(f"{name}: the check request failed: {r}")
    log(name, "check ok", r["statuses"], "body", r["mean_body_bytes"])
    return r


def ladder(t, name, top, extra=()):
    """Highest rate, of 90% down to 30% of the flat-out rate, whose p99 stays under 50 ms."""
    best = None
    for f in (0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.2):
        r = round(top * f / 10) * 10 or 10
        rec = measure(t, f"{name}.ladder{r}", ["-rate", str(r), "-c", "256"] + list(extra), snap=False)
        l = rec["load"]
        ok = l["p99_ms"] < 50 and l["errors"] == 0 and l["non_2xx"] == 0 and l["dropped"] == 0 and l["completed"] >= 0.98 * r * DUR
        log("  ", brief(rec), "PASS" if ok else "fail")
        if ok:
            best = r
            break
    return best


def strace_sample(t, name, procs):
    """syscalls a request, by strace -c -f over a 300 a second run."""
    dur, warm = 10, 2
    pids = {}
    for p in procs:
        if p == "echo":
            pid = S("pgrep -x echo | head -1").strip()
        elif p == "echo2":
            pid = S("docker inspect -f '{{.State.Pid}}' wf-echo2").strip()
        else:
            pid = S(f"docker inspect -f '{{{{.State.Pid}}}}' bench-{p}-1").strip()
            kid = S(f"pgrep -P {pid} | head -1", check=False).strip()
            pid = kid or pid  # Caddy runs under docker-init
        pids[p] = pid
    for p, pid in pids.items():
        S(f"rm -f /tmp/strace.{p}; (timeout -s INT {dur + warm + 4} strace -c -f -p {pid} -o /tmp/strace.{p} >/dev/null 2>&1 &)")
    time.sleep(1.5)
    load = run_load(t, f"{name}.strace", ["-rate", "300", "-c", "64"], dur=dur, warm=warm)
    time.sleep(5)
    reqs = 300 * (dur + warm)
    res = {}
    for p in pids:
        txt = S(f"cat /tmp/strace.{p}", check=False)
        rows, tot = [], None
        for ln in txt.splitlines():
            m = re.match(r"\s*([\d.]+)\s+([\d.]+)\s+(\d+)\s+(\d+)?\s*(\d+)?\s*(\w+)\s*$", ln)
            if m and m.group(6) != "total":
                rows.append((int(m.group(3)), m.group(6)))
            m = re.match(r"\s*100\.00\s+([\d.]+)\s+\d+\s+(\d+)\s+(\d+)?\s*total", ln)
            if m:
                tot = int(m.group(2))
        rows.sort(reverse=True)
        res[p] = {"total_calls": tot, "per_req": round(tot / reqs, 1) if tot else None, "top": [f"{n} {c}" for c, n in rows[:6]]}
    rec = {"label": f"{name}.strace", "strace": res, "load_completed": load["completed"], "errors": load["errors"]}
    emit(rec)
    log("  strace", {k: v["per_req"] for k, v in res.items()})


def stage(name, apply_args, t, procs, do_strace=True, cookies_note=None):
    log("==== stage", name, apply_args)
    if apply_args is not None:
        S(f"/srv/out/tools/apply.sh {apply_args}", timeout=900)
        time.sleep(3)
    check(t, name)
    # let caches and the connection pools settle
    run_load(t, f"{name}.settle", ["-c", "32"], dur=5, warm=1)
    mx = measure(t, f"{name}.max", ["-c", "32"], dur=20)
    log("  ", brief(mx), "gen CPU limit 2 vCPU")
    top = mx["load"]["rps"]
    ref = measure(t, f"{name}.r300", ["-rate", "300", "-c", "64"])
    log("  ", brief(ref))
    best = ladder(t, name, top)
    emit({"label": f"{name}.summary", "max_rps": top, "p99_under_50ms_rps": best})
    log("  ", f"max {top:.0f}/s, p99<50ms at {best}/s")
    if do_strace:
        strace_sample(t, name, procs)


PRESET = {
    "all": "--encode --log --headers",
}

STAGES = {}


def define():
    q = lambda x: f'"{x}"'
    # stage 1 and 2 run outside the compose stack
    STAGES["s1"] = dict(pre="docker compose -f /srv/bench/docker-compose.yml down -t 5 >/dev/null 2>&1; pkill -x echo; docker rm -f wf-echo2 >/dev/null 2>&1; "
                            "systemd-run --quiet --unit=wf-echo --collect -E LISTEN_ADDR=:8081 /srv/out/echo; sleep 2", t=Target(8081, False), procs=["echo"])
    STAGES["s2"] = dict(pre="systemctl stop wf-echo 2>/dev/null; pkill -x echo; docker rm -f wf-echo2 >/dev/null 2>&1; "
                            "docker run -d --name wf-echo2 -p 8082:8080 --user 65532:65532 --cap-drop ALL --security-opt no-new-privileges:true --read-only "
                            "--memory 128m --pids-limit 128 echo:bench >/dev/null; sleep 3", t=Target(8082, False), procs=["echo2"])
    base = lambda caddy, **kw: " ".join([f"caddy={q(caddy)}"] + [f"{k}={v}" for k, v in kw.items()])
    STAGES["s3"] = dict(apply=base("", app="echo", auth="none", http=1), t=Target(80, False), procs=["caddy", "starterapp"])
    STAGES["s4"] = dict(apply=base("", app="echo", auth="none"), t=Target(443, True), procs=["caddy", "starterapp"])
    STAGES["s5"] = dict(apply=base("--headers", app="echo", auth="none"), t=Target(443, True), procs=["caddy", "starterapp"])
    STAGES["s5b"] = dict(apply=base("--headers --encode", app="echo", auth="none"), t=Target(443, True), procs=["caddy", "starterapp"])
    STAGES["s6"] = dict(apply=base(PRESET["all"], app="echo", auth="none"), t=Target(443, True), procs=["caddy", "starterapp"])
    g = Target(443, True, "/bench", cookies=True)
    STAGES["s7"] = dict(apply=base(PRESET["all"], app="echo", auth="unsigned"), t=g, procs=["caddy", "auth", "starterapp"])
    STAGES["s8"] = dict(apply=base(PRESET["all"], app="echo", auth="ed"), t=g, procs=["caddy", "auth", "starterapp"])
    STAGES["s9"] = dict(apply=base(PRESET["all"], app="echo", auth="dual"), t=g, procs=["caddy", "auth", "starterapp"])
    STAGES["s10a"] = dict(apply=base(PRESET["all"], app="kit", auth="ed", assertion="off"), t=g, procs=["caddy", "auth", "starterapp"])
    STAGES["s10"] = dict(apply=base(PRESET["all"], app="kit", auth="ed", assertion="enforce"), t=g, procs=["caddy", "auth", "starterapp"])
    STAGES["s11"] = dict(apply=base(PRESET["all"], app="kit", auth="ed", assertion="enforce"), t=Target(443, True, "/notes", cookies=True), procs=["caddy", "auth", "starterapp"])
    STAGES["s12"] = dict(apply=None, t=Target(443, True, "/notes", cookies=True, method="POST", body="body=waterfall+note+written+to+disk",
                                              hdrs=[f"Origin: https://{HOST}", "Sec-Fetch-Site: same-origin", "HX-Request: true"]),
                         procs=["caddy", "auth", "starterapp"])


def run_stage(n):
    d = STAGES[n]
    if "pre" in d:
        S(d["pre"], check=False)
        d = dict(d, apply=None)
    stage(n, d.get("apply"), d["t"], d["procs"])


VARIANTS = [
    ("v0", "baseline", ""),
    ("v1", "userland proxy on", "userland=1"),
    ("v2", "Caddy on the host network", "iface=host"),
    ("v3", "upstream keep-alive 512", "keepalive=512"),
    ("v4", "access log off", None),
    ("v5", "encoding off", None),
    ("v6", "log, encoding off and keep-alive 512", None),
]


def run_variants(only=None):
    t = STAGES["s7"]["t"]
    for vid, desc, extra in VARIANTS:
        if only and vid not in only:
            continue
        c = {"v4": "--encode --headers", "v5": "--log --headers", "v6": "--headers"}.get(vid, PRESET["all"])
        args = f'caddy="{c}" app=echo auth=unsigned {extra or ""}'
        if vid == "v6":
            args += " keepalive=512"
        log("==== variant", vid, desc)
        S(f"/srv/out/tools/apply.sh {args}", timeout=900)
        time.sleep(3)
        check(t, vid)
        run_load(t, f"{vid}.settle", ["-c", "32"], dur=5, warm=1)
        mx = measure(t, f"{vid}.max", ["-c", "32"], dur=20)
        log("  ", brief(mx))
        ref = measure(t, f"{vid}.r300", ["-rate", "300", "-c", "64"])
        log("  ", brief(ref))
        best = ladder(t, vid, mx["load"]["rps"])
        emit({"label": f"{vid}.summary", "desc": desc, "max_rps": mx["load"]["rps"], "p99_under_50ms_rps": best})
    S("/srv/out/tools/apply.sh caddy='--encode --log --headers' app=echo auth=unsigned")


def pprof_capture(name, t, procs, secs=20):
    S(f"mkdir -p /srv/out/prof; rm -f /srv/out/prof/{name}.*")
    load = subprocess.Popen(t.args() + ["-label", name + ".prof", "-d", "40s", "-warm", "2s", "-c", "32"], stdout=subprocess.PIPE, text=True)
    time.sleep(8)
    cmds = []
    for p in procs:
        if p == "caddy":
            cmds.append(f"docker exec bench-caddy-1 curl -s --unix-socket /run/caddy-admin/admin.sock 'http://localhost/debug/pprof/profile?seconds={secs}' > /srv/out/prof/{name}.caddy.pb.gz")
        else:
            cmds.append(f"nsenter -t $(docker inspect -f '{{{{.State.Pid}}}}' bench-{p}-1) -n curl -s 'http://127.0.0.1:6060/debug/pprof/profile?seconds={secs}' > /srv/out/prof/{name}.{p}.pb.gz")
    S(" & ".join(cmds) + " & wait", timeout=120)
    out, _ = load.communicate(timeout=120)
    emit({"label": name + ".prof", "load": json.loads(out.strip().splitlines()[-1])})
    log("profile", name, S(f"ls -la /srv/out/prof/{name}.* | awk '{{print $5, $9}}'"))


def perf_kernel(name, t):
    load = subprocess.Popen(t.args() + ["-label", name + ".perf", "-d", "30s", "-warm", "2s", "-c", "32"], stdout=subprocess.PIPE, text=True)
    time.sleep(8)
    S(f"perf record -F 499 -a -g -e cpu-clock -o /srv/out/perf.{name}.data -- sleep 12 >/dev/null 2>&1", timeout=120)
    load.communicate(timeout=120)
    S(f"perf report -i /srv/out/perf.{name}.data --no-children --sort comm,sym --stdio -g none 2>/dev/null | grep -v '^#' | grep -v '^$' | head -60 > /srv/out/perf.{name}.txt; "
      f"perf report -i /srv/out/perf.{name}.data --no-children --sort dso --stdio -g none 2>/dev/null | grep -v '^#' | grep -v '^$' | head -12 > /srv/out/perf.{name}.dso.txt; rm -f /srv/out/perf.{name}.data", timeout=300)
    log("perf", name, "done")


def run_profiles():
    t7 = STAGES["s7"]["t"]
    S("/srv/out/tools/apply.sh caddy='--encode --log --headers' app=echo auth=unsigned authimg=prof", timeout=900)
    time.sleep(3)
    check(t7, "p7")
    run_load(t7, "p7.settle", ["-c", "32"], dur=5, warm=1)
    pprof_capture("stage7", t7, ["caddy", "auth", "starterapp"])
    perf_kernel("stage7", t7)
    t11 = STAGES["s11"]["t"]
    S("/srv/out/tools/apply.sh caddy='--encode --log --headers' app=kit auth=ed assertion=enforce authimg=prof", timeout=900)
    time.sleep(3)
    check(t11, "p11")
    run_load(t11, "p11.settle", ["-c", "32"], dur=5, warm=1)
    pprof_capture("stage11", t11, ["caddy", "auth", "starterapp"])


COARSE = (0.9, 0.75, 0.6, 0.45, 0.3)


def run_more(t):
    """The desk-research list: Caddy version, fresh connections, GC share and Interlock alone."""
    config("m1", "Caddy 2.11.7 (the version production pins today)", f"{ALL} app=echo auth=unsigned caddyver=2.11.7", t)
    config("m2", "Caddy 2.11.9 again, for the comparison", f"{ALL} app=echo auth=unsigned caddyver=2.11.9", t)
    config("m3", "reduced-field log with header maps and TLS block deleted, gateway unsigned", f"{ALL} app=echo auth=unsigned logmode=reduced", t, ladder=False)

def run_more2(t):
    t6 = STAGES["s6"]["t"]
    # TLS cost: a fresh TLS connection for every request, against keep-alive
    log("==== m4 TLS, every request on a fresh connection")
    S(f"/srv/out/tools/apply.sh {ALL} app=echo auth=none", timeout=900)
    time.sleep(3)
    check(t6, "m4")
    run_load(t6, "m4.settle", ["-c", "32"], dur=4, warm=1)
    log("  ", brief(measure(t6, "m4.keepalive", ["-c", "32"], dur=20)))
    log("  ", brief(measure(t6, "m4.max", ["-c", "32", "-closefrac", "1"], dur=20)))
    log("  ", brief(measure(t6, "m4.r300", ["-rate", "300", "-c", "64", "-closefrac", "1"])))
    # GC share: gctrace lines a second and the time they report, flat out
    log("==== m5 gctrace")
    S(f"/srv/out/tools/apply.sh {ALL} app=echo auth=unsigned gcdebug=1", timeout=900)
    time.sleep(3)
    check(t, "m5")
    run_load(t, "m5.settle", ["-c", "32"], dur=4, warm=1)
    S("docker logs --since 1m bench-caddy-1 >/dev/null 2>&1; true")
    rec = measure(t, "m5.max", ["-c", "32"], dur=20)
    log("  ", brief(rec))
    for p in ("caddy", "auth"):
        out = S(f"docker logs --since 40s bench-{p}-1 2>&1 | grep -E '^gc [0-9]+ @' | tail -400", check=False)
        emit({"label": f"m5.gctrace.{p}", "lines": out.splitlines()[-400:]})
    # Interlock alone, with no Caddy and no TLS, on the server box (so it shares the core with the generator)
    log("==== m6 Interlock alone")
    S(f"/srv/out/tools/apply.sh {ALL} app=echo auth=unsigned", timeout=900)
    time.sleep(3)
    out = S("/srv/out/tools/direct.sh", timeout=200)
    emit({"label": "m6.direct", "out": out})
    log(out[-600:])


def coarse_ladder(t, name, top):
    best = None
    for f in COARSE:
        r = round(top * f / 10) * 10 or 10
        rec = measure(t, f"{name}.ladder{r}", ["-rate", str(r), "-c", "256"], snap=False)
        l = rec["load"]
        ok = l["p99_ms"] < 50 and l["errors"] == 0 and l["non_2xx"] == 0 and l["dropped"] == 0 and l["completed"] >= 0.98 * r * DUR
        log("  ", brief(rec), "PASS" if ok else "fail")
        if ok:
            best = r
            break
    return best


def config(name, desc, args, t, ladder=True):
    """One short diagnostic or variant run: flat out, then a coarse search for the p99 rate."""
    log("====", name, desc, args)
    S(f"/srv/out/tools/apply.sh {args}", timeout=900)
    time.sleep(3)
    check(t, name)
    run_load(t, f"{name}.settle", ["-c", "32"], dur=4, warm=1)
    mx = measure(t, f"{name}.max", ["-c", "32"], dur=20)
    log("  ", brief(mx))
    best = coarse_ladder(t, name, mx["load"]["rps"]) if ladder else None
    emit({"label": f"{name}.summary", "desc": desc, "max_rps": mx["load"]["rps"], "p99_under_50ms_rps": best})


ALL = 'caddy="--encode --log --headers"'


def run_extras(which):
    t = STAGES["s7"]["t"]
    if "dummy" in which:
        config("d1", "dummy forward-auth (trivial Go handler), echo app", f"{ALL} app=echo auth=dummy", t)
        config("d2", "dummy forward-auth, access log off", 'caddy="--encode --headers" app=echo auth=dummy', t)
    if "pool" in which:
        config("v7", "upstream keep-alive 8 idle connections per host", f"{ALL} app=echo auth=unsigned keepalive=8", t)
        config("v8", "literal gateway address in the guards", f"{ALL} app=echo auth=unsigned literal=1", t)
        config("v9", "gateway container limited to 0.5 CPU", f"{ALL} app=echo auth=unsigned authcpus=0.5", t)
    if "transport" in which:
        config("t1", "dummy and echo over unix sockets", f"{ALL} app=echo auth=dummy transport=unix", t)
        config("t2", "dummy and echo on host loopback (diagnostic only)", f"{ALL} app=echo auth=dummy transport=loopback", t)
        config("t3", "dummy and echo over h2c from Caddy", f"{ALL} app=echo auth=dummy h2c=1", t)
    if "logging" in which:
        config("v10", "reduced-field access log", f"{ALL} app=echo auth=unsigned logmode=reduced", t)
        config("v11", "encode minimum_length 2048 (no compression of the 1 KiB body)", f"{ALL} app=echo auth=unsigned encodemin=2048", t)
    if "more" in which:
        run_more(t)
    if "more2" in which:
        run_more2(t)
    if "nginx" in which:
        for nm, arg in (("n1", ""), ("n2", "log")):
            log("==== nginx", nm)
            S(f"/srv/out/tools/nginx.sh {arg}", timeout=300)
            time.sleep(2)
            check(t, nm)
            run_load(t, f"{nm}.settle", ["-c", "32"], dur=4, warm=1)
            mx = measure(t, f"{nm}.max", ["-c", "32"], dur=20)
            log("  ", brief(mx))
            best = coarse_ladder(t, nm, mx["load"]["rps"])
            emit({"label": f"{nm}.summary", "desc": "nginx auth_request " + (arg or "no access log"), "max_rps": mx["load"]["rps"], "p99_under_50ms_rps": best})
        S("docker rm -f wf-nginx wf-auth wf-app >/dev/null 2>&1; true")


def stage_again(k, repeats):
    """Caddy's CPU was first read from its init process, not from Caddy: run the stage again
    for the CPU, context-switch and strace figures (and, for the headline stages, the spread)."""
    d = STAGES[k]
    log("==== again", k)
    S(f"/srv/out/tools/apply.sh {d['apply'] or STAGES['s11']['apply']}", timeout=900)
    time.sleep(3)
    check(d["t"], k)
    run_load(d["t"], f"{k}.rsettle", ["-c", "32"], dur=5, warm=1)
    log("  ", brief(measure(d["t"], f"{k}.max", ["-c", "32"], dur=20)))
    log("  ", brief(measure(d["t"], f"{k}.r300", ["-rate", "300", "-c", "64"])))
    if repeats:
        sm = {}
        for ln in open(RESULTS):
            r = json.loads(ln)
            if r["label"] == f"{k}.summary":
                sm = r
        for i in (2, 3):
            log("  ", brief(measure(d["t"], f"{k}.max{i}", ["-c", "32"], dur=20)))
        ok = sm.get("p99_under_50ms_rps")
        for i in (2, 3):
            if ok:
                log("  ", brief(measure(d["t"], f"{k}.ok{i}", ["-rate", str(ok), "-c", "256"], snap=False)))
    strace_sample(d["t"], k, d["procs"])


def run_again():
    for k in ("s3", "s4", "s5", "s5b", "s6", "s7", "s8", "s9", "s10a", "s10", "s11"):
        stage_again(k, k in ("s6", "s7", "s8", "s10", "s11"))
    d = STAGES["s12"]
    stage_again("s12", True)


def run_vrepeats():
    """Three rounds, each trying every stage 7 variant once in turn, so that a drift in the shared host
    shows up in the baseline and does not get credited to a variant. One 20 s flat-out run each."""
    t = STAGES["s7"]["t"]
    for rnd in (1, 2, 3):
        for vid, desc, extra in VARIANTS:
            c = {"v4": "--encode --headers", "v5": "--log --headers", "v6": "--headers"}.get(vid, PRESET["all"])
            args = f'caddy="{c}" app=echo auth=unsigned {extra or ""}'
            if vid == "v6":
                args += " keepalive=512"
            if vid == "v4" and False:
                continue
            log("==== round", rnd, vid, desc)
            S(f"/srv/out/tools/apply.sh {args}", timeout=900)
            time.sleep(3)
            check(t, vid + "r")
            run_load(t, f"{vid}.r{rnd}settle", ["-c", "32"], dur=4, warm=1)
            log("  ", brief(measure(t, f"{vid}.r{rnd}", ["-c", "32"], dur=20)))
        # the logging variant that deletes the header maps, in the same rounds
        log("==== round", rnd, "v10")
        S(f"/srv/out/tools/apply.sh {ALL} app=echo auth=unsigned logmode=reduced", timeout=900)
        time.sleep(3)
        check(t, "v10r")
        run_load(t, f"v10.r{rnd}settle", ["-c", "32"], dur=4, warm=1)
        log("  ", brief(measure(t, f"v10.r{rnd}", ["-c", "32"], dur=20)))


def run_trepeats():
    """The transport comparison again, two rounds in turn, because the first pass differed by more than the transports did."""
    t = STAGES["s7"]["t"]
    cfgs = [("d1", "auth=dummy"), ("t1", "auth=dummy transport=unix"), ("t2", "auth=dummy transport=loopback"), ("t3", "auth=dummy h2c=1")]
    for rnd in (2, 3):
        for nm, extra in cfgs:
            log("==== tround", rnd, nm)
            S(f"/srv/out/tools/apply.sh {ALL} app=echo {extra}", timeout=900)
            time.sleep(3)
            check(t, nm + "r")
            run_load(t, f"{nm}.r{rnd}settle", ["-c", "32"], dur=4, warm=1)
            log("  ", brief(measure(t, f"{nm}.r{rnd}", ["-c", "32"], dur=20)))


def run_mrepeats():
    """Caddy 2.11.7 against 2.11.9, three rounds in turn, flat out."""
    t = STAGES["s7"]["t"]
    for rnd in (1, 2, 3):
        for nm, ver in (("m1", "2.11.7"), ("m2", "2.11.9")):
            log("==== mround", rnd, nm, ver)
            S(f"/srv/out/tools/apply.sh {ALL} app=echo auth=unsigned caddyver={ver}", timeout=900)
            time.sleep(3)
            check(t, nm + "r")
            run_load(t, f"{nm}.r{rnd}settle", ["-c", "32"], dur=4, warm=1)
            log("  ", brief(measure(t, f"{nm}.r{rnd}", ["-c", "32"], dur=20)))


def run_erepeats():
    """Stage 11 (the HTML page) with and without compression, two rounds in turn: compression is a larger share of Caddy's work on a page than on the 1 KiB echo."""
    t = STAGES["s11"]["t"]
    for rnd in (1, 2):
        for nm, flags in (("e0", "--encode --log --headers"), ("e1", "--log --headers")):
            log("==== eround", rnd, nm, flags)
            S(f'/srv/out/tools/apply.sh caddy="{flags}" app=kit auth=ed assertion=enforce', timeout=900)
            time.sleep(3)
            check(t, nm + "r")
            run_load(t, f"{nm}.r{rnd}settle", ["-c", "32"], dur=4, warm=1)
            log("  ", brief(measure(t, f"{nm}.r{rnd}", ["-c", "32"], dur=20)))


def run_repeats():
    """Two more flat-out runs and two more runs at the stage's p99 rate, for the headline stages."""
    sm = {}
    for ln in open(RESULTS):
        r = json.loads(ln)
        if r["label"].endswith(".summary"):
            sm[r["label"][:-8]] = r
    for k in ("s6", "s7", "s8", "s10", "s11", "s12"):
        d = STAGES[k]
        log("==== repeats", k)
        S(f"/srv/out/tools/apply.sh {d['apply']}", timeout=900)
        time.sleep(3)
        check(d["t"], k + "r")
        run_load(d["t"], f"{k}.rsettle", ["-c", "32"], dur=5, warm=1)
        for i in (2, 3):
            log("  ", brief(measure(d["t"], f"{k}.max{i}", ["-c", "32"], dur=20)))
        ok = sm.get(k, {}).get("p99_under_50ms_rps")
        if ok:
            for i in (2, 3):
                log("  ", brief(measure(d["t"], f"{k}.ok{i}", ["-rate", str(ok), "-c", "256"], snap=False)))


BASELINE = ("s1", "s4", "s6", "s8", "s11")


def run_baseline():
    """The per-release baseline (bench/waterfall/baseline.sh): the native Go control (stage 1), Caddy
    with TLS (4), the production preamble (6), forward-auth with Interlock signing Ed25519 (8) and a
    Circuit page (11), each measured once a round for ROUNDS rounds (1 to 3, default 3). The rounds are
    interleaved, so a drift in the shared host reaches every stage and not just the last. One flat-out
    run of BDUR seconds each, with the server's counters read inside it, so that CPU a request is split
    by process. Records are labelled <stage>.r<round>, which summarise.py and baseline.py read."""
    rounds = max(1, min(3, int(os.environ.get("ROUNDS", "3"))))
    dur = int(os.environ.get("BDUR", "12"))
    for rnd in range(1, rounds + 1):
        for k in BASELINE:
            d = STAGES[k]
            log("==== baseline round", rnd, k)
            if "pre" in d:
                S("systemctl stop wf-echo 2>/dev/null; sleep 1", check=False)
                S(d["pre"], check=False)
            else:
                S(f"/srv/out/tools/apply.sh {d['apply']}", timeout=900)
            time.sleep(3)
            check(d["t"], k)
            run_load(d["t"], f"{k}.r{rnd}settle", ["-c", "32"], dur=4, warm=1)
            log("  ", brief(measure(d["t"], f"{k}.r{rnd}", ["-c", "32"], dur=dur)))


if __name__ == "__main__":
    define()
    what = sys.argv[1]
    if what == "stages":
        names = sys.argv[2:] or ["s1", "s2", "s3", "s4", "s5", "s5b", "s6", "s7", "s8", "s9", "s10a", "s10", "s11", "s12"]
        for n in names:
            run_stage(n)
    elif what == "variants":
        run_variants(sys.argv[2:])
    elif what == "extras":
        run_extras(sys.argv[2:])
    elif what == "erepeats":
        run_erepeats()
    elif what == "mrepeats":
        run_mrepeats()
    elif what == "trepeats":
        run_trepeats()
    elif what == "vrepeats":
        run_vrepeats()
    elif what == "again":
        run_again()
    elif what == "repeats":
        run_repeats()
    elif what == "profiles":
        run_profiles()
    elif what == "baseline":
        run_baseline()
