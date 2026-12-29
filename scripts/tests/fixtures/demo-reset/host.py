#!/usr/bin/python3 -IB
"""Runs vps-demo-reset as the server does, for test_demo_reset_live.py: with
the test's own project, and killed at a named step when KILL names one."""
import fcntl
import importlib.machinery
import importlib.util
import os
import signal
import sys
from pathlib import Path

loader = importlib.machinery.SourceFileLoader("reset", os.environ["SCRIPT"])
m = importlib.util.module_from_spec(importlib.util.spec_from_loader("reset", loader))
loader.exec_module(m)
m.PROJECT = os.environ["COMPOSE_PROJECT_NAME"]
m.PREPARE = m.PROJECT + "-prepare"
m.COMPOSE = m.DOCKER
if os.environ.get("PULLED"):  # "FROM TO": what a pull of the image TO brings
    m.COMPOSE = "/usr/local/bin/compose"
    Path(m.COMPOSE).write_text(f"""#!/bin/sh
case " $* " in *" pull "*) echo pull >> {os.environ['HOST_STATE']}/order; exec docker tag {os.environ['PULLED']};; esac
exec docker "$@"
""")
    Path(m.COMPOSE).chmod(0o755)
m.PREPARE_SECONDS = m.HEALTHY_SECONDS = int(os.environ.get("SECONDS_EACH", "20"))
home = Path(os.environ["HOST_STATE"])
m.TIMES, m.HEAVY = home / "times", str(home / "heavy")
m.RECORD, m.JOURNAL, m.RESTORES = home / "demo-reset.json", home / "journal", home / "restores"
m.NOTIFY, m.RECORD_LOCK = str(home / "notify"), str(home / "record.lock")
(home / "notify").write_text(f'#!/bin/sh\ntouch {home}/alerting; sleep {os.environ.get("SLOW", "0")}\nprintf "%s|%s\\n" "$1" "$(echo "$2" | head -1)" >> {home}/alerts\n')
(home / "notify").chmod(0o755)
# The server's lock: free, or held by another job for all of the wait.
(home / "heavy").write_text("#!/bin/sh\nexit 75\n" if os.environ.get("BUSY") else
                            f'#!/bin/sh\nwhile [ "$1" != -- ]; do shift; done; shift 2; echo locked >> {home}/order\n'
                            f'/host.py "$@"; code=$?; echo free >> {home}/order; exit $code\n')
(home / "heavy").chmod(0o755)
Path("/usr/local/bin/systemctl").write_text(f'#!/bin/sh\necho "$@" >> {home}/systemctl\n')
Path("/usr/local/bin/systemctl").chmod(0o755)
if os.environ.get("BUSY") == "deploy":
    deploy = open(m.LOCKS[0], "a")
    fcntl.flock(deploy, fcntl.LOCK_EX)
if os.environ.get("MARKING_FAILS"):
    m.marking = lambda demo: m.Brief("/bin/sh", "-c", "echo the sessions are still there; exit 1")
os.path.lexists("/opt/deploy") or os.symlink(os.environ["RELEASE"], "/opt/deploy")


def step(name):
    print(f"step: {name}", flush=True)
    if name == os.environ.get("KILL"):
        os.kill(os.getpid(), signal.SIGKILL)


m.step = step
sys.exit(m.main(sys.argv[1:]))
