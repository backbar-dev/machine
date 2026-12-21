## 2026-12-21 — Restore an earlier SQLite backup

Auto-apply: yes

A files-only plan that requires SQLite used to restore only the latest
snapshot. The same `--component @files --snapshot <id>` selection now
works with or without PostgreSQL. The default remains the latest snapshot.
The preview and restore still require a database copy in every required
folder.
