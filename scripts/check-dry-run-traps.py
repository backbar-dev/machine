#!/usr/bin/env python3
"""Flag dry-run traps: checks that a site play's --check run cannot pass.

vps-host-apply runs site-quick.yml with --check before every real run, and a
failed dry run stops the apply. In --check, Ansible skips command, shell,
script, raw and expect tasks unless they carry check_mode: false, and a
skipped task registers rc 0 with an empty stdout. An assert or fail that reads
such a result then tests nothing real: it fails on output that never came (the
2026-12-07 web-flow key check on one production server), or passes on it.

This check fails when an assert, a fail, or another task's failed_when reads a
variable registered by one of those tasks without check_mode: false, unless
the consuming task (or a block around it) names ansible_check_mode, in its
when or its message, to say what a dry run does there. The fix for a
read-only probe is check_mode: false; for a task that changes the host (and
the read-back of what it changed), guard the check with not ansible_check_mode.

The scope is what the site plays run: every role, ansible/tasks/ and the
site-*.yml playbooks. The audit and image-verify playbooks are never run with
--check.

A second trap, now a rule of its own, is a systemd task that enables or starts
a unit the same role installs with copy or template: in --check the copy
writes nothing, so on the first run after a role gains a unit the unit does
not exist, and the systemd module fails with "Could not find the requested
service" before the real run can install it (2026-12-08, monitor-collector on
a new server). Every role now enables and starts units through the one shared
task, ansible/roles/systemd-unit/tasks/main.yml, which decides in a dry run
from a fact (whether the unit's file is on the host) and never from the text of
an error. Two rules keep it that way:

  unit-outside-shared-task  a systemd, systemd_service or service task (or a
      command that runs systemctl) that enables or starts a unit anywhere but
      the shared task. Disabling, stopping and masking are not refused.
  tags-without-apply        tags on an include_role or include_tasks without the same
      tags under apply, so that --tags reaches the tasks inside.
  text-match-condition      a failed_when or changed_when that tests error or
      message text: .msg, .stderr, .exception, a quoted string with in or not
      in, search, match or regex.

Either rule is waived for one task by naming the reason in that task's vars,
lint_escape_systemd_unit or lint_escape_text_match. The marker is for the rare
task that has no better form; a reason is required. The text-match rule also
reads scripts/text-match-baseline.txt, the list of conditions that were already
in the scaffold when the rule began. The list may only shrink: a condition that
is not on it, or an entry whose condition has gone, fails the check.

A third trap is a task that needs a directory, a file or an account that an
earlier task of the same role creates. --check creates nothing, so on the
first run after a role gains one the later task fails: get_url and unarchive
need their destination directory ("Destination ... does not exist"), a
lineinfile without create, a file task that only sets a mode or owner, and a
slurp need the file, a command or shell with chdir needs the directory (it is
checked even in a dry run), and a file task needs the owner it names
(2026-12-08, the age download on one production server). The consumer needs a
guard that names ansible_check_mode: a when such as
"not (ansible_check_mode and made is changed)" over the task that creates the
path, registered, so a path that already exists is still checked and reported.
copy, template, blockinfile and lineinfile with create, and file with
state: directory, link or touch, write into a missing directory in --check
without failing and are not linted.

A stat or find runs in --check, but it sees the host before the play's
writes; that case is not linted here.

Run: python3 scripts/check-dry-run-traps.py [ROOT]
"""

import glob
import os
import re
import sys

import yaml

SKIPPED_IN_CHECK = {"command", "shell", "script", "raw", "expect"}
CHECKS = {"assert", "fail"}


class Loader(yaml.SafeLoader):
    pass


Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


def module_of(task):
    for key in task:
        base = key.rsplit(".", 1)[-1]
        if key.startswith(("ansible.builtin.", "ansible.legacy.")) or "." not in key:
            if base in SKIPPED_IN_CHECK | CHECKS:
                return base
    return None


def walk(tasks, path, check_mode, context, out):
    """Yield (path, task, effective check_mode, the block context's text)."""
    for task in tasks or []:
        if not isinstance(task, dict):
            continue
        cm = task.get("check_mode", check_mode)
        ctx = context + [yaml.safe_dump(task.get("when", ""))]
        if "block" in task:
            for key in ("block", "rescue", "always"):
                walk(task.get(key), path, cm, ctx, out)
            continue
        out.append((path, task, cm, ctx))


