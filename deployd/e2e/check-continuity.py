#!/usr/bin/env python3
"""Check a deploy run's traffic and data against CRM-008's invariants.

    check-continuity.py --log requests.jsonl --dump records-all.json \
        --journal /var/lib/vps-deploy/journal [--app records] \
        [--rollback-window] [--forbid-release ID] [--allow-lost]

Inputs:
  --log      loadgen's request log, one JSON line per request (loadgen -log)
  --dump     GET /records/all from the records app after the run, once the
             job queue has had time to finish
  --journal  vps-deployd's journal directory: each deploy's plan and its
             steps, including the recreate-start and recreate-end steps that
             bound a window in which compose may stop the app

The invariants, each reported PASS or FAIL with the evidence:
  0. clock (with --clock): the wall clock did not step, by more than
     --clock-tolerance seconds against the monotonic clock, between any two
     consecutive marks (the start, each deploy, the end); the timesync
     offset at the start and the end is shown.
  1. availability: no request failed (no answer, 5xx, a cut stream, or a
     502/503/504 from Caddy) outside a declared window. A window is a
     recreate-start .. recreate-end span naming the app (or the whole stack)
     in a deploy whose plan gives the app the stop-first or recreate
     strategy, or the span from the step that closes the app for an update of
     its data to the step that opens it, plus two seconds; with --rollback-window, the span from a
     record's rollback-switched step to its end is also a window.
  2. identity: the rig has no gateway, so every client is anonymous and the
     check is recorded as not applicable.
  3. acknowledged writes: every write the app acknowledged (201, or 409 on a
     retry) is in the dump.
  4. jobs: no one-shot job ran twice, and every acknowledged fiftieth record
     has run its job.
  5. reconciliation: no record is in the dump twice; no read returned a
     number whose write had not yet started, or skipped one below it, or
     stopped short of a number acknowledged before the read began (a stale
     read); with --forbid-release, no 2xx came from that release.

The request log is read one line at a time, and reads are kept only as
loadgen's summary of them, so a long run's log is not held in memory.

A known limit is reported as "FAIL 1a. known limit, not blocking" and does
not change the result: an HTTP/1.1 writer's POST that met EOF at one of the
engine's Caddy reloads (its caddy-reload steps), when the reload closed the
keep-alive connection it was sent on (docs/deploy-engine.md, "Known
limits"). HTTP/2 writers, and an EOF away from a reload, are never excused.

Exit 0 when every invariant holds, 1 when one does not, 2 on bad input.
"""

from __future__ import annotations

import argparse
import bisect
import collections
import datetime as dt
import glob
import json
import os
import sys


def ts(s: str) -> dt.datetime:
    # Go writes up to nine fractional digits; Python reads six.
    s = s.replace("Z", "+00:00")
    if "." in s:
        head, rest = s.split(".", 1)
        frac, tz = rest[:-6], rest[-6:]
        s = f"{head}.{(frac + '000000')[:6]}{tz}"
    return dt.datetime.fromisoformat(s)


def read_log(path: str):
    """Yield the request log's entries one at a time, so a long run's log is
    never held in memory whole."""
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                # The last line of a log cut by a kill may be partial.
                print(f"note: request log line {n} is not JSON; skipped", file=sys.stderr)
                continue
            e["_start"], e["_end"] = ts(e["start"]), ts(e["end"])
            yield e


def reload_times(journal: str) -> list[dt.datetime]:
    """When the engine loaded a new Caddy configuration: its caddy-reload
    steps, which it notes as each Retarget returns."""
    times = []
    for path in sorted(glob.glob(os.path.join(journal, "*.json"))):
        try:
            with open(path, encoding="utf-8") as f:
                rec = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        for step in (rec.get("history") or []) if isinstance(rec, dict) else []:
            if step.get("name") == "caddy-reload":
                times.append(ts(step["at"]))
    return times


