#!/usr/bin/python3 -I
"""availability-fetch: one evidence record from a public uptime history.

Installed by the scaffold's availability-fetch role and run by
availability-fetch.service, as its own unprivileged user, every five minutes.
It fetches one public file, a backbar.uptime-history/2 history kept by a
scheduled check that runs away from the server (for Backbar's demonstration,
the backbar-dev/uptime repository), turns it into one backbar.evidence/1
record with the topic availability, checks that record with the examples
repository's validate.py (a pinned copy installed beside this file) and
writes it atomically as
/var/lib/backbar-monitor/external-records/availability.json, which the
Monitor collector publishes. The collector itself never reaches the network.

The history (backbar.uptime-history/2):

    {"schema": "backbar.uptime-history/2",
     "vantage": "GitHub's hosted runners",
     "interval_seconds": 900,
     "gaps": [{"at": "2026-12-08T10:07:00Z", "reason": "..."}],
     "targets": {"club-site": {"url": "https://...", "marker": "...",
                               "checks": [["2026-12-08T10:07:00Z", 200, 183, true, null], ...]}}}

A /2 check is [time, status, latency, marker_found, read_error]. It is
answered only when its status is exactly 200, marker_found is true and
read_error is null; a 200 without the marker, or with a read error, is a
check not answered, and is counted in its own measure. The vantage is carried
into the record's method (when it is plain text) and the number of gaps the
checker recorded into a measure. Latencies, URLs, markers and the gaps'
reasons are never copied.

Compatibility: backbar.uptime-history/1 (three-element checks [time, status,
latency], answered when the status is 200) is still read, for one release
only, and is to be removed in the release after this one. A /1 history has no
marker, so its 200s count as answered, as before. The history is
public and can be rewritten, so the fetcher keeps its own 30-day copy in
/var/lib/availability-fetch, one entry a check interval for each page, a
failure winning: a failure it has once seen stays counted for 30 days even
if the public file later drops it or rewrites it as answered. On any failure
the previous record is left as it was, a fixed sentence is printed and the
run exits 1; the record then goes stale on Monitor once its freshness limit
passes, so a broken fetch never looks green.
"""

import datetime as dt
import http.client
import importlib.util
import ipaddress
import json
import math
import os
import re
import socket
import ssl
import statistics
import sys
import tempfile
import urllib.parse

HISTORY_SCHEMA = "backbar.uptime-history/2"
# Read for one release after /2 arrived; remove with the /1 branch in load_history.
HISTORY_SCHEMA_V1 = "backbar.uptime-history/1"
HERE = "/usr/local/lib/availability-fetch"
OUT_DIR = "/var/lib/backbar-monitor/external-records"
OUT_NAME = "availability.json"
CREDENTIAL = "availability"
STATE_DIR = "/var/lib/availability-fetch"
STATE_NAME = "history.json"
STATE_SCHEMA = "availability-fetch-state/1"

MAX_BODY = 1 << 20          # 1 MiB
MAX_CHECKS = 10000          # a target: 30 days at 300 s is 8,640
MAX_TARGETS = 5
MIN_INTERVAL = 300
MAX_INTERVAL = 900
WINDOW = dt.timedelta(days=30)
FUTURE_SLACK = dt.timedelta(minutes=5)
PASS_COVERAGE = 0.95
# A pass needs at least this much history for every page: a truncated
# history (the last hour, or the newest check alone) can hide an outage.
MIN_PASS_PERIOD = dt.timedelta(days=7)
TIMEOUT = 20
STRICT_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
NAME_RE = re.compile(r"[a-z][a-z0-9-]{0,39}")
TEXT_RE = re.compile(r"[A-Za-z][A-Za-z0-9 ,'()/._-]{1,79}")

# Fixed messages: the only text this program prints.
MSG = {
    "config": "The availability checker's settings are missing or malformed.",
    "address": "The availability checker's address is not a public address, so it was not contacted.",
    "reach": "The availability checker could not be reached.",
    "answer": "The availability checker's answer was not valid.",
    "record": "The availability record could not be built or did not pass its checks.",
    "write": "The availability record could not be written.",
}

# The record's words: the subject, method and measure labels were approved by
# the owner on 2026-12-08.
SUBJECT = "The public pages, checked from outside the server."
METHOD = ("An independent availability checker, run away from the server, asks for the public pages at a "
          "fixed interval and records whether every one answered. The figures cover the period shown, at "
          "most the last 30 days; a check that is missing from the checker's history counts as not "
          "checked, never as answered.")
