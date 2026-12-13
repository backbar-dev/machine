#!/usr/bin/env python3
"""The collector's folders, file modes, systemd service and timer.

- /var/lib/backbar-monitor and its public folder are root:root 0755, the
  state folder root:root 0700, /etc/backbar-monitor is not writable by
  others, and the configuration is root:root 0600;
- the service sets UMask=0022, so the hardened umask (077) cannot leave the
  public files unreadable to Monitor's uid; it keeps ProtectSystem=strict,
  PrivateNetwork, NoNewPrivileges and the one capability, and writes only
  /var/lib/backbar-monitor and /run/backbar-monitor;
- /run/backbar-monitor exists inside the sandbox on every boot
  (RuntimeDirectory=), because ProtectSystem=strict makes /run read-only and
  a ReadWritePaths entry that does not exist stops the unit from starting;
- the timer fires every 30 s and is the only unit enabled;
- the task that enables the timer survives the dry run vps-host-apply makes
  first: --check copies nothing, so on the first run the timer does not exist
  yet, so the task is a call to the shared unit task (roles/systemd-unit), which
  skips a unit whose file is not on the host in --check and decides from that
  fact, never from the text of an error.

Run: python3 test_monitor_collector_unit.py
"""

import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import monitor_collector_testlib as lib  # noqa: E402

SERVICE = os.path.join(lib.ROLE, "files", lib.UNIT + ".service")
TIMER = os.path.join(lib.ROLE, "files", lib.UNIT + ".timer")


def parse_unit(path):
    """{section: {key: [values in order]}}; comments and blanks dropped."""
    out, sec = {}, None
    with open(path, encoding="utf-8") as f:
        lines = f.read().replace("\\\n", " ").splitlines()
    for line in lines:
        s = line.strip()
        if not s or s[0] in "#;":
            continue
        if s.startswith("[") and s.endswith("]"):
            sec = s[1:-1]
            out.setdefault(sec, {})
            continue
        k, _, v = s.partition("=")
        out[sec].setdefault(k.strip(), []).append(v.strip())
    return out


def one(unit, sec, key):
    vals = unit.get(sec, {}).get(key, [])
    return vals[-1] if vals else None


def directory_tasks():
    """{path: args} for every file task with state=directory, loops expanded."""
    found = {}
    for r in lib.flatten():
        if r["module"] != "file" or r["args"].get("state") != "directory":
            continue
        loop = r["task"].get("loop") or r["task"].get("with_items")
        if isinstance(loop, list):
            for item in loop:
                a = dict(r["args"])
                if isinstance(item, dict):
                    for k, v in a.items():
                        if isinstance(v, str):
                            m = re.fullmatch(r"\{\{\s*item\.(\w+)\s*\}\}", v.strip())
                            if m:
                                a[k] = item.get(m.group(1))
                    found[a.get("path")] = a
                else:
                    a["path"] = item if "item" in str(r["args"].get("path")) else a.get("path")
                    found[a["path"]] = a
        else:
            found[r["args"].get("path")] = r["args"]
    return found


class Folders(unittest.TestCase):
    def setUp(self):
        self.dirs = directory_tasks()

    def check(self, path, mode):
        self.assertIn(path, self.dirs, f"the role must create {path} with an explicit mode")
        a = self.dirs[path]
        self.assertEqual(a.get("owner"), "root", path)
        self.assertEqual(a.get("group"), "root", path)
        self.assertEqual(lib.mode_value(a.get("mode")), mode, path)

    def test_public_and_its_parent_are_0755(self):
        self.check(lib.BASE, 0o755)
        self.check(lib.PUBLIC, 0o755)

    def test_state_is_0700(self):
        self.check(lib.STATE, 0o700)

    def test_config_folder_is_root_only_to_write(self):
        self.assertIn("/etc/backbar-monitor", self.dirs)
        a = self.dirs["/etc/backbar-monitor"]
        self.assertEqual(a.get("owner"), "root")
        m = lib.mode_value(a.get("mode"))
        self.assertIsNotNone(m)
        self.assertEqual(m & 0o022, 0, "/etc/backbar-monitor is writable by group or others")

    def test_no_recursive_mode_change(self):
        # recurse: true on the public folder would re-mode the published files
        # on every play; on the state folder it is pointless.
        for p, a in self.dirs.items():
            if str(p).startswith(lib.BASE):
                self.assertNotIn(a.get("recurse"), (True, "true", "yes"), p)


class UnitFiles(unittest.TestCase):
    def test_units_are_installed_root_0644(self):
        rows = [r for r in lib.flatten() if r["module"] == "copy"
                and (lib.UNIT in str(r["args"].get("src", "")) or lib.UNIT in str(r["task"].get("loop", "")))]
        self.assertTrue(rows, "the role copies the service and timer from files/")
        for r in rows:
            a = r["args"]
            self.assertTrue(str(a.get("dest", "")).startswith("/etc/systemd/system/"))
            self.assertEqual(a.get("owner"), "root")
            self.assertEqual(lib.mode_value(a.get("mode")), 0o644)


