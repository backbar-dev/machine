#!/usr/bin/env python3
"""Tests for sqlite-snapshot.py's staging guards, and that it opens each
database without following links.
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

        def failing(src, dest, top):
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


class NoLinks(unittest.TestCase):
    """Each database is opened without following links."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.app, self.other = os.path.join(self.tmp, "app"), os.path.join(self.tmp, "other")
        self.db, self.second = os.path.join(self.app, "app.db"), os.path.join(self.other, "app.db")
        for path, word in ((self.db, "own"), (self.second, "other")):
            os.mkdir(os.path.dirname(path))
            self.write(path, word)
        spec = importlib.util.spec_from_file_location("sqlite_snapshot", SCRIPT)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.dest = os.path.join(self.tmp, "stage", "app.db")
        self.calls = 0

    def write(self, path, word):
        c = sqlite3.connect(path, isolation_level=None)
        c.execute("create table if not exists t(x)")
        c.execute("insert into t values (?)", (word,))
        c.close()

    def busy(self, path):
        """An app, in a process of its own, that holds the database at path open
        in WAL mode. Returns a function that adds a row, which stays in the -wal."""
        code = ("import sqlite3, sys\n"
                "c = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
                "c.execute('pragma journal_mode=wal')\n"
                "c.execute('pragma wal_autocheckpoint=0')\n"
                "for line in sys.stdin:\n"
                "    c.execute('insert into t values (?)', (line.strip(),))\n"
                "    print('written', flush=True)\n")
        app = subprocess.Popen([sys.executable, "-c", code, path], text=True,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(app.communicate)

        def add(word):
            app.stdin.write(word + "\n")
            app.stdin.flush()
            self.assertEqual(app.stdout.readline(), "written\n")
        return add

    def around(self, before, after=lambda: None, times=99, **extra):
        """Run before and after around the first `times` opens of the source."""
        real = sqlite3.connect

        class Module:
            def __getattr__(_, name):
                return getattr(sqlite3, name)

            def connect(_, name, **kw):
                if not kw.get("uri") or self.calls >= times:
                    return real(name, **kw)
                self.calls += 1
                before()
                try:
                    return real(name, **kw, **extra)
                finally:
                    after()
        self.mod.sqlite3 = Module()

    def rows(self):
        c = sqlite3.connect(self.dest)
        try:
            return [x for x, in c.execute("select x from t")]
        finally:
            c.close()

    def refused(self):
        with self.assertRaises((RuntimeError, OSError, sqlite3.Error)):
            self.mod.snapshot(self.db, self.dest, self.app)
        self.assertGreater(self.calls, 0)
        self.assertEqual(os.listdir(os.path.dirname(self.dest)), [])

    def swap(self, path, target):
        """(before, after) that put a link to target at path and take it away."""
        def before():
            os.rename(path, path + ".kept")
            os.symlink(target, path)

        def after():
            os.remove(path)
            os.rename(path + ".kept", path)
        return before, after

    def test_a_database_that_becomes_a_link_is_not_copied(self):
        before, _ = self.swap(self.db, self.second)
        self.around(before, times=1)
        self.refused()

    def test_a_link_that_is_put_back_is_not_copied(self):
        self.around(*self.swap(self.db, self.second))
        self.refused()
        self.assertEqual(self.calls, 3)

    def test_a_folder_that_becomes_a_link_and_back_is_not_copied(self):
        self.around(*self.swap(self.app, self.other))
        self.refused()

    def test_a_link_in_the_path_is_refused_even_when_it_stays(self):
        os.symlink(self.other, os.path.join(self.app, "sub"))
        self.db = os.path.join(self.app, "sub", "app.db")
        self.around(lambda: None)
        self.refused()

    def test_a_link_that_only_root_can_make_is_followed(self):
        # The test's folders may be under a /tmp that anybody can write, so
        # that is hidden here at first.
        hide = 0o022

        class Os:
            def __getattr__(_, name):
                return getattr(os, name)

            def fstat(_, fd):
                s = list(os.fstat(fd))
                s[0] &= ~hide
                return os.stat_result(s)
        self.mod.os = Os()
        volume, sub = os.path.join(self.tmp, "_data"), os.path.join(self.app, "sub")
        os.mkdir(volume)
        os.mkdir(sub)
        for folder in (self.tmp, volume):
            os.symlink(self.app, os.path.join(folder, "link"))
        link = os.path.join(self.tmp, "link", "sub")
        parts = link.count("/")
        fd, _ = self.mod.open_folder(link, parts)
        self.addCleanup(os.close, fd)
        self.assertTrue(os.path.samestat(os.fstat(fd), os.stat(sub)))
        # Not at or below the folder named for backup, nor in a volume.
        self.assertRaises(RuntimeError, self.mod.open_folder, link, parts - 2)
        self.assertRaises(RuntimeError, self.mod.open_folder, os.path.join(volume, "link", "sub"), parts + 1)
        # Nor where another user can write.
        os.chmod(self.tmp, 0o777)
        hide = 0
        self.assertRaises(RuntimeError, self.mod.open_folder, link, parts)

    def test_a_wal_that_is_a_link_is_not_copied(self):
        # The file says WAL mode, and its -wal is a link.
        c = sqlite3.connect(self.db)
        c.execute("pragma journal_mode=wal")
        c.close()
        self.busy(self.second)("only in the wal")
        self.assertGreater(os.path.getsize(self.second + "-wal"), 0)
        for side in ("-wal", "-shm"):
            if os.path.exists(self.db + side):
                os.remove(self.db + side)
            os.symlink(self.second + side, self.db + side)
        self.around(lambda: None)
        self.refused()

    def test_a_wal_from_another_folder_is_not_copied(self):
        # SQLite opens the -wal and the -shm at its first read, not with the
        # database.
        c = sqlite3.connect(self.db)
        c.execute("pragma journal_mode=wal")
        c.close()
        self.busy(self.second)("only in the wal")
        swap, put_back = self.swap(self.app, self.other)

        class Connection(sqlite3.Connection):
            def execute(self, sql, *args):
                cursor = super().execute(sql, *args)
                if sql.startswith("SELECT"):
                    put_back()
                return cursor
        self.around(lambda: None, swap, factory=Connection)
        self.refused()

    def test_a_database_replaced_by_its_app_is_tried_again(self):
        new = os.path.join(self.app, "new.db")
        self.write(new, "newer")
        self.around(lambda: None, lambda: os.replace(new, self.db), times=1)
        self.mod.snapshot(self.db, self.dest, self.app)
        self.assertEqual(self.rows(), ["newer"])

    def test_a_busy_wal_database_is_copied_with_what_is_only_in_its_wal(self):
        add = self.busy(self.db)
        add("in the wal")
        self.assertGreater(os.path.getsize(self.db + "-wal"), 0)
        self.mod.snapshot(self.db, self.dest, self.app)
        self.assertEqual(self.rows(), ["own", "in the wal"])
        add("later")
        self.mod.snapshot(self.db, self.dest, self.app)
        self.assertEqual(self.rows(), ["own", "in the wal", "later"])


if __name__ == "__main__":
    unittest.main()
