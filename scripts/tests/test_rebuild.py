#!/usr/bin/env python3
"""Exercise the remote rebuild steps in a disposable tree, without SSH or DNS."""
import os
import socket
import sqlite3
from pathlib import Path
import runpy
import shutil
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

SERVER = Path(__file__).resolve().parents[1] / "server"
CHAIN = "VPS-SCAFFOLD-DOCKER-USER"
RULES = f"""*filter
:FORWARD ACCEPT [0:0]
:DOCKER-USER - [0:0]
:{CHAIN} - [0:0]
-A FORWARD -j DOCKER-USER
-A DOCKER-USER -j {CHAIN}
-A {CHAIN} -m conntrack --ctstate RELATED,ESTABLISHED -j RETURN
-A {CHAIN} -i docker0 -o docker0 -j RETURN
-A {CHAIN} -i br+ -o br+ -j RETURN
-A {CHAIN} -i docker0 -j DROP
-A {CHAIN} -i br+ -j DROP
-A {CHAIN} -p tcp -m conntrack --ctorigdstport 443 -j RETURN
-A {CHAIN} -j DROP
COMMIT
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
        self.tool("iptables", "exit 1")
        self.tool("ip6tables", "exit 1")
        self.tool("iptables-save", 'test "$*" = "-t filter" && cat rules')
        self.tool("ip6tables-save", 'printf "*filter\\n:FORWARD ACCEPT [0:0]\\nCOMMIT\\n"')
        self.forwarding = self.root / "proc/sys/net/ipv6/conf/all/forwarding"
        self.forwarding.parent.mkdir(parents=True)
        self.forwarding.write_text("0\n")
        (self.root / "rules").write_text(RULES)
        self.tool("vps-deploy", """
            set -e
            if [ "$#" -eq 1 ] && [ "$1" = --prepare-restore ]; then
                mkdir -p opt/release
                ln -sfn "$PWD/opt/release" var/lib/vps-deploy/restore-release
                echo prepare-restore >> calls
            else
                test "$#" -eq 0
                ln -sfn release opt/deploy
                echo deploy >> calls
                touch var/lib/vps-deploy/last-deployed
            fi
        """)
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
        self.step("start")
        self.assertEqual(self.step("status"), "restored")

    def test_real_once_through_cutover(self):
        self.restore()
        self.assertTrue(self.marker.exists())
        self.step("restore", refuse=True)
        self.step("cutover")
        self.assertEqual(self.step("status"), "activating")
        self.step("restore", force=1, refuse=True)
        # The containers may not call outside services yet, so nothing opens.
        self.step("finish", refuse=True)
        self.assertTrue(self.marker.exists())
        self.step("settle", refuse=True)
        self.tool("usr/local/sbin/vps-scaffold-docker-firewall", "")
        self.tool("vps-deploy", "exit 1")
        self.step("finish", refuse=True)
        self.assertEqual(self.step("status"), "activating")
        self.step("cutover")  # a repeated run comes through here again
        # The certificates have only just been asked for, so a deploy that
        # checks the sites from outside would fail (exit 6).
        self.tool("vps-deploy", "! grep -q DEPLOY_VERIFY_EXTERNAL=1 etc/vps-scaffold/release.env || exit 6; echo deploy >> calls")
        self.assertNotIn("DEPLOY_VERIFY_EXTERNAL", (SERVER.parents[1] / "ansible/rebuild-open.yml").read_text())
        self.tool("vps-notify", 'echo "$1" >> sent; exit 1')  # never stops a rebuild
        self.step("finish")
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.step("status"), "open")
        # The sites serve: no data restore, no second opening.
        for action in ("restore", "deploy", "cutover", "finish"):
            self.step(action, refuse=True)
        self.step("status", force=1, refuse=True)
        self.assertEqual((self.root / "sent").read_text().splitlines(),
                         ["The sites are open, and backups are not running yet"])
        self.step("settle")
        self.assertEqual((self.root / "sent").read_text().splitlines()[1:], ["The rebuilt server is backed up again"])
        self.assertEqual(self.step("status"), "live")
        self.step("status", force=1, refuse=True)
        self.step("finish", refuse=True)
        self.step("settle", refuse=True)
        self.assertEqual((self.root / "calls").read_text().split(),
                         ["prepare-restore", "restore", "deploy", "deploy"])

    def test_failed_first_start_reuses_loaded_sqlite(self):
        with sqlite3.connect(self.root / "snapshot.db") as db:
            db.execute("create table messages as select 'Orchard shift' as body")
        db.close()
        self.tool("opt/backup/restore.sh", """
            set -e
            test "$RESTORE_NO_CONFIRM" = true && test "$RESTORE_START_DATABASES" = true || exit 1
            test -d "$RESTORE_DEPLOY_DIR"
            cp snapshot.db app.db
            echo restore >> calls
        """)
        self.step("prepare")
        self.step("deploy")
        self.assertFalse((self.root / "opt/deploy").is_symlink())
        self.step("start", refuse=True)
        self.step("restore")
        self.tool("vps-deploy", "exit 1")
        self.step("start", refuse=True)
        self.assertEqual(self.step("status"), "loaded")
        self.step("cutover", refuse=True)
        self.step("restore", refuse=True)
        self.tool("vps-deploy", """
            set -e
            test "$#" -eq 0
            python3 -c 'import sqlite3; db = sqlite3.connect("file:app.db?mode=ro", uri=True); print(db.execute("select body from messages").fetchone()[0])' >> calls
        """)
        self.step("start")
        self.assertEqual(self.step("status"), "restored")
        self.assertEqual((self.root / "calls").read_text().splitlines(),
                         ["prepare-restore", "restore", "Orchard shift"])

    def test_a_database_that_a_person_has_to_place_does_not_hold_the_rebuild(self):
        self.step("prepare")
        self.step("deploy")
        self.tool("opt/backup/restore.sh", "exit 94")
        self.step("restore")
        self.assertEqual(self.step("status"), "loaded")

    def test_the_end_of_a_rebuild_names_a_database_that_is_not_in_place(self):
        end = (SERVER / "restore.sh").read_text().split('stage "Done"\n')[1]
        stubs = """
            stage() { :; }; info() { echo "$*"; }; ok() { echo "$*"; }; warn() { echo "WARN $*"; }
            ssh_box() { case "$1" in *rebuild-by-hand*) cat notes ;; esac; }
            report_open_sites() { echo "asked $1"; }
            DRY_RUN=0 MODE=real MARKER=x DRILL_BRANCH=x hosts=example.test
        """
        for notes, code in ("", 0), ("myapp: the app started without its records\n", 94), ("myapp: nothing says whether 'old.db' is a copy\n", 94):
            (self.root / "notes").write_text(notes)
            done = subprocess.run(["bash", "-euc", stubs + end], cwd=self.root, capture_output=True, text=True)
            self.assertEqual(done.returncode, code, done.stderr)
            self.assertEqual("Rebuild complete" in done.stdout, not notes)
            self.assertIn(notes.strip(), done.stdout)
            self.assertIn("asked example.test", done.stdout)

    @unittest.skipUnless(shutil.which("flock"), "needs flock")
    def test_a_process_that_the_last_action_left_behind_holds_the_next_one_up(self):
        text = (SERVER / "restore.sh").read_text()
        functions = text[text.index("rebuild() {"):text.index("data=pending\nif")]
        functions = functions.replace("sudo -n ", "").replace("/run/", f"{self.root}/")
        (self.root / "lib").mkdir()
        (self.root / "lib/rebuild.sh").write_text('echo "$1"; [ "$1" != deploy ] || sleep "$3" >/dev/null 2>&1 &\n')
        for seconds, limit, code in (2, 20, 0), (4, 1, 99):
            done = subprocess.run(["bash", "-euc", """
                warn() { echo "WARN $*" >&2; }; die() { echo "DIE $*" >&2; exit 1; }
                ssh_box() { bash -c "$1"; }
                rebuild_branch=main
                """ + functions + """
                rebuild deploy || refused "deploy failed"
                rebuild restore || refused "restore failed"
                """], env={**os.environ, "SCRIPT_DIR": str(self.root), "FORCE_DATA": str(seconds), "REBUILD_LOCK_WAIT": str(limit)},
                                  capture_output=True, text=True)
            self.assertEqual((done.returncode, done.stdout.split()), (code, ["deploy", "restore"][:2 if code == 0 else 1]), done.stderr)
            self.assertEqual("still holds" in done.stderr and "run the same command again" in done.stderr, code == 99, done.stderr)
            self.assertNotIn("DIE", done.stderr)

    def test_the_advice_after_a_lock_that_stayed_held(self):
        text = (SERVER / "restore.sh").read_text()
        on_exit = text[text.index("on_exit() {"):text.index("trap on_exit EXIT")]
        for phase, advice in ("pending", "re-run the same command"), ("uncertain", "re-run the same command"), ("open", "re-run without --force-data"):
            done = subprocess.run(["bash", "-uc", on_exit + "\n(exit 99); on_exit"], capture_output=True, text=True,
                                  env={**os.environ, "data": phase, "FORCE_DATA": "0", "PREVIEW_INVENTORY": "", "LEDGER_STAGE": "", "_C_YELLOW": "", "_C_RESET": ""})
            self.assertIn(f"then {advice}.", done.stderr, phase)

    def test_a_gap_in_the_gateways_record_does_not_hold_the_rebuild(self):
        self.step("prepare")
        self.step("deploy")
        self.tool("opt/backup/restore.sh", "exit 3")
        self.step("restore", refuse=True)
        self.assertEqual(self.step("status"), "pending")
        self.tool("opt/backup/restore.sh", "exit 93")
        self.step("restore")
        self.assertEqual(self.step("status"), "loaded")
        self.step("start")
        self.assertEqual(self.step("status"), "restored")

    def test_a_service_that_was_refused_is_restored_by_the_next_run(self):
        for force in (0, 1):
            with self.subTest(force=force):
                self.setUp()
                self.step("prepare")
                self.step("deploy")
                self.tool("opt/backup/restore.sh", "echo refused >> calls; exit 1")
                self.step("restore", refuse=True)
                self.step("start", refuse=True)
                self.assertEqual(self.step("status"), "pending")
                self.step("prepare", force=force)
                self.step("deploy", force=force)
                self.tool("opt/backup/restore.sh", "echo restore >> calls")
                self.step("restore", force=force)
                self.step("start")
                self.assertEqual(self.step("status"), "restored")
                self.assertEqual((self.root / "calls").read_text().split(),
                                 ["prepare-restore", "refused", "prepare-restore", "restore", "deploy"])

    def test_force_before_replacement_keeps_the_requested_restore(self):
        src = (SERVER / "restore.sh").read_text()
        trap = src[src.index('PREVIEW_INVENTORY="" LEDGER_STAGE=""'):src.index('trap on_exit EXIT')]
        stage = src[src.index('stage "9/11'):src.index('# --- 10/11')]
        ask = src[src.index("gateway_record_missing() {"):src.index("if ((STOP_BEFORE_DEPLOY == 0)) && gateway_record_missing")]
        run = trap + ask + """
            trap on_exit EXIT
            data=restored FORCE_DATA=1 _C_YELLOW="" _C_RESET="" MODE=real DRY_RUN=0
            HOST_ALIAS=web1 GATEWAY_GUARDED=1 GATEWAY_LEDGER="" NO_GATEWAY_LEDGER=0
            SSH_TARGET=admin@192.0.2.20 ORIG_ARGS=(--real --force-data 192.0.2.20)
            stage() { :; }
            info() { echo "$*"; }
            print_command() { echo "$*"; }
            inv_value() { [[ $1 != log_export_s3_uri ]] || echo s3://logs/web1; }
            skip() { exit 3; }
        """ + stage
        for before in ("exit 1", ""):
            with self.subTest(before=before):
                script = run.replace('stage "9/11', before + '\nstage "9/11')
                proc = subprocess.run(["bash", "-eu", "-c", script], capture_output=True, text=True)
                self.assertEqual(proc.returncode, 1 if before else 2, proc.stderr)
                if not before:
                    self.assertIn("--force-data 192.0.2.20 --gateway-ledger ledger.tar\n", proc.stdout)
                self.assertIn("re-run the same command", proc.stderr)
                self.assertNotIn("without --force-data", proc.stderr)

    def test_interrupted_restore_hint_follows_the_record(self):
        src = (SERVER / "restore.sh").read_text()
        # A disconnect can come either before the restore or after the
        # server committed. Only an interrupted replacement needs force.
        trap = src[src.index('PREVIEW_INVENTORY="" LEDGER_STAGE=""'):src.index('trap on_exit EXIT')]
        restore = src[src.index('  info "restoring all services'):src.index('  ok "data restored"')]
        for remote, force, want in (("replacing", "1", "before repeating --force-data"),
                                    ("loaded", "1", "without --force-data"),
                                    ("restored", "0", "without --force-data"),
                                    ("open", "0", "without --force-data"),
                                    ("restored", "1", "check the restore state"),
                                    ("pending", "1", "without --force-data"),
                                    ("", "1", "check the restore state"),
                                    ("unexpected", "1", "check the restore state"),
                                    ("unreachable", "1", "check the restore state")):
            with self.subTest(remote=remote, force=force):
                run = trap + """
                    trap on_exit EXIT
                    data=restored FORCE_DATA=$2 ledger_arg="" _C_YELLOW="" _C_RESET=""
                    info() { :; }
                    die() { exit 1; }
                    remote=$1
                    rebuild() { [[ $1 == status && $remote != unreachable ]] && echo "$remote"; }
                """ + restore
                proc = subprocess.run(["bash", "-eu", "-c", run, "test", remote, force], capture_output=True, text=True)
                self.assertEqual(proc.returncode, 1, proc.stderr)
                self.assertIn(want, proc.stderr)
                if remote == "replacing":
                    self.assertNotIn("without --force-data", proc.stderr)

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
        self.assertEqual(self.step("status"), "loaded")
        self.tool("vps-deploy", 'test "$#" -eq 0')
        self.step("start", force=1)
        self.assertEqual(self.step("status"), "restored")

    def test_drill_never_activates(self):
        branch = "drill/recovery"
        self.release(branch)
        (self.cfg / "drill-box").touch()
        for action in ("prepare", "deploy", "restore", "start"):
            self.step(action, branch=branch)
        self.assertEqual(self.step("status", branch=branch), "restored")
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

    def test_absent_ipv6_rules_need_forwarding_off(self):
        self.restore()
        self.forwarding.write_text("1\n")
        self.step("status", refuse=True)
        self.forwarding.unlink()
        self.step("status", refuse=True)
        self.forwarding.write_text("0\n")
        for partial in ("COMMIT", "*filter\\nCOMMIT", ":FORWARD ACCEPT [0:0]\\nCOMMIT"):
            self.tool("ip6tables-save", f"printf '{partial}\\n'")
            self.step("status", refuse=True)

    def test_live_rules_and_jobs(self):
        self.restore()
        for bad in (RULES.replace("COMMIT", ""),
                    RULES.replace("-i br+ -o br+", "-i br+ -o eth0"),
                    RULES.replace("-A FORWARD", "-A FORWARD -j ACCEPT\n-A FORWARD"),
                    RULES.replace("-A DOCKER-USER", "-A DOCKER-USER -j RETURN\n-A DOCKER-USER"),
                    RULES.replace(f"-A {CHAIN} -i br+ -j DROP\n", ""),
                    RULES.replace("-i docker0 -j DROP", "-j RETURN"),
                    RULES.replace(f"-A {CHAIN} -j DROP\n", ""),
                    RULES.replace("-i br+ -j DROP", "-i br+ -p tcp --dport 443 -j RETURN")):
            (self.root / "rules").write_text(bad)
            self.step("cutover", refuse=True)
        (self.root / "rules").write_text(RULES)
        self.tool("ip6tables-save", "exit 1")
        self.step("status", refuse=True)
        self.tool("ip6tables-save", "sed 's/-i br+ -j DROP/-j RETURN/' rules")
        self.step("status", refuse=True)
        self.tool("ip6tables-save", "cat rules")
        self.assertEqual(self.step("status"), "restored")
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
            for flags, extra in ((0x8380, 0), (0x8180, 1), (0x8180, -1)):
                msg = reply(flags)
                tcp.recv.side_effect = [struct.pack("!H", len(msg) + extra) + msg, b""] * 2
                with self.assertRaises(dns["Refused"]):
                    resolve()
            tcp.recv.side_effect = [struct.pack("!H", len(reply())), reply()]
            self.assertEqual(resolve(), [])

    def test_cutover_tracks_the_requested_name_and_complete_records(self):
        dns = runpy.run_path(str(SERVER / "dns-route53.py"))
        name = "test.example"
        alias = dns["_encode_name"]("target.example")
        owner = b"\xc0\x0c"

        def rr(who, typ, value):
            return who + struct.pack("!HHIH", typ, 1, 60, len(value)) + value

        def read(typ, answers, authority=(), flags=0x8180):
            header = struct.pack("!6H", 0, flags, 1, len(answers), len(authority), 0)
            data = header + dns["_question"](0, name, typ)[12:] + b"".join(answers + authority)
            return dns["_parse"](data, 0, typ, name)[0]

        redirect = rr(owner, 5, alias)
        address = rr(alias, 1, bytes([192, 0, 2, 10]))
        soa = rr(alias, 6, alias + b"\x03x.y" + alias + bytes(20))
        self.assertEqual(read(1, (redirect, address)), ["192.0.2.10"])
        self.assertEqual(read(28, (redirect,), (soa,)), [])
        other_zone = rr(owner, 6, alias + alias + bytes(20))
        delegation = rr(alias, 2, alias)
        for proof, flags in (((), 0x8500), ((), 0x8180), ((other_zone,), 0x8180),
                             ((delegation, other_zone), 0x8180)):
            with self.subTest(proof=proof, flags=flags), self.assertRaises(ValueError):
                read(28, (redirect,), proof, flags)
        parent = rr(dns["_encode_name"]("example"), 6, alias + alias + bytes(20))
        self.assertEqual(read(28, (redirect,), (delegation, parent)), [])
        with self.assertRaises(ValueError):
            read(28, (redirect,), (soa, other_zone))
        with self.assertRaises(ValueError):
            read(28, (), (), 0x8500)
        for answers, authority in (
                ((address,), ()), ((redirect, rr(alias, 5, owner)), ()),
                ((rr(b"\x0ctest.example\x00", 1, bytes(4)),), ()),
                ((rr(owner, 5, b"\xc0"),), ()), ((rr(owner, 5, (b"\x3f" + b"q"*63)*4 + b"\0"),), ()),
                ((), (rr(owner, 2, alias[:-1]), soa)),
                ((redirect, rr(owner, 1, bytes(4))), ()), ((rr(owner, 5, alias[:-1]),), ()),
                ((), (rr(owner, 6, bytes(1)),)), ((), (rr(owner, 2, alias),))):
            with self.subTest(answers=answers, authority=authority), self.assertRaises(ValueError):
                read(1, answers, authority)

    def test_blocked_port_53_still_checks_both_resolvers(self):
        dns = runpy.run_path(str(SERVER / "dns-route53.py"))
        check = dns["check_cutover"]
        queries = set()
        socket53, https = MagicMock(), MagicMock()
        socket53.return_value.__enter__.return_value.recv.side_effect = socket.timeout("blocked")

        def answer(provider, **kw):
            conn, response = MagicMock(), MagicMock()

            def request(method, path, body, headers):
                self.assertEqual((method, path), ("POST", "/dns-query"))
                self.assertEqual(headers["Content-Type"], "application/dns-message")
                typ = struct.unpack("!H", body[-4:-2])[0]
                queries.add((provider, body[12:-4], typ))
                addr = b"\xc0\x00\x02\x0a" if typ == 1 else b""
                if issue == "stale" and provider == "dns.google" and typ == 28:
                    addr = bytes(16)
                flags = 0x8380 if issue == "truncated" else 0x8180
                if issue == "wrong-type" and typ == 28:
                    addr, typ = bytes(4), 1
                reply = body[:2] + struct.pack("!5H", flags, 1, bool(addr), issue == "short-authority" and not addr,
                                                issue == "short-additional") + body[12:]
                if addr:
                    owner = dns["_encode_name"]("elsewhere.test") if issue == "owner" else b"\xc0\x0c"
                    reply += owner + struct.pack("!HHIH", typ, 1, 300, len(addr)) + addr
                if issue == "trailing":
                    reply += b"\0"
                response.read.return_value = reply

            conn.request.side_effect = request
            conn.getresponse.return_value = response
            response.status = 302 if issue == "redirect" else 200
            response.headers.get_content_type.return_value = "text/html" if issue == "html" else "application/dns-message"
            response.length = 3 if issue == "partial" else 0
            if issue == "blocked":
                conn.getresponse.side_effect = socket.timeout("blocked")
            return conn

        with patch("socket.socket", socket53), patch("http.client.HTTPSConnection", side_effect=answer):
            issue = None
            check("example.test", "192.0.2.10", "", "a.example.test")
            self.assertEqual(queries, {(provider, dns["_encode_name"](name), typ)
                                      for provider in ("dns.google", "cloudflare-dns.com")
                                      for name in ("example.test", "a.example.test") for typ in (1, 28)})
            for issue in ("stale", "truncated", "redirect", "blocked", "html", "partial",
                          "owner", "wrong-type", "short-authority", "short-additional", "trailing"):
                with self.subTest(issue=issue), self.assertRaises(dns["Refused"]):
                    check("example.test", "192.0.2.10", "", "a.example.test")

    def test_no_transport_switch_for_an_invalid_dns_answer(self):
        dns = runpy.run_path(str(SERVER / "dns-route53.py"))
        with patch("socket.socket") as sock, patch("http.client.HTTPSConnection") as https:
            sock.return_value.__enter__.return_value.recv.return_value = b""
            with self.assertRaises(dns["Refused"]):
                dns["check_cutover"]("example.test", "192.0.2.10", "", "example.test")
            https.assert_not_called()

    def deployed_routes(self, routes, status=0):
        # Never read a stale checkout on the recovery machine. A truncated
        # stream must fail even if the prefix contains a complete host.
        script = """
            source "$1"
            rc=$2
            ssh_box() {
                [[ $1 == 'sudo -n cat /opt/deploy/.generated/caddy/route-access.tsv' ]] || return 2
                cat
                return "$rc"
            }
            site_hosts example.test deployed
        """
        return subprocess.check_output(["bash", "-euo", "pipefail", "-c", script, "test",
                                        SERVER / "lib/orchestrate.sh", str(status)], input=routes, text=True)

    def test_deployed_routes_must_be_complete(self):
        routes = 'https://a.{$DOMAIN}:443\tpublic\tx\n'
        with self.assertRaises(subprocess.CalledProcessError):
            self.deployed_routes(routes, status=1)
        with self.assertRaises(subprocess.CalledProcessError):
            self.deployed_routes(routes + '*.example.test\tpublic\tx\n')

    def test_aliases_and_both_public_resolvers(self):
        routes = 'https://a.{$DOMAIN}:443, https://b.{$DOMAIN}:443\tpublic\tx\n'
        hosts = self.deployed_routes(routes)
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
