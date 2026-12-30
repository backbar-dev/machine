## 2026-12-30 — A host apply takes less time

Auto-apply: yes

- `vps-host-apply` no longer sets `PYTHONUNBUFFERED` for the play. The setting
  made every task slower, by about a quarter in a small test play. Ansible writes
  each line of the log at once without it.

**Operator actions.** None.
