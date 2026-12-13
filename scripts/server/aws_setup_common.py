"""Helpers shared by the AWS setup scripts (aws-backup-setup.py, aws-logs-setup.py).

Each script is run from a server repository through a shim, so it adds its own
folder to sys.path before importing this module. Nothing here is run alone.
"""

from __future__ import annotations

import json
import os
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
