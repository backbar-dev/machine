#!/usr/bin/env python3
"""Exercise the remote rebuild steps in a disposable tree, without SSH or DNS."""
import os
from pathlib import Path
import runpy
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

SERVER = Path(__file__).resolve().parents[1] / "server"
CHAIN = "VPS-SCAFFOLD-DOCKER-USER"
RULES = f"""-N DOCKER-USER
-A FORWARD -j DOCKER-USER
-A DOCKER-USER -j {CHAIN}
-A {CHAIN} -m conntrack --ctstate RELATED,ESTABLISHED -j RETURN
-A {CHAIN} -i docker0 -o docker0 -j RETURN
-A {CHAIN} -i br+ -o br+ -j RETURN
-A {CHAIN} -i docker0 -j DROP
-A {CHAIN} -i br+ -j DROP
-A {CHAIN} -p tcp -m conntrack --ctorigdstport 443 -j RETURN
-A {CHAIN} -j DROP
"""


class Rebuild(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.root = Path(box.name)
        self.cfg = self.root / "etc/vps-scaffold"
        self.state = self.root / "var/lib/vps-deploy"
        self.marker = self.cfg / "restore-isolated"
        self.cfg.mkdir(parents=True)
        self.state.mkdir(parents=True)
        self.release()
        (self.cfg / "backup-timers-off").touch()
        (self.cfg / "host-apply.env").write_text("HOST_APPLY_ENABLED=false\n")
        self.tool("usr/local/sbin/vps-scaffold-docker-firewall", "# Container egress is BLOCKED")
        self.tool("systemctl", 'if [ "$1" = is-active ]; then exit 0; fi; echo "ActiveState=inactive"; echo "UnitFileState=disabled"')
        self.tool("iptables", 'test "$1" = -S && cat rules')
        self.tool("ip6tables", "echo '-P FORWARD ACCEPT'")
        (self.root / "rules").write_text(RULES)
        self.tool("vps-deploy", "echo deploy >> calls; touch var/lib/vps-deploy/last-deployed")
        self.tool("opt/backup/restore.sh", 'test "$RESTORE_NO_CONFIRM" = true && echo restore >> calls')
        self.script = (SERVER / "lib/rebuild.sh").read_text()
        for prefix in ("/etc/", "/var/", "/usr/", "/opt/", "/proc/"):
            self.script = self.script.replace(prefix, "./" + prefix[1:])

    def tool(self, name, body):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o700)

    def release(self, branch="main", external="0"):
        (self.cfg / "release.env").write_text(f"BRANCH={branch}\nDEPLOY_VERIFY_EXTERNAL={external}\n")

    def step(self, action, *, branch="main", force=0, refuse=False):
        proc = subprocess.run(["bash", "-s", "--", action, branch, str(force)], text=True,
                              cwd=self.root, input=self.script, capture_output=True,
                              env={"PATH": f"{self.root}:{os.environ['PATH']}"})
        self.assertEqual(proc.returncode == 0, not refuse, (action, proc.stdout, proc.stderr))
        return proc.stdout.strip()

    def restore(self):
        self.assertEqual(self.step("prepare"), "new")
        self.step("deploy")
        self.step("restore")
        self.assertEqual(self.step("status"), "restored")

    def test_real_once_through_cutover(self):
        self.restore()
        self.assertTrue(self.marker.exists())
        self.step("restore", refuse=True)
        self.step("cutover")
        self.assertEqual(self.step("status"), "activating")
        self.step("restore", force=1, refuse=True)
        self.tool("vps-deploy", "exit 1")
        self.step("finish", refuse=True)
        self.assertEqual(self.step("status"), "activating")
        self.tool("vps-deploy", "echo deploy >> calls")
        self.step("finish")
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.step("status"), "live")
        self.step("status", force=1, refuse=True)
        self.step("finish", refuse=True)
        self.assertEqual((self.root / "calls").read_text().split(), ["deploy", "restore", "deploy"])

    def test_force_keeps_the_record_through_failure(self):
        self.restore()
        self.assertEqual(self.step("prepare", force=1), "deployed")
        self.tool("vps-deploy", "exit 1")
        self.step("deploy", force=1, refuse=True)
        self.assertEqual(self.step("status"), "restored")
        self.tool("opt/backup/restore.sh", "exit 1")
        self.step("restore", force=1, refuse=True)
        self.assertEqual(self.step("status"), "replacing")
        self.step("cutover", refuse=True)
        self.step("restore", refuse=True)
        self.tool("opt/backup/restore.sh", "exit 0")
        self.step("restore", force=1)
        self.assertEqual(self.step("status"), "restored")

    def test_drill_never_activates(self):
        branch = "drill/recovery"
        self.release(branch)
        (self.cfg / "drill-box").touch()
        for action in ("prepare", "deploy", "restore"):
            self.step(action, branch=branch)
        self.step("cutover", branch=branch, refuse=True)
        self.step("status", refuse=True)
        self.assertTrue(self.marker.exists())

    def test_resumed_host_must_match(self):
        self.restore()
        self.release("drill/other")
        self.step("status", refuse=True)
        self.release()
        with (self.cfg / "release.env").open("a") as out:
            out.write("BRANCH=drill/other\n")
        self.step("status", refuse=True)
        self.release(external="1")
        self.step("cutover", refuse=True)
        self.release()
        (self.cfg / "drill-box").touch()
        self.step("status", refuse=True)
        (self.cfg / "drill-box").unlink()
        self.marker.unlink()
        self.step("status", refuse=True)
        self.step("prepare", force=1, refuse=True)

    def test_live_rules_and_jobs(self):
        self.restore()
        for bad in (RULES.replace("-A FORWARD", "-A FORWARD -j ACCEPT\n-A FORWARD"),
                    RULES.replace("-A DOCKER-USER", "-A DOCKER-USER -j RETURN\n-A DOCKER-USER"),
                    RULES.replace(f"-A {CHAIN} -i br+ -j DROP\n", ""),
                    RULES.replace("-i docker0 -j DROP", "-j RETURN"),
                    RULES.replace(f"-A {CHAIN} -j DROP\n", ""),
                    RULES.replace("-i br+ -j DROP", "-i br+ -p tcp --dport 443 -j RETURN")):
            (self.root / "rules").write_text(bad)
            self.step("cutover", refuse=True)
        (self.root / "rules").write_text(RULES)
        self.tool("ip6tables", "exit 1")
        self.step("status", refuse=True)
        self.tool("ip6tables", "cat rules")
        self.tool("systemctl", 'if [ "$1" = is-active ]; then exit 0; fi; echo "ActiveState=active"; echo "UnitFileState=disabled"')
        self.step("status", refuse=True)


