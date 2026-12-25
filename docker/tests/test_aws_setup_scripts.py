#!/usr/bin/env python3
"""Checks that the AWS setup scripts never show a secret, run by CI's lint job
beside the other secrets checks and by hand:

    python3 docker/tests/test_aws_setup_scripts.py

Each script runs against a stub boto3 (no network, no AWS account) in a
throwaway server repo with its own age key. The secrets the stub hands out
must reach the encrypted files (or, for the log-export key, the 0600
inventory and the sealed recovery set) and must never appear in what the
script prints. The bucket scripts must also check that the bucket belongs to
the account before they write anything. Needs sops and age-keygen.
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parents[2]
SCRIPTS = HERE / "scripts" / "server"
SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYSECRETVALUE"
NTFY_TOKEN = "tk_stubtokenthatmustnotshow"
failures = 0

STUB = r'''
import json, os

class ClientError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}

SECRET = os.environ["STUB_SECRET"]
CALLS = os.environ["STUB_CALLS"]

CANNED = {
    "get_caller_identity": {"Account": "123456789012"},
    "list_access_keys": {"AccessKeyMetadata": []},
    "create_access_key": {"AccessKey": {"AccessKeyId": "AKIASTUBKEYID", "SecretAccessKey": SECRET}},
    "get_email_identity": {"DkimAttributes": {"Tokens": ["tok1"]}, "VerifiedForSendingStatus": False},
    "get_account": {"ProductionAccessEnabled": False},
    "create_topic": {"TopicArn": "arn:aws:sns:ap-southeast-2:123456789012:t"},
    "list_subscriptions_by_topic": {"Subscriptions": []},
    "get_role": {"Role": {"Arn": "arn:aws:iam::123456789012:role/r"}},
    "create_function": {"FunctionArn": "arn:aws:lambda:ap-southeast-2:123456789012:function:f"},
}
RAISE = {"create_role": "EntityAlreadyExists",
         "get_object_lock_configuration": "ObjectLockConfigurationNotFoundError"}

class Client:
    def __init__(self, name):
        self.name = name
    def __getattr__(self, method):
        def call(*args, **kwargs):
            with open(CALLS, "a") as f:
                f.write(f"{self.name}.{method} {json.dumps(kwargs, sort_keys=True, default=str)}\n")
            code = json.loads(os.environ.get("STUB_RAISE", "{}")).get(method)
            if code:
                raise ClientError(code)
            if method in RAISE and code != "":
                raise ClientError(RAISE[method])
            if method == "get_email_identity" and os.environ.get("STUB_MAIL_FROM"):
                domain, status = os.environ["STUB_MAIL_FROM"].split()
                return dict(CANNED[method], MailFromAttributes={"MailFromDomain": domain, "MailFromDomainStatus": status})
            return CANNED.get(method, {})
        return call

class Session:
    def __init__(self, *args, **kwargs):
        pass
    def client(self, name):
        return Client(name)
'''


def ok(msg: str) -> None:
    print(f"ok: {msg}")


def bad(msg: str) -> None:
    global failures
    failures += 1
    print(f"FAIL: {msg}")


def check(cond: bool, msg: str) -> None:
    ok(msg) if cond else bad(msg)


def make_repo(root: Path, sops: bool) -> dict:
    (root / "apps" / "auth").mkdir(parents=True)
    (root / "ansible").mkdir()
    (root / "ansible" / "hosts").write_text("[servers]\nclinic ansible_host=192.0.2.10\n\n[servers:vars]\nansible_user=deploy\n")
    key = root / "key.txt"
    subprocess.run(["age-keygen", "-o", str(key)], check=True, capture_output=True)
    pub = next(l.split(": ", 1)[1] for l in key.read_text().splitlines() if l.startswith("# public key: "))
    if sops:
        (root / ".sops.yaml").write_text(
            "creation_rules:\n"
            f"  - path_regex: ^secrets/recovery\\.sops$\n    age: {pub}\n"
            f"  - path_regex: ^secrets/.*\\.sops$\n    age: {pub}\n")
    stubs = root / "stubs"
    (stubs / "boto3").mkdir(parents=True)
    (stubs / "botocore").mkdir()
    (stubs / "boto3" / "__init__.py").write_text(STUB)
    (stubs / "botocore" / "__init__.py").write_text("")
    (stubs / "botocore" / "exceptions.py").write_text("from boto3 import ClientError\n")
    return dict(os.environ, SERVER_ROOT=str(root), SOPS_AGE_KEY_FILE=str(key),
                PYTHONPATH=str(stubs), STUB_SECRET=SECRET, STUB_CALLS=str(root / "calls"))


def run(script: str, args: list[str], env: dict, stdin: str = "") -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPTS / script), *args], input=stdin,
                          text=True, capture_output=True, env=env, cwd=env["SERVER_ROOT"])


def plain(root: Path, rel: str, env: dict) -> str:
    return subprocess.run(["sops", "--decrypt", "--input-type", "dotenv", "--output-type", "dotenv", rel],
                          cwd=root, env=env, text=True, capture_output=True, check=True).stdout


def s3_calls(env: dict) -> list[tuple[str, dict]]:
    rows = [l.split(" ", 1) for l in Path(env["STUB_CALLS"]).read_text().splitlines()]
    return [(name[3:], json.loads(kw)) for name, kw in rows if name.startswith("s3.")]


def check_bucket_owner() -> None:
    """Each script asks AWS whether the bucket belongs to the account, says so
    on every later call, and stops with nothing written when it does not."""
    account = "123456789012"
    for script in ("aws-backup-setup.py", "aws-logs-setup.py"):
        for name, region, raises, code, says in (
                ("a new bucket", "ap-southeast-2", {}, 0, "Created bucket"),
                ("the account's own bucket", "ap-southeast-2",
                 {"create_bucket": "BucketAlreadyOwnedByYou", "get_object_lock_configuration": ""}, 0, "already exists"),
                ("a name that is taken", "ap-southeast-2",
                 {"create_bucket": "BucketAlreadyExists"}, 1, "already used by another AWS account"),
                ("an unconfirmed bucket in us-east-1", "us-east-1",
                 {"head_bucket": "403"}, 1, "did not confirm"),
                ("an unconfirmed bucket that exists", "ap-southeast-2",
                 {"create_bucket": "BucketAlreadyOwnedByYou", "head_bucket": "403"}, 1, "did not confirm"),
                ("an owner check that AWS does not answer", "ap-southeast-2", {"head_bucket": "503"}, 1, "AWS error")):
            with tempfile.TemporaryDirectory() as d:
                root = Path(d)
                env = make_repo(root, sops=True)
                env["STUB_RAISE"] = json.dumps(raises)
                hosts = (root / "ansible" / "hosts").read_text()
                p = run(script, ["--bucket", "name", "--iam-user", "name", "--region", region], env)
                calls = s3_calls(env)
                what = f"{script}, {name}"
                check(p.returncode == code and says in p.stdout + p.stderr,
                      f"{what}: exits {code} and says so ({p.stderr.strip()[-300:]})")
                later = [c for c in calls if c[0] != "create_bucket"]
                check(all(kw.get("ExpectedBucketOwner") == account and kw.get("Bucket") == "name" for _, kw in later),
                      f"{what}: every call after the create names the expected account")
                if code == 0:
                    check(calls[1][0] == "head_bucket" and len(calls) > 5, f"{what}: the owner is checked before any setting")
                    continue
                check([c[0] for c in later] in ([], ["head_bucket"]), f"{what}: no bucket setting is written")
                check("iam." not in Path(env["STUB_CALLS"]).read_text(), f"{what}: no user or key is made")
                check(not (root / "secrets").exists() and (root / "ansible" / "hosts").read_text() == hosts,
                      f"{what}: the server repository is unchanged")
                if says != "AWS error":
                    check(p.stderr.strip().count("\n") == 0 and p.stderr.strip().endswith(
                        f"run: python3 scripts/{script} --bucket NEW-NAME --iam-user name --region {region}"),
                        f"{what}: one line gives the command to run with a different name")


def main() -> int:
    for tool in ("sops", "age-keygen"):
        if not shutil.which(tool):
            print(f"FAIL: {tool} is not installed")
            return 1

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        env = make_repo(root, sops=True)

        # Backup: the key goes into secrets/backup/config.env.sops, unseen.
        p = run("aws-backup-setup.py", ["--bucket", "b", "--iam-user", "u", "--write-config"], env)
        check(p.returncode == 0, f"aws-backup-setup exits 0 ({p.stderr.strip()[-200:]})")
        check(SECRET not in p.stdout + p.stderr, "aws-backup-setup does not print the secret key")
        check(not (root / "backup" / "config.env").exists(), "aws-backup-setup writes no plaintext backup/config.env")
        got = plain(root, "secrets/backup/config.env.sops", env)
        check(f"AWS_SECRET_ACCESS_KEY={SECRET}" in got and "AWS_ACCESS_KEY_ID=AKIASTUBKEYID" in got,
              "aws-backup-setup writes the key into secrets/backup/config.env.sops")
        check(SECRET not in (root / "secrets/backup/config.env.sops").read_text(), "the backup settings file is encrypted")

        # Log export: the key goes into the 0600 inventory and the sealed recovery set, unseen.
        p = run("aws-logs-setup.py", ["--bucket", "l", "--iam-user", "w", "--write-hosts"], env)
        check(p.returncode == 0, f"aws-logs-setup exits 0 ({p.stderr.strip()[-200:]})")
        check(SECRET not in p.stdout + p.stderr, "aws-logs-setup does not print the secret key")
        hosts = root / "ansible" / "hosts"
        check(f"log_export_aws_secret_access_key={SECRET}" in hosts.read_text(), "aws-logs-setup writes the key into the inventory")
        check(stat.S_IMODE(hosts.stat().st_mode) == 0o600, "the inventory is left at mode 0600")
        rec = plain(root, "secrets/recovery.sops", env)
        sealed = rec.split("ANSIBLE_HOSTS_B64=", 1)[1].strip() if "ANSIBLE_HOSTS_B64=" in rec else ""
        check(sealed and base64.b64decode(sealed).decode() == hosts.read_text(),
              "aws-logs-setup seals the inventory into secrets/recovery.sops")

        # SES: the token never on argv; the SMTP password into the gateway's settings, unseen.
        p = run("aws-ses-setup.py", ["--domain", "clinic.example", "--ntfy-url", "https://n.example/a",
                                     "--ntfy-token", NTFY_TOKEN], env)
        check(p.returncode != 0 and "--ntfy-token is refused" in p.stderr, "aws-ses-setup refuses a token on the command line")
        p = run("aws-ses-setup.py", ["--domain", "clinic.example", "--ntfy-url", "https://n.example/a",
                                     "--ntfy-token-stdin"], env, stdin=NTFY_TOKEN + "\n")
        check(p.returncode == 0, f"aws-ses-setup exits 0 ({p.stderr.strip()[-200:]})")
        out = p.stdout + p.stderr
        check(NTFY_TOKEN not in out, "aws-ses-setup does not print the ntfy token")
        got = plain(root, "secrets/apps/auth/.env.sops", env)
        pw_line = next((l for l in got.splitlines() if l.startswith("SMTP_PASSWORD=")), "")
        pw = pw_line.split("=", 1)[1] if pw_line else ""
        check(bool(pw) and pw not in out, "aws-ses-setup writes the SMTP password into SOPS and does not print it")
        check("SMTP_USERNAME=AKIASTUBKEYID" in got and "EMAIL_BACKEND=smtp" in got, "aws-ses-setup writes the email settings")
        check("production access: NO" in out, "aws-ses-setup reports a sandboxed account")
        check("put_email_identity_mail_from_attributes" in (root / "calls").read_text(), "a new domain gets its MAIL FROM name")

        # A MAIL FROM name that the domain already has is kept.
        for status in ("PENDING", "SUCCESS"):
            (root / "calls").unlink()
            p = run("aws-ses-setup.py", ["--domain", "clinic.example", "--no-bounce-alerts"],
                    dict(env, STUB_MAIL_FROM=f"bounce.clinic.example {status}"))
            to_add = p.stdout.split("=== DNS records to add ===")[-1].split("===")[0]
            check(p.returncode == 0 and "mail_from" not in (root / "calls").read_text(),
                  f"an existing MAIL FROM name is left alone ({status})")
            check("mail.clinic.example" not in p.stdout and ("bounce.clinic.example" in to_add) == (status == "PENDING")
                  and "bounce.clinic.example" in p.stdout, f"the records are for the name that is kept ({status})")

    # A tracked inventory: the key goes into secrets/host/vars.env.sops, the
    # bucket and region into ansible/inventory.yml, and ansible/hosts is left alone.
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        env = make_repo(root, sops=True)
        (root / "ansible" / "hosts").unlink()
        inv = root / "ansible" / "inventory.yml"
        inv.write_text("all:\n  children:\n    servers:\n      hosts:\n        clinic:\n"
                       "          ansible_host: 192.0.2.10\n          # Restricted mode.\n"
                       "          ansible_user: admin\n          log_export_aws_region: us-east-1\n")
        p = run("aws-logs-setup.py", ["--bucket", "l", "--iam-user", "w"], env)
        check(p.returncode == 0, f"aws-logs-setup with a tracked inventory exits 0 ({p.stderr.strip()[-200:]})")
        check(SECRET not in p.stdout + p.stderr, "aws-logs-setup (tracked) does not print the secret key")
        got = plain(root, "secrets/host/vars.env.sops", env)
        check(f"log_export_aws_secret_access_key={SECRET}" in got and "log_export_aws_access_key_id=AKIASTUBKEYID" in got,
              "aws-logs-setup writes the key into secrets/host/vars.env.sops")
        text = inv.read_text()
        check(SECRET not in text and "AKIASTUBKEYID" not in text, "the tracked inventory holds no key")
        check('log_export_s3_uri: "s3://l/logs"' in text and 'log_export_aws_region: "ap-southeast-2"' in text
              and "us-east-1" not in text, "aws-logs-setup sets the bucket and replaces the region in the inventory")
        check("# Restricted mode." in text, "the inventory's comments are kept")
        check(not (root / "ansible" / "hosts").exists(), "no plaintext ansible/hosts is written")

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        env = make_repo(root, sops=False)
        for script, args in (("aws-backup-setup.py", ["--bucket", "b", "--iam-user", "u"]),
                             ("aws-ses-setup.py", ["--domain", "c.example", "--ntfy-url", "https://n/a", "--ntfy-token-stdin"])):
            p = run(script, args, env, stdin=NTFY_TOKEN)
            calls = (root / "calls").read_text() if (root / "calls").exists() else ""
            check(p.returncode != 0 and "create_access_key" not in calls,
                  f"{script} without SOPS stops before minting a key")

    check_bucket_owner()

    if failures:
        print(f"{failures} check(s) failed")
        return 1
    print("all AWS setup script checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