def task_files(root):
    files = sorted(
        glob.glob(os.path.join(root, "ansible/roles/*/tasks/*.yml"))
        + glob.glob(os.path.join(root, "ansible/roles/*/handlers/*.yml"))
        + glob.glob(os.path.join(root, "ansible/tasks/*.yml"))
        + glob.glob(os.path.join(root, "ansible/site-*.yml"))
    )
    return files


def load_tasks(root):
    out = []
    for path in task_files(root):
        with open(path, encoding="utf-8") as fh:
            data = yaml.load(fh, Loader=Loader)
        if not isinstance(data, list):
            continue
        if data and isinstance(data[0], dict) and "hosts" in data[0]:
            for play in data:
                for key in ("pre_tasks", "tasks", "post_tasks", "handlers"):
                    walk(play.get(key), path, None, [], out)
        else:
            walk(data, path, None, [], out)
    return out


def role_of(path):
    m = re.search(r"ansible/roles/([^/]+)/", path)
    return m.group(1) if m else None


def _args(task, names):
    """The argument dict of the task's module, when it is one of names."""
    for key, body in task.items():
        if key.rsplit(".", 1)[-1] in names and isinstance(body, dict):
            return key.rsplit(".", 1)[-1], body
        if key.rsplit(".", 1)[-1] in names and isinstance(body, str):
            return key.rsplit(".", 1)[-1], {"_raw": body}
    return None, {}


def _text(value):
    return value if isinstance(value, str) else ""


def _truthy(value):
    return str(value).lower() in ("true", "yes", "1")


def _within(path, made):
    """True when path is made, or lies inside a made directory (or extends a made path's name)."""
    path = path.strip()
    if re.fullmatch(r"\{\{[^}]*\}\}", path.strip()):
        return False  # a bare loop variable names nothing to compare
    return bool(path) and any(path == m or path.startswith(m.rstrip("/") + "/") or path.startswith(m + ".") for m in made)


def made_by(task):
    """(directories, files, users) the task creates when it really runs."""
    mod, a = _args(task, {"file", "copy", "template", "get_url", "unarchive", "lineinfile", "blockinfile",
                          "command", "shell", "user"})
    dirs, files, users = set(), set(), set()
    if mod == "file":
        state = a.get("state")
        if state == "directory":
            dirs.add(_text(a.get("path") or a.get("dest")))
        elif state == "touch":
            files.add(_text(a.get("path") or a.get("dest")))
    elif mod in ("copy", "template", "get_url"):
        files.add(_text(a.get("dest")))
    elif mod == "unarchive":
        dirs.add(_text(a.get("dest")))
    elif mod in ("lineinfile", "blockinfile") and _truthy(a.get("create")):
        files.add(_text(a.get("path") or a.get("dest")))
    elif mod in ("command", "shell"):
        creates = a.get("creates") if isinstance(a.get("creates"), str) else None
        if creates is None and isinstance(task.get("args"), dict):
            creates = task["args"].get("creates")
        if isinstance(creates, str):
            files.add(creates)
    elif mod == "user" and a.get("state", "present") == "present":
        users.add(_text(a.get("name")))
    dirs.discard("")
    files.discard("")
    users.discard("")
    return dirs, files, users


def needs(task):
    """(what, path or user) pairs the task needs to exist already."""
    out = []
    mod, a = _args(task, {"copy", "get_url", "unarchive", "lineinfile", "blockinfile", "file", "slurp", "command", "shell"})
    if mod == "copy" and _truthy(a.get("remote_src")):
        out.append(("source of copy (remote_src)", _text(a.get("src")), "file"))
    elif mod == "get_url":
        out.append(("destination of get_url", _text(a.get("dest")), "dir"))
    elif mod == "unarchive":
        out.append(("destination of unarchive", _text(a.get("dest")), "dir"))
        if _truthy(a.get("remote_src")):
            out.append(("source of unarchive", _text(a.get("src")), "file"))
    elif mod in ("lineinfile", "blockinfile") and not _truthy(a.get("create")):
        out.append((f"{mod} file (no create: true)", _text(a.get("path") or a.get("dest")), "file"))
    elif mod == "file":
        if a.get("state") in (None, "file") and (a.get("mode") or a.get("owner") or a.get("group")):
            out.append(("path whose mode or owner file sets", _text(a.get("path") or a.get("dest")), "file"))
    elif mod == "slurp":
        out.append(("source of slurp", _text(a.get("src")), "file"))
    elif mod in ("command", "shell"):
        chdir = a.get("chdir") or (task.get("args") or {}).get("chdir")
        if isinstance(chdir, str):
            out.append((f"{mod} chdir", chdir, "dir"))
    return [o for o in out if o[1]]


