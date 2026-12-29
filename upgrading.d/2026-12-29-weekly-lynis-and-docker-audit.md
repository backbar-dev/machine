## 2026-12-29 — A server can run Lynis and the Docker benchmark every week

Auto-apply: yes

- `notify_host_audit_enabled: true` runs Lynis and Docker's own benchmark once a
  week, on Wednesday at 18:20 UTC, with the same low priority as the weekly CIS
  scan. It is false by default. The findings raise no alert.
- `audit-lynis.yml` now masks the daily timer that comes with Ubuntu's Lynis
  package. That timer runs Lynis every day with no memory or CPU limit, and it is
  switched on wherever the package was installed before.
- The pinned commit of the Docker benchmark is now in `ansible/docker-bench.yml`.

**Operator actions.** None. To use it, set `notify_host_audit_enabled: true` in
the inventory. On a server where `audit-lynis.yml` ran before, the next audit, or
the switch, stops Ubuntu's daily timer.
