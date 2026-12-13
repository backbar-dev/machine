#!/usr/bin/env python3
"""Tests for the audit_rules_for_host filter, on the role's own rules files."""

import glob
import os
import re
import sys

ROLE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "ansible", "roles", "baseline-hardening")
sys.path.insert(0, os.path.join(ROLE, "filter_plugins"))
from audit_rules import audit_rules_add_setuid, audit_rules_for_host  # noqa: E402

FILES = sorted(glob.glob(os.path.join(ROLE, "files", "cis-l2-audit.d", "*.rules")))
TEXT = {os.path.basename(f): open(f, encoding="utf-8").read() for f in FILES}
SYSCALLS = {n for t in TEXT.values() for g in re.findall(r"\s-S\s+([\w,]+)", t) for n in g.split(",")}
PATHS = {p for t in TEXT.values() for p in re.findall(r"-F path=(\S+)", t)}
# Syscalls the aarch64 (b64) table lacks, of those the files name.
NOT_ON_ARM64 = {"open", "creat", "chmod", "chown", "lchown", "rename", "unlink", "stime",
                "create_module", "query_module"}


def main() -> int:
    bad = 0

    def expect(name, cond, detail=""):
        nonlocal bad
        print(("ok   " if cond else "FAIL ") + name + ("" if cond else f": {detail}"))
        bad += 0 if cond else 1

    assert FILES, "no rules files found"
    same = [n for n, t in TEXT.items() if audit_rules_for_host(t, SYSCALLS, SYSCALLS, PATHS) != t]
    expect("full tables and every path present leave every file unchanged (x86_64)", not same, same)

    arm = {n: audit_rules_for_host(t, SYSCALLS - NOT_ON_ARM64, SYSCALLS, PATHS) for n, t in TEXT.items()}
    leftover = [l for t in arm.values() for l in t.splitlines()
                if "arch=b64" in l and set(re.findall(r"-S (\w+)", l)) & NOT_ON_ARM64]
    expect("no b64 line names a syscall the table lacks", not leftover, leftover[:2])
    expect("b32 lines keep their syscalls", "-F arch=b32 -S open -S ftruncate -S creat" in arm["access.rules"],
           arm["access.rules"][:200])
    expect("a b64 line keeps the syscalls that exist",
           "-F arch=b64 -S ftruncate -S openat -S truncate -F exit=-EACCES" in arm["access.rules"])
    expect("trailing newlines are kept", all(t.endswith("\n") == TEXT[n].endswith("\n") for n, t in arm.items()))

    gone = sorted(PATHS)[0]
    out = audit_rules_for_host(TEXT["privileged.rules"], SYSCALLS, SYSCALLS, PATHS - {gone})
    expect("a rule for a missing file is dropped", f"path={gone} " not in out and len(out.splitlines())
           == len(TEXT["privileged.rules"].splitlines()) - 1)
    out = audit_rules_for_host(TEXT["privileged.rules"], SYSCALLS, SYSCALLS, None)
    expect("without a path list every path rule is kept", out == TEXT["privileged.rules"])
    out = audit_rules_for_host(TEXT["access.rules"], set(), set(), PATHS)
    expect("a line with no syscall left is dropped", "arch=" not in out, out)

    priv = TEXT["privileged.rules"]
    out = audit_rules_add_setuid(priv, sorted(PATHS) + ["/usr/bin/dotlockfile", "/usr/bin/dotlockfile", "/odd path"])
    expect("a setuid binary the file lacks gets one rule",
           out.count("path=/usr/bin/dotlockfile ") == 1 and out.startswith(priv)
           and out.endswith("-F path=/usr/bin/dotlockfile -F perm=x -F auid>=1000 -F auid!=unset -F key=privileged\n"),
           out[-200:])
    expect("binaries the file already names and paths with spaces add nothing",
           len(out.splitlines()) == len(priv.splitlines()) + 1, len(out.splitlines()))
    expect("no setuid list leaves the file unchanged", audit_rules_add_setuid(priv, []) == priv)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
