#!/usr/bin/env python3
"""Tests for vps-job-result and vps-job-freshness, with a fake systemctl and a
fake vps-notify. Run from the repository root:

    python3 ansible/roles/notify/files/test_vps_job_freshness.py

Also holds the configuration to its promises: every timer in
ansible/host-expectations.tsv has its service recorded, and the default
limits are the ones agreed (backup and log export 3 h, the security-update
check 48 h, the vulnerability scan, backup verify and CIS scan 8 days, the
restore drill 40 days).
"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest

import yaml

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[3]
RECORD = HERE / "vps-job-result"
CHECK = HERE / "vps-job-freshness"
DEFAULTS = HERE.parent / "defaults" / "main.yml"
EXPECTATIONS = ROOT / "ansible" / "host-expectations.tsv"

FAKE_SYSTEMCTL = r'''#!/usr/bin/env python3
import json, os, sys
s = json.load(open(os.environ["FAKE_SYSTEMCTL_STATE"]))
a = [x for x in sys.argv[1:] if x != "--timestamp=unix"]
if a[0] == "cat":
    sys.exit(0 if a[1] in s.get("installed", []) else 1)
if a[0] == "is-enabled":
    print("enabled" if a[1] in s.get("enabled", []) else "disabled"); sys.exit(0)
if a[0] == "list-timers":
    rows = [{"unit": t, "next": s.get("next", {}).get(t, 0) * 1000000} for t in a[3:] if t in s.get("next", {})]
    print(json.dumps(rows)); sys.exit(0)
if a[0] == "show" and a[1] == "-P":
    print(s.get("props", {}).get(a[3], {}).get(a[2], "")); sys.exit(0)
sys.exit(1)
'''
FAKE_NOTIFY = r'''#!/usr/bin/env python3
import json, os, sys
with open(os.environ["FAKE_NOTIFY_LOG"], "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
'''

HOUR, DAY = 3600, 86400


class Env:
    def __init__(self, tmp):
        self.d = pathlib.Path(tmp)
        (self.d / "bin").mkdir()
        for name, body in (("systemctl", FAKE_SYSTEMCTL), ("vps-notify", FAKE_NOTIFY)):
            p = self.d / "bin" / name
            p.write_text(body)
            p.chmod(0o755)
        self.results = self.d / "results"
        self.config = self.d / "job-freshness.tsv"
        self.sysstate = self.d / "systemctl.json"
        self.notes = self.d / "notify.log"
        self.set_systemd()

    def set_systemd(self, installed=(), enabled=(), props=None, next_runs=None):
        self.sysstate.write_text(json.dumps({"installed": list(installed), "enabled": list(enabled),
                                             "props": props or {}, "next": next_runs or {}}))

    def env(self, **extra):
        e = dict(os.environ)
        e.update({"VPS_JOB_RESULTS_DIR": str(self.results), "VPS_JOB_FRESHNESS_CONFIG": str(self.config),
                  "VPS_JOB_SYSTEMCTL": str(self.d / "bin" / "systemctl"),
                  "VPS_JOB_NOTIFY": str(self.d / "bin" / "vps-notify"),
                  "FAKE_SYSTEMCTL_STATE": str(self.sysstate), "FAKE_NOTIFY_LOG": str(self.notes)})
        e.update(extra)
        return e

    def record(self, unit, **extra):
        return subprocess.run([sys.executable, "-I", str(RECORD), unit], env=self.env(**extra),
                              capture_output=True, text=True)

    def check(self, *args):
        return subprocess.run([sys.executable, "-I", str(CHECK), *args], env=self.env(),
                              capture_output=True, text=True)

    def read(self, unit):
        return json.loads((self.results / f"{unit}.json").read_text())

    def write_record(self, unit, last_success, result="success", reason=""):
        self.results.mkdir(exist_ok=True)
        (self.results / f"{unit}.json").write_text(json.dumps({
            "unit": unit, "last_attempt": int(time.time()) - 60, "result": result,
            "failure_reason": reason, "last_success": last_success, "next_run": None,
            "person_needed": result != "success"}))

    def notes_sent(self):
        return [json.loads(l) for l in self.notes.read_text().splitlines()] if self.notes.exists() else []

    def statuses(self):
        out = json.loads(self.check("--json").stdout)
        return {j["unit"]: j["status"] for j in out["jobs"]}


def defaults():
    return yaml.safe_load(DEFAULTS.read_text())


def scheduled(env, *units):
    env.set_systemd(installed=units, enabled=[u.replace(".service", ".timer") for u in units])


class Recorder(unittest.TestCase):
    def test_success_then_failure_keeps_last_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            e = Env(tmp)
            e.set_systemd(props={
                "backup.service": {"ExecMainStartTimestamp": "@1700000000", "TriggeredBy": "backup.timer"}},
                next_runs={"backup.timer": 1700003600})
            r = e.record("backup.service", SERVICE_RESULT="success", EXIT_CODE="exited", EXIT_STATUS="0")
            self.assertEqual(r.returncode, 0, r.stderr)
            rec = e.read("backup.service")
            self.assertEqual(rec["last_attempt"], 1700000000)
            self.assertEqual(rec["last_success"], 1700000000)
            self.assertEqual(rec["next_run"], 1700003600)
            self.assertFalse(rec["person_needed"])
            self.assertEqual(rec["failure_reason"], "")

            e.set_systemd(props={
                "backup.service": {"ExecMainStartTimestamp": "@1700003600", "TriggeredBy": "backup.timer"}},
                next_runs={"backup.timer": 1700007200})
            e.record("backup.service", SERVICE_RESULT="exit-code", EXIT_CODE="exited", EXIT_STATUS="3")
            rec = e.read("backup.service")
            self.assertEqual(rec["last_attempt"], 1700003600)
            self.assertEqual(rec["last_success"], 1700000000)
            self.assertEqual(rec["result"], "exit-code")
            self.assertEqual(rec["failure_reason"], "The job exited with status 3.")
            self.assertTrue(rec["person_needed"])
            self.assertEqual(oct((e.results / "backup.service.json").stat().st_mode & 0o777), "0o640")

    def test_a_job_that_keeps_being_skipped_becomes_overdue(self):
        with tempfile.TemporaryDirectory() as tmp:
            e, unit = Env(tmp), "backup.service"
            e.config.write_text(f"{unit} 3h\n")
            e.set_systemd(installed=[unit], enabled=["backup.timer"])
            for hours, status in ((2, "ok"), (4, "overdue")):
                success = int(time.time()) - hours * HOUR
                e.write_record(unit, success)
                e.record(unit, SERVICE_RESULT="exec-condition", EXIT_CODE="exited", EXIT_STATUS="1")
                self.assertEqual((e.read(unit)["result"], e.read(unit)["last_success"]), ("exec-condition", success))
                self.assertEqual(e.statuses()[unit], status)
            e.check("--notify")
            self.assertEqual(len(e.notes_sent()), 1)

    def test_failure_with_no_history_and_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            e = Env(tmp)
            e.record("vuln-scan.service", SERVICE_RESULT="timeout", EXIT_CODE="killed", EXIT_STATUS="TERM")
            rec = e.read("vuln-scan.service")
            self.assertIsNone(rec["last_success"])
            self.assertIsNone(rec["next_run"])
            self.assertIn("time limit", rec["failure_reason"])

    def test_refuses_a_bad_unit_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            e = Env(tmp)
            self.assertEqual(e.record("../../etc/passwd").returncode, 2)
            self.assertFalse(e.results.exists())


class Freshness(unittest.TestCase):
    def test_default_limits(self):
        """Each default limit: just inside is on time, just outside is overdue."""
        jobs = {j["unit"]: j["max_age"] for j in defaults()["notify_job_freshness"]}
        self.assertEqual(jobs, {
            "backup.service": "3h", "log-export.service": "3h",
            "pending-security-updates.service": "48h", "vuln-scan.service": "8d",
            "backup-verify.service": "8d", "vps-cis-scan.service": "8d", "vps-host-audit.service": "8d", "restore-drill.service": "40d",
            "vps-ownership-watch.service": "9d"})
        secs = {"h": HOUR, "d": DAY}
        with tempfile.TemporaryDirectory() as tmp:
            e = Env(tmp)
            e.config.write_text("".join(f"{u} {a}\n" for u, a in jobs.items()))
            scheduled(e, *jobs)
            now = int(time.time())
            for unit, age in jobs.items():
                limit = int(age[:-1]) * secs[age[-1]]
                e.write_record(unit, now - limit + 120)
            self.assertEqual(set(e.statuses().values()), {"ok"})
            for unit, age in jobs.items():
                limit = int(age[:-1]) * secs[age[-1]]
                e.write_record(unit, now - limit - 120)
            self.assertEqual(set(e.statuses().values()), {"overdue"})

    def test_seed_record_and_watch(self):
        with tempfile.TemporaryDirectory() as tmp:
            e = Env(tmp)
            seed = e.d / "seed"
            seed.mkdir()
            (seed / "web").write_text("x")
            old = time.time() - 5 * HOUR
            os.utime(seed / "web", (old, old))
            e.config.write_text(f"backup.service 3h {seed}\nbackup-verify.service 8d -\n")
            scheduled(e, "backup.service", "backup-verify.service")
            st = e.statuses()
            self.assertEqual(st["backup.service"], "overdue", "a stale seed counts")
            self.assertEqual(st["backup-verify.service"], "ok", "a job with no record is watched from now")
            os.utime(seed / "web", None)
            self.assertEqual(e.statuses()["backup.service"], "ok", "a fresh seed counts")
            e.write_record("backup.service", int(time.time()) - 4 * HOUR)
            self.assertEqual(e.statuses()["backup.service"], "overdue", "the record wins over the seed")
            # Watching began nine days ago with no success since.
            e.check("--notify")
            state = json.loads((e.results / "freshness.json").read_text())
            state["watching_since"]["backup-verify.service"] = int(time.time()) - 9 * DAY
            (e.results / "freshness.json").write_text(json.dumps(state))
            self.assertEqual(e.statuses()["backup-verify.service"], "overdue")

    def test_timeout_is_not_a_success_even_with_a_new_report(self):
        unit = "restore-drill.service"
        for overdue in (False, True):
            with self.subTest(overdue=overdue), tempfile.TemporaryDirectory() as tmp:
                e = Env(tmp)
                reports = e.d / "drills"
                reports.mkdir()
                e.config.write_text(f"{unit} 40d {reports}\n")
                scheduled(e, unit)
                stamp = None
                if overdue:
                    old = reports / "old.txt"
                    old.write_text("Old drill\nRESULT: PASS\n")
                    (reports / "latest.txt").symlink_to(old.name)
                    stamp = int(time.time()) - 41 * DAY
                    os.utime(old, (stamp, stamp))
                    e.check("--notify")
                    self.assertEqual(len(e.notes_sent()), 1)
                else:
                    (reports / "latest.txt").write_text("Previous drill\nRESULT: FAIL (1 service(s))\n")
                (reports / "new.txt").write_text("Started")
                # The hourly check can run before the recorder sees the timeout.
                job = json.loads(e.check("--notify", "--json").stdout)["jobs"][0]
                self.assertEqual(job["last_success"], stamp)
                self.assertEqual(len(e.notes_sent()), int(overdue))
                e.write_record(unit, None, "timeout", "The job timed out.")
                job = json.loads(e.check("--notify", "--json").stdout)["jobs"][0]
                self.assertIsNone(job["last_success"])
                self.assertIsNone(job["source"])
                self.assertEqual(job["status"], "overdue" if overdue else "ok")
                self.assertIn("timed out", job["detail"])
                self.assertEqual(len(e.notes_sent()), int(overdue))
                e.write_record(unit, int(time.time()))
                self.assertEqual(e.check("--notify").returncode, 0)
                self.assertEqual(len(e.notes_sent()), 2 if overdue else 0)

    def test_next_run_follows_the_current_timer_schedule(self):
        with tempfile.TemporaryDirectory() as tmp:
            e = Env(tmp)
            unit, timer = "log-export.service", "log-export.timer"
            systemd = {"installed": [unit], "enabled": [timer], "props": {unit: {"TriggeredBy": timer}}}
            e.config.write_text(f"{unit} 1h\n")
            e.write_record(unit, None, "exit-code", "The job exited with status 1.")

            next_run = int(time.time()) + HOUR
            e.set_systemd(**systemd, next_runs={timer: next_run})
            job, = json.loads(e.check("--json").stdout)["jobs"]
            self.assertEqual(job["next_run"], next_run)
            next_run_utc = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(next_run))
            self.assertIn(f"Its next run is at {next_run_utc}.", job["detail"])

            # A recent success keeps the job on time even when a later run failed.
            e.write_record(unit, int(time.time()) - 600, "exit-code", "The job exited with status 1.")
            report = e.check()
            self.assertEqual(report.returncode, 0)
            self.assertIn("last succeeded", report.stdout)
            self.assertIn("The job exited with status 1.", report.stdout)
            self.assertIn(f"Its next run is at {next_run_utc}.", report.stdout)

            e.record(unit, SERVICE_RESULT="exit-code", EXIT_CODE="exited", EXIT_STATUS="1")
            self.assertEqual(e.read(unit)["next_run"], next_run)
            e.set_systemd(**systemd, next_runs={timer: 0})
            job, = json.loads(e.check("--json").stdout)["jobs"]
            self.assertIsNone(job["next_run"])
            self.assertNotIn("Its next run is at", job["detail"])

    def test_not_scheduled_is_not_alerted(self):
        with tempfile.TemporaryDirectory() as tmp:
            e = Env(tmp)
            e.config.write_text("restore-drill.service 40d\nvps-cis-scan.service 8d\n")
            e.set_systemd(installed=["vps-cis-scan.service"], enabled=[])
            e.write_record("vps-cis-scan.service", 1)
            st = e.statuses()
            self.assertEqual(st, {"restore-drill.service": "not-scheduled", "vps-cis-scan.service": "not-scheduled"})
            self.assertEqual(e.check("--notify").returncode, 0)
            self.assertEqual(e.notes_sent(), [])

    def test_alert_once_repeat_daily_and_recover(self):
        with tempfile.TemporaryDirectory() as tmp:
            e = Env(tmp)
            e.config.write_text("backup.service 3h\nlog-export.service 3h\n")
            scheduled(e, "backup.service", "log-export.service")
            now = int(time.time())
            e.write_record("backup.service", now - 5 * HOUR, result="exit-code",
                           reason="The job exited with status 1.")
            e.write_record("log-export.service", now - HOUR)
            self.assertEqual(e.check().returncode, 1, "without --notify an overdue job fails the check")
            self.assertEqual(e.check("--notify").returncode, 0)
            sent = e.notes_sent()
            self.assertEqual(len(sent), 1)
            title, body, priority = sent[0][:3]
            self.assertEqual(title, "A scheduled job is overdue")
            self.assertEqual(priority, "high")
            self.assertIn("backup.service last succeeded 5 h ago, and the limit is 3 h.", body)
            self.assertIn("The job exited with status 1.", body)
            self.assertNotIn("log-export.service", body)

            e.check("--notify")
            self.assertEqual(len(e.notes_sent()), 1, "no repeat within a day")

            e.write_record("log-export.service", now - 4 * HOUR)
            e.check("--notify")
            sent = e.notes_sent()
            self.assertEqual(len(sent), 2, "a newly overdue job alerts at once")
            self.assertEqual(sent[1][0], "Scheduled jobs are overdue")

            state = json.loads((e.results / "freshness.json").read_text())
            state["last_alert"] = now - 25 * HOUR
            (e.results / "freshness.json").write_text(json.dumps(state))
            e.check("--notify")
            self.assertEqual(len(e.notes_sent()), 3, "repeated after a day")

            e.write_record("backup.service", now - 60)
            e.write_record("log-export.service", now - 60)
            e.check("--notify")
            sent = e.notes_sent()
            self.assertEqual(len(sent), 4)
            self.assertEqual(sent[3][0], "Scheduled jobs are back on time")
            e.check("--notify")
            self.assertEqual(len(e.notes_sent()), 4, "the all-clear is sent once")

    def test_unreadable_settings_alert_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            e = Env(tmp)
            e.config.write_text("backup.service soon\n")
            self.assertEqual(e.check().returncode, 1)
            e.check("--notify")
            e.check("--notify")
            sent = e.notes_sent()
            self.assertEqual(len(sent), 1)
            self.assertIn("cannot read its settings", sent[0][0])


class Configuration(unittest.TestCase):
    def backup_env(self, tmp, services):
        """A backup configuration: services is {name: (extra env lines, stamp age in hours or None)}."""
        e = Env(tmp)
        conf, stamps = e.d / "restic", e.d / "stamps"
        (conf / "services").mkdir(parents=True)
        stamps.mkdir()
        (conf / "config.env").write_text("BACKUP_STALE_HOURS=3\n")
        for name, (extra, age) in services.items():
            (conf / "services" / f"{name}.env").write_text(f"SERVICE_NAME={name}\n{extra}")
            if age is not None:
                (stamps / name).write_text(str(int(time.time() - age * HOUR)))
        e.config.write_text("")
        scheduled(e, "backup.service")
        e.extra = {"VPS_BACKUP_CONFIG_DIR": str(conf), "VPS_BACKUP_STAMP_DIR": str(stamps)}
        orig = e.env
        e.env = lambda **kw: orig(**{**e.extra, **kw})
        return e

    def test_each_backup_service_is_checked_by_its_stamp(self):
        # What backup-freshness did, now in this check: a stamp older than the
        # limit alerts, an optional service is ignored, an interval stretches the limit.
        with tempfile.TemporaryDirectory() as tmp:
            e = self.backup_env(tmp, {"web": ("", 1), "db": ("", 5), "scratch": ("OPTIONAL=true\n", 50),
                                      "weekly": ("BACKUP_INTERVAL_HOURS=24\n", 20)})
            self.assertEqual(e.statuses(), {"backup:db": "overdue", "backup:weekly": "ok", "backup:web": "ok"})
            self.assertEqual(e.check("--notify").returncode, 0)
            sent = e.notes_sent()
            self.assertEqual(len(sent), 1)
            self.assertIn("The backup of db last succeeded", sent[0][1])
            self.assertNotIn("web", sent[0][1])

    def test_a_backup_service_with_no_stamp_is_overdue_only_after_the_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            e = self.backup_env(tmp, {"web": ("", None)})
            self.assertEqual(e.statuses(), {"backup:web": "ok"})
            e.check("--notify")
            state = json.loads((e.results / "freshness.json").read_text())
            state["watching_since"]["backup:web"] = int(time.time()) - 4 * HOUR
            (e.results / "freshness.json").write_text(json.dumps(state))
            self.assertEqual(e.statuses(), {"backup:web": "overdue"})

    def test_backup_services_are_not_checked_when_backups_are_not_scheduled(self):
        with tempfile.TemporaryDirectory() as tmp:
            e = self.backup_env(tmp, {"web": ("", 50)})
            e.set_systemd()  # a drill box: no backup timer
            self.assertEqual(e.statuses(), {})
            self.assertEqual(e.check("--notify").returncode, 0)
            self.assertEqual(e.notes_sent(), [])

    def test_a_service_name_that_is_not_a_plain_name_raises_an_alert(self):
        with tempfile.TemporaryDirectory() as tmp:
            e = self.backup_env(tmp, {"web": ("", 1)})
            (pathlib.Path(e.extra["VPS_BACKUP_CONFIG_DIR"]) / "services" / "odd.env").write_text("SERVICE_NAME=my app/x\n")
            self.assertEqual(e.statuses(), {"backup:odd.env": "overdue", "backup:web": "ok"})
            self.assertEqual(e.check("--notify").returncode, 0)
            sent = e.notes_sent()
            self.assertEqual(len(sent), 1)
            self.assertIn("SERVICE_NAME", sent[0][1])

    def test_backup_freshness_is_gone(self):
        d = defaults()
        self.assertNotIn("backup-freshness.service", d["notify_job_result_units"])
        self.assertFalse([l for l in EXPECTATIONS.read_text().splitlines() if l.startswith("backup-freshness")])
        self.assertFalse((ROOT / "ansible" / "roles" / "backup" / "files" / "backup-freshness").exists())

    def test_every_expected_timer_is_recorded(self):
        recorded = set(defaults()["notify_job_result_units"])
        for line in EXPECTATIONS.read_text().splitlines():
            parts = line.split()
            if not parts or parts[0].startswith("#") or parts[0] == "exempt":
                continue
            service = parts[0][: -len(".timer")] + ".service"
            self.assertIn(service, recorded, f"{parts[0]} is expected on servers; record {service}")

    def test_every_freshness_job_is_recorded(self):
        d = defaults()
        recorded = set(d["notify_job_result_units"])
        for job in d["notify_job_freshness"]:
            self.assertIn(job["unit"], recorded)

    def test_freshness_timer_is_expected(self):
        self.assertIn("vps-job-freshness.timer", EXPECTATIONS.read_text())


if __name__ == "__main__":
    unittest.main(verbosity=2)
