#!/usr/bin/env python3
"""preflight-asserts.py -- run the plays' own assert and fail tasks against an
inventory, without connecting to the server.

Bootstrap and the site play refuse an inventory at the task that checks it:
trial 6 lost nine minutes of image verification before bootstrap refused a
missing deploy_admin_public_key. A list of the variables those tasks read,
written by hand, would drift from the plays. This script reads the plays
instead. For each play file it follows import_playbook, roles (with their
dependencies), include_role, import_role, include_tasks and import_tasks,
collects every ansible.builtin.assert and ansible.builtin.fail task (with the
conditions of the blocks, roles and includes around it), and writes them into
one generated playbook that runs on this computer (ansible_connection=local),
with the inventory's own variables, the roles' defaults beneath them and the
plays' own variables above them, as in a real run. A task whose condition
cannot be evaluated here, because it needs a fact or a result from the server,
is left to the real run. A task that fails with its own message is a fault in
the inventory, and that message is printed.

    preflight-asserts.py --inventory FILE --host ALIAS [--config CFG] PLAY...
        Print lines in the preflight's protocol: "OK ..." and "FAIL ...".
    preflight-asserts.py --list PLAY...
        Print the generated playbook's tasks, one a line, and exit.

No value is printed: only the plays' own messages, which name variables.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile

import yaml

ASSERT = ("assert", "ansible.builtin.assert")
FAIL = ("fail", "ansible.builtin.fail")
INCLUDE_TASKS = ("include_tasks", "import_tasks", "ansible.builtin.include_tasks", "ansible.builtin.import_tasks")
INCLUDE_ROLE = ("include_role", "import_role", "ansible.builtin.include_role", "ansible.builtin.import_role")
# A condition that could not be evaluated on this laptop, as opposed to an
# assertion that failed with its own message.
UNEVALUABLE = re.compile(
    r"^(The conditional check|The task includes an option with an undefined variable|"
    r"Error while resolving value|template error while templating|Unable to look up|"
    r"Unexpected templating type error|.*(is undefined|has no attribute|object has no element))",
    re.S,
)


# What would run a command or read from outside the repository. A task whose
# text uses a lookup is not evaluated here, and a variable whose value runs a
# command is not defined here, so a condition that needs it is left to the run.
LOOKUP = re.compile(r"\blookup\s*\(|\bquery\s*\(|\bq\s*\(|\bpipe\b")
RUNS_COMMAND = re.compile(r"\bquery\s*\(|\bq\s*\(|\bpipe\b")
STRIPPED = ("tags", "delegate_to", "become", "become_user", "ignore_errors", "register", "notify", "when",
            "loop", "vars", "environment", "loop_control", "until", "retries", "delay")


def uses_lookup(task, whens, rx=LOOKUP):
    """True when the task's text, other than its name, or any condition around it uses a lookup."""
    body = {k: v for k, v in task.items() if k != "name"}
    return bool(rx.search(json.dumps([body, whens], default=str)))


def safe_vars(d):
    """The variables that do not run a command."""
    return {k: v for k, v in (d or {}).items() if not RUNS_COMMAND.search(json.dumps(v, default=str))}


def load(path):
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def as_list(x):
    if x is None:
        return []
    return x if isinstance(x, list) else [x]


