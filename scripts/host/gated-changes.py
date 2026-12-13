#!/usr/bin/env python3
"""gated-changes.py: read a check-mode site play's log and say whether the
person-gated roles would change anything on this server.

    gated-changes.py --log LOG --roles ROLE[,ROLE...]|ALL

vps-host-apply runs this after the check run (`ansible-playbook --check -v`)
when the only reasons a person is needed are changed files on
ansible/host-apply-needs-person.tsv. It prints JSON:

    {"changed": [...], "unproven": [...], "tasks": N}

"changed" names each task in those roles that reported a change. "unproven"
names each task the check run could not judge: a task skipped for any reason
other than a false condition (a command that would only run outside check
mode, for example), or a task whose result could not be read. "tasks" counts
the tasks of those roles the log shows. The gated change applies unattended
only when "changed" and "unproven" are both empty and "tasks" is not zero.
ROLE ALL takes every task in the play, for a gated file outside any one role
(ansible/group_vars/all.yml). A gated role's tasks include the tasks of each
role it includes (INCLUDED below): ssh-hardening writes sshd_config through
devsec.hardening.ssh_hardening, whose tasks the log names by that role.

Exit status: 0 when the log could be read, 2 on a usage error or an
unreadable log. Only the standard library is used, and the log's content is
never evaluated.
"""

from __future__ import annotations

import json
import re
import sys

TASK = re.compile(r"^(?:TASK|RUNNING HANDLER) \[(.*)\] \**\s*$")
RESULT = re.compile(r"^(ok|changed|skipping|fatal|failed): \[[^\]]+\](?: => (.*))?$")
# A failure in any form ("fatal: [h]: FAILED! => ...", "failed: [h] (item=x)
# => ..."), ignored or not: the check run could not judge that task.
FAILURE = re.compile(r"^(?:fatal|failed): \[")

# The roles each gated role includes (include_role or import_role), by every
# name a log may give them: the collection's full name and its short name.
# scripts/tests/test_gated_changes.py fails when a gated role includes a role
# that is not listed here.
INCLUDED = {
    "ssh-hardening": ("devsec.hardening.ssh_hardening", "ssh_hardening"),
    "os-hardening": ("devsec.hardening.os_hardening", "os_hardening"),
}
ITEM = re.compile(r"^\(item=.*?\)\s+=> (\{.*\})\s*$")


def role_of(task: str) -> str:
    """The role a task header names ("role : task"), or "" for a play task."""
    role, sep, _ = task.partition(" : ")
    return role.strip() if sep else ""


def judge_skip(body: str | None) -> bool:
    """True when a skip is proven harmless: a false condition, or a loop's
    summary line (each item is judged on its own line)."""
    if not body:
        return False
    m = ITEM.match(body)
    text = m.group(1) if m else body
    try:
        res = json.loads(text)
    except ValueError:
        return False
    if not isinstance(res, dict):
        return False
    if res.get("skip_reason") == "Conditional result was False" or "false_condition" in res:
        return True
    if res.get("msg") == "All items skipped" and not m:
        return True
    return False


def with_included(roles: set[str]) -> set[str]:
    """The given roles and every role they include."""
    out = set(roles)
    for r in roles:
        out.update(INCLUDED.get(r, ()))
    return out


def scan(lines: list[str], roles: set[str]) -> dict:
    roles = with_included(roles)
    changed: list[str] = []
    unproven: list[str] = []
    seen: set[str] = set()
    task = ""
    for line in lines:
        m = TASK.match(line)
        if m:
            task = m.group(1)
            continue
        m = RESULT.match(line)
        failure = FAILURE.match(line)
        if not (m or failure) or not task:
            continue
        if "ALL" not in roles and role_of(task) not in roles:
            continue
        seen.add(task)
        if failure:
            if task not in unproven:
                unproven.append(task)
            continue
        status, body = m.group(1), m.group(2)
        if status == "changed":
            if task not in changed:
                changed.append(task)
        elif status == "skipping":
            if not judge_skip(body) and task not in unproven:
                unproven.append(task)
        elif status in ("fatal", "failed"):
            if task not in unproven:
                unproven.append(task)
    return {"changed": changed, "unproven": unproven, "tasks": len(seen)}


def main(argv: list[str]) -> int:
    log = roles_arg = ""
    it = iter(argv)
    for a in it:
        if a == "--log":
            log = next(it, "")
        elif a == "--roles":
            roles_arg = next(it, "")
        else:
            print(f"gated-changes: unknown argument {a}", file=sys.stderr)
            return 2
    roles = {r for r in roles_arg.split(",") if r}
    if not log or not roles or not all(r == "ALL" or re.match(r"^[a-z0-9][a-z0-9_.-]*$", r) for r in roles):
        print("gated-changes: needs --log LOG and --roles ROLE[,ROLE...]|ALL", file=sys.stderr)
        return 2
    try:
        with open(log, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError as e:
        print(f"gated-changes: cannot read {log}: {e.strerror}", file=sys.stderr)
        return 2
    print(json.dumps(scan(lines, roles)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
