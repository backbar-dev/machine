#!/usr/bin/env python3
"""vps-monitor-record and the drop-ins that run it: each part's record from
fixtures, and that detailed publishing is one switch, off by default.

Run: python3 test_monitor_collector_record.py
"""

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import monitor_collector_testlib as lib  # noqa: E402

TOOL = os.path.join(lib.ROLE, "files", "vps-monitor-record")
A, B = "a" * 40, "b" * 40


def load(root):
    loader = importlib.machinery.SourceFileLoader("vps_monitor_record", TOOL)
    spec = importlib.util.spec_from_loader("vps_monitor_record", loader)
    mod = importlib.util.module_from_spec(spec)
    sys.dont_write_bytecode = True
    loader.exec_module(mod)
    for name in ("OUT", "DEPLOY_STATE", "SCAN_DIR", "TRIVY_CACHE", "APPLIED", "F2B_LOG"):
        setattr(mod, name, os.path.join(root, name.lower()))
    return mod


class Records(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.mod = load(self.root)

    def put(self, path, value):
        p = os.path.join(self.root, path)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(value if isinstance(value, str) else json.dumps(value))

    def get(self, name):
        with open(os.path.join(self.mod.OUT, name)) as f:
            d = json.load(f)
        self.assertEqual(d["schema"], "backbar.host-record/1")
        self.assertGreater(d["time"], 0)
        return d

    def manifest(self, **images):
        self.put("deploy_state/version-manifest.json", {
            "server_repo": {"live": B}, "machine": {"live": A},
            "services": [{"service": s, "state": "running", "image": f"ghcr.io/x/{s}:v1@sha256:{i * 64}", "image_id": "id" + i,
                          "pinned_digest": f"sha256:{i * 64}", "source": "https://github.com/x/y", "revision": A, "version": "v1"}
                         for s, i in images.items()]})

    def test_images_lists_only_changes(self):
        self.manifest(web="1", db="2")
        self.mod.images()
        first = self.get("images.json")
        self.assertEqual(first["changes"], [])
        self.mod.images()
        self.assertEqual(self.get("images.json")["changes"], [])
        self.manifest(web="3", db="2", new="4")
        self.mod.images()
        d = self.get("images.json")
        self.assertEqual(d["since"], first["since"])
        self.assertEqual([c["service"] for c in d["changes"]], ["web", "new"])
        web, new = d["changes"]
        self.assertEqual((web["from"]["digest"], web["to"]["digest"], web["release"]), ("sha256:" + "1" * 64, "sha256:" + "3" * 64, B))
        self.assertEqual(web["image"], "ghcr.io/x/web:v1")
        self.assertIsNone(new["from"])

    def test_images_keep_the_last_record_without_a_manifest(self):
        self.manifest(web="1")
        self.mod.images()
        self.put("deploy_state/version-manifest.json", {"services": None})
        with self.assertRaises(RuntimeError):
            self.mod.images()
        self.assertIn("web", self.get("images.json")["current"])

    def test_the_release_is_named_without_a_tag_in_the_deploys_copy(self):
        def git(*args):
            return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.org", *args],
                                  capture_output=True, text=True, check=True).stdout.strip()
        machine, copy = os.path.join(self.root, "machine"), os.path.join(self.mod.DEPLOY_STATE, "scaffold.git")
        git("init", "-q", "-b", "main", machine)
        git("-C", machine, "commit", "-q", "--allow-empty", "-m", "one")
        commit = git("-C", machine, "rev-parse", "HEAD")
        self.manifest(web="1")
        git("clone", "-q", "--bare", "--no-tags", machine, copy)
        self.put("applied", commit + "\n")
        real, reached = self.mod.run, [True]

        def run(argv, timeout=60):  # the real answer of git, from a folder in place of GitHub
            if "ls-remote" not in argv:
                return real(argv, timeout)
            self.assertIn(self.mod.MACHINE_URL, argv)
            return git("ls-remote", machine, argv[-1]) if reached[0] else None
        self.mod.run = run

        def named():
            self.mod.images()
            return self.get("images.json")["machine"]["release"]
        self.assertEqual(named(), "")
        # The release is published after the deploy, first as a plain tag.
        git("-C", machine, "tag", "v2026.12.30")
        self.assertEqual(named(), "v2026.12.30")
        git("-C", machine, "tag", "-a", "-m", "t", "v2026.12.30.2")
        self.assertEqual(named(), "v2026.12.30.2")
        reached[0] = False
        self.assertEqual(named(), "v2026.12.30.2")
        # The name of one commit is never kept for another.
        self.put("applied", B + "\n")
        self.assertEqual(named(), "")

    def docker(self, *containers):
        """Docker answers with these (service, image ID, reference) rows, or not at all."""
        def run(argv, timeout=60):
            if containers == (None,):
                return None
            if argv[1] == "ps":
                return "".join(f"c{i}\n" for i in range(len(containers)))
            return json.dumps([{"Image": i, "Config": {"Image": ref, "Labels": {"com.docker.compose.service": s}}}
                               for s, i, ref in containers])
        self.mod.run = run

    WEB = ("web", "id1", "ghcr.io/x/web:v1@sha256:" + "1" * 64)

    def scan(self):
        self.put("scan_dir/2026-12-02/trivy-web.json", {
            "ArtifactName": "id1", "Metadata": {"ImageID": "other", "RepoDigests": ["ghcr.io/x/web@sha256:" + "1" * 64]},
            "Results": [{"Vulnerabilities": [{"VulnerabilityID": "CVE-2026-1", "PkgName": "zlib", "InstalledVersion": "1.2",
                                              "FixedVersion": "1.3", "Severity": "CRITICAL", "Title": "A fault"}]}, {}]})
        os.utime(os.path.join(self.root, "scan_dir/2026-12-02/trivy-web.json"), (1796180000, 1796180000))

    def slow_status(self, state, limit):
        """systemctl lists the timers at once, then never the failed units."""
        self.put("bin/systemctl", f"""#!/bin/sh
case "$*" in
  is-system-running) echo {state};;
  list-timers*) echo '[]';;
  *) exec sleep 30;;
esac
""")
        os.chmod(os.path.join(self.root, "bin/systemctl"), 0o755)
        self.mod.record("status.json", {"timers": [], "failed": ["good.service"], "bans": None})
        return subprocess.run([sys.executable, TOOL, "status"], capture_output=True, text=True, timeout=25, env=dict(
            os.environ, PATH=os.path.join(self.root, "bin") + ":/usr/bin:/bin",
            VPS_MONITOR_RECORD_DIR=self.mod.OUT, VPS_MONITOR_RECORD_LIMIT=str(limit)))

    def test_the_time_limit_is_not_taken_for_a_failed_command(self):
        p = self.slow_status("running", 3)
        self.assertEqual(p.returncode, 1)
        self.assertIn("stopped after 3 seconds", p.stderr)
        self.assertEqual(self.get("status.json")["failed"], ["good.service"])

    def test_a_shutdown_ends_a_stuck_part_within_seconds(self):
        p = self.slow_status("stopping", 60)
        self.assertEqual(p.returncode, 1)
        self.assertIn("the server is shutting down", p.stderr)
        self.assertEqual(self.get("status.json")["failed"], ["good.service"])

    def test_vulnerabilities_reads_the_newest_scan(self):
        self.put("scan_dir/2026-12-01/trivy-old.json", {"ArtifactName": "id1", "Results": [{"Vulnerabilities": [{"VulnerabilityID": "CVE-OLD"}]}]})
        self.scan()
        self.put("scan_dir/2026-12-02/failed.txt", "")
        self.put("scan_dir/first-seen.json", {"CVE-2026-1|zlib|ghcr.io/x/web": "2026-11-30"})
        self.put("trivy_cache/db/metadata.json", {"UpdatedAt": "2026-12-02T01:02:03.123Z"})
        self.docker(self.WEB, ("worker", "id1", self.WEB[2]), ("redis", "id2", "redis:8"))
        self.mod.vulnerabilities()
        d = self.get("vulnerabilities.json")
        self.assertEqual((d["database"], d["time"]), (1796173323, 1796180000))
        web, redis = d["images"]
        self.assertEqual((web["services"], web["scanned"], web["findings"][0]["first_seen"]), (["web", "worker"], True, "2026-11-30"))
        # Running, and not in the scan: never "no findings".
        self.assertEqual((redis["ref"], redis["scanned"]), ("redis:8", False))

    def test_a_scan_that_could_not_start_is_no_result(self):
        self.docker(self.WEB)
        self.scan()
        self.mod.vulnerabilities()
        before = self.get("vulnerabilities.json")
        # vuln-scan makes the folder, then cannot fetch Trivy.
        os.makedirs(os.path.join(self.root, "scan_dir/2026-12-03"))
        self.assertEqual(self.mod.main(["x", "vulnerabilities"]), 1)
        self.put("scan_dir/2026-12-03/failed.txt", "")
        self.put("scan_dir/2026-12-03/summary.txt", "TOTAL HIGH=0 (no running containers)")
        self.assertEqual(self.mod.main(["x", "vulnerabilities"]), 1)
        self.assertEqual(self.get("vulnerabilities.json"), before)
        # Every image failed: that is a result, and it says so.
        self.put("scan_dir/2026-12-03/failed.txt", "ghcr.io/x/web:v1\n")
        self.assertEqual(self.mod.main(["x", "vulnerabilities"]), 0)
        self.assertFalse(self.get("vulnerabilities.json")["images"][0]["scanned"])

    def test_docker_without_an_answer_keeps_the_last_record(self):
        self.scan()
        self.docker(None)
        self.assertEqual(self.mod.main(["x", "vulnerabilities"]), 1)
        self.assertFalse(os.path.exists(os.path.join(self.mod.OUT, "vulnerabilities.json")))

    def test_the_time_of_the_check_is_apts_not_the_records(self):
        self.mod.APT_LISTS, self.mod.APT_CHECKED = os.path.join(self.root, "lists"), os.path.join(self.root, "stamp")
        with self.assertRaises(RuntimeError):
            self.mod.packages()  # no package lists, so no record
        self.assertFalse(os.path.exists(os.path.join(self.mod.OUT, "packages.json")))
        self.put("lists/archive_dists_noble_main_binary-amd64_Packages", "")
        self.assertEqual(self.mod.checked_at(), 0)
        self.put("stamp", "")
        os.utime(self.mod.APT_CHECKED, (1796000000, 1796000000))
        self.assertEqual(self.mod.checked_at(), 1796000000)

    def test_only_a_complete_check_leaves_the_stamp(self):
        tool = os.path.join(lib.ROOT, "ansible", "roles", "common", "files", "pending-security-updates")
        stamp = os.path.join(self.root, "stamp")
        for rc in (100, 0):
            self.put("bin/apt-get", f'#!/bin/sh\ncase "$*" in "update "*Error-Mode=any*) exit {rc};; esac\n')
            os.chmod(os.path.join(self.root, "bin/apt-get"), 0o755)
            subprocess.run(["bash", tool], capture_output=True, env=dict(
                os.environ, PATH=os.path.join(self.root, "bin") + ":/usr/bin:/bin", PATCH_SLA_STAMP=stamp))
            self.assertEqual(os.path.exists(stamp), rc == 0)

    def test_a_slow_part_stops_itself(self):
        self.put("live.sh", "echo 'PASS motd: static'; sleep 30\n")
        p = subprocess.run([sys.executable, TOOL, "live-state"], capture_output=True, text=True, timeout=20, env=dict(
            os.environ, VPS_MONITOR_RECORD_LIVE_STATE=os.path.join(self.root, "live.sh"),
            VPS_MONITOR_RECORD_DIR=self.mod.OUT, VPS_MONITOR_RECORD_LIMIT="1"))
        self.assertEqual(p.returncode, 1)
        self.assertIn("stopped after 1 seconds", p.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.mod.OUT, "live-state.txt")))

    def test_status_keeps_counts_and_no_address(self):
        answers = {
            "list-timers": json.dumps([{"next": 1796173323000000, "last": 0, "unit": "backup.timer", "activates": "backup.service"}]),
            "list-units": json.dumps([{"unit": "b.service", "active": "failed"}]),
            "show": "", "ps": "", "status": "|- Currently banned:\t2\n|- Total banned:\t9\n`- Banned IP list:\t192.0.2.1 192.0.2.2\n",
        }
        self.mod.run = lambda argv, timeout=60: answers[argv[1]]
        self.mod.status()
        d = self.get("status.json")
        self.assertEqual((d["failed"], d["bans"]), (["b.service"], {"now": 2, "total": 9}))
        self.assertEqual(d["timers"], [{"timer": "backup.timer", "unit": "backup.service", "last": 0, "next": 1796173323}])
        # systemd names no next run of the job that is making this record.
        answers["list-timers"] = json.dumps([{"next": None, "last": 1796173000000000, "unit": "vps-container-watch.timer", "activates": u}
                                             for u in ("vps-container-watch.service", "other.service")])
        self.mod.status()
        self.assertEqual([t["next"] for t in self.get("status.json")["timers"]], [1796173300, 0])
        self.assertNotIn("192.0.2.", json.dumps(d))
        answers["status"] = None
        self.mod.status()
        self.assertIsNone(self.get("status.json")["bans"])

    def test_status_says_how_each_job_last_ended(self):
        answers = {"list-timers": json.dumps([{"last": 1796173000000000, "next": 0, "unit": f"{u}.timer", "activates": a} for u, a in
                                              (("ok", "ok.service"), ("bad", "bad.service"), ("busy", "busy.service"),
                                               ("skip", "skip.service"), ("lock", "lock.service"), ("never", "never.service"), ("gone", None))]),
                   "list-units": "[]"}

        def unit(name, state="inactive", result="success", start="", end="", condition="yes", checked=""):
            return (f"Id={name}.service\nActiveState={state}\nResult={result}\nConditionResult={condition}\nConditionTimestamp={checked}\n"
                    f"InactiveExitTimestamp={start}\nInactiveEnterTimestamp={end}\n")

        def runs():
            return {t["unit"]: tuple(t.get(k) for k in ("started", "finished", "result", "success"))
                    for t in self.get("status.json")["timers"]}
        answers["show"] = "\n".join([unit("ok", start="@100", end="@110", checked="@100"),
                                     unit("bad", "failed", "exit-code", "@200", "@210", checked="@200"),
                                     unit("busy", "activating", start="@300", end="@290", checked="@300"),
                                     unit("skip", condition="no", checked="@400"),
                                     unit("lock", result="exec-condition", start="@600", end="@601", condition="no", checked="@600"),
                                     unit("never", condition="no")])
        self.mod.run = lambda argv, timeout=60: answers.get(argv[1])
        self.mod.container_health = dict
        self.mod.status()
        first = {"ok.service": (100, 110, "success", 100), "bad.service": (200, 210, "exit-code", 0), "busy.service": (None,) * 4,
                 "skip.service": (400, 400, "condition", 0), "lock.service": (600, 600, "exec-condition", 0), "never.service": (None,) * 4}
        self.assertEqual(runs(), first)
        # After a restart systemd has forgotten every run. One job has failed since.
        answers["show"] = "\n".join([unit("ok", "failed", "timeout", "@500", "@510", checked="@500"),
                                     *(unit(n, condition="no") for n in ("bad", "busy", "skip", "lock", "never"))])
        self.mod.status()
        self.assertEqual(runs(), {**first, "ok.service": (500, 510, "timeout", 100)})
        answers["show"] = None
        self.mod.status()
        self.assertEqual(runs()["bad.service"], first["bad.service"])

    def test_the_bans_of_the_day_before_are_counted_from_the_log(self):
        log = os.path.join(self.root, "fail2ban.log")
        self.mod.F2B_LOG = log
        day = 1796083200  # a midnight, UTC

        def line(at, text):
            return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(at)) + f",123 fail2ban.actions        [7]: NOTICE  {text}\n"
        with open(log, "w", encoding="utf-8") as f:
            f.write(line(day, "[sshd] Ban 192.0.2.1") + line(day + 14399, "[sshd] Restore Ban 192.0.2.1") + "no time\n"
                    + line(day + 14400, "[sshd] Found 192.0.2.2 - 2026-12-01 04:00:00") + line(day + 86399, "[sshd] Ban 192.0.2.2")
                    + line(day + 50000, "[sshd] Unban 192.0.2.1") + line(day + 50000, "[other] Ban 192.0.2.1")
                    + line(day + 86400, "[sshd] Ban 192.0.2.3"))
        now = day + 86400 + 300
        self.assertIsNone(self.mod.access(None, now), "the log starts within the day")
        with open(log + ".1", "w", encoding="utf-8") as f:
            f.write(line(day - 5, "[sshd] Ban 192.0.2.9"))
        got = self.mod.access(None, now)
        self.assertEqual(got, {"start": day, "ssh_bans": [1, 0, 0, 0, 0, 1], "ssh_failures": 1})
        os.unlink(log)
        self.assertEqual(self.mod.access(got, now + 3600), got, "a day is counted once")

    def identity(self, *outputs):
        return self.mod.identity_mode([{"End": f"t{i}", "Output": o} for i, o in enumerate(outputs)])

    def test_only_the_identity_line_is_taken_from_the_health_output(self):
        line, noise = "gateway-assertion=enforce", "GET /healthz from 203.0.113.9 key_id=kid-7f\n"
        for want, outputs in {
            "enforce": [line + "\n"], "warn": [line, noise + "gateway-assertion=warn\r\n" + noise], "off": ["ok", "gateway-assertion=off"],
        }.items():
            self.assertEqual(self.identity(*outputs), (want, f"t{len(outputs) - 1}"))
        for bad in ("x" + line, line + " extra", line + " ", " " + line, "note: " + line, line.upper(), "gateway-assertion=strict",
                    "gateway-assertion=", "gateway-assertion = enforce", line + "\n" + line, line + "\ngateway-assertion=off",
                    line + "\0", "p" * 4097 + "\n" + line, "", "ok"):
            self.assertEqual(self.identity(bad), (None, None), bad)
        # An older check never stands in for the newest.
        self.assertEqual(self.identity(line, "ok"), (None, None))
        self.assertEqual(self.identity(), (None, None))

    def test_live_state_keeps_a_failing_result_and_refuses_none(self):
        script = os.path.join(self.root, "live.sh")
        self.mod.LIVE_STATE = script
        self.put("live.sh", "echo 'PASS motd: static'; echo 'FAIL pam: no'; exit 1\n")
        self.mod.live_state()
        with open(os.path.join(self.mod.OUT, "live-state.txt")) as f:
            self.assertEqual(f.read(), "PASS motd: static\nFAIL pam: no\n")
        self.put("live.sh", "exit 1\n")
        with self.assertRaises(RuntimeError):
            self.mod.live_state()

    def test_records_are_for_root_only(self):
        old = os.umask(0o022)
        self.addCleanup(os.umask, old)
        self.manifest(web="1")
        self.mod.main(["x", "images"])
        self.assertEqual(os.stat(os.path.join(self.mod.OUT, "images.json")).st_mode & 0o777, 0o600)


