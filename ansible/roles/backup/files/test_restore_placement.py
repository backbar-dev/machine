#!/usr/bin/env python3
"""Tests for place_sqlite_copies in restore.sh: a restored copy is written
beneath its volume's folder. As root it also checks the owners.
Run: python3 ansible/roles/backup/files/test_restore_placement.py"""
import os
import re
import stat
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "restore.sh"), encoding="utf-8") as script:
    FUNCTION = re.search(r"^place_sqlite_copies\(\) \{\n.*?^\}\n", script.read(), re.M | re.S)[0]


class Placement(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)
        self.volumes = os.path.join(self.tmp, "volumes")
        self.data = os.path.join(self.volumes, "app", "_data")
        self.elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(self.data)
        os.mkdir(self.elsewhere)
        self.db = os.path.join(self.data, "app.db")

    def write(self, path, text, mode=0o644):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, mode)

    def read(self, path):
        with open(path) as f:
            return f.read()

    def place(self, *paths, patch=""):
        """Place a copy at each path. PATCH is Python run before the script's
        own, to stand in for a call of the operating system."""
        staging = os.path.join(self.tmp, "staging")
        for path in paths:
            self.write(f"{staging}/svc{path}", "restored", 0o600)
        self.write(os.path.join(self.tmp, "patch", "sitecustomize.py"), patch)
        r = subprocess.run(["bash", "-c", FUNCTION + "place_sqlite_copies svc"], capture_output=True, text=True,
                           env={**os.environ, "SQLITE_STAGING_DIR": staging, "VOLUMES_DIR": self.volumes,
                                "PYTHONPATH": os.path.join(self.tmp, "patch")})
        self.assertFalse(os.path.exists(f"{staging}/svc"))
        return r

    def live(self):
        """A database whose newest rows are still in its -wal."""
        for name in ("app.db", "app.db-wal", "app.db-shm"):
            self.write(os.path.join(self.data, name), "live " + name)

    def test_a_copy_takes_the_place_mode_and_owner_of_the_database(self):
        self.write(self.db, "live", 0o640)
        owner = (4321, 4322) if os.geteuid() == 0 else (os.geteuid(), os.stat(self.db).st_gid)
        os.chown(self.db, *owner)
        for side in ("-wal", "-shm", "-journal"):
            self.write(self.db + side, "live")
        r = self.place(self.db)
        self.assertEqual((r.returncode, r.stdout), (0, f"placed {self.db}\n"), r.stderr)
        s = os.stat(self.db)
        self.assertEqual((self.read(self.db), stat.S_IMODE(s.st_mode), (s.st_uid, s.st_gid)), ("restored", 0o640, owner))
        self.assertEqual(os.listdir(self.data), ["app.db"])

    def test_a_new_database_takes_its_folders_owner(self):
        if os.geteuid() == 0:
            os.chown(self.data, 4321, 4322)
        new = os.path.join(self.data, "a", "b.db")
        self.assertEqual(self.place(self.db, new).returncode, 0)
        s, folder = os.stat(self.db), os.stat(self.data)
        self.assertEqual((s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode)), (folder.st_uid, folder.st_gid, 0o644))
        self.assertEqual(self.read(new), "restored")

    def test_only_the_database_itself_is_written(self):
        # Neither a link in place of the database nor one with the name of a
        # temporary file is followed.
        other = os.path.join(self.elsewhere, "other")
        self.write(other, "other", 0o600)
        for name in ("app.db", "app.db.restore-tmp", "app.db-wal"):
            os.symlink(other, os.path.join(self.data, name))
        before = os.stat(other)
        self.assertEqual(self.place(self.db).returncode, 0)
        self.assertEqual(self.read(other), "other")
        after = os.stat(other)
        self.assertEqual((after.st_mode, after.st_uid, after.st_gid), (before.st_mode, before.st_uid, before.st_gid))
        self.assertFalse(os.path.islink(self.db))
        self.assertEqual(self.read(self.db), "restored")

    def test_a_folder_that_is_a_link_stops_the_restore(self):
        os.symlink(self.elsewhere, os.path.join(self.data, "sub"))
        for path in ("sub/app.db", "sub/new/app.db"):
            r = self.place(os.path.join(self.data, path))
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("could not place", r.stderr)
        self.assertEqual(os.listdir(self.elsewhere), [])

    def test_a_copy_that_fails_leaves_the_database_with_its_side_files(self):
        self.live()
        before = {name: self.read(os.path.join(self.data, name)) for name in os.listdir(self.data)}
        r = self.place(self.db, patch="import os\ndef replace(*a, **k): raise OSError(5, 'refused')\nos.replace = replace\n")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual({name: self.read(os.path.join(self.data, name)) for name in os.listdir(self.data)}, before)

    def test_a_copy_that_is_killed_keeps_the_side_files_until_the_next(self):
        self.live()
        r = self.place(self.db, patch="import os\ndef replace(*a, **k): os.kill(os.getpid(), 9)\nos.replace = replace\n")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.read(self.db), "live app.db")
        self.assertIn("live app.db-wal", [self.read(os.path.join(self.data, name)) for name in os.listdir(self.data)])
        # The next copy of another database leaves them, and this one's clears them.
        other = os.path.join(self.data, "other.db")
        self.assertEqual(self.place(other).returncode, 0)
        self.assertIn("live app.db-wal", [self.read(os.path.join(self.data, name)) for name in os.listdir(self.data)])
        self.assertEqual(self.place(self.db).returncode, 0)
        self.assertEqual(sorted(os.listdir(self.data)), ["app.db", "other.db"])

    def test_a_copy_is_on_the_disk_before_it_takes_its_name(self):
        self.live()
        r = self.place(self.db, patch="""import os, sys
real = {name: getattr(os, name) for name in ("fsync", "rename", "replace", "remove")}
def noted(name):
    def call(*a, **k):
        print(name, file=sys.stderr)
        return real[name](*a, **k)
    return call
for name in real:
    setattr(os, name, noted(name))
""")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr.split(), ["fsync", "rename", "rename", "replace", "fsync", "remove", "remove"])

    def test_one_failure_does_not_stop_the_others(self):
        names = ["a.db", "b.db", "c.db", "d.db"]
        for name in ("a.db", "c.db"):
            os.mkdir(os.path.join(self.data, name + "-journal"))
        r = self.place(*(os.path.join(self.data, name) for name in names))
        self.assertNotEqual(r.returncode, 0)
        for name in names:
            path = os.path.join(self.data, name)
            self.assertEqual(os.path.exists(path), name in ("b.db", "d.db"), name)
            self.assertEqual(f"could not place {path!r}" in r.stderr, name in ("a.db", "c.db"), r.stderr)

    def test_the_folder_of_volumes_may_be_a_link(self):
        os.rename(self.volumes, os.path.join(self.tmp, "disk"))
        os.symlink(os.path.join(self.tmp, "disk"), self.volumes)
        self.assertEqual(self.place(self.db).returncode, 0)
        self.assertEqual(self.read(self.db), "restored")


if __name__ == "__main__":
    unittest.main()
