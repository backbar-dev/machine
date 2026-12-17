#!/usr/bin/env python3
"""Fail when a test file is neither run by a workflow nor deliberately skipped.

CI lists its tests by hand, so a new test file can sit in the repository and
never run. This finds every test_*.py, test-*.sh and test_*.sh file and
requires that a workflow under .github/workflows names it (by path, by file
name, or by a glob such as test_monitor_collector_*.py), or that SKIPPED below
names it with the reason it does not run in CI.

  python3 scripts/check-tests-wired.py
"""
import fnmatch
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Test files that no workflow runs, each with the reason. Keep this short: a
# test that can run in CI belongs in a workflow.
SKIPPED: dict[str, str] = {
    "scripts/tests/test_backbar_proxy_live.py": (
        "needs a live proxy; test_backbar_proxy_live.sh starts one and "
        "runs it, and that script is the one wired"
    ),
}

PATTERN = re.compile(r"(^|/)(test_[^/]*\.py|test[-_][^/]*\.sh)$")


def tracked() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout
    return [p for p in out.splitlines() if PATTERN.search(p) and (ROOT / p).exists()]


def main() -> int:
    text = "\n".join(
        p.read_text() for p in sorted((ROOT / ".github/workflows").glob("*.y*ml"))
    )
    globs = {t for t in re.findall(r"[^\s\"'=]*\*[^\s\"';]*", text) if "test" in t}
    problems = []
    for path in tracked():
        name = path.rsplit("/", 1)[-1]
        run = (
            path in text
            or name in text
            or any(fnmatch.fnmatch(path, g) or fnmatch.fnmatch(path, "*/" + g) for g in globs)
        )
        if run and path in SKIPPED:
            problems.append(f"{path} is run by a workflow, so remove it from SKIPPED")
        elif not run and path not in SKIPPED:
            problems.append(
                f"{path} is run by no workflow: add it to .github/workflows/ci.yml, "
                "or to SKIPPED in scripts/check-tests-wired.py with the reason"
            )
    for path in SKIPPED:
        if not (ROOT / path).exists():
            problems.append(f"SKIPPED names {path}, which does not exist")
    for p in problems:
        print(p, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
