#!/usr/bin/env python3
"""Fail when a test file is neither run by a workflow nor deliberately skipped.

CI lists its tests by hand, so a new test file can sit in the repository and
never run. This finds every test_*.py, test-*.sh and test_*.sh file and
requires that a run: command in a workflow under .github/workflows names it
(by path, by file name, or by a glob such as test_monitor_collector_*.py), or
that a script such a command runs does. Comments do not count. Otherwise SKIPPED below
must name it, with the reason it does not run in CI.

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
SKIPPED: dict[str, str] = {}

PATTERN = re.compile(r"(^|/)(test_[^/]*\.py|test[-_][^/]*\.sh)$")


def tracked() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout
    return [p for p in out.splitlines() if PATTERN.search(p) and (ROOT / p).exists()]


def run_commands() -> list[str]:
    """Every run: command in every workflow, from the parsed YAML."""
    import yaml

    found: list[str] = []

    def walk(node) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "run" and isinstance(value, str):
                    found.append(value)
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    for wf in sorted((ROOT / ".github/workflows").glob("*.y*ml")):
        walk(yaml.safe_load(wf.read_text()))
    return found


def code(text: str) -> str:
    """The text without comment lines."""
    return "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))


def is_file(path: Path) -> bool:
    """Whether path is a file. A path this user may not look at is not one.

    A script can name a path outside the repository, such as /root/memory.sh,
    and Path.is_file raises PermissionError for it in Python 3.12.
    """
    try:
        return path.is_file()
    except PermissionError:
        return False


def invoked_text() -> str:
    """The run: commands, plus the scripts they name, and those scripts' scripts."""
    corpus = code("\n".join(run_commands()))
    seen: set[str] = set()
    queue = [corpus]
    while queue:
        for tok in re.findall(r"[\w./-]+\.(?:sh|py)\b", queue.pop()):
            f = ROOT / tok
            if tok in seen or not is_file(f):
                continue
            seen.add(tok)
            body = code(f.read_text(errors="replace"))
            corpus += "\n" + body
            queue.append(body)
    return corpus


def main() -> int:
    text = invoked_text()
    globs = {t for t in re.findall(r"[^\s\"'=]*\*[^\s\"';]*", text) if "test" in t and "/" in t}
    problems = []
    for path in tracked():
        name = path.rsplit("/", 1)[-1]
        run = (
            path in text
            or name in text
            or any(fnmatch.fnmatch(path, g) for g in globs)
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