def find_creation_traps(root, tasks):
    """A task that needs what an earlier task of the same role makes, with no guard for --check."""
    traps = []
    made = {}
    for path, task, _, ctx in tasks:
        role = role_of(path)
        if role is None:
            continue
        seen = made.setdefault(role, ([], [], []))
        dirs, files, users = made_by(task)
        guarded = "ansible_check_mode" in yaml.safe_dump({k: v for k, v in task.items() if k != "name"}) or any(
            "ansible_check_mode" in c for c in ctx
        )
        forgiven = task.get("failed_when") is False or str(task.get("failed_when")).lower() == "false" or _truthy(
            task.get("ignore_errors")
        )
        if not guarded and not forgiven:
            hits = []
            for what, p, kind in needs(task):
                made_paths = set(seen[0]) | set(seen[1])
                if what == "destination of get_url" and p in seen[1] and p not in seen[0]:
                    # Another download/copy creates this exact file, not its
                    # parent directory. get_url can create it in either branch.
                    made_paths.discard(p)
                if kind == "dir" and _within(p, made_paths):
                    hits.append(f"the {what} {p}")
                elif kind == "file" and p.strip() in set(seen[1]):
                    hits.append(f"the {what} {p}")
            mod, a = _args(task, {"file"})
            if mod == "file" and a.get("state") in (None, "file"):
                for key in ("owner", "group"):
                    if isinstance(a.get(key), str) and a[key] in seen[2]:
                        hits.append(f"the {key} {a[key]}")
            if hits:
                traps.append(
                    f"{os.path.relpath(path, root)}: '{task.get('name', '?')}' needs {'; '.join(hits)}, which an "
                    "earlier task of this role creates and --check does not. Register the creating task and add "
                    "when: not (ansible_check_mode and <registered> is changed), or a failed_when that names "
                    "ansible_check_mode."
                )
        seen[0].extend(dirs)
        seen[1].extend(files)
        seen[2].extend(users)
    return traps


def find_stat_traps(root, tasks):
    """An assert or fail that reads a stat of a file an earlier task of the role writes.

    stat runs in --check, but it sees the host before the play's writes, so on
    a first dry run the file is not there and the check reads nothing.
    """
    traps = []
    made = {}
    stats = {}
    for path, task, _, ctx in tasks:
        role = role_of(path)
        if role is None:
            continue
        _, files, _ = made_by(task)
        made.setdefault(role, set()).update(files)
        mod, a = _args(task, {"stat"})
        if mod == "stat" and isinstance(task.get("register"), str) and _text(a.get("path")).strip() in made[role]:
            stats[(role, task["register"])] = _text(a.get("path")).strip()
        if module_of(task) not in CHECKS:
            continue
        text = yaml.safe_dump({k: v for k, v in task.items() if k != "name"})
        if "ansible_check_mode" in text or any("ansible_check_mode" in c for c in ctx):
            continue
        for (r, var), target in sorted(stats.items()):
            if r == role and re.search(r"\b%s\b" % re.escape(var), text):
                traps.append(
                    f"{os.path.relpath(path, root)}: {module_of(task)} in '{task.get('name', '?')}' reads {var}, a "
                    f"stat of {target}, which an earlier task of this role writes and --check does not. On a "
                    "first dry run the file is not there. Guard the check with "
                    f"when: not ansible_check_mode or {var}.stat.exists."
                )
    return traps


