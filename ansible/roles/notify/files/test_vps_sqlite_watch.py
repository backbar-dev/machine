#!/usr/bin/env python3
"""Tests for vps-sqlite-watch. Run: sudo python3 ansible/roles/notify/files/test_vps_sqlite_watch.py"""
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "vps-sqlite-watch")
HELPER = os.path.join(HERE, "../../backup/files/sqlite-snapshot.py")
WITH_LIMIT = os.path.join(HERE, "../../backup/files/with-limit")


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

    def watch(self, helper=HELPER, status=0, limit="600"):
        r = subprocess.run(["bash", SCRIPT], capture_output=True, text=True, errors="replace", env={
            **os.environ, "PATH": f"{self.tmp}/bin:{os.environ['PATH']}",
            "SQLITE_SNAPSHOT_HELPER": helper, "WITH_LIMIT": WITH_LIMIT, "SECRET": "x", "SQLITE_WATCH_VOLUME_LIMIT": limit,
            "SQLITE_WATCH_VOLUMES_DIR": f"{self.tmp}/volumes", "VPS_NOTIFY_STATE_DIR": f"{self.tmp}/state"})
        self.assertEqual(r.returncode, status, r.stderr)
        return r.stdout + r.stderr

    def helper(self, body):
        """A stand-in for the backup's program, which records how it is called."""
        path = os.path.join(self.tmp, "helper.py")
        with open(path, "w") as f:
            f.write(f"import os, sys\nwith open({self.tmp + '/calls'!r}, 'a') as f:\n"
                    f"    print(*sys.argv[1:], 'SECRET' in os.environ, sep='|', file=f)\n{body}\n")
        return path

    def calls(self):
        with open(self.tmp + "/calls") as f:
            return f.read().splitlines()

    def test_the_backups_program_opens_each_database(self):
        path = self.database("app.db")
        self.assertIn("checked 1 SQLite files: 0 corrupt", self.watch(self.helper("print('5\\nok')")))
        # It is not given this script's environment.
        self.assertEqual(self.calls(), [f"--check|{self.tmp}/volumes|{path}|False"])

    def test_a_program_that_does_not_work_fails_the_run(self):
        self.database("app.db")
        os.mkdir(self.tmp + "/state")
        os.mkdir(self.tmp + "/state/sqlite")
        state = self.tmp + "/state/sqlite/app__data_app.db.state"
        with open(state, "w") as f:
            f.write("corrupt\n")
        for helper in ("/nowhere/helper.py", self.helper("raise KeyError"), self.helper("print('5'); sys.exit(2)")):
            self.assertIn("the SQLite check does not work", self.watch(helper, status=1))
        self.assertFalse(os.path.exists(self.alerts))
        self.assertTrue(os.path.exists(state))

    def test_a_corrupt_database_that_cannot_be_read_stays_corrupt(self):
        path = self.database("app.db")
        self.watch(self.helper("print('5\\nbad page'); sys.exit(1)"))
        for _ in range(2):
            with open(path, "wb") as f:
                f.write(b"x" * 5000)
            self.assertIn("checked 1 SQLite files: 1 corrupt", self.watch())
        # Another file that is not a database is still passed over.
        with open(self.data + "/other.db", "w") as f:
            f.write("text")
        self.assertIn("checked 1 SQLite files: 1 corrupt", self.watch())
        with open(self.alerts) as f:
            self.assertEqual(len(f.read().splitlines()), 1)
        os.remove(path)
        self.database("app.db")
        self.assertIn("checked 1 SQLite files: 0 corrupt", self.watch())

    def test_each_volume_has_a_limit_in_all(self):
        for name in ("a.db", "b.db", "c.db"):
            self.database(name)
        first = self.data
        self.data = os.path.join(self.tmp, "volumes", "other", "_data")
        os.makedirs(self.data)
        self.database("e.db")
        slow = self.helper(f"import time\nif {first!r} in sys.argv[3]: time.sleep(30)\nprint('5\\nok')")
        said = self.watch(slow, status=1, limit="2")
        self.assertIn("checked 1 SQLite files: 0 corrupt, 3 could not be checked", said)
        self.assertEqual((sum(first in c for c in self.calls()), sum(self.data in c for c in self.calls())), (1, 1))

    def test_each_volume_has_a_limit_on_opening(self):
        for name in ("a.db", "b.db", "c.db", "d.db"):
            self.database(name)
        first = self.data
        self.data = os.path.join(self.tmp, "volumes", "other", "_data")
        os.makedirs(self.data)
        self.database("e.db")
        said = self.watch(self.helper("print('100000\\nlocked'); sys.exit(3)"), status=1)
        self.assertEqual(said.count("the databases of app took too long"), 1)
        self.assertIn("checked 0 SQLite files: 0 corrupt, 5 could not be checked", said)
        self.assertEqual((sum(first in c for c in self.calls()), sum(self.data in c for c in self.calls())), (2, 1))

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

    @unittest.skipIf(sys.platform == "darwin", "macOS refuses such a name")
    def test_a_name_that_is_not_valid_utf_8_is_checked(self):
        paths = [os.fsencode(self.database(os.fsdecode(n))) for n in (b"a\xff*.db", b"b\xc3.db", b"c.db")]
        self.assertIn("checked 3 SQLite files: 0 corrupt, 0 could not be checked", self.watch())
        with open(paths[0], "r+b") as f:
            f.seek(4096)
            f.write(b"\xff" * 4096)
        self.assertIn("checked 3 SQLite files: 1 corrupt", self.watch())
        self.assertEqual(len(self.alert_lines()), 1)

    def test_a_title_names_the_volume_and_never_the_file(self):
        name = "Jane Citizen jane@example.org call 0400000000.db"
        for volume, where in (("deploy_app-1.x", "the volume deploy_app-1.x"), ("jane citizen", "a volume")):
            self.data = os.path.join(self.tmp, "volumes", volume, "_data")
            os.makedirs(self.data)
            path = self.database(name)
            self.watch(self.helper("print('5\\nbad page'); sys.exit(1)"))
            self.watch()
            self.assertEqual(self.alert_lines(), [f"SQLite database corrupt in {where}".encode(),
                                                  f"SQLite database healthy again in {where}".encode()])
            os.remove(path)
            os.remove(self.alerts)

    def alert_lines(self):
        with open(self.alerts, "rb") as f:
            return f.read().splitlines()


if __name__ == "__main__":
    unittest.main()
