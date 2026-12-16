#!/usr/bin/env python3
"""Tests for sqlite-snapshot.py's staging guards.
Run: python3 ansible/roles/backup/files/test_sqlite_snapshot.py"""

import contextlib
import importlib.util
import io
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

    def test_side_file_names_count_only_beside_a_database(self):
        # r17 A2.2: X-wal, X-shm and X-journal are left out only beside a
        # database X. A database that happens to be named like one, with no
        # X beside it, is copied as a database; app.db's own -wal is not.
        stage = os.path.join(self.tmp, "stage")
        os.mkdir(stage)
        orphan = os.path.join(self.data, "notes-wal")
        shutil.copy(self.db, orphan)
        with open(os.path.join(self.data, "app.db-wal"), "wb") as f:
            f.write(b"SQLite format 3\x00" + b"\x00" * 100)
        r = self.run_snap(stage)
        self.assertEqual(r.returncode, 0, r.stderr)
        listed = set(filter(None, r.stdout.split("\0")))
        self.assertIn(orphan, listed)
        self.assertIn(self.db, listed)
        self.assertNotIn(os.path.join(self.data, "app.db-wal"), listed)

    def test_paths_are_nul_separated_and_a_control_character_is_not_copied(self):
        # A name with a line break must not read as two names.
        stage = os.path.join(self.tmp, "stage")
        os.mkdir(stage)
        odd = os.path.join(self.data, "x\n*")
        shutil.copy(self.db, odd)
        glob = os.path.join(self.data, "[rp]*")
        shutil.copy(self.db, glob)
        r = self.run_snap(stage)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.endswith("\0"))
        self.assertEqual(sorted(r.stdout.split("\0")[:-1]), sorted([self.db, glob]))
        self.assertIn("control character", r.stderr)
        self.assertFalse(os.path.exists(stage + odd))

    def test_a_name_that_is_not_utf8_is_copied_and_listed_as_its_bytes(self):
        stage = os.path.join(self.tmp, "stage")
        os.mkdir(stage)
        odd = os.fsencode(self.data) + b"/x\xff*"
        try:
            shutil.copy(self.db, odd)
        except OSError:  # macOS's APFS refuses a name that is not UTF-8
            self.skipTest("this filesystem refuses a name that is not valid UTF-8")
        r = subprocess.run([sys.executable, SCRIPT, stage, self.data], capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(r.stdout.split(b"\0")[:-1]), sorted([os.fsencode(self.db), odd]))
        self.assertTrue(os.path.isfile(os.fsencode(stage) + odd))

    def test_a_failed_copy_of_an_odd_name_leaves_nothing_in_staging(self):
        # A name that is not UTF-8 and still cannot be copied is backed up as
        # it stands: its .partial is removed, and the name is listed for the
        # alert. The helper is loaded as a module, so the copy can be made to
        # fail and the name treated as not UTF-8 on any filesystem.
        spec = importlib.util.spec_from_file_location("sqlite_snapshot", SCRIPT)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        stage = os.path.join(self.tmp, "stage")
        os.mkdir(stage)
        odd_list = os.path.join(self.tmp, "odd")

        def failing(src, dest):
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest + ".partial", "w") as f:
                f.write("half a copy")
            raise RuntimeError("the copy failed part way")

        mod.snapshot = failing
        mod.utf8 = lambda p: False
        argv, env = sys.argv, dict(os.environ)
        sys.argv = [SCRIPT, stage, self.data]
        os.environ["SQLITE_SNAPSHOT_ODD_LIST"] = odd_list
        err = io.StringIO()
        try:
            with self.assertRaises(SystemExit) as cm, contextlib.redirect_stderr(err):
                mod.main()
        finally:
            sys.argv = argv
            os.environ.clear()
            os.environ.update(env)
        self.assertEqual(cm.exception.code, 0, err.getvalue())
        self.assertIn("backed up as it stands", err.getvalue())
        self.assertFalse(os.path.exists(stage + self.db + ".partial"))
        with open(odd_list, "rb") as f:
            self.assertEqual(f.read(), os.fsencode(self.db) + b"\0")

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
