"""first_run_names: the names of a first site play's tasks, and its recap.

vps-host-apply turns this on for a new server's first site play and shows
people what it writes to $VPS_FIRST_RUN_NAMES (docs/12, "The first site play").
It writes names and counts, and never a result, which can hold secret values.
"""

from __future__ import annotations

import os

from ansible.plugins.callback import CallbackBase

DOCUMENTATION = """
name: first_run_names
type: aggregate
short_description: write the names of the tasks and the recap to a file
description: See the module's own description.
requirements: [enabled by vps-host-apply]
"""


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "aggregate"
    CALLBACK_NAME = "first_run_names"
    CALLBACK_NEEDS_ENABLED = True

    def __init__(self):
        super().__init__()
        path = os.environ.get("VPS_FIRST_RUN_NAMES")
        self._out = open(path, "a", encoding="utf-8") if path else None
        self._task = ""

    def _write(self, line):
        if self._out:
            self._out.write(line + "\n")
            self._out.flush()

    def _name(self, kind, task):
        self._task = f"{kind} [{' '.join(task.get_name().split())[:200]}]"
        self._write(self._task)

    def v2_playbook_on_task_start(self, task, is_conditional):
        self._name("TASK", task)

    def v2_playbook_on_handler_task_start(self, task):
        self._name("RUNNING HANDLER", task)

    def v2_runner_on_failed(self, result, ignore_errors=False):
        if not ignore_errors:
            self._write(f"FAILED {self._task}")

    def v2_runner_on_unreachable(self, result):
        self._write(f"FAILED {self._task}")

    def v2_playbook_on_stats(self, stats):
        self._write("PLAY RECAP")
        for host in sorted(stats.processed):
            counts = stats.summarize(host)
            order = ("ok", "changed", "unreachable", "failures", "skipped", "rescued", "ignored")
            self._write(f"{host} : " + " ".join(f"{'failed' if k == 'failures' else k}={counts[k]}" for k in order))
