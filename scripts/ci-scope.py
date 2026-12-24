#!/usr/bin/env python3
"""ci-scope.py -- whether one of CI's slow jobs has anything to test.

CI's slow jobs (the Molecule scenarios, Backup Integration and Deploy
Wrapper) always start and always report, because a required check that
never reports holds a pull request forever. On a pull request, each job runs
this first, and when no changed file touches what the job tests, the job's
remaining steps are skipped and the job passes in seconds.

On any other event (a push to main, the daily schedule, a run by hand) every
job runs in full. When the changed files cannot be read, every job runs too:
the script errs towards running, never towards skipping.

    python3 scripts/ci-scope.py <job>

<job> is one of the names in JOBS. The script prints its reason, and writes
run=true or run=false to $GITHUB_OUTPUT when that is set. It reads the
changed files from the merge commit a pull request's checkout holds
(HEAD^1..HEAD, so the checkout needs fetch-depth: 2), or one path per line
from the file named by CI_SCOPE_FILES (the tests use that).

A changed file is matched in order against the rules below; the first rule
that matches says which jobs the file can affect. A file that no rule names
affects every job, so a new directory is tested in full until a rule says
otherwise.
"""
import os
import subprocess
import sys

JOBS = (
    "molecule-default",
    "molecule-backup",
    "molecule-ssh-socket",
    "molecule-engine",
    "molecule-check-fresh",
    "backup-integration",
    "deploy-wrapper",
)
ALL = frozenset(JOBS)
NONE = frozenset()

# (prefix or exact path, jobs). A prefix ends in "/". The first match wins,
# so the rules that run everything come first.
RULES = (
    # The host layer, the Caddy layer, the server tooling, CI itself and this
    # script: every job.
    ("ansible/", ALL),
    ("docker/", ALL),
    ("scripts/server/", ALL),
    (".github/", ALL),
    ("scripts/ci-scope.py", ALL),
    ("requirements.txt", ALL),
    # One Molecule scenario's own files.
    ("molecule/default/", frozenset({"molecule-default"})),
    ("molecule/backup/", frozenset({"molecule-backup"})),
    ("molecule/ssh-socket/", frozenset({"molecule-ssh-socket"})),
    ("molecule/engine/", frozenset({"molecule-engine"})),
    ("molecule/check-fresh/", frozenset({"molecule-check-fresh"})),
    # The backup configuration and its integration tests.
    ("backup/", frozenset({"backup-integration", "molecule-backup"})),
    # Writing, and tooling with its own workflow or tested only by Lint.
    ("docs/", NONE),
    ("design-docs/", NONE),
    ("bench/", NONE),
    ("upgrading.d/", NONE),
    ("scripts/assurance/", NONE),
    ("scripts/security-lab/", NONE),
    ("scripts/mutations/", NONE),
    ("scripts/tests/", NONE),
    ("LICENSE", NONE),
    (".gitleaks.toml", NONE),
    ("renovate.json5", NONE),
)


def jobs_for(path):
    """The jobs a change to path can affect."""
    for rule, jobs in RULES:
        if path == rule or (rule.endswith("/") and path.startswith(rule)):
            return jobs
    # Markdown outside the directories above is writing.
    if path.endswith(".md"):
        return NONE
    return ALL


def changed_files():
    """The pull request's changed paths, or None when they cannot be read."""
    listed = os.environ.get("CI_SCOPE_FILES")
    if listed:
        with open(listed, encoding="utf-8") as handle:
            return [line.strip() for line in handle if line.strip()]
    try:
        parents = subprocess.run(
            ["git", "rev-list", "--parents", "-n", "1", "HEAD"],
            check=True, capture_output=True, text=True,
        ).stdout.split()
        # A pull request's checkout is GitHub's merge commit: HEAD^1 is the
        # base branch, so HEAD^1..HEAD is exactly what merging would change.
        if len(parents) != 3:
            return None
        out = subprocess.run(
            ["git", "diff", "--name-only", "--no-renames", "HEAD^1", "HEAD"],
            check=True, capture_output=True, text=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    files = [line for line in out.splitlines() if line]
    return files or None


def decide(job, event, files):
    """(run, reason) for job on event, given the changed files or None."""
    if event != "pull_request":
        return True, f"{event or 'this event'} runs every job in full"
    if files is None:
        return True, "the changed files could not be read, so the job runs in full"
    hits = [f for f in files if job in jobs_for(f)]
    if hits:
        shown = ", ".join(hits[:5]) + (f" and {len(hits) - 5} more" if len(hits) > 5 else "")
        return True, f"{len(hits)} changed file(s) affect {job}: {shown}"
    return False, f"none of the {len(files)} changed file(s) affect {job}"


def main(argv):
    if len(argv) != 2 or argv[1] not in JOBS:
        print(f"usage: ci-scope.py <{'|'.join(JOBS)}>", file=sys.stderr)
        return 2
    job = argv[1]
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    files = changed_files() if event == "pull_request" else None
    run, reason = decide(job, event, files)
    print(("Running: " if run else "Skipping: ") + reason)
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"run={'true' if run else 'false'}\n")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary and not run:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(f"No relevant changes: {reason}. Every job runs in full "
                         "on each push to main and daily.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