class Collector:
    def __init__(self, roots):
        self.roots = roots
        self.tasks = []        # (source file, task dict, accumulated when)
        self.defaults = {}
        self.role_vars = {}
        self.seen_roles = set()

    def role_dir(self, name):
        for r in self.roots:
            d = os.path.join(r, name)
            if os.path.isdir(d):
                return d
        return None

    def add_role(self, name, when, params=None, tasks_from="main.yml"):
        d = self.role_dir(name)
        if d is None:
            return
        key = (name, tasks_from, json.dumps(when, sort_keys=True, default=str))
        if key in self.seen_roles:
            return
        self.seen_roles.add(key)
        meta = os.path.join(d, "meta", "main.yml")
        if os.path.isfile(meta):
            for dep in as_list((load(meta) or {}).get("dependencies")):
                self.add_role(dep if isinstance(dep, str) else dep.get("role") or dep.get("name"), when)
        for sub, target in (("defaults", self.defaults), ("vars", self.role_vars)):
            f = os.path.join(d, sub, "main.yml")
            if os.path.isfile(f):
                target.update(load(f) or {})
        if params:
            self.role_vars.update(params)
        self.add_task_file(os.path.join(d, "tasks", tasks_from), when)

    def add_task_file(self, path, when):
        if not os.path.isfile(path):
            return
        self.add_tasks(load(path), when, path, os.path.dirname(path))

    def add_tasks(self, tasks, when, src, tasks_dir):
        for t in as_list(tasks):
            if not isinstance(t, dict):
                continue
            w = when + as_list(t.get("when"))
            if "block" in t:
                self.add_tasks(t["block"], w, src, tasks_dir)
                continue
            if any(k in t for k in ASSERT + FAIL):
                self.tasks.append((src, t, w))
                continue
            for k in INCLUDE_TASKS:
                if k in t:
                    arg = t[k]
                    name = arg.get("file") if isinstance(arg, dict) else arg
                    if isinstance(name, str) and "{{" not in name:
                        self.add_task_file(os.path.join(tasks_dir, name), w)
            for k in INCLUDE_ROLE:
                if k in t:
                    arg = t[k]
                    name = arg.get("name") if isinstance(arg, dict) else arg
                    part = arg.get("tasks_from", "main.yml") if isinstance(arg, dict) else "main.yml"
                    if isinstance(name, str) and "{{" not in name:
                        self.add_role(name, w, tasks_from=part if part.endswith((".yml", ".yaml")) else part + ".yml")

    def add_play(self, play, src):
        for k in ("pre_tasks", "tasks", "post_tasks"):
            self.add_tasks(play.get(k), [], src, os.path.dirname(src))
        for r in as_list(play.get("roles")):
            if isinstance(r, str):
                self.add_role(r, [])
            elif isinstance(r, dict):
                name = r.get("role") or r.get("name")
                params = {k: v for k, v in r.items() if k not in ("role", "name", "tags", "when")}
                self.add_role(name, as_list(r.get("when")), params)


def plays_of(path, seen=None):
    """The plays of a playbook file, following import_playbook."""
    seen = seen or set()
    path = os.path.normpath(path)
    if path in seen:
        return
    seen.add(path)
    for item in as_list(load(path)):
        if not isinstance(item, dict):
            continue
        imp = item.get("import_playbook") or item.get("ansible.builtin.import_playbook")
        if imp:
            yield from plays_of(os.path.join(os.path.dirname(path), imp), seen)
        else:
            yield path, item


def build(play_files, roots, stats):
    """Return (generated plays, task names). Each generated play has its
    tasks and the roles' defaults for them, as a synthetic role, so that the
    defaults sit beneath every inventory variable, as role defaults do."""
    plays, names = [], []
    for pf in play_files:
        for src, play in plays_of(pf):
            c = Collector(roots + [os.path.join(os.path.dirname(src), "roles")])
            c.add_play(play, src)
            if not c.tasks:
                continue
            tasks = []
            for tsrc, task, when in c.tasks:
                if uses_lookup(task, when):
                    stats["not_checked"] += 1
                    continue
                inner = {k: v for k, v in task.items()
                         if k not in STRIPPED and not k.startswith("with_")}
                inner["when"] = as_list(task.get("when"))
                if not inner["when"]:
                    del inner["when"]
                label = "%s: %s" % (os.path.relpath(tsrc), task.get("name", "an unnamed task"))
                names.append(label)
                outer_when = [w for w in when if w not in as_list(task.get("when"))]
                block = {
                    "name": label,
                    "block": [inner],
                    "rescue": [{
                        "name": "report",
                        "ansible.builtin.debug": {"msg": "PFRESULT\x1f%s\x1f{{ (ansible_failed_result.msg | default('')) | string }}" % label.replace("\\", "/").replace('"', "'").replace("{", "(").replace("}", ")")},
                    }],
                }
                if outer_when:
                    block["when"] = outer_when
                tasks.append(block)
            vars_ = safe_vars(play.get("vars"))
            vars_.update(safe_vars(c.role_vars))
            plays.append({
                "name": "Preflight assertions of %s" % os.path.relpath(src),
                "hosts": "all", "gather_facts": False, "become": False,
                "vars": vars_, "roles": ["pf%d" % len(plays)],
                "_tasks": tasks, "_defaults": safe_vars(c.defaults),
            })
    return plays, names


