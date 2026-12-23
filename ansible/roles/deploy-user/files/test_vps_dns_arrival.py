#!/usr/bin/env python3
"""Checks for vps-dns-arrival, run by CI and by hand, with no root and no network.

    python3 ansible/roles/deploy-user/files/test_vps_dns_arrival.py

A throwaway tree stands in for the server, with stand-ins for the notifier,
the probes, the Compose launcher and curl. The DNS answers go through the real
check_cutover in scripts/server/dns-route53.py. The certificate limits are
shown in docker/tests/test-dns-arrival-acme.sh.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

HERE = Path(__file__).resolve()
MACHINE = HERE.parents[4]
SCRIPT = HERE.with_name("vps-dns-arrival")
IP = "8.8.4.4"
SITES = ("clinic.example.org", "auth.clinic.example.org")


class DnsArrival(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        for d in ("etc/vps-scaffold", "var/lib/vps-deploy", "opt/deploy/.generated/caddy", "opt/deploy/scaffold/scripts/server",
                  "usr/local/bin", "usr/local/sbin", "usr/local/lib/vps-scaffold", "bin"):
            (self.root / d).mkdir(parents=True)
        self.calls = self.root / "calls"
        self.calls.touch()
        self.answers = self.root / "answers.json"
        for path in ("usr/local/bin/vps-notify", "usr/local/sbin/vps-deploy-probes", "usr/local/lib/vps-scaffold/vps-compose-project", "bin/curl"):
            name = path.split("/")[-1]
            f = self.root / path
            f.write_text(f'#!/bin/sh\necho "{name} $*" >> "{self.calls}"\n[ ! -e "{self.root}/fail-{name}" ]\n')
            f.chmod(0o755)
        # The real check, with fixed answers in place of the two resolvers.
        (self.root / "opt/deploy/scaffold/scripts/server/dns-route53.py").write_text(
            f"import json, runpy\nreal = runpy.run_path({str(MACHINE / 'scripts/server/dns-route53.py')!r})\n"
            f"table = json.load(open({str(self.answers)!r}))\n"
            "real['check_cutover'].__globals__['resolve'] = lambda s, n, t, strict=False: table.get(f'{s} {n} {t}', [])\n"
            "Refused, check_cutover = real['Refused'], real['check_cutover']\n")
        (self.root / "opt/deploy/.env").write_text('export DOMAIN = "clinic.example.org"\n')
        (self.root / "opt/deploy/.generated/caddy/route-access.tsv").write_text(
            "# host\tkind\tvalue\n{$DOMAIN}\tpublic\t/\nhttps://auth.{$DOMAIN}, {$OTHER}\tpublic\t/\n")
        self.hold = self.root / "etc/vps-scaffold/dns-waiting"
        self.released = self.root / "var/lib/vps-deploy/dns-released"
        self.deployed = self.root / "var/lib/vps-deploy/last-deployed"
        self.dns()

    def dns(self, a=None, aaaa=None, only=("1.1.1.1", "8.8.8.8")):
        table = {}
        for s in only:
            for n in SITES:
                table[f"{s} {n} A"] = a or []
                table[f"{s} {n} AAAA"] = aaaa or []
        self.answers.write_text(json.dumps(table))

    def run_it(self, *args):
        self.calls.write_text("")
        p = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, check=False,
                           env={**os.environ, "VPS_DNS_ARRIVAL_ROOT": str(self.root), "VPS_HEAVY_LOCK_TOKEN": "t",
                                "PATH": f"{self.root}/bin:{os.environ['PATH']}"})
        return p.returncode, p.stdout + p.stderr, self.calls.read_text()

    def held_and_deployed(self):
        self.assertEqual(self.run_it("hold", IP)[0], 0)
        self.deployed.write_text("abc\n")

    def test_a_server_that_has_deployed_is_never_held(self):
        self.deployed.write_text("abc\n")
        self.assertEqual(self.run_it("hold", IP)[0], 0)
        self.assertFalse(self.hold.exists())
        self.assertEqual(self.run_it("check"), (0, "", ""))

    def test_nothing_changes_until_both_resolvers_give_only_this_server(self):
        self.held_and_deployed()
        for answers in ({}, {"a": [IP], "only": ("1.1.1.1",)}, {"a": [IP, "9.9.9.9"]}, {"a": ["9.9.9.9"]},
                        {"a": [IP], "aaaa": ["2001:4860:4860::8888"]}):
            self.dns(**answers)
            rc, out, calls = self.run_it("check")
            self.assertEqual((rc, calls), (0, ""), answers)
            self.assertIn("still waiting", out)
            self.assertTrue(self.hold.exists())

    def test_the_check_waits_for_the_first_deploy_and_leaves_a_rebuild_alone(self):
        self.run_it("hold", IP)
        self.dns(a=[IP])
        self.assertEqual(self.run_it("check"), (0, "", ""))
        self.deployed.write_text("abc\n")
        (self.root / "etc/vps-scaffold/restore-isolated").touch()
        self.assertEqual(self.run_it("check"), (0, "", ""))
        self.assertTrue(self.hold.exists())

    def test_an_arrival_starts_caddy_once_checks_the_sites_and_tells_the_person(self):
        self.held_and_deployed()
        self.dns(a=[IP])
        rc, _, calls = self.run_it("check")
        lines = calls.splitlines()
        self.assertEqual(rc, 0)
        self.assertEqual(lines[0], f"vps-compose-project {self.root}/opt/deploy docker compose up -d --no-deps caddy")
        self.assertEqual([ln.split()[0] for ln in lines[1:]], ["curl", "curl", "vps-deploy-probes", "vps-notify"])
        # The title alone reaches the ntfy.sh topic, so it carries the news.
        self.assertIn("vps-notify Your server is ready at https://clinic.example.org", lines[-1])
        self.assertFalse(self.hold.exists() or self.released.exists())
        self.assertEqual(self.run_it("check"), (0, "", ""))

    def test_an_ipv6_address_of_the_server_is_accepted(self):
        self.run_it("hold", IP, "2001:4860:4860::8844")
        self.deployed.write_text("abc\n")
        self.dns(a=[IP], aaaa=["2001:4860:4860::8844"])
        self.assertIn("vps-compose-project", self.run_it("check")[2])

    def test_caddy_that_does_not_start_puts_the_hold_back(self):
        self.held_and_deployed()
        self.dns(a=[IP])
        (self.root / "fail-vps-compose-project").touch()
        self.assertEqual(self.run_it("check")[0], 1)
        self.assertEqual(self.hold.read_text(), IP + "\n")
        self.assertFalse(self.released.exists())

    def test_a_missing_certificate_is_reported_once_and_caddy_is_left_alone(self):
        self.deployed.write_text("abc\n")
        (self.root / "fail-curl").touch()
        self.released.write_text(f"{int(time.time())} 0\n")
        self.assertNotIn("vps-notify", self.run_it("check")[2])
        self.released.write_text(f"{int(time.time()) - 4000} 0\n")
        calls = self.run_it("check")[2]
        self.assertIn("vps-notify DNS has arrived, but a site has no certificate yet", calls)
        self.assertNotIn("vps-compose-project", calls)
        self.assertNotIn("vps-notify", self.run_it("check")[2])
        (self.root / "fail-curl").unlink()
        self.assertIn("Your server is ready", self.run_it("check")[2])

    def test_failed_probes_do_not_say_that_the_server_is_ready(self):
        self.deployed.write_text("abc\n")
        self.released.write_text(f"{int(time.time())} 0\n")
        (self.root / "fail-vps-deploy-probes").touch()
        self.assertNotIn("vps-notify", self.run_it("check")[2])

    def test_a_bad_address_is_refused(self):
        for args in (("hold",), ("hold", "clinic"), ("hold", IP, "clinic"), ()):
            self.assertNotEqual(self.run_it(*args)[0], 0)
            self.assertFalse(self.hold.exists())


if __name__ == "__main__":
    unittest.main()
