#!/usr/bin/env python3
"""Tests for restore-files.py: each restored file is moved into its live
folder. As root on Linux it also checks owners, access lists and mounts.
Run: python3 ansible/roles/backup/files/test_restore_files.py"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "restore-files.py")
ROOT = os.geteuid() == 0
LINUX_ROOT = ROOT and sys.platform == "linux"
HEADER = "SQLite format 3\0"


def can_mount():
    if not LINUX_ROOT:
        return False
    with tempfile.TemporaryDirectory() as d:
        if subprocess.run(["mount", "-t", "tmpfs", "tmpfs", d], capture_output=True).returncode:
            return False
        subprocess.run(["umount", d], check=True)
        return True


CAN_MOUNT = can_mount()


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)
        self.volumes = f"{self.tmp}/volumes"
        self.data = f"{self.volumes}/app/_data"
        self.sqlite = f"{self.tmp}/sqlite/svc"
        self.private = f"{self.tmp}/private"
        self.docker = []
        self.aside = f"{self.tmp}/aside"
        os.makedirs(self.data)
        os.mkdir(f"{self.tmp}/elsewhere")

    def write(self, path, text="saved", mode=0o644):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, mode)
        return path

    def read(self, path):
        with open(path) as f:
            return f.read()

    def held(self, path, text="saved", mode=0o644):
        """A file that the snapshot holds."""
        return self.write(self.private + path, text, mode)

    def copy(self, path, text=HEADER + "saved"):
        """A copy of a database that the snapshot holds."""
        return self.write(self.private + self.sqlite + path, text, 0o600)

    def call(self, mode, paths, listing="", patch="", plan=()):
        """PATCH is Python run before the script's own, to stand in for a call
        of the operating system."""
        args = [mode, self.volumes, ":".join(paths), self.sqlite, self.private, "\n".join(map(json.dumps, self.docker)), self.aside, *([":".join(plan)] if plan else [])]
        if mode == "undo":
            args = [mode, self.aside]
        code = f"import runpy, sys\n{patch}\nsys.argv = sys.argv[1:]\nrunpy.run_path(sys.argv[0], run_name='__main__')\n"
        return subprocess.run([sys.executable, "-c", code, HELPER, *args], input=listing, capture_output=True, text=True, timeout=30)

    def place(self, *paths, patch="", ok=True):
        r = self.call("place", paths or [self.data], patch=patch)
        self.assertEqual(r.returncode == 0, ok, r.stderr)
        return r

    def check(self, *paths, entries=None, ok=True):
        """Check a snapshot that holds PATHS as folders, with ENTRIES."""
        listing = [{"struct_type": "snapshot", "id": "x"}, *({"path": p, "type": "dir"} for p in paths), *(entries or [])]
        r = self.call("check", paths, "\n".join(map(json.dumps, listing)))
        self.assertEqual(r.returncode == 0, ok, r.stderr + r.stdout)
        return r.stdout if ok else r.stderr


class Files(Case):
    def test_restored_files_join_the_live_ones(self):
        self.held(f"{self.data}/a.txt", mode=0o640)
        self.held(f"{self.data}/deep/er/b.txt")
        self.held(f"{self.data}/new/c.txt")
        self.write(f"{self.data}/a.txt", "live")
        self.write(f"{self.data}/deep/er/kept.txt", "live")
        self.place()
        self.assertEqual(self.read(f"{self.data}/a.txt"), "saved")
        self.assertEqual(stat.S_IMODE(os.stat(f"{self.data}/a.txt").st_mode), 0o640)
        self.assertEqual(self.read(f"{self.data}/deep/er/b.txt"), "saved")
        self.assertEqual(self.read(f"{self.data}/new/c.txt"), "saved")
        self.assertEqual(self.read(f"{self.data}/deep/er/kept.txt"), "live")

    def test_a_live_folder_takes_the_attributes_of_the_restored_one(self):
        self.held(f"{self.data}/sub/a.txt")
        os.mkdir(f"{self.data}/sub", 0o755)
        held = f"{self.private}{self.data}/sub"
        if ROOT:
            os.chown(held, 4321, 4322)
        if LINUX_ROOT:
            os.setxattr(held, "user.note", b"saved")
            os.setxattr(f"{self.data}/sub", "user.other", b"live")
        os.chmod(held, 0o2750)
        os.utime(held, ns=(10**18, 10**18))
        self.place()
        st = os.stat(f"{self.data}/sub")
        self.assertEqual((stat.S_IMODE(st.st_mode), st.st_mtime_ns), (0o2750, 10**18))
        if ROOT:
            self.assertEqual((st.st_uid, st.st_gid), (4321, 4322))
        if LINUX_ROOT:
            self.assertEqual(os.listxattr(f"{self.data}/sub"), ["user.note"])

    def test_one_path_that_is_a_file(self):
        self.held(f"{self.data}/one.txt")
        self.write(f"{self.data}/one.txt", "live")
        self.write(f"{self.data}/two.txt", "live")
        self.place(f"{self.data}/one.txt")
        self.assertEqual((self.read(f"{self.data}/one.txt"), self.read(f"{self.data}/two.txt")), ("saved", "live"))

    def test_a_missing_folder_above_a_path_is_made(self):
        self.held(f"{self.tmp}/srv/app/a.txt")
        self.place(f"{self.tmp}/srv/app")
        self.assertEqual(self.read(f"{self.tmp}/srv/app/a.txt"), "saved")

    def test_a_path_above_the_volumes(self):
        self.held(f"{self.volumes}/metadata.db")
        for path in (self.tmp, *(["/"] if LINUX_ROOT else [])):
            for name in ("app_guard/_data/generation", "app/_data/a.txt"):
                self.held(f"{self.volumes}/{name}")
            self.copy(f"{self.data}/app.db")
            above = self.tmp  # the folders above the test's own, as they are
            while path == "/" and above != "/":
                above = os.path.dirname(above)
                st = os.stat(above)
                os.chown(self.private + above, st.st_uid, st.st_gid)
                os.chmod(self.private + above, stat.S_IMODE(st.st_mode))
            self.write(f"{self.volumes}/metadata.db", "live")
            # Only the test's own folder is in the private one.
            self.place(path)
            self.assertEqual(self.read(f"{self.volumes}/metadata.db"), "live")
            self.assertFalse(os.path.exists(f"{self.volumes}/app_guard"))
            self.assertFalse(os.path.exists(self.sqlite))
            self.assertEqual(self.read(f"{self.data}/a.txt"), "saved")
            self.assertEqual(self.read(f"{self.data}/app.db"), HEADER + "saved")

    def test_a_link_in_the_volume_is_replaced(self):
        self.held(f"{self.data}/sub/a.txt")
        self.held(f"{self.data}/b.txt")
        self.write(f"{self.tmp}/elsewhere/b.txt", "live")
        os.chmod(self.data, 0o777)  # an account other than root's can change it
        os.symlink(f"{self.tmp}/elsewhere", f"{self.data}/sub")
        os.symlink(f"{self.tmp}/elsewhere/b.txt", f"{self.data}/b.txt")
        self.place()
        self.assertFalse(os.path.islink(f"{self.data}/sub") or os.path.islink(f"{self.data}/b.txt"))
        self.assertEqual(self.read(f"{self.data}/sub/a.txt"), "saved")
        self.assertEqual(os.listdir(f"{self.tmp}/elsewhere"), ["b.txt"])
        self.assertEqual(self.read(f"{self.tmp}/elsewhere/b.txt"), "live")

    def test_a_restored_link(self):
        os.makedirs(self.private + self.data)
        os.symlink("/nowhere", f"{self.private}{self.data}/link")
        self.write(f"{self.data}/link", "live")
        self.place()
        self.assertEqual(os.readlink(f"{self.data}/link"), "/nowhere")

    def test_a_folder_in_the_place_of_a_file(self):
        self.held(f"{self.data}/a")
        self.held(f"{self.data}/b")
        self.held(f"{self.data}/c")
        os.mkdir(f"{self.data}/a")
        self.write(f"{self.data}/b/live.txt", "live")
        r = self.place(ok=False)
        self.assertEqual((self.read(f"{self.data}/a"), self.read(f"{self.data}/c")), ("saved", "saved"))
        self.assertEqual(self.read(f"{self.data}/b/live.txt"), "live")
        self.assertIn(repr(f"{self.data}/b"), r.stderr)

    def test_a_link_that_root_made_is_followed(self):
        self.held(f"{self.data}/a.txt")
        os.rename(self.volumes, f"{self.tmp}/disk")
        os.symlink("disk", self.volumes)
        self.place()
        self.assertTrue(os.path.islink(self.volumes))
        self.assertEqual(self.read(f"{self.tmp}/disk/app/_data/a.txt"), "saved")

    def test_a_link_in_a_folder_that_others_can_change_is_refused(self):
        srv = f"{self.tmp}/srv"
        self.held(f"{srv}/app/a.txt")
        os.mkdir(srv)
        os.symlink(f"{self.tmp}/elsewhere", f"{srv}/app")
        os.chmod(srv, 0o777)
        self.assertIn(f"{srv}/app", self.check(f"{srv}/app/files", ok=False))
        self.assertIn(f"{srv}/app", self.check(f"{srv}/app", ok=False))
        os.chmod(srv, 0o755)
        self.assertEqual(self.check(f"{srv}/app/files").strip(), f"{self.tmp}/elsewhere/files")
        # Not at a restored path, nor where a container can write.
        self.assertIn(f"{srv}/app", self.check(f"{srv}/app", ok=False))
        self.docker = [srv]
        self.assertIn(f"{srv}/app", self.check(f"{srv}/app/files", ok=False))

    def test_links_in_a_volume_or_a_mounted_folder(self):
        victim = f"{self.tmp}/elsewhere"
        for docker, data in (([], self.data), ([f"{self.tmp}/srv"], f"{self.tmp}/srv"),
                             ([["app", "local", {"type": "none", "device": f"{self.tmp}/disk", "o": "bind"}]], self.data)):
            for path in (data, f"{data}/conf", f"{data}/conf/deep"):
                with self.subTest(docker=docker, path=path):
                    self.docker = docker
                    for d in (self.private, f"{self.tmp}/srv", f"{self.tmp}/disk", self.data):
                        shutil.rmtree(d, ignore_errors=True)
                    live = f"{self.tmp}/disk" if docker and docker[0] != f"{self.tmp}/srv" else data
                    for d in {self.data, live}:
                        os.makedirs(d, exist_ok=True)
                    self.held(f"{data}/conf/deep/job")
                    os.symlink(victim, f"{live}/conf")
                    if data != self.data and path != data:
                        # A folder of the server: it is not replaced on the way.
                        self.assertIn(f"{live}/conf", self.check(path, ok=False))
                        self.call("place", [path])
                    else:
                        self.assertEqual(self.check(path).strip(), live + path[len(data):])
                        self.place(path)
                        self.assertEqual(self.read(f"{live}/conf/deep/job"), "saved")
                    self.assertEqual(os.listdir(victim), [])

    def test_a_volume_whose_folder_is_a_link(self):
        elsewhere, disk = f"{self.tmp}/elsewhere", f"{self.tmp}/disk"
        self.docker = [["app", "local", {"type": "none", "device": disk, "o": "bind"}]]
        # Another path is judged on its own, whatever that link leads to.
        srv = f"{self.tmp}/srv"
        self.held(f"{srv}/app/files/a.txt")
        os.mkdir(srv)
        os.chmod(srv, 0o777)
        os.symlink(elsewhere, f"{srv}/app")
        os.symlink("/", disk)
        self.assertIn(f"{srv}/app", self.check(f"{srv}/app/files", ok=False))
        self.place(f"{srv}/app/files", ok=False)
        self.assertEqual(os.readlink(f"{srv}/app"), elsewhere)
        # Nor is a link followed in the folder that it leads to.
        os.unlink(disk)
        os.mkdir(f"{self.tmp}/real")
        os.symlink("real", disk)
        os.symlink(elsewhere, f"{self.tmp}/real/conf")
        self.held(f"{self.data}/conf/a.txt")
        self.check(f"{self.data}/conf/deep", ok=False)
        self.place(f"{self.data}/conf", ok=False)
        self.assertEqual((os.listdir(elsewhere), os.readlink(f"{self.tmp}/real/conf")), ([], elsewhere))
        self.place()
        self.assertEqual((os.listdir(elsewhere), self.read(f"{self.tmp}/real/conf/a.txt")), ([], "saved"))

    def test_a_link_on_the_way_to_a_volume_is_not_replaced(self):
        self.held(f"{self.volumes}/app/_data/a.txt")
        os.rename(f"{self.volumes}/app", f"{self.tmp}/disk")
        os.symlink(f"{self.tmp}/disk", f"{self.volumes}/app")
        self.docker = [["app", "local", {"type": "none", "device": f"{self.tmp}/elsewhere", "o": "bind"}]]
        said = self.check(self.volumes, entries=[{"path": f"{self.volumes}/app", "type": "dir"}], ok=False)
        self.assertIn(f"{self.volumes}/app", said)
        self.place(self.volumes, ok=False)
        self.assertTrue(os.path.islink(f"{self.volumes}/app"))


class Keep(Case):
    def test_a_live_database_is_kept_with_its_newest_rows(self):
        database = f"{self.data}/app.db"
        for side in ("", "-wal", "-shm"):
            self.write(database + side, (HEADER if not side else "") + "live")
        keep = f"{database}\tapp.db.before\n{self.data}/none.db\tnone.db.before"
        for _ in range(2):  # a repeat does not keep what was restored
            self.copy(database)
            r = self.call("place", [self.data], plan=[keep])
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.read(database), HEADER + "saved")
            self.assertEqual(self.read(f"{self.data}/app.db.before"), HEADER + "live")
            self.assertEqual(sorted(os.listdir(self.data)), ["app.db", "app.db.before", "app.db.before-wal"])
        self.assertEqual(self.read(f"{self.data}/app.db.before-wal"), "live")

    def test_nothing_is_replaced_when_it_cannot_be_kept(self):
        database = self.write(f"{self.data}/app.db", HEADER + "live")
        self.copy(database)
        r = self.call("place", [self.data], plan=[f"{database}\tapp.db.before"],
                      patch="import os\ndef no(*a, **k): raise PermissionError(1, 'no links here')\nos.link = no")
        self.assertEqual(r.returncode, 1)
        self.assertEqual((self.read(database), os.listdir(self.data)), (HEADER + "live", ["app.db"]))


class Databases(Case):
    def setUp(self):
        super().setUp()
        self.db = f"{self.data}/app.db"

    def live(self):
        """A database whose newest rows are still in its -wal."""
        for name in ("app.db", "app.db-wal", "app.db-shm"):
            self.write(f"{self.data}/{name}", "live " + name)

    def now(self):
        return {name: self.read(f"{self.data}/{name}") for name in os.listdir(self.data)}

    def test_a_copy_takes_the_place_mode_and_owner_of_the_database(self):
        self.live()
        os.chmod(self.db, 0o640)
        if ROOT:
            os.chown(self.db, 4321, 4322)
        st = os.stat(self.db)
        self.copy(self.db)
        self.assertEqual(self.place().stdout, f"placed {self.db}\n")
        self.assertEqual(self.now(), {"app.db": HEADER + "saved"})
        now = os.stat(self.db)
        self.assertEqual((now.st_mode, now.st_uid, now.st_gid), (st.st_mode, st.st_uid, st.st_gid))

    def test_a_new_database_takes_its_folders_owner(self):
        if ROOT:
            os.chown(self.data, 4321, 4322)
        self.copy(f"{self.data}/new/b.db")
        self.place()
        st, folder = os.stat(f"{self.data}/new/b.db"), os.stat(self.data)
        self.assertEqual((st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)), (folder.st_uid, folder.st_gid, 0o644))

    def test_a_database_held_as_a_file_loses_its_old_side_files(self):
        for name in ("app.db", "plain"):
            self.held(f"{self.data}/{name}", HEADER)
            for side in ("", "-wal", "-journal"):
                self.write(f"{self.data}/{name}{side}", "live")
        self.held(f"{self.data}/trip")
        self.write(f"{self.data}/trip-journal", "live")
        self.held(f"{self.data}/app.db-wal")
        self.place()
        self.assertEqual(self.now(), {"app.db": HEADER, "app.db-wal": "saved", "plain": HEADER, "trip": "saved", "trip-journal": "live"})

    def test_a_copy_that_fails_leaves_the_database_with_its_side_files(self):
        self.live()
        before = self.now()
        self.copy(self.db)
        self.place(ok=False, patch="""import os
