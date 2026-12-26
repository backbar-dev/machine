#!/usr/bin/env python3
"""Tests for sqlite-live.py: which database an app opens, when a backup holds
only a copy of it. Run: python3 ansible/roles/backup/files/test_sqlite_live.py"""
import importlib.util
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest

HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sqlite-live.py")
STAGE = "/var/lib/vps-backup/sqlite/app"
KIT = ["SQLITE_PATH=/data/app.db", "SNAPSHOT_PATH=/data/snapshot/app.db"]


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)
        self.volumes = f"{self.tmp}/volumes"
        self.data = f"{self.volumes}/app_data/_data"
        os.makedirs(self.data)
        self.boxes = []

    def container(self, env=(), args=(), mounts=(("app_data", "/data"),), write=True):
        self.boxes.append([[{"Type": "bind" if name.startswith("/") else "volume", "Name": "" if name.startswith("/") else name,
                             "Source": name if name.startswith("/") else f"/elsewhere/{name}", "Destination": to, "RW": write} for name, to in mounts],
                           list(env), None, list(args)])

    def make(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with sqlite3.connect(path) as c:
            c.execute("CREATE TABLE t (x)")
        c.close()

    def docker(self):
        os.makedirs(f"{self.tmp}/bin", exist_ok=True)
        with open(f"{self.tmp}/boxes", "w") as f:
            f.writelines(json.dumps(b) + "\n" for b in self.boxes)
        with open(f"{self.tmp}/bin/docker", "w") as f:
            f.write(f'#!/bin/sh\nif [ "$1" = ps ]; then echo one; else cat "{self.tmp}/boxes"; fi\n')
        os.chmod(f"{self.tmp}/bin/docker", 0o755)
        return {**os.environ, "PATH": f"{self.tmp}/bin:{os.environ['PATH']}"}

    def run_find(self, held, paths, live, plain, **env):
        listing = [{"path": ("" if plain else STAGE) + p, "type": "file", "mtime": "2026-01-02T03:04:05.123456789+11:00"} for p in held]
        return subprocess.run([sys.executable, "-I", HELPER, "find", self.volumes, ":".join(paths), STAGE, "app", live],
                              input="\n".join(map(json.dumps, listing)), env={**self.docker(), **env}, capture_output=True, text=True, timeout=30)

    def find(self, *held, paths=None, live="", plain=False):
        """{database: copy}"""
        r = self.run_find(held, paths or [f"{self.data}/snapshot"], live, plain)
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = [line.split("\t") for line in r.stdout.splitlines()]
        self.assertTrue(all(at == "2026-01-01 16:04:05 UTC" for _, _, at in lines), r.stdout)
        return {target: copy for target, copy, _ in lines}

    def refused(self, *held, paths=None, live=""):
        r = self.run_find(held, paths or [f"{self.data}/snapshot"], live, False)
        self.assertEqual((r.returncode, r.stdout), (1, ""), r.stderr)
        self.assertIn("Set SQLITE_LIVE", r.stderr)
        return r.stderr

    def warn(self, *names, paths, live=""):
        with open(f"{self.tmp}/list", "w") as f:
            f.write("".join(n + "\0" for n in names))
        r = subprocess.run([sys.executable, "-I", HELPER, "warn", self.volumes, ":".join(paths), live, f"{self.tmp}/list"],
                           env=self.docker(), capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def things(self):
        """{what it is: a path in the container} for what is no database."""
        os.makedirs(f"{self.volumes}/app_guard/_data/ledger")
        os.mkfifo(f"{self.data}/fifo")
        with open(f"{self.data}/unreadable", "w") as f:
            f.write("text")
        os.chmod(f"{self.data}/unreadable", 0)
        here = os.getcwd()
        os.chdir(self.data)  # a socket's path is short
        self.addCleanup(os.chdir, here)
        with socket.socket(socket.AF_UNIX) as s:
            s.bind("socket")
        os.chdir(here)
        return {"folder": "/guard", "folder inside": "/guard/ledger", "FIFO": "/data/fifo", "socket": "/data/socket", "device": "/dev/zero",
                "file that cannot be read": "/data/unreadable", "nothing": "/data/none", "file as a folder": "/data/unreadable/x",
                "name that is too long": "/data/" + "n" * 300, "path that is too long": "/data" + "/nn" * 3000}


class Find(Case):
    def test_a_setting_names_the_database(self):
        copy, database = f"{self.data}/snapshot/app.db", f"{self.data}/app.db"
        for env, args in ((KIT, ()), (KIT[:1], ()), (["DATABASE_URL=sqlite:////data/app.db?mode=rwc"], ()), (["DB=file:/data/app.db"], ()),
                          ((), ["serve", "--db", "/data/app.db"]), ((), ["--db=/data/app.db"])):
            with self.subTest(env=env, args=args):
                self.boxes = []
                self.container(env, args)
                self.assertEqual(self.find(copy), {database: copy})

    def test_the_database_can_be_in_another_volume_of_the_app(self):
        self.container(["DB=/live/app.db", "BACKUP_FILE=/copies/app.db"], mounts=(("app_live", "/live"), ("app_copies", "/copies")))
        copy = f"{self.volumes}/app_copies/_data/app.db"
        self.assertEqual(self.find(copy, paths=[f"{self.volumes}/app_copies/_data"]), {f"{self.volumes}/app_live/_data/app.db": copy})

    def test_the_folder_above_counts_when_no_setting_names_a_database(self):
        copy = f"{self.data}/snapshot/app.db"
        self.container()
        self.refused(copy)
        self.make(f"{self.data}/app.db")
        self.assertEqual(self.find(copy), {f"{self.data}/app.db": copy})
        self.container(["DB=/data/other.db"])
        self.assertIn("other.db", self.refused(copy))

    def test_a_file_that_is_no_database_does_not_count(self):
        os.makedirs(f"{self.data}/snapshot")
        with open(f"{self.data}/app.db", "w") as f:
            f.write("text")
        self.refused(f"{self.data}/snapshot/app.db")

    def test_other_containers_do_not_count(self):
        copy = f"{self.data}/snapshot/app.db"
        self.container(KIT, write=False)
        self.container(KIT, mounts=(("other_data", "/data"),))
        self.refused(copy)

    def test_a_backup_of_the_database_itself_needs_nothing(self):
        self.container(KIT)
        self.assertEqual(self.find(f"{self.data}/snapshot/app.db", f"{self.data}/app.db", paths=[self.data]), {})
        self.assertEqual(self.find(f"{self.data}/snapshot/app.db", f"{self.data}/app.db", paths=[f"{self.data}/snapshot", f"{self.data}/app.db"]), {})

    def test_an_old_snapshot_when_the_whole_folder_is_backed_up_now(self):
        self.container(KIT)
        copy = f"{self.data}/snapshot/app.db"
        self.assertEqual(self.find(copy, paths=[self.data]), {f"{self.data}/app.db": copy})

    def test_a_folder_that_is_not_for_copies(self):
        copy = f"{self.data}/db/app.db"
        self.assertEqual(self.find(copy, paths=[f"{self.data}/db"]), {})
        self.container(["DB=/data/db/app.db"])
        self.make(f"{self.data}/app.db")  # from before the app moved it
        self.assertEqual(self.find(copy, paths=[f"{self.data}/db"]), {})
        self.boxes = []
        self.refused(copy, paths=[f"{self.data}/db"])

    def test_an_app_that_opens_the_file_in_such_a_folder(self):
        self.container(["DB=/data/snapshot/app.db"])
        self.assertEqual(self.find(f"{self.data}/snapshot/app.db"), {})

    def test_old_copies_beside_the_database_are_only_files(self):
        self.assertEqual(self.find(f"{self.data}/main.db", f"{self.data}/backups/2026-01-01.db", paths=[self.data]), {})

    def test_two_copies_and_two_databases(self):
        a, b = f"{self.data}/snapshot/app.db", f"{self.data}/snapshot/jobs.db"
        self.container([*KIT, "JOBS=/data/jobs.db"])
        self.assertEqual(self.find(a, b), {f"{self.data}/app.db": a, f"{self.data}/jobs.db": b})
        self.assertIn("jobs.db", self.refused(a, f"{self.data}/snapshot/jobs-copy.db"))
        old = f"{self.data}/snapshot/old/app.db"
        self.assertEqual(self.find(a, old), {f"{self.data}/app.db": a})
        self.boxes = []
        self.container(KIT[:1])
        self.assertIn("Each of these files", self.refused(a, old))
        self.container(["DB=/data/v2/app.db"])
        self.refused(a)

    def test_sqlite_live(self):
        copy, other = f"{self.data}/snapshot/copy.db", f"{self.data}/main.db"
        self.container(KIT)
        self.refused(copy)
        self.assertEqual(self.find(copy, live=other), {other: copy})
        self.assertEqual(self.find(copy, live=copy), {})
        self.assertEqual(self.find(copy, other, paths=[self.data], live=other), {})
        os.makedirs(f"{self.data}/folder.db")
        os.symlink("/etc", f"{self.data}/link")
        for wrong in ("main.db", "/etc/main.db", f"{self.data}/../_data/main.db", f"{self.data}/link/main.db", f"{self.data}/folder.db",
                      f"{self.volumes}/app_guard/_data/main.db", f"{self.volumes}/other/_data/main.db", self.data):
            with self.subTest(wrong=wrong):
                self.refused(copy, live=wrong)

    def test_a_setting_that_leads_out_of_the_data(self):
        for value in ("/data/../etc/app.db", "/etc/app.db"):
            self.boxes = []
            self.container([f"DB={value}"])
            self.refused(f"{self.data}/snapshot/app.db")
        os.symlink("/etc", f"{self.data}/link")
        self.boxes = []
        self.container(["DB=/data/link/app.db"])
        self.assertIn("is a link", self.refused(f"{self.data}/snapshot/app.db"))

    def test_a_snapshot_with_the_files_as_they_stood(self):
        copy = f"{self.data}/snapshot/app.db"
        self.assertEqual(self.find(f"{self.data}/snapshot/Thumbs.db", plain=True), {})
        self.container(KIT)
        self.assertEqual(self.find(copy, plain=True), {f"{self.data}/app.db": copy})

    def test_a_setting_can_name_anything(self):
        """The sign-in gateway's names a folder, and its database needs nothing."""
        database, copy = f"{self.data}/app.db", f"{self.data}/snapshot/app.db"
        for what, path in self.things().items():
            with self.subTest(what=what):
                self.boxes = []
                self.container([f"THING={path}"], mounts=(("app_data", "/data"), ("app_guard", "/guard"), ("/dev", "/dev")))
                self.assertEqual(self.find(database, paths=[self.data]), {})
                self.assertEqual(self.warn(database, paths=[self.data]), "")
                self.refused(copy)
        self.make(database)
        self.assertEqual(self.find(copy), {database: copy})

    def test_whether_a_file_is_a_database(self):
        spec = importlib.util.spec_from_file_location("sqlite_live", HELPER)
        live = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(live)
        self.make(f"{self.data}/app.db")
        os.symlink("app.db", f"{self.data}/link")
        next_descriptor = os.dup(0)
        os.close(next_descriptor)
        for what, path in {**self.things(), "link": "/data/link"}.items():
            with self.subTest(what=what):
                self.assertIs(live.is_database(path.replace("/data", self.data, 1).replace("/guard", f"{self.volumes}/app_guard/_data", 1)), False)
        self.assertIs(live.is_database(f"{self.data}/app.db"), True)
        left = os.dup(0)
        os.close(left)
        self.assertEqual(left, next_descriptor, "a descriptor was left open")

    def test_a_database_with_a_name_that_cannot_exist(self):
        self.container([f"DB=/data/{'n' * 300}/app.db"])
        self.assertRegex(self.refused(f"{self.data}/snapshot/app.db"), r"cannot be read \(File ?name too long\)")

    def test_a_rebuild_goes_on_without_the_file_that_nobody_can_place(self):
        old, other = f"{self.data}/uploads/backups/old.db", f"{self.data}/snapshot/app.db"
        def rebuild(*held, live="", start="true"):
            r = self.run_find(held, [self.data], live, False, RESTORE_START_DATABASES=start)
            return r.returncode, r.stdout
        at = "2026-01-01 16:04:05 UTC\n"
        self.assertEqual(rebuild(old), (0, f"unsure\t{old}\t{at}"))
        self.assertEqual(rebuild(old, start=""), (1, ""))
        self.assertEqual(rebuild(old, live=old), (0, ""))
        self.container(KIT)
        self.assertEqual(rebuild(old, other), (0, f"{self.data}/app.db\t{other}\t{at}"))
        self.boxes = []
        self.container(KIT[:1])
        self.assertEqual(rebuild(other, f"{self.data}/snapshot/old/app.db"), (0, f"unsure\t{other}\t{at}"))
        # A place that is not safe is still refused.
        os.symlink("/etc", f"{self.data}/app.db")
        self.assertEqual(rebuild(other), (1, ""))
        self.assertEqual(rebuild(old, live="/etc/app.db"), (1, ""))
        self.container(["DB=/data/jobs.db"])
        self.assertEqual(rebuild(other, f"{self.data}/snapshot/jobs-copy.db"), (1, ""))

    def test_no_secret_is_printed(self):
        self.container(["PASSWORD=/data/hunter2", "TOKEN=hunter2"])
        self.assertNotIn("hunter2", self.refused(f"{self.data}/snapshot/app.db"))

    def test_docker_does_not_answer(self):
        env = self.docker()
        with open(f"{self.tmp}/bin/docker", "w") as f:
            f.write("#!/bin/sh\nexit 1\n")
        r = subprocess.run([sys.executable, "-I", HELPER, "find", self.volumes, self.data, STAGE, "app", ""], input="", env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual((r.returncode, r.stderr), (1, "Docker did not list its containers.\n"))


class Others(Case):
    def test_warn(self):
        copy, database = f"{self.data}/snapshot/app.db", f"{self.data}/app.db"
        self.assertEqual(self.warn(copy, paths=[f"{self.data}/snapshot"]), f"{copy}\t\n")
        self.container(KIT)
        self.assertEqual(self.warn(copy, paths=[f"{self.data}/snapshot"]), f"{copy}\t{database}\n")
        self.assertEqual(self.warn(copy, database, paths=[self.data]), "")

    def test_counts(self):
        path = f"{self.data}/odd %23#?.db"
        with sqlite3.connect(path) as c:
            c.execute('CREATE TABLE "a ""b" (x)')
            c.execute('INSERT INTO "a ""b" VALUES (1), (2)')
            c.execute("CREATE TABLE empty (x)")
        c.close()
        before = os.listdir(self.data)
        r = subprocess.run([sys.executable, "-I", HELPER, "counts", path], capture_output=True, text=True, timeout=30)
        self.assertEqual(json.loads(r.stdout), {'a "b': 2, "empty": 0}, r.stderr)
        self.assertEqual(os.listdir(self.data), before)

    def test_a_journal_that_is_no_file(self):
        path = f"{self.data}/app.db"
        self.make(path)
        for make in os.mkfifo, os.mkdir:
            make(path + "-journal")
            r = subprocess.run([sys.executable, "-I", HELPER, "fold", path], capture_output=True, text=True, timeout=30)
            self.assertEqual((r.returncode, r.stderr), (1, "The -journal file is not a regular file.\n"))
            (os.unlink if make is os.mkfifo else os.rmdir)(path + "-journal")


if __name__ == "__main__":
    unittest.main()
