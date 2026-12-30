#!/usr/bin/env python3
"""Every timer named under ansible/ is in ansible/host-expectations.tsv or
exempt there, and the table parses. Run: python3 scripts/tests/test_host_expectations.py"""

import importlib.util
import os
import re
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
spec = importlib.util.spec_from_file_location("conf", os.path.join(ROOT, "scripts", "host", "vps-conformance.py"))
conf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(conf)
TABLE = os.path.join(ROOT, "ansible", "host-expectations.tsv")
TIMER = re.compile(r"[A-Za-z0-9_@.-]+\.timer\b")


def timers_named_in_ansible():
    found = {}
    for top, _, files in os.walk(os.path.join(ROOT, "ansible")):
        for name in files:
            path = os.path.join(top, name)
            # A timer that only a test makes is not one a server has.
            if path == TABLE or "/molecule/" in path or name.startswith("test_"):
                continue
            if name.endswith(".timer") or name.endswith(".timer.j2"):
                found.setdefault(name[: -len(".j2")] if name.endswith(".j2") else name, path)
            try:
                with open(path, encoding="utf-8") as fh:
                    text = fh.read()
            except (UnicodeDecodeError, OSError):
                continue
            for t in TIMER.findall(text):
                found.setdefault(t, path)
    return found


class Table(unittest.TestCase):
    def test_parses(self):
        rows, exempt = conf.load_table(TABLE)
        self.assertTrue(rows)
        names = [r["timer"] for r in rows] + list(exempt)
        self.assertEqual(len(names), len(set(names)), "a timer is listed twice")

    def test_every_timer_is_listed_or_exempt(self):
        rows, exempt = conf.load_table(TABLE)
        listed = {r["timer"] for r in rows} | set(exempt)
        missing = {t: p for t, p in timers_named_in_ansible().items() if t not in listed}
        self.assertEqual(missing, {}, "add each timer to ansible/host-expectations.tsv, or exempt it with a reason")

    def test_conditions(self):
        inv = {"a": True, "b": "", "c": "x"}
        self.assertTrue(conf.holds("var:a", inv, False))
        self.assertFalse(conf.holds("var:b", inv, False))
        self.assertTrue(conf.holds("var:c", inv, False))
        self.assertTrue(conf.holds("var:missing:true", inv, False))
        self.assertFalse(conf.holds("var:missing", inv, False))
        self.assertTrue(conf.holds("!var:missing", inv, False))
        self.assertIsNone(conf.holds("var:a", None, False))
        self.assertTrue(conf.holds("release-tree", None, True))
        self.assertTrue(conf.holds("always", None, False))

    def test_backup_timers_stand_down_on_a_drill_box(self):
        # backup_timers_enabled=false or the drill-box marker makes the backup
        # role write /etc/vps-scaffold/backup-timers-off; the three backup
        # timers are then not expected to run (docs/09).
        import tempfile
        rows, _ = conf.load_table(TABLE)
        backup = {r["timer"]: r for r in rows if r["timer"] in
                  ("backup.timer", "backup-verify.timer", "restore-drill.timer")}
        self.assertEqual(len(backup), 3)
        with tempfile.TemporaryDirectory() as d:
            for name, r in backup.items():
                when = r["when"] if isinstance(r["when"], str) else "&".join(r["when"])
                self.assertIn("!file:/etc/vps-scaffold/backup-timers-off", when, name)
            self.assertTrue(conf.holds("file:" + d, {}, False))
            self.assertFalse(conf.holds("!file:" + d, {}, False))
            self.assertTrue(conf.holds("!file:" + d + "/absent", {}, False))

    def test_bad_rows_are_refused(self):
        import tempfile
        for line in ("x.timer always", "x.timer sometimes 2h", "x.timer always 2 weeks", "exempt x.timer"):
            with tempfile.NamedTemporaryFile("w", suffix=".tsv", delete=False) as f:
                f.write(line + "\n")
            try:
                with self.assertRaises(ValueError, msg=line):
                    conf.load_table(f.name)
            finally:
                os.unlink(f.name)


class LastRun(unittest.TestCase):
    def row(self, result):
        import tempfile
        from unittest import mock
        unit = {"LoadState": "loaded", "UnitFileState": "enabled", "ActiveState": "active", "Result": result}
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, "ansible"))
            with open(os.path.join(d, "ansible", "host-expectations.tsv"), "w") as f:
                f.write("backup.timer always 2h\n")
            with mock.patch.object(conf, "show", lambda *a: unit), mock.patch.object(conf, "last_trigger_age", lambda *a: 720):
                return conf.check(d, None)["results"][0]

    def test_a_skipped_run_is_a_note_and_not_a_failure(self):
        r = self.row("exec-condition")
        self.assertEqual((r["status"], r["detail"]), ("ok", "its last run was skipped by the job's own condition; last fired 12 min ago"))

    def test_a_failed_run_still_fails(self):
        for result in ("exit-code", "timeout", "oom-kill"):
            self.assertEqual(self.row(result)["status"], "fail")


