#!/usr/bin/env python3
"""domain-expiry-watch.py -- warn before a domain registration lapses.

Reads the `domains:` list from a declared file (the file is a repository's
vault.yaml, or any YAML file with the same `domains:` key; see
docs/handover.md), asks RDAP for each domain's expiration event, and reports:

  - a domain that expires, or whose `renews:` date falls, within 60 days;
  - a domain whose registry does not publish an expiry (auDA does not, for
    .au names) and which has no `renews:` date to fall back on;
  - a domain whose RDAP server has been unreachable for 7 days or more.

An RDAP server that cannot be reached is only a warning until it has been
unreachable for 7 days. The first failure of each domain is kept in a small
state file (--state), which the weekly workflow restores and saves.

    python3 -I scripts/domain-expiry-watch.py --file FILE [--state FILE]
            [--alerts-file FILE] [--today YYYY-MM-DD] [--days 60]

RDAP is queried through https://rdap.org/domain/<name>, which follows the IANA
bootstrap to the registry's own server.

Exit status: 0 when nothing needs a person, 1 when there is an alert (each is
also written to --alerts-file), 2 for a usage error or an unreadable file.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - reported at run time
    yaml = None

BASE = "https://rdap.org/domain/"
NAME = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


def load_domains(data) -> list[dict]:
    """The domains in a parsed file: each a dict with `name` and an optional `renews` date."""
    entries = (data or {}).get("domains") if isinstance(data, dict) else None
    out = []
    for i, e in enumerate(entries or []):
        if isinstance(e, str):
            e = {"name": e}
        if not isinstance(e, dict) or not isinstance(e.get("name"), str):
            raise ValueError(f"domains[{i}] must be a name or a mapping with a name")
        name = e["name"].strip().lower()
        if not NAME.match(name):
            raise ValueError(f"domains[{i}]: '{e['name']}' is not a domain name")
        renews = e.get("renews")
        if isinstance(renews, str):
            try:
                renews = dt.date.fromisoformat(renews)
            except ValueError:
                raise ValueError(f"domains[{i}]: renews must be a date (YYYY-MM-DD)") from None
        if renews is not None and not isinstance(renews, dt.date):
            raise ValueError(f"domains[{i}]: renews must be a date (YYYY-MM-DD)")
        out.append({"name": name, "renews": renews})
    return out


def http_get(url: str):
    """(status, body) for URL, following redirects; raises OSError when it cannot be reached."""
    req = urllib.request.Request(url, headers={"Accept": "application/rdap+json", "User-Agent": "backbar-domain-expiry-watch"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (urllib.error.URLError, TimeoutError) as exc:
        raise OSError(str(exc)) from exc


def lookup(name: str, get=http_get):
    """("ok", date), ("unpublished", None) or ("unreachable", reason) for NAME."""
    try:
        status, body = get(BASE + name)
    except OSError as exc:
        return "unreachable", str(exc)[:120]
    if status == 404:
        return "unpublished", None  # no RDAP server for the suffix, or the registry has no record
    if status != 200:
        return "unreachable", f"HTTP {status}"
    try:
        events = json.loads(body).get("events") or []
    except (ValueError, AttributeError):
        return "unreachable", "the reply was not RDAP JSON"
    dates = []
    for e in events:
        if isinstance(e, dict) and e.get("eventAction") == "expiration" and isinstance(e.get("eventDate"), str):
            try:
                dates.append(dt.date.fromisoformat(e["eventDate"][:10]))
            except ValueError:
                pass
    return ("ok", min(dates)) if dates else ("unpublished", None)


def evaluate(domains, state, today, get=http_get, days=60, unreachable_days=7):
    """(alerts, warnings, new_state) for DOMAINS. STATE maps a name to the ISO date it was first unreachable."""
    alerts, warnings, new_state = [], [], {}
    for d in domains:
        name, renews = d["name"], d["renews"]
        kind, value = lookup(name, get)
        if kind == "unreachable":
            first = today
            try:
                first = dt.date.fromisoformat(state.get(name, ""))
            except ValueError:
                pass
            new_state[name] = first.isoformat()
            if (today - first).days >= unreachable_days:
                alerts.append(f"{name}: RDAP has been unreachable since {first} ({value}), so its expiry is not being watched.")
            else:
                warnings.append(f"{name}: RDAP could not be reached ({value}); this is an alert once it has lasted {unreachable_days} days.")
            continue
        if kind == "ok":
            expiry, source = value, "its registry"
        elif renews is not None:
            expiry, source = renews, "the renews: date, because its registry does not publish an expiry"
        else:
            alerts.append(f"{name}: expiry not published by its registry, and no renews: date is recorded. "
                          "Add renews: YYYY-MM-DD for it, and update it at each renewal.")
            continue
        left = (expiry - today).days
        if left < 0:
            alerts.append(f"{name}: expired on {expiry}, according to {source}.")
        elif left < days:
            alerts.append(f"{name}: expires on {expiry}, in {left} days, according to {source}.")
    return alerts, warnings, new_state


def main(argv=None, get=http_get) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--file", required=True, help="the YAML file with a domains: list")
    ap.add_argument("--state", help="JSON file that keeps when each domain first became unreachable")
    ap.add_argument("--alerts-file", help="write each alert on its own line to this file")
    ap.add_argument("--today", help="the date to judge expiry against (default: today, UTC)")
    ap.add_argument("--days", type=int, default=60, help="alert this many days before expiry (default 60)")
    args = ap.parse_args(argv)
    if yaml is None:
        print("domain-expiry-watch: PyYAML is not installed", file=sys.stderr)
        return 2
    try:
        today = dt.date.fromisoformat(args.today) if args.today else dt.datetime.now(dt.timezone.utc).date()
    except ValueError:
        print("domain-expiry-watch: --today must be YYYY-MM-DD", file=sys.stderr)
        return 2
    try:
        domains = load_domains(yaml.safe_load(Path(args.file).read_text(encoding="utf-8")))
    except (OSError, yaml.YAMLError, ValueError) as exc:
        print(f"domain-expiry-watch: cannot read {args.file}: {exc}", file=sys.stderr)
        return 2
    state = {}
    if args.state and Path(args.state).is_file():
        try:
            state = json.loads(Path(args.state).read_text(encoding="utf-8"))
        except ValueError:
            state = {}
    alerts, warnings, new_state = evaluate(domains, state if isinstance(state, dict) else {}, today, get, days=args.days)
    if args.state:
        Path(args.state).write_text(json.dumps(new_state, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    if args.alerts_file:
        Path(args.alerts_file).write_text("".join(a + "\n" for a in alerts), encoding="utf-8")
    for w in warnings:
        print(f"domain-expiry-watch: WARNING: {w}")
    for a in alerts:
        print(f"domain-expiry-watch: ALERT: {a}")
    print(f"domain-expiry-watch: {len(domains)} domain(s), {len(alerts)} alert(s), {len(warnings)} warning(s)")
    return 1 if alerts else 0


if __name__ == "__main__":
    sys.exit(main())
