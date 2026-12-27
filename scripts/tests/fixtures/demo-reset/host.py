#!/usr/bin/python3 -IB
"""Runs vps-demo-reset as the server does, for test_demo_reset_live.py: with
the test's own project, and killed at a named step when KILL names one."""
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
m.PREPARE_SECONDS = m.HEALTHY_SECONDS = int(os.environ.get("SECONDS_EACH", "20"))
home = Path(os.environ["HOST_STATE"])
m.WRITERS = home / "demo-data.json"
m.STATE, m.JOURNAL, m.RESTORES = home / "demo-reset.json", home / "journal", home / "restores"
m.NOTIFY = str(home / "notify")
(home / "notify").write_text(f'#!/bin/sh\nprintf "%s|%s\\n" "$1" "$(echo "$2" | head -1)" >> {home}/alerts\n')
(home / "notify").chmod(0o755)
os.symlink(os.environ["RELEASE"], "/opt/deploy")


def step(name):
    print(f"step: {name}", flush=True)
    if name == os.environ.get("KILL"):
        os.kill(os.getpid(), signal.SIGKILL)


m.step = step
sys.exit(m.main(sys.argv[1:]))