real = os.rename
def rename(a, b, **k):
    if b == "app.db":
        raise OSError(5, "refused")
    real(a, b, **k)
os.rename = rename
""")
        self.assertEqual(self.now(), before)

    def test_a_copy_that_is_killed_keeps_the_side_files_until_the_next(self):
        self.live()
        self.copy(self.db)
        self.place(ok=False, patch="""import os
real = os.rename
def rename(a, b, **k):
    if b == "app.db":
        os.kill(os.getpid(), 9)
    real(a, b, **k)
os.rename = rename
""")
        self.assertEqual(self.now()["app.db"], "live app.db")
        self.assertIn("live app.db-wal", self.now().values())
        self.copy(self.db)
        self.place()
        self.assertEqual(self.now(), {"app.db": HEADER + "saved"})

    def killed(self, after):
        """A restore of one database that is killed after its rename AFTER."""
        self.live()
        before = self.now()
        self.copy(self.db)
        self.place(ok=False, patch=f"""import os
real, left = os.rename, [{after}]
def rename(a, b, **k):
    real(a, b, **k)
    left[0] -= 1
    if not left[0]:
        os.kill(os.getpid(), 9)
os.rename = rename
""")
        return before

    def test_side_files_go_back_when_the_database_was_not_replaced(self):
        for after in (1, 2, 3):
            with self.subTest(after):
                before = self.killed(after)
                self.assertNotEqual(self.now(), before)
                r = self.call("undo", [])
                self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
                self.assertEqual(self.now(), before)
        # The next restore puts them back too, though its snapshot has only
        # another file, and removes those of a database that was replaced.
        before = self.killed(2)
        shutil.rmtree(self.private)
        self.held(f"{self.data}/a.txt")
        self.place()
        self.assertEqual(self.now(), {**before, "a.txt": "saved"})
        self.killed(4)
        self.call("undo", [])
        self.assertEqual(self.now(), {"app.db": HEADER + "saved", "a.txt": "saved"})

    def test_side_files_of_a_database_that_was_used_since_are_kept(self):
        self.killed(3)
        os.utime(self.db, ns=(2**62, 2**62))
        self.write(f"{self.db}-wal", "newer")
        r = self.call("undo", [])
        self.assertEqual(r.returncode, 0)
        self.assertIn(f"{self.db!r} was used after the restore stopped", r.stdout)
        self.assertEqual(self.read(f"{self.db}-wal"), "newer")
        self.assertIn("live app.db-wal", self.now().values())

    def test_a_restore_of_other_files_puts_side_files_back(self):
        before = self.killed(2)
        self.held(f"{self.tmp}/srv/a.txt")
        self.place(f"{self.tmp}/srv")
        self.assertEqual(self.now(), before)

    def test_undo_follows_no_link(self):
        self.killed(2)
        os.rename(self.data, f"{self.tmp}/moved")
        os.symlink(f"{self.tmp}/moved", self.data)
        before = sorted(os.listdir(f"{self.tmp}/moved"))
        self.assertEqual(self.call("undo", []).returncode, 0)
        self.assertEqual(sorted(os.listdir(f"{self.tmp}/moved")), before)

    def test_a_link_that_was_part_way_to_another_mount_is_removed(self):
        os.makedirs(self.private + self.data)
        os.symlink("/nowhere", f"{self.private}{self.data}/link")
        self.place(ok=False, patch="""import errno, os
