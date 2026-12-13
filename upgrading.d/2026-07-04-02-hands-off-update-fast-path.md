## 2026-07-04 — Hands-off update fast path

Auto-apply: no — set `deploy_auto_update` in the inventory

**What lands automatically on the next `site-quick.yml`:** the
`auto-deploy` and `scaffold-drift` timers (installed but auto-deploy is
opt-in), and Renovate automerge rules for digest-class updates in both
repos' `renovate.json5`.

**The model:** Renovate proposes digest/submodule bumps → repo CI validates →
Renovate automerges on green → the daily `auto-deploy.timer` applies the
result on the box (announced via ntfy; failures alert). Only the
compose/Caddy layer flows this way. Ansible-layer scaffold changes still
require an operator (they carry the actions in this file) — the weekly
`scaffold-drift.timer` alerts when any are waiting.

**Operator actions:**

1. Enable the fast path per host: `deploy_auto_update=true` in
   `ansible/hosts`, re-run `site-quick.yml`.
2. Have Renovate run against your server repo (and the scaffold, if you fork
   it) — automerge does nothing until Renovate is opening PRs. (This entry
   named the Mend app; Renovate has run on the fleet's self-hosted runner
   since 2026-07-11.)
3. First run by hand to see the loop end-to-end:
   `sudo systemctl start auto-deploy.service` (no-op when already current).
