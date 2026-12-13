#!/usr/bin/env python3
"""The collector binary: pinned, checksum-verified, from one place only.

- every version in monitor_collector_checksums pins amd64 and arm64, and the
  installed version is one of them;
- the role downloads with one get_url task, from the GitHub release of
  backbar-dev/monitor-collector, with the pinned checksum and TLS checks on;
- a missing pin or an unknown architecture fails the play before any
  download (dynamic: tasks/validate.yml on localhost);
- nothing else in the role fetches from the network, and the play never runs
  a binary it has not verified;
- the binary lands at /usr/local/sbin/monitor-collector, root:root 0755.

Set MONITOR_COLLECTOR_VERIFY_ONLINE=1 to also download each pinned asset of
the current version and compare its SHA-256 (as CI's secrets checks do for
sops and age).

Run: python3 test_monitor_collector_binary.py
"""

import hashlib
import os
import re
import sys
import unittest
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import monitor_collector_testlib as lib  # noqa: E402

SHA = re.compile(r"^sha256:[0-9a-f]{64}$")
VERSION = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?$")
# The only URL shape allowed; {{ ... }} stands for the version and the arch.
URL = re.compile(
    r"^https://github\.com/backbar-dev/monitor-collector/releases/download/"
    r"v\{\{\s*monitor_collector_version\s*\}\}/monitor-collector-linux-\{\{\s*[a-z_]+\s*\}\}$")


def get_urls():
    return [r for r in lib.flatten() if r["module"] == "get_url"]


class Pins(unittest.TestCase):
    def test_every_version_pins_both_architectures(self):
        d = lib.defaults()
        v = d.get("monitor_collector_version")
        self.assertIsInstance(v, str, "quote the version so YAML keeps it a string")
        self.assertRegex(v, VERSION)
        sums = d.get("monitor_collector_checksums")
        self.assertIsInstance(sums, dict)
        self.assertIn(v, sums, "the installed version has no pins")
        for ver, archs in sums.items():
            self.assertIsInstance(ver, str, f"version key {ver!r} must be a quoted string")
            self.assertRegex(ver, VERSION)
            self.assertEqual(set(archs), {"amd64", "arm64"}, f"{ver}: pin exactly amd64 and arm64")
            for arch, s in archs.items():
                self.assertRegex(s, SHA, f"{ver}/{arch}")
            self.assertNotEqual(archs["amd64"], archs["arm64"], f"{ver}: the two pins are the same digest")

    def test_no_placeholder_digest(self):
        for ver, archs in lib.defaults()["monitor_collector_checksums"].items():
            for arch, s in archs.items():
                hexpart = s.split(":", 1)[1]
                self.assertGreater(len(set(hexpart)), 4, f"{ver}/{arch} looks like a placeholder")
                self.assertNotEqual(hexpart, hashlib.sha256(b"").hexdigest(), f"{ver}/{arch} is the empty file")


class Download(unittest.TestCase):
    def test_one_download_from_the_release_only(self):
        rows = get_urls()
        self.assertEqual(len(rows), 1, "exactly one get_url task, for the collector")
        a = rows[0]["args"]
        url = re.sub(r"\s+", " ", str(a.get("url", "")).strip())
        self.assertRegex(url, URL)

    def test_checksum_is_the_pin_and_cannot_fall_back(self):
        a = get_urls()[0]["args"]
        ck = str(a.get("checksum", ""))
        self.assertIn("monitor_collector_checksums", ck)
        self.assertIn("monitor_collector_version", ck)
        # get_url skips verification when checksum renders empty, so a
        # default('') or default(omit) would turn a missing pin into an
        # unverified download.
        self.assertNotRegex(ck, r"\bdefault\b|\bd\(|omit|\bor\b")

    def test_tls_and_headers(self):
        a = get_urls()[0]["args"]
        self.assertNotIn(a.get("validate_certs"), (False, "false", "no"))
        for k in ("headers", "url_username", "url_password", "force_basic_auth", "use_proxy",
                  "client_cert", "client_key", "unredirected_headers"):
            self.assertNotIn(k, a, f"get_url must not set {k}")

    def test_destination_and_mode(self):
        a = get_urls()[0]["args"]
        self.assertEqual(a.get("dest"), lib.BINARY)
        self.assertEqual(a.get("owner"), "root")
        self.assertEqual(a.get("group"), "root")
        self.assertEqual(lib.mode_value(a.get("mode")), 0o755)

    def test_download_is_not_forced_through_check_mode(self):
        r = get_urls()[0]
        self.assertNotIn(r["task"].get("check_mode"), (False, "false", "no"),
                         "a --check run must download nothing")

    def test_download_waits_for_validation(self):
        rows = lib.flatten()
        names = [r["module"] for r in rows]
        first_get = names.index("get_url")
        checks = [i for i, r in enumerate(rows) if r["module"] in ("assert", "fail")
                  and "monitor_collector_checksums" in str(r["args"])]
        self.assertTrue(checks, "no task checks that the version and architecture are pinned")
        self.assertLess(min(checks), first_get, "check the pin before the download")

    def test_nothing_else_fetches(self):
        for r in lib.flatten():
            if r["module"] in ("uri", "unarchive", "git", "pip", "apt_repository", "deb822_repository"):
                self.fail(f"{r['task'].get('name')} uses {r['module']}")
            if r["module"] in ("command", "shell", "raw", "script"):
                cmd = str(r["args"])
                self.assertNotRegex(cmd, r"\b(curl|wget|git|go install|pip)\b", r["task"].get("name"))

    def test_the_play_never_runs_the_installed_binary(self):
        # Asking an unverified binary its version runs it as root. Let
        # get_url's checksum decide whether to download (it skips the
        # download when the file already matches the pin).
        for r in lib.flatten():
            if r["module"] in ("command", "shell", "raw"):
                self.assertNotIn("monitor-collector", str(r["args"]),
                                 f"{r['task'].get('name')} runs the collector during the play")


