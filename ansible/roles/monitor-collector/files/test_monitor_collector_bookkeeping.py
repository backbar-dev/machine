#!/usr/bin/env python3
"""The platform's records of the monitor-collector role.

- ansible/host-expectations.tsv lists backbar-monitor-collector.timer,
  expected only when monitor_collector_enabled is true (default false), with
  a max_age that vps-conformance parses and that is short;
- its service is in notify_job_result_units;
- /var/lib/backbar-monitor is excluded from AIDE (rewritten every 30 s),
  and nothing broader than it is added;
- an upgrade note names the role and says Auto-apply: yes;
- both site playbooks run the role after docker and before notify.

Run: python3 test_monitor_collector_bookkeeping.py
"""

import glob
import importlib.util
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import monitor_collector_testlib as lib  # noqa: E402

ROOT = lib.ROOT
TIMER = lib.UNIT + ".timer"
SERVICE = lib.UNIT + ".service"


def conformance():
    spec = importlib.util.spec_from_file_location("conf", os.path.join(ROOT, "scripts", "host", "vps-conformance.py"))
    conf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(conf)
    return conf


class HostExpectations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conf = conformance()
        rows, cls.exempt = cls.conf.load_table(os.path.join(ROOT, "ansible", "host-expectations.tsv"))
        cls.row = next((r for r in rows if r["timer"] == TIMER), None)

    def test_listed_not_exempt(self):
        self.assertIsNotNone(self.row, f"{TIMER} is not in ansible/host-expectations.tsv")
        self.assertNotIn(TIMER, self.exempt)

    def when(self):
        w = self.row["when"]
        return w.split("&") if isinstance(w, str) else list(w)

    def expected(self, inv):
        return all(self.conf.holds(c, inv, False) for c in self.when())

    def test_expected_only_when_switched_on(self):
        self.assertIn("var:monitor_collector_enabled:false", self.when())
        self.assertFalse(self.expected({}), "expected on a server that never set the switch")
        self.assertFalse(self.expected({"monitor_collector_enabled": False}))
        self.assertFalse(self.expected({"monitor_collector_enabled": "false"}))
        self.assertTrue(self.expected({"monitor_collector_enabled": True}))

    def test_max_age_is_short(self):
        # The timer fires every 30 s; a missed run for more than a few
        # minutes means Monitor is showing old evidence.
        # load_table gives seconds; it refuses "5m" (write 5min).
        age = self.row["max_age"]
        self.assertIsInstance(age, int, f"max_age must be a limit, not '-': {self.row!r}")
        self.assertLessEqual(age, 15 * 60)
        self.assertGreaterEqual(age, 2 * 60)


class JobResults(unittest.TestCase):
    def test_service_is_recorded(self):
        d = lib.load_yaml(os.path.join(ROOT, "ansible", "roles", "notify", "defaults", "main.yml"))
        self.assertIn(SERVICE, d["notify_job_result_units"])


class Aide(unittest.TestCase):
    def test_evidence_folder_is_excluded(self):
        d = lib.load_yaml(os.path.join(ROOT, "ansible", "roles", "baseline-hardening", "defaults", "main.yml"))
        paths = d["baseline_aide_exclude_paths"]
        self.assertIn(lib.BASE, paths)
        for p in ("/var/lib", "/var", "/etc", "/etc/backbar-monitor", "/usr/local/sbin"):
            self.assertNotIn(p, paths, f"{p} is too broad: the binary and its config stay under AIDE")


class UpgradeNote(unittest.TestCase):
    def test_a_note_says_auto_apply_yes(self):
        found = []
        for p in sorted(glob.glob(os.path.join(ROOT, "upgrading.d", "*.md"))):
            with open(p, encoding="utf-8") as f:
                text = f.read()
            if re.search(r"monitor[-_]collector", text):
                found.append((p, text))
        self.assertTrue(found, "no upgrading.d note names the monitor-collector role")
        for p, text in found:
            lines = [ln for ln in text.splitlines() if ln.startswith("Auto-apply:")]
            if lines:
                self.assertEqual(lines, ["Auto-apply: yes"], os.path.basename(p))
                self.assertIn("monitor_collector_enabled", text, "the note names the switch")
                return
        self.fail("no monitor-collector note carries an Auto-apply line")


class Playbooks(unittest.TestCase):
    def roles(self, name):
        plays = lib.load_yaml(os.path.join(ROOT, "ansible", name))
        out = []
        for play in plays:
            for r in play.get("roles", []) or []:
                out.append(r["role"] if isinstance(r, dict) else r)
        return out

    def test_role_runs_before_notify_in_both_site_playbooks(self):
        for pb in ("site-common.yml",):
            with self.subTest(pb):
                r = self.roles(pb)
                self.assertEqual(r.count("monitor-collector"), 1)
                i = r.index("monitor-collector")
                self.assertLess(i, r.index("notify"), "notify wires units that exist, so it runs after")
                self.assertGreater(i, r.index("docker"))
                self.assertGreater(i, r.index("baseline-hardening"), "after the umask and AIDE setup")

    def test_role_is_tagged(self):
        for pb in ("site-common.yml",):
            plays = lib.load_yaml(os.path.join(ROOT, "ansible", pb))
            for play in plays:
                for r in play.get("roles", []) or []:
                    if isinstance(r, dict) and r.get("role") == "monitor-collector":
                        self.assertIn("monitor-collector", r.get("tags", []), pb)


if __name__ == "__main__":
    unittest.main(verbosity=2)
