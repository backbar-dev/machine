#!/usr/bin/env python3
"""Checks for the parts of scripts/server/new-server that talk to a mail
service, to AWS and to DNS. Run by CI and by hand:

    python3 scripts/tests/test_new_server_setup.py

Each part runs in this process with a stand-in on the other side: a mail
server on the loopback address with its own certificate, a stub boto3, and
fixed DNS answers. No email is sent, and nothing outside this machine is
reached. Needs PyYAML, openssl, sops and age-keygen.
"""
import argparse
import ast
import contextlib
import importlib.machinery
import importlib.util
import io
import itertools
import json
import os
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[2]
SERVER = HERE / "scripts" / "server"
sys.path.insert(0, str(HERE / "docker" / "tests"))
from test_aws_setup_scripts import SECRET, make_repo, plain  # noqa: E402

PASSWORD = "a-mail-password-that-must-not-show"
sys.dont_write_bytecode = True


def load(root):
    """new-server as a module, for the server repository at root."""
    loader = importlib.machinery.SourceFileLoader("new_server", str(SERVER / "new-server"))
    spec = importlib.util.spec_from_loader("new_server", loader)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(os.environ, {"SERVER_ROOT": str(root)}):
        loader.exec_module(module)
    return module


def run_for(ns, state_dir, **answers):
    """A Run past its answers, whose events are collected as JSON."""
    r = ns.Run(argparse.Namespace(dry_run=False, json=True, image_findings_reviewed=False,
                                  dns_names_not_in_use=False), ns.Out(True))
    r.v = {"domain": "clinic.example", "owner_email": "owner@clinic.example", "server": "existing", "ip": "192.0.2.10",
           "aws_profile": "clinic", "aws_region": "eu-north-1", "smtp_host": "", "dns": "manual",
           "root_login": "auto", "root_key_file": "", "login_account": "root", **answers}
    r.alias, r.ip = "clinic-example", "192.0.2.10"
    r.state = empty_state(ns, state_dir)
    return r


def empty_state(ns, state_dir):
    """The real State class, with nothing recorded yet."""
    s = object.__new__(ns.State)
    s.dir, s.path, s.data = str(state_dir), str(Path(state_dir) / "state.json"), {}
    s.saved = s.data
    return s


class MailServer:
    """One SMTP conversation at a time, enough for smtplib to sign in."""

    def __init__(self, folder, accept=True, starttls=True, refuse=""):
        self.accept, self.starttls, self.refuse, self.commands = accept, starttls, refuse, []
        cert, key = folder / "cert.pem", folder / "key.pem"
        if not cert.exists():
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-keyout", str(key),
                            "-out", str(cert), "-subj", "/CN=mail.example.test",
                            "-addext", "subjectAltName=DNS:mail.example.test"], check=True, capture_output=True)
        self.cert = str(cert)
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(str(cert), str(key))
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        with contextlib.suppress(OSError):
            conn, _ = self.sock.accept()
            f = conn.makefile("rwb", 0)
            f.write(b"220 stub\r\n")
            while raw := f.readline():  # f changes at STARTTLS
                word = raw.split()[0].upper().decode()
                self.commands.append(word)
                if word == "EHLO":
                    f.write(b"250-stub\r\n" + (b"250-STARTTLS\r\n" if self.starttls else b"") + b"250 AUTH PLAIN\r\n")
                elif word == "STARTTLS":
                    f.write(b"220 go\r\n")
                    conn = self.ctx.wrap_socket(conn, server_side=True)
                    f = conn.makefile("rwb", 0)
                elif word == "AUTH":
                    f.write(b"235 ok\r\n" if self.accept else b"535 " + PASSWORD.encode() + b"\r\n")
                elif word == self.refuse:
                    f.write(b"553 not your address\r\n")
                elif word == "QUIT":
                    f.write(b"221 bye\r\n")
                    break
                else:
                    f.write(b"250 ok\r\n")

    def sign_in(self, ns, trust=True, password=PASSWORD):
        connect = socket.create_connection
        make = ssl.create_default_context
        with patch.object(socket, "create_connection", lambda addr, *a, **kw: connect(("127.0.0.1", self.port), 5)), \
                patch.object(ssl, "create_default_context", lambda: make(cafile=self.cert if trust else None)):
            return ns.Run.mail_sign_in("mail.example.test", 587, "mailer", password, "auth@clinic.example",
                                           "owner@clinic.example")


class DnsServer:
    """One name server that answers every question in the way that kind names."""

    def __enter__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port, self.kind = self.sock.getsockname()[1], ""
        threading.Thread(target=self.serve, daemon=True).start()
        return self

    def __exit__(self, *_):
        self.sock.close()

    def serve(self):
        while True:
            try:
                data, peer = self.sock.recvfrom(4096)
            except OSError:
                return
            end = data.index(b"\0", 12) + 5
            question = data[12:end]
            zone = b"\x07example\x00"
            soa = zone + b"\0\x06\0\x01\0\0\0\x3c" + (26).to_bytes(2, "big") + b"\x01a\0\x01b\0" + bytes(20)
            address = b"\xc0\x0c\0\x01\0\x01\0\0\0\x3c\0\x04" + bytes([198, 51, 100, 9])
            flags, answers, authority = {"nxdomain": (0x8183, b"", soa), "nodata": (0x8180, b"", soa), "wildcard": (0x8180, address, b""),
                                         "servfail": (0x8182, b"", b""), "refused": (0x8185, b"", b""),
                                         "lame": (0x8100, b"", soa)}.get(self.kind, (None, b"", b""))
            if flags is not None:
                self.sock.sendto(data[:2] + flags.to_bytes(2, "big") + b"\0\x01" + bytes([0, bool(answers), 0, bool(authority), 0, 0])
                                 + question + answers + authority, peer)


