#!/usr/bin/env python3
"""vps-monitor-record and the drop-ins that run it: each part's record from
fixtures, and that detailed publishing is one switch, off by default.

Run: python3 test_monitor_collector_record.py
"""

import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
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
    for name in ("OUT", "DEPLOY_STATE", "SCAN_DIR", "TRIVY_CACHE", "APPLIED"):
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

    def test_vulnerabilities_reads_the_newest_scan(self):
        self.manifest(web="1")
        self.put("scan_dir/2026-12-01/trivy-old.json", {"Results": [{"Vulnerabilities": [{"VulnerabilityID": "CVE-OLD"}]}]})
        self.put("scan_dir/2026-12-02/trivy-web.json", {
            "Metadata": {"ImageID": "id1", "RepoDigests": ["ghcr.io/x/web@sha256:" + "1" * 64]},
            "Results": [{"Vulnerabilities": [{"VulnerabilityID": "CVE-2026-1", "PkgName": "zlib", "InstalledVersion": "1.2",
                                              "FixedVersion": "1.3", "Severity": "CRITICAL", "Title": "A fault"}]}, {}]})
        self.put("scan_dir/2026-12-02/failed.txt", "redis:8\n")
        self.put("scan_dir/first-seen.json", {"CVE-2026-1|zlib|ghcr.io/x/web": "2026-11-30"})
        self.put("trivy_cache/db/metadata.json", {"UpdatedAt": "2026-12-02T01:02:03.123Z"})
        self.mod.vulnerabilities()
        d = self.get("vulnerabilities.json")
        self.assertEqual(d["database"], 1796173323)
        web, redis = d["images"]
        self.assertEqual((web["services"], web["scanned"], web["findings"][0]["first_seen"]), (["web"], True, "2026-11-30"))
        self.assertEqual((redis["ref"], redis["scanned"]), ("redis:8", False))

    def test_what_the_scan_could_not_say_is_unknown(self):
        self.put("scan_dir/2026-12-02/trivy-web.json", {"Metadata": {"ImageID": "id1", "RepoTags": ["web:1"]}})
        self.put("scan_dir/2026-12-02/trivy-cut.json", "{")
        self.mod.vulnerabilities()
        cut, web = self.get("vulnerabilities.json")["images"]
        self.assertEqual((cut["ref"], cut["scanned"]), ("", False))
        self.assertIsNone(web["services"])
        os.makedirs(os.path.join(self.root, "scan_dir/2026-12-02/failed.txt"))
        with self.assertRaises(OSError):  # the last record stays
            self.mod.vulnerabilities()

    def test_status_keeps_counts_and_no_address(self):
        answers = {
            "list-timers": json.dumps([{"next": 1796173323000000, "last": 0, "unit": "backup.timer", "activates": "backup.service"}]),
            "list-units": json.dumps([{"unit": "b.service", "active": "failed"}]),
            "status": "|- Currently banned:\t2\n|- Total banned:\t9\n`- Banned IP list:\t192.0.2.1 192.0.2.2\n",
        }
        self.mod.run = lambda argv, timeout=60: answers[argv[1]]
        self.mod.status()
        d = self.get("status.json")
        self.assertEqual((d["failed"], d["bans"]), (["b.service"], {"now": 2, "total": 9}))
        self.assertEqual(d["timers"], [{"timer": "backup.timer", "unit": "backup.service", "last": 0, "next": 1796173323}])
        self.assertNotIn("192.0.2.", json.dumps(d))
        answers["status"] = None
        self.mod.status()
        self.assertIsNone(self.get("status.json")["bans"])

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


class Switch(unittest.TestCase):
    def test_off_by_default_and_every_part_has_a_job(self):
        self.assertIs(lib.defaults()["monitor_collector_publish_details"], False)
        rows = lib.load_yaml(os.path.join(lib.ROLE, "tasks", "records.yml"))
        jobs = rows[0]["ansible.builtin.set_fact"]["monitor_collector_record_jobs"]
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual({j["part"] for j in jobs}, set(load(d).PARTS))
        # Each task but the first waits for the switch, one way or the other.
        for t in rows[1:]:
            self.assertIn("monitor_collector_publish_details", str(t["when"]))

    def test_each_job_exists_in_machine(self):
        rows = lib.load_yaml(os.path.join(lib.ROLE, "tasks", "records.yml"))
        names = {f for _, _, files in os.walk(os.path.join(lib.ROOT, "ansible", "roles")) for f in files}
        for j in rows[0]["ansible.builtin.set_fact"]["monitor_collector_record_jobs"]:
            if j["unit"] != "apt-daily-upgrade.service":  # Ubuntu's own
                self.assertTrue({j["unit"], j["unit"] + ".j2"} & names, j["unit"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
