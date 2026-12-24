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

    def place(self, *paths):
        staging = os.path.join(self.tmp, "staging")
        for path in paths:
            self.write(f"{staging}/svc{path}", "restored", 0o600)
        r = subprocess.run(["bash", "-c", FUNCTION + "place_sqlite_copies svc"], capture_output=True, text=True,
                           env={**os.environ, "SQLITE_STAGING_DIR": staging, "BACKUP_PATHS": f"/none:{self.data}",
                                "SQLITE_SNAPSHOT_HELPER": os.path.join(HERE, "sqlite-snapshot.py")})
        self.assertFalse(os.path.exists(f"{staging}/svc"))
        return r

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

    @unittest.skipUnless(os.geteuid() == 0, "needs a folder that only root can write in, all the way up")
    def test_a_link_above_the_path_is_followed_where_only_root_can_write(self):
        disk = tempfile.TemporaryDirectory(dir="/root")
        self.addCleanup(disk.cleanup)
        self.volumes = os.path.join(disk.name, "volumes")
        self.data = os.path.join(self.volumes, "app", "_data")
        self.db = os.path.join(self.data, "app.db")
        os.makedirs(os.path.join(disk.name, "disk", "app", "_data"))
        os.symlink("disk", self.volumes)
        self.assertEqual(self.place(self.db).returncode, 0)
        self.assertEqual(self.read(self.db), "restored")
        os.chmod(disk.name, 0o777)
        r = self.place(self.db)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("a link is in its path", r.stderr)


if __name__ == "__main__":
    unittest.main()
