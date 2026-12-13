#!/usr/bin/env python3
"""Tests for vps-ownership-watch, with stand-ins for the scaffold's two checks
and for vps-notify. Run from the repository root:

    python3 ansible/roles/notify/files/test_vps_ownership_watch.py

The last test runs the real scripts/domain-expiry-watch.py and
scripts/server/check-ownership.py against a throwaway release tree, with the
RDAP lookup left unreachable by a loopback proxy setting, to show that the
watch and the two checks agree on their command lines and output.
"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[3]
WATCH = HERE / "vps-ownership-watch"

FAKE_DOMAIN = r'''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
alerts = a[a.index("--alerts-file") + 1]
state = a[a.index("--state") + 1]
cfg = json.load(open(os.environ["FAKE_CHECKS"]))
open(alerts, "w").write("".join(x + "\n" for x in cfg.get("domain_alerts", [])))
open(state, "w").write("{}")
sys.exit(cfg.get("domain_rc", 1 if cfg.get("domain_alerts") else 0))
'''
FAKE_OWNERSHIP = r'''#!/usr/bin/env python3
import json, os, sys
cfg = json.load(open(os.environ["FAKE_CHECKS"]))
if cfg.get("ownership_garbage"):
    print("not json"); sys.exit(2)
print(json.dumps({"findings": cfg.get("findings", []), "errors": cfg.get("errors", [])}))
'''
FAKE_NOTIFY = r'''#!/usr/bin/env python3
import json, os, sys
open(os.environ["FAKE_NOTIFY_LOG"], "a").write(json.dumps(sys.argv[1:]) + "\n")
'''


class Box:
    def __init__(self, tmp, vault=True):
        self.d = pathlib.Path(tmp)
        self.tree = self.d / "tree"
        (self.tree / "scaffold" / "scripts" / "server").mkdir(parents=True)
        (self.tree / "scaffold/scripts/domain-expiry-watch.py").write_text(FAKE_DOMAIN)
        (self.tree / "scaffold/scripts/server/check-ownership.py").write_text(FAKE_OWNERSHIP)
        if vault:
            (self.tree / "vault.yaml").write_text("domains: [example.org]\n")
        (self.d / "vps-notify").write_text(FAKE_NOTIFY)
        (self.d / "vps-notify").chmod(0o755)
        self.checks = self.d / "checks.json"
        self.notes = self.d / "notes.log"
        self.state = self.d / "state"
        self.set()

    def set(self, **cfg):
        self.checks.write_text(json.dumps(cfg))

    def run(self, *args, **env):
        e = dict(os.environ, VPS_OWNERSHIP_TREE=str(self.tree), VPS_OWNERSHIP_STATE_DIR=str(self.state),
                 VPS_OWNERSHIP_NOTIFY=str(self.d / "vps-notify"), FAKE_CHECKS=str(self.checks),
                 FAKE_NOTIFY_LOG=str(self.notes))
        e.update(env)
        return subprocess.run([sys.executable, str(WATCH), *args], env=e, capture_output=True, text=True)

    def sent(self):
        return [json.loads(l) for l in self.notes.read_text().splitlines()] if self.notes.exists() else []

    def status(self):
        return json.loads((self.state / "status.json").read_text())


class Watch(unittest.TestCase):
    def test_no_vault_file_means_nothing_to_watch_and_no_alert(self):
        with tempfile.TemporaryDirectory() as tmp:
            b = Box(tmp, vault=False)
            p = b.run()
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(b.sent(), [])
            self.assertFalse(b.status()["vault"])

    def test_a_quiet_register_sends_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            b = Box(tmp)
            self.assertEqual(b.run().returncode, 0)
            self.assertEqual(b.sent(), [])
            self.assertTrue(b.status()["vault"])

    def test_a_domain_alert_is_sent_every_week_while_it_stands(self):
        with tempfile.TemporaryDirectory() as tmp:
            b = Box(tmp)
            b.set(domain_alerts=["example.org: expires on 2027-01-01, in 20 days, according to its registry."])
            b.run()
            b.run()
            sent = b.sent()
            self.assertEqual(len(sent), 2)
            self.assertEqual(sent[0][0], "A renewal or a domain needs attention")
            self.assertIn("example.org: expires on 2027-01-01", sent[0][1])
            self.assertEqual(sent[0][2:], ["high", "warning"])

    def test_a_dated_finding_is_repeated_and_other_findings_only_when_new(self):
        with tempfile.TemporaryDirectory() as tmp:
            b = Box(tmp)
            b.set(findings=[
                {"item": "VPS provider", "code": "renewal-due", "message": "VPS provider renews on 2027-01-02, in 25 days."},
                {"item": "vault", "code": "single-holder", "message": "The vault is shared with one person."}])
            b.run()
            first = b.sent()
            self.assertEqual(len(first), 1)
            self.assertIn("VPS provider renews", first[0][1])
            self.assertIn("shared with one person", first[0][1])
            b.run()
            second = b.sent()[1]
            self.assertIn("VPS provider renews", second[1])
            self.assertNotIn("shared with one person", second[1], "an unchanged finding is not repeated within 28 days")
            # A new finding is sent at once.
            b.set(findings=[{"item": "x", "code": "single-holder", "message": "The vault is shared with one person."},
                            {"item": "app", "code": "no-vault-item", "message": "An account names no vault item."}])
            b.run()
            third = b.sent()[2]
            self.assertIn("account names no vault item", third[1])
            self.assertEqual(third[2], "default", "no dated item, so no high priority")

    def test_every_finding_is_repeated_after_28_days(self):
        with tempfile.TemporaryDirectory() as tmp:
            b = Box(tmp)
            b.set(findings=[{"item": "vault", "code": "single-holder", "message": "The vault is shared with one person."}])
            b.run()
            st = b.status()
            st["last_full"] -= 29 * 86400
            (b.state / "status.json").write_text(json.dumps(st))
            b.run()
            self.assertEqual(len(b.sent()), 2)

    def test_a_fault_in_a_file_and_a_check_that_cannot_run_are_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            b = Box(tmp)
            b.set(errors=["vault.yaml: items.dns names a value, not a vault item"], domain_rc=2)
            b.run()
            body = b.sent()[0][1]
            self.assertIn("items.dns names a value", body)
            self.assertIn("domain expiry check could not run", body)
            b.set(ownership_garbage=True)
            self.assertEqual(b.run().returncode, 0, "a check that cannot run is a finding, not a failed unit")
            self.assertIn("ownership check could not run", b.sent()[1][1])

    def test_dry_run_sends_and_records_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            b = Box(tmp)
            b.set(domain_alerts=["example.org: expires soon."])
            p = b.run("--dry-run")
            self.assertEqual(p.returncode, 0)
            self.assertIn("example.org: expires soon.", p.stdout)
            self.assertEqual(b.sent(), [])
            self.assertFalse((b.state / "status.json").exists())

    def test_with_the_scaffolds_real_checks(self):
        # The real scripts, on a throwaway release: a domain with a renews: date
        # that is close, and a register with only a vault file.
        with tempfile.TemporaryDirectory() as tmp:
            d = pathlib.Path(tmp)
            tree = d / "tree"
            (tree / "scaffold" / "scripts" / "server").mkdir(parents=True)
            for rel in ("scripts/domain-expiry-watch.py", "scripts/server/check-ownership.py"):
                (tree / "scaffold" / rel).write_text((ROOT / rel).read_text())
            soon = (__import__("datetime").date.today() + __import__("datetime").timedelta(days=10)).isoformat()
            (tree / "vault.yaml").write_text(
                f"version: 1\norganisation: Example\ndomains:\n  - name: example.org.au\n    renews: {soon}\n")
            (d / "vps-notify").write_text(FAKE_NOTIFY)
            (d / "vps-notify").chmod(0o755)
            env = dict(os.environ, VPS_OWNERSHIP_TREE=str(tree), VPS_OWNERSHIP_STATE_DIR=str(d / "state"),
                       VPS_OWNERSHIP_NOTIFY=str(d / "vps-notify"), FAKE_NOTIFY_LOG=str(d / "notes.log"),
                       https_proxy="http://127.0.0.1:9", HTTPS_PROXY="http://127.0.0.1:9")
            p = subprocess.run([sys.executable, str(WATCH)], env=env, capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            sent = [json.loads(l) for l in (d / "notes.log").read_text().splitlines()]
            self.assertEqual(len(sent), 1, p.stdout)
            self.assertEqual(sent[0][0], "A renewal or a domain needs attention")
            self.assertIn("example.org.au", sent[0][1])


class Configuration(unittest.TestCase):
    def test_the_watch_is_installed_enabled_expected_and_recorded(self):
        tasks = (HERE.parent / "tasks" / "main.yml").read_text()
        for needle in ("- vps-ownership-watch\n", "vps-ownership-watch.service\n", "vps-ownership-watch.timer\n"):
            self.assertIn(needle, tasks)
        self.assertIn("vps-ownership-watch.timer", (ROOT / "ansible" / "host-expectations.tsv").read_text())
        defaults = (HERE.parent / "defaults" / "main.yml").read_text()
        self.assertEqual(defaults.count("vps-ownership-watch.service"), 3)  # recorded, freshness, on failure
        for unit in ("vps-ownership-watch.service.j2", "vps-ownership-watch.timer.j2"):
            self.assertTrue((HERE.parent / "templates" / unit).is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)
