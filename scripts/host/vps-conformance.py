#!/usr/bin/env python3
"""vps-conformance: check the host against what the scaffold says it should run.

Run as root by /usr/local/sbin/vps-conformance, which starts this file from
the deployed release's scaffold, so the expectations are always the deployed
scaffold's even while the host layer is behind it. See
docs/12-applying-scaffold-updates.md.

    vps-conformance.py --scaffold DIR [--release DIR] [--json] [--notify]

The expectations are ansible/host-expectations.tsv: one line per timer, with
the condition under which the server should have it and how recently it must
have fired. Conditions on inventory variables are read from the server repo's
tracked inventory (ansible/inventory.yml in the release) through the pinned
ansible-inventory; without an inventory such a timer is checked only if it is
installed. For each expected timer the check asks systemd whether it is
installed, enabled and active, whether its service's last run succeeded, and
how long ago it last fired. It also checks that the scaffold the last site play
applied is the one deployed.

--json prints the result as JSON. --notify sends one ntfy alert when anything
fails, writes the result to /var/lib/vps-conformance/ (last.json, and a
one-line summary the weekly digest reads) and always exits 0, so the unit's
own failure hook does not alert twice. Without --notify the exit status is 1
when anything fails.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time

STATE_DIR = "/var/lib/vps-conformance"
APPLIED = "/var/lib/vps-site-applied"
HOST_APPLY_ENV = "/etc/vps-scaffold/host-apply.env"
GUARD_DIR = os.environ.get("VPS_CONFORMANCE_GUARD_DIR", "/var/lib/vps-access-guard")
VENV = "/usr/local/lib/vps-ansible/current"
NOTIFY = "/usr/local/bin/vps-notify"
UNIT = re.compile(r"^[A-Za-z0-9_.@-]+\.timer$")
AGE = re.compile(r"^(\d+)(min|h|d)$")
COND = re.compile(r"^(!?)(?:(always)|(release-tree)|var:([a-z_][a-z0-9_]*)(?::(true|false))?|file:(/[^\s&]*))$")
FALSY = {"", "false", "no", "off", "0", "none"}
# Files whose presence means the box makes no scheduled backups (docs/09,
# "Drills and rebuilds before cutover"). The report names each one that
# exists, so a production box carrying one is noticed.
MARKERS = {
    "/etc/vps-scaffold/drill-box": "this box is set up as a drill box: it makes no scheduled backups and its containers have no outbound access",
    "/etc/vps-scaffold/backup-timers-off": "the backup timers are switched off",
}


def access_guard_row(now: float) -> dict | None:
    """The access guard's last outcome (vps-access-guard, docs/12): a failure
    while the last host apply was reverted, or while a snapshot has stayed
    armed past its deadline. None on a box where the guard has never run."""
    def load(name):
        try:
            with open(os.path.join(GUARD_DIR, name), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    state, last = load("state.json"), load("last.json")
    if state and now > float(state.get("deadline", 0)) + 600:
        return {"timer": "access guard", "status": "fail",
                "detail": f"a host apply armed the guard at {time.strftime('%FT%TZ', time.gmtime(state.get('armed_at', 0)))} and neither disarmed nor reverted it"}
    if last and last.get("outcome") == "reverted":
        failed = ", ".join(last.get("failed", [])) or last.get("reason", "unknown")
        return {"timer": "access guard", "status": "fail",
                "detail": f"the host apply at {time.strftime('%FT%TZ', time.gmtime(last.get('at', 0)))} was reverted to protect access ({failed}); a later successful apply clears this"}
    if last:
        return {"timer": "access guard", "status": "ok",
                "detail": f"the last host apply proved access at {time.strftime('%FT%TZ', time.gmtime(last.get('at', 0)))}"}
    return None


def parse_age(text: str) -> int | None:
    if text == "-":
        return None
    m = AGE.match(text)
    if not m:
        raise ValueError(f"max_age '{text}' is not like 30min, 2h or 8d")
    return int(m.group(1)) * {"min": 60, "h": 3600, "d": 86400}[m.group(2)]


def load_table(path: str) -> tuple[list[dict], dict[str, str]]:
    rows, exempt = [], {}
    with open(path, encoding="utf-8") as f:
        for n, raw in enumerate(f, 1):
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            parts = line.split()
            if parts[0] == "exempt":
                if len(parts) < 3 or not UNIT.match(parts[1]):
                    raise ValueError(f"{path} line {n}: 'exempt TIMER REASON'")
                exempt[parts[1]] = " ".join(parts[2:])
                continue
            if len(parts) != 3 or not UNIT.match(parts[0]):
                raise ValueError(f"{path} line {n}: expected 'TIMER WHEN MAX_AGE'")
            conds = parts[1].split("&")
            for c in conds:
                if not COND.match(c):
                    raise ValueError(f"{path} line {n}: condition '{c}' is not understood")
            rows.append({"timer": parts[0], "when": conds, "max_age": parse_age(parts[2])})
    return rows, exempt


def truthy(v) -> bool:
    if isinstance(v, bool):
        return v
    if v is None:
        return False
    if isinstance(v, (int, float)):
        return v != 0
    return str(v).strip().lower() not in FALSY


def setting(name: str) -> str:
    try:
        with open(HOST_APPLY_ENV, encoding="utf-8") as f:
            for line in f:
                if line.startswith(name + "="):
                    return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return ""


def inventory_vars(release: str | None) -> dict | None:
    """The tracked inventory's variables for this host, or None."""
    if not release:
        return None
    inv = os.path.join(release, "ansible", "inventory.yml")
    host = setting("HOST_APPLY_INVENTORY_HOST")
    tool = os.path.join(VENV, "bin", "ansible-inventory")
    if not (os.path.isfile(inv) and re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", host) and os.access(tool, os.X_OK)):
        return None
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "ANSIBLE_NOCOLOR": "1",
           "ANSIBLE_COLLECTIONS_PATH": os.path.join(os.path.realpath(VENV), "collections"),
           "ANSIBLE_HOME": os.path.join(STATE_DIR, "ansible"), "ANSIBLE_INVENTORY_ENABLED": "yaml"}
    try:
        p = subprocess.run([tool, "-i", inv, "--host", host], env=env, cwd="/",
                           capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode != 0:
        return None
    try:
        return json.loads(p.stdout)
    except ValueError:
        return None


def holds(cond: str, inv: dict | None, release_tree: bool) -> bool | None:
    """True or False, or None when it cannot be decided (no inventory)."""
    m = COND.match(cond)
    neg, always, rtree, var, default, path = m.groups()
    if always:
        r = True
    elif rtree:
        r = release_tree
    elif path:
        r = os.path.exists(path)
    else:
        if inv is None:
            return None
        r = truthy(inv[var]) if var in inv else (default == "true")
    return (not r) if neg else r


def show(unit: str, *props: str) -> dict[str, str]:
    p = subprocess.run(["systemctl", "show", unit, *(f"--property={x}" for x in props)],
                       capture_output=True, text=True)
    out = {}
    for line in p.stdout.splitlines():
        k, _, v = line.partition("=")
        out[k] = v
    return out


def last_trigger_age(props: dict[str, str], now: float) -> int | None:
    v = props.get("LastTriggerUSec", "")
    if not v or v in ("0", "n/a"):
        return None
    p = subprocess.run(["date", "-d", v, "+%s"], capture_output=True, text=True)
    try:
        return int(now - int(p.stdout.strip()))
    except ValueError:
        return None


def fmt_age(s: int) -> str:
    if s < 5400:
        return f"{s // 60} min"
    if s < 172800:
        return f"{s // 3600} h"
    return f"{s // 86400} d"


def check(scaffold: str, release: str | None) -> dict:
    rows, _ = load_table(os.path.join(scaffold, "ansible", "host-expectations.tsv"))
    release_tree = os.path.islink("/opt/deploy")
    inv = inventory_vars(release)
    now = time.time()
    results = []
    for row in rows:
        decided = [holds(c, inv, release_tree) for c in row["when"]]
        unit = row["timer"]
        svc = unit[: -len(".timer")] + ".service"
        t = show(unit, "LoadState", "UnitFileState", "ActiveState", "LastTriggerUSec")
        installed = t.get("LoadState") == "loaded"
        if False in decided:
            continue
        if None in decided and not installed:
            continue  # cannot tell whether it is expected, and it is absent
        r = {"timer": unit, "status": "ok", "detail": ""}
        problems, notes = [], []
        if not installed:
            problems.append("not installed")
        else:
            if t.get("UnitFileState") not in ("enabled", "static", "enabled-runtime"):
                problems.append(f"not enabled ({t.get('UnitFileState') or 'unknown'})")
            if t.get("ActiveState") != "active":
                problems.append(f"not active ({t.get('ActiveState') or 'unknown'})")
            s = show(svc, "Result", "ActiveState")
            if s.get("Result") == "exec-condition":
                # The unit's own condition skipped the run, as the hourly backup
                # does while another long job holds the lock. A job that keeps
                # being skipped has no success, which vps-job-freshness reports.
                notes.append("its last run was skipped by the job's own condition")
            elif s.get("Result") not in ("", "success"):
                problems.append(f"its last run ended with {s.get('Result')}")
            age = last_trigger_age(t, now)
            if age is None:
                notes.append("has not fired yet")
            else:
                notes.append(f"last fired {fmt_age(age)} ago")
                if row["max_age"] is not None and age > row["max_age"]:
                    problems.append(f"last fired {fmt_age(age)} ago, more than {fmt_age(row['max_age'])}")
        if problems:
            r["status"] = "fail"
            r["detail"] = "; ".join(problems)
        else:
            r["detail"] = "; ".join(notes)
        results.append(r)

    # The host layer against the deployed scaffold.
    deployed = ""
    if release:
        try:
            with open(os.path.join(release, ".release"), encoding="utf-8") as f:
                for line in f:
                    if line.startswith("scaffold="):
                        deployed = line.split("=", 1)[1].strip()
        except OSError:
            pass
    try:
        applied = open(APPLIED, encoding="utf-8").read().strip()
    except OSError:
        applied = ""
    if deployed:
        ok = applied == deployed
        results.append({"timer": "host layer", "status": "ok" if ok else "fail",
                        "detail": f"applied {applied[:7] or 'nothing'}, deployed {deployed[:7]}"})
    guard = access_guard_row(now)
    if guard:
        results.append(guard)
    failures = [r for r in results if r["status"] == "fail"]
    return {
        "checked": len(results),
        "failed": len(failures),
        "inventory": inv is not None,
        "markers": [m for m in MARKERS if os.path.exists(m)],
        "results": results,
        "time": int(now),
    }


def human(report: dict) -> str:
    lines = []
    for r in report["results"]:
        mark = "ok  " if r["status"] == "ok" else "FAIL"
        lines.append(f"{mark} {r['timer']}: {r['detail']}" if r["detail"] else f"{mark} {r['timer']}")
    lines.append("")
    for m in report.get("markers", []):
        lines.append(f"{m} exists, so {MARKERS[m]}. If this is a production server, run the site play with vps_drill_box=false and backup_timers_enabled=true.")
    if not report["inventory"]:
        lines.append("The tracked inventory could not be read, so a timer whose condition is an inventory variable was checked only if installed.")
    lines.append(summary(report))
    return "\n".join(lines)


def summary(report: dict) -> str:
    if report["failed"]:
        return f"Conformance: {report['failed']} of {report['checked']} checks failed."
    return f"Conformance: all {report['checked']} checks passed."


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Check the host against the scaffold's expectations.")
    ap.add_argument("--scaffold", required=True)
    ap.add_argument("--release", default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--notify", action="store_true")
    args = ap.parse_args(argv)
    report = check(args.scaffold, args.release)
    text = human(report)
    print(json.dumps(report, indent=1) if args.json else text)
    if not args.notify:
        return 1 if report["failed"] else 0
    try:
        os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
        with open(os.path.join(STATE_DIR, "last.json"), "w", encoding="utf-8") as f:
            json.dump(report, f)
        with open(os.path.join(STATE_DIR, "summary"), "w", encoding="utf-8") as f:
            f.write(summary(report) + "\n")
    except OSError as e:
        print(f"vps-conformance: could not record the result ({e.strerror})", file=sys.stderr)
    if report["failed"] and os.access(NOTIFY, os.X_OK):
        failed = "\n".join(f"{r['timer']}: {r['detail']}" for r in report["results"] if r["status"] == "fail")
        subprocess.run([NOTIFY, "Conformance check failed",
                        f"{summary(report)}\n\n{failed}\n\nThe full report: sudo vps-conformance", "high", "warning"],
                       check=False)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
