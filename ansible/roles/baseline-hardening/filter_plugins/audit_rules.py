"""Filter for baseline-hardening: fit an audit rules file to the host's syscall tables.

The CIS Level 2 rules files name syscalls from the x86 tables (open, creat,
chmod, rename and others), and privileged.rules names setuid binaries by
path, some under /usr/lib/x86_64-linux-gnu. On a kernel whose table lacks a
syscall, or a host without one of the files, auditctl refuses the whole line
and augenrules stops loading at that line, so every later rule, including
the final "-e 2", is never loaded. ansible-lockdown's
UBUNTU24-CIS role (MIT) solves the same problem by filtering its syscall lists
through `ausyscall --dump`; this filter does the same per ABI, so b64 lines are
checked against the native table and b32 lines against the 32-bit one.

    {{ lookup('file', 'cis-l2-audit.d/access.rules')
       | audit_rules_for_host(b64_syscalls, b32_syscalls, present_paths) }}

A line with "-F arch=b64" or "-F arch=b32" keeps only the -S syscalls its
table knows, and is dropped when none are left. A line with "-F path=P" is
dropped when P is not in present_paths (when that list is given). Every
other line is kept as it is. On an x86_64 server, where every syscall and
every listed binary exists, the output equals the input.
"""

from __future__ import annotations

import re

ARCH = re.compile(r"(?:^|\s)-F\s+arch=(b32|b64)(?:\s|$)")
PATH = re.compile(r"(?:^|\s)-F\s+path=(\S+)")
SYSCALL = re.compile(r"\s-S\s+([\w,]+)")


def audit_rules_for_host(text, b64_syscalls, b32_syscalls, present_paths=None):
    tables = {"b64": set(b64_syscalls or []), "b32": set(b32_syscalls or [])}
    present = None if present_paths is None else set(present_paths)
    out = []
    for line in text.splitlines():
        p = PATH.search(line)
        if p and present is not None and not line.lstrip().startswith("#") and p.group(1) not in present:
            continue
        m = ARCH.search(line)
        if not m or line.lstrip().startswith("#"):
            out.append(line)
            continue
        known = tables[m.group(1)]
        names = [n for group in SYSCALL.findall(line) for n in group.split(",")]
        keep = [n for n in names if n in known]
        if not keep:
            continue
        if keep == names:
            out.append(line)
            continue
        # Rebuild with one -S per kept syscall, in the original order, where
        # the first -S stood.
        first = SYSCALL.search(line).start()
        rest = SYSCALL.sub("", line[first:])
        out.append(line[:first] + "".join(f" -S {n}" for n in keep) + rest)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


PRIVILEGED = "-a always,exit -F path={} -F perm=x -F auid>=1000 -F auid!=unset -F key=privileged"


def audit_rules_add_setuid(text, setuid_paths):
    """Append a privileged rule for each setuid or setgid binary the file does not name.

    privileged.rules lists the setuid and setgid binaries of an x86 Ubuntu
    server. A host can carry others (dotlockfile from liblockfile-bin,
    utempter under its own architecture's library path), and the CIS rule
    asks for every one to be audited, so the role lists the binaries this
    host has and this filter adds a rule for each that is missing. Paths
    with whitespace are skipped, because an audit rule cannot name them.
    """
    named = {m for m in PATH.findall(text)}
    extra = [p for p in sorted(set(setuid_paths or [])) if p not in named and p.startswith("/") and not re.search(r"\s", p)]
    if not extra:
        return text
    body = text if text.endswith("\n") or not text else text + "\n"
    return body + "".join(PRIVILEGED.format(p) + "\n" for p in extra)


class FilterModule:
    def filters(self):
        return {"audit_rules_for_host": audit_rules_for_host,
                "audit_rules_add_setuid": audit_rules_add_setuid}