class AccessGuardRow(unittest.TestCase):
    """The access guard's record shows in the conformance report (docs/12)."""

    def row(self, state=None, last=None, now=2_000_000_000):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            for name, doc in (("state.json", state), ("last.json", last)):
                if doc is not None:
                    with open(os.path.join(d, name), "w") as f:
                        json.dump(doc, f)
            saved = conf.GUARD_DIR
            conf.GUARD_DIR = d
            try:
                return conf.access_guard_row(now)
            finally:
                conf.GUARD_DIR = saved

    def test_no_row_where_the_guard_has_never_run(self):
        self.assertIsNone(self.row())

    def test_a_proven_apply_is_ok(self):
        self.assertEqual(self.row(last={"outcome": "ok", "at": 1_999_000_000})["status"], "ok")

    def test_a_reverted_apply_fails_and_names_the_checks(self):
        r = self.row(last={"outcome": "reverted", "at": 1_999_000_000, "failed": ["firewall-ssh", "ssh-admin"]})
        self.assertEqual(r["status"], "fail")
        self.assertIn("firewall-ssh, ssh-admin", r["detail"])

    def test_a_snapshot_left_armed_past_its_deadline_fails(self):
        r = self.row(state={"armed_at": 1_999_000_000, "deadline": 1_999_000_900}, now=2_000_000_000)
        self.assertEqual(r["status"], "fail")
        self.assertEqual(self.row(state={"armed_at": 1_999_999_000, "deadline": 1_999_999_900}, now=2_000_000_000), None)