def rename(a, b, **k):
    if a.startswith(".restore-"):
        os.kill(os.getpid(), 9)
    raise OSError(errno.EXDEV, "another mount")
os.rename = rename
""")
        self.assertEqual(len(os.listdir(self.data)), 1)
        self.assertEqual(self.call("undo", []).returncode, 0)
        self.assertEqual(os.listdir(self.data), [])

    def test_one_failure_does_not_stop_the_others(self):
        for name in ("a.db", "b.db", "c.db", "d.db"):
            self.copy(f"{self.data}/{name}")
        for name in ("a.db", "c.db"):
            os.mkdir(f"{self.data}/{name}-journal")
        r = self.place(ok=False)
        for name in ("a.db", "b.db", "c.db", "d.db"):
            self.assertEqual(os.path.exists(f"{self.data}/{name}"), name in ("b.db", "d.db"))
            self.assertEqual(repr(f"{self.data}/{name}") in r.stderr, name in ("a.db", "c.db"))

    def test_a_copy_that_is_not_a_database_is_refused(self):
        for text, code in ((HEADER, 0), ("torn", 1)):
            self.copy(self.db, text)
            r = subprocess.run([sys.executable, HELPER, "copies", self.private, self.sqlite, self.data], capture_output=True, text=True)
            self.assertEqual(r.returncode, code)
        self.assertIn(self.db, r.stderr)

    def test_a_copy_outside_the_restored_paths_is_left_alone(self):
        self.write("/srv/other/app.db", "live")
        self.copy("/srv/other/app.db", "torn")
        r = subprocess.run([sys.executable, HELPER, "copies", self.private, self.sqlite, self.data], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.place()
        self.assertEqual(self.read("/srv/other/app.db"), "live")


class Folders(Case):
    def folders(self, held, plan, copied=(), there=()):
        listing = "".join(json.dumps({"path": p, "type": "file"}) + "\n" for p in [*(self.sqlite + c for c in copied), *there])
        r = subprocess.run([sys.executable, HELPER, "folders", ":".join([*held, self.sqlite]), self.sqlite, ":".join(plan)],
                           input=listing, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.splitlines()

    def test_only_what_the_service_backs_up_now_is_restored(self):
        for held, plan, copied, said in (
                (["/a", "/b"], ["/b/", "//a"], [], ["restore\t/b", "restore\t/a"]),
                (["/a", "/b"], ["/a", "/c"], ["/a/x.db", "/b/x.db"], ["restore\t/a", "other\t/b"]),
                (["/a"], ["/ab"], [], ["other\t/a"]),
                (["/a"], ["/a/x"], [], ["other\t/a"]),
                (["/a/x"], ["/a"], [], ["restore\t/a/x"]),
                ([], ["/a/x.db"], ["/a/x.db", "/a/y.db"], ["restore\t/a/x.db", "other\t/a/y.db"])):
            with self.subTest(held=held, plan=plan):
                self.assertEqual(self.folders(held, plan, copied), said)

    def test_a_folder_inside_one_that_the_snapshot_holds(self):
        said = ["restore\t/a/x", "restore\t/a/y", "other\t/a, apart from /a/x and /a/y"]
        self.assertEqual(self.folders(["/a"], ["/a/x", "/a/y", "/a/z"], there=["/a", "/a/x", "/a/y", "/a/y/z"]), said)
        self.assertEqual(self.folders(["/"], ["/a"], there=["/a"]), ["restore\t/a", "other\t/, apart from /a"])
        r = subprocess.run([sys.executable, HELPER, "inner", f"/a:/b/c:{self.sqlite}", self.sqlite, f"/a:/a/./x:/b:/ab:{self.sqlite}/a"],
                           capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout), (0, "/a/x\n"))

    def test_a_link_adds_nothing(self):
        os.symlink("/b", f"{self.data}/up")
        self.assertEqual(self.folders(["/b"], [f"{self.data}/up"]), ["other\t/b"])

    def missing(self, *plan, paths=None, entries=()):
        listing = [*({"path": p, "type": "dir"} for p in paths or [self.data]), *entries]
        r = self.call("check", paths or [self.data], "\n".join(map(json.dumps, listing)), plan=plan)
        self.assertEqual(r.returncode, 0, r.stderr)
        return [line for line in r.stdout.splitlines() if not line.startswith("/")]

    def test_the_folders_that_the_snapshot_does_not_hold(self):
        full, empty = self.data + "-full", self.data + "-empty"
        self.write(f"{full}/a", "live")
        os.makedirs(empty)
        self.assertEqual(self.missing(self.data), [])
        self.assertEqual(self.missing(self.data, full, empty, empty + "/none"),
                         [f"missing\t{full}", f"empty\t{empty}", f"empty\t{empty}/none"])
        self.assertEqual(self.missing(full, paths=[f"{full}/x"], entries=[{"path": full, "type": "dir"}]),
                         [f"missing\t{full}, apart from {full}/x"])
        self.assertEqual(self.missing(f"{full}/a", entries=[{"path": f"{self.sqlite}{full}/a", "type": "file"}]), [])


class Checks(Case):
    def test_the_space_that_is_missing(self):
        entry = {"path": f"{self.data}/big", "type": "file", "size": 1 << 60}
        free = os.statvfs(self.tmp)
        missing = (1 << 40) + 100 - free.f_bavail * free.f_frsize // (1 << 20)
        said = self.check(self.data, entries=[entry], ok=False)
        found = int(said.split("so ")[1].split(" MB is missing")[0])
        self.assertAlmostEqual(found, missing, delta=500)

    def test_a_volume_on_a_device_that_is_not_a_folder(self):
        self.docker = [["app", "local", {"type": "nfs", "device": ":/export", "o": "addr=192.0.2.1"}], ["b", "local", {"size": "1g"}]]
        self.check(self.data)
        self.assertIn("'app'", self.check(self.data, entries=[{"path": f"{self.data}/a", "type": "file", "size": 1}], ok=False))

    def test_a_volume_on_a_folder_of_the_server(self):
        disk = f"{self.tmp}/disk"
        os.mkdir(disk)
        self.docker = [["app", "local", {"type": "none", "device": disk, "o": "bind"}]]
        self.assertEqual(self.check(self.data).strip(), disk)
        self.assertEqual(self.check(f"{self.data}/sub").strip(), f"{disk}/sub")
        for path in (self.data, f"{self.data}/sub", self.volumes, self.tmp):
            shutil.rmtree(self.private, ignore_errors=True)
            shutil.rmtree(disk)
            self.held(f"{self.data}/sub/a.txt")
            self.copy(f"{self.data}/sub/app.db")
            self.place(path)
            self.assertEqual((os.listdir(self.data), sorted(os.listdir(f"{disk}/sub"))), ([], ["a.txt", "app.db"]), path)

    def test_a_folder_in_the_place_of_a_file(self):
        self.write(f"{self.data}/raw", HEADER)
        for path in ("a.txt/x", "app.db-wal/x", "b.db-shm/x", "raw-journal/x", "notes-wal/x", "empty/x"):
            self.write(f"{self.data}/{path}")
        os.unlink(f"{self.data}/empty/x")
        entries = [{"path": f"{self.data}/{n}", "type": "file", "size": 1} for n in ("a.txt", "app.db", "raw", "notes", "empty")]
        entries.append({"path": f"{self.sqlite}{self.data}/b.db", "type": "file", "size": 1})
        said = self.check(self.data, entries=entries, ok=False)
        for name in ("a.txt", "app.db-wal", "b.db-shm", "raw-journal"):
            self.assertIn(repr(f"{self.data}/{name}") + " is a folder", said)
        self.assertEqual(len(said.splitlines()), 4, said)

    def test_a_file_that_becomes_a_pipe(self):
        self.write(f"{self.data}/raw", HEADER)
        self.write(f"{self.data}/raw-wal/x")
        listing = json.dumps({"path": f"{self.data}/raw", "type": "file", "size": 1})
        r = self.call("check", [self.data], listing, patch=f"""import os
