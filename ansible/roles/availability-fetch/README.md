# availability-fetch

This role brings a public uptime history onto the server as one evidence
record, so Monitor's "Checked from outside the server" page can show it. The
history is kept by a scheduled check that runs away from the server; for
Backbar's demonstration that is the `backbar-dev/uptime` repository, whose
GitHub Actions workflow checks the public pages every 15 minutes. The Monitor
collector never reaches the network: this role's own small job fetches the
history, and the collector reads the record it leaves.

The role is off by default. When it is on, `availability-fetch.timer` runs
`/usr/local/lib/availability-fetch/availability_fetch.py` every five
minutes. The job runs as the unprivileged system user `availability-fetch`,
in a sandbox that cannot reach the server itself, its containers or any
private address. It fetches the one history file over HTTPS, builds one
`backbar.evidence/1` record with the topic `availability`, checks it with a
pinned copy of the examples repository's `validate.py`, and writes
`/var/lib/backbar-monitor/external-records/availability.json`. When a fetch
fails, the previous record stays as it was, the job prints one fixed
sentence, and the record goes out of date on Monitor once its freshness
limit passes.

## Turning it on

Set these in the inventory (none of them is secret), then run the site play.
The monitor-collector role adds the folder to the collector's configuration,
which needs monitor-collector v0.4.0 or later.

```yaml
availability_fetch_enabled: true
availability_fetch_url: https://raw.githubusercontent.com/backbar-dev/uptime/data/history.json
availability_fetch_targets: [club-site, observatory, backbar]
availability_fetch_interval_seconds: 900
availability_fetch_scope_name: "the club's server"
availability_fetch_source_name: "the backbar-dev/uptime scheduled check"
availability_fetch_evidence_url: https://github.com/backbar-dev/uptime
```

`availability_fetch_targets` names the pages in the history to judge; a page
the history lacks counts as never checked. With
`availability_fetch_evidence_url` empty, the record withholds its evidence and
calls its source "an independent availability checker".

## The history it reads

The file must be `backbar.uptime-history/2`, served over HTTPS on port 443
with a valid certificate, uncompressed, as `application/json` or
`text/plain`, in at most 1 MiB, with no redirect:

```json
{"schema": "backbar.uptime-history/2",
 "vantage": "GitHub's hosted runners",
 "interval_seconds": 900,
 "gaps": [],
 "targets": {"club-site": {"url": "https://southbay.backbar.run/",
                           "marker": "South Bay Sailing Club",
                           "checks": [["2026-12-08T10:07:00Z", 200, 183, true, null],
                                      ["2026-12-08T10:22:00Z", null, null, null, null]]}}}
```

Each check is the time, the status, the latency, whether the page's expected
text was found, and the name of any error raised while reading the body. For
one release the job also reads `backbar.uptime-history/1`, whose checks have
only the first three values; that support will then be removed.

The history is public, so the job treats it as untrusted. Its
`interval_seconds` must equal the configured interval, each page may hold at
most 10,000 checks, a time must be UTC to the second ending in `Z`, and a
status must be a whole number or null. A check is answered only when its
status is exactly 200 and, in a `/2` history, its expected text was found and
its body was read without error; any other result is a check not answered.
A malformed entry is dropped, so its slot counts as not checked. The record
counts the checks that had a 200 without the expected text, the checks that
had a read error and the gaps the history lists, and names the history's
`vantage` in its method when that is plain text. Latencies, the pages' URLs,
the expected texts and the gaps' reasons are never copied.

The history is public and can be rewritten, so the job also keeps its own
30-day copy in `/var/lib/availability-fetch` (mode 0700, excluded from AIDE):
one entry a check interval for each page, a failure winning. A failure the
job has once seen stays counted for 30 days, even if the public file later
drops it or rewrites it as answered.

## How the record is judged

The figures cover the checks in the last 30 days, or the shorter period the
history covers, which the record states. Each page is judged on its own and
the record takes the worst.

- **Missing checks.** A slot with no check, such as a scheduled run that
  GitHub skipped, counts as not checked, never as answered.
- **Duplicates.** Checks closer together than half the interval count as
  one, which fails if any of them failed.
- **Interval.** If the spacing between checks does not match the configured
  interval, the history is refused.
- **Outcome.** The record is a pass only when no check failed and, for every
  page, at least seven days of history hold at least 95 per cent of the
  expected checks, so a truncated history is never a pass. It is a fail
  when any check failed. Otherwise the result is unknown, with a reason.
- **Freshness.** The record reads as out of date four intervals after its
  newest check, since a scheduled check can run late.

The record's subject, method and measure labels were approved by the owner
on 2026-12-08; the reasons given for an unknown result are provisional,
awaiting approval.