class NewServerSetup(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.repo = self.dir / "repo"
        self.repo.mkdir()
        self.env = make_repo(self.repo, sops=True)
        p = patch.dict(os.environ, self.env)
        p.start()
        self.addCleanup(p.stop)
        (self.repo / "docker-compose.yml").write_text("include:\n  - apps/ntfy/docker-compose.yml\n  # - apps/auth/docker-compose.yml\n")
        (self.repo / "apps" / "ntfy").mkdir()
        services = self.repo / "backup" / "services"
        services.mkdir(parents=True)
        (services / "ntfy.env.example").write_text("SERVICE_NAME=ntfy\nRESTIC_REPOSITORY=\nRESTIC_PASSWORD=\nDB_NAME=\n"
                                                   "BACKUP_PATHS=/var/lib/docker/volumes/deploy_ntfy_lib/_data\nOPTIONAL=false\n")
        self.ns = load(self.repo)

    def events(self, fn):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            fn()
        self.assertNotIn(SECRET, out.getvalue())
        return [json.loads(ln) for ln in out.getvalue().splitlines()]

    # --- the mail service ---------------------------------------------------
    def test_the_sign_in_check_sends_no_email(self):
        srv = MailServer(self.dir)
        self.assertEqual(srv.sign_in(self.ns), ("", ""))
        self.assertIn("AUTH", srv.commands)
        self.assertNotIn("DATA", srv.commands)
        self.assertEqual(srv.commands[-2:], ["RSET", "QUIT"])

    def test_a_refused_sender_is_told_apart_from_a_refused_password(self):
        for word in ("MAIL", "RCPT"):
            srv = MailServer(self.dir, refuse=word)
            self.assertEqual(srv.sign_in(self.ns), ("", "sender"))
            self.assertNotIn("DATA", srv.commands)

    def test_another_sender_is_asked_for_only_after_a_refusal(self):
        r = run_for(self.ns, self.dir / "state", smtp_host="mail.example.test", email_from="")
        for k, v in (("SMTP_HOST", "mail.example.test"), ("SMTP_USERNAME", "mailer"), ("SMTP_PASSWORD", PASSWORD)):
            r.set_secret(["auth"], k, v)
        tried = []

        def sign_in(host, port, user, password, sender, to):
            tried.append(sender)
            return ("", "sender") if sender.startswith("auth@") else ("", "")
        with patch.object(self.ns.Run, "mail_sign_in", staticmethod(sign_in)):
            r.interactive = False
            with self.assertRaises(self.ns.Stop) as stop:
                r.mail_account()
            self.assertEqual(stop.exception.code, "email-sender")
            r.interactive = True
            with patch.object(self.ns, "ask", lambda q: "codes@clinic.example"):
                self.events(r.mail_account)
        self.assertEqual(tried, ["auth@clinic.example"] * 2 + ["codes@clinic.example"])
        self.assertIn("EMAIL_FROM=Login <codes@clinic.example>", plain(self.repo, "secrets/apps/auth/.env.sops", self.env))

    def senders(self, answer, accepts, corrections=(), interactive=True):
        """One run on the state that earlier ones left: the addresses tried."""
        r = run_for(self.ns, self.dir / "state", smtp_host="mail.example.test", email_from=answer)
        if Path(r.state.path).exists():
            r.state.data = r.state.saved = json.loads(Path(r.state.path).read_text())
        for k, v in (("SMTP_HOST", "mail.example.test"), ("SMTP_USERNAME", "mailer"), ("SMTP_PASSWORD", PASSWORD)):
            r.set_secret(["auth"], k, v)
        r.interactive, tried, left = interactive, [], list(corrections)

        def sign_in(host, port, user, password, sender, to):
            tried.append(sender)
            return "", "" if sender == accepts else "sender"
        with patch.object(self.ns.Run, "mail_sign_in", staticmethod(sign_in)), \
                patch.object(self.ns, "ask", lambda q: left.pop(0)):
            try:
                self.events(r.mail_account)
            finally:
                self.tried = tried
        self.assertEqual(left, [])
        self.assertIn(f"EMAIL_FROM=Login <{accepts}>", plain(self.repo, "secrets/apps/auth/.env.sops", self.env))
        return tried

    def test_a_correction_replaces_a_refused_sender_and_is_kept(self):
        a, b, c = (f"{n}@clinic.example" for n in "abc")
        for answer in (a, ""):
            first = answer or "auth@clinic.example"
            for corrections in ([b], [b, c], [first, b], ["", b]):
                with self.subTest(answer=answer, corrections=corrections):
                    good = corrections[-1]
                    self.assertEqual(self.senders(answer, good, corrections),
                                     [first] + [x or "auth@clinic.example" for x in corrections])
                    # A resumed run, with a terminal or without one.
                    self.assertEqual(self.senders(answer, good), [good])
                    self.assertEqual(self.senders(answer, good, interactive=False), [good])
                    shutil.rmtree(self.dir / "state")

    def test_a_new_answer_wins_over_an_earlier_correction(self):
        a, b, c, d = (f"{n}@clinic.example" for n in "abcd")
        for answer in (a, ""):
            with self.subTest(answer=answer):
                self.senders(answer, b, [b])
                self.assertEqual(self.senders(c, c), [c])
                # Refused in its turn, the new answer is replaced as well.
                self.assertEqual(self.senders(c, d, [d]), [c, d])
                self.assertEqual(self.senders(c, d), [d])
                shutil.rmtree(self.dir / "state")

    def corrected_state(self, domain="clinic.example"):
        """What a run saved for a domain, with a corrected sender."""
        s = empty_state(self.ns, self.dir / "state")
        s.bind(self.ns.alias_for(domain), "192.0.2.10", domain)
        s.set(email_from="b@clinic.example", email_from_refused="a@clinic.example", bootstrapped=True)
        return s

    def test_another_alias_does_not_take_over_a_corrected_sender(self):
        s = self.corrected_state()
        s.bind("other-example", "192.0.2.10", "other.example")
        for held in (s.data, json.loads(Path(s.path).read_text())):
            self.assertFalse({"email_from", "email_from_refused", "bootstrapped"} & set(held))

    def test_a_domain_with_the_same_alias_does_not_take_over_a_corrected_sender(self):
        old, new = "north-wing.example.org", "north.wing.example.org"
        alias = self.ns.alias_for(old)
        self.assertEqual(alias, self.ns.alias_for(new))
        for save in (False, True):  # a dry run first, which records nothing
            s = self.corrected_state(old)
            s.bind(alias, "192.0.2.10", new, save=save)
            self.assertFalse({"email_from", "email_from_refused"} & set(s.data))
            self.assertEqual("email_from" in json.loads(Path(s.path).read_text()), not save)

    def test_a_state_without_a_domain_goes_by_its_alias(self):
        for alias, kept in (("clinic-example", True), ("other-example", False)):
            s = self.corrected_state()
            del s.data["domain"]
            s.bind(alias, "192.0.2.10", "clinic.example")
            self.assertEqual("email_from" in s.data, kept)

    def test_a_changed_address_keeps_a_corrected_sender(self):
        s = self.corrected_state()
        s.bind("clinic-example", "192.0.2.11", "clinic.example")
        s.forget_server()  # and so does the purchase of a server
        for held in (s.data, json.loads(Path(s.path).read_text())):
            self.assertNotIn("bootstrapped", held)
            self.assertEqual((held["email_from"], held["email_from_refused"]), ("b@clinic.example", "a@clinic.example"))

    def test_a_refused_sender_stops_a_run_without_a_terminal(self):
        a, b, c = (f"{n}@clinic.example" for n in "abc")
        for answer, corrections, last in ((a, [], a), ("", [], "auth@clinic.example"), (a, [b], b)):
            with self.subTest(answer=answer, corrections=corrections):
                if corrections:
                    self.senders(answer, b, corrections)
                with self.assertRaises(self.ns.Stop) as stop:
                    self.senders(answer, c, interactive=False)
                self.assertEqual((stop.exception.code, self.tried), ("email-sender", [last]))
                shutil.rmtree(self.dir / "state", ignore_errors=True)

    def test_a_refused_password_is_a_refusal_that_never_quotes_the_service(self):
        why, refused = MailServer(self.dir, accept=False).sign_in(self.ns)
        self.assertEqual(refused, "password")
        self.assertNotIn(PASSWORD, why)

    def test_the_password_is_never_sent_without_verified_encryption(self):
        for kw, trust in (({"starttls": False}, True), ({}, False)):
            srv = MailServer(self.dir, **kw)
            self.assertEqual(srv.sign_in(self.ns, trust=trust)[1], "password")
            self.assertNotIn("AUTH", srv.commands)

    def test_a_password_that_cannot_be_encoded_is_not_quoted(self):
        why, _ = MailServer(self.dir).sign_in(self.ns, password="caf\u00e9")
        self.assertNotIn("\u00e9", why)

    def test_a_refused_password_is_asked_for_again(self):
        r = run_for(self.ns, self.dir / "state", smtp_host="mail.example.test",
                    email_from="sign-in@clinic.example")
        for k, v in (("SMTP_HOST", "mail.example.test"), ("SMTP_USERNAME", "mailer"), ("SMTP_PASSWORD", PASSWORD)):
            r.set_secret(["auth"], k, v)
        with patch.object(self.ns.Run, "mail_sign_in", staticmethod(lambda *a: ("refused.", "password"))):
            with self.assertRaises(self.ns.Stop) as stop:
                r.mail_account()
        self.assertEqual(stop.exception.code, "email-refused")
        with self.assertRaises(self.ns.Stop) as stop:
            r.mail_account()  # no terminal here, so asking again is a stop
        self.assertEqual(stop.exception.code, "email-password")

    def test_another_mail_service_does_not_reuse_the_old_password(self):
        r = run_for(self.ns, self.dir / "state", smtp_host="other.example.test", email_from="sign-in@clinic.example")
        for k, v in (("SMTP_HOST", "mail.example.test"), ("SMTP_USERNAME", "mailer"), ("SMTP_PASSWORD", PASSWORD)):
            r.set_secret(["auth"], k, v)
        with self.assertRaises(self.ns.Stop) as stop:
            r.mail_account()
        self.assertEqual(stop.exception.code, "email-password")

    def test_a_stop_between_the_username_and_the_password_asks_for_both_again(self):
        user = "a-mail-token-that-must-not-show"
        real, asked = self.ns.run_cmd, []

        def run_cmd(argv, stop_at=None, **kw):
            if "--prompt" not in argv:
                return real(argv, **kw)
            asked.append(argv[-1])
            if argv[-1] == stop_at:
                raise KeyboardInterrupt
            return real([a for a in argv if a != "--prompt"], input_text=user if argv[-1] == "SMTP_USERNAME" else PASSWORD,
                        env=kw["env"])
        for before in ((), (("SMTP_HOST", "mail.example.test"), ("SMTP_USERNAME", "old"), ("SMTP_PASSWORD", "old-password"))):
            asked.clear()
            r = run_for(self.ns, self.dir / "state", smtp_host="mail.example.test", email_from="")
            r.interactive, r.out.say = True, lambda *a: None
            for k, v in before:
                r.set_secret(["auth"], k, v)
            r.state.set(mail_refused=bool(before))
            with patch.object(self.ns.Run, "mail_sign_in", staticmethod(lambda *a: ("", "") if a[2:4] == (user, PASSWORD) else ("no", "password"))):
                with patch.object(self.ns, "run_cmd", lambda argv, **kw: run_cmd(argv, "SMTP_PASSWORD", **kw)), \
                        self.assertRaises(KeyboardInterrupt):
                    r.mail_account()
                with patch.object(self.ns, "run_cmd", run_cmd):
                    events = self.events(r.mail_account)
                    self.events(r.mail_account)
            self.assertEqual(asked, ["SMTP_USERNAME", "SMTP_PASSWORD"] * 2)
            self.assertNotIn(user, json.dumps(events) + Path(r.state.path).read_text())
            shutil.rmtree(self.repo / "secrets" / "apps" / "auth")
        self.assertNotIn("smtp_username", self.ns.QBYID)

    # --- AWS ------------------------------------------------------------------
    def aws_run(self):
        """aws() with the real backup and email scripts against a stub boto3."""
        r = run_for(self.ns, self.dir / "state")
        for name in ("aws-logs-setup.py", "heartbeat-setup.py"):
            (self.dir / name).write_text("")
        r.scaffold = lambda name: str((self.dir if (self.dir / name).exists() else SERVER) / name)
        (self.repo / "ansible" / "inventory.yml").write_text("all: {}\n")
        return r, self.events(r.aws) + self.events(r.backups)

    def test_the_guide_works_out_the_step_numbers_that_it_names(self):
        def guide():
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.ns.cmd_guide(None)
            text = out.getvalue()
            self.assertNotIn("{step:", text)
            number = re.search(r"(?m)^## (\d+)\. Start the first run$", text)[1]
            self.assertIn(f"repeat the step {number} command for your computer", text)
            return int(number)
        steps = self.ns.STRINGS["guide"]["steps"]
        self.assertNotRegex(json.dumps(steps), r"(?i)\bsteps? \d")  # a number written by hand
        before = guide()
        with patch.dict(self.ns.STRINGS["guide"], steps=[{"title": "Another step", "worked": "x", "not_worked": "y"}, *steps]):
            self.assertEqual(guide(), before + 1)

    def test_a_test_alarm_that_does_not_arrive_has_a_stop_of_its_own(self):
        r = run_for(self.ns, self.dir / "state")
        r.scaffold = lambda name: str(self.dir / name)
        said = "print('heartbeat-setup: still waiting for the message, for up to 60 more seconds.', flush=True)\n"
        for status, code in ((4, "test-alarm-not-received"), (1, "aws-refused"), (0, None)):
            (self.dir / "heartbeat-setup.py").write_text(f"import sys\n{said}print('heartbeat-setup: the cause', file=sys.stderr)\nsys.exit({status})\n")
            stops = []

            def go():
                try:
                    r.heartbeat("enable")
                except self.ns.Stop as stop:
                    stops.append(stop)
            events = self.events(go)
            self.assertEqual([(e["state"], e["message"]) for e in events], [("start", "Still waiting for the message, for up to 60 more seconds.")])
            self.assertEqual([s.code for s in stops], [code] if code else [])
        self.assertNotIn("refused the", self.ns.S("stops.test-alarm-not-received.message"))

    def test_amazon_ses_needs_no_bounce_alerts_and_verifies_the_administrator(self):
        r, events = self.aws_run()
        got = plain(self.repo, "secrets/apps/auth/.env.sops", self.env)
        self.assertIn("SMTP_HOST=email-smtp.eu-north-1.amazonaws.com", got)
        self.assertIn("EMAIL_FROM=Login <auth@clinic.example>", got)
        calls = (self.repo / "calls").read_text()
        self.assertEqual(calls.count("sesv2.create_email_identity"), 2)
        self.assertNotIn("lambda.", calls)
        self.assertNotIn("sns.", calls)
        messages = " ".join(e["message"] for e in events if e["step"] == "email")
        self.assertIn("Open the link", messages)
        self.assertIn("Request production access", messages)
        self.assertEqual({x["type"] for x in r.dns_records()}, {"A", "CNAME", "MX", "TXT"})

    def test_early_alerts_use_the_heartbeats_topic_without_showing_it(self):
        topic = "https://ntfy.sh/a-private-topic-that-must-not-show"
        r = run_for(self.ns, self.dir / "state")
        self.assertEqual([e["state"] for e in self.events(r.early_alerts)], ["warn"])
        real = self.ns.sops_settings
        with patch.object(self.ns, "sops_settings", lambda rel, **kw: {"HEARTBEAT_NTFY_URL": topic} if "recovery" in rel else real(rel, **kw)):
            events = self.events(r.early_alerts)
            # With no terminal, nobody can confirm that an alert arrives.
            self.assertEqual([e["state"] for e in events], ["done", "warn"])
            self.assertNotIn(topic, json.dumps(events))
            self.assertIn(f"notify_fallback_url={topic}", plain(self.repo, "secrets/host/vars.env.sops", self.env))
            r.set_secret(["--host"], "notify_fallback_url", "https://alerts.example.org/mine")
            self.events(r.early_alerts)
        self.assertIn("https://alerts.example.org/mine", plain(self.repo, "secrets/host/vars.env.sops", self.env))

    def test_a_backup_service_is_written_once_and_its_password_is_kept(self):
        r, events = self.aws_run()
        rel = "secrets/backup/services/ntfy.env.sops"
        first = plain(self.repo, rel, self.env)
        self.assertIn("RESTIC_REPOSITORY=s3:s3.amazonaws.com/clinic-example-backups/backups/ntfy\n", first)
        self.assertIn("BACKUP_PATHS=/var/lib/docker/volumes/deploy_ntfy_lib/_data", first)
        password = next(ln for ln in first.splitlines() if ln.startswith("RESTIC_PASSWORD=")).split("=", 1)[1]
        self.assertGreaterEqual(len(password), 40)
        self.assertNotIn(password, json.dumps(events))
        self.assertNotIn(password, (self.repo / rel).read_text())
        self.events(r.backups)
        self.assertEqual(plain(self.repo, rel, self.env), first)
        self.assertIn(rel, self.ns.NS_FILES)

    def test_every_enabled_app_that_holds_data_must_be_backed_up(self):
        (self.repo / "docker-compose.yml").write_text("include:\n  - apps/ntfy/docker-compose.yml\n  - apps/auth/docker-compose.yml\n")
        r = run_for(self.ns, self.dir / "state")
        with self.assertRaises(self.ns.Stop) as stop:
            r.backups_ready()
        self.assertEqual(stop.exception.kw["problems"], "backup/services/auth.env.example")
        (self.repo / "backup/services/auth.env.example").write_text(
            "SERVICE_NAME=auth\nBACKUP_PATHS=/var/lib/docker/volumes/deploy_auth_data/_data\nOPTIONAL=false\n")
        r.backups_ready()
        self.events(r.backups)
        self.assertIn("deploy_auth_data", plain(self.repo, "secrets/backup/services/auth.env.sops", self.env))
        # Without AWS, new-server sets no backups up, so both must be here.
        (self.repo / "secrets/backup/services/auth.env.sops").unlink()
        r = run_for(self.ns, self.dir / "state", aws_profile="")
        with self.assertRaises(self.ns.Stop) as stop:
            r.check_existing_settings()
        self.assertIn("secrets/backup/services/auth.env.sops", stop.exception.kw["problems"])
        self.assertNotIn("ntfy.env.sops", stop.exception.kw["problems"])

    def test_a_run_that_ends_with_nothing_backed_up_says_so_and_gives_the_command(self):
        fake = self.dir / "provision.sh"
        fake.write_text('echo "== 11/11 Verify (smoke --strict) =="\n'
                        'echo "[FAIL] The sign-in data of apps/auth is not backed up yet. To set backups up, run this"\n'
                        "seq 200\nexit 1\n")
        r = run_for(self.ns, self.dir / "state", aws_profile="")
        r.scaffold = lambda name: str(fake)
        with self.assertRaises(self.ns.Stop) as stop:
            self.events(r.provision)
        self.assertEqual(stop.exception.code, "not-backed-up")
        text = " ".join(self.ns.stop_text(stop.exception, "RERUN"))
        self.assertIn("The sign-in data of apps/auth is not backed up yet.", text)
        self.assertIn("scripts/new-server run --aws-profile NAME", text)

    def test_a_backup_that_never_reached_storage_is_named_with_its_log(self):
        fake = self.dir / "provision.sh"
        fake.write_text('echo "== 11/11 Verify (smoke --strict) =="\n'
                        'echo "[FAIL] The server could not make a backup of auth. To see why, run: ssh x"\nexit 1\n')
        r = run_for(self.ns, self.dir / "state")
        r.scaffold = lambda name: str(fake)
        with self.assertRaises(self.ns.Stop) as stop:
            self.events(r.provision)
        self.assertEqual(stop.exception.code, "backup-failed")
        self.assertIn("journalctl -u backup.service", " ".join(self.ns.stop_text(stop.exception, "RERUN")))
        self.assertTrue(r.state.get("deploy_started"))

    # --- DNS ------------------------------------------------------------------
    def answers(self, table):
        """Public DNS answers by (name, type), or by (server, name, type)."""
        real = self.ns.dns_tool

        def tool():
            t = real()

            def resolve(server, name, rtype, strict=False):
                got = table.get((server, name, rtype), table.get((name, rtype), []))
                if got is None:
                    raise t["Refused"]("no clear answer")
                return got
            t["resolve"] = resolve
            return t
        return patch.object(self.ns, "dns_tool", tool)

    def test_a_name_must_lead_only_to_the_server_through_both_public_services(self):
        host, ip = "clinic.example", "192.0.2.10"
        for table, fine in (({(host, "A"): [ip]}, True), ({}, False), ({(host, "A"): ["192.0.2.99"]}, False),
                            ({(host, "A"): [ip], (host, "AAAA"): ["2001:db8::1"]}, False),
                            ({(host, "A"): [ip], ("8.8.8.8", host, "A"): []}, True),
                            ({(host, "A"): [ip], ("8.8.8.8", host, "A"): ["192.0.2.99"]}, False),
                            ({(host, "A"): [ip], (host, "AAAA"): None}, False)):
            with self.answers(table):
                self.assertEqual(self.ns.dns_problems([host], ip) == [], fine, table)

    def test_names_in_use_are_asked_about_before_a_purchase(self):
        site, mail, dmarc = "clinic.example", "mail.clinic.example", "_dmarc.clinic.example"
        policy = {(dmarc, "TXT"): ["v=DMARC1; p=reject"]}
        for table, answers, named in (
                ({}, {}, ""), ({(site, "A"): ["192.0.2.10"]}, {}, ""), (policy, {}, ""),
                ({(site, "A"): ["198.51.100.7"]}, {}, "198.51.100.7"), ({(site, "AAAA"): ["2001:db8::7"]}, {}, "2001:db8::7"),
                ({(site, "CNAME"): ["old.example.net"]}, {}, "old.example.net"), ({(site, "A"): None}, {}, site),
                ({("8.8.8.8", site, "A"): ["198.51.100.7"]}, {}, "198.51.100.7"),
                ({(mail, "MX"): ["10 mx.example.net"]}, {}, "mx.example.net"),
                ({(mail, "MX"): ["10 feedback-smtp.eu-north-1.amazonses.com"]}, {}, ""),
                ({(mail, "TXT"): ["v=spf1 include:amazonses.com ~all"]}, {}, ""),
                ({(mail, "TXT"): ["v=spf1 include:amazonses.com include:_spf.example.net ~all"]}, {}, "_spf.example.net"),
                ({(mail, "MX"): ["10 amazonses.com.example.net"]}, {}, "amazonses.com.example.net"),
                ({(mail, "MX"): ["10 mx.example.net"]}, {"smtp_host": "smtp.example.org"}, "")):
            r = run_for(self.ns, self.dir / "state", **answers)
            r.interactive = False
            with self.answers(table):
                if not named:
                    self.assertEqual({e["state"] for e in self.events(r.names_free)}, {"done"}, table)
                    self.assertTrue(r.state.get("dns_checked"))
                    self.assertEqual(r.state.get("dmarc_kept"), table is policy)
                    continue
                with self.assertRaises(self.ns.Stop) as stop:
                    r.names_free()
                unknown = None in table.values()
                self.assertEqual(stop.exception.code, "dns-names-unknown" if unknown else "dns-names-in-use")
                self.assertIn(named, stop.exception.kw["hostnames"])
                if unknown:
                    self.assertNotIn("already ha", " ".join(self.ns.stop_text(stop.exception, "again")))
                self.assertFalse(r.state.get("dns_checked"))
                r.interactive, r.out.say = True, lambda *a: None
                for typed in ("no", EOFError):  # no answer is never a yes
                    with patch("builtins.input", side_effect=[typed]), self.assertRaises(self.ns.Stop):
                        r.names_free()
                with patch("builtins.input", side_effect=["yes"]):
                    self.events(r.names_free)
                self.assertTrue(r.state.get("dns_checked"))
        source = (SERVER / "new-server").read_text().split("    def go(self):")[1]
        self.assertLess(source.index("self.names_free()"), source.index("self.aws()"))
        self.assertLess(source.index("self.names_free()"), source.index("self.server()"))

    def test_a_dmarc_policy_is_kept_and_a_name_served_elsewhere_is_left_out(self):
        (self.repo / ".generated" / "caddy").mkdir(parents=True)
        (self.repo / ".generated/caddy/route-access.tsv").write_text("{$DOMAIN}\tpublic\nauth.{$DOMAIN}\tpublic\n")
        (self.repo / "deploy-probes.skip").write_text("# why\n{$DOMAIN} the main website is elsewhere\n")
        r = run_for(self.ns, self.dir / "state")
        r.state.set(mail_records=[{"type": "TXT", "name": "_dmarc.clinic.example", "value": "v"},
                                  {"type": "MX", "name": "mail.clinic.example", "value": "v"}])
        self.assertEqual([x["type"] for x in r.dns_records()], ["A", "TXT", "MX"])
        r.state.set(dmarc_kept=True)
        self.assertEqual([(x["type"], x["name"]) for x in r.dns_records()],
                         [("A", "auth.clinic.example"), ("MX", "mail.clinic.example")])
        with self.answers({("clinic.example", "A"): ["198.51.100.7"]}):
            self.assertEqual(r.names_in_use()[0], [])

    def test_a_dmarc_policy_that_could_not_be_read_is_looked_up_again(self):
        name, table = "_dmarc.clinic.example", {("_dmarc.clinic.example", "TXT"): None}
        r = run_for(self.ns, self.dir / "state")
        r.state.set(mail_records=[{"type": "TXT", "name": name, "value": "v=DMARC1; p=none"}])
        with self.answers(table):
            self.events(r.names_free)
            self.assertIsNone(r.state.get("dmarc_kept"))
            said = self.events(r.dns)
        self.assertIn(self.ns.S("steps.dns.dmarc_unknown", domain="clinic.example"), [e.get("message") for e in said])
        self.assertIn(name, [x["name"] for x in r.dns_records()])  # shown, with the condition above
        with self.answers({(name, "TXT"): ["v=DMARC1; p=reject"]}):
            self.events(r.dns)
        self.assertTrue(r.state.get("dmarc_kept"))
        self.assertNotIn(name, [x["name"] for x in r.dns_records()])

    def test_a_name_that_does_not_exist_is_free_and_only_silence_is_unknown(self):
        host = "clinic.example"
        with DnsServer() as srv, patch.dict(os.environ, {"BACKBAR_DNS_RESOLVERS": f"127.0.0.1:{srv.port}"}):
            tool = self.ns.dns_tool()
            for kind, want in (("nxdomain", []), ("nodata", []), ("wildcard", ["198.51.100.9"]),
                               ("servfail", None), ("refused", None), ("lame", None), ("timeout", None)):
                srv.kind = kind
                try:
                    got = self.ns.public_answers(tool, host, "A")
                except tool["Refused"]:
                    got = None
                self.assertEqual(got, want, kind)

    # --- one run at a time ------------------------------------------------------
    def test_a_second_run_waits_for_the_first_and_for_what_it_started(self):
        self.server_repo()
        self.git("remote", "add", "origin", "https://github.com/clinic/server.git")
        (self.repo / "scripts").mkdir(exist_ok=True)
        ready, child = os.pipe()
        # The first run is writing when it is killed, and its script goes on.
        first = os.fork()
        if first == 0:
            try:
                r = run_for(self.ns, self.dir / "state")
                with contextlib.redirect_stdout(io.StringIO()):
                    r.repo()
                r.state.set(writing=True)
                p = subprocess.Popen(["sleep", "60"], pass_fds=tuple(self.ns.LOCKS.values()))
                os.write(child, f"{p.pid}\n".encode())
                time.sleep(60)
            finally:
                os._exit(5)
        orphan = int(os.read(ready, 20))
        try:
            def refused():
                with self.assertRaises(self.ns.Stop) as e:
                    self.events(run_for(self.ns, self.dir / "state").repo)
                self.assertEqual(e.exception.code, "another-run")
                self.assertTrue(self.ns.State().get("writing"))  # the mark is the first run's
            refused()
            dry = run_for(self.ns, self.dir / "state")
            dry.dry = True
            self.assertEqual(self.events(dry.repo)[-1]["state"], "done")
            # What the first run records after the dry run began stays.
            path = self.ns.State().path
            Path(path).write_text(json.dumps({**json.loads(Path(path).read_text()), "server_id": 7}))
            with dry.writes():
                dry.state.set(bootstrapped=False)
            self.assertEqual({k: self.ns.State().get(k) for k in ("writing", "server_id", "bootstrapped")},
                             {"writing": True, "server_id": 7, "bootstrapped": None})
            os.kill(first, signal.SIGKILL)
            os.waitpid(first, 0)
            refused()
        finally:
            os.kill(orphan, signal.SIGKILL)
        for _ in range(100):
            try:
                self.events(run_for(self.ns, self.dir / "state").repo)
                break
            except self.ns.Stop:
                time.sleep(0.05)
        self.assertFalse(self.ns.State().get("writing"))
        held = self.ns.run_cmd(["python3", "-c", "import os, sys; os.fstat(int(sys.argv[1]))", str(next(iter(self.ns.LOCKS.values())))])
        self.assertEqual(held.returncode, 0, held.stderr)  # a program that new-server starts holds it too
        for key in ("core.fsmonitor", "maintenance.autoDetach"):  # git leaves nothing behind that holds it
            self.assertEqual(self.ns.git_out("config", key), "false")

    def test_a_file_with_other_bytes_is_written_back_as_it_was(self):
        f = self.dir / "alias.conf"
        f.write_bytes(b"# caf\xe9\n")
        self.ns.write_whole(str(f), f.read_text(encoding="utf-8", errors="surrogateescape") + "Host x\n")
        self.assertEqual(f.read_bytes(), b"# caf\xe9\nHost x\n")

    # --- a run that is ended hard ---------------------------------------------
    def test_a_run_killed_at_any_write_knows_its_own_files(self):
        self.server_repo()
        self.git("remote", "add", "origin", "https://github.com/clinic/server.git")
        (self.repo / "scripts").mkdir(exist_ok=True)
        values = {f"KEY_{n}": f"value-{n}" for n in range(3)}

        def write_all(kill_at):
            """The writes of several steps, ended without any clean-up after one of them."""
            r, n = run_for(self.ns, self.dir / "state"), itertools.count(1)
            real_set, real_whole = self.ns.Run.set_secret, self.ns.write_whole

            def die(fn):
                def wrapped(*a, **kw):
                    out = fn(*a, **kw)
                    if next(n) == kill_at:
                        os._exit(9)
                    return out
                return wrapped
            with patch.object(self.ns.Run, "set_secret", die(real_set)), patch.object(self.ns, "write_whole", die(real_whole)), \
                    contextlib.redirect_stdout(io.StringIO()):
                r.repo()
                with r.writes():
                    r.mail_relay()
                with r.writes():
                    for k, v in values.items():
                        r.set_secret(["auth"], k, v)
            os._exit(0)
        codes = []
        for kill_at in range(1, 5):
            pid = os.fork()
            if pid == 0:
                try:
                    write_all(kill_at)
                except BaseException:
                    import traceback
                    traceback.print_exc()
                finally:
                    os._exit(5)
            codes.append(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]))
            r = run_for(self.ns, self.dir / "state")
            self.assertEqual(bool(self.ns.State().get("writing")), codes[-1] == 9)
            before = {f: (self.repo / f).read_bytes() for f in r.dirty_files()}
            self.assertTrue(before)
            self.assertEqual(self.events(r.repo)[-1]["state"], "done")  # goes on
            self.assertEqual({f: (self.repo / f).read_bytes() for f in r.dirty_files()}, before)
            self.assertFalse(r.state.get("writing"))
        self.assertEqual(codes, [9, 9, 9, 0])
        # A change that a person makes after that is not new-server's.
        (self.repo / ".sops.yaml").write_text((self.repo / ".sops.yaml").read_text() + "# mine\n")
        r = run_for(self.ns, self.dir / "state")
        with self.assertRaises(self.ns.Stop) as stop:
            self.events(r.repo)
        text = " ".join(self.ns.stop_text(stop.exception, "scripts/new-server run"))
        self.assertIn("git add -- .sops.yaml && git commit", text)
        self.assertIn("git push origin main", text)
        self.assertIn("scripts/new-server run", text)

    def test_every_step_that_writes_is_marked_before_it_starts(self):
        source = (SERVER / "new-server").read_text().split("    def go(self):")[1].split("\n    def ")[0]
        for step in ("recovery_key", "mail_account", "mail_relay", "settings", "inventory", "aws", "backups", "provision"):
            calls = re.findall(rf"(.*)\n +self\.{step}\(\)", source)
            self.assertTrue(calls, step)
            for line in calls:
                self.assertIn("with self.writes():", line, step)

    def test_nothing_advises_undoing_a_change_that_may_hold_the_only_key(self):
        for f in (SERVER / "new-server-strings.yaml", SERVER / "new-server", SERVER / "provision.sh", SERVER / "setup.sh"):
            for ln in f.read_text().splitlines():
                self.assertIsNone(re.search(r"git (restore|stash|checkout --|reset --hard|clean)|undo them", ln), f"{f.name}: {ln}")

    # --- the computer's own SSH settings ----------------------------------------
    def test_the_ssh_settings_never_break_another_connection(self):
        ssh = self.dir / "ssh"
        (ssh / "backbar").mkdir(parents=True)
        conf, other = ssh / "backbar" / "old-server.conf", ssh / "backbar" / "mine.conf"
        earlier = (f"{self.ns.SSH_CONF_MARK} for old.example; it rewrites this file on each run.\nHost old-server\n"
                   "  HostName 192.0.2.7\n  AddKeysToAgent yes\n  IgnoreUnknown UseKeychain\n  UseKeychain yes\n")
        # One ssh that refuses UseKeychain, as on Linux and from Homebrew.
        plain_ssh = self.dir / "bin" / "ssh"
        plain_ssh.parent.mkdir()
        plain_ssh.write_text("#!/bin/sh\ncase \"$*\" in *UseKeychain*) exit 255 ;; esac\n")
        plain_ssh.chmod(0o755)
        with patch.dict(os.environ, {"NEW_SERVER_SSH_DIR": str(ssh)}):
            for platform, path in (("linux", os.environ["PATH"]), ("darwin", f"{plain_ssh.parent}:{os.environ['PATH']}")):
                conf.write_text(earlier)
                other.write_text("Host mine\n  UseKeychain yes\n")
                with patch.object(self.ns, "laptop_platform", lambda p=platform: p), patch.dict(os.environ, {"PATH": path}):
                    self.assertFalse(self.ns.ssh_knows_keychain())
                    self.ns.repair_ssh_conf()
                self.assertNotIn("Keychain", conf.read_text())
                self.assertIn("HostName 192.0.2.7", conf.read_text())
                self.assertIn("UseKeychain", other.read_text())  # not new-server's file
            other.unlink()
            # The person's own settings stay as they were, behind a link too, and
            # a run that is killed before the replacement leaves them whole.
            own = self.dir / "dotfiles-ssh-config"
            own.write_text("Host another.example.org\n  User me\n")
            own.chmod(0o600)
            (ssh / "config").symlink_to(own)
            r = run_for(self.ns, self.dir / "state")
            with patch.object(self.ns.Run, "key_path", lambda s, k: f"/keys/{k}"), \
                    patch.object(self.ns.os, "replace", side_effect=[None, KeyboardInterrupt]), self.assertRaises(KeyboardInterrupt):
                r.ssh_alias()
            self.assertEqual(own.read_text(), "Host another.example.org\n  User me\n")
            with patch.object(self.ns.Run, "key_path", lambda s, k: f"/keys/{k}"):
                self.events(r.ssh_alias)
            self.assertTrue((ssh / "config").is_symlink())
            self.assertTrue(own.read_text().endswith("\n\nHost another.example.org\n  User me\n"))
            self.assertEqual(own.stat().st_mode & 0o777, 0o600)
            for host in ("clinic-example", "old-server", "another.example.org"):
                for prog in {"/usr/bin/ssh", shutil.which("ssh")}:
                    p = subprocess.run([prog, "-T", "-F", str(ssh / "config"), "-G", host], capture_output=True, text=True)
                    self.assertEqual((p.returncode, p.stderr), (0, ""), (prog, host))

    def test_a_failed_sign_in_says_what_ssh_said(self):
        r = run_for(self.ns, self.dir / "state")
        for said, refused in (("root@192.0.2.10: Permission denied (publickey).", True),
                              ("terminating, 1 bad configuration options", False),
                              ("ssh: connect to host 192.0.2.10 port 22: Operation timed out", False), ("", False)):
            why = r.ssh_why(subprocess.CompletedProcess([], 255, "", f"a warning\n{said}\n" if said else ""), "root", "~/.ssh/k")
            self.assertEqual("refused the SSH sign-in" in why, refused, why)
            self.assertIn(said or "exit status 255", why)

    def test_no_text_says_to_remove_a_record_without_the_condition(self):
        text = (SERVER / "new-server-strings.yaml").read_text()
        for ln in text.splitlines():
            if re.search(r"(remove|delete)[^.]*(record|AAAA)", ln):
                self.assertIn("first check that no website or email service uses", ln)

    def test_every_string_is_given_its_placeholders(self):
        # A placeholder that the call leaves out would reach a person as {alias}.
        strings = json.loads((HERE / "scripts/server/new-server-strings.json").read_text())

        def keys(node):
            if isinstance(node, ast.IfExp):
                return keys(node.body) + keys(node.orelse)
            if isinstance(node, ast.Constant):
                return [node.value]
            if ast.unparse(node) == "code":  # names_free chooses between these two
                return ["dns-names-in-use", "dns-names-unknown"]
            # A key that ends in a variable stands for every string it can name.
            first = node.left if isinstance(node, ast.BinOp) else node.values[0] if isinstance(node, ast.JoinedStr) else None
            self.assertIsInstance(first, ast.Constant, ast.unparse(node))
            return [first.value.rstrip(".")]

        def text(key):
            node = strings
            for part in key.split("."):
                node = node[part]
            return json.dumps(node)
        calls = [c for c in ast.walk(ast.parse((HERE / "scripts/server/new-server").read_text()))
                 if isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id in ("S", "Stop")]
        self.assertGreater(len(calls), 200)
        for c in calls:
            for key in keys(c.args[0]):
                stop = c.func.id == "Stop"
                # stop_text fills these in for every stop, and in a reason that a stop carries.
                late = {"rerun", "command"} | ({"copy"} if key == "recovery-key-unconfirmed" else set())
                wanted = set(re.findall(r"\{(\w+)\}", text(f"stops.{key}" if stop else key)))
                self.assertEqual(wanted - late - {k.arg for k in c.keywords}, set(), f"line {c.lineno}: {key}")

    def test_every_step_that_can_be_shown_is_in_the_event_schema(self):
        # An assistant refuses an event that the schema does not allow.
        step = self.ns.events_schema()["oneOf"][0]["properties"]
        found = set()
        for c in ast.walk(ast.parse((HERE / "scripts/server/new-server").read_text())):
            if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and c.func.attr == "step" \
                    and not (isinstance(c.args[0], ast.Name) and c.args[0].id == "sid"):  # Run.step passes on what it is given
                for arg, allowed in zip(c.args, (step["step"]["enum"], step["state"]["enum"])):
                    for one in (arg.body, arg.orelse) if isinstance(arg, ast.IfExp) else (arg,):
                        self.assertIsInstance(one, ast.Constant, f"line {c.lineno}")
                        self.assertIn(one.value, allowed, f"line {c.lineno}")
                found.add(c.args[0].value)
        self.assertIn("mail-relay", found)

    def test_the_wording_uses_the_real_terms_and_names_no_platform(self):
        texts, plain = [], ("setup-laptop", "macOS")  # the command's name, and the system's

        def walk(node, path):
            for k, v in node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ():
                walk(v, f"{path}.{k}")
            if isinstance(node, str):
                self.assertNotRegex(node, r"\{names?\}", path)
                texts.append((path, node))
        walk(self.ns.STRINGS, "strings")
        for cmd in ("guide", "example"):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.ns.main([cmd])
            texts.append((cmd, out.getvalue()))
        # Every program that can speak to a person, on their computer or the server.
        files = [p for d in ("scripts/server", "ansible/roles") for p in sorted((HERE / d).rglob("*"))
                 if p.is_file() and (d == "scripts/server" or "files" in p.parts) and p.suffix in ("", ".sh", ".py")
                 and not p.name.startswith("test") and "__pycache__" not in p.parts]
        for name in ("vps-dns-arrival", "vps-release", "quarantine-plan.sh", "new-server", "preflight.sh"):
            self.assertIn(name, [p.name for p in files])
        for p in files:
            for n, ln in enumerate(p.read_text(errors="replace").splitlines(), 1):
                if not ln.lstrip().startswith("#"):
                    texts.append((f"{p.relative_to(HERE)}:{n}", ln.split("  # ")[0]))
        bad = re.compile(r"\bMac\b|\b(this|your|the) laptop\b|\[laptop\]|\blead(s|ing)? (only )?to\b|\bin Terminal\b|\bPress Enter\b")
        for path, text in texts:
            for word in plain:
                text = text.replace(word, "")
            self.assertIsNone(bad.search(text), f"{path}: {text[:200]}")
        for wrong in ("On a Mac, run", "this laptop", "leads only to", "lead to the server"):
            self.assertRegex(wrong, bad)

    # --- a corrected domain ------------------------------------------------------
    DERIVED = ("AUTH_PUBLIC_URL", "DEFAULT_REDIRECT", "TOTP_ISSUER")

    def settings_for(self, domain, stop_at=None):
        """One run's same_server() and settings() on what earlier runs left;
        stop_at is the setting whose writing is interrupted."""
        r = run_for(self.ns, self.dir / "state", domain=domain)
        if Path(r.state.path).exists():
            r.state.data = r.state.saved = json.loads(Path(r.state.path).read_text())
        r.alias = self.ns.alias_for(domain)
        r.same_server()
        write = r.set_secret

        def set_secret(where, key, value, *service):
            if key == stop_at:
                raise KeyboardInterrupt
            write(where, key, value, *service)
        with patch.object(r, "set_secret", set_secret):
            if stop_at:
                with self.assertRaises(KeyboardInterrupt):
                    self.events(r.settings)
            else:
                self.events(r.settings)
        auth = self.ns.sops_settings("secrets/apps/auth/.env.sops")
        return [auth.get(k) for k in self.DERIVED] + [self.ns.sops_settings("secrets/.env.sops").get("DOMAIN")]

    @staticmethod
    def derived(domain):
        return [f"https://auth.{domain}", f"https://{domain}", domain, domain]

    def fresh_settings(self):
        (self.repo / "docker-compose.yml").write_text("include:\n  - apps/auth/docker-compose.yml\n")
        (self.repo / "apps/auth/docker-compose.yml").write_text("services: {}\n")
        for d in ("scaffold", "scripts"):  # setup.sh asks for a server repository's root
            (self.repo / d).mkdir(exist_ok=True)
        shutil.rmtree(self.dir / "state", ignore_errors=True)
        shutil.rmtree(self.repo / "secrets", ignore_errors=True)

    def test_a_corrected_domain_replaces_what_the_mistyped_one_gave(self):
        cases = [("clinc.example", "clinic.example", k) for k in (None, *self.DERIVED, "DOMAIN")]
        for wrong, right, stop_at in (*cases, ("north-wing.example.org", "north.wing.example.org", None)):
            with self.subTest(wrong=wrong, stop_at=stop_at):
                self.fresh_settings()
                self.assertEqual(self.settings_for(wrong), self.derived(wrong))
                keys = self.ns.sops_settings("secrets/apps/auth/.env.sops")
                if stop_at:  # the corrected run stops part of the way, and is resumed
                    self.settings_for(right, stop_at)
                self.assertEqual(self.settings_for(right), self.derived(right))
                now = self.ns.sops_settings("secrets/apps/auth/.env.sops")
                self.assertEqual({k: v for k, v in now.items() if k not in self.DERIVED},
                                 {k: v for k, v in keys.items() if k not in self.DERIVED})

    def test_a_third_domain_replaces_what_both_earlier_ones_gave(self):
        for stop_at, last in itertools.product((*self.DERIVED[1:], "DOMAIN"), ("north.example", "clinc.example")):
            with self.subTest(stop_at=stop_at, last=last):
                self.fresh_settings()
                self.settings_for("clinc.example")
                self.settings_for("clinic.example", stop_at)
                self.settings_for(last, stop_at if last == "north.example" else None)
                self.assertEqual(self.settings_for(last), self.derived(last))
                self.assertEqual(json.loads((self.dir / "state/state.json").read_text())["settings_domains"], [])

    def test_a_failed_read_of_the_domain_stops_before_any_setting_changes(self):
        self.fresh_settings()
        self.settings_for("clinc.example")
        r, real = run_for(self.ns, self.dir / "state", domain="clinic.example"), self.ns.run_cmd

        def run_cmd(argv, **kw):
            if argv[0] == "sops" and argv[-1].endswith("secrets/.env.sops"):
                return subprocess.CompletedProcess(argv, 1, "", "failed")
            return real(argv, **kw)
        with patch.object(self.ns, "run_cmd", run_cmd), self.assertRaises(self.ns.Stop) as stop:
            r.settings()
        self.assertEqual((stop.exception.code, stop.exception.kw["problems"]), ("inventory-invalid", "secrets/.env.sops"))
        self.assertEqual(self.settings_for("clinic.example"), self.derived("clinic.example"))

    def test_a_first_run_that_stopped_early_leaves_a_domain_that_can_be_corrected(self):
        for stop_at in ("DEFAULT_REDIRECT", "TOTP_ISSUER"):
            self.fresh_settings()
            self.settings_for("clinc.example", stop_at)
            self.assertEqual(self.settings_for("clinic.example"), self.derived("clinic.example"))

    def test_an_owners_own_value_survives_a_corrected_domain(self):
        own = {"AUTH_PUBLIC_URL": "https://sign-in.clinc.example", "DEFAULT_REDIRECT": "https://clinc.example/staff",
               "TOTP_ISSUER": "The Clinic"}
        for key, value in own.items():
            self.fresh_settings()
            self.settings_for("clinc.example")
            run_for(self.ns, self.dir / "state").set_secret(["auth"], key, value)
            want = dict(zip(self.DERIVED + ("DOMAIN",), self.derived("clinic.example")), **{key: value})
            self.assertEqual(self.settings_for("clinic.example"), list(want.values()))
            self.assertEqual(self.settings_for("clinic.example"), list(want.values()))

    # --- one server's progress ---------------------------------------------------
    def test_what_is_recorded_is_about_one_alias_and_one_address(self):
        done = {"bootstrapped": True, "root_access": True, "provisioned": True, "deploy_started": True, "recovery_confirmed": True}
        for alias, ip, domain, kept in (("clinic-example", "192.0.2.10", "clinic.example", True),
                                        ("clinic-example", "192.0.2.11", "clinic.example", False),
                                        ("clinic-example", "192.0.2.10", "clinic-example", False),
                                        ("other-example", "192.0.2.10", "other.example", False)):
            s = empty_state(self.ns, self.dir / "state")
            s.bind("clinic-example", "192.0.2.10", "clinic.example")
            s.set(**done)
            s.bind(alias, ip, domain, save=False)  # a dry run records nothing
            self.assertTrue(json.loads(Path(s.path).read_text())["bootstrapped"])
            s.data = s.saved
            s.bind(alias, ip, domain)
            for data in (s.data, json.loads(Path(s.path).read_text())):
                self.assertEqual([bool(data.get(k)) for k in done], [kept] * 4 + [True])

    def test_a_domain_with_the_same_alias_has_its_own_names_looked_up(self):
        old, new = "north-wing.example.org", "north.wing.example.org"
        for left in ({}, {"root_access": True, "login_account": "ubuntu"}, {"bootstrapped": True}):
            r = run_for(self.ns, self.dir / "state", domain=old)
            r.alias, r.interactive = self.ns.alias_for(old), False
            r.same_server()
            with self.answers({}):
                self.events(r.names_free)
            r.state.set(**left)
            r.v["domain"] = new
            self.assertEqual(self.ns.alias_for(new), r.alias)
            r.same_server()  # nothing was bought, so a corrected domain goes on
            with self.answers({(new, "A"): ["198.51.100.7"]}), self.assertRaises(self.ns.Stop) as stop:
                r.names_free()
            self.assertEqual(stop.exception.code, "dns-names-in-use")
            self.assertFalse({"dns_checked", *left} & set(r.state.data))
            with self.answers({}):
                self.events(r.names_free)  # free names, and the run goes on

    def test_a_corrected_domain_never_buys_a_second_server(self):
        names = (("wrong.example", "right.example"), ("north-wing.example.org", "north.wing.example.org"))
        for (wrong, right), (status, stops) in itertools.product(names, (
                (None, True), ("answered 404 not_found", False), ("answered 503", True))):
            r = run_for(self.ns, self.dir / "state", server="hetzner", hetzner_token_file="t", domain=right)
            r.alias = self.ns.alias_for(right)
            r.state.set(alias=self.ns.alias_for(wrong), domain=wrong, server_id=42, server_ip="192.0.2.42", bootstrapped=True,
                        dns_checked=True)

            def call(api, method, path, *a, status=status):
                self.assertEqual((method, path), ("GET", "/servers/42"))
                if status:
                    raise self.ns.Stop("hetzner-refused", why=f"GET /servers/42 {status} ")
                return {}
            with patch.object(self.ns.Hetzner, "__init__", lambda *a: None), patch.object(self.ns.Hetzner, "call", call):
                if not stops:
                    r.same_server()
                    self.assertEqual([r.state.get(k) for k in ("server_id", "bootstrapped", "dns_checked", "alias", "domain")],
                                     [None, None, None, r.alias, right])
                    continue
                with self.assertRaises(self.ns.Stop) as stop:
                    r.same_server()
            self.assertEqual(stop.exception.code, "server-has-another-name")
            text = " ".join(self.ns.stop_text(stop.exception, "RERUN"))
            self.assertIn(f"at 192.0.2.42, for {wrong}, and the domain in the answers is now {right}.", text)
            self.assertIn("put its domain back", text)
            self.assertEqual(r.state.get("server_id"), 42)

    def test_a_server_of_this_repository_is_found_whatever_the_domain_is_now(self):
        # A published run stopped between the purchase and the settings, so
        # nothing in the repository says which domain the server was made for.
        def server(alias):
            return {"id": 42, "labels": {"backbar-server": "1", "backbar-alias": alias}, "public_net": {"ipv4": {"ip": "192.0.2.42"}}}
        inventory = self.repo / "ansible/inventory.yml"
        inventory.parent.mkdir(exist_ok=True)
        for known, alias, gone, dry in itertools.product(("state", "inventory"), ("wrong-example", "right-example"),
                                                         (False, True), (False, True)):
            with self.subTest(known=known, alias=alias, gone=gone, dry=dry):
                self.fresh_settings()
                r = run_for(self.ns, self.dir / "state", server="hetzner", hetzner_token_file="t", domain="right.example")
                r.dry, r.alias = dry, "right-example"
                inventory.write_text("all: {children: {servers: {hosts: {}}}}\n")
                if known == "state":
                    r.state.set(server_id=42, server_ip="192.0.2.42")
                else:
                    inventory.write_text("all: {children: {servers: {hosts: {%s: {}}}}}\n" % alias)

                def call(api, method, path, *a, alias=alias, gone=gone):
                    self.assertEqual(method, "GET")
                    if path.startswith("/servers/"):
                        if gone:
                            raise self.ns.Stop("hetzner-refused", why="GET /servers/42 answered 404 (not found)", alias="")
                        return {"server": server(alias)}
                    return {"servers": [server(alias)] if not gone and path.endswith(alias) else []}
                with patch.object(self.ns.Hetzner, "__init__", lambda *a: None), patch.object(self.ns.Hetzner, "call", call):
                    if gone or alias == "right-example":
                        r.same_server()
                        self.events(r.hetzner_ready)
                        continue
                    with self.assertRaises(self.ns.Stop) as stop:
                        r.same_server()
                        r.hetzner_ready()
                self.assertEqual(stop.exception.code, "server-has-another-name")
                text = " ".join(self.ns.stop_text(stop.exception, "RERUN"))
                self.assertIn("server 42 at Hetzner, at 192.0.2.42, for the domain that gave the alias wrong-example", text)
                self.assertIn("This run has not created a server.", text)

    def test_the_label_settles_a_domain_that_the_settings_have_wrong(self):
        # A published run bought a server for the corrected domain, and stopped
        # while the settings still held the earlier one.
        def server(alias):
            return {"server": {"id": 42, "labels": {"backbar-server": "1", "backbar-alias": alias} if alias else {}}}
        refused = self.ns.Stop("hetzner-refused", why="GET /servers/42 answered 503 (busy)", alias="")
        ours, theirs = "clinic-example", "wrong-example"
        for alias, label, dry, code in ((None, ours, False, None), (None, ours, True, None), (ours, ours, False, None),
                                        (None, theirs, False, "server-has-another-name"), (None, None, False, "server-without-labels"),
                                        (None, "third-example", False, "server-has-another-name"), (None, refused, False, "hetzner-refused")):
            with self.subTest(alias=alias, label=str(label), dry=dry):
                r = run_for(self.ns, self.dir / "state", server="hetzner", hetzner_token_file="t")
                r.dry = dry
                r.state.data = {"server_id": 42, "server_ip": "192.0.2.42", "address": "192.0.2.42",
                                **({"alias": alias} if alias else {})}

                def call(api, method, path, *a, label=label):
                    if isinstance(label, Exception):
                        raise label
                    return server(label)
                with patch.object(self.ns.Hetzner, "__init__", lambda *a: None), patch.object(self.ns.Hetzner, "call", call), \
                        patch.object(self.ns, "sops_settings", lambda *a, **k: {"DOMAIN": "wrong.example"}):
                    if code is None:
                        r.same_server()
                        self.assertEqual((r.state.get("domain"), r.state.get("server_id"), bool(r.state.get("dns_checked"))),
                                         ("clinic.example", 42, False))
                        continue
                    with self.assertRaises(self.ns.Stop) as stop:
                        r.same_server()
                self.assertEqual(stop.exception.code, code)
                if label == "third-example":
                    self.assertIn("third-example", stop.exception.kw["old"])
                elif code == "server-has-another-name":
                    self.assertEqual(stop.exception.kw["old"], "wrong.example")

    def test_the_domain_put_back_goes_on_with_the_same_server(self):
        # As the stop advises. The state is one that a published release left,
        # or one in which an earlier stop has already saved the wrong domain.
        srv = {"id": 42, "labels": {"backbar-server": "1", "backbar-alias": "right-example"}, "public_net": {"ipv4": {"ip": "192.0.2.42"}}, "status": "running"}

        def call(api, method, path, *a):
            self.assertEqual(method, "GET")
            return {"server": srv} if path.startswith("/servers/") else {"servers": [srv] if path.endswith("right-example") else []}
        left = {"server_id": 42, "server_ip": "192.0.2.42", "bootstrapped": True}
        for state in (left, {**left, "domain": "wrong.example", "alias": "wrong-example"}):
            self.fresh_settings()
            (self.repo / "ansible/inventory.yml").unlink(missing_ok=True)

            def run(domain):
                r = run_for(self.ns, self.dir / "state", server="hetzner", hetzner_token_file="t", domain=domain, location="hel1", type="cpx12")
                r.alias = self.ns.alias_for(domain)
                if self.go_on:
                    r.state.data = r.state.saved = json.loads(Path(r.state.path).read_text())
                else:
                    r.state.set(**state)
                self.go_on = True
                r.same_server()
                self.events(r.hetzner_ready)
                self.events(r.server)
                return r
            self.go_on = False
            with patch.object(self.ns.Hetzner, "__init__", lambda *a: None), patch.object(self.ns.Hetzner, "call", call):
                if "domain" not in state:
                    for _ in range(2):  # a second try changes nothing
                        with self.assertRaises(self.ns.Stop) as stop:
                            run("wrong.example")
                        self.assertEqual(stop.exception.code, "server-has-another-name")
                        self.assertIn("right-example", stop.exception.kw["old"])
                r = run("right.example")
            self.assertEqual([r.state.get(k) for k in ("domain", "alias", "server_id", "bootstrapped")],
                             ["right.example", "right-example", 42, True])

    def test_a_recorded_server_without_its_labels_is_not_bought_again(self):
        for labels, recorded in itertools.product(({}, {"backbar-alias": "clinic-example"}, {"backbar-server": "1"}),
                                                  ({}, {"domain": "clinic.example", "alias": "clinic-example"})):
            with self.subTest(labels=labels, recorded=recorded):
                self.fresh_settings()
                r = run_for(self.ns, self.dir / "state", server="hetzner", hetzner_token_file="t")
                r.state.set(server_id=42, **recorded)
                answer = {"server": {"id": 42, "labels": labels}, "servers": []}
                with patch.object(self.ns.Hetzner, "__init__", lambda *a: None), \
                        patch.object(self.ns.Hetzner, "call", lambda *a, answer=answer: answer), self.assertRaises(self.ns.Stop) as stop:
                    r.same_server()
                    r.hetzner_ready()
                self.assertEqual(stop.exception.code, "server-without-labels")
                self.assertIn("backbar-alias=clinic-example", self.ns.stop_text(stop.exception, "RERUN")[1])

    def test_a_purchase_whose_answer_was_lost_is_found_under_the_next_domain(self):
        self.fresh_settings()
        (self.repo / "ansible/inventory.yml").unlink(missing_ok=True)
        made = []

        def call(api, method, path, body=None):
            if method == "POST" and path == "/servers":
                made.append({"id": 42, "labels": body["labels"], "public_net": {"ipv4": None}})
                raise self.ns.Stop("hetzner-refused", why="POST /servers had no answer", alias="")
            if path.startswith("/ssh_keys"):
                return {"ssh_keys": [{"id": 1}]}
            return {"servers": [m for m in made if path.endswith(m["labels"]["backbar-alias"])]}

        def run(domain):
            r = run_for(self.ns, self.dir / "state", server="hetzner", hetzner_token_file="t", domain=domain, location="hel1", type="cpx12")
            r.alias = self.ns.alias_for(domain)
            if made:
                r.state.data = r.state.saved = json.loads(Path(r.state.path).read_text())
            r.same_server()
            self.events(r.hetzner_ready)
            with patch.object(r, "pub_of", lambda role: "ssh-ed25519 AAAA admin"):
                self.events(r.server)
        with patch.object(self.ns.Hetzner, "__init__", lambda *a: None), patch.object(self.ns.Hetzner, "call", call):
            for domain, code in (("wrong.example", "hetzner-refused"), ("right.example", "server-has-another-name"),
                                 ("right.example", "server-has-another-name")):
                with self.assertRaises(self.ns.Stop) as stop:
                    run(domain)
                self.assertEqual(stop.exception.code, code)
        self.assertEqual(len(made), 1)
        # The server has no public IPv4 address, which the message says.
        self.assertIn("at an IP address that new-server has not recorded", self.ns.stop_text(stop.exception, "RERUN")[0])

    def test_a_server_without_a_public_ipv4_address_stops_with_a_message(self):
        srv = {"id": 42, "status": "running", "labels": {"backbar-server": "1", "backbar-alias": "clinic-example"}}
        for net in ({}, {"public_net": None}, {"public_net": {"ipv4": None}}):
            self.fresh_settings()
            r = run_for(self.ns, self.dir / "state", server="hetzner", hetzner_token_file="t", location="hel1", type="cpx12")
            answer = {"servers": [srv], "server": {**srv, **net}}
            with patch.object(self.ns.Hetzner, "__init__", lambda *a: None), \
                    patch.object(self.ns.Hetzner, "call", lambda *a, answer=answer: answer), self.assertRaises(self.ns.Stop) as stop:
                self.events(r.server)
            self.assertEqual(stop.exception.code, "server-without-ipv4")

    def test_another_domains_server_gets_an_alarm_of_its_own(self):
        path = self.repo / "ansible/inventory.yml"
        path.parent.mkdir(exist_ok=True)
        entry = {"notify_heartbeat_cloudwatch": True, "notify_heartbeat_region": "ap-southeast-2", "notify_heartbeat_server": "wrong-example",
                 "log_export_s3_uri": "s3://wrong-example-logs/logs", "deploy_two_signature": True, "trim_apply": True, "notify_deadman_url": "https://ping.example/1",
                 "availability_fetch_enabled": True, "deploy_push_trigger_url": "https://ntfy.wrong.example/t"}
        path.write_text(json.dumps({"all": {"children": {"servers": {"hosts": {"wrong-example": entry}}}}}))
        r = run_for(self.ns, self.dir / "state")
        self.assertEqual(r.inventory_source()[2], {"log_export_s3_uri": "s3://wrong-example-logs/logs", "deploy_two_signature": True,
                                                   "notify_heartbeat_region": "eu-north-1"})
        with patch.object(r, "inventory_vars", lambda: {}):
            said = self.events(r.inventory)
        self.assertIn("availability_fetch_enabled, deploy_push_trigger_url, notify_deadman_url, trim_apply", str(said))
        self.assertNotIn("notify_heartbeat", str(said))
        ran = []
        with patch.object(self.ns, "sops_settings", lambda *a, **k: {"AWS_SECRET_ACCESS_KEY": "x", "log_export_aws_access_key_id": "x"}), \
                patch.object(self.ns, "run_cmd", lambda argv, **k: ran.append(argv) or subprocess.CompletedProcess(argv, 0, "", "")), \
                patch.object(r, "early_alerts"), patch.object(r, "amazon_ses"):
            self.events(r.aws)
        self.assertEqual([a[2:5] for a in ran], [["enable", "--server", "clinic-example"]])
        # The same alias keeps every one of them.
        path.write_text(json.dumps({"all": {"children": {"servers": {"hosts": {"clinic-example": entry}}}}}))
        self.assertEqual(r.inventory_source()[2], entry)

    def test_a_refusal_while_looking_for_an_earlier_server_stops_the_run(self):
        self.fresh_settings()
        r = run_for(self.ns, self.dir / "state", server="hetzner", hetzner_token_file="t")
        r.state.set(server_id=42)

        def call(api, method, path, *a):
            if path.startswith("/servers/"):
                raise self.ns.Stop("hetzner-refused", why="GET /servers/42 answered 503 (busy)", alias="")
            return {"servers": []}
        with patch.object(self.ns.Hetzner, "__init__", lambda *a: None), patch.object(self.ns.Hetzner, "call", call), \
                self.assertRaises(self.ns.Stop) as stop:
            r.hetzner_ready()
        self.assertEqual((stop.exception.code, stop.exception.kw["alias"]), ("hetzner-refused", "clinic-example"))

    def test_progress_comes_back_with_its_domain(self):
        s = empty_state(self.ns, self.dir / "state")
        s.bind("a-example", "192.0.2.10", "a.example")
        s.set(bootstrapped=True, dns_checked=True, dmarc_kept=True, email_from="codes@a.example", server_alert=True)
        s.bind("b-example", "192.0.2.10", "b.example")
        self.assertFalse({"bootstrapped", "dns_checked", "dmarc_kept", "email_from", "server_alert"} & set(s.data))
        s.set(root_access=True)
        s.bind("a-example", "192.0.2.10", "a.example", save=False)  # a dry run changes nothing
        self.assertTrue(json.loads(Path(s.path).read_text())["root_access"])
        s.data = s.saved
        s.bind("a-example", "192.0.2.10", "a.example")
        now = json.loads(Path(s.path).read_text())
        self.assertEqual([now.get(k) for k in ("bootstrapped", "dmarc_kept", "email_from", "root_access", "dns_checked")],
                         [True, True, "codes@a.example", None, False])
        self.assertEqual(list(now["set_aside"]), ["b.example"])
        s.bind("b-example", "192.0.2.11", "b.example")  # another address is another server
        self.assertIsNone(s.get("root_access"))

    def test_a_check_that_nobody_has_answered_is_still_open_when_a_domain_returns(self):
        s = empty_state(self.ns, self.dir / "state")
        s.set(domain="a.example", alias="a-example", bootstrapped=True, dns_checked=False)
        s.bind("b-example", "192.0.2.10", "b.example")
        s.bind("a-example", "192.0.2.10", "a.example")
        self.assertIs(s.get("dns_checked"), False)

    def test_a_corrected_domain_keeps_the_inventorys_other_settings(self):
        path = self.repo / "ansible/inventory.yml"
        path.parent.mkdir(exist_ok=True)
        entry = "{custom_setting: 7, ansible_host: 192.0.2.99}"
        for hosts, kept in ((f"wrong-example: {entry}", 7), (f"wrong-example: {entry}, other: {{}}", None),
                            (f"wrong-example: {entry}, clinic-example: {{custom_setting: 8}}", 8), ("", None)):
            path.write_text("all: {children: {servers: {hosts: {%s}}}}\n" % hosts)
            keep = run_for(self.ns, self.dir / "state").inventory_source()[2]
            self.assertEqual((keep.get("custom_setting"), "ansible_host" in keep), (kept, False), hosts)

    def test_a_new_server_gets_the_go_engine_and_an_existing_one_keeps_its_own(self):
        path = self.repo / "ansible/inventory.yml"
        path.parent.mkdir(exist_ok=True)

        def engine_after(hosts, **state):
            path.unlink(missing_ok=True)
            if hosts is not None:
                path.write_text("all: {children: {servers: {hosts: {%s}}}}\n" % hosts)
            shutil.rmtree(self.dir / "state", True)
            r = run_for(self.ns, self.dir / "state")
            r.state.set(**state)
            with patch.object(self.ns.Run, "inventory_vars", lambda s: {"ansible_host": "192.0.2.10"}):
                for _ in range(2):  # the second run finds what the first one wrote
                    r.inventory()
            entry = self.ns.Run.inventory_hosts()["clinic-example"]
            # Alerts go to a phone on a new server only.
            self.assertEqual(entry.get("notify_phone_titles"), None if hosts or state else True, hosts)
            return entry.get("deploy_engine")
        for hosts in (None, ""):
            self.assertEqual(engine_after(hosts), "deployd", hosts)
        for hosts, want in (("clinic-example: {custom_setting: 7}", None), ("clinic-example: ", None),
                            ("clinic-example: {deploy_engine: shell}", "shell"), ("clinic-example: {deploy_engine: deployd}", "deployd"),
                            # A corrected domain moves the one entry, and what new-server wrote into it.
                            ("wrong-example: {custom_setting: 7}", None), ("wrong-example: {deploy_engine: deployd}", "deployd")):
            self.assertEqual(engine_after(hosts), want, hosts)
        self.assertIsNone(engine_after(None, bootstrapped=True))

    def test_a_published_state_takes_its_domain_from_the_settings(self):
        # A published release recorded neither the domain nor the alias.
        old = {"server_id": 42, "server_ip": "192.0.2.42", "bootstrapped": True}
        dev = {**old, "alias": "wrong-example"}  # a development version left out the domain
        for left, now, dry in itertools.product((old, dev), ("wrong.example", "right.example"), (False, True)):
            with self.subTest(left=left, now=now, dry=dry):
                self.fresh_settings()
                r = run_for(self.ns, self.dir / "state", server="hetzner", hetzner_token_file="t", domain=now)
                r.dry, r.alias, r.interactive = dry, self.ns.alias_for(now), False
                r.set_secret(["--root"], "DOMAIN", "wrong.example")
                r.state.set(**left)
                bought = {"server": {"id": 42, "labels": {"backbar-server": "1", "backbar-alias": "wrong-example"}}}
                with patch.object(self.ns.Hetzner, "__init__", lambda *a: None), \
                        patch.object(self.ns.Hetzner, "call", lambda *a, bought=bought: bought):
                    if now == "right.example":
                        with self.assertRaises(self.ns.Stop) as stop:
                            r.same_server()
                        self.assertEqual((stop.exception.code, stop.exception.kw["old"]),
                                         ("server-has-another-name", "wrong.example"))
                    else:
                        r.same_server()
                        with patch.object(r, "names_in_use", side_effect=AssertionError("looked up again")):
                            r.names_free()
                if dry:
                    self.assertEqual(json.loads(Path(r.state.path).read_text()), left)

    def test_a_bootstrapped_state_without_any_domain_has_its_hostnames_looked_up(self):
        for left in ({"bootstrapped": True}, {"bootstrapped": True, "alias": "clinic-example"}):
            self.fresh_settings()
            r = run_for(self.ns, self.dir / "state")
            r.interactive = False
            r.state.set(**left)
            for _ in range(2):  # the second run has the domain, and still no answer
                r.same_server()
                with self.answers({("clinic.example", "A"): ["198.51.100.7"]}), self.assertRaises(self.ns.Stop) as stop:
                    r.names_free()
                self.assertEqual(stop.exception.code, "dns-names-in-use")
            self.assertTrue(r.state.get("bootstrapped"))
            with self.answers({}):
                self.events(r.names_free)
            self.assertTrue(r.state.get("dns_checked"))

    def test_a_root_password_is_used_only_after_the_fingerprint_is_confirmed(self):
        known = self.dir / "known_hosts"
        pubs = []
        for kind in ("rsa", "ed25519"):
            subprocess.run(["ssh-keygen", "-q", "-t", kind, "-N", "", "-f", str(self.dir / kind)], check=True)
            pubs.append(" ".join((self.dir / f"{kind}.pub").read_text().split()[:2]))
        fp = self.ns.sha256_fingerprint(pubs[1])

        def fresh(**kw):
            known.write_text("".join(f"192.0.2.10 {p}\n" for p in pubs) + f"192.0.2.99 {pubs[0]}\n")
            r = run_for(self.ns, self.dir / "state", root_login="password", **{"host_key_fingerprint": "", **kw})
            r.known_hosts_file, r.interactive, r.said = lambda: str(known), True, []
            r.out.say = r.said.append
            return r
        for typed in ("", "yes", EOFError):
            r = fresh()
            with patch("builtins.input", side_effect=[typed]), self.assertRaises(self.ns.Stop) as stop:
                r.root_access()
            self.assertEqual(stop.exception.code, "host-key-unconfirmed")
        r = fresh()
        r.interactive = False
        with self.assertRaises(self.ns.Stop) as stop:
            r.root_access()
        self.assertEqual(stop.exception.code, "host-key-unconfirmed")
        r = fresh()
        with patch("builtins.input", side_effect=["same"]):
            self.events(r.root_access)
            self.events(r.root_access)  # asked once
        self.assertIn(fp, r.said[0])
        self.assertIn("ssh_host_ed25519_key.pub", r.said[0])
        self.assertEqual(known.read_text().splitlines(), [f"192.0.2.99 {pubs[0]}", f"192.0.2.10 {pubs[1]}"])
        self.events(fresh(host_key_fingerprint=fp).root_access)  # host_key() has compared it

    def test_route_53_is_offered_only_when_it_serves_the_domain(self):
        replies = {"list-hosted-zones-by-name": {"HostedZones": [{"Id": "/hostedzone/Z1", "Name": "clinic.example."}]},
                   "get-hosted-zone": {"DelegationSet": {"NameServers": ["ns-2.example.", "ns-1.example"]}}}

        def aws(argv, **kw):
            return subprocess.CompletedProcess(argv, 0, json.dumps(replies[argv[2]]), "")
        v = {"domain": "clinic.example", "aws_profile": "clinic"}
        with patch.object(self.ns, "run_cmd", aws), patch.object(self.ns.shutil, "which", lambda n: "/bin/true"):
            with self.answers({("clinic.example", "NS"): ["ns-1.example", "ns-2.example"]}):
                self.assertTrue(self.ns.route53_serves(v))
                self.assertFalse(self.ns.route53_serves({**v, "aws_profile": ""}))
            for ns_records in (["ns.other.example"], [], None):
                with self.answers({("clinic.example", "NS"): ns_records}):
                    self.assertFalse(self.ns.route53_serves(v))
            replies["list-hosted-zones-by-name"] = {"HostedZones": [{"Id": "Z", "Name": "other.example."}]}
            self.assertFalse(self.ns.route53_serves(v))

    def test_missing_records_are_shown_and_do_not_stop(self):
        r = run_for(self.ns, self.dir / "state")
        r.state.set(mail_records=[{"type": "MX", "name": "mail.clinic.example", "value": "10 feedback"}])
        with self.answers({}):
            events = self.events(r.dns)
        self.assertEqual([x["type"] for x in events[0]["records"]], ["A", "MX"])
        self.assertIn("--skip-dns-check", r.provision_args())

    def test_a_route_53_refusal_shows_the_records_instead(self):
        r = run_for(self.ns, self.dir / "state", dns="route53")
        refused = subprocess.CompletedProcess([], 1, "", "no hosted zone")
        with self.answers({}), patch.object(self.ns, "run_cmd", return_value=refused):
            events = self.events(r.dns)
        self.assertEqual([e["state"] for e in events], ["warn", "warn"])
        self.assertTrue(events[1]["records"])

    STEPS = ("answers", "repo", "tools", "sign_in_has_an_app", "backups_ready", "aws_profile_ready", "hetzner_ready", "names_free",
             "signing", "age_key", "recovery_key", "mail_account", "mail_relay", "ssh_keys", "server", "host_key", "root_access",
             "ssh_alias", "settings", "inventory", "aws", "backups", "sign_in_ready", "check_inventory", "hosts", "commit", "dns")

    def finish(self, r, table, names="done", curl=0, status="302", push=None):
        """A whole run whose steps before provision.sh have nothing to do."""
        for name in self.STEPS:
            setattr(r, name, lambda: None)
        r.check_existing_settings = r.github = lambda *a: None
        r.push = push or (lambda: None)
        (self.dir / "provision.sh").write_text(
            f"echo ran >> '{self.dir}/ran'; echo '== 8/11 First deploy =='; echo '  names: {names}'\n")
        r.scaffold = lambda name: str(self.dir / name)
        real, self.curls = self.ns.run_cmd, []

        def run_cmd(argv, **kw):
            if argv[0] != "curl":
                return real(argv, **kw)
            self.curls.append(argv)
            return subprocess.CompletedProcess(argv, curl, status, "")
        with self.answers(table), patch.object(self.ns, "run_cmd", run_cmd):
            events = self.events(r.go)
        return events

    def ran(self):
        path = self.dir / "ran"
        return len(path.read_text().split()) if path.exists() else 0

    def test_a_site_is_ready_only_with_its_dns_and_a_trusted_certificate(self):
        host, ip, ip6 = "clinic.example", "192.0.2.10", "2001:db8::10"
        for table, names, curl, ready in (
                ({}, "waiting", 0, False), ({(host, "A"): [ip]}, "done", 60, False), ({(host, "A"): [ip]}, "done", 0, True),
                ({}, "done", 0, False),  # the server's own word is not enough
                ({(host, "A"): [ip], (host, "AAAA"): [ip6]}, f"done {ip6}", 0, True),
                ({(host, "A"): [ip], (host, "AAAA"): [ip6]}, "done", 0, False)):
            r = run_for(self.ns, self.dir / "state")
            r.state.bind(r.alias, r.ip, host)
            self.finish(r, table, names, curl)
            self.assertEqual(r.pending == [], ready, (table, names, curl))
            self.assertEqual(r.state.get("sites_pending"), not ready)
        self.assertIn("-q", self.curls[0] if self.curls else ["-q"])
        # A later run looks again, and repeats no stage.
        r = run_for(self.ns, self.dir / "state")
        r.state.bind(r.alias, r.ip, host)
        self.finish(r, {}, "waiting")
        ran = self.ran()
        self.finish(r, {})
        self.assertTrue(r.pending)
        self.finish(r, {(host, "A"): [ip]})
        self.assertEqual((r.pending, r.state.get("sites_pending")), ([], False))
        self.assertEqual(self.ran(), ran)
        self.finish(r, {(host, "A"): [ip]})  # and the run after that is an ordinary one
        self.assertEqual(self.ran(), ran + 1)

    def test_a_last_push_that_stops_is_made_by_the_next_run(self):
        r = run_for(self.ns, self.dir / "state")
        r.state.bind(r.alias, r.ip, "clinic.example")
        pushes = []

        def push(fail_at):
            def one():
                pushes.append(1)
                if len(pushes) == fail_at:
                    raise self.ns.Stop("github-refused", why="refused", fix="")
            return one
        with self.assertRaises(self.ns.Stop):
            self.finish(r, {}, "waiting", push=push(2))
        self.assertFalse(r.state.get("sites_pending"))
        for stops, pushed in ((True, 4), (False, 6), (False, 6)):  # the last run takes the shortcut
            if stops:
                with self.assertRaises(self.ns.Stop):
                    self.finish(r, {}, "waiting", push=push(4))
            else:
                self.finish(r, {}, "waiting", push=push(0))
            self.assertEqual(len(pushes), pushed)
        self.assertEqual(self.ran(), 3)

    def test_changed_answers_take_a_whole_run(self):
        """And a whole run that then stops leaves no shortcut behind."""
        r = run_for(self.ns, self.dir / "state")
        r.state.bind(r.alias, r.ip, "clinic.example")
        r.answers_id = "first"
        self.finish(r, {}, "waiting")
        r.answers_id = "corrected"
        self.finish(r, {}, "waiting")
        self.assertEqual(self.ran(), 2)
        self.finish(r, {}, "waiting")
        self.assertEqual(self.ran(), 2)
        # Other answers whose first push stops, and then the earlier ones again.
        def refused():
            raise self.ns.Stop("github-refused", why="refused", fix="")
        r.answers_id = "other"
        with self.assertRaises(self.ns.Stop):
            self.finish(r, {}, "waiting", push=refused)
        self.assertEqual(self.ran(), 2)
        r.answers_id, pushes = "corrected", []
        self.finish(r, {}, "waiting", push=lambda: pushes.append(1))
        self.assertEqual((self.ran(), len(pushes)), (3, 2))
        ids = set()
        for email in ("a@clinic.example", "b@clinic.example", "a@clinic.example"):
            r = run_for(self.ns, self.dir / "state")
            r.args.answers = None
            with patch.object(self.ns, "resolve", lambda *a, email=email: ({"domain": "clinic.example", "owner_email": email}, [], [])), \
                    patch.object(self.ns, "flag_values", lambda a: {}), patch.object(self.ns, "hosting_record_missing", lambda v: False):
                r.answers()
            ids.add(r.answers_id)
        self.assertEqual(len(ids), 2)

    def test_a_fault_is_not_called_a_certificate_problem(self):
        arrived = {("clinic.example", "A"): ["192.0.2.10"]}
        for curl, status, says in ((0, "502", "HTTP status 502"), (7, "000", "request failed, curl exit 7"), (28, "000", "request failed, curl exit 28"),
                                   (35, "000", "certificate yet, curl exit 35"), (60, "000", "certificate yet, curl exit 60"), (0, "404", ""), (0, "302", "")):
            r = run_for(self.ns, self.dir / "state")
            r.state.bind(r.alias, r.ip, "clinic.example")
            self.finish(r, arrived, "fault", curl, status)
            self.assertEqual(bool(r.pending), bool(says), (curl, status))
            self.assertIn(says, " ".join(r.pending))
            self.assertEqual(r.state.get("sites_pending"), bool(says))
            if says:
                text = self.ns.waiting_text(r, argparse.Namespace(answers=None, dry_run=False))
                late = says.startswith("certificate")
                self.assertEqual("sudo docker ps" in text, not late)
                self.assertEqual("no trusted TLS certificate" in text, late)
                self.assertIn("resolve only to 192.0.2.10", text)

    def test_only_the_account_that_was_used_is_removed(self):
        r = run_for(self.ns, self.dir / "state", login_account="ubuntu")
        r.state.bind(r.alias, r.ip, "clinic.example")
        self.assertNotIn("--provider-account", r.provision_args())  # it has not been used
        r.state.set(root_access=True, login_account="ubuntu")
        r.same_server()
        self.assertIn("--provider-account ubuntu", " ".join(r.provision_args()))
        for name in ("debian", "root"):
            r.v["login_account"] = name
            with self.assertRaises(self.ns.Stop) as stop:
                r.same_server()
            self.assertEqual(stop.exception.code, "login-account-changed")
            self.assertNotIn(name, " ".join(r.provision_args()).split())

    def test_a_password_is_asked_for_only_after_the_fingerprint(self):
        for state, answers, flag in (({"root_access": True}, {}, "--no-ask-pass"), ({}, {}, "--no-ask-pass"),
                                     ({"root_login": "password"}, {}, "--ask-pass"), ({}, {"server": "hetzner"}, "--no-ask-pass")):
            r = run_for(self.ns, self.dir / "state", **answers)
            r.state.set(**state)
            self.assertEqual([a for a in r.provision_args() if "ask-pass" in a], [flag])

    def test_a_run_that_waits_never_says_that_a_site_answers(self):
        (self.repo / "docker-compose.yml").write_text("include:\n  - apps/auth/docker-compose.yml\n")

        def go(r):
            r.v = {"domain": "clinic.example", "owner_email": "owner@clinic.example", "smtp_host": "s"}
            r.alias, r.ip, r.pending = "clinic-example", "192.0.2.10", ["clinic.example (no A record)"]
            r.state = empty_state(self.ns, self.dir / "state")
        for flags in ([], ["--json"]):
            out = io.StringIO()
            with patch.object(self.ns.Run, "go", go), contextlib.redirect_stdout(out):
                self.assertEqual(self.ns.main(["run", *flags]), 0)
            text = out.getvalue()
            self.assertNotIn("TOTP_SETUP_CODE", text)
            self.assertNotIn("the site answers", text)
            self.assertIn("Never choose to continue past the warning", re.sub(r"\s+", " ", text))
            self.assertIn("192.0.2.10", text)
        self.assertEqual(json.loads(text.splitlines()[-1])["dns_pending"][0]["type"], "A")

    def test_a_provider_account_gives_root_the_admin_key_once(self):
        for accepts, interactive, code in ((True, False, None), (False, False, "host-key-unconfirmed"), (False, True, None), (None, True, "server-unreachable")):
            r = run_for(self.ns, self.dir / "state", login_account="ubuntu", root_login="key", root_key_file="~/.ssh/id_x", host_key_fingerprint="")
            r.interactive, r.out.say = interactive, lambda *a: None
            r.key_path, r.pub_of, r.known_hosts_file = lambda k: "admin-key", lambda k: "ssh-ed25519 AAAA it's mine", lambda: "/dev/null"
            r.confirm_host_key = lambda r=r: r.interactive or (_ for _ in ()).throw(self.ns.Stop("host-key-unconfirmed", ip=r.ip))
            calls = []

            def ssh_root(key, cmd, stdin_text=None, user="root", calls=calls, accepts=accepts):
                calls.append((user, key, cmd))
                return subprocess.CompletedProcess([], 0 if (user == "root" and accepts is not None) or accepts else 1, "", "")
            r.ssh_root = ssh_root
            with patch.object(self.ns, "run_cmd", lambda argv, **kw: calls.append(argv)):
                if code:
                    with self.assertRaises(self.ns.Stop) as stop:
                        self.events(r.root_access)
                    self.assertEqual(stop.exception.code, code)
                    self.assertFalse(r.state.get("root_access"))
                    continue
                self.events(r.root_access)
            self.assertEqual(calls[-1], ("root", "admin-key", "true"))  # proved, never assumed
            self.assertEqual(len(calls), 3 if interactive else 2)
            self.assertIn("--provider-account ubuntu", " ".join(r.provision_args()))
            self.assertIn("--no-ask-pass", r.provision_args())
        # The command itself, in a shell, with root's folder moved.
        cmd = calls[0][2].replace("/root/.ssh", str(self.dir / "rootssh")).removeprefix("sudo -n ") if calls[0][2:] else ""
        for _ in range(2):
            subprocess.run(["bash", "-c", cmd], check=True)
        self.assertEqual((self.dir / "rootssh/authorized_keys").read_text(), "ssh-ed25519 AAAA it's mine\n")
        for name, fine in (("root", True), ("ubuntu", True), ("admin", False), ("deploy", False), ("x;y", False)):
            self.assertEqual(bool(re.match(self.ns.ACCOUNT_RE, name)), fine)

    def test_a_failed_stage_is_named(self):
        r = run_for(self.ns, self.dir / "state", data_class="public")
        script = self.dir / "provision.sh"
        r.scaffold = lambda name: str(self.dir / name)
        ip = {("clinic.example", "A"): ["192.0.2.10"]}
        for stage, table, code in (("8/11 First deploy", {}, "provision-failed"),
                                   ("8/11 First deploy", ip, "provision-failed"),
                                   ("6/11 Site hardening", {}, "provision-failed")):
            script.write_text(f"echo '== {stage} =='; echo 'ERROR: it failed'; exit 1\n")
            with self.answers(table), contextlib.redirect_stdout(io.StringIO()), self.assertRaises(self.ns.Stop) as stop:
                r.provision()
            self.assertEqual(stop.exception.code, code)
        # A first site play that failed on the server is retried only on request.
        script.write_text("echo '== 6/11 Site hardening =='; echo 'ERROR: it failed. run it again with --retry-first-run.'; exit 1\n")
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(self.ns.Stop) as stop:
            r.provision()
        self.assertIn("--retry-first-run", " ".join(self.ns.stop_text(stop.exception, "RERUN")))
        self.assertNotIn("--retry-first-run", r.provision_args())
        r.args.retry_first_run = True
        self.assertIn("--retry-first-run", r.provision_args())

    # --- signing in as root -----------------------------------------------------
    def root_key(self, offered, keys, accepts=(), interactive=False, **answers):
        """(the key chosen or None for a password, the keys tried)."""
        r = run_for(self.ns, self.dir / "state", root_login="auto", root_key_file="")
        r.v.update(answers)
        r.interactive = interactive
        tried = []
        r.known_hosts_file = lambda: "/dev/null"
        r.ssh_root = lambda key, cmd, stdin_text=None, user="root": tried.append(key) or subprocess.CompletedProcess([], 0 if key in accepts else 255, "", "")
        denied = subprocess.CompletedProcess([], 255, "", f"root@192.0.2.10: Permission denied ({offered}).")
        with patch.object(self.ns, "run_cmd", return_value=denied), patch.object(self.ns, "DEFAULT_KEYS", [str(k) for k in keys]):
            return r.root_key(), tried

    def test_the_root_login_is_found_without_trying_several_keys(self):
        one, two = self.dir / "id_ed25519", self.dir / "id_rsa"
        one.write_text("")
        two.write_text("")
        self.assertEqual(self.root_key("publickey", [one]), (str(one), []))
        self.assertEqual(self.root_key("password", [one]), (None, []))
        self.assertEqual(self.root_key("publickey,password", []), (None, []))
        self.assertEqual(self.root_key("publickey,password", [one], accepts=[str(one)]), (str(one), [str(one)]))
        self.assertEqual(self.root_key("publickey,password", [one]), (None, [str(one)]))
        self.assertEqual(self.root_key("publickey,password", [one, two], root_key_file=str(two)), (str(two), []))
        self.assertEqual(self.root_key("publickey", [one], root_login="password"), (None, []))
        with self.assertRaises(self.ns.Stop) as stop:
            self.root_key("publickey", [one, two])
        self.assertEqual(stop.exception.code, "root-login-unclear")
        with patch.object(self.ns, "ask", lambda q: str(two)), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.root_key("publickey", [one, two], interactive=True), (str(two), []))

    # --- a second server for the same domain ------------------------------------
    def test_a_server_that_was_installed_again_is_not_mistaken_for_the_old_one(self):
        known = self.dir / "known_hosts"
        known.write_text("x")
        for shown, changed in (("ssh-ed25519 AAAAbmV3", True), ("ssh-ed25519 AAAAb2xk", False), ("", False)):
            r = run_for(self.ns, self.dir / "state", host_key_fingerprint="")
            r.known_hosts_file = lambda: str(known)

            def run_cmd(argv, shown=shown, **kw):
                key = "ssh-ed25519 AAAAb2xk" if argv[0] == "ssh-keygen" else shown
                return subprocess.CompletedProcess(argv, 0, f"192.0.2.10 {key}\n" if key else "", "")
            with patch.object(self.ns, "run_cmd", run_cmd):
                if changed:
                    with self.assertRaises(self.ns.Stop) as stop:
                        r.host_key()
                    self.assertEqual(stop.exception.code, "host-key-mismatch")
                else:
                    self.assertEqual([e["state"] for e in self.events(r.host_key)], ["done"])

    def test_what_an_earlier_server_left_in_aws_is_named_before_a_purchase(self):
        r = run_for(self.ns, self.dir / "state")
        replies = {}

        def aws(argv, **kw):
            name = argv[argv.index("--user-name") + 1] if "--user-name" in argv else argv[2]
            return replies.get(name) or subprocess.CompletedProcess(argv, 254, "", "An error occurred (NoSuchEntity) when calling")
        with patch.object(self.ns, "run_cmd", aws):
            self.assertEqual(r.aws_leftovers([]), ([], []))
            replies["clinic-example-backup"] = subprocess.CompletedProcess([], 0, '{"AccessKeyMetadata": [{"AccessKeyId": "AKIAX"}]}', "")
            replies["list-objects-v2"] = subprocess.CompletedProcess([], 0, '{"Contents": [{"Key": "backups/ntfy/config"}]}', "")
            found, todo = r.aws_leftovers([])
            replies["clinic-example-ses-smtp"] = subprocess.CompletedProcess([], 254, "", "An error occurred (AccessDenied) when calling")
            with self.assertRaises(self.ns.Stop) as stop:
                r.aws_leftovers([])
        self.assertEqual(stop.exception.code, "aws-refused")
        self.assertEqual((len(found), len(todo)), (2, 2))
        self.assertIn("just before it was interrupted", found[0])
        self.assertIn("loses that data for good", todo[1])
        self.assertIn("clinic-example-backup", found[0])
        self.assertIn("backups/ntfy", found[1])

    # --- the sign-in page ---------------------------------------------------------
    def test_a_sign_in_page_that_could_not_start_is_never_deployed(self):
        r = run_for(self.ns, self.dir / "state")
        self.assertEqual([e["state"] for e in self.events(r.sign_in_ready)], ["warn"])  # switched off
        (self.repo / "docker-compose.yml").write_text("include:\n  - apps/auth/docker-compose.yml\n")
        (self.repo / "scripts").mkdir()
        (self.repo / "scaffold").symlink_to(HERE)
        with self.assertRaises(self.ns.Stop) as stop:
            r.sign_in_ready()
        self.assertEqual(stop.exception.code, "sign-in-incomplete")
        r.scaffold = lambda name: str(SERVER / name)
        # A run that stopped before the setup code was written, by an earlier version.
        r.set_secret(["auth"], "SESSION_SECRET", "ab" * 32)
        r.set_secret(["auth"], "DATA_ENCRYPTION_KEY", "cd" * 32)
        with self.assertRaises(self.ns.Stop) as stop:
            r.sign_in_ready()
        self.assertIn("TOTP_SETUP_CODE", stop.exception.kw["settings"])
        self.events(r.settings)
        with self.assertRaises(self.ns.Stop) as stop:
            r.sign_in_ready()
        self.assertNotIn("AUTH_PUBLIC_URL", stop.exception.kw["settings"])
        self.assertIn("SMTP_PASSWORD", stop.exception.kw["settings"])
        for k in ("EMAIL_BACKEND", "EMAIL_FROM", "SMTP_HOST", "SMTP_USERNAME", "SMTP_PASSWORD"):
            r.set_secret(["auth"], k, "x")
        self.assertEqual(self.events(r.sign_in_ready), [])
        # Someone who holds only the session key has a gateway that ran, so a
        # new encryption key is never made without being asked for.
        path = self.repo / "secrets/apps/auth/.env.sops"
        whole = path.read_text()
        path.unlink()
        r.set_secret(["auth"], "SESSION_SECRET", "ab" * 32)
        with self.assertRaises(self.ns.Stop):
            self.events(r.settings)
        path.write_text(whole)
        # The documented command shows the setup code that Interlock accepts.
        code = subprocess.run(self.ns.SETUP_CODE_COMMAND, shell=True, cwd=self.repo, capture_output=True, text=True, check=True).stdout.strip()
        self.assertRegex(code, "^[0-9a-f]{64}$")

    def test_a_sign_in_page_with_no_app_stops_before_a_purchase(self):
        r = run_for(self.ns, self.dir / "state")
        r.sign_in_has_an_app()  # switched off
        (self.repo / "docker-compose.yml").write_text("include:\n  - apps/auth/docker-compose.yml\n")
        roles = self.repo / ".generated" / "caddy" / "app-roles.tsv"
        roles.parent.mkdir(parents=True)
        for text in (None, "# app\trole\n@contract\t6\n"):
            if text:
                roles.write_text(text)
            with self.assertRaises(self.ns.Stop) as stop:
                r.sign_in_has_an_app()
            self.assertEqual(stop.exception.code, "sign-in-no-app")
        roles.write_text("# app\trole\nenquiries\tadmin\n")
        r.sign_in_has_an_app()

    def test_only_the_mail_port_the_firewall_opens_is_accepted(self):
        firewall = (HERE / "ansible" / "roles" / "firewall" / "defaults" / "main.yml").read_text()
        opened = firewall.split("firewall_allowed_outbound_tcp_ports:")[1].split("\n\n")[0]
        for port in ("25", "465", "587", "2525"):
            allowed = bool(re.match(self.ns.SMTP_RE, f"smtp.example.org:{port}"))
            self.assertEqual(allowed, f'"{port}"' in opened, port)

    # --- the mail relay -------------------------------------------------------------
    def server_repo(self):
        """A committed repository whose sign-in service is on and rendered."""
        for name, text in (("docker-compose.yml", "include:\n  - scaffold/docker/caddy.base.yml\n  - .generated/caddy/networks.yml\n"
                                                  "  - apps/auth/docker-compose.yml\n"),
                           (".scaffold-server.yml", "egress_enforced: true\n"),
                           ("apps/auth/docker-compose.yml", "# A marker is \"# scaffold-egress: <host> -- <why>\".\n"
                            "# scaffold-egress: api.example.org old.example.org:587 -- an earlier answer\n"
                            "services:\n  auth:\n    image: example\n"),
                           (".gitignore", "/stubs\n/calls\n/key.txt\n")):
            (self.repo / name).write_text(text)
        (self.repo / "scaffold").symlink_to(HERE)
        shutil.rmtree(self.repo / "apps" / "ntfy")
        self.smtp_host("mail.example.org")
        self.render = ["bash", str(HERE / "docker" / "render-caddy-routes.sh"), str(self.repo)]
        subprocess.run(self.render, check=True, capture_output=True)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "owner@clinic.example")
        self.git("config", "user.name", "owner")
        self.git("add", "-A")
        self.git("commit", "-qm", "template")

    def smtp_host(self, host):
        subprocess.run(["bash", str(SERVER / "set-app-secret.sh"), "auth", "SMTP_HOST"], input=host, text=True, cwd=self.repo,
                       check=True, capture_output=True, env={**os.environ, "SERVER_ROOT": str(self.repo)})

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True, text=True).stdout

    def test_the_mail_relay_is_named_and_rendered_before_a_purchase(self):
        self.server_repo()
        compose = self.repo / "apps" / "auth" / "docker-compose.yml"
        before = compose.read_text().splitlines()
        for smtp_host, host in (("", "email-smtp.eu-north-1.amazonaws.com"), ("mail.example.org", "mail.example.org")):
            r = run_for(self.ns, self.dir / "state", smtp_host=smtp_host)
            self.assertEqual([e["state"] for e in self.events(r.mail_relay)], ["done"])
            marker = f"# scaffold-egress: {host}:587 api.example.org -- the gateway sends sign-in codes by email"
            self.assertEqual(compose.read_text().splitlines(), [marker, before[0], *before[2:]])
            self.assertIn(host, (self.repo / ".generated/caddy/egress/auth.conf").read_text())
        written = compose.read_text()
        self.events(r.mail_relay)
        self.assertEqual(compose.read_text(), written)
        changed = [ln[3:] for ln in self.git("status", "--porcelain", "-uall").splitlines()]
        self.assertTrue(changed)
        self.assertEqual(set(changed) - set(self.ns.NS_FILES), set())

    def test_the_relay_step_runs_before_the_server_is_bought(self):
        source = (SERVER / "new-server").read_text().split("    def go(self):")[1]
        self.assertLess(source.index("self.mail_account()"), source.index("self.mail_relay()"))
        self.assertLess(source.index("self.mail_relay()"), source.index("self.server()"))

    def test_a_render_that_fails_gives_its_own_reason(self):
        self.server_repo()
        (self.repo / "apps/auth/auth.caddy").write_text("# scaffold-egress: second.example.org:587 -- another relay\n")
        with self.assertRaises(self.ns.Stop) as stop:
            run_for(self.ns, self.dir / "state", smtp_host="mail.example.org").mail_relay()
        self.assertEqual(stop.exception.code, "render-failed")
        self.assertIn("more than one mail relay on port 587: second.example.org mail.example.org", stop.exception.kw["why"])
        self.assertNotIn("smtp_host", " ".join(self.ns.stop_text(stop.exception, "again")))
        # The cause comes first and what it means last, and both are shown.
        p = subprocess.CompletedProcess([], 1, "", "apps/auth needs Docker Compose\nERROR: nothing was rendered\n")
        self.assertEqual(self.ns.error_lines(p), "apps/auth needs Docker Compose. ERROR: nothing was rendered.")

    def test_the_push_guard_takes_the_marker_and_nothing_else_in_that_file(self):
        self.server_repo()
        key = self.dir / "signing"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        for k, v in (("gpg.format", "ssh"), ("user.signingkey", str(key)), ("commit.gpgsign", "true")):
            self.git("config", k, v)
        compose = self.repo / "apps/auth/docker-compose.yml"
        text = compose.read_text()

        def problem(new, mode=0o644, render=True):
            compose.write_text(new)
            if render:  # the renderer itself refuses two mail servers
                subprocess.run(self.render, check=False, capture_output=True)
            compose.chmod(mode)
            self.git("add", "-A")
            self.git("commit", "-qm", "new-server: settings for clinic-example")
            p = subprocess.run(["bash", "-c", 'source "$1/lib/orchestrate.sh"; HOST_ALIAS=clinic-example; _run_commit_problem HEAD',
                                "_", str(SERVER)], cwd=self.repo, capture_output=True, text=True, check=True)
            self.git("reset", "-q", "--hard", "HEAD^")
            return p.stdout.strip()
        old = "# scaffold-egress: api.example.org old.example.org:587 -- an earlier answer\n"

        def marked(hosts):
            return f"# scaffold-egress: {hosts} -- codes\n" + text.replace(old, "")
        self.assertEqual(problem(marked("mail.example.org:587 api.example.org")), "")
        for hosts, words in (("mail.example.org:587", "hosts other than the mail server"),
                             ("mail.example.org:587 api.example.org evil.example.org", "hosts other than the mail server"),
                             ("mail.example.org:587 api.example.org evil.example.org:8443", "hosts other than the mail server"),
                             ("evil.example.org:587 api.example.org", "is not the SMTP_HOST"),
                             ("mail.example.org:587 evil.example.org:587 api.example.org", "is not the SMTP_HOST"),
                             ("mail.example.org:465 api.example.org", "is not the SMTP_HOST"),
                             ("api.example.org", "is not the SMTP_HOST")):
            self.assertIn(words, problem(marked(hosts)), hosts)
        good = marked("mail.example.org:587 api.example.org")
        self.assertIn("do not render", problem(good, render=False))
        rules = self.repo / ".generated/caddy/egress/auth.conf"
        compose.write_text(good)
        subprocess.run(self.render, check=True, capture_output=True)
        rules.write_text(rules.read_text() + "# evil.example.org\n")
        self.assertIn("do not render", problem(good, render=False))
        marker = "# scaffold-egress: mail.example.org:587 -- codes\n"
        for new, mode in ((marker + text.replace("image: example", "image: other"), 0o644),
                          (marker + text + "    privileged: true\n", 0o644), (marker + text, 0o755),
                          (text + "    # scaffold-egress: mail.example.org:587 -- codes\n", 0o644)):
            self.assertIn("changes more of", problem(new, mode), new)

    def test_the_push_guard_takes_only_the_public_line_of_the_committed_signing_key(self):
        self.server_repo()
        key = self.dir / "signing"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        for k, v in (("gpg.format", "ssh"), ("user.signingkey", str(key)), ("commit.gpgsign", "true")):
            self.git("config", k, v)
        pub = self.repo / "apps/auth/signing-keys.pub"
        lib = str(SERVER / "lib/orchestrate.sh")
        seed = "ab" * 32
        line = subprocess.run(["bash", "-c", 'source "$1"; signing_key_line', "_", lib], input=seed, capture_output=True,
                              text=True, check=True).stdout

        def problem(text, secret=seed):
            pub.write_text(text)
            if secret:
                run_for(self.ns, self.dir / "state").set_secret(["auth"], "AUTH_SIGNING_KEY", secret)
            self.git("add", "-A")
            self.git("commit", "-qm", "new-server: settings for clinic-example")
            p = subprocess.run(["bash", "-c", 'source "$1"; HOST_ALIAS=clinic-example; _run_commit_problem HEAD', "_", lib],
                               cwd=self.repo, capture_output=True, text=True, check=True)
            self.git("reset", "-q", "--hard", "HEAD^")
            return p.stdout.strip()
        self.assertEqual(problem("# the gateway's key\n" + line), "")
        for text, secret in ((line + "other key\n", seed), ("other key\n", seed), (line, "cd" * 32), (line, None), ("", seed)):
            self.assertIn("public line of its own AUTH_SIGNING_KEY", problem(text, secret), text)
        pub.write_text("older key\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "an earlier key")
        self.assertEqual(problem("older key\n" + line), "")
        self.assertIn("public line of its own AUTH_SIGNING_KEY", problem(line))

    def test_a_new_server_gets_the_gateways_signing_key_and_its_public_line(self):
        self.fresh_settings()
        self.settings_for("clinic.example")
        pub = self.repo / "apps/auth/signing-keys.pub"
        seed, text = self.ns.sops_settings("secrets/apps/auth/.env.sops")["AUTH_SIGNING_KEY"], pub.read_text()
        self.assertRegex(seed, "^[0-9a-f]{64}$")
        self.assertRegex(text, r"(?m)^[\w-]{43} [\w-]{43}$")
        self.assertNotIn(seed, text)
        self.settings_for("clinic.example")
        self.assertEqual((self.ns.sops_settings("secrets/apps/auth/.env.sops")["AUTH_SIGNING_KEY"], pub.read_text()), (seed, text))
        self.assertIn("apps/auth/signing-keys.pub", self.ns.NS_FILES)

    def test_a_key_from_another_server_is_reported(self):
        self.fresh_settings()
        (self.repo / "apps/auth/signing-keys.pub").write_text("kid other\n")
        r = run_for(self.ns, self.dir / "state")
        events = self.events(r.settings)
        self.assertEqual([e["state"] for e in events], ["warn", "done"])
        self.assertIn("remove the other server's line", events[0]["message"])

    def test_the_openssl_of_macos_counts_as_old(self):
        tool = next(t for t in self.ns.LAPTOP_TOOLS if t[0] == "openssl")
        for says, want in (("LibreSSL 3.3.6", "old"), ("OpenSSL 1.0.2k  26 Jan 2017", "old"), ("OpenSSL 1.1.1w  11 Sep 2023", None),
                           ("OpenSSL 3.5.6 7 Apr 2026 (Library: OpenSSL 3.5.6)", None)):
            bin_ = self.dir / "bin-openssl"
            bin_.mkdir(exist_ok=True)
            (bin_ / "openssl").write_text(f"#!/bin/sh\necho '{says}'\n")
            (bin_ / "openssl").chmod(0o755)
            with patch.dict(os.environ, {"PATH": f"{bin_}:{os.environ['PATH']}"}):
                self.assertEqual(self.ns.tool_problem(tool) or None, want, says)

    def test_the_last_words_lead_to_a_page_the_first_administrator_can_open(self):
        (self.repo / "docker-compose.yml").write_text("include:\n  - apps/auth/docker-compose.yml\n")

        def go(r):
            r.v = {"domain": "clinic.example", "owner_email": "owner@clinic.example"}
            r.alias, r.ip = "clinic-example", "192.0.2.10"
            r.state = empty_state(self.ns, self.dir / "state")
            r.state.set(alert_seen=self.seen)
        for self.seen in (True, False):
            for flags in ([], ["--json"]):
                out = io.StringIO()
                with patch.object(self.ns.Run, "go", go), contextlib.redirect_stdout(out):
                    self.assertEqual(self.ns.main(["run", *flags]), 0)
                self.assertEqual("reaches a phone" in out.getvalue(), not self.seen)
                self.assertNotIn("switched off", out.getvalue())
        (self.repo / "docker-compose.yml").write_text("include:\n  # - apps/auth/docker-compose.yml\n")
        out = io.StringIO()
        with patch.object(self.ns.Run, "go", go), contextlib.redirect_stdout(out):
            self.assertEqual(self.ns.main(["run", "--json"]), 0)
        self.assertIn("switched off", out.getvalue())
        self.assertEqual(json.loads(out.getvalue().splitlines()[-1])["event"], "result")
        (self.repo / "docker-compose.yml").write_text("include:\n  - apps/auth/docker-compose.yml\n")
        for flags in ([], ["--json"]):
            out = io.StringIO()
            with patch.object(self.ns.Run, "go", go), contextlib.redirect_stdout(out):
                self.assertEqual(self.ns.main(["run", *flags]), 0)
            self.assertIn("https://auth.clinic.example/admin/", out.getvalue())
            self.assertIn("TOTP_SETUP_CODE", out.getvalue())  # the command's setting name
            self.assertNotIn("/signed-in", out.getvalue())
            if flags:
                events = [json.loads(ln) for ln in out.getvalue().splitlines()]
                self.assertEqual([e["event"] for e in events[-2:]], ["step", "result"])

    # --- the test alert -------------------------------------------------------------
    def test_the_person_confirms_the_test_alert_or_goes_on_without_it(self):
        topic = "https://ntfy.sh/a-private-topic-that-must-not-show"
        for typed, states, sent in ((["", "", "yes"], ["done", "done"], 2), (["", "skip"], ["done", "warn"], 1)):
            r = run_for(self.ns, self.dir / "state", )
            r.interactive = True
            posts = []
            with patch.object(self.ns, "sops_settings", lambda rel, **kw: {"HEARTBEAT_NTFY_URL": topic, "notify_fallback_url": topic}), \
                    patch.object(self.ns, "run_cmd"), patch("builtins.input", side_effect=typed), \
                    patch.object(self.ns.Run, "send_test_alert", lambda self, t: posts.append(t) or True):
                r.out.say = lambda *a: None
                events = self.events(r.early_alerts)
            self.assertEqual([e["state"] for e in events], states)
            self.assertEqual(posts, [topic] * sent)
            self.assertNotIn(topic, json.dumps(events))
            self.assertEqual(bool(r.state.get("alert_seen")), typed[-1] == "yes")

    def test_a_finished_server_sends_an_alert_that_is_read_back_from_ntfy_sh(self):
        topic = "https://ntfy.sh/a-private-topic-that-must-not-show"
        for arrives, phone, want in ((True, True, ["done"]), (False, True, ["warn"]), (True, False, [])):
            shutil.rmtree(self.dir / "state", True)
            r, asked, held = run_for(self.ns, self.dir / "state"), [], [{"id": "old", "title": "[clinic-example] Test alert from your new server"}]
            r.pending = []

            def ssh(cmd, **kw):
                asked.append(cmd)
                if arrives:
                    held.append({"id": "new", "title": "[clinic-example] Test alert from your new server"})
                return subprocess.CompletedProcess(cmd, 0, "", "")
            with patch.object(self.ns, "sops_settings", lambda rel, **kw: {"notify_fallback_url": topic}), \
                    patch.object(self.ns, "run_cmd", ssh), patch.object(self.ns.time, "sleep"), \
                    patch.object(self.ns.Run, "phone_titles", lambda s: phone), \
                    patch.object(self.ns.urllib.request, "urlopen", lambda *a, **kw: io.BytesIO("\n".join(map(json.dumps, held)).encode())):
                events = self.events(r.server_alert)
                if arrives:
                    self.assertEqual(self.events(r.server_alert), [])  # once is enough
            self.assertEqual([e["state"] for e in events], want)
            self.assertEqual(len(asked), int(phone))
            self.assertNotIn(topic, json.dumps(events) + str(asked))

    # --- answers ----------------------------------------------------------------
    def test_a_blank_aws_answer_is_refused_by_check_as_by_run(self):
        answers = self.dir / "answers.yaml"
        answers.write_text("domain: clinic.example\nowner_email: o@clinic.example\nserver: existing\nip: 8.8.8.8\n"
                           "smtp_host: mail.example.test\nemail_from: s@clinic.example\n"
                           "deadman_url: https://monitor.example.org/ping\n")
        (self.repo / "scaffold").symlink_to(HERE)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = self.ns.main(["check", str(answers)])
        self.assertEqual(rc, 3)
        for name in ("aws_profile needs an answer", "log_export_s3_uri", "secrets/backup/config.env.sops"):
            self.assertIn(name, out.getvalue())
        v = {"domain": "clinic.example", "aws_profile": ""}
        self.assertIn("aws_profile needs an answer", self.ns.blank_answer_problem("aws_profile", v))
        self.assertIsNone(self.ns.blank_answer_problem("aws_profile", {**v, "aws_profile": "clinic"}))

    def test_the_heartbeat_goes_to_the_region_of_its_alarm(self):
        r = run_for(self.ns, self.dir / "state")
        self.assertEqual(r.inventory_source()[2]["notify_heartbeat_region"], "eu-north-1")
        (self.repo / "ansible" / "inventory.yml").write_text(
            "all: {children: {servers: {hosts: {clinic-example: {notify_heartbeat_cloudwatch: true}}}}}\n")
        self.assertNotIn("notify_heartbeat_region", r.inventory_source()[2])


if __name__ == "__main__":
    unittest.main()
