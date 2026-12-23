"""Helpers shared by the AWS setup scripts (aws-backup-setup.py, aws-logs-setup.py).

Each script is run from a server repository through a shim, so it adds its own
folder to sys.path before importing this module. Nothing here is run alone.
"""

from __future__ import annotations

import json
import os
import shlex
import sys
from pathlib import Path

RESET = "\033[0m"
BOLD = "\033[1m"
GREEN = "\033[32m"
YELLOW = "\033[33m"


def ok(message: str) -> None:
    print(f"  {GREEN}✓{RESET} {message}")


def skip(message: str) -> None:
    print(f"  {YELLOW}-{RESET} {message}")


def warn(message: str) -> None:
    print(f"  {YELLOW}!{RESET} {message}")


def section(title: str) -> None:
    print(f"\n{BOLD}{title}{RESET}")
    print("-" * len(title))


def server_root() -> Path:
    env = os.environ.get("SERVER_ROOT")
    return Path(env) if env else Path(__file__).resolve().parents[3]


def command_with_new_name(argv: list[str]) -> str:
    """The command that was run, with NEW-NAME in place of the bucket's name."""
    out = []
    for i, word in enumerate(argv[1:]):
        if word.startswith("--b") and "=" in word:
            word = "--bucket=NEW-NAME"
        elif i and argv[i] == "--bucket":
            word = "NEW-NAME"
        out.append(word)
    return shlex.join(["python3", f"scripts/{Path(argv[0]).name}", *out])


def claim_bucket(s3, bucket: str, account_id: str, create_args: dict) -> tuple[bool, dict]:
    """Create the bucket, or find it, and confirm that it belongs to this account.

    Returns (whether AWS said that the bucket was already there, the arguments
    that every later call on the bucket must pass). Exits before any setting or
    key is written when the account does not own the bucket. In us-east-1 AWS
    answers a repeated create with success, so ownership is always asked for
    and never taken from the answer to the create.
    """
    from botocore.exceptions import ClientError

    # One line each: new-server shows the last line of what a script prints.
    remedy = f"Choose a different bucket name, put it in place of NEW-NAME, and run: {command_with_new_name(sys.argv)}"
    existed = False
    try:
        s3.create_bucket(Bucket=bucket, **create_args)
    except ClientError as exc:
        code = exc.response["Error"]["Code"]
        if code == "BucketAlreadyExists":
            sys.exit(f"The bucket name {bucket} is already used by another AWS account, so this script has not "
                     f"written any setting or key. {remedy}")
        if code != "BucketAlreadyOwnedByYou":
            raise
        existed = True

    owned = {"Bucket": bucket, "ExpectedBucketOwner": account_id}
    try:
        s3.head_bucket(**owned)
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in ("403", "AccessDenied"):
            raise
        sys.exit(f"AWS did not confirm that the bucket {bucket} belongs to your account {account_id}, so this script "
                 f"has not written any setting or key. If you are signed in to the right account, {remedy[0].lower()}{remedy[1:]}")
    ok(f"The bucket belongs to your account: {account_id}")
    return existed, owned


def create_iam_user(iam, username: str, policy_name: str, policy_doc: dict, title: str = "IAM user",
                    policy_note: str = ""):
    """Create the user (or find it), apply its one inline policy and make a key if it has none.

    Returns (access key id, secret), or None when the user already had a key.
    """
    from botocore.exceptions import ClientError

    section(title)
    created = False

    try:
        iam.create_user(UserName=username)
        ok(f"Created IAM user: {username}")
        created = True
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "EntityAlreadyExists":
            skip(f"IAM user already exists: {username}")
        else:
            raise

    iam.put_user_policy(
        UserName=username,
        PolicyName=policy_name,
        PolicyDocument=json.dumps(policy_doc),
    )
    ok(f"Applied inline policy: {policy_name}{policy_note}")

    if not created:
        keys = iam.list_access_keys(UserName=username)["AccessKeyMetadata"]
        if keys:
            warn(
                f"User already has {len(keys)} access key(s); skipping key creation. "
                "Delete old keys in AWS first if you want a replacement."
            )
            return None

    access_key = iam.create_access_key(UserName=username)["AccessKey"]
    ok(f"Created access key: {access_key['AccessKeyId']}")
    return access_key["AccessKeyId"], access_key["SecretAccessKey"]
