#!/usr/bin/env python3
"""Tests for sqlite-snapshot.py's staging guards, and that it opens each
database as its owner, within its folder. Those tests need root, and are
skipped without it.
Run: sudo python3 ansible/roles/backup/files/test_sqlite_snapshot.py"""

import contextlib
import errno
import importlib.util
import io
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock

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

    def test_a_copy_keeps_the_time_of_the_database(self):
        stage = os.path.join(self.tmp, "stage")
        os.mkdir(stage)
        os.utime(self.db, (1700000000, 1700000000))
        self.assertEqual(self.run_snap(stage).returncode, 0)
        self.assertEqual(os.stat(stage + self.db).st_mtime, 1700000000)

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

        def failing(db, top, work, prepare):
            with open(stage + db + ".partial", "w") as f:
                f.write("half a copy")
            raise RuntimeError("the copy failed part way")

        mod.read = failing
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


OWNER, OTHER = 4321, 5432  # users that own nothing else


@unittest.skipUnless(os.geteuid() == 0, "only root can open a database as its owner")
class AsItsOwner(unittest.TestCase):
    """Each database is opened as its owner, within its folder."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        os.chmod(self.tmp, 0o755)
        self.volume = os.path.join(self.tmp, "volume")
        self.app = os.path.join(self.volume, "app")
        self.db = os.path.join(self.app, "app.db")
        for folder in (self.volume, self.app):
            os.mkdir(folder)
            os.chown(folder, OWNER, OWNER)
        self.write(self.db, "own", OWNER)
        spec = importlib.util.spec_from_file_location("sqlite_snapshot", SCRIPT)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.stage = os.path.join(self.tmp, "stage")
        os.mkdir(self.stage)
        self.dest = self.stage + self.db

    def python(self, code, *args, user=OWNER, **kw):
        return subprocess.Popen([sys.executable, "-c", code, *args], text=True, user=user, group=user,
                                extra_groups=[], cwd="/", **kw)

    def write(self, path, word, owner, mode="delete"):
        code = ("import sqlite3, sys\n"
                "c = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
                "c.execute('pragma journal_mode=' + sys.argv[3])\n"
                "c.execute('create table if not exists t(x)')\n"
                "c.execute('insert into t values (?)', (sys.argv[2],))\n"
                "c.close()\n")
        self.assertEqual(self.python(code, path, word, mode, user=owner).wait(), 0)

    def busy(self, path, owner=OWNER):
        """An app, in a process of its own, that holds the database at path open
        in WAL mode. Returns a function that adds a row, which stays in the -wal."""
        code = ("import sqlite3, sys\n"
                "c = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
                "c.execute('pragma journal_mode=wal')\n"
                "c.execute('pragma wal_autocheckpoint=0')\n"
                "for line in sys.stdin:\n"
                "    c.execute('insert into t values (?)', (line.strip(),))\n"
                "    print('written', flush=True)\n")
        app = self.python(code, path, user=owner, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(app.communicate)

        def add(word):
            app.stdin.write(word + "\n")
            app.stdin.flush()
            self.assertEqual(app.stdout.readline(), "written\n")
        return add

    def then(self, change, times=99):
        """Run change each time a database has been looked at and is about to be
        opened."""
        real, calls = self.mod.look, []

        def look(folder, name):
            found = real(folder, name)
            if len(calls) < times:
                calls.append(name)
                change()
            return found
        self.mod.look = look
        return calls

    def snapshot(self):
        self.mod.snapshot(self.db, self.dest, self.volume)

    def rows(self):
        c = sqlite3.connect(self.dest)
        try:
            return [x for x, in c.execute("select x from t")]
        finally:
            c.close()

    def refused(self, says=""):
        with self.assertRaises((self.mod.Failed, RuntimeError, OSError, sqlite3.Error)) as caught:
            self.snapshot()
        self.assertIn(says, str(caught.exception))
        self.assertEqual(os.listdir(os.path.dirname(self.dest)), [])

    def test_the_database_is_read_by_its_owner_within_its_folder(self):
        os.chown(self.db, OWNER, OTHER)
        said = self.mod.read(self.db, self.volume,
                             lambda src, _: [os.getuid(), os.geteuid(), os.getgid(), os.getgroups(), os.listdir("/")])
        self.assertEqual(said, [OWNER, OWNER, OTHER, [], ["app.db"]])
        self.assertEqual(os.geteuid(), 0)

    def test_the_open_folder_is_the_one_that_is_read(self):
        def rename():
            os.rename(self.app, self.app + ".before")
            os.mkdir(self.app)
        self.then(rename, times=1)
        self.snapshot()
        self.assertEqual(self.rows(), ["own"])

    def test_a_link_in_the_path_is_refused(self):
        os.rename(self.app, self.app + ".before")
        os.symlink("app.before", self.app)
        self.refused("a link is in its path")

    def test_a_slow_step_is_ended_on_time(self):
        self.mod.OPEN_LIMIT = self.mod.READ_LIMIT = 1
        connect = self.mod.connect

        def stops(*args):
            # A process that has stopped cannot act on its own alarm.
            os.kill(os.getpid(), signal.SIGSTOP)
        for slow in (lambda *a: time.sleep(60), stops):
            self.mod.connect = slow
            start = time.monotonic()
            self.refused("it took too long to open")
            self.assertLess(time.monotonic() - start, 5)
        self.mod.connect = connect
        with self.assertRaisesRegex(self.mod.Failed, "too long to read"):
            self.mod.read(self.db, self.volume, stops)
        self.assertRaises(ChildProcessError, os.waitpid, -1, 0)  # none is left

    def test_opening_has_a_limit_for_all_databases_together(self):
        for name in ("b.db", "c.db", "d.db"):
            self.write(os.path.join(self.app, name), name, OWNER)
        self.mod.read(self.db, self.volume, lambda src, _: time.sleep(1.2))
        self.assertLess(self.mod.opening, 0.5)
        self.mod.OPEN_LIMIT = self.mod.OPENING_LIMIT = 1
        self.mod.connect = lambda *a: time.sleep(60)
        calls = self.then(lambda: None)
        status, said, err = self.main()
        self.assertEqual((status, said, len(calls)), (3, b"", 1))
        self.assertIn("so the rest of these databases were not copied", err)

    def test_the_files_beside_a_database_belong_to_its_owner(self):
        self.write(self.db, "own", OWNER, "wal")
        add = self.busy(self.db)
        add("in the wal")
        self.snapshot()
        self.assertEqual(self.rows(), ["own", "own", "in the wal"])
        os.remove(self.db + "-shm")  # so that the copy has to make one
        self.assertEqual(self.mod.read(self.db, self.volume, lambda src, _: "read"), "read")
        for name in os.listdir(self.app):
            self.assertEqual(os.stat(os.path.join(self.app, name)).st_uid, OWNER, name)

    def test_a_database_in_a_folder_that_its_owner_cannot_write_in(self):
        for mode in ("delete", "wal"):
            with self.subTest(mode):
                self.write(self.db, mode, OWNER, mode)
                os.chown(self.app, 0, 0)
                self.assertEqual(os.listdir(self.app), ["app.db"])
                self.snapshot()
                self.assertEqual(self.rows()[-1], mode)
                self.assertEqual(os.listdir(self.app), ["app.db"])
                self.assertEqual(self.mod.check(self.volume, self.db), 0)
                os.chown(self.app, OWNER, OWNER)
        # A journal that has to be rolled back is never passed over.
        self.write(self.db, "x", OWNER)
        with open(self.db + "-journal", "wb") as f:
            f.write(b"\xd9\xd5\x05\xf9\x20\xa1\x63\xd7" + b"\0" * 504)
        os.chown(self.app, 0, 0)
        with contextlib.suppress(FileNotFoundError):
            os.remove(self.dest)
        with self.assertRaises((self.mod.Failed, RuntimeError)) as caught:
            self.snapshot()
        self.assertNotIn("it changed", str(caught.exception))
        os.remove(self.db + "-journal")
        os.chown(self.app, OWNER, OWNER)
        self.write(self.db, "wal", OWNER, "wal")
        # Such a WAL database is read as it stands, so a change is not accepted.
        os.chown(self.app, 0, 0)
        with self.assertRaisesRegex(RuntimeError, "it changed while it was being read"):
            self.mod.read(self.db, self.volume, lambda src, _: os.utime("app.db"))

    def test_a_database_that_root_owns(self):
        for path in (self.app, self.db):
            os.chown(path, 0, 0)
        self.snapshot()
        self.assertEqual(self.rows(), ["own"])

    def test_a_database_replaced_by_its_app_is_tried_again(self):
        new = os.path.join(self.app, "new.db")
        self.write(new, "newer", OWNER)
        calls = self.then(lambda: os.replace(new, self.db), times=1)
        self.snapshot()
        self.assertEqual((self.rows(), len(calls)), (["newer"], 1))
        # So is one that is away for a moment.
        self.mod.time = type("Time", (), {"sleep": lambda _: os.rename(new, self.db), "monotonic": time.monotonic})
        self.then(lambda: os.rename(self.db, new), times=1)
        self.snapshot()
        self.assertEqual(self.rows(), ["newer"])

    def test_a_database_replaced_while_sqlite_opens_it_is_tried_again(self):
        new, real = os.path.join(self.app, "new.db"), self.mod.connect
        self.write(new, "newer", OWNER)

        def connect(name, options):
            src = real(name, options)
            if os.path.exists("new.db"):
                os.replace("new.db", name)
            return src
        self.mod.connect = connect
        self.snapshot()
        self.assertEqual(self.rows(), ["newer"])

    def main(self):
        """The exit status, stdout and stderr of a run on the volume."""
        out, err, argv = io.BytesIO(), io.StringIO(), sys.argv
        sys.argv = [SCRIPT, self.stage, self.volume]
        try:
            with self.assertRaises(SystemExit) as end, contextlib.redirect_stderr(err), \
                    contextlib.redirect_stdout(io.TextIOWrapper(out, write_through=True)) as text:
                self.mod.main()
            said = out.getvalue()
            text.detach()
        finally:
            sys.argv = argv
        return end.exception.code, said, err.getvalue()

    def test_a_database_that_has_gone_is_listed_and_has_no_copy(self):
        # Listed, so that the caller leaves the live file out if it comes back.
        self.then(lambda: os.path.exists(self.db) and os.remove(self.db))
        databases = self.mod.databases
        self.mod.databases = lambda path: list(databases(path))  # both, whichever comes first
        other = os.path.join(self.app, "stays.db")
        self.write(other, "stays", OWNER)
        status, said, err = self.main()
        self.assertEqual(status, 0, err)
        self.assertIn("no longer there", err)
        self.assertEqual(sorted(said.split(b"\0")), sorted([b"", os.fsencode(self.db), os.fsencode(other)]))
        self.assertEqual(os.listdir(os.path.dirname(self.dest)), ["stays.db"])

    def test_a_database_that_has_gone_is_noted(self):
        gone = os.path.join(self.tmp, "gone")
        self.then(lambda: os.path.exists(self.db) and os.remove(self.db))
        with unittest.mock.patch.dict(os.environ, SQLITE_SNAPSHOT_GONE_LIST=gone):
            self.assertEqual(self.main()[0], 0)
        with open(gone, "rb") as f:
            self.assertEqual(f.read(), os.fsencode(self.db) + b"\0")

    def claim(self, size):
        """Write this size into the database's header."""
        os.truncate(self.db, size)
        with open(self.db, "r+b") as f:
            f.seek(28)
            f.write((size // 4096).to_bytes(4, "big"))

    def free(self):
        disk = os.statvfs(self.stage)
        return disk.f_bavail * disk.f_frsize

    def test_a_copy_must_leave_the_reserve_free(self):
        self.write(self.db, "x" * 100000, OWNER)
        self.mod.RESERVE = self.free() - (50 << 20)
        self.mod.snapshot(self.db, self.dest, self.volume)
        self.claim(1 << 30)
        self.assertLess(os.stat(self.db).st_blocks * 512, 1 << 20)
        with self.assertRaises(self.mod.NoSpace):
            self.mod.snapshot(self.db, self.dest, self.volume)
        self.assertEqual(os.listdir(os.path.dirname(self.dest)), ["app.db"])
        space = os.path.join(self.tmp, "space")
        with unittest.mock.patch.dict(os.environ, SQLITE_SNAPSHOT_SPACE_FILE=space):
            self.assertEqual(self.main()[0], 1)
        with open(space) as f:
            self.assertRegex(f.read(), r"\A97[0-9]\Z")

    def test_a_disk_that_is_full_already_is_reported(self):
        space = os.path.join(self.tmp, "space")
        self.mod.RESERVE = self.free() + (50 << 20)
        for error in (OSError(errno.ENOSPC, "No space left on device"), self.mod.Failed("disk is full", 13)):
            with unittest.mock.patch.dict(os.environ, SQLITE_SNAPSHOT_SPACE_FILE=space), \
                    unittest.mock.patch.object(self.mod, "snapshot", side_effect=error):
                self.assertEqual(self.main()[0], 1)
            with open(space) as f:
                self.assertRegex(f.read(), r"\A[45][0-9]\Z")
            os.remove(space)

    def test_small_copies_may_use_the_reserve(self):
        self.mod.RESERVE = self.free() + (1 << 30)
        self.write(self.db, "x" * 100000, OWNER)
        size = os.path.getsize(self.db)
        for i in range(3):
            self.write(os.path.join(self.app, f"{i}.db"), "x" * 100000, OWNER)
        self.mod.SMALL = 3 * size
        # Three of the four, which are of one size.
        self.assertEqual(self.main()[0], 1)
        self.assertEqual(len(os.listdir(os.path.dirname(self.dest))), 3)

    def test_a_database_that_comes_back_is_copied(self):
        away, sleeps = self.db + ".away", []

        def sleep(_):
            sleeps.append(1)
            if len(sleeps) == 3:  # after the first three attempts
                os.rename(away, self.db)
        self.mod.time = type("Time", (), {"sleep": staticmethod(sleep), "monotonic": staticmethod(time.monotonic)})
        self.then(lambda: os.rename(self.db, away), times=1)
        status, said, err = self.main()
        self.assertEqual((status, said, err), (0, os.fsencode(self.db) + b"\0", ""))
        self.assertEqual(self.rows(), ["own"])

    def test_a_wal_that_appears_as_it_is_read_is_tried_again(self):
        self.write(self.db, "wal", OWNER, "wal")
        os.chown(self.app, 0, 0)
        real, wal = self.mod.in_use, self.db + "-wal"
        calls = self.then(lambda: os.path.exists(wal) and os.remove(wal))
        self.mod.in_use = lambda name: len(calls) == 1 or real(name)
        self.snapshot()
        self.assertEqual((self.rows(), len(calls)), (["own", "wal"], 2))

    def test_a_busy_wal_database_is_copied_with_what_is_only_in_its_wal(self):
        add = self.busy(self.db)
        add("in the wal")
        self.assertGreater(os.path.getsize(self.db + "-wal"), 0)
        self.snapshot()
        self.assertEqual(self.rows(), ["own", "in the wal"])
        add("later")
        self.snapshot()
        self.assertEqual(self.rows(), ["own", "in the wal", "later"])

    def test_a_damaged_database_is_not_copied(self):
        self.write(self.db, "x" * 9000, OWNER)
        with open(self.db, "r+b") as f:
            f.seek(4096)
            f.write(b"\xff" * 4096)
        self.refused()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.mod.check(self.volume, self.db), 1)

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
        for folder in (self.volume, self.app):
            os.chown(folder, 0, 0)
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


class TheDailyCheck(AsItsOwner):
    """The same tests on --check, which vps-sqlite-watch runs."""

    def setUp(self):
        super().setUp()
        real = self.mod.read

        def read(db, top, work, *prepare):
            value, self.seen = real(db, top, lambda src, ready: [
                work(src, ready), [x for x, in src.execute("select x from t")]], *prepare)
            return value
        self.mod.read = read

    def snapshot(self):
        os.makedirs(os.path.dirname(self.dest), exist_ok=True)
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            status = self.mod.check(self.volume, self.db)
        self.assertRegex(said.getvalue(), r"^[0-9]+\n.")
        if status:
            raise RuntimeError(f"{status}: {said.getvalue()}")

    def rows(self):
        return self.seen

    def test_the_exit_statuses(self):
        def check(path=self.db):
            with contextlib.redirect_stdout(io.StringIO()):
                return self.mod.check(self.volume, path)
        with open(os.path.join(self.app, "text.db"), "w") as f:
            f.write("not a database")
        self.assertEqual((check(), check(f.name)), (0, 4))

        def unexpected(*args):
            raise KeyError("x")
        self.mod.read = unexpected
        self.assertEqual(check(), 3)


if __name__ == "__main__":
    unittest.main()
