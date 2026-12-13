#!/usr/bin/env python3
"""Tests for sqlite-snapshot.py's staging guards.
Run: python3 ansible/roles/backup/files/test_sqlite_snapshot.py"""

import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sqlite-snapshot.py")


class StageGuards(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.data = os.path.join(self.tmp, "data")
        os.mkdir(self.data)
        self.db = os.path.join(self.data, "app.db")
        c = sqlite3.connect(self.db)
        c.execute("create table t(x)")
        c.execute("insert into t values (1)")
        c.commit()
        c.close()
        self.cwd = os.path.join(self.tmp, "cwd")
        os.mkdir(self.cwd)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def run_snap(self, stage):
        return subprocess.run([sys.executable, SCRIPT, stage, self.data], cwd=self.cwd,
                              capture_output=True, text=True)

    def test_a_good_stage_copies(self):
        stage = os.path.join(self.tmp, "stage")
        os.mkdir(stage)
        r = self.run_snap(stage)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.isfile(stage + self.db))

    def test_bad_stages_are_refused_and_nothing_is_written(self):
        for stage in ("", "relative/stage", "/", os.path.join(self.tmp, "missing")):
            r = self.run_snap(stage)
            self.assertNotEqual(r.returncode, 0, stage)
            self.assertEqual(os.listdir(self.cwd), [], stage)
        with open(self.db, "rb") as f:
            self.assertEqual(f.read(16), b"SQLite format 3\x00")


if __name__ == "__main__":
    unittest.main()
