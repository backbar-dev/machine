## 2026-12-30 — The weekly CIS scan expects what a server with apps gives

Auto-apply: yes

- The scan expects two failures, `no_files_unowned_by_user` and
  `file_permissions_ungroupowned`. The files in Docker's volumes belong to the
  containers' own users and groups, which have no account on the server. Monitor
  shows both rules as accepted, with that reason.
- The host play now sets every file in `/etc/audit/rules.d` to 0600 on every
  server. Before, it did so only with `baseline_cis_l2_audit_rules: true`, and the
  scan reported Ubuntu's own `audit.rules` as a failure on the other servers.
- For Docker's own benchmark, Monitor now says why a server does not pass the
  checks 5.8, 5.9, 5.12, 5.14 and 5.25. The text for 5.25 said that Machine met it.

**Operator actions.** None.
