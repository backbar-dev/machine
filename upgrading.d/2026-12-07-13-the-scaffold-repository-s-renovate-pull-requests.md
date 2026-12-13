## 2026-12-07 — The scaffold repository's Renovate pull requests pass the same gate

Auto-apply: yes

The scaffold repository now runs its own copy of Renovate Automerge, with the
servers' merge step unchanged and its own `REQUIRED_CHECKS`: every job of its
CI. A Renovate pull request here merges only when each of those checks has
passed on its current head, as on a server. The shared step starts Deploy
Ping only where the repository has `deploy-ping.yml`, so servers behave as
before.

**Operator actions.** None. The scaffold bump writes the servers' copy
through `check-server-files.sh --fix`.
