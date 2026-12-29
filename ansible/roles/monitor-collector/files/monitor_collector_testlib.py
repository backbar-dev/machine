"""Shared helpers for the monitor-collector role's tests (test_monitor_collector_*.py).

Keep this file in the same folder as the tests. It finds the repository from
its own place (ansible/roles/monitor-collector/files/ or scripts/tests/), or
from MONITOR_COLLECTOR_REPO when that is set.

Nothing here runs anything as root, and every ansible-playbook run is either
the role in --check mode or the role's validate.yml (assertions only), so a
broken role cannot write to the machine that runs the tests.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml


def repo_root():
    env = os.environ.get("MONITOR_COLLECTOR_REPO")
    if env:
        return os.path.abspath(env)
    d = os.path.dirname(os.path.abspath(__file__))
    while d != os.path.dirname(d):
        if os.path.isdir(os.path.join(d, "ansible", "roles")) and os.path.isfile(
                os.path.join(d, "scripts", "host", "vps-conformance.py")):
            return d
        d = os.path.dirname(d)
    raise RuntimeError("cannot find the repository; set MONITOR_COLLECTOR_REPO")


ROOT = repo_root()
ROLE = os.path.join(ROOT, "ansible", "roles", "monitor-collector")
UNIT = "backbar-monitor-collector"
BINARY = "/usr/local/sbin/monitor-collector"
CONFIG = "/etc/backbar-monitor/collector.json"
BASE = "/var/lib/backbar-monitor"
PUBLIC = BASE + "/public"
STATE = BASE + "/state"
RUNDIR = "/run/backbar-monitor"


class Loader(yaml.SafeLoader):
    pass


# Ansible's !unsafe and !vault tags: read them as text.
Loader.add_multi_constructor("!", lambda loader, suffix, node: loader.construct_scalar(node)
                             if isinstance(node, yaml.ScalarNode) else None)


def load_yaml(path):
    with open(path, encoding="utf-8") as f:
        return yaml.load(f, Loader=Loader)


def defaults():
    return load_yaml(os.path.join(ROLE, "defaults", "main.yml")) or {}


# ---------------------------------------------------------------- task walking

KEYWORDS = {
    "name", "when", "tags", "register", "become", "become_user", "become_method", "loop",
    "loop_control", "notify", "changed_when", "failed_when", "check_mode", "block", "rescue",
    "always", "vars", "no_log", "ignore_errors", "environment", "delegate_to", "run_once",
    "args", "until", "retries", "delay", "listen", "diff", "any_errors_fatal", "timeout",
    "throttle", "delegate_facts", "module_defaults", "collections", "connection", "debugger",
    "ignore_unreachable", "local_action", "poll", "async",
}

# Modules that change the host. A task with one of these must not run while
# the collector is switched off, except the systemd task that stops and
# disables the timer.
WRITERS = {
    "get_url", "copy", "template", "file", "unarchive", "lineinfile", "blockinfile",
    "replace", "assemble", "command", "shell", "raw", "script", "systemd", "systemd_service",
    "service", "uri", "apt", "package", "user", "group", "mount", "cron", "tempfile",
}


def short(module):
    for p in ("ansible.builtin.", "ansible.legacy.", "ansible.posix.", "community.general."):
        if module.startswith(p):
            return module[len(p):]
    return module


def module_of(task):
    for k in task:
        if k not in KEYWORDS and not k.startswith("with_"):
            return k
    return None


def args_of(task):
    m = module_of(task)
    a = task.get(m) if m else None
    if isinstance(a, dict):
        out = dict(a)
    elif isinstance(a, str):
        out = {"_raw": a}
    else:
        out = {}
    if isinstance(task.get("args"), dict):
        out.update(task["args"])
    return out


def whens(task):
    w = task.get("when")
    if w is None:
        return []
    if isinstance(w, list):
        return [str(x) for x in w]
    return [str(w)]


def flatten(path=None, inherited=(), seen=None):
    """Every task in the role, with the 'when' conditions it inherits from
    blocks and imports. Follows import_tasks/include_tasks inside the role."""
    path = path or os.path.join(ROLE, "tasks", "main.yml")
    seen = seen if seen is not None else set()
    if path in seen:
        return []
    seen.add(path)
    out = []

    def walk(items, inh):
        for t in items or []:
            if not isinstance(t, dict):
                continue
            w = list(inh) + whens(t)
            if "block" in t:
                for k in ("block", "rescue", "always"):
                    walk(t.get(k), w)
                continue
            m = short(module_of(t) or "")
            if m in ("import_tasks", "include_tasks"):
                a = args_of(t)
                target = a.get("file") or a.get("_raw") or ""
                target = os.path.join(os.path.dirname(path), target)
                out.append({"task": t, "module": m, "args": a, "when": w, "file": path})
                if os.path.isfile(target):
                    out.extend(flatten(target, w, seen))
                continue
            if m == "include_role" and args_of(t).get("name") == "systemd-unit":
                # A call to the shared unit task reads as the systemd task it makes.
                call = {k[len("systemd_unit_"):]: v for k, v in (t.get("vars") or {}).items()
                        if k.startswith("systemd_unit_")}
                out.append({"task": t, "module": "systemd", "args": call, "when": w, "file": path,
                            "shared": True})
                continue
            out.append({"task": t, "module": m, "args": args_of(t), "when": w, "file": path})

    walk(load_yaml(path), list(inherited))
    return out


ENABLED = re.compile(r"\bmonitor_collector_enabled\b")
NEGATED = re.compile(r"\bnot\s*\(?\s*monitor_collector_enabled\b|monitor_collector_enabled[^\n]*?(==|is)\s*(false|False|not\b)")


def guarded_on(conditions):
    """True when the conditions hold only while the collector is switched on."""
    return any(ENABLED.search(c) and not NEGATED.search(c) for c in conditions)


def guarded_off(conditions):
    return any(ENABLED.search(c) and NEGATED.search(c) for c in conditions)


def tasks_with_end_role():
    """Tasks after a top-level meta end_role/end_host that runs while off are
    reached only while the collector is on."""
    rows = flatten()
    for i, r in enumerate(rows):
        if r["module"] == "meta" and str(r["args"].get("_raw", r["args"].get("free_form", ""))).strip() in (
                "end_role", "end_host", "end_play") and guarded_off(r["when"]):
            return rows[:i], rows[i + 1:]
    return rows, []


def mode_value(v):
    """'0600', 0600 read as YAML 1.1 octal (384), or '600' -> 0o600."""
    if isinstance(v, int):
        return v
    s = str(v).strip().strip('"').strip("'")
    if re.fullmatch(r"0?[0-7]{3,4}", s):
        return int(s, 8)
    return None


# ------------------------------------------------------------ ansible-playbook

CALLBACK = r'''
import json, os
from ansible.plugins.callback import CallbackBase


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "aggregate"
    CALLBACK_NAME = "mc_record"
    CALLBACK_NEEDS_ENABLED = True

    def __init__(self):
        super().__init__()
        self.rows = []

    def _add(self, r, status):
        res = r._result if isinstance(r._result, dict) else {}
        self.rows.append({
            "host": r._host.get_name(), "task": r._task.get_name(),
            "action": r._task.action, "status": status,
            "changed": bool(res.get("changed")),
            "msg": str(res.get("msg", ""))[:2000],
        })

    def v2_runner_on_ok(self, r):
        self._add(r, "ok")

    def v2_runner_on_failed(self, r, ignore_errors=False):
        self._add(r, "ignored" if ignore_errors else "failed")

    def v2_runner_on_skipped(self, r):
        self._add(r, "skipped")

    def v2_runner_on_unreachable(self, r):
        self._add(r, "unreachable")

    def v2_playbook_on_stats(self, stats):
        with open(os.environ["MC_RECORD"], "w") as f:
            json.dump(self.rows, f)
'''


def ansible_playbook():
    exe = shutil.which("ansible-playbook")
    if exe:
        return exe
    if os.environ.get("CI"):
        raise AssertionError("ansible-playbook is required in CI: run this test in the job that installs ansible-core")
    raise unittest.SkipTest("ansible-playbook is not installed")


def run_playbook(playbook, inventory, extra=None, check=False, roles_path=None):
    """Run a playbook against a YAML inventory on localhost (connection local,
    no become). Returns (returncode, rows, log, tmpdir)."""
    exe = ansible_playbook()
    tmp = tempfile.mkdtemp(prefix="mc-test-")
    os.makedirs(os.path.join(tmp, "cb"))
    with open(os.path.join(tmp, "cb", "mc_record.py"), "w") as f:
        f.write(CALLBACK)
    with open(os.path.join(tmp, "play.yml"), "w") as f:
        f.write(playbook)
    with open(os.path.join(tmp, "inv.yml"), "w") as f:
        json.dump(inventory, f)
    cmd = [exe, "-i", os.path.join(tmp, "inv.yml"), os.path.join(tmp, "play.yml")]
    if extra:
        with open(os.path.join(tmp, "extra.json"), "w") as f:
            json.dump(extra, f)
        cmd += ["-e", "@" + os.path.join(tmp, "extra.json")]
    if check:
        cmd.append("--check")
    env = dict(os.environ,
               MC_RECORD=os.path.join(tmp, "record.json"),
               ANSIBLE_CALLBACK_PLUGINS=os.path.join(tmp, "cb"),
               ANSIBLE_CALLBACKS_ENABLED="mc_record",
               ANSIBLE_ROLES_PATH=roles_path or os.path.join(ROOT, "ansible", "roles"),
               ANSIBLE_LOCALHOST_WARNING="False",
               ANSIBLE_INVENTORY_UNPARSED_WARNING="False",
               ANSIBLE_RETRY_FILES_ENABLED="False",
               ANSIBLE_BECOME_ASK_PASS="False",
               ANSIBLE_CONFIG=os.path.join(tmp, "none.cfg"),
               ANSIBLE_NOCOLOR="1")
    p = subprocess.run(cmd, cwd=tmp, env=env, capture_output=True, text=True, timeout=600)
    rows = []
    if os.path.exists(env["MC_RECORD"]):
        with open(env["MC_RECORD"]) as f:
            rows = json.load(f)
    return p.returncode, rows, p.stdout + p.stderr, tmp


def local_host(**hostvars):
    return dict({"ansible_connection": "local", "ansible_python_interpreter": sys.executable}, **hostvars)


# -------------------------------------------- the collector's own config rules
#
# A mirror of backbar-dev/monitor-collector internal/config/config.go (v0.2.0,
# 06947f9): Load decodes with DisallowUnknownFields, then validate(). When
# MONITOR_COLLECTOR_SRC points at a checkout of the collector, the config test
# also checks this mirror against the Go source, so the two cannot drift
# without a failing test.

NAME_RE = r"^[a-z][a-z0-9-]{0,39}$"
LABEL_RE = r"^[A-Za-z][A-Za-z0-9 ,()-]{0,59}$"
SUITE_RE = r"^[a-z][a-z0-9-]{0,39}$"
HOST_RE = r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"
TARGET_CLASSES = {"live demo host", "live host", "fresh test VM", "CI build", "deployed synthetic smoke test"}
SCHEMA = "backbar.monitor.collector-config/1"

KEYS = {
    "Config": {"schema": str, "out_dir": str, "state_dir": str, "target_class": str,
               "sample_interval_seconds": int, "keep_snapshots": int, "compose_project": str,
               "apps": list, "disks": list, "backups": list, "generic_accounts": list,
               "sources": dict, "publish": dict, "traffic": dict, "settings": dict},
    "App": {"name": str, "title": str, "services": list, "hosts": list,
            "purpose": str, "backup": dict, "identity": dict},
    "Disk": {"label": str, "path": str},
    "Backup": {"service": str, "limit_hours": int},
    "XCCDF": {"suite": str, "dir": str, "target_class": str, "expected": str, "tailoring": str,
              "rule_map": str, "exception_groups": str, "arch": str},
    "Sources": {"proc_root": str, "cgroup_root": str, "docker_root": str, "conformance": str,
                "xccdf": list, "live_state": str, "live_state_target_class": str,
                "deploy_history": str, "deploy_journal": str, "site_applied": str,
                "backup_stamps": str, "passwd_file": str, "machine_id": str, "records_dir": str, "external_records_dir": str,
                "job_results": str, "interventions": str, "caddy_access_log": str,
                "catalogue": str, "gateway_checks": str},
    "Traffic": {"low_volume_threshold": int},
    "Publish": {"backup_age": bool, "release_ids": bool, "details": bool},
}


def _shape(obj, struct, where, errors):
    if not isinstance(obj, dict):
        errors.append(f"{where}: not an object")
        return
    allowed = KEYS[struct]
    for k, v in obj.items():
        if k not in allowed:
            errors.append(f"{where}: unknown field {k!r} (the collector decodes with DisallowUnknownFields)")
            continue
        want = allowed[k]
        if v is None:
            continue
        if want is int and (isinstance(v, bool) or not isinstance(v, int)):
            errors.append(f"{where}.{k}: {v!r} is not an integer")
        elif want is bool and not isinstance(v, bool):
            errors.append(f"{where}.{k}: {v!r} is not true or false")
        elif want in (str, list, dict) and not isinstance(v, want):
            errors.append(f"{where}.{k}: {v!r} is not a {want.__name__}")


def collector_errors(c):
    """What the collector's Load would refuse, as a list of messages."""
    e = []
    _shape(c, "Config", "config", e)
    if e:
        return e
    for i, a in enumerate(c.get("apps") or []):
        _shape(a, "App", f"apps[{i}]", e)
    for i, d in enumerate(c.get("disks") or []):
        _shape(d, "Disk", f"disks[{i}]", e)
    for i, b in enumerate(c.get("backups") or []):
        _shape(b, "Backup", f"backups[{i}]", e)
    _shape(c.get("sources") or {}, "Sources", "sources", e)
    for i, x in enumerate((c.get("sources") or {}).get("xccdf") or []):
        _shape(x, "XCCDF", f"sources.xccdf[{i}]", e)
    _shape(c.get("publish") or {}, "Publish", "publish", e)
    _shape(c.get("traffic") or {}, "Traffic", "traffic", e)
    for i, g in enumerate(c.get("generic_accounts") or []):
        if not isinstance(g, str):
            e.append(f"generic_accounts[{i}]: not a string")
    if e:
        return e
    if c.get("schema") != SCHEMA:
        e.append("schema")
    if not c.get("out_dir") or not c.get("state_dir"):
        e.append("out_dir and state_dir are required")
    if c.get("target_class") not in TARGET_CLASSES:
        e.append(f"target_class {c.get('target_class')!r}")
    ks = c.get("keep_snapshots") or 5
    if ks < 2 or ks > 50:
        e.append("keep_snapshots must be 2 to 50")
    si = c.get("sample_interval_seconds") or 0
    if si < 10 or si > 3600:
        e.append("sample_interval_seconds must be 10 to 3600")
    apps, disks, backups = c.get("apps") or [], c.get("disks") or [], c.get("backups") or []
    xccdf = (c.get("sources") or {}).get("xccdf") or []
    if len(apps) > 50 or len(disks) > 8 or len(backups) > 50 or len(xccdf) > 4:
        e.append("too many apps, disks, backups or scan sources")
    seen = set()
    for a in apps:
        n, t = a.get("name") or "", a.get("title") or ""
        if not re.match(NAME_RE, n) or not re.match(LABEL_RE, t) or n in seen:
            e.append(f"app {n!r}: needs a unique lower-case name and a plain title (title {t!r})")
        seen.add(n)
        for s in a.get("services") or []:
            if not isinstance(s, str) or not re.match(NAME_RE, s):
                e.append(f"app {n}: service {s!r}")
        hosts = a.get("hosts") or []
        if len(hosts) > 10:
            e.append(f"app {n}: more than 10 hosts")
        for h in hosts:
            if not isinstance(h, str) or not re.match(HOST_RE, h):
                e.append(f"app {n}: host {h!r}")
    for d in disks:
        if not re.match(LABEL_RE, d.get("label") or "") or not d.get("path"):
            e.append(f"disk {d!r}")
    for b in backups:
        if not re.match(NAME_RE, b.get("service") or "") or (b.get("limit_hours") or 0) < 1:
            e.append(f"backup {b!r}")
    for x in xccdf:
        if not re.match(SUITE_RE, x.get("suite") or "") or x.get("target_class") not in TARGET_CLASSES or not x.get("dir"):
            e.append(f"xccdf {x!r}")
    t = (c.get("traffic") or {}).get("low_volume_threshold") or 0
    if t != 0 and t < 5:
        e.append("traffic.low_volume_threshold must be 0 or at least 5")
    lstc = (c.get("sources") or {}).get("live_state_target_class") or c.get("target_class")
    if lstc not in TARGET_CLASSES:
        e.append("live_state_target_class")
    return e