# The reasons for an unknown result: provisional, awaiting the owner.
REASON_EMPTY = "The availability checker's history holds no checks for the last 30 days."
REASON_SHORT = ("The public pages answered every recorded check, but the checker's history covers less than "
                "seven days, which is too short to call the server available.")
REASON_GAPS = ("The public pages answered every recorded check, but too many checks are missing from the "
               "checker's history to call the period available.")


class Refused(Exception):
    """A failure with one of the fixed messages above, by key."""

    def __init__(self, key):
        super().__init__(key)
        self.key = key


# --------------------------------------------------------------- the settings

def parse_url(url):
    """An https://host[:443]/path URL with no user, query or fragment.
    Returns (host, path)."""
    if not isinstance(url, str) or len(url) > 2048 or any(c.isspace() for c in url):
        raise Refused("config")
    try:
        u = urllib.parse.urlsplit(url)
        port = u.port
    except ValueError:
        raise Refused("config") from None
    if (u.scheme != "https" or not u.hostname or u.username is not None or u.password is not None
            or u.query or u.fragment or "?" in url or "#" in url or port not in (None, 443)):
        raise Refused("config")
    return u.hostname, (u.path or "/")


def read_settings(path):
    """The settings file systemd hands over as a credential: the history's
    URL, the target names to judge, the check interval, the scope's name,
    and how the record names its source and links its evidence."""
    try:
        with open(path, encoding="utf-8") as f:
            s = json.load(f)
    except (OSError, ValueError, RecursionError):
        raise Refused("config") from None
    allowed = {"url", "targets", "interval_seconds", "scope_name", "source_name", "evidence_url"}
    if not isinstance(s, dict) or set(s) - allowed:
        raise Refused("config")
    targets = s.get("targets")
    if (not isinstance(targets, list) or not 1 <= len(targets) <= MAX_TARGETS
            or len(set(map(str, targets))) != len(targets)
            or not all(isinstance(t, str) and NAME_RE.fullmatch(t) for t in targets)):
        raise Refused("config")
    iv = s.get("interval_seconds")
    if isinstance(iv, bool) or not isinstance(iv, int) or not MIN_INTERVAL <= iv <= MAX_INTERVAL:
        raise Refused("config")
    name = s.get("scope_name") or "the server"
    source = s.get("source_name") or "an independent availability checker"
    for text in (name, source):
        if not isinstance(text, str) or not TEXT_RE.fullmatch(text):
            raise Refused("config")
    evidence = s.get("evidence_url") or ""
    if evidence:
        parse_url(evidence)
    host, path_ = parse_url(s.get("url"))
    return {"url": s["url"], "host": host, "path": path_, "targets": targets, "interval": iv,
            "scope_name": name, "source_name": source, "evidence_url": evidence}


# ------------------------------------------------------------------ the fetch

def public_address(addr):
    """True only for a global unicast address: never loopback, private,
    link-local, shared, multicast, reserved or unspecified."""
    try:
        ip = ipaddress.ip_address(addr.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_loopback
                                 or ip.is_link_local or ip.is_private or ip.is_unspecified)