class Cutover(unittest.TestCase):
    def test_only_a_complete_noerror_answer_can_rule_out_ipv6(self):
        dns = runpy.run_path(str(SERVER / "dns-route53.py"))
        lookup = dns["resolve"]
        udp = MagicMock()
        udp.__enter__.return_value = udp
        tcp = MagicMock()
        tcp.__enter__.return_value = tcp
        name = "test.example"
        question = dns["_encode_name"](name) + struct.pack("!HH", 28, 1)

        def reply(flags=0x8180, q=question, records=0, answer=b""):
            return struct.pack("!6H", 123, flags, 1, records, 0, 0) + q + answer

        def resolve():
            return lookup("192.0.2.1", name, "AAAA", strict=True)

        with patch("socket.socket", return_value=udp), patch("socket.create_connection", return_value=tcp), \
                patch("secrets.randbelow", return_value=123):
            udp.recv.return_value = reply()
            self.assertEqual(resolve(), [])
            udp.connect.assert_called_once_with(("192.0.2.1", 53))
            for invalid in (reply(0x8183), reply(0x0100), reply(q=question.replace(b"test", b"else")),
                            reply(q=question[:-4] + struct.pack("!HH", 1, 1)),
                            reply(records=1, answer=b"\xc0\x0c" + struct.pack("!HHIH", 28, 1, 60, 16))):
                udp.recv.return_value = invalid
                with self.assertRaises(dns["Refused"]):
                    resolve()
            udp.recv.return_value = reply(0x8380)
            for flags, extra in ((0x8380, 0), (0x8180, 1)):
                msg = reply(flags)
                tcp.recv.side_effect = [struct.pack("!H", len(msg) + extra) + msg, b""] * 2
                with self.assertRaises(dns["Refused"]):
                    resolve()
            tcp.recv.side_effect = [struct.pack("!H", len(reply())), reply()]
            self.assertEqual(resolve(), [])

    def test_aliases_and_both_public_resolvers(self):
        routes = 'https://a.{$DOMAIN}:443, https://b.{$DOMAIN}:443\tpublic\tx\n'
        hosts = subprocess.check_output(["bash", "-euo", "pipefail", "-c",
                                         'source "$1"; site_hosts example.test -', "test",
                                         SERVER / "lib/orchestrate.sh"], input=routes, text=True)
        self.assertEqual(hosts.splitlines(), ["a.example.test", "b.example.test"])
        dns = runpy.run_path(str(SERVER / "dns-route53.py"))
        check = dns["check_cutover"]
        seen = set()
        ip = "192.0.2.10"

        def answer(server, name, kind, *, strict):
            self.assertTrue(strict)
            seen.add((server, name, kind))
            if name == "b.example.test" and server == dns["PUBLIC_RESOLVERS"][-1] and kind == "AAAA":
                return stale
            return [ip] if kind == "A" else []

        with patch.dict(check.__globals__, resolve=answer):
            stale = []
            check("example.test", ip, "", hosts)
            self.assertEqual(len(seen), 12)
            stale = ["2001:db8::1"]
            with self.assertRaises(dns["Refused"]):
                check("example.test", ip, "", hosts)


if __name__ == "__main__":
    unittest.main()
