#!/usr/bin/env python3
"""The parts of vps-demo-reset (docs/07, "The reset") that need no container:
where an interrupted swap goes on, the locks, the deploy engine's copies, and
the backup that leaves the demonstration's volumes out. The rest runs in
test_demo_reset_live.py.

    python3 -I scripts/tests/test_demo_reset.py
"""
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / "scripts/tests/fixtures/demo-gateway"
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("vps_demo_reset", str(REPO / "ansible/roles/deploy-user/files/vps-demo-reset"))
reset = importlib.util.module_from_spec(importlib.util.spec_from_loader("vps_demo_reset", loader))
loader.exec_module(reset)


class Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()

    def test_when_a_reset_is_due(self):
        self.addCleanup(setattr, reset, "TIMES", reset.TIMES)
        reset.TIMES = self.tmp / "times"
        day = 1_800_000_000 // 86400 * 86400
        at = lambda hours: day + hours * 3600
        self.assertEqual(reset.scheduled(at(11.9)), at(0))  # without a file, midnight and midday
        self.assertEqual(reset.scheduled(at(12)), at(12))
        reset.TIMES.write_text("14:00\n02:30\n")
        self.assertEqual([reset.scheduled(at(h)) for h in (1, 2.5, 13, 23)], [at(-10), at(2.5), at(2.5), at(14)])
        for record, missed in (({}, True), ({"at": at(2)}, True), ({"at": at(3)}, False), ({"at": at(20)}, True)):
            with self.subTest(record):  # never, before the last time, after it, and from a clock that was wrong
                self.assertEqual(reset.missed(record, at(4)), missed)
        good, now = {"at": at(3)}, at(4)
        self.assertFalse(reset.due(good, now))
        for more, answer in (({"closed": True}, True), ({"renew": True}, True), ({"closed": True, "next": now + 1, "tried": now}, False),
                             ({"closed": True, "next": now + 1, "tried": at(2)}, True)):  # a scheduled time passed since
            with self.subTest(more):
                self.assertEqual(reset.due({**good, **more}, now), answer)

    def test_a_record_that_cannot_be_read_means_that_a_reset_is_due(self):
        self.addCleanup(setattr, reset, "RECORD", reset.RECORD)
        reset.RECORD = self.tmp / "record/demo-reset.json"
        for text in (None, "", "{", "[]"):
            with self.subTest(text):
                if text is not None:
                    reset.RECORD.parent.mkdir(exist_ok=True)
                    reset.RECORD.write_text(text)
                self.assertTrue(reset.due(reset.load(), 1_800_000_000))
        reset.save({"at": 5}, closed=True)
        self.assertEqual(reset.load(), {"at": 5, "closed": True})
        self.assertIn('"closed": true', reset.RECORD.read_text())  # as vps-deploy-probes and vps-container-watch look for it

    def test_one_wrong_fact_about_a_container_or_its_volume_ends_the_run(self):
        base = self.tmp / "deploy_club_data"
        (base / "_data").mkdir(parents=True)
        project, service, side = "com.docker.compose.project", "com.docker.compose.service", "vps-scaffold.side"
        self.addCleanup(setattr, reset, "docker", reset.docker)
        self.addCleanup(setattr, reset.os, "lstat", os.lstat)
        real = os.lstat
        # The volumes' folders belong to root on a server.
        reset.os.lstat = lambda path: types.SimpleNamespace(st_mode=real(path).st_mode, st_uid=self.owner)

        def check(change=lambda c, v, others: None, owner=0, ours=("club",)):
            c = {"Config": {"Labels": {project: "deploy", service: "club", side: "demonstration"}},
                 "Mounts": [{"Type": "volume", "Name": "deploy_club_data", "Destination": "/data"}]}
            v = {"Driver": "local", "Options": None, "Labels": {project: "deploy", side: "demonstration"},
                 "Mountpoint": str(base / "_data")}
            others = {}
            change(c, v, others)
            self.owner = owner
            reset.docker = lambda *w: json.dumps([others.get(w[2], c) if w[0] == "container" else v]) if w[1] == "inspect" \
                else "\n".join(["one", *others])
            app = reset.Service.__new__(reset.Service)
            app.demo = types.SimpleNamespace(still_live=lambda: None, ours=set(ours))
            app.id, app.name, app.volume, app.folder = "one", "club", "deploy_club_data", "/data"
            app.check()
        check()
        check(lambda c, v, o: o.update(two={"Config": {"Labels": {project: "deploy", service: "club-uid-init"}}}))
        link = self.tmp / "link"
        link.mkdir()
        (link / "deploy_club_data").symlink_to(base)
        extra = {"Type": "volume", "Name": "deploy_staff_data", "Destination": "/more"}
        for n, change in enumerate((
                lambda c, v, o: c["Config"]["Labels"].update({project: "other"}),
                lambda c, v, o: c["Config"]["Labels"].update({service: "staff"}),
                lambda c, v, o: c["Config"]["Labels"].pop(side),
                lambda c, v, o: c["Mounts"][0].update(Name="deploy_staff_data"),
                lambda c, v, o: c["Mounts"][0].update(Destination="/elsewhere"),
                lambda c, v, o: c["Mounts"].append(extra),
                lambda c, v, o: v["Labels"].pop(side),
                lambda c, v, o: v["Labels"].update({project: "other"}),
                lambda c, v, o: v.update(Labels=None),
                lambda c, v, o: v.update(Driver="nfs"),
                lambda c, v, o: v.update(Options={"device": "/srv"}),
                lambda c, v, o: v.update(Mountpoint=str(self.tmp / "deploy_staff_data/_data")),
                lambda c, v, o: v.update(Mountpoint=str(base)),
                lambda c, v, o: v.update(Mountpoint=str(link / "deploy_club_data/_data")),
                lambda c, v, o: o.update(two={"Config": {"Labels": {project: "deploy", service: "staff"}}}),
                lambda c, v, o: o.update(two={"Config": {"Labels": None}}))):
            (self.tmp / "deploy_staff_data").mkdir(exist_ok=True)
            with self.subTest(n), self.assertRaises(reset.Stop):
                check(change)
        for more in ({"owner": 501}, {"ours": ()}):
            with self.subTest(more), self.assertRaises(reset.Stop):
                check(**more)

    def test_a_backup_that_names_a_demonstrations_volume_fails_the_check(self):
        root = self.tmp / "server"
        for f, text in {"docker-compose.yml": "include:\n  - apps/club/docker-compose.yml\n",
                        "apps/club/docker-compose.yml": "services:\n  club:\n    image: x\n    volumes:\n      - club_data:/data\nvolumes:\n  club_data:\n",
                        ".generated/caddy/demo-side.yml": "services:\n  club:\n    labels:\n      a: b\nvolumes:\n  club_data:\n    labels:\n      a: b\nnetworks: {}\n"}.items():
            (root / f).parent.mkdir(parents=True, exist_ok=True)
            (root / f).write_text(text)

        def ask():
            r = subprocess.run([sys.executable, "-I", str(REPO / "scripts/server/check-backup-coverage.py"), "--report", str(root)],
                               capture_output=True, text=True, env={**os.environ, "BACKUP_COVERAGE_NO_DECRYPT": "1", "GITHUB_ACTIONS": ""})
            return r.returncode, r.stdout + r.stderr
        code, out = ask()
        self.assertEqual(code, 0, out)
        self.assertRegex(out, "club_data.*never backed up")
        (root / "backup/services").mkdir(parents=True)
        (root / "backup/services/club.env").write_text("BACKUP_PATHS=/var/lib/docker/volumes/deploy_club_data/_data\n")
        code, out = ask()
        self.assertEqual(code, 1, out)
        self.assertIn("is behind the demonstration gateway", out)

    def test_a_lock_that_another_job_holds_ends_the_wait(self):
        path = self.tmp / "lock"
        self.addCleanup(reset.HELD.clear)
        self.assertTrue(reset.take(path, 0))
        self.assertTrue(reset.take(path, 0))  # it is ours already
        other = reset.HELD.pop(path)
        self.assertFalse(reset.take(path, 0))
        other.close()
        self.assertTrue(reset.take(path, 0))

    def test_only_the_engines_copies_of_these_apps_go(self):
        folder = self.tmp / "backbar-snapshots"
        ours = ["20261228T000000Z-abc--club"]
        kept = ["20261228T000000Z-abc--staff", "20261228T000000Z-abc--other-club", "20261228T000000Z-abc--club--db", "club"]
        for name in ours + kept:
            (folder / name).mkdir(parents=True)
        self.addCleanup(setattr, reset, "docker", reset.docker)
        self.addCleanup(setattr, reset, "JOURNAL", reset.JOURNAL)
        reset.docker, reset.JOURNAL = lambda *_: f"{self.tmp}\n", self.tmp / "current"
        demo = types.SimpleNamespace(apps=[types.SimpleNamespace(name="club")])
        reset.JOURNAL.write_text("")  # an unfinished deploy may still need one
        reset.forget_snapshots(demo)
        self.assertEqual({p.name for p in folder.iterdir()}, set(ours + kept))
        reset.JOURNAL.unlink()
        reset.forget_snapshots(demo)
        self.assertEqual({p.name for p in folder.iterdir()}, set(kept))

    def test_the_backup_leaves_the_volumes_out(self):
        text = (REPO / "ansible/roles/backup/files/backup.sh").read_text()
        functions = text[text.index("guard_volumes_dirs() {"):text.index("# plan_component COPY")]
        listed = self.tmp / "docker"

        def ask(answer):
            listed.write_text(f"#!/bin/sh\n{answer}\n")
            listed.chmod(0o755)
            r = subprocess.run(["bash", "-c", "set -euo pipefail\nwarn() { echo \"WARN $*\"; }\n" + functions + """
guard_volume_globs
for v in deploy_club_data deploy_club_data/_data/app.db deploy_staff_data deploy_club_data2 auth_guard; do
  rc=0; in_guard_volume "$BACKUP_DOCKER_VOLUMES_DIR/$v" || rc=$?; echo "$v $rc"
done"""], capture_output=True, text=True, env={**os.environ, "PATH": f"{self.tmp}:{os.environ['PATH']}",
                                             "BACKUP_DOCKER_VOLUMES_DIR": str(self.tmp / "volumes")})
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout.replace(str(self.tmp / "volumes") + "/", "").splitlines(), r.stderr
        out, err = ask("echo deploy_auth_demo_data; echo deploy_club_data")
        self.assertEqual(out, ["*_guard", "deploy_auth_demo_data", "deploy_club_data", "deploy_club_data 0",
                               "deploy_club_data/_data/app.db 0", "deploy_staff_data 1", "deploy_club_data2 1", "auth_guard 0"])
        # Without the list, the real data is still backed up.
        out, err = ask("exit 1")
        self.assertEqual(out[1:], ["deploy_club_data 1", "deploy_club_data/_data/app.db 1", "deploy_staff_data 1",
                                   "deploy_club_data2 1", "auth_guard 0"])
        self.assertIn("could not be listed", err)


if __name__ == "__main__":
    unittest.main()