def resolve(host, getaddrinfo=socket.getaddrinfo):
    """The host's addresses, all of which must be public; one is returned."""
    try:
        infos = getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise Refused("reach") from None
    addrs = [i[4][0] for i in infos]
    if not addrs:
        raise Refused("reach")
    if not all(public_address(a) for a in addrs):
        raise Refused("address")
    return addrs[0]


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    """An HTTPS connection to an address already checked, with the host's
    name for SNI and certificate checking. http.client follows no redirect
    and reads no proxy setting."""

    def __init__(self, host, address, **kw):
        super().__init__(host, 443, timeout=TIMEOUT, context=ssl.create_default_context(), **kw)
        self._address = address

    def connect(self):
        sock = socket.create_connection((self._address, 443), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def fetch(settings, connect=None, getaddrinfo=socket.getaddrinfo):
    """The history's bytes. Any redirect, any status but 200, a type that is
    not JSON or plain text (as raw file hosts serve it), a compressed answer
    or a body over 1 MiB is refused."""
    if connect is None:
        address = resolve(settings["host"], getaddrinfo)

        def connect():
            return PinnedHTTPSConnection(settings["host"], address)
    headers = {"Accept": "application/json, text/plain", "Accept-Encoding": "identity",
               "User-Agent": "availability-fetch", "Connection": "close"}
    conn = None
    try:
        conn = connect()
        conn.request("GET", settings["path"], headers=headers)
        resp = conn.getresponse()
        if resp.status != 200:
            raise Refused("answer")
        ctype = (resp.getheader("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype not in ("application/json", "text/plain"):
            raise Refused("answer")
        if (resp.getheader("Content-Encoding") or "identity").strip().lower() != "identity":
            raise Refused("answer")
        body = resp.read(MAX_BODY + 1)
        if len(body) > MAX_BODY:
            raise Refused("answer")
        return body
    except Refused:
        raise
    except Exception:  # noqa: BLE001 - the text of a network error can name the host
        raise Refused("reach") from None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


# ----------------------------------------------------------------- the record

def parse_time(s):
    if not isinstance(s, str) or not STRICT_TIME.fullmatch(s):
        return None
    try:
        return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def iso(t):
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_history(body, settings, meta=None):
    """Each configured target's (time, answered) pairs. A check counts only
    with a strict UTC time; it is answered only when its status is exactly
    200 (and, in a /2 history, its marker was found and its body read without
    error), and any other result is a check not answered. A malformed entry
    is dropped, so its slot counts as not checked. A configured target
    missing from the history has no checks. When meta is a dict it is filled
    with schema, vantage, gaps, marker_missing and read_errors (the last
    four only for a /2 history)."""
    try:
        h = json.loads(body)
    except (ValueError, RecursionError, UnicodeDecodeError):
        raise Refused("answer") from None
    if not isinstance(h, dict) or h.get("schema") not in (HISTORY_SCHEMA, HISTORY_SCHEMA_V1):
        raise Refused("answer")
    v2 = h["schema"] == HISTORY_SCHEMA
    iv = h.get("interval_seconds")
    if isinstance(iv, bool) or iv != settings["interval"]:
        raise Refused("answer")
    targets = h.get("targets")
    if not isinstance(targets, dict):
        raise Refused("answer")
    out = {}
    marker_missing = read_errors = 0
    for name in settings["targets"]:
        t = targets.get(name)
        checks = t.get("checks") if isinstance(t, dict) else []
        if not isinstance(checks, list) or len(checks) > MAX_CHECKS:
            raise Refused("answer")
        pairs = []
        for c in checks:
            if not isinstance(c, list) or len(c) != (5 if v2 else 3):
                continue
            when = parse_time(c[0])
            status = c[1]
            if when is None or isinstance(status, bool) or not (status is None or isinstance(status, int)):
                continue
            ok = status == 200
            if v2:
                found, error = c[3], c[4]
                if not (found is None or isinstance(found, bool)) or not (error is None or isinstance(error, str)):
                    continue
                if ok and error is not None:
                    read_errors += 1
                    ok = False
                elif ok and found is not True:
                    marker_missing += 1
                    ok = False
            pairs.append((when, ok))
        out[name] = pairs
    if meta is not None:
        meta["schema"] = h["schema"]
        if v2:
            vantage = h.get("vantage")
            meta["vantage"] = vantage if isinstance(vantage, str) and TEXT_RE.fullmatch(vantage) else None
            gaps = h.get("gaps")
            meta["gaps"] = len(gaps) if isinstance(gaps, list) else 0
            meta["marker_missing"] = marker_missing
            meta["read_errors"] = read_errors
    return out


# ------------------------------------------------------------------ the state

def load_state(state_dir, settings):
    """The kept checks, {target: {slot start: ok}}, for the configured
    targets and interval only; anything unreadable starts afresh."""
    iv = settings["interval"]
    try:
        with open(os.path.join(state_dir, STATE_NAME), encoding="utf-8") as f:
            s = json.load(f)
        if s.get("schema") != STATE_SCHEMA or s.get("interval") != iv:
            return {}
        out = {}
        for k in settings["targets"]:
            out[k] = {}
            for e, o in s.get("targets", {}).get(k, []):
                if isinstance(e, int) and not isinstance(e, bool) and o in (0, 1):
                    slot = e // iv * iv
                    out[k][slot] = out[k].get(slot, True) and bool(o)
        return out
    except (OSError, ValueError, RecursionError, TypeError, AttributeError):
        return {}


def merge(kept, target, pairs, now, interval):
    """Fold fetched checks into the kept ones, one entry per interval slot
    (keyed by the slot's start), a failure in a slot winning over a success;
    anything outside the window is dropped."""
    k = kept.setdefault(target, {})
    for t, ok in pairs:
        e = int(t.timestamp()) // interval * interval
        k[e] = k.get(e, True) and ok
    lo, hi = (now - WINDOW).timestamp(), (now + FUTURE_SLACK).timestamp()
    for e in [e for e in k if not lo <= e <= hi]:
        del k[e]


def save_state(state_dir, settings, kept):
    doc = {"schema": STATE_SCHEMA, "interval": settings["interval"],
           "targets": {k: sorted([e, int(o)] for e, o in kept.get(k, {}).items()) for k in settings["targets"]}}
    write_file(os.path.join(state_dir, STATE_NAME), json.dumps(doc, separators=(",", ":")).encode(), 0o600)


def clean(pairs, interval, now):
    """Sorted (time, ok) pairs in the window. Checks closer together than
    half the interval are one check, failed if any of them failed."""
    start = now - WINDOW
    pairs = sorted((t, ok) for t, ok in pairs if start <= t <= now + FUTURE_SLACK)
    out = []
    half = dt.timedelta(seconds=interval / 2)
    for t, ok in pairs:
        if out and t - out[-1][0] < half:
            if not ok:
                out[-1] = (out[-1][0], False)
            continue
        out.append((t, ok))
    return out


def measure(name, label, unit, value=None, reason=None):
    if value is None:
        return {"name": name, "label": label, "unit": unit, "value": None,
                "status": "not measured", "reason": reason}
    return {"name": name, "label": label, "unit": unit, "value": value, "status": "measured"}


def build_record(interval, per_target, now, settings, meta=None):
    """One backbar.evidence/1 record from each page's checks. Every page is
    judged on its own and the record takes the worst: a pass needs every page
    to have at least seven days of history, 95 per cent of its expected
    checks and no failure."""
    meta = meta or {}
    method = METHOD
    if meta.get("vantage"):
        method += " The checks are run from one place only: " + meta["vantage"] + "."
    if settings["evidence_url"]:
        evidence = [{"label": "The checker's history", "url": settings["evidence_url"]}]
    else:
        evidence = [{"label": "The checker's history",
                     "withheld": "The checker runs independently of the server and is not named."}]
    base = {
        "schema": "backbar.evidence/1",
        "subject": SUBJECT,
        "topic": "availability",
        "source": {"kind": "external", "name": settings["source_name"], "version": None},
        "scope": {"kind": "server", "name": settings["scope_name"], "environment": "production",
                  "traffic": "synthetic"},
        "release": {"component": "server", "version": None, "commit": None},
        "method": method,
        # A scheduled check can run late; four intervals before the record
        # reads as out of date.
        "freshness": {"limit_seconds": max(4 * interval, 900)},
        "evidence": evidence,
    }
    stats = []
    for pairs in per_target.values():
        p = clean(pairs, interval, now)
        if len(p) >= 3:
            gaps = [(b[0] - a[0]).total_seconds() for a, b in zip(p, p[1:])]
            # The real spacing must match the interval, or few checks would
            # look complete.
            if statistics.median(gaps) > 1.5 * interval:
                raise Refused("answer")
        stats.append(p)
    if not stats or all(not p for p in stats):
        rec = dict(base, id="external.availability." + now.strftime("%Y-%m-%d"), observed_at=iso(now),
                   outcome="unknown", reason=REASON_EMPTY)
        rec["measures"] = [measure("checks", "Checks made", "", None, REASON_EMPTY)]
        return rec

    span = max((p[-1][0] - p[0][0]).total_seconds() for p in stats if p)
    per = []
    for p in stats:
        if not p:
            per.append({"expected": int(span // interval) + 1, "made": 0, "failed": 0, "longest": 0,
                        "period": dt.timedelta(0), "newest": None})
            continue
        expected = max(int((p[-1][0] - p[0][0]).total_seconds() // interval) + 1, len(p))
        longest, run = 0, 0
        previous_slot = None
        for when, ok in p:
            # Use the same slots as merge(). A missing check breaks the run.
            slot = int(when.timestamp()) // interval
            if previous_slot != slot - 1:
                run = 0
            run = 0 if ok else run + 1
            longest = max(longest, run)
            previous_slot = slot
        per.append({"expected": expected, "made": len(p), "failed": sum(1 for _, ok in p if not ok),
                    "longest": longest, "period": p[-1][0] - p[0][0], "newest": p[-1][0]})

    expected = sum(x["expected"] for x in per)
    made = sum(x["made"] for x in per)
    failed = sum(x["failed"] for x in per)
    answered = made - failed
    period = min(x["period"] for x in per)
    newest = min(x["newest"] for x in per if x["newest"] is not None)
    short = any(x["period"] < MIN_PASS_PERIOD for x in per)
    gappy = any(x["made"] < PASS_COVERAGE * x["expected"] for x in per)

    if failed:
        outcome = "fail"
    elif not short and not gappy:
        outcome = "pass"
    else:
        outcome = "unknown"
    rec = dict(base, id="external.availability." + newest.strftime("%Y-%m-%d"), observed_at=iso(newest),
               outcome=outcome)
    if outcome == "unknown":
        rec["reason"] = REASON_SHORT if short else REASON_GAPS
    else:
        rec["counts"] = {"pass": answered, "fail": failed, "error": 0, "not_checked": expected - made,
                         "not_applicable": 0, "accepted_exception": 0}
    rec["measures"] = [
        measure("period_days", "Period covered", "days", round(period.total_seconds() / 86400, 1)),
        measure("checks_expected", "Checks expected", "", expected),
        measure("checks", "Checks made", "", made),
        measure("failed_checks", "Checks not answered", "", failed),
        measure("coverage", "Share of expected checks made", "%", math.floor(made / expected * 1000) / 10),
        measure("availability", "Share of expected checks answered", "%",
                math.floor(answered / expected * 1000) / 10),
        measure("longest_outage_minutes", "Longest run of checks not answered", "minutes",
                max(x["longest"] for x in per) * interval // 60),
        measure("check_interval_seconds", "Check interval", "seconds", interval),
    ]
    if "marker_missing" in meta:
        # Counted over the checker's current history only (not the 30-day copy
        # kept here), and already included in "Checks not answered".
        rec["measures"] += [
            measure("marker_missing_checks", "Checks with status 200 but without the expected text", "",
                    meta["marker_missing"]),
            measure("read_error_checks", "Checks with status 200 and an error reading the body", "",
                    meta["read_errors"]),
            measure("recorded_gaps", "Gaps the checker recorded in its history", "", meta["gaps"]),
        ]
    return rec


# ------------------------------------------------------------ checks and write

def load_validator(here=HERE):
    spec = importlib.util.spec_from_file_location("backbar_validate", os.path.join(here, "validate.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def check_record(rec, settings, now, validator):
    """The record passes validate.py, with the history's URL on the
    deny-list (the record links the evidence page, never the raw file)."""
    try:
        problems = validator.check(rec, now=now, denylist=[settings["url"]])
    except Exception:  # noqa: BLE001
        raise Refused("record") from None
    if problems or settings["url"].lower() in json.dumps(rec).lower():
        raise Refused("record")


def write(rec, out_dir=OUT_DIR):
    """Write availability.json atomically, 0644; on failure the previous file
    is untouched and no temporary file is left."""
    write_file(os.path.join(out_dir, OUT_NAME), (json.dumps(rec, indent=1, sort_keys=True) + "\n").encode(), 0o644)


def write_file(path, data, mode):
    out_dir = os.path.dirname(path)
    fd, tmp = None, None
    try:
        fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=out_dir)
        os.fchmod(fd, mode)
        os.write(fd, data)
        os.fsync(fd)
        os.close(fd)
        fd = None
        os.replace(tmp, path)
        tmp = None
        dfd = os.open(out_dir, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        raise Refused("write") from None
    finally:
        if fd is not None:
            os.close(fd)
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def run(cred_path, out_dir=OUT_DIR, state_dir=STATE_DIR, now=None, connect=None, getaddrinfo=socket.getaddrinfo,
        validator=None):
    now = now or dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    settings = read_settings(cred_path)
    body = fetch(settings, connect=connect, getaddrinfo=getaddrinfo)
    meta = {}
    fetched = load_history(body, settings, meta)
    kept = load_state(state_dir, settings)
    for target in settings["targets"]:
        merge(kept, target, fetched[target], now, settings["interval"])
    save_state(state_dir, settings, kept)
    per_target = {k: [(dt.datetime.fromtimestamp(e, dt.timezone.utc), ok) for e, ok in kept.get(k, {}).items()]
                  for k in settings["targets"]}
    try:
        rec = build_record(settings["interval"], per_target, now, settings, meta)
    except Refused:
        raise
    except Exception:  # noqa: BLE001
        raise Refused("record") from None
    check_record(rec, settings, now, validator or load_validator())
    write(rec, out_dir)
    return rec


def main():
    cred_dir = os.environ.get("CREDENTIALS_DIRECTORY", "")
    try:
        if not cred_dir:
            raise Refused("config")
        run(os.path.join(cred_dir, CREDENTIAL))
    except Refused as e:
        print(MSG[e.key], file=sys.stderr)
        return 1
    except BaseException:  # noqa: BLE001 - never a traceback
        print("The availability fetch failed unexpectedly.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
