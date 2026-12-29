## 2026-12-29 — Monitor can explain every check, and shows containers and SSH

Auto-apply: yes

- The weekly host audit (`notify_host_audit_enabled: true`) also checks every
  running container, as `audit-compose.yml` does, and runs ssh-audit against the
  server's own SSH port. It installs Ubuntu's `ssh-audit` package. The findings
  raise no alert.
- Each release now has the texts for the checks: what each one asks for, why, how
  to correct it, and how Machine meets it. The rules that Machine leaves out of the
  CIS scan are listed with the reason.
- An app in `monitor_collector_apps` can have a `purpose`, and say whether backups
  and the signed identity check apply to it (`backup`, `identity`).
- Monitor shows all of this only with `monitor_collector_publish_details: true`
  and monitor-collector 0.7.0 or later.

**Operator actions.** None.
