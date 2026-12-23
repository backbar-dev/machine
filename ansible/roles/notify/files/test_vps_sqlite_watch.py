#!/usr/bin/env python3
"""Tests for vps-sqlite-watch: how it reads a database's file name.
Run: python3 ansible/roles/notify/files/test_vps_sqlite_watch.py"""
import os
import sqlite3
import subprocess
import tempfile
import unittest

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vps-sqlite-watch")


class Names(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)
        self.data = os.path.join(self.tmp, "volumes", "app", "_data")
        os.makedirs(self.data)
        os.mkdir(os.path.join(self.tmp, "bin"))
        self.alerts = os.path.join(self.tmp, "alerts")
        notify = os.path.join(self.tmp, "bin", "vps-notify")
        with open(notify, "w") as f:
            f.write(f'#!/bin/sh\necho "$1" >>"{self.alerts}"\n')
        os.chmod(notify, 0o755)

    def database(self, name):
        path = os.path.join(self.data, name)
        c = sqlite3.connect(path)
        c.execute("create table t(x)")
        c.executemany("insert into t values (?)", [("x" * 500,)] * 50)
        c.commit()
        c.close()
        return path

    def watch(self):
        r = subprocess.run(["bash", SCRIPT], capture_output=True, text=True, env={
            **os.environ, "PATH": f"{self.tmp}/bin:{os.environ['PATH']}",
            "SQLITE_WATCH_VOLUMES_DIR": f"{self.tmp}/volumes", "VPS_NOTIFY_STATE_DIR": f"{self.tmp}/state"})
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_every_character_of_a_name_is_part_of_the_name(self):
        names = ["plain.db", "a?mode=rwc&b=.db", "a%62.db", "a#b.db", "a b'\"é.db"]
        paths = [self.database(n) for n in names]
        self.assertIn("checked 5 SQLite files: 0 corrupt, 0 could not be checked", self.watch())
        self.assertEqual(sorted(os.listdir(self.data)), sorted(names))
        # Each is the file that was read: one that is damaged is reported.
        for path in paths:
            with open(path, "r+b") as f:
                f.seek(4096)
                f.write(b"\xff" * 4096)
        self.assertIn("checked 5 SQLite files: 5 corrupt", self.watch())
        with open(self.alerts) as f:
            self.assertEqual(len(f.read().splitlines()), 5)
        self.assertEqual(sorted(os.listdir(self.data)), sorted(names))


if __name__ == "__main__":
    unittest.main()