def known_limit(e: dict, reloads) -> bool:
    """The accepted HTTP/1.1 limit (docs/deploy-engine.md, "Known limits"):
    a POST from an HTTP/1.1 writer that met EOF at the moment Caddy loaded a
    new configuration, which closes the keep-alive connection it was sent
    on. The reload happens inside the Retarget call that precedes its
    caddy-reload step, so the window is from five seconds before the step to
    one second after it. HTTP/2 writers (h2w...) are never excused."""
    if not (e["kind"] == "write" and e.get("client", "").startswith("w")
            and "EOF" in (e.get("error") or "")):
        return False
    return any(t - dt.timedelta(seconds=5) <= e["_end"] and e["_start"] <= t + dt.timedelta(seconds=1)
               for t in reloads)


def windows(journal: str, app: str, rollback: bool) -> list[tuple[dt.datetime, dt.datetime, str]]:
    found = []
    for path in sorted(glob.glob(os.path.join(journal, "*.json"))):
        try:
            with open(path, encoding="utf-8") as f:
                rec = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(rec, dict) or "history" not in rec:
            continue
        strategy = ""
        for s in (rec.get("plan") or {}).get("services") or []:
            if s.get("name") == app:
                strategy = s.get("strategy", "")
        hist = rec.get("history") or []
        if strategy in ("stop-first", "recreate"):
            open_at = None
            for step in hist:
                note = step.get("note", "")
                names = note.replace(" (failed)", "").split()
                hit = note.startswith("the stack") or app in names
                if step.get("name") == "recreate-start" and hit:
                    open_at = ts(step["at"])
                elif step.get("name") == "recreate-end" and hit and open_at:
                    found.append((open_at, ts(step["at"]) + dt.timedelta(seconds=2), f"{rec.get('id')} {strategy}"))
                    open_at = None
        closed = None
        for step in hist:
            if step.get("name") == "data-update" and step.get("note", "").split()[:1] == [app]:
                phase = step["note"].split()[-1]
                if phase == "closing":
                    closed = ts(step["at"])
                elif phase in ("opened", "returned") and closed:
                    found.append((closed, ts(step["at"]) + dt.timedelta(seconds=2), f"{rec.get('id')} data update"))
                    closed = None
        if rollback:
            start = next((ts(s["at"]) for s in hist if s.get("name") == "rollback-switched"), None)
            if start and hist:
                found.append((start, ts(hist[-1]["at"]) + dt.timedelta(seconds=2), f"{rec.get('id')} rollback"))
    return found


