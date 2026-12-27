#!/usr/bin/python3 -IB
"""Runs vps-demo-reset as the server does, for test_demo_reset_live.py: with
the test's own project, and killed at a named step when KILL names one."""
import fcntl
import importlib.machinery
import importlib.util
import os
import signal
import subprocess
import sys
from pathlib import Path

loader = importlib.machinery.SourceFileLoader("reset", os.environ["SCRIPT"])
m = importlib.util.module_from_spec(importlib.util.spec_from_loader("reset", loader))
loader.exec_module(m)
m.PROJECT = os.environ["COMPOSE_PROJECT_NAME"]
m.PREPARE = m.PROJECT + "-prepare"
m.COMPOSE = m.DOCKER
m.PREPARE_SECONDS = m.HEALTHY_SECONDS = int(os.environ.get("SECONDS_EACH", "20"))
home = Path(os.environ["HOST_STATE"])
m.TIMES, m.HEAVY = home / "times", str(home / "heavy")
m.RECORD, m.JOURNAL, m.RESTORES = home / "demo-reset.json", home / "journal", home / "restores"
m.NOTIFY = str(home / "notify")
(home / "notify").write_text(f'#!/bin/sh\nprintf "%s|%s\\n" "$1" "$(echo "$2" | head -1)" >> {home}/alerts\n')
(home / "notify").chmod(0o755)
# The server's lock: free, or held by another job for all of the wait.
(home / "heavy").write_text("#!/bin/sh\nexit 75\n" if os.environ.get("BUSY") else
                            '#!/bin/sh\nwhile [ "$1" != -- ]; do shift; done; shift 2; exec /host.py "$@"\n')
(home / "heavy").chmod(0o755)
Path("/usr/local/bin/systemctl").write_text(f'#!/bin/sh\necho "$@" >> {home}/systemctl\n')
Path("/usr/local/bin/systemctl").chmod(0o755)
if os.environ.get("BUSY") == "deploy":
    deploy = open(m.LOCKS[0], "a")
    fcntl.flock(deploy, fcntl.LOCK_EX)
if os.environ.get("MARKING_FAILS"):
    m.marking = lambda demo: subprocess.Popen(["/bin/sh", "-c", "echo the sessions are still there; exit 1"],
                                              stdout=subprocess.PIPE, text=True)
os.path.lexists("/opt/deploy") or os.symlink(os.environ["RELEASE"], "/opt/deploy")


def step(name):
    print(f"step: {name}", flush=True)
    if name == os.environ.get("KILL"):
        os.kill(os.getpid(), signal.SIGKILL)


m.step = step
sys.exit(m.main(sys.argv[1:]))