def find_traps(root):
    tasks = load_tasks(root)
    skipped = {}
    for path, task, cm, _ in tasks:
        if module_of(task) in SKIPPED_IN_CHECK and "register" in task and cm is not False:
            skipped[task["register"]] = (path, task.get("name", "?"))
    traps = find_creation_traps(root, tasks) + find_stat_traps(root, tasks)
    for path, task, _, ctx in tasks:
        mod = module_of(task)
        if mod in CHECKS:
            text = yaml.safe_dump({k: v for k, v in task.items() if k != "name"})
            what = mod
        elif "failed_when" in task:
            text = yaml.safe_dump(task["failed_when"])
            what = "failed_when"
        else:
            continue
        guarded = "ansible_check_mode" in text or any("ansible_check_mode" in c for c in ctx)
        if guarded:
            continue
        for var, (src_path, src_name) in sorted(skipped.items()):
            if var == task.get("register"):
                continue  # a task's own failed_when is not evaluated when it is skipped
            if re.search(r"\b%s\b" % re.escape(var), text):
                traps.append(
                    f"{os.path.relpath(path, root)}: {what} in '{task.get('name', '?')}' reads {var}, "
                    f"which '{src_name}' ({os.path.relpath(src_path, root)}) registers but --check skips. "
                    "Give that task check_mode: false if it only reads, or guard this check with "
                    "not ansible_check_mode."
                )
    return traps


# --- the two rules about systemd units and condition text ---------------------

SHARED_TASK = "ansible/roles/systemd-unit/tasks/main.yml"
SYSTEMD_MODULES = {"systemd", "systemd_service", "service"}
START_STATES = {"started", "restarted"}
ESCAPE_UNIT = "lint_escape_systemd_unit"
ESCAPE_TEXT = "lint_escape_text_match"
BASELINE = "scripts/text-match-baseline.txt"
SYSTEMCTL_START = re.compile(r"\bsystemctl\b[^\n;|&]*\b(enable|start|restart|reload-or-restart|try-restart|try-reload-or-restart)\b")

# What counts as matching on message text: a field that carries a message or
# an error (.msg, .stderr, .exception), a quoted string tested with in or
# not in, or a search, match or regex. Comparing a script's stdout with a
# value it prints on purpose (stdout == "active") is not matched.
TEXT_MATCH = re.compile(
    r"""\.(msg|stderr|stderr_lines|module_stderr|module_stdout|exception)\b
      |\[\s*['"](msg|stderr|stderr_lines|module_stderr|module_stdout|exception)['"]\s*\]
      |['"][^'"]*['"]\s+(not\s+)?in\s
      |\bis\s+(not\s+)?(search|match|regex)\b
      |\|\s*regex_(search|findall)\b
      |select\(\s*['"](search|match)['"]
      |\.(startswith|endswith)\(""",
    re.X,
)


def load_all_tasks(root):
    """Every task in ansible/ and molecule/, with the vars of the blocks around it."""
    found = []

    def walk(tasks, path, inherited):
        for task in tasks or []:
            if not isinstance(task, dict):
                continue
            here = dict(inherited)
            if isinstance(task.get("vars"), dict):
                here.update(task["vars"])
            if "block" in task:
                for key in ("block", "rescue", "always"):
                    walk(task.get(key), path, here)
                continue
            found.append((path, task, here))

    files = sorted(
        glob.glob(os.path.join(root, "ansible/**/*.yml"), recursive=True)
        + glob.glob(os.path.join(root, "molecule/**/*.yml"), recursive=True)
    )
    for path in files:
        try:
            with open(path, encoding="utf-8") as fh:
                data = yaml.load(fh, Loader=Loader)
        except yaml.YAMLError:
            continue
        if not isinstance(data, list):
            continue
        if data and isinstance(data[0], dict) and "hosts" in data[0]:
            for play in data:
                for key in ("pre_tasks", "tasks", "post_tasks", "handlers"):
                    walk(play.get(key), path, play.get("vars") if isinstance(play.get("vars"), dict) else {})
        else:
            walk(data, path, {})
    return found


def _escaped(inherited, marker):
    return isinstance(inherited.get(marker), str) and bool(inherited[marker].strip())


def _module_args(task, names):
    """(module, args dict) for the first key that is one of names, reading a free-form string too."""
    for key, body in task.items():
        base = key.rsplit(".", 1)[-1]
        if base not in names:
            continue
        if isinstance(body, str):
            args = dict(part.split("=", 1) for part in body.split() if "=" in part)
            return base, args
        return base, body if isinstance(body, dict) else {}
    return None, {}


def _starts_or_enables(args):
    enabled, state = args.get("enabled"), args.get("state")
    if enabled is not None and str(enabled).strip().lower() not in ("false", "no", "0"):
        return True
    return isinstance(state, str) and any(w in state for w in START_STATES)


