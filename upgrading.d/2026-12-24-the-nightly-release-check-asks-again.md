## 2026-12-24 — The nightly release check asks GitHub again before it gives up

Auto-apply: yes

A server asks GitHub about a release before it applies a change to the files
that enforce its deploy boundary. When GitHub could not be reached, the server
used to wait until the next night. It now asks again every 10 minutes for half
an hour in the same run, and holds no lock while it waits.

Nights on which the release was only less than 3 days old no longer count
towards the five after which the server sends "Host play needs you". An urgent
release is still reported on the first night. docs/12, "Changes to the deploy
boundary", has the details.