# include_role loads the role's defaults at their own (lowest) precedence, so
# the inventory below overrides them as a real inventory would.
PLAY = """
- hosts: all
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: monitor-collector
        tasks_from: validate.yml
"""

GOOD_APPS = [{"name": "website", "title": "Website", "services": ["caddy"], "hosts": ["example.org"]}]


class PinRefusals(unittest.TestCase):
    """tasks/validate.yml (assertions only) on localhost, one host per case."""

    @classmethod
    def setUpClass(cls):
        if not os.path.isfile(os.path.join(lib.ROLE, "tasks", "validate.yml")):
            raise AssertionError("the role keeps its inventory checks in tasks/validate.yml, "
                                 "imported first by tasks/main.yml (the tests run it alone)")
        base = dict(monitor_collector_enabled=True, monitor_collector_apps=GOOD_APPS)
        cases = {
            "good-x86": dict(base, ansible_architecture="x86_64"),
            "good-arm": dict(base, ansible_architecture="aarch64"),
            "bad-arch": dict(base, ansible_architecture="armv7l"),
            "bad-version": dict(base, ansible_architecture="x86_64", monitor_collector_version="9.9.9"),
            "bad-missing-arm": dict(base, ansible_architecture="aarch64", monitor_collector_checksums={
                lib.defaults()["monitor_collector_version"]: {"amd64": "sha256:" + "ab" * 32}}),
            "bad-empty-pin": dict(base, ansible_architecture="x86_64", monitor_collector_checksums={
                lib.defaults()["monitor_collector_version"]: {"amd64": "", "arm64": ""}}),
        }
        hosts = {k: lib.local_host(**v) for k, v in cases.items()}
        cls.rc, cls.rows, cls.log, _ = lib.run_playbook(PLAY, {"all": {"hosts": hosts}})

    def failed(self, host):
        return any(r["host"] == host and r["status"] == "failed" for r in self.rows)

    def test_good_architectures_pass(self):
        for h in ("good-x86", "good-arm"):
            self.assertFalse(self.failed(h), f"{h}:\n{self.log[-3000:]}")

    def test_unknown_architecture_is_refused(self):
        self.assertTrue(self.failed("bad-arch"))

    def test_missing_pin_is_refused(self):
        for h in ("bad-version", "bad-missing-arm", "bad-empty-pin"):
            self.assertTrue(self.failed(h), h)


@unittest.skipUnless(os.environ.get("MONITOR_COLLECTOR_VERIFY_ONLINE") == "1", "set MONITOR_COLLECTOR_VERIFY_ONLINE=1")
class Online(unittest.TestCase):
    def test_pins_match_the_release(self):
        d = lib.defaults()
        v = d["monitor_collector_version"]
        for arch, pin in d["monitor_collector_checksums"][v].items():
            url = f"https://github.com/backbar-dev/monitor-collector/releases/download/v{v}/monitor-collector-linux-{arch}"
            h = hashlib.sha256()
            with urllib.request.urlopen(url, timeout=120) as r:
                for chunk in iter(lambda: r.read(1 << 16), b""):
                    h.update(chunk)
            self.assertEqual("sha256:" + h.hexdigest(), pin, f"{arch}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