def find_unit_outside_shared_task(root):
    """The unit-outside-shared-task rule."""
    out = []
    for path, task, inherited in load_all_tasks(root):
        rel = os.path.relpath(path, root)
        if rel == SHARED_TASK or _escaped(inherited, ESCAPE_UNIT):
            continue
        mod, args = _module_args(task, SYSTEMD_MODULES)
        hit = None
        if mod is not None and _starts_or_enables(args):
            hit = f"{mod} enables or starts {args.get('name', 'a unit')}"
        else:
            cmod, cargs = _module_args(task, {"command", "shell", "raw"})
            if cmod is not None:
                text = cargs.get("_raw_params") or cargs.get("cmd") or (
                    task[next(k for k in task if k.rsplit(".", 1)[-1] == cmod)] if isinstance(
                        task[next(k for k in task if k.rsplit(".", 1)[-1] == cmod)], str) else "")
                if isinstance(text, str) and SYSTEMCTL_START.search(text):
                    hit = f"{cmod} runs systemctl to enable or start a unit"
        if hit:
            out.append(
                f"{rel}: unit-outside-shared-task: '{task.get('name', '?')}' {hit} instead of calling "
                "the shared task. Use include_role: systemd-unit (a handler uses include_tasks on "
                "ansible/roles/systemd-unit/tasks/main.yml), or name the reason in "
                f"vars: {ESCAPE_UNIT}."
            )
    return out


def find_tags_without_apply(root):
    """The tags-without-apply rule: tags on a dynamic include reach only the include."""
    out = []
    for path, task, inherited in load_all_tasks(root):
        mod, args = _module_args(task, {"include_role", "include_tasks"})
        if mod is None or not task.get("tags") or _escaped(inherited, "lint_escape_tags_without_apply"):
            continue
        apply_tags = (args.get("apply") or {}).get("tags") if isinstance(args.get("apply"), dict) else None
        if not apply_tags:
            out.append(
                f"{os.path.relpath(path, root)}: tags-without-apply: '{task.get('name', '?')}' puts tags on a "
                f"dynamic {mod}, which reach only the include, so --tags skips the tasks inside. "
                "Repeat the tags under apply: tags:, or name the reason in vars: lint_escape_tags_without_apply."
            )
    return out


def _condition_text(value):
    if isinstance(value, str):
        return value
    return yaml.safe_dump(value) if value is not None else ""


def text_matches(root):
    """Every (relative path, task name, keyword) whose failed_when or changed_when matches on text."""
    found = []
    for path, task, inherited in load_all_tasks(root):
        if _escaped(inherited, ESCAPE_TEXT):
            continue
        for key in ("failed_when", "changed_when"):
            if key in task and TEXT_MATCH.search(_condition_text(task[key])):
                found.append((os.path.relpath(path, root), str(task.get("name", "?")), key))
    return found


def read_baseline(root):
    path = os.path.join(root, BASELINE)
    if not os.path.exists(path):
        return set()
    entries = set()
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.rstrip("\n")
            if line.strip() and not line.startswith("#"):
                entries.add(tuple(part.strip() for part in line.split(" :: ")))
    return entries


def find_text_matches(root):
    """The text-match-condition rule, against the baseline of older conditions."""
    baseline = read_baseline(root)
    found = text_matches(root)
    out = []
    for rel, name, key in found:
        if (rel, name, key) not in baseline:
            out.append(
                f"{rel}: text-match-condition: {key} in '{name}' matches on error or message text. "
                "Decide from a fact (a stat, a return code, a registered value) instead, or name the "
                f"reason in vars: {ESCAPE_TEXT}."
            )
    present = set(found)
    for entry in sorted(baseline - present):
        out.append(
            f"{BASELINE}: stale entry {' :: '.join(entry)}: no condition matches it any more. "
            "Delete the line, so that the list only shrinks."
        )
    return out


def find_all(root):
    return find_traps(root) + find_unit_outside_shared_task(root) + find_text_matches(root) + find_tags_without_apply(root)


def main():
    root = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), ".."))
    traps = find_all(root)
    for t in traps:
        print(f"check-dry-run-traps: {t}")
    if traps:
        return 1
    print("check-dry-run-traps: no check reads a result that --check skips, nothing needs what an earlier task creates unguarded, every unit is enabled through the shared task, and no condition matches on message text beyond the baseline")
    return 0


if __name__ == "__main__":
    sys.exit(main())