def jobs():
    return lib.load_yaml(os.path.join(lib.ROLE, "vars", "main.yml"))["monitor_collector_record_jobs"]


class Switch(unittest.TestCase):
    def test_off_by_default_and_every_part_has_a_job(self):
        self.assertIs(lib.defaults()["monitor_collector_publish_details"], False)
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual({j["part"] for j in jobs()}, set(load(d).PARTS))
        # Each task waits for the switch, one way or the other.
        for t in lib.load_yaml(os.path.join(lib.ROLE, "tasks", "records.yml")):
            self.assertIn("monitor_collector_publish_details", str(t["when"]))

    def test_the_stop_limit_is_longer_than_a_part_may_take(self):
        with open(os.path.join(lib.ROLE, "tasks", "records.yml")) as f:
            text = f.read()
        self.assertIn("{% if item.unit != 'apt-daily-upgrade.service' %}\n          TimeoutStopSec=5min\n", text)
        with tempfile.TemporaryDirectory() as d:
            self.assertLessEqual(load(d).PART_LIMIT + 20, 300 - 30)

    def test_the_status_record_says_how_often_it_is_made(self):
        with open(os.path.join(lib.ROLE, "tasks", "records.yml")) as f:
            text = f.read()
        self.assertEqual(text.count("VPS_MONITOR_RECORD_STATUS_EVERY"), 2)
        notify = lib.load_yaml(os.path.join(lib.ROOT, "ansible", "roles", "notify", "defaults", "main.yml"))
        every = lib.load_yaml(os.path.join(lib.ROLE, "vars", "main.yml"))["monitor_collector_status_every"]
        self.assertIn("notify_container_watch_interval_min | default(%d)" % notify["notify_container_watch_interval_min"], every)

    def test_each_job_exists_in_machine(self):
        names = {f for _, _, files in os.walk(os.path.join(lib.ROOT, "ansible", "roles")) for f in files}
        with open(os.path.join(lib.ROOT, "ansible", "roles", "deploy-user", "tasks", "main.yml")) as f:
            self.assertIn("- name: vps-release-verify.service\n", f.read())
        for j in jobs():
            if j["unit"] not in ("apt-daily-upgrade.service", "vps-release-verify.service"):  # Ubuntu's own; written by a task
                self.assertTrue({j["unit"], j["unit"] + ".j2"} & names, j["unit"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
