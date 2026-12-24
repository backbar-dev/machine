#!/usr/bin/env python3
"""Tests for scripts/ci-scope.py: which changed files run which slow CI job.

The script must err towards running: every event but a pull request runs
everything, unreadable changes run everything, and a path no rule names
runs everything.
"""
import importlib.util
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("ci_scope", ROOT / "scripts" / "ci-scope.py")
ci_scope = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci_scope)

ALL = set(ci_scope.JOBS)
failures = []


def expect(files, jobs, event="pull_request"):
    got = {job for job in ci_scope.JOBS if ci_scope.decide(job, event, files)[0]}
    if got != set(jobs):
        failures.append(f"{event} {files}: expected {sorted(jobs)}, got {sorted(got)}")


# Writing runs no slow job.
expect(["docs/04-server-repo.md"], set())
expect(["upgrading.d/2026-12-07-ci-scope.md"], set())
expect(["README.md", "UPGRADING.md", "design-docs/content/x.md"], set())
expect(["scripts/containment/README.md"], set())
expect(["bench/waterfall/run.sh", "design-docs/research/perf-waterfall-2026-12.md"], set())
expect(["scripts/tests/test_ci_scope.py", "renovate.json5", ".gitleaks.toml"], set())

# The host layer, the Caddy layer, the server tooling and CI run everything,
# Markdown included.
expect(["ansible/roles/backup/tasks/main.yml"], ALL)
expect(["ansible/roles/common/README.md"], ALL)
expect(["ansible/group_vars/all.yml"], ALL)
expect(["docker/caddy.base.yml"], ALL)
expect(["scripts/server/check-server-files.sh"], ALL)
expect([".github/workflows/ci.yml"], ALL)
expect(["scripts/ci-scope.py"], ALL)
expect(["requirements.txt"], ALL)

# A scenario's own files run that scenario.
expect(["molecule/default/verify.yml"], {"molecule-default"})
expect(["molecule/ssh-socket/converge.yml"], {"molecule-ssh-socket"})
expect(["molecule/engine/files/first-deploy.sh"], {"molecule-engine"})
expect(["molecule/check-fresh/molecule.yml"], {"molecule-check-fresh"})
expect(["molecule/backup/verify.yml"], {"molecule-backup"})
expect(["backup/tests/integration/run_tests.sh"], {"backup-integration", "molecule-backup"})

# Anything no rule names runs everything: scripts the roles copy, the shared
# server files, the Makefile, a new directory.
expect(["scripts/cis/cis-results.py"], ALL)
expect(["scripts/host/vps-conformance.py"], ALL)
expect(["server-files/MANIFEST"], ALL)
expect(["Makefile"], ALL)
expect(["newdir/thing.sh"], ALL)
expect(["docs/x.md", "scripts/trim/role-packages.py"], ALL)

# Every other event runs everything; unreadable changes run everything.
for event in ("push", "schedule", "workflow_dispatch", ""):
    expect(["docs/x.md"], ALL, event=event)
expect(None, ALL)

# A prefix matches whole path components only.
expect(["docsx/thing.sh"], ALL)
expect(["backupx/thing.sh"], ALL)

if failures:
    print("\n".join(failures))
    sys.exit(1)
print("ci-scope: all cases pass")
