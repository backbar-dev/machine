#!/usr/bin/env python3
"""webflow-key-watch.py -- compare GitHub's published web-flow key with the allow-list.

A server verifies the merge commits GitHub makes (a merge button, a Renovate
merge) against the primary fingerprints in `deploy_github_webflow_fingerprints`
(ansible/roles/deploy-user/defaults/main.yml). GitHub holds that key, and GitHub
can rotate it. This check, run weekly by .github/workflows/webflow-key-watch.yml,
fetches https://github.com/web-flow.gpg and reports:

  - a current key GitHub publishes that the allow-list does not name;
  - an allow-listed key GitHub no longer publishes, or that is revoked or expired;
  - an allow-listed key that expires within 60 days.

    python3 -I scripts/webflow-key-watch.py [--defaults FILE] [--key-file FILE]
            [--alerts-file FILE] [--today YYYY-MM-DD] [--days 60]

Fingerprints are read with `gpg --show-keys` in a throwaway home directory, so
nothing is imported. With --key-file the key is read from a file instead of
fetched (the tests do this).

Exit status: 0 when the allow-list and the published key agree, 1 when there is
an alert (each one is also written to --alerts-file), 3 when the key could not be
fetched or read (a warning, not an alert), 2 for a usage error.
"""
from __future__ import annotations

import argparse
import datetime as dt
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

URL = "https://github.com/web-flow.gpg"
ROOT = Path(__file__).resolve().parents[1]
DEFAULTS = ROOT / "ansible/roles/deploy-user/defaults/main.yml"
FPR = re.compile(r"^[0-9A-Fa-f]{40}$")


def listed_fingerprints(text: str) -> list[str]:
    """The fingerprints under deploy_github_webflow_fingerprints in a defaults file."""
    out, inside = [], False
    for line in text.splitlines():
        if re.match(r"^deploy_github_webflow_fingerprints:\s*$", line):
            inside = True
            continue
        if not inside:
            continue
        m = re.match(r"^\s*-\s*[\"']?([0-9A-Fa-f]{40})[\"']?\s*(#.*)?$", line)
        if m:
            if m.group(1).upper() not in out:
                out.append(m.group(1).upper())
        elif line.strip() and not line.lstrip().startswith("#"):
            break
    return out


def parse_colons(text: str) -> list[dict]:
    """The primary keys in `gpg --with-colons` output: fingerprint, expiry and state."""
    keys, want = [], None
    for line in text.splitlines():
        f = line.split(":")
        if f[0] == "pub":
            want = {"fpr": None, "validity": f[1], "expires": int(f[6]) if len(f) > 6 and f[6].isdigit() else None}
        elif f[0] == "fpr" and want is not None:
            want["fpr"] = f[9].upper()
            keys.append(want)
            want = None
        elif f[0] in ("sub", "ssb"):
            want = None
    return keys


def read_keys(armored: bytes) -> list[dict]:
    with tempfile.TemporaryDirectory() as home:
        proc = subprocess.run(
            ["gpg", "--homedir", home, "--batch", "--with-colons", "--show-keys"],
            input=armored, capture_output=True, timeout=60)
    if proc.returncode != 0:
        raise RuntimeError("gpg could not read the key file: " + proc.stderr.decode(errors="replace").strip()[:200])
    return parse_colons(proc.stdout.decode())


def evaluate(keys: list[dict], listed: list[str], today: dt.date, days: int = 60) -> list[str]:
    """The alerts, as sentences, for the published KEYS against the LISTED allow-list."""
    alerts, by_fpr = [], {k["fpr"]: k for k in keys}
    now = dt.datetime.combine(today, dt.time(), tzinfo=dt.timezone.utc).timestamp()

    def state(k):
        if k["validity"] == "r":
            return "revoked"
        if k["expires"] is not None and k["expires"] <= now:
            return "expired"
        return "current"

    for k in keys:
        if state(k) == "current" and k["fpr"] not in listed:
            alerts.append(f"GitHub publishes a web-flow key, {k['fpr']}, that deploy_github_webflow_fingerprints "
                          "does not list. Servers will refuse merges signed with it until it is added.")
    for fpr in listed:
        k = by_fpr.get(fpr)
        if k is None:
            alerts.append(f"The allow-listed web-flow key {fpr} is no longer in GitHub's published key file.")
            continue
        s = state(k)
        if s != "current":
            alerts.append(f"The allow-listed web-flow key {fpr} is {s}.")
        elif k["expires"] is not None:
            left = (dt.datetime.fromtimestamp(k["expires"], dt.timezone.utc).date() - today).days
            if left < days:
                when = dt.datetime.fromtimestamp(k["expires"], dt.timezone.utc).date()
                alerts.append(f"The allow-listed web-flow key {fpr} expires on {when}, in {left} days.")
    if not any(state(k) == "current" for k in keys):
        alerts.append("GitHub's published web-flow key file holds no current key.")
    return alerts


def fetch() -> bytes:
    req = urllib.request.Request(URL, headers={"User-Agent": "backbar-webflow-key-watch"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--defaults", default=str(DEFAULTS), help="the deploy-user defaults file")
    ap.add_argument("--key-file", help="read the key from this file instead of fetching it")
    ap.add_argument("--alerts-file", help="write each alert on its own line to this file")
    ap.add_argument("--today", help="the date to judge expiry against (default: today, UTC)")
    ap.add_argument("--days", type=int, default=60, help="alert when a listed key expires within this many days")
    args = ap.parse_args(argv)
    try:
        today = dt.date.fromisoformat(args.today) if args.today else dt.datetime.now(dt.timezone.utc).date()
    except ValueError:
        print("webflow-key-watch: --today must be YYYY-MM-DD", file=sys.stderr)
        return 2
    try:
        listed = listed_fingerprints(Path(args.defaults).read_text(encoding="utf-8"))
    except OSError as exc:
        print(f"webflow-key-watch: cannot read {args.defaults}: {exc}", file=sys.stderr)
        return 2
    if not listed:
        print("webflow-key-watch: no fingerprints found in the defaults file", file=sys.stderr)
        return 2
    try:
        armored = Path(args.key_file).read_bytes() if args.key_file else fetch()
        keys = read_keys(armored)
    except (OSError, urllib.error.URLError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"webflow-key-watch: could not read the published key: {exc}")
        return 3
    alerts = evaluate(keys, listed, today, args.days)
    if args.alerts_file:
        Path(args.alerts_file).write_text("".join(a + "\n" for a in alerts), encoding="utf-8")
    for a in alerts:
        print(f"webflow-key-watch: ALERT: {a}")
    print(f"webflow-key-watch: {len(keys)} published key(s), {len(listed)} listed, {len(alerts)} alert(s)")
    return 1 if alerts else 0


if __name__ == "__main__":
    sys.exit(main())