class Service(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.u = parse_unit(SERVICE)
        cls.s = cls.u.get("Service", {})

    def v(self, key):
        return one(self.u, "Service", key)

    def test_oneshot_runs_the_pinned_binary_with_its_config(self):
        self.assertEqual(self.v("Type"), "oneshot")
        self.assertEqual(self.v("ExecStart"), f"{lib.BINARY} -config {lib.CONFIG}")
        self.assertIsNone(self.v("User"), "runs as root (it reads root-only evidence)")
        self.assertNotIn("Install", self.u, "the service is started by the timer only")

    def test_umask_keeps_public_files_readable(self):
        self.assertEqual(self.v("UMask"), "0022")

    def test_sandbox(self):
        self.assertEqual(self.v("ProtectSystem"), "strict")
        self.assertEqual(self.v("PrivateNetwork"), "true")
        self.assertEqual(self.v("NoNewPrivileges"), "true")
        self.assertEqual(self.v("PrivateTmp"), "true")
        self.assertIn(self.v("ProtectHome"), ("read-only", "true", "tmpfs"))
        self.assertEqual(self.v("CapabilityBoundingSet"), "CAP_DAC_READ_SEARCH")
        self.assertNotIn("AmbientCapabilities", self.s)
        self.assertEqual(self.v("RestrictAddressFamilies"), "AF_UNIX")
        self.assertEqual(self.v("MemoryDenyWriteExecute"), "true")

    def test_writes_only_its_two_folders(self):
        rw = []
        for v in self.s.get("ReadWritePaths", []):
            rw += v.split()
        rw = {p.lstrip("-+") for p in rw}
        self.assertIn(lib.BASE, rw)
        self.assertLessEqual(rw, {lib.BASE, lib.RUNDIR},
                             "ReadWritePaths names only /var/lib/backbar-monitor and /run/backbar-monitor")
        for key in ("StateDirectory", "LogsDirectory", "CacheDirectory", "ConfigurationDirectory",
                    "BindPaths"):
            self.assertNotIn(key, self.s, f"{key} adds a writable path")
        rd = self.s.get("RuntimeDirectory", [])
        self.assertIn(rd, ([], ["backbar-monitor"]))

    def test_run_folder_exists_inside_the_sandbox(self):
        # ProtectSystem=strict leaves /run read-only, so `mkdir -p
        # /run/backbar-monitor` in ExecStartPre cannot create it, and a
        # missing ReadWritePaths entry fails the unit (226/NAMESPACE) after
        # every reboot. RuntimeDirectory= creates it for each run.
        self.assertEqual(self.v("RuntimeDirectory"), "backbar-monitor")
        self.assertEqual(self.v("RuntimeDirectoryMode"), "0700")

    def test_journal_export_stays_private(self):
        pre = " ".join(self.s.get("ExecStartPre", []))
        self.assertIn(lib.RUNDIR + "/deploy-journal.json", pre)
        self.assertRegex(pre, r"umask 0?77\b", "the journal export is written 0600")
        self.assertNotIn(lib.PUBLIC, pre, "the raw journal must not land in the published folder")

    def test_resources_are_bounded(self):
        self.assertEqual(self.v("MemoryMax"), "64M")
        self.assertEqual(self.v("CPUQuota"), "20%")
        self.assertEqual(self.v("Nice"), "19")
        self.assertEqual(self.v("IOSchedulingClass"), "idle")
        self.assertIsNotNone(self.v("TimeoutStartSec"))


class Timer(unittest.TestCase):
    def test_every_thirty_seconds(self):
        u = parse_unit(TIMER)
        self.assertEqual(one(u, "Timer", "OnUnitActiveSec"), "30")
        self.assertEqual(one(u, "Timer", "OnBootSec"), "60")
        self.assertIn(one(u, "Timer", "Persistent"), (None, "false"))
        self.assertEqual(one(u, "Install", "WantedBy"), "timers.target")


class DryRun(unittest.TestCase):
    def test_the_timer_is_enabled_through_the_shared_unit_task(self):
        rows = [r for r in lib.flatten()
                if r["module"] == "systemd" and r["args"].get("enabled") is True]
        self.assertEqual(len(rows), 1, "one task enables the timer")
        task = rows[0]["task"]
        self.assertTrue(rows[0].get("shared"), "enable the timer with include_role: systemd-unit")
        self.assertEqual(rows[0]["args"]["name"], lib.UNIT + ".timer")
        for key in ("register", "failed_when", "ignore_errors"):
            self.assertNotIn(key, task, "the shared task owns the dry-run decision")


if __name__ == "__main__":
    unittest.main(verbosity=2)
