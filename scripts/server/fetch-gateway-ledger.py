#!/usr/bin/env python3
"""fetch-gateway-ledger.py -- fetch the newest log archive that holds a
sign-in gateway's record of removals, for a host rebuild.

The gateway keeps its record of removals (passkeys, cards, authenticators,
roles, list memberships) in the ledger/ of its restore guard, a volume the
backups leave out. The log export copies that directory off the box every
hour with the logs (docs/09, "The gateway after a restore"). After a host
rebuild, restore.sh puts the newest copy back before the gateway starts on
the restored database, so that the removals made since the backup are made
again.

This lists <s3-uri>/<host>/<year>/logs-<host>-<stamp>.tar.zst, newest first,
downloads each in turn, and keeps, for each guard volume asked for with
--volume (default deploy_auth_guard), the newest copy of its ledger
(files/var/lib/docker/volumes/<volume>/_data/ledger/revocations.jsonl),
taken only from a regular-file member. The copies are written to --out as
one plain tar in the same layout; pass it to restore.sh with
--gateway-ledger. Each copy's newest line time is printed, to set beside the
backup's time. Nothing is printed from inside the archive: each ledger
line is sealed with the gateway's DATA_ENCRYPTION_KEY, and the gateway
refuses a line it did not seal.

The box's own log-export credentials can only write, so this runs on the
laptop with credentials that can read the log bucket (the owner's AWS
profile: AWS_PROFILE, or the usual environment variables).

    python3 scaffold/scripts/server/fetch-gateway-ledger.py \\
        --s3-uri s3://myorg-vps-logs/prod-host1 --host prod-host1 --out ledger.tar

--s3-uri is the inventory's log_export_s3_uri, and --host the old box's
short host name (vps_hostname, or its inventory name). --max-archives limits
how far back it looks (default 96, four days of hourly archives); the
gateway writes a checkpoint to its ledger every hour, so the newest archive
normally holds one.
"""
import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

LEDGER = re.compile(r"^(\./)?files/var/lib/docker/volumes/([^/]+_guard)/_data/ledger/revocations\.jsonl$")


def regular_ledgers(path):
    """{volume: member} for the ledger members stored as regular files."""
    out = subprocess.run(["tar", "-tvf", path], capture_output=True, text=True, check=False)
    if out.returncode != 0:
        raise RuntimeError(f"tar could not list {path}: {out.stderr.strip()}")
    found = {}
    for line in out.stdout.splitlines():
        parts = line.split()
        if not parts or not parts[0].startswith("-"):
            continue
        m = LEDGER.match(parts[-1])
        if m:
            found[m.group(2)] = parts[-1]
    return found


def newest_time(path):
    t = 0
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                t = max(t, int(json.loads(line).get("t") or 0))
            except (ValueError, AttributeError, TypeError):
                pass
    if t > 10**11:
        t //= 1000
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if t else "an unknown time"


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--s3-uri", required=True, help="the log bucket and prefix (log_export_s3_uri)")
    ap.add_argument("--host", required=True, help="the old box's short host name")
    ap.add_argument("--out", required=True, help="where to write the tar of ledger copies")
    ap.add_argument("--volume", action="append", default=[],
                    help="a guard volume to fetch (repeat for each gateway; default deploy_auth_guard)")
    ap.add_argument("--max-archives", type=int, default=96)
    args = ap.parse_args(argv)
    want = args.volume or ["deploy_auth_guard"]
    for v in want:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*_guard", v):
            sys.exit(f"fetch-gateway-ledger: --volume {v} is not a guard volume name")

    m = re.fullmatch(r"s3://([^/]+)/?(.*)", args.s3_uri)
    if not m:
        sys.exit("fetch-gateway-ledger: --s3-uri must look like s3://bucket[/prefix]")
    bucket, prefix = m.group(1), m.group(2).strip("/")
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", args.host):
        sys.exit("fetch-gateway-ledger: --host must be a plain host name")
    try:
        import boto3
    except ImportError:
        sys.exit("fetch-gateway-ledger: needs boto3 (python3 -m pip install boto3)")
    s3 = boto3.client("s3")

    base = f"{prefix}/{args.host}/" if prefix else f"{args.host}/"
    year = datetime.datetime.now(datetime.timezone.utc).year
    keys = []
    for y in (year, year - 1):
        pages = s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=f"{base}{y}/logs-{args.host}-")
        for page in pages:
            keys += [o["Key"] for o in page.get("Contents", []) if o["Key"].endswith(".tar.zst")]
    if not keys:
        sys.exit(f"fetch-gateway-ledger: no log archives under s3://{bucket}/{base}; check --s3-uri and --host")
    # logs-<host>-<YYYYmmddTHHMMSSZ>.tar.zst: the name sorts by time.
    keys.sort(key=lambda k: k.rsplit("/", 1)[-1], reverse=True)

    work = tempfile.mkdtemp(prefix="gateway-ledger-")
    got = {}  # volume -> (local file, archive key)
    try:
        for key in keys[: args.max_archives]:
            local = os.path.join(work, "a.tar.zst")
            s3.download_file(bucket, key, local)
            for vol, member in regular_ledgers(local).items():
                if vol not in want or vol in got:
                    continue
                dest = os.path.join(work, vol)
                os.makedirs(dest)
                if subprocess.run(["tar", "-xf", local, "-C", dest, member], check=False).returncode != 0:
                    sys.exit(f"fetch-gateway-ledger: could not extract {member} from {key}")
                f = os.path.join(dest, member[2:] if member.startswith("./") else member)
                if not os.path.isfile(f) or os.path.islink(f):
                    sys.exit(f"fetch-gateway-ledger: {member} in {key} is not a regular file")
                got[vol] = (f, key)
            if len(got) == len(want):
                break
        missing = [v for v in want if v not in got]
        if missing:
            sys.exit(f"fetch-gateway-ledger: none of the newest {min(len(keys), args.max_archives)} archives holds a ledger for "
                     f"{', '.join(missing)}. Check that log_export_extra_paths names each guard's ledger/, or raise --max-archives.")
        with tarfile.open(args.out, "w") as tar:
            for vol, (f, key) in sorted(got.items()):
                tar.add(f, arcname=f"files/var/lib/docker/volumes/{vol}/_data/ledger/revocations.jsonl", recursive=False)
                print(f"fetch-gateway-ledger: {vol}: from s3://{bucket}/{key}, the newest line from {newest_time(f)}")
        os.chmod(args.out, 0o600)
        print(f"fetch-gateway-ledger: written to {args.out}; pass it to restore.sh with --gateway-ledger")
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
