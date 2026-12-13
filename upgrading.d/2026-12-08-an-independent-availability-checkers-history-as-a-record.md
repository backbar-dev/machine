## 2026-12-08: An independent availability checker's history becomes an evidence record

Auto-apply: yes

The new `availability-fetch` role is off unless the inventory sets
`availability_fetch_enabled: true`. When it is on, a timer fetches a public
uptime history (kept by a scheduled check that runs away from the server)
every five minutes and writes one evidence record to
`/var/lib/backbar-monitor/external-records/`, which Monitor's collector
publishes. The fetch runs as its own unprivileged user and cannot reach the
server's own or private addresses, and keeps its own 30-day copy of the
history in `/var/lib/availability-fetch` (excluded from AIDE), so a failure it
has seen stays counted even if the public file is later rewritten. Nothing
it uses is secret. Monitor's
collector role adds that folder to the collector's configuration only when
the fetcher is on.

**Operator actions.** A server that does not use an availability checker
needs none. To turn it on, follow `ansible/roles/availability-fetch/README.md`.

Monitor's collector moves to v0.4.1, which also accepts the cost bases
`billing` and `list-price`, an amortised line from a billing page, and a monitoring line run on hardware already owned.