class Markers(unittest.TestCase):
    """A box carrying the drill-box or backup-timers-off file makes no
    scheduled backups, so the conformance report and the weekly digest name
    each file that exists (docs/09)."""

    def test_conformance_names_each_marker(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            drill, off = os.path.join(d, "drill-box"), os.path.join(d, "backup-timers-off")
            saved = dict(conf.MARKERS)
            try:
                conf.MARKERS.clear()
                conf.MARKERS.update({drill: saved["/etc/vps-scaffold/drill-box"],
                                     off: saved["/etc/vps-scaffold/backup-timers-off"]})
                base = {"checked": 0, "failed": 0, "inventory": True, "results": []}
                report = dict(base, markers=[m for m in conf.MARKERS if os.path.exists(m)])
                self.assertNotIn("exists", conf.human(report))
                open(drill, "w").close()
                open(off, "w").close()
                report = dict(base, markers=[m for m in conf.MARKERS if os.path.exists(m)])
                text = conf.human(report)
                self.assertIn(drill + " exists", text)
                self.assertIn(off + " exists", text)
            finally:
                conf.MARKERS.clear()
                conf.MARKERS.update(saved)

    def test_backup_smoke_checks_both_timers_in_the_declared_mode(self):
        import subprocess

        with open(os.path.join(ROOT, "scripts/server/post-provision-smoke-test.sh"), encoding="utf-8") as f:
            smoke = f.read()
        start = smoke.index('    if remote "sudo test -f /etc/vps-scaffold/backup-timers-off"')
        branch = smoke[start:smoke.index("\n    service_count=", start)]
        # Run the real timer branch with stand-ins for the box and systemd.
        stubs = r"""
failed=0
remote() { [[ "$1" == 'sudo test -f /etc/vps-scaffold/backup-timers-off' && "$off" == yes ]]; }
warn() { printf '%s\n' "$1"; }
check_remote() {
    if ! eval "$2"; then printf '%s\n' "$1" >&2; failed=1; fi
}
sudo() {
    if [[ "$1" == test && "$2" == -f ]]; then
        case "$3" in
            /etc/systemd/system/backup.timer) return 0 ;;
            /etc/systemd/system/backup-verify.timer) [[ "$verify_active" != missing ]]; return ;;
            *) return 99 ;;
        esac
    fi
    [[ "$1" == systemctl ]] || return 99
    local quiet=no timer="$3" status
    if [[ "$3" == --quiet ]]; then quiet=yes; timer="$4"; fi
    case "$2/$timer" in
        is-active/backup.timer) status="$backup_active" ;;
        is-enabled/backup.timer) status="$backup_enabled" ;;
        is-active/backup-verify.timer) status="$verify_active" ;;
        is-enabled/backup-verify.timer) status="$verify_enabled" ;;
        *) return 99 ;;
    esac
    [[ "$quiet" == yes ]] || printf '%s\n' "$status"
    [[ "$status" == active || "$status" == enabled || "$status" == enabled-runtime ]]
}
"""
        options = ("off", "backup_active", "backup_enabled", "verify_active", "verify_enabled")
        stopped = " is installed, inactive and disabled"
        cases = [
            ("normal", ("no", "active", "enabled", "active", "enabled"), ()),
            ("paused", ("yes", "inactive", "disabled", "inactive", "disabled"), ()),
            ("missing verification unit", ("yes", "inactive", "disabled", "missing", "disabled"),
             ("backup-verify.timer" + stopped,)),
            ("inconsistent pause", ("yes", "active", "disabled", "inactive", "enabled"),
             ("backup.timer" + stopped, "backup-verify.timer" + stopped)),
            ("verification off during ordinary operation", ("no", "active", "enabled", "inactive", "disabled"),
             ("backup-verify.timer is active", "backup-verify.timer is enabled")),
            ("backup enabled only until reboot", ("no", "active", "enabled-runtime", "active", "enabled"),
             ("backup.timer is enabled",)),
        ]
        for name, settings, failures in cases:
            with self.subTest(name=name):
                result = subprocess.run(
                    ["bash", "-s"], input=stubs + branch + '\nexit "$failed"\n',
                    env=dict(zip(options, settings), PATH="/usr/bin:/bin"),
                    text=True, capture_output=True, timeout=10,
                )
                self.assertEqual(result.returncode, int(bool(failures)), result.stderr)
                self.assertEqual(result.stderr.splitlines(), list(failures))
                if name == "paused":
                    self.assertIn("no scheduled backups", result.stdout)
                    self.assertIn("backup_timers_enabled=true and vps_drill_box=false", result.stdout)
                    self.assertIn("Keep the timers off on drill boxes", result.stdout)

    def test_weekly_digest_counts_the_bans_in_fail2bans_log(self):
        import subprocess
        import tempfile
        script = os.path.join(ROOT, "ansible", "roles", "notify", "files", "vps-log-digest")
        with tempfile.TemporaryDirectory() as d:
            for tool, does in (("journalctl", "exit 0"), ("ss", "exit 0"), ("docker", "exit 0"), ("vps-notify", "exit 0"),
                               ("date", 'case "$*" in "-d "*) echo "2026-12-23 12:00:00";; *) exec /bin/date "$@";; esac')):
                with open(os.path.join(d, tool), "w") as f:
                    f.write(f"#!/bin/sh\n{does}\n")
                os.chmod(os.path.join(d, tool), 0o755)
            log = os.path.join(d, "fail2ban.log")

            def line(at, text):
                return f"{at},123 fail2ban.actions        [7]: NOTICE  {text}\n"

            def run():
                env = {"PATH": d + ":/usr/bin:/bin", "VPS_NOTIFY_CONF": "/dev/null", "VPS_NOTIFY_STATE_DIR": d, "FAIL2BAN_LOG": log}
                return subprocess.run(["bash", script], env=env, capture_output=True, text=True, timeout=60).stdout
            self.assertIn("unknown fail2ban bans", run())
            with open(log + ".1", "w") as f:
                f.write(line("2026-12-23 11:59:59", "[sshd] Ban 192.0.2.1") + line("2026-12-23 12:00:00", "[sshd] Ban 192.0.2.2"))
            with open(log, "w") as f:
                f.write(line("2026-12-29 01:00:00", "[sshd] Ban 192.0.2.3") + line("2026-12-29 01:00:00", "[sshd] Restore Ban 192.0.2.3")
                        + line("2026-12-29 02:00:00", "[sshd] Unban 192.0.2.3") + line("2026-12-29 02:00:00", "[sshd] Found 192.0.2.3"))
            self.assertIn(" 2 fail2ban bans", run())

    def test_weekly_digest_names_each_marker(self):
        import subprocess
        import tempfile
        src = open(os.path.join(ROOT, "ansible", "roles", "notify", "files", "vps-log-digest"), encoding="utf-8").read()
        with tempfile.TemporaryDirectory() as d:
            etc, stubs = os.path.join(d, "etc"), os.path.join(d, "bin")
            os.makedirs(etc)
            os.makedirs(stubs)
            script = os.path.join(d, "digest")
            with open(script, "w", encoding="utf-8") as f:
                f.write(src.replace("/etc/vps-scaffold/", etc + "/"))
            for tool in ("journalctl", "ss", "docker", "vps-notify"):
                with open(os.path.join(stubs, tool), "w") as f:
                    f.write("#!/bin/sh\nexit 0\n")
                os.chmod(os.path.join(stubs, tool), 0o755)
            env = {"PATH": stubs + ":/usr/bin:/bin", "VPS_NOTIFY_CONF": "/dev/null",
                   "VPS_NOTIFY_STATE_DIR": os.path.join(d, "state")}

            def run():
                return subprocess.run(["bash", script], env=env, capture_output=True, text=True, timeout=60).stdout

            self.assertNotIn("drill-box exists", run())
            open(os.path.join(etc, "drill-box"), "w").close()
            open(os.path.join(etc, "backup-timers-off"), "w").close()
            out = run()
            self.assertIn(os.path.join(etc, "drill-box") + " exists", out)
            self.assertIn(os.path.join(etc, "backup-timers-off") + " exists", out)


if __name__ == "__main__":
    unittest.main()