def run_stage(a, play_files, extras):
    """Run one stage's assertions: (findings, evaluated-later count, task count, problem)."""
    stats = {"not_checked": 0}
    plays, names = build(play_files, [os.path.join(os.path.dirname(a.config), "roles")], stats)
    if not plays:
        return [], 0, 0, stats["not_checked"], None
    real_dir = os.path.dirname(os.path.abspath(play_files[0]))
    with tempfile.TemporaryDirectory() as tmp:
        os.chmod(tmp, 0o700)
        roles = os.path.join(tmp, "roles")
        for i, play in enumerate(plays):
            for sub, key in (("tasks", "_tasks"), ("defaults", "_defaults")):
                d = os.path.join(roles, "pf%d" % i, sub)
                os.makedirs(d)
                fd = os.open(os.path.join(d, "main.yml"), os.O_WRONLY | os.O_CREAT, 0o600)
                with os.fdopen(fd, "w") as f:
                    json.dump(play.pop(key), f)
        # The generated play sits where the real ones do: group_vars and
        # host_vars beside them load as they do in a real run.
        for sub in ("group_vars", "host_vars"):
            if os.path.isdir(os.path.join(real_dir, sub)):
                os.symlink(os.path.join(real_dir, sub), os.path.join(tmp, sub))
        pb = os.path.join(tmp, "play.yml")
        with open(pb, "w") as f:
            json.dump(plays, f)
        env = dict(os.environ, ANSIBLE_CONFIG=a.config, ANSIBLE_ROLES_PATH=roles, ANSIBLE_NOCOLOR="1", ANSIBLE_FORCE_COLOR="0",
                   ANSIBLE_STDOUT_CALLBACK="ansible.builtin.default", ANSIBLE_RETRY_FILES_ENABLED="0",
                   ANSIBLE_LOCALHOST_WARNING="0", ANSIBLE_INVENTORY_UNPARSED_WARNING="0")
        cmd = ["ansible-playbook", "-i", a.inventory, "-l", a.host, "-e", "ansible_connection=local"]
        for e in extras:
            cmd += ["-e", e]
        cmd.append(pb)
        try:
            r = subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=a.timeout)
        except subprocess.TimeoutExpired:
            return [], 0, len(names), stats["not_checked"], "the plays' own assertions did not finish checking in %d seconds; run the same command again." % a.timeout
        out = r.stdout
        err = r.stderr
        rc = r.returncode
    found, skipped = [], 0
    for m in re.finditer(r'"msg": (".*?"),?\n', out):
        try:
            text = json.loads(m.group(1))
        except ValueError:
            continue
        if not text.startswith("PFRESULT\x1f"):
            continue
        _, label, msg = text.split("\x1f", 2)
        msg = " ".join(msg.split())
        if UNEVALUABLE.match(msg):
            skipped += 1
        elif msg:
            found.append((label.split(":")[0], msg))
        else:
            found.append((label.split(":")[0], "%s fails with no message" % label))
    problem = None
    if not found and "ERROR!" in out + err and rc not in (0, 2):
        problem = "Ansible could not run the plays' assertions against this inventory; run: ANSIBLE_CONFIG=%s ansible-playbook --syntax-check -i %s %s" % (a.config, a.inventory, play_files[0])
    return found, skipped, len(names), stats["not_checked"], problem


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--inventory")
    ap.add_argument("--host")
    ap.add_argument("--config", default="scaffold/ansible/ansible.cfg")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--timeout", type=int, default=40)
    ap.add_argument("--run", action="append", default=[], metavar="EXTRAS:PLAY,PLAY",
                    help="a stage: the extra variables its ansible-playbook call passes (key=value, "
                         "separated by spaces; may be empty), a colon, then its plays")
    ap.add_argument("plays", nargs="*", help="plays checked with no extra variables")
    a = ap.parse_args()
    stages = []
    for spec in a.run:
        extras, _, plays = spec.rpartition(":")
        stages.append((extras.split(), [p for p in plays.split(",") if os.path.isfile(p)]))
    if a.plays:
        stages.append(([], [p for p in a.plays if os.path.isfile(p)]))
    stages = [(e, p) for e, p in stages if p]
    if a.list:
        stats = {"not_checked": 0}
        for _, plays in stages:
            print("\n".join(build(plays, [os.path.join(os.path.dirname(a.config), "roles")], stats)[1]))
        return 0
    if not stages:
        print("OK the plays hold no assertions to check")
        return 0
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=len(stages)) as ex:
        results = list(ex.map(lambda st: run_stage(a, st[1], st[0]), stages))
    seen, found, skipped, total, not_checked = set(), [], 0, 0, 0
    for f, sk, n, nc, problem in results:
        if problem:
            print("FAIL " + problem)
            return 0
        for src, msg in f:
            if msg not in seen:
                seen.add(msg)
                found.append((src, msg))
        skipped += sk; total += n; not_checked += nc
    for src, msg in found:
        print("FAIL %s refuses this inventory: %s" % (src, msg))
    if not found:
        note = "; %d not checked in preflight because they use a lookup" % not_checked if not_checked else ""
        print("OK the assertions in the plays pass for this inventory (%d tasks read; %d of them wait for facts from the server%s)" % (total, skipped, note))
    return 0


if __name__ == "__main__":
    sys.exit(main())
