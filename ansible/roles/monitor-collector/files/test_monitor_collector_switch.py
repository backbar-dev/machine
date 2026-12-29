#!/usr/bin/env python3
"""The monitor-collector role is off unless the inventory switches it on.

With monitor_collector_enabled false (the default) the role installs no
binary, writes no configuration or folder, and enables no timer; it may stop
and disable a timer left from an earlier run, and it deletes nothing. The
static part reads the role's tasks; the dynamic part runs the role in --check
mode on localhost (no become) and records what each task did.

Run: python3 test_monitor_collector_switch.py
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import monitor_collector_testlib as lib  # noqa: E402


def is_stop_and_disable(row):
    """The one host-changing task the disabled path may run."""
    if row["module"] not in ("systemd", "systemd_service", "service"):
        return False
    a = row["args"]
    name = str(a.get("name", ""))
    enabled = a.get("enabled")
    state = a.get("state")
    return (name == lib.UNIT + ".timer" and enabled in (False, "false", "no")
            and state in (None, "stopped") and not a.get("daemon_reload"))


def is_records_removal(row):
    """The removal of what detailed publishing added to other roles' jobs
    (records-off.yml), and only where its recorder is on the host."""
    return (os.path.basename(row["file"]) == "records-off.yml" and row["module"] == "file"
            and row["args"].get("state") == "absent"
            and "monitor_collector_recorder.stat.exists" in row["when"])


class Defaults(unittest.TestCase):
    def test_off_by_default(self):
        d = lib.defaults()
        self.assertIn("monitor_collector_enabled", d)
        # A real boolean: the string "false" is truthy in a bare Jinja test.
        self.assertIs(d["monitor_collector_enabled"], False)

    def test_no_apps_are_guessed(self):
        d = lib.defaults()
        self.assertEqual(d.get("monitor_collector_apps", []), [],
                         "the role must not ship a default app list; the inventory names the server's apps")

    def test_publishing_is_off_by_default(self):
        d = lib.defaults()
        self.assertIs(d.get("monitor_collector_publish_backup_age"), False)
        self.assertIs(d.get("monitor_collector_publish_release_ids"), False)


class StaticGuards(unittest.TestCase):
    def test_every_host_change_waits_for_the_switch(self):
        before, after = lib.tasks_with_end_role()
        loose = []
        for r in before:
            if r["module"] in lib.WRITERS and not lib.guarded_on(r["when"]) and not is_stop_and_disable(r) and not is_records_removal(r):
                loose.append(f"{r['task'].get('name', r['module'])} ({os.path.basename(r['file'])})")
        self.assertEqual(loose, [], "these tasks change the host while monitor_collector_enabled is false: "
                         "put them under `when: monitor_collector_enabled | bool` or after a meta end_role "
                         "that runs when the switch is off")
        # Everything after the end_role is reached only while on.
        self.assertTrue(after or any(lib.guarded_on(r["when"]) for r in before), "no task waits for the switch")

    def test_the_disabled_path_deletes_nothing(self):
        # What runs before the end_role that leaves the role while it is off.
        for r in lib.tasks_with_end_role()[0]:
            a = r["args"]
            if is_records_removal(r):
                paths = [str(a["path"])] if "item.unit" in str(a["path"]) else r["task"]["loop"]
                for p in paths:
                    self.assertNotIn(p, (lib.PUBLIC, lib.STATE, lib.BASE), "the evidence stays")
                continue
            if r["module"] == "file":
                self.assertNotEqual(a.get("state"), "absent", f"{r['task'].get('name')} deletes a file")
            if r["module"] in ("command", "shell", "raw"):
                cmd = str(a.get("_raw", a.get("cmd", a.get("argv", ""))))
                self.assertNotRegex(cmd, r"\brm\b|\bshred\b|\bunlink\b", f"{r['task'].get('name')} deletes")

    def test_switching_off_removes_the_records_from_other_jobs(self):
        rows = [r for r in lib.tasks_with_end_role()[0] if is_records_removal(r)]
        removed = [str(r["args"]["path"]) for r in rows] + [p for r in rows if isinstance(r["task"]["loop"], list) for p in r["task"]["loop"]]
        self.assertIn("/etc/systemd/system/{{ item.unit }}.d/monitor-record.conf", removed)
        self.assertIn("/usr/local/sbin/vps-monitor-record", removed)
        for r in rows:
            self.assertTrue(lib.guarded_off(r["when"]))

    def test_switching_off_stops_and_disables_the_timer(self):
        rows = [r for r in lib.flatten() if is_stop_and_disable(r)]
        self.assertTrue(rows, "the role must stop and disable backbar-monitor-collector.timer when switched off")
        for r in rows:
            self.assertTrue(lib.guarded_off(r["when"]), "stop-and-disable must run only while switched off")

    def test_only_the_timer_is_enabled(self):
        enabled = [r for r in lib.flatten() if r["module"] in ("systemd", "systemd_service", "service")
                   and r["args"].get("enabled") in (True, "true", "yes")]
        self.assertTrue(enabled, "nothing enables the timer when switched on")
        for r in enabled:
            self.assertEqual(r["args"].get("name"), lib.UNIT + ".timer",
                             "enable the timer, never the oneshot service")

    def test_validation_runs_only_while_on(self):
        # Asserts that refuse an empty app list must not fail a server that
        # has the collector switched off and no monitor_collector_apps.
        before, _ = lib.tasks_with_end_role()
        for r in before:
            if r["module"] in ("assert", "fail"):
                self.assertTrue(lib.guarded_on(r["when"]), f"{r['task'].get('name')} runs while switched off")


PLAY = """
- hosts: all
  gather_facts: false
  roles:
    - role: monitor-collector
"""


class DisabledRun(unittest.TestCase):
    """The whole role, switched off, in --check mode with no become."""

    def run_off(self, **hostvars):
        rc, rows, log, _ = lib.run_playbook(PLAY, {"all": {"hosts": {"off": lib.local_host(
            ansible_architecture="x86_64", **hostvars)}}}, check=True)
        self.assertEqual(rc, 0, log[-4000:])
        for row in rows:
            action = lib.short(row["action"])
            if action in lib.WRITERS:
                if action in ("systemd", "systemd_service", "service") and "disable" in row["task"].lower():
                    continue
                self.assertEqual(row["status"], "skipped",
                                 f"{row['task']} ({action}) ran while the collector is off")
            self.assertFalse(row["changed"], f"{row['task']} reports a change while the collector is off")
        return rows

    def test_default_inventory_runs_nothing(self):
        self.run_off()

    def test_explicit_false_and_string_false(self):
        # An INI inventory hands the role the string "false".
        self.run_off(monitor_collector_enabled=False)
        self.run_off(monitor_collector_enabled="false")
        self.run_off(monitor_collector_enabled="no")

    def test_off_ignores_a_bad_app_list(self):
        # A half-written inventory must not fail a server that has the
        # collector switched off.
        self.run_off(monitor_collector_apps="not a list")
        self.run_off(monitor_collector_apps=[{"name": "Bad/Name"}])


if __name__ == "__main__":
    unittest.main(verbosity=2)
