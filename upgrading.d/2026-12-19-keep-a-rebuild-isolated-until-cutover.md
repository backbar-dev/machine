## 2026-12-19 — Keep a rebuild isolated until cutover

Auto-apply: no — Review vps-compose-project and the restore scripts, apply the site play and run sudo vps-host-apply --notes-done.

Use one scaffold version throughout a rebuild. Follow docs/09-recovery.md
to check isolation and resume after DNS changes. A restore to a different
database now leaves live files alone.