real = os.open
def opened(name, *a, **k):
    if name == "raw":
        os.unlink({self.data + "/raw"!r})
        os.mkfifo({self.data + "/raw"!r})
    return real(name, *a, **k)
os.open = opened
""")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_folders_that_are_nested_deeply(self):
        def deep(top, n):
            os.makedirs(top, exist_ok=True)
            fd = os.open(top, os.O_RDONLY)
            for _ in range(n):
                os.mkdir("d", dir_fd=fd)
                fd, old = os.open("d", os.O_RDONLY, dir_fd=fd), fd
                os.close(old)
            with open(os.open("f", os.O_WRONLY | os.O_CREAT, dir_fd=fd), "w") as f:
                f.write("saved")
            os.close(fd)
        n = 900
        entry = {"path": self.data + "/d" * n + "/f", "type": "file", "size": 1}
        if sys.platform == "linux":  # a path is at most 1024 bytes on macOS
            deep(self.private + self.data, n)
            deep(self.data, n - 5)
            self.addCleanup(subprocess.run, ["rm", "-rf", self.data, self.private])
            self.check(self.data, entries=[entry])
            self.place()
            self.assertEqual(self.read(entry["path"]), "saved")
        entry["path"] = self.data + "/d" * 1000 + "/f"
        self.assertIn("more than 1000 folders deep", self.check(self.data, entries=[entry], ok=False))

    def test_a_listing_that_stopped_part_way(self):
        r = self.call("check", [self.data], '{"unread": true}\n')
        self.assertEqual(r.returncode, 1)


@unittest.skipUnless(CAN_MOUNT, "needs root on Linux, and permission to mount")
class Mounts(Case):
    def mount(self, *args):
        subprocess.run(["mount", *args], check=True)
        self.addCleanup(subprocess.run, ["umount", args[-1]], check=True)

    def test_files_are_copied_to_another_mount(self):
        for kind in ("tmpfs", "bind"):
            with self.subTest(kind):
                there = f"{self.data}/{kind}"
                os.makedirs(there)
                self.mount(*(["-t", "tmpfs", "tmpfs"] if kind == "tmpfs" else ["--bind", f"{self.tmp}/elsewhere"]), there)
                held = self.held(f"{there}/new/a.txt", mode=0o4711)
                os.chown(held, 4321, 4322)
                os.chmod(held, 0o4711)
                os.setxattr(held, "user.note", b"saved")
                os.symlink("/nowhere", f"{self.private}{there}/link")
                os.mkfifo(f"{self.private}{there}/pipe", 0o622)
                os.chown(f"{self.private}{there}/link", 4321, 4322, follow_symlinks=False)
                self.held(f"{there}/app.db", HEADER)
                sparse = self.held(f"{there}/new/sparse", "a")
                os.truncate(sparse, 64 << 20)
                with open(sparse, "r+") as f:
                    f.seek(32 << 20)
                    f.write("b")
                self.write(f"{there}/app.db-wal", "live")
                self.place()
                self.assertEqual(sorted(os.listdir(there)), ["app.db", "link", "new", "pipe"])
                st = os.stat(f"{there}/new/sparse")
                self.assertEqual((st.st_size, st.st_blocks < 8192), (64 << 20, True))
                with open(f"{there}/new/sparse", "rb") as f:
                    data = f.read()
                self.assertEqual((data[:2], data[32 << 20 : (32 << 20) + 2], data.count(0)), (b"a\0", b"b\0", (64 << 20) - 2))
                st = os.stat(f"{there}/new/a.txt")
                self.assertEqual((stat.S_IMODE(st.st_mode), st.st_uid, st.st_gid), (0o4711, 4321, 4322))
                self.assertEqual(os.getxattr(f"{there}/new/a.txt", "user.note"), b"saved")
                self.assertEqual((os.readlink(f"{there}/link"), os.lstat(f"{there}/link").st_uid), ("/nowhere", 4321))
                self.assertTrue(stat.S_ISFIFO(os.stat(f"{there}/pipe").st_mode))

    def test_a_mount_of_a_single_file_is_refused(self):
        self.write(f"{self.tmp}/elsewhere/a.txt", "live")
        self.write(f"{self.data}/a.txt", "live")
        entry = {"path": f"{self.data}/a.txt", "type": "file", "size": 1}
        self.check(self.data, entries=[entry])
        self.mount("--bind", f"{self.tmp}/elsewhere/a.txt", f"{self.data}/a.txt")
        self.assertIn("a mount of a single file", self.check(self.data, entries=[entry], ok=False))

    def test_the_space_on_another_disk(self):
        self.mount("-t", "tmpfs", "-o", "size=120m", "tmpfs", self.data)
        entry = {"path": f"{self.data}/a", "type": "file", "size": 10 << 20}
        self.check(self.data, entries=[entry])
        entry["size"] = 50 << 20
        self.assertIn(f"The disk of {self.data} has 120 MB free, and the restore needs 150 MB, so 30 MB is missing",
                      self.check(self.data, entries=[entry], ok=False))


if __name__ == "__main__":
    unittest.main()