def failed(e: dict) -> str:
    st = e.get("status", 0)
    if e.get("error"):
        return f"error {e['error'][:120]}"
    if e["kind"] == "write":
        return "" if st in (201, 409) else f"status {st}"
    if e["kind"] == "stream":
        if st != 200:
            return f"status {st}"
        return "" if e.get("complete") else f"stream cut after {e.get('lines', 0)} lines"
    if e["kind"] == "read":
        return "" if st == 200 else f"status {st}"
    return "" if 200 <= st < 300 or 300 <= st < 400 or st == 404 else f"status {st}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", required=True)
    ap.add_argument("--dump", required=True)
    ap.add_argument("--journal", required=True)
    ap.add_argument("--app", default="records")
    ap.add_argument("--rollback-window", action="store_true")
    ap.add_argument("--forbid-release", action="append", default=[])
    ap.add_argument("--allow-lost", action="store_true", help="report lost writes but do not fail on them")
    ap.add_argument("--clock", help="the run's clock marks (continuity.sh clock_mark); the run fails if the wall clock stepped")
    ap.add_argument("--clock-tolerance", type=float, default=0.5, help="seconds the wall clock may drift from the monotonic clock")
    a = ap.parse_args()
    try:
        with open(a.dump, encoding="utf-8") as f:
            dump = json.load(f)
    except (OSError, json.JSONDecodeError) as err:
        print(f"check-continuity: cannot read the dump: {err}", file=sys.stderr)
        return 2
    wins = windows(a.journal, a.app, a.rollback_window)
    reloads = reload_times(a.journal)
    known = []
    ok = True

    def report(n: int, name: str, good: bool, detail: str) -> None:
        nonlocal ok
        ok = ok and good
        print(f"{'PASS' if good else 'FAIL'} {n}. {name}: {detail}")

    # One pass over the log; only what the invariants need is kept.
    bad, excused, total, streams = [], 0, 0, 0
    kinds = collections.Counter()
    acked: set[tuple[str, int]] = set()
    acked_at: dict[str, list[tuple[dt.datetime, int]]] = collections.defaultdict(list)
    first_write: dict[tuple[str, int], dt.datetime] = {}
    reads = []  # (start, end, client, seq_max, seq_count, seq_gaps)
    forbidden = []
    try:
        for e in read_log(a.log):
            total += 1
            kinds[e["kind"]] += 1
            if e["kind"] == "stream":
                streams += 1
            why = failed(e)
            if why:
                if any(s0 <= e["_end"] and e["_start"] <= t1 for s0, t1, _ in wins):
                    excused += 1
                elif known_limit(e, reloads):
                    known.append((e["start"], e.get("client", ""), e.get("seq", ""), why))
                elif len(bad) < 200:
                    bad.append((e["start"], e["kind"], e["target"], e.get("client", ""), e.get("seq", ""), why))
                else:
                    bad.append(None)
            if e["kind"] == "write":
                k = (e["client"], e["seq"])
                if k not in first_write or e["_start"] < first_write[k]:
                    first_write[k] = e["_start"]
                if e.get("status") in (201, 409):
                    acked.add(k)
                    acked_at[e["client"]].append((e["_end"], e["seq"]))
            if e["kind"] == "read" and e.get("status") == 200:
                reads.append((e["start"], e["_start"], e["_end"], e["client"], e.get("seq_max", 0), e.get("seq_count", 0), e.get("seq_gaps", 0)))
            if e.get("release") in a.forbid_release and 200 <= e.get("status", 0) < 300 and len(forbidden) < 20:
                forbidden.append((e["start"], e["kind"], e["release"]))
    except (OSError, KeyError, ValueError) as err:
        print(f"check-continuity: cannot read the request log: {err}", file=sys.stderr)
        return 2

    # 0. the clock: the checks compare times from the log and the journal,
    # which are safe only if the wall clock did not step during the run.
    if a.clock:
        try:
            with open(a.clock, encoding="utf-8") as f:
                marks = [json.loads(line) for line in f if line.strip()]
            first, last = marks[0], marks[-1]
            # Each mark against the one before it, so that a step out and
            # back between the first and the last cannot cancel itself.
            steps = []
            for prev, cur in zip(marks, marks[1:]):
                d = (cur["wall"] - cur["mono"]) - (prev["wall"] - prev["mono"])
                steps.append((abs(d), d, prev.get("mark"), cur.get("mark")))
            worst = max(steps) if steps else (0.0, 0.0, first.get("mark"), last.get("mark"))
            detail = (f"{len(marks)} marks over {last['mono'] - first['mono']:.0f} s; the largest move of the wall "
                      f"clock against the monotonic clock was {worst[1]:+.3f} s (between \"{worst[2]}\" and "
                      f"\"{worst[3]}\"); timesync offset {first.get('offset')} at the start, {last.get('offset')} at the end")
            report(0, "clock", worst[0] <= a.clock_tolerance, detail)
        except (OSError, ValueError, KeyError, IndexError) as err:
            report(0, "clock", False, f"the clock marks could not be read ({err})")

    # 1. availability
    nbad = len(bad)
    detail = f"{total} requests ({dict(kinds)}), {streams} streams, {len(wins)} declared windows, {excused} failures inside them, {nbad} outside"
    for b_ in [x for x in bad if x][:10]:
        detail += "\n    " + " ".join(str(x) for x in b_)
    report(1, "availability", nbad == 0, detail)
    if known:
        detail = (f"{len(known)} HTTP/1.1 POSTs met EOF at one of the engine's {len(reloads)} Caddy reloads; "
                  "an accepted limit (docs/deploy-engine.md, \"Known limits\"), shown but not counted")
        for x in known[:5]:
            detail += "\n    " + " ".join(str(y) for y in x)
        print(f"FAIL 1a. known limit, not blocking: {detail}")

    # 2. identity
    print("N/A  2. identity: the rig has no gateway; every client is anonymous")

    # 3. acknowledged writes
    stored = collections.Counter((r[0], int(r[1])) for r in dump.get("records") or [] if r[1] is not None)
    lost = sorted(acked - set(stored))
    unreadable = dump.get("error")
    detail = f"{len(acked)} acknowledged, {len(stored)} stored, {len(lost)} missing"
    if unreadable:
        detail += f"; the app could not list its records: {unreadable}"
    for c, s_ in lost[:10]:
        detail += f"\n    missing {c} {s_}"
    good = not lost and not unreadable
    if a.allow_lost and not good:
        print(f"NOTE 3. acknowledged writes (reported only): {detail}")
    else:
        report(3, "acknowledged writes", good, detail)

    # 4. jobs
    runs = collections.Counter(r[0] for r in dump.get("job_runs") or [])
    twice = sorted(k for k, n in runs.items() if n > 1)
    due = {f"{c}:{s_}" for c, s_ in acked if s_ % 50 == 0}
    never = sorted(due - set(runs))
    detail = f"{len(due)} due, {len(runs)} ran, {len(twice)} ran twice, {len(never)} never ran"
    for k in twice[:10]:
        detail += f"\n    ran {runs[k]} times: {k}"
    for k in never[:10]:
        detail += f"\n    never ran: {k}"
    report(4, "jobs", not twice and not never, detail)

    # 5. reconciliation: writers post 1, 2, 3 ... in turn, so a read is right
    # when it returns 1..max with no gaps, and max's write had started.
    dups = sorted(k for k, n in stored.items() if n > 1)
    # The highest number each client had had acknowledged by each moment:
    # a read that started later must return at least that one, or it read
    # an older copy of the data (a rollback onto old data, another store).
    acked_index = {}
    for client, pairs in acked_at.items():
        pairs.sort()
        best, ends, highs = 0, [], []
        for end_t, seq in pairs:
            best = max(best, seq)
            ends.append(end_t)
            highs.append(best)
        acked_index[client] = (ends, highs)
    early, gappy, stale = [], [], []
    for start, start_t, end, client, mx, count, gaps in reads:
        ends, highs = acked_index.get(client, ([], []))
        i = bisect.bisect_left(ends, start_t)
        if i > 0 and mx < highs[i - 1]:
            stale.append((start, client, mx, highs[i - 1]))
        if mx:
            w = first_write.get((client, mx))
            if w is None or w > end:
                early.append((start, client, mx))
        if gaps or count != mx:
            gappy.append((start, client, mx, count, gaps))
    detail = (f"{len(reads)} reads, {len(dups)} duplicated, {len(early)} read before written, "
              f"{len(gappy)} reads with numbers missing, {len(stale)} stale reads, "
              f"{len(forbidden)} answers from a forbidden release")
    for x in early[:5]:
        detail += f"\n    {x[0]} read {x[1]} returned {x[2]} before its write started"
    for x in stale[:5]:
        detail += f"\n    {x[0]} read {x[1]} returned up to {x[2]}, but {x[3]} had been acknowledged before it began"
    for x in gappy[:5]:
        detail += f"\n    {x[0]} read {x[1]}: max {x[2]}, {x[3]} returned, {x[4]} missing"
    for x in forbidden[:5]:
        detail += f"\n    {x[0]} {x[1]} answered by {x[2]}"
    report(5, "reconciliation", not dups and not early and not gappy and not stale and not forbidden, detail)

    print("RESULT", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
