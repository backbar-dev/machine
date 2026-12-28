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
import time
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
        self.addCleanup(setattr, reset, "RECORD_LOCK", reset.RECORD_LOCK)
        reset.RECORD_LOCK = str(self.tmp / "record.lock")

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

    def attempts(self, busy=(), unwritable=False, **record):
        """The record, and a run of the timer whose reset fails: (running, alerts, record)."""
        for name in ("RECORD", "save", "take", "ours", "docker", "run", "say", "scheduled"):
            self.addCleanup(setattr, reset, name, getattr(reset, name))
        reset.RECORD, reset.scheduled = self.tmp / "record.json", lambda now: self.slot
        reset.RECORD.write_text(json.dumps(record))
        running, alerts, save = ["club"], [], reset.save

        def no_room(record, **changes):
            raise OSError(28, "No space left on device")
        reset.save = no_room if unwritable else save
        reset.take = lambda path, seconds: path not in busy
        reset.ours, reset.docker, reset.say = lambda *_: list(running), lambda *_: running.clear(), lambda *_: None
        reset.run = lambda *words, **_: alerts.append(words[1])

        def attempt(**why):
            if reset.due(reset.load(), reset.time.time()):
                reset.failed("it could not be prepared", **why)
            return running, alerts, reset.load()
        return attempt

    def test_a_record_that_cannot_be_written_keeps_nothing_open(self):
        self.slot = reset.time.time() - 7200
        attempt = self.attempts(unwritable=True, at=self.slot - 43200)
        for _ in range(3):  # and only the first of them sends an alert
            self.assertEqual(attempt()[:2], ([], ["The demonstration is closed"]))

    def test_a_deploy_goes_on_without_a_record_that_can_be_written(self):
        self.slot = reset.time.time() - 7200
        self.attempts(unwritable=True, at=self.slot - 43200, closed=True)
        asked, reset.run = [], lambda *words, **_: asked.append(words[0])
        self.addCleanup(setattr, reset, "inspect", reset.inspect)
        labels = {"vps-scaffold.side": "demonstration", "vps-scaffold.demo.prepare": "-demo-data"}
        reset.inspect = lambda *_: {"Config": {"Labels": {"com.docker.compose.service": "club"}}, "Image": "a", "Id": "a",
                                    "State": {"Running": True}}
        services = {"club": {"image": "x", "labels": labels}, "club-uid-init": {"image": "x"}, "staff": {"image": "x"}}
        self.assertEqual(reset.hold(services, []), ["club", "club-uid-init"])
        self.assertEqual((reset.ours(), asked), ([], ["systemctl"]))  # it is stopped, and its reset asked for

    def test_a_first_deploy_that_holds_an_app_back_is_remembered(self):
        """Else the reset would start the image that the deploy refused."""
        self.attempts()
        reset.RECORD.unlink()
        reset.ours, reset.run = lambda *_: [], lambda *words, **_: self.fail(words)
        services = {n: {"image": n, "labels": {"vps-scaffold.side": "demonstration"}} for n in ("auth-demo", "club")}
        for _ in range(2):  # and again, after a first deploy that brought nothing up
            self.assertEqual(reset.hold(services, ["club"]), [])
            self.assertEqual(reset.load(), {"refused": {"club": "club"}})
        self.assertEqual(reset.hold(services, []), [])
        self.assertEqual(reset.load(), {"refused": {}})

    def test_a_refusal_that_cannot_be_written_leaves_no_record(self):
        """Else the reset would go by the old one and start what was refused."""
        services = {n: {"image": n, "labels": {"vps-scaffold.side": "demonstration"}} for n in ("auth-demo", "club")}
        self.slot = 0
        for old, left in (({}, False), ({"club": "older"}, False), ({"club": "club"}, True)):
            with self.subTest(old):
                self.attempts(unwritable=True, refused=old)
                reset.ours = lambda *_: []
                self.assertEqual(reset.hold(services, ["club"]), [])
                self.assertEqual(reset.RECORD.exists(), left)

    def test_it_closes_as_soon_as_the_deploy_has_ended(self):
        self.slot = reset.time.time() - 2400
        busy = [reset.LOCKS[0]]
        attempt = self.attempts(busy=busy, at=self.slot - 43200, tried=self.slot + 1200, tries=2)
        running, alerts, record = attempt()
        self.assertEqual((running, alerts, record["closed"]), (["club"], [], False))
        busy.clear()
        running, alerts, record = attempt()  # at once: nothing puts it off
        self.assertEqual((running, alerts, record["closed"]), ([], ["The demonstration is closed"], True))

    def test_a_busy_lock_does_not_cost_an_hour(self):
        """It closes, because the old entries must go, and then tries at each run."""
        self.slot = reset.time.time() - 2400
        attempt = self.attempts(at=self.slot - 43200)
        for _ in range(3):  # with one alert
            running, alerts, record = attempt(busy=True)
            self.assertEqual((running, alerts, record["closed"]), ([], ["The demonstration is closed"], True))
            self.assertTrue(reset.due(record, reset.time.time()))
        for _ in range(2):  # a fault of its own, which one more alert names
            running, alerts, record = attempt()
            self.assertGreater(record["next"], reset.time.time() + 3000)
            self.assertEqual(alerts, ["The demonstration is closed"] * 2)
            reset.save(record, next=0)
        self.assertEqual(len(attempt(busy=True)[1]), 2)
        for argv, code in ((["--scheduled"], 75), (["--locked", "--scheduled"], 1)):  # the server's lock, and another
            with self.subTest(argv):
                self.addCleanup(setattr, reset, "locked", reset.locked)
                self.addCleanup(setattr, reset, "failed", reset.failed)
                reset.save({"at": self.slot - 43200})
                asked, reset.locked = [], lambda *_, **__: 75
                reset.failed = lambda why, busy=False: asked.append(busy)
                reset.take = lambda *_: False
                self.assertEqual((reset.main(argv), asked), (code, [True]))

    def refusing(self, wait=20):
        """A deploy that refuses the club, as another process: vps-deploy-precheck
        itself. The timer's record is where it looks for one."""
        code = ("import importlib.machinery as m, importlib.util as u, sys\nsys.dont_write_bytecode = True\n"
                "l = m.SourceFileLoader('p', sys.argv[1]); p = u.module_from_spec(u.spec_from_loader('p', l)); l.exec_module(p)\n"
                "p.DEMO_RECORD, p.DEMO_LOCK, p.DEMO_LOCK_SECONDS = sys.argv[2], sys.argv[3], float(sys.argv[4])\n"
                "print('ready', flush=True)\n"
                "p.refuse({'club': {'image': 'refused', 'labels': {'vps-scaffold.side': 'demonstration'}}}, {'club'})\n")
        deploy = subprocess.Popen([sys.executable, "-I", "-c", code, REPO / "ansible/roles/deploy-user/files/vps-deploy-precheck",
                                   reset.RECORD, reset.RECORD_LOCK, str(wait)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(deploy.communicate)
        self.addCleanup(deploy.kill)
        self.assertEqual(deploy.stdout.readline(), "ready\n")
        return deploy

    def test_a_refusal_during_an_alert_stays(self):
        self.slot = reset.time.time() - 7200
        self.attempts(at=5, refused={})
        reset.run = lambda *_, **__: self.assertEqual(self.refusing().wait(20), 0)  # the alert holds no lock
        reset.tell("why", False)
        self.assertEqual(reset.load(), {"at": 5, "refused": {"club": "refused"}, "told": "open"})
        reset.run = lambda *_, **__: reset.change(anew=True, at=6)  # a reset succeeds: a later fault is told again
        reset.tell("why", True)
        self.assertEqual(reset.load(), {"at": 6, "refused": {"club": "refused"}})

    def test_a_refusal_at_any_moment_of_another_change_stays(self):
        """The deploy comes between the reading and the replacing."""
        self.slot = reset.time.time() - 7200
        services = {"club": {"image": "refused", "labels": {"vps-scaffold.side": "demonstration"}}}
        for name, change in (("failed", lambda: reset.failed("why")), ("change", lambda: reset.change(closed=True)),
                             ("success", lambda: reset.change(anew=True, at=6)), ("hold", lambda: reset.hold(services, []))):
            with self.subTest(name):
                self.attempts(at=5, closed=True, told="closed", refused={})
                reset.ours = lambda *_: []
                load, deploys = reset.load, []

                def slow():
                    record = load()
                    if not deploys:
                        deploys.append(self.refusing())
                        time.sleep(0.5)  # long enough to write, if nothing stops it
                        self.assertIsNone(deploys[0].poll())
                    return record
                reset.load = slow
                try:
                    change()
                finally:
                    reset.load = load
                self.assertEqual(deploys[0].wait(20), 0)
                self.assertEqual(reset.load()["refused"], {"club": "refused"})

    def test_without_the_records_lock_nothing_refused_can_start(self):
        self.slot = reset.time.time() - 7200
        self.addCleanup(setattr, reset, "RECORD_LOCK_SECONDS", reset.RECORD_LOCK_SECONDS)
        reset.RECORD_LOCK_SECONDS = 0.1
        attempt = self.attempts(at=5, refused={})
        text = reset.RECORD.read_text()
        with reset.alone() as mine:
            self.assertTrue(mine)
            deploy = self.refusing(0.1)  # it cannot say what it refuses, so it ends
            self.assertEqual(deploy.wait(20), 1)
            self.assertIn("could not be told", deploy.stderr.read())
            self.assertEqual(attempt()[:2], ([], ["The demonstration is closed"]))  # as when the disk is full
            for change in (lambda: reset.change(closed=True), lambda: reset.hold({}, [])):  # the club has stopped
                with self.assertRaises(reset.Busy):
                    change()
            self.assertEqual(reset.RECORD.read_text(), text)
        reset.RECORD_LOCK = str(self.tmp / "none/lock")  # it cannot be made
        with reset.alone() as mine:
            self.assertFalse(mine)

    def test_times_that_only_a_wrong_clock_can_have_written(self):
        now = reset.time.time()
        self.slot = now - 60
        year = now + 365 * 86400
        for record in ({"at": year}, {"at": 5, "tried": year, "next": year, "tries": 1}, {"at": "x", "next": None}):
            with self.subTest(record):
                self.assertTrue(reset.missed(record, now))
                self.assertTrue(reset.due(record, now))
        attempt = self.attempts(at=5, tried=year, next=year, tries=1)
        self.assertLess(attempt()[2]["next"], now + 600)

    def test_an_app_cannot_keep_its_folder(self):
        top, away = self.tmp / "deploy_club_data", self.tmp / "staff"
        for folder in (top, away):
            folder.mkdir()
        (away / "kept").write_text("x")
        (top / "link").symlink_to(away)
        (top / "file").write_text("x")
        here = os.getcwd()
        try:
            os.chdir(top)
            for _ in range(1500):
                os.mkdir("d" * 40)
                os.chdir("d" * 40)
            os.symlink(away, "link")
        finally:
            os.chdir(here)
        self.addCleanup(reset.DELETING.__setitem__, 0, reset.DELETE_SECONDS)
        reset.DELETING[0] = 0  # all of the time that a run has for this is spent
        with self.assertRaisesRegex(reset.Stop, "took more than"):
            reset.delete(top)
        reset.DELETING[0] = 60
        reset.delete(top)
        self.assertFalse(top.exists())
        self.assertEqual([p.name for p in away.iterdir()], ["kept"])
        self.assertLess(reset.DELETING[0], 60)

    def test_only_the_end_of_an_apps_output_is_kept(self):
        r = reset.Brief("/bin/sh", "-c", "yes | head -c 50000000; echo the reason; exit 3").end(60)
        self.assertEqual((r.returncode, reset.last_line(r)), (3, "the reason"))
        self.assertLessEqual(len(r.stdout), 2000)
        r = reset.Brief("/bin/sh", "-c", "yes").end(1)
        self.assertEqual((r.returncode, r.stdout), (124, ""))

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

    def test_no_other_account_can_open_a_lock(self):
        """Whoever can read a lock can hold it, and so stop deploys and resets."""
        self.addCleanup(reset.HELD.clear)
        self.addCleanup(os.umask, os.umask(0))  # so that only the script limits the mode
        self.addCleanup(setattr, reset, "RECORD", reset.RECORD)
        reset.RECORD = self.tmp / "record.json"

        def alone():
            with reset.alone() as mine:
                self.assertTrue(mine)
        for name, use in (("take", lambda: reset.take(reset.RECORD_LOCK, 0)), ("alone", alone),
                          ("deploy", lambda: self.assertEqual(self.refusing().wait(20), 0))):
            for before in (None, 0o644):  # made here, and there already, as a shell makes one
                with self.subTest(name, before=before):
                    reset.RECORD_LOCK = str(self.tmp / f"{name}-{before}")
                    if before:
                        Path(reset.RECORD_LOCK).touch()
                        os.chmod(reset.RECORD_LOCK, before)
                    use()
                    self.assertEqual(os.stat(reset.RECORD_LOCK).st_mode & 0o777, 0o600)

    def test_only_the_engines_copies_of_these_apps_go(self):
        folder = self.tmp / "backbar-snapshots"
        ours = ["20261228T000000Z-abc--club"]
        ours.append("20261228T000000Z-abc--auth-demo")
        kept = ["20261228T000000Z-abc--auth", "20261228T000000Z-abc--staff", "20261228T000000Z-abc--other-club", "20261228T000000Z-abc--club--db", "club"]
        for name in ours + kept:
            (folder / name).mkdir(parents=True)
        self.addCleanup(setattr, reset, "docker", reset.docker)
        self.addCleanup(setattr, reset, "JOURNAL", reset.JOURNAL)
        reset.docker, reset.JOURNAL = lambda *_: f"{self.tmp}\n", self.tmp / "current"
        demo = types.SimpleNamespace(apps=[types.SimpleNamespace(name="club")], gateway=types.SimpleNamespace(name="auth-demo"))
        reset.JOURNAL.write_text("")  # an unfinished deploy may still need one
        reset.forget_snapshots(demo)
        self.assertEqual({p.name for p in folder.iterdir()}, set(ours + kept))
        reset.JOURNAL.unlink()
        reset.forget_snapshots(demo)
        self.assertEqual({p.name for p in folder.iterdir()}, set(kept))

    def test_the_shell_engine_asks_nothing_about_this_data(self):
        """Only where both releases have the service on the demonstration side."""
        text = (REPO / "ansible/roles/deploy-user/templates/vps-deploy.j2").read_text()
        scan = text[text.index("migration_scan() {"):].split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        compose = self.tmp / "compose"
        compose.write_text('#!/bin/sh\ncat "$1/config.json"\n')
        compose.chmod(0o755)

        def ask(change=lambda old, new: None):
            for n, name in enumerate(("old", "new")):
                root = self.tmp / name
                for f, content in {"scaffold/scripts/server/demogateway.py": "", ".generated/caddy/demo-side.yml":
                                   "# Generated\nservices:\n  club:\n    labels:\n      a: b\nvolumes:\n  staff:\n    labels: {}\n",
                                   "config.json": json.dumps({"services": {
                                       "club": {"image": f"club:{n}", "labels": {"vps-scaffold.side": "demonstration",
                                                                                "vps-scaffold.deploy.migration": "incompatible"}},
                                       "staff": {"image": f"staff:{n}", "labels": {"vps-scaffold.side": "demonstration"}}}})}.items():
                    (root / f).parent.mkdir(parents=True, exist_ok=True)
                    (root / f).write_text(content)
            change(self.tmp / "old", self.tmp / "new")
            return subprocess.run([sys.executable, "-I", "-", str(self.tmp / "old"), str(self.tmp / "new"), str(compose)],
                                  input=scan, capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(ask(), "|staff")  # a label alone says nothing
        for name, change in {
                "until now on the standard side": lambda old, new: (old / ".generated/caddy/demo-side.yml").unlink(),
                "a release that checks nothing": lambda old, new: (new / "scaffold/scripts/server/demogateway.py").unlink(),
                "a list without the label": lambda old, new: (new / "config.json").write_text(
                    (new / "config.json").read_text().replace("demonstration", "other"))}.items():
            with self.subTest(name):
                self.assertEqual(ask(change), "club|staff")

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
