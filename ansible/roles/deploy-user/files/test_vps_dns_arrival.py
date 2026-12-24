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
        for d in ("etc/vps-scaffold", "var/lib/vps-deploy", "opt/deploy/.generated/caddy", "usr/local/bin", "usr/local/sbin", "usr/local/lib/vps-scaffold", "bin"):
            (self.root / d).mkdir(parents=True)
        self.calls = self.root / "calls"
        self.calls.touch()
        self.answers = self.root / "answers.json"
        for path in ("usr/local/bin/vps-notify", "usr/local/sbin/vps-deploy-probes", "usr/local/lib/vps-scaffold/vps-compose-project", "bin/curl"):
            name = path.split("/")[-1]
            f = self.root / path
            f.write_text(f'#!/bin/sh\necho "{name} $*" >> "{self.calls}"\n'
                         f'[ ! -e "{self.root}/fail-{name}" ] || exit $(cat "{self.root}/fail-{name}" | grep . || echo 1)\n'
                         f'[ "${{VPS_DEPLOY_PROBES_NOTIFY-told}}" ] || echo quiet >> "{self.calls}"\n')
            f.chmod(0o755)
        # The real check, with fixed answers in place of the two resolvers.
        (self.root / "usr/local/lib/vps-scaffold/dns-route53.py").write_text(
            f"import json, runpy\nreal = runpy.run_path({str(MACHINE / 'scripts/server/dns-route53.py')!r})\n"
            f"table = json.load(open({str(self.answers)!r}))\n"
            "real['check_cutover'].__globals__['resolve'] = lambda s, n, t, strict=False: table.get(f'{s} {n} {t}', [])\n"
            "Refused, check_cutover = real['Refused'], real['check_cutover']\n")
        (self.root / "opt/deploy/.env").write_text('export DOMAIN = "clinic.example.org"\n')
        (self.root / "opt/deploy/.generated/caddy/route-access.tsv").write_text(
            "# host\tkind\tvalue\n{$DOMAIN}\tpublic\t/\nhttps://auth.{$DOMAIN}, {$OTHER}\tpublic\t/\n")
        self.hold = self.root / "etc/vps-scaffold/dns-waiting"
        self.released = self.root / "var/lib/vps-deploy/dns-released"
        self.waited = self.root / "var/lib/vps-deploy/dns-waited"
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

    def ago(self, seconds, told=0):
        self.waited.write_text(json.dumps({"since": int(time.time()) - seconds, "told": told}))

    def caddy_started(self):
        self.deployed.write_text("abc\n")
        self.released.write_text(json.dumps({"since": int(time.time()), "caddy": 1}))

    def test_a_long_wait_alerts_after_a_day_and_then_weekly(self):
        self.held_and_deployed()
        for since, told, alerts in ((3600, 0, 0), (90000, 0, 1), (90000, 3600, 0), (9 * 86400, 8 * 86400, 1)):
            self.ago(since, int(time.time()) - told if told else 0)
            self.assertEqual(self.run_it("check")[2].count("vps-notify Your new server still waits"), alerts, (since, told))
            self.assertNotIn("vps-notify", self.run_it("check")[2])

    def test_a_check_that_cannot_run_says_so_in_an_alert(self):
        def spoil_hold():
            self.hold.write_text("")

        def spoil_module():
            (self.root / "usr/local/lib/vps-scaffold/dns-route53.py").unlink()

        def spoil_table():
            (self.root / "opt/deploy/.generated/caddy/route-access.tsv").unlink()
        for spoil in (spoil_hold, spoil_module, spoil_table):
            self.setUp()
            self.held_and_deployed()
            spoil()
            rc, out, calls = self.run_it("check")
            self.assertEqual((rc, calls), (1, ""), spoil)
            self.assertNotIn("Traceback", out)
            self.assertEqual(self.run_it("status")[1], "failing\n")
            self.assertEqual(self.run_it("check")[2], "")
            self.failing_for(3700)
            self.assertIn("vps-notify Your new server cannot finish by itself", self.run_it("check")[2])
            self.assertEqual(self.run_it("check")[2], "")

    def failing_for(self, seconds):
        w = json.loads(self.waited.read_text())
        self.waited.write_text(json.dumps(w | {"failing": int(time.time()) - seconds}))

    def test_a_failure_is_counted_from_its_own_start(self):
        self.held_and_deployed()
        # A long wait for DNS, and its reminder, are no part of the failure.
        self.ago(3 * 86400, int(time.time()) - 86400)
        self.dns(a=[IP])
        fail = self.root / "fail-vps-compose-project"
        fail.touch()
        self.assertNotIn("vps-notify", self.run_it("check")[2])
        self.failing_for(3700)
        self.assertIn("vps-notify Your new server cannot finish by itself", self.run_it("check")[2])
        # One good check ends it, while the wait for DNS goes on.
        self.dns()
        self.assertEqual(self.run_it("check")[2], "")
        self.assertEqual(self.run_it("status")[1], "waiting\n")
        self.dns(a=[IP])
        self.assertNotIn("vps-notify", self.run_it("check")[2])
        fail.unlink()
        self.assertIn("Your server is ready", self.run_it("check")[2])
        self.assertEqual(self.run_it("status")[1], "done\n")

    def test_a_name_served_elsewhere_is_not_waited_for(self):
        for skipped in ("{$DOMAIN}", "clinic.example.org"):
            self.setUp()
            (self.root / "opt/deploy/deploy-probes.skip").write_text(f"# note\n{skipped} the main website is elsewhere\n")
            self.held_and_deployed()
            table = {f"{s} {SITES[1]} A": [IP] for s in ("1.1.1.1", "8.8.8.8")}
            table |= {f"{s} {SITES[0]} A": ["9.9.9.9"] for s in ("1.1.1.1", "8.8.8.8")}
            self.answers.write_text(json.dumps(table))
            rc, _, calls = self.run_it("check")
            self.assertEqual(rc, 0)
            self.assertIn("vps-compose-project", calls)
            self.assertNotIn(f"https://{SITES[0]}/", calls)
            self.assertFalse(self.hold.exists() or self.released.exists())

    def test_status_and_a_second_hold(self):
        self.assertEqual(self.run_it("status")[1], "done\n")
        self.waited.parent.rmdir()  # a server that has never deployed has no such folder
        self.assertEqual(self.run_it("hold", IP)[0], 0)
        self.assertEqual(self.waited.parent.stat().st_mode & 0o777, 0o700)
        self.ago(90000)
        self.assertEqual(self.run_it("hold", IP, "2001:db8::10")[0], 0)
        self.assertLess(json.loads(self.waited.read_text())["since"], time.time() - 80000)  # the day's wait goes on
        self.assertEqual(self.hold.read_text(), f"{IP} 2001:db8::10\n")
        self.assertEqual(self.run_it("status")[1], "waiting\n")
        self.hold.unlink()
        self.caddy_started()
        self.assertEqual(self.run_it("status")[1], "certificates\n")

    def test_a_server_whose_every_site_is_elsewhere_waits_for_nothing(self):
        (self.root / "opt/deploy/deploy-probes.skip").write_text("".join(f"{s} elsewhere\n" for s in SITES))
        self.held_and_deployed()
        self.assertEqual(self.run_it("check")[0], 0)
        self.assertEqual(self.run_it("status")[1], "done\n")

    def test_a_stop_before_caddy_starts_is_taken_up_by_the_next_check(self):
        self.held_and_deployed()
        self.dns(a=[IP])
        launcher = self.root / "usr/local/lib/vps-scaffold/vps-compose-project"
        whole = launcher.read_text()
        launcher.write_text("#!/bin/sh\nkill -9 $PPID\n")
        self.assertNotEqual(self.run_it("check")[0], 0)
        self.assertFalse(self.hold.exists())
        launcher.write_text(whole)
        calls = self.run_it("check")[2]
        self.assertIn("vps-compose-project", calls)
        self.assertIn("Your server is ready", calls)

    def test_an_empty_or_damaged_record_is_repaired(self):
        for text in ("", "1766000000 0\n", "[]", "{"):
            self.setUp()
            self.deployed.write_text("abc\n")
            self.released.write_text(text)
            self.waited.write_text(text)
            rc, out, calls = self.run_it("check")
            self.assertEqual(rc, 0, out)
            self.assertIn("vps-compose-project", calls)
            self.assertIn("Your server is ready", calls)

    def test_a_missing_certificate_is_reported_once_and_caddy_is_left_alone(self):
        self.caddy_started()
        (self.root / "fail-curl").write_text("35")
        self.ago(60)
        self.assertNotIn("vps-notify", self.run_it("check")[2])
        self.ago(4000)
        calls = self.run_it("check")[2]
        self.assertIn("vps-notify DNS resolves, but a hostname has no TLS certificate yet", calls)
        self.assertNotIn("vps-compose-project", calls)
        self.assertNotIn("vps-notify", self.run_it("check")[2])
        (self.root / "fail-curl").unlink()
        self.assertIn("Your server is ready", self.run_it("check")[2])

    def test_only_an_answer_that_curl_trusts_makes_the_server_ready(self):
        """The probes pass here, but they do not check the certificate."""
        for rc in ("28", "56", "77", "7"):
            self.setUp()
            self.caddy_started()
            (self.root / "fail-curl").write_text(rc)
            self.ago(60)
            calls = self.run_it("check")[2]
            self.assertIn("vps-deploy-probes", calls)
            self.assertNotIn("vps-notify", calls)
            self.assertTrue(self.released.exists())
            self.ago(4000)
            calls = self.run_it("check")[2]
            self.assertIn("vps-notify DNS resolves, but a site does not answer over HTTPS yet", calls)
            self.assertIn(f"curl exit {rc}", calls)
            self.assertNotIn("vps-notify", self.run_it("check")[2])
            (self.root / "fail-curl").unlink()
            self.assertIn("Your server is ready", self.run_it("check")[2])

    def test_failed_probes_do_not_say_that_the_server_is_ready(self):
        """The probes' own alert names the site, when the fault begins and
        then once a week. The record stays until every site answers."""
        self.caddy_started()
        probes = self.root / "usr/local/sbin/vps-deploy-probes"
        good = probes.read_text()
        probes.write_text(f'#!/bin/sh\necho "probes ${{VPS_DEPLOY_PROBES_NOTIFY-told}}" >> "{self.calls}"\nexit 1\n')
        for silent in (False, True, True):
            (self.root / "fail-curl").write_text("7")  # no answer is not a certificate problem
            calls = self.run_it("check")[2]
            self.assertEqual("probes told" in calls, not silent)
            self.assertNotIn("vps-notify", calls)
            self.assertEqual(self.run_it("status")[1], "fault\n")
        self.ago(9 * 86400, int(time.time()) - 8 * 86400)
        self.assertIn("probes told", self.run_it("check")[2])
        self.assertNotIn("probes told", self.run_it("check")[2])
        (self.root / "fail-curl").unlink()
        probes.write_text(good)
        self.assertIn("Your server is ready", self.run_it("check")[2])
        self.assertEqual(self.run_it("status")[1], "done\n")

    def test_a_stop_at_the_ready_alert_sends_it_again(self):
        self.caddy_started()
        notifier = self.root / "usr/local/bin/vps-notify"
        whole = notifier.read_text()
        notifier.write_text("#!/bin/sh\nkill -9 $PPID\n")
        self.assertNotEqual(self.run_it("check")[0], 0)
        notifier.write_text(whole)
        self.assertIn("Your server is ready", self.run_it("check")[2])
        self.assertEqual(self.run_it("check"), (0, "", ""))

    def test_a_bad_address_is_refused(self):
        for args in (("hold",), ("hold", "clinic"), ("hold", IP, "clinic"), ()):
            self.assertNotEqual(self.run_it(*args)[0], 0)
            self.assertFalse(self.hold.exists())


if __name__ == "__main__":
    unittest.main()
