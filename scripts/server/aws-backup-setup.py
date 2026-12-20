#!/usr/bin/env python3
"""
Provision AWS resources for the backup flow used by this server template.

This script is intended to run on your local machine, not on the VPS.
It creates or updates:
  - one dedicated S3 bucket for backup repositories
  - one dedicated IAM user for backup access
  - one inline IAM policy scoped to that bucket
  - one access key for the IAM user, if the user has no existing keys

The new access key goes straight into the server repo's encrypted restic
settings, secrets/backup/config.env.sops, through set-app-secret.sh: the
secret is never printed and never written to a plaintext file. The repo must
already use SOPS with the owner and recovery keys in .sops.yaml
(secrets/README.md); the script checks that before it mints a key.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from aws_setup_common import BOLD, GREEN, RESET, create_iam_user as _create_iam_user, ok, section, server_root, skip, warn  # noqa: E402


def backup_policy(bucket: str) -> dict:
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "BackupBucketObjects",
                "Effect": "Allow",
                "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
                "Resource": f"arn:aws:s3:::{bucket}/backups/*",
            },
            {
                "Sid": "BackupBucketList",
                "Effect": "Allow",
                "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
                "Resource": f"arn:aws:s3:::{bucket}",
                "Condition": {"StringLike": {"s3:prefix": "backups/*"}},
            },
        ],
    }


def create_bucket(s3, bucket: str, region: str) -> None:
    section("S3 bucket")
    try:
        kwargs = {"Bucket": bucket}
        if region != "us-east-1":
            kwargs["CreateBucketConfiguration"] = {"LocationConstraint": region}
        s3.create_bucket(**kwargs)
        ok(f"Created bucket: {bucket}")
    except ClientError as exc:
        code = exc.response["Error"]["Code"]
        if code in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
            skip(f"Bucket already exists: {bucket}")
        else:
            raise

    s3.put_public_access_block(
        Bucket=bucket,
        PublicAccessBlockConfiguration={
            "BlockPublicAcls": True,
            "IgnorePublicAcls": True,
            "BlockPublicPolicy": True,
            "RestrictPublicBuckets": True,
        },
    )
    ok("Enabled block public access")

    s3.put_bucket_versioning(
        Bucket=bucket,
        VersioningConfiguration={"Status": "Enabled"},
    )
    ok("Enabled bucket versioning")

    s3.put_bucket_encryption(
        Bucket=bucket,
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

    s3.put_bucket_lifecycle_configuration(
        Bucket=bucket,
        LifecycleConfiguration={
            "Rules": [
                {
                    "ID": "expire-incomplete-multipart",
                    "Status": "Enabled",
                    "Filter": {"Prefix": ""},
                    "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 7},
                },
                {
                    "ID": "expire-old-noncurrent-versions",
                    "Status": "Enabled",
                    "Filter": {"Prefix": ""},
                    "NoncurrentVersionExpiration": {"NoncurrentDays": 90},
                },
            ]
        },
    )
    ok("Applied lifecycle rules for multipart uploads and old noncurrent versions")


def sops_ready(root: Path) -> str | None:
    """Return why the repo cannot take an encrypted setting yet, or None."""
    sops_yaml = root / ".sops.yaml"
    if not sops_yaml.is_file():
        return (f"{root} has no .sops.yaml. This script writes the key into "
                "secrets/backup/config.env.sops; set up SOPS first (secrets/README.md).")
    live = "\n".join(l for l in sops_yaml.read_text().splitlines() if not l.lstrip().startswith("#"))
    holders = sorted(set(re.findall(r"<[a-z ]*public key>", live)))
    if holders:
        return (".sops.yaml still holds placeholder recipients (" + ", ".join(holders) + "). "
                "Put the owner and recovery public keys in it first (secrets/README.md).")
    return None


def sops_set(root: Path, target: list[str], key: str, value: str) -> None:
    """Write KEY=value into a SOPS file through set-app-secret.sh (value on stdin)."""
    helper = Path(__file__).resolve().parent / "set-app-secret.sh"
    env = dict(os.environ, SERVER_ROOT=str(root))
    proc = subprocess.run(["bash", str(helper), *target, key], input=value, text=True,
                          env=env, capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(f"set-app-secret.sh {' '.join(target)} {key} failed: {proc.stderr.strip()}")


def create_iam_user(iam, username: str, policy_name: str, policy_doc: dict):
    return _create_iam_user(iam, username, policy_name, policy_doc, title='IAM user', policy_note='')


def print_next_steps(bucket: str, region: str, creds) -> None:
    section("Settings")
    if creds is None:
        print("  No new access key was made, so secrets/backup/config.env.sops was not changed.")
    else:
        print(f"  AWS_ACCESS_KEY_ID={creds[0]}  (the secret key is in secrets/backup/config.env.sops, not shown)")
    print(f"  AWS_DEFAULT_REGION={region}")

    section("Each database's backup settings")
    print("  One file per database, secrets/backup/services/<service>.env.sops, holding:")
    print(f"    RESTIC_REPOSITORY=s3:s3.amazonaws.com/{bucket}/backups/<service>")
    print("    CONTAINER_NAME=<exact container name or compose service/container stem>")
    print("  Generate each repository password without seeing it:")
    print("    openssl rand -base64 33 | bash scripts/set-app-secret.sh --backup <service> RESTIC_PASSWORD")

    section("Important note")
    print("  This helper scopes backup IAM access to the bucket's backups/ prefix only.")
    print("  KEEP_DAILY / KEEP_WEEKLY / KEEP_MONTHLY control snapshot retention only.")
    print("  The backup run schedule is configured separately in Ansible via backup_schedule (default: hourly).")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Provision AWS bucket and IAM user for server backups."
    )
    parser.add_argument("--bucket", required=True, help="S3 bucket for Restic repositories")
    parser.add_argument("--iam-user", required=True, help="Dedicated IAM username for backups")
    parser.add_argument("--region", default="ap-southeast-2", help="AWS region")
    parser.add_argument("--profile", default=None, help="AWS profile from ~/.aws/config")
    parser.add_argument(
        "--policy-name",
        default=None,
        help="Inline IAM policy name (defaults to <iam-user>-policy)",
    )
    parser.add_argument(
        "--write-config",
        action="store_true",
        help="Accepted for older commands; the key is always written into secrets/backup/config.env.sops",
    )
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    policy_name = args.policy_name or f"{args.iam_user}-policy"
    root = server_root()
    not_ready = sops_ready(root)
    if not_ready:
        sys.exit(f"Not changed anything in AWS: {not_ready}")

    try:
        global boto3, ClientError
        import boto3
        from botocore.exceptions import ClientError
    except ImportError:
        sys.exit("boto3 is not installed. Run: pip install boto3")

    print(f"\n{BOLD}AWS backup setup{RESET}")
    print(f"  Bucket:    {args.bucket}")
    print(f"  IAM user:  {args.iam_user}")
    print(f"  Region:    {args.region}")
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
        create_bucket(s3, args.bucket, args.region)
        creds = create_iam_user(iam, args.iam_user, policy_name, backup_policy(args.bucket))
    except ClientError as exc:
        sys.exit(f"AWS error: {exc}")

    if creds is None:
        warn("No new secret access key was created, so the encrypted settings are unchanged.")
    else:
        try:
            for key, value in (("AWS_ACCESS_KEY_ID", creds[0]),
                               ("AWS_SECRET_ACCESS_KEY", creds[1]),
                               ("AWS_DEFAULT_REGION", args.region)):
                sops_set(root, ["--backup-config"], key, value)
        except RuntimeError as exc:
            sys.exit(f"{exc}\nThe new access key {creds[0]} could not be saved and its secret is not "
                     "shown. Delete that key on the IAM user in AWS, fix the cause above, and re-run.")
        ok("Wrote the key into secrets/backup/config.env.sops (encrypted)")

    print_next_steps(args.bucket, args.region, creds)

    section("Manual next steps")
    print("  1. Commit secrets/backup/ signed and push; the deploy installs it into /etc/restic.")
    print("  2. Add a secrets/backup/services/<service>.env.sops for each database (above).")
    print("  3. Run the site play with scripts/site-play.sh, which reads ansible/inventory.yml (provision.sh does this).")
    print("     The credentials stay in the encrypted secrets/backup/ files, never in a tracked file or on a command line.")

    print(f"\n{GREEN}Done.{RESET}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
