## 2026-12-05 — Advice on short healthcheck start periods

The compose audit, in CI and on the box, now prints an `[ADVICE]` line (and
a GitHub warning in Actions) for each service Caddy reaches whose
healthcheck has no `start_period` or one under 60 seconds. The advice does
not fail the audit.

**Operator actions.** None. For each service the advice names, set
`healthcheck.start_period` to 60s or more unless the app answers its
healthcheck within a few seconds of starting.

Auto-apply: yes
