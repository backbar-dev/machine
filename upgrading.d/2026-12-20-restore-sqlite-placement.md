## 2026-12-20 — Report a failed SQLite restore

Auto-apply: yes

A file restore could report success when a SQLite database stayed at its
previous version. The command now reports failure if it cannot put the
database in place. Other files may already have changed. Keep the app
stopped and fix the reported problem. A later backup could include a
partly restored copy. Check which snapshot the retry will use. Verify
the restored data before starting the app.

**Operator actions.** None for this update.
