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
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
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
    r = ns.Run(argparse.Namespace(dry_run=False, json=True, image_findings_reviewed=False), ns.Out(True))
    r.v = {"domain": "clinic.example", "owner_email": "owner@clinic.example", "server": "existing", "ip": "192.0.2.10",
           "aws_profile": "clinic", "aws_region": "eu-north-1", "smtp_host": "", "dns": "manual", **answers}
    r.alias, r.ip = "clinic-example", "192.0.2.10"

    class Memory(dict):
        dir = str(state_dir)

        def set(self, **kw):
            self.update(kw)
    r.state = Memory()
    return r


class MailServer:
    """One SMTP conversation at a time, enough for smtplib to sign in."""

    def __init__(self, folder, accept=True, starttls=True):
        self.accept, self.starttls, self.commands = accept, starttls, []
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
            return ns.Run.mail_sign_in("mail.example.test", 587, "mailer", password)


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
        self.assertEqual(srv.sign_in(self.ns), ("", False))
        self.assertIn("AUTH", srv.commands)
        self.assertFalse({"MAIL", "RCPT", "DATA"} & set(srv.commands))

    def test_a_refused_password_is_a_refusal_that_never_quotes_the_service(self):
        why, refused = MailServer(self.dir, accept=False).sign_in(self.ns)
        self.assertTrue(refused)
        self.assertNotIn(PASSWORD, why)

    def test_the_password_is_never_sent_without_verified_encryption(self):
        for kw, trust in (({"starttls": False}, True), ({}, False)):
            srv = MailServer(self.dir, **kw)
            self.assertTrue(srv.sign_in(self.ns, trust=trust)[1])
            self.assertNotIn("AUTH", srv.commands)

    def test_a_password_that_cannot_be_encoded_is_not_quoted(self):
        why, _ = MailServer(self.dir).sign_in(self.ns, password="caf\u00e9")
        self.assertNotIn("\u00e9", why)

    def test_a_refused_password_is_asked_for_again(self):
        r = run_for(self.ns, self.dir / "state", smtp_host="mail.example.test", smtp_username="mailer",
                    email_from="sign-in@clinic.example")
        for k, v in (("SMTP_HOST", "mail.example.test"), ("SMTP_USERNAME", "mailer"), ("SMTP_PASSWORD", PASSWORD)):
            r.set_secret(["auth"], k, v)
        with patch.object(self.ns.Run, "mail_sign_in", staticmethod(lambda *a: ("refused.", True))):
            with self.assertRaises(self.ns.Stop) as stop:
                r.mail_account()
        self.assertEqual(stop.exception.code, "email-refused")
        with self.assertRaises(self.ns.Stop) as stop:
            r.mail_account()  # no terminal here, so asking again is a stop
        self.assertEqual(stop.exception.code, "email-password")

    def test_another_username_does_not_reuse_the_old_password(self):
        r = run_for(self.ns, self.dir / "state", smtp_host="mail.example.test", smtp_username="someone-else",
                    email_from="sign-in@clinic.example")
        for k, v in (("SMTP_HOST", "mail.example.test"), ("SMTP_USERNAME", "mailer"), ("SMTP_PASSWORD", PASSWORD)):
            r.set_secret(["auth"], k, v)
        with self.assertRaises(self.ns.Stop) as stop:
            r.mail_account()
        self.assertEqual(stop.exception.code, "email-password")

    # --- AWS ------------------------------------------------------------------
    def aws_run(self):
        """aws() with the real backup and email scripts against a stub boto3."""
        r = run_for(self.ns, self.dir / "state")
        for name in ("aws-logs-setup.py", "heartbeat-setup.py"):
            (self.dir / name).write_text("")
        r.scaffold = lambda name: str((self.dir if (self.dir / name).exists() else SERVER) / name)
        (self.repo / "ansible" / "inventory.yml").write_text("all: {}\n")
        return r, self.events(r.aws) + self.events(r.backups)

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
            self.assertEqual([e["state"] for e in events], ["done"])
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

    def test_an_enabled_app_without_a_backup_example_is_named(self):
        (self.repo / "docker-compose.yml").write_text("include:\n  - apps/ntfy/docker-compose.yml\n  - apps/auth/docker-compose.yml\n")
        r = run_for(self.ns, self.dir / "state", aws_profile="")
        events = self.events(r.backups)
        self.assertEqual([e["state"] for e in events], ["warn"])
        self.assertIn("auth", events[0]["message"])

    # --- DNS ------------------------------------------------------------------
    def answers(self, table):
        def getaddrinfo(host, port, family=0, *a):
            found = table.get((host, family), [])
            if not found:
                raise socket.gaierror(socket.EAI_NONAME, "no name")
            return [(family, 1, 6, "", (x, 0)) for x in found]
        return patch.object(socket, "getaddrinfo", getaddrinfo)

    def test_a_name_must_lead_only_to_the_server(self):
        v4, v6, host, ip = socket.AF_INET, socket.AF_INET6, "clinic.example", "192.0.2.10"
        for table, fine in (({(host, v4): [ip]}, True), ({(host, v4): [ip], (host, v6): ["::ffff:" + ip]}, True),
                            ({}, False), ({(host, v4): ["192.0.2.99"]}, False),
                            ({(host, v4): [ip], (host, v6): ["2001:db8::1"]}, False)):
            with self.answers(table):
                self.assertEqual(self.ns.dns_problems([host], ip) == [], fine, table)

    def test_missing_records_are_shown_and_do_not_stop(self):
        r = run_for(self.ns, self.dir / "state")
        r.state["mail_records"] = [{"type": "MX", "name": "mail.clinic.example", "value": "10 feedback"}]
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

    def test_the_first_deploy_names_dns_only_when_dns_is_the_cause(self):
        r = run_for(self.ns, self.dir / "state", data_class="public")
        script = self.dir / "provision.sh"
        r.scaffold = lambda name: str(self.dir / name)
        ip = {("clinic.example", socket.AF_INET): ["192.0.2.10"]}
        for stage, table, code in (("8/11 First deploy", {}, "dns-not-pointing"),
                                   ("8/11 First deploy", ip, "provision-failed"),
                                   ("6/11 Site hardening", {}, "provision-failed")):
            script.write_text(f"echo '== {stage} =='; echo 'ERROR: it failed'; exit 1\n")
            with self.answers(table), contextlib.redirect_stdout(io.StringIO()), self.assertRaises(self.ns.Stop) as stop:
                r.provision()
            self.assertEqual(stop.exception.code, code)

    # --- answers ----------------------------------------------------------------
    def test_a_blank_aws_answer_is_refused_by_check_as_by_run(self):
        answers = self.dir / "answers.yaml"
        answers.write_text("domain: clinic.example\nowner_email: o@clinic.example\nserver: existing\nip: 8.8.8.8\n"
                           "smtp_host: mail.example.test\nsmtp_username: m\nemail_from: s@clinic.example\n"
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
