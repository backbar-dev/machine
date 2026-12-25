#!/usr/bin/env python3
"""
Provision the AWS destination for off-host log export (scaffold log-export role).

This script is intended to run on your local machine, not on the VPS.
It creates or updates:
  - one dedicated S3 bucket with Object Lock (WORM) and versioning enabled
  - a default Object Lock retention period (12 months by default) so uploaded
    log archives cannot be modified or deleted until they age out — even by
    the uploading credentials, and (in governance mode) only by admins with
    s3:BypassGovernanceRetention before then
  - lifecycle rules that expire objects shortly AFTER their lock expires, so
    evidence is kept exactly as long as required without unbounded cost
  - one dedicated IAM user whose inline policy allows s3:PutObject on the
    logs/ prefix and NOTHING else — no read, no delete, no list, no lifecycle
  - one access key for that user, if it has none

The write-only user + Object Lock is what turns "off-host" into
"tamper-evident, delete-resistant" (ISM-1988/1815): a compromised VPS can stop
future exports (visible, because exports are daily) but cannot rewrite history.

The new key is never printed. On a server whose inventory is tracked
(ansible/inventory.yml, docs/05 "Where the inventory lives"), the key id and
secret go into secrets/host/vars.env.sops through set-app-secret.sh --host,
and the bucket URI and region become host variables in ansible/inventory.yml;
commit both. Otherwise the key is written into the older gitignored
ansible/hosts (mode 0600), which is then sealed into secrets/recovery.sops
when the repo keeps its recovery set in SOPS.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True  # a release stays as its manifest lists it

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from aws_setup_common import BOLD, GREEN, RESET, claim_bucket, create_iam_user as _create_iam_user, ok, section, server_root, skip, warn  # noqa: E402


def logs_policy(bucket: str) -> dict:
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "LogArchiveWriteOnly",
                "Effect": "Allow",
                "Action": ["s3:PutObject"],
                "Resource": f"arn:aws:s3:::{bucket}/logs/*",
            }
        ],
    }


def create_bucket(s3, bucket: str, region: str, retention_days: int, mode: str,
                  account_id: str) -> None:
    section("S3 bucket (Object Lock)")
    kwargs = {"ObjectLockEnabledForBucket": True}
    if region != "us-east-1":
        kwargs["CreateBucketConfiguration"] = {"LocationConstraint": region}
    existed, owned = claim_bucket(s3, bucket, account_id, kwargs)
    if existed:
        skip(f"Bucket already exists: {bucket} (will apply/verify Object Lock config)")
        # Object Lock on an existing bucket requires versioning first.
        s3.put_bucket_versioning(**owned, VersioningConfiguration={"Status": "Enabled"})
        # Object Lock can ONLY be enabled at bucket creation. If this
        # pre-existing bucket was made without it, the put_object_lock_
        # configuration below fails with a cryptic InvalidBucketState —
        # detect it here and fail with an actionable message instead.
        try:
            s3.get_object_lock_configuration(**owned)
        except ClientError as lock_exc:
            if lock_exc.response["Error"]["Code"] == "ObjectLockConfigurationNotFoundError":
                sys.exit(
                    f"Bucket {bucket} already exists WITHOUT Object Lock. Object Lock "
                    "cannot be added to an existing bucket — choose a new --bucket name "
                    "(a dedicated *-logs bucket is recommended) or delete and recreate it."
                )
            raise
    else:
        ok(f"Created bucket with Object Lock: {bucket}")

    s3.put_object_lock_configuration(
        **owned,
        ObjectLockConfiguration={
            "ObjectLockEnabled": "Enabled",
            "Rule": {"DefaultRetention": {"Mode": mode, "Days": retention_days}},
        },
    )
    ok(f"Default Object Lock retention: {mode} {retention_days} days")

    s3.put_public_access_block(
        **owned,
        PublicAccessBlockConfiguration={
            "BlockPublicAcls": True,
            "IgnorePublicAcls": True,
            "BlockPublicPolicy": True,
            "RestrictPublicBuckets": True,
        },
    )
    ok("Enabled block public access")

    s3.put_bucket_encryption(
        **owned,
        ServerSideEncryptionConfiguration={
            "Rules": [
                {
                    "ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"},
                    "BucketKeyEnabled": True,
                }
            ]
        },
    )
    ok("Enabled default SSE-S3 encryption")

    # Expire objects a month after their lock lapses: retention is exact,
    # storage cost is bounded. Noncurrent versions (e.g. the re-uploaded
    # hash-chain.log) age out on the same clock.
    expire_days = retention_days + 30
    s3.put_bucket_lifecycle_configuration(
        **owned,
        LifecycleConfiguration={
            "Rules": [
                {
                    "ID": "expire-after-lock",
                    "Status": "Enabled",
                    "Filter": {"Prefix": "logs/"},
                    "Expiration": {"Days": expire_days},
                    "NoncurrentVersionExpiration": {"NoncurrentDays": expire_days},
                },
                {
                    "ID": "expire-incomplete-multipart",
                    "Status": "Enabled",
                    "Filter": {"Prefix": ""},
                    "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 7},
                },
            ]
        },
    )
    ok(f"Lifecycle: expire archives {expire_days} days after upload (lock + 30)")


def update_hosts_file(path: Path, updates: dict) -> None:
    """Replace/uncomment matching key= lines in an INI inventory, else insert the
    keys under [servers:vars] (they are group vars). Modelled on
    aws-backup-setup.py:update_env_file but INI-section aware."""
    lines = path.read_text().splitlines() if path.exists() else []
    remaining = dict(updates)
    result: list[str] = []

    for line in lines:
        replaced = False
        for key, value in list(remaining.items()):
            # Match an active "key=" or a commented "# key=" example line.
            if re.match(rf"^\s*#?\s*{re.escape(key)}=", line):
                result.append(f"{key}={value}")
                remaining.pop(key)
                replaced = True
                break
        if not replaced:
            result.append(line)

    if remaining:
        out: list[str] = []
        inserted = False
        for line in result:
            out.append(line)
            if not inserted and line.strip() == "[servers:vars]":
                for key, value in remaining.items():
                    out.append(f"{key}={value}")
                inserted = True
        if not inserted:
            if out and out[-1] != "":
                out.append("")
            out.append("[servers:vars]")
            for key, value in remaining.items():
                out.append(f"{key}={value}")
        result = out

    path.write_text("\n".join(result) + "\n")


def sops_ready(root: Path) -> bool:
    """True when .sops.yaml exists with real recipients (no placeholders)."""
    sops_yaml = root / ".sops.yaml"
    if not sops_yaml.is_file():
        return False
    live = "\n".join(l for l in sops_yaml.read_text().splitlines() if not l.lstrip().startswith("#"))
    return not re.search(r"<[a-z ]*public key>", live)


def seal_inventory(root: Path, hosts: Path) -> None:
    """Store the inventory in secrets/recovery.sops (ANSIBLE_HOSTS_B64), unseen."""
    helper = Path(__file__).resolve().parent / "set-app-secret.sh"
    value = base64.b64encode(hosts.read_bytes()).decode("ascii")
    proc = subprocess.run(["bash", str(helper), "--recovery", "ANSIBLE_HOSTS_B64"], input=value,
                          text=True, env=dict(os.environ, SERVER_ROOT=str(root)), capture_output=True)
    if proc.returncode != 0:
        warn("Could not seal the inventory into secrets/recovery.sops: " + proc.stderr.strip())
        warn("Seal it by hand: base64 < ansible/hosts | tr -d '\\n' | bash scripts/set-app-secret.sh --recovery ANSIBLE_HOSTS_B64")
    else:
        ok("Sealed the inventory into secrets/recovery.sops (encrypted); commit it")


def write_hosts(hosts_path: Path, bucket: str, region: str, creds) -> None:
    section(f"Write host vars into {hosts_path}")
    if creds is None:
        warn(
            "IAM user already has an access key; its secret is unrecoverable from AWS, "
            f"so {hosts_path} was NOT written. Delete the old key in AWS and re-run to "
            "mint and write a fresh one."
        )
        return
    access_key_id, secret_access_key = creds
    update_hosts_file(
        hosts_path,
        {
            "log_export_s3_uri": f"s3://{bucket}/logs",
            "log_export_aws_access_key_id": access_key_id,
            "log_export_aws_secret_access_key": secret_access_key,
            "log_export_aws_region": region,
        },
    )
    os.chmod(hosts_path, 0o600)
    ok(f"Wrote log_export_* into {hosts_path} (the secret key is not shown)")
    print(f"  log_export_s3_uri=s3://{bucket}/logs")
    print(f"  log_export_aws_access_key_id={access_key_id}")
    print(f"  log_export_aws_region={region}")


def set_inventory_vars(path: Path, updates: dict) -> None:
    """Set host variables in a tracked YAML inventory with one host, keeping its
    comments: replace a "key:" line under the host, else add the key just
    below the host's name. Values are written as quoted YAML strings."""
    try:
        import yaml
    except ImportError:
        sys.exit("PyYAML is not installed. Run: pip install pyyaml")
    hosts = (((yaml.safe_load(path.read_text()) or {}).get("all") or {}).get("children") or {}) \
        .get("servers", {}).get("hosts") or {}
    if len(hosts) != 1:
        sys.exit(f"{path} must list exactly one host under all.children.servers.hosts")
    host = next(iter(hosts))
    lines = path.read_text().splitlines()
    start = next(i for i, l in enumerate(lines) if re.match(rf"^\s+{re.escape(host)}:\s*$", l))
    indent = len(lines[start]) - len(lines[start].lstrip()) + 2
    end = start + 1
    while end < len(lines) and (not lines[end].strip() or lines[end].lstrip().startswith("#")
                                or len(lines[end]) - len(lines[end].lstrip()) >= indent):
        end += 1
    for key, value in updates.items():
        line = " " * indent + f"{key}: {json.dumps(value)}"
        hit = next((i for i in range(start + 1, end) if re.match(rf"^\s{{{indent}}}{re.escape(key)}:", lines[i])), None)
        if hit is None:
            lines.insert(start + 1, line)
            end += 1
        else:
            lines[hit] = line
    # In one step, so that a run that is killed leaves no half of the inventory.
    path = path.resolve()
    new = path.with_name(path.name + ".new")
    with open(new, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
        f.flush()
        os.fsync(f.fileno())
    new.chmod(path.stat().st_mode & 0o777)
    new.replace(path)


def set_host_secret(root: Path, name: str, value: str) -> None:
    """Write one site-play variable into secrets/host/vars.env.sops, unseen."""
    helper = Path(__file__).resolve().parent / "set-app-secret.sh"
    proc = subprocess.run(["bash", str(helper), "--host", name], input=value, text=True,
                          env=dict(os.environ, SERVER_ROOT=str(root)), capture_output=True)
    if proc.returncode != 0:
        sys.exit(f"Could not write {name} into secrets/host/vars.env.sops: {proc.stderr.strip()}\n"
                 f"The key exists in AWS; delete it there and re-run once SOPS works.")


def write_tracked(root: Path, inventory: Path, bucket: str, region: str, creds) -> None:
    section(f"Write host variables into {inventory.relative_to(root)} and secrets/host/vars.env.sops")
    if creds is None:
        warn("IAM user already has an access key; its secret is unrecoverable from AWS, so nothing "
             "was written. Delete the old key in AWS and re-run to mint and write a fresh one.")
        return
    access_key_id, secret_access_key = creds
    set_host_secret(root, "log_export_aws_access_key_id", access_key_id)
    set_host_secret(root, "log_export_aws_secret_access_key", secret_access_key)
    set_inventory_vars(inventory, {"log_export_s3_uri": f"s3://{bucket}/logs", "log_export_aws_region": region})
    ok("Wrote the key into secrets/host/vars.env.sops (encrypted; the secret is not shown)")
    ok(f"Set log_export_s3_uri and log_export_aws_region in {inventory.relative_to(root)}")
    print("  Commit ansible/inventory.yml and secrets/host/vars.env.sops.")


def create_iam_user(iam, username: str, policy_name: str, policy_doc: dict):
    return _create_iam_user(iam, username, policy_name, policy_doc, title='IAM user (write-only)', policy_note=' (s3:PutObject on logs/ only)')


def print_next_steps(tracked: bool = False) -> None:
    section("Then")
    if tracked:
        print("  1. Run the site play: bash scripts/site-play.sh scaffold/ansible/site-quick.yml")
    else:
        print("  1. Re-run the site play: ansible-playbook -i ansible/hosts scaffold/ansible/site-quick.yml")
    print("  2. First export: ssh <host> 'sudo systemctl start log-export.service'")
    print("  3. Verify: ssh <host> 'sudo tail /var/lib/log-export/hash-chain.log'")

    section("Important notes")
    print("  - The uploader CANNOT read, list or delete — verify uploads from your")
    print("    admin credentials (aws s3 ls), not from the VPS.")
    print("  - Governance mode: admins with s3:BypassGovernanceRetention can undo a")
    print("    mistake; use --compliance for a lock even account admins cannot lift")
    print("    (test costs/sizing first — compliance-mode objects are immovable).")
    print("  - Keep this bucket separate from the backup bucket: different threat")
    print("    model, different credentials, different retention.")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Provision the Object-Locked S3 bucket + write-only IAM user for off-host log export."
    )
    parser.add_argument("--bucket", required=True, help="S3 bucket for log archives")
    parser.add_argument("--iam-user", required=True, help="Dedicated write-only IAM username")
    parser.add_argument("--region", default="ap-southeast-2", help="AWS region")
    parser.add_argument("--profile", default=None, help="AWS profile from ~/.aws/config")
    parser.add_argument(
        "--retention-days",
        type=int,
        default=366,
        help="Default Object Lock retention in days (ISM-1988 needs >= 12 months searchable)",
    )
    parser.add_argument(
        "--compliance",
        action="store_true",
        help="Use COMPLIANCE mode (immutable for everyone, incl. account admins) instead of GOVERNANCE",
    )
    parser.add_argument(
        "--policy-name",
        default=None,
        help="Inline IAM policy name (defaults to <iam-user>-policy)",
    )
    parser.add_argument(
        "--write-hosts",
        action="store_true",
        help="Accepted for older commands; the key is always written into the inventory, never printed",
    )
    parser.add_argument(
        "--hosts-path",
        default="ansible/hosts",
        help="Inventory file to update, relative to the server repo (default: ansible/hosts)",
    )
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    policy_name = args.policy_name or f"{args.iam_user}-policy"
    mode = "COMPLIANCE" if args.compliance else "GOVERNANCE"
    root = server_root()
    hosts_path = Path(args.hosts_path)
    if not hosts_path.is_absolute():
        hosts_path = root / hosts_path
    tracked = root / "ansible" / "inventory.yml"
    use_tracked = tracked.is_file() and args.hosts_path == "ansible/hosts"
    if use_tracked and not sops_ready(root):
        sys.exit("Not changed anything in AWS: ansible/inventory.yml is tracked, so the key goes into "
                 "secrets/host/vars.env.sops, and .sops.yaml is missing or still holds placeholders.")
    if not use_tracked and not hosts_path.is_file():
        sys.exit(f"Not changed anything in AWS: {hosts_path} not found. "
                 "Copy ansible/hosts.example to ansible/hosts and set the host first; "
                 "the new key is written there and is not shown.")

    try:
        global boto3, ClientError
        import boto3
        from botocore.exceptions import ClientError
    except ImportError:
        sys.exit("boto3 is not installed. Run: pip install boto3")

    print(f"\n{BOLD}AWS log-export setup{RESET}")
    print(f"  Bucket:    {args.bucket}")
    print(f"  IAM user:  {args.iam_user}")
    print(f"  Region:    {args.region}")
    print(f"  Retention: {mode} {args.retention_days} days")
    if args.profile:
        print(f"  Profile:   {args.profile}")

    try:
        session = boto3.Session(profile_name=args.profile, region_name=args.region)
        sts = session.client("sts")
        account_id = sts.get_caller_identity()["Account"]
        print(f"  Account:   {account_id}")
        s3 = session.client("s3")
        iam = session.client("iam")
    except ClientError as exc:
        sys.exit(f"AWS authentication failed: {exc}")

    try:
        create_bucket(s3, args.bucket, args.region, args.retention_days, mode, account_id)
        creds = create_iam_user(iam, args.iam_user, policy_name, logs_policy(args.bucket))
    except ClientError as exc:
        sys.exit(f"AWS error: {exc}")

    if use_tracked:
        write_tracked(root, tracked, args.bucket, args.region, creds)
    else:
        write_hosts(hosts_path, args.bucket, args.region, creds)
        if creds is not None and sops_ready(root):
            seal_inventory(root, hosts_path)
    print_next_steps(use_tracked)

    print(f"\n{GREEN}Done.{RESET}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
