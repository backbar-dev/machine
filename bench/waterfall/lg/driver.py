#!/usr/bin/env python3
"""The waterfall's driver. Runs on the load-generator box, drives the server
under test over SSH, and writes one JSON object a line to RESULTS.

  driver.py baseline     the per-release baseline: five stages in interleaved rounds

Environment: SUT (its address), KEY (the SSH key), RESULTS (default
/root/results.jsonl). Nothing here changes anything but the server under
test, which is disposable.
"""
import json
import os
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

    def __init__(self, port, tls, path="/", cookies=False):
        self.port, self.tls, self.path, self.cookies = port, tls, path, cookies

    def args(self):
        a = ["/root/wfload", "-addr", f"{SUT}:{self.port}", "-host", HOST, "-path", self.path, "-method", "GET"]
        if self.tls:
            a += ["-tls", "-sni", HOST]
        if self.cookies:
            a += ["-cookies", "/root/tokens.txt", "-cookie-name", COOKIE]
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


PRODUCTION = 'caddy="--encode --log --headers"'
STAGES = {
    # stage 1 runs outside the compose stack
    "s1": dict(pre="docker compose -f /srv/bench/docker-compose.yml down -t 5 >/dev/null 2>&1; pkill -x echo; docker rm -f wf-echo2 >/dev/null 2>&1; "
                   "systemd-run --quiet --unit=wf-echo --collect -E LISTEN_ADDR=:8081 /srv/out/echo; sleep 2", t=Target(8081, False)),
    "s4": dict(apply='caddy="" app=echo auth=none', t=Target(443, True)),
    "s6": dict(apply=f"{PRODUCTION} app=echo auth=none", t=Target(443, True)),
    "s8": dict(apply=f"{PRODUCTION} app=echo auth=ed", t=Target(443, True, "/bench", cookies=True)),
    "s11": dict(apply=f"{PRODUCTION} app=kit auth=ed assertion=enforce", t=Target(443, True, "/notes", cookies=True)),
}


def run_baseline():
    """The per-release baseline (bench/waterfall/baseline.sh): the native Go control (stage 1), Caddy
    with TLS (4), the production preamble (6), forward-auth with Interlock signing Ed25519 (8) and a
    Circuit page (11), each measured once a round for ROUNDS rounds (1 to 3, default 3). The rounds are
    interleaved, so a drift in the shared host reaches every stage and not just the last. One flat-out
    run of BDUR seconds each, with the server's counters read inside it, so that CPU a request is split
    by process. Records are labelled <stage>.r<round>, which baseline.py reads."""
    rounds = max(1, min(3, int(os.environ.get("ROUNDS", "3"))))
    dur = int(os.environ.get("BDUR", "12"))
    for rnd in range(1, rounds + 1):
        for k, d in STAGES.items():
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
    if sys.argv[1:] != ["baseline"]:
        sys.exit("usage: driver.py baseline")
    run_baseline()
