## 2026-12-21 — Reopen the restored SQLite database during a rebuild

Auto-apply: yes

The first deploy can leave an app reading the empty database even after
a successful restore. For a declared SQLite volume, the file restore now
stops the running app containers that use it and restarts them only after
the files are in place. Containers already stopped stay stopped.

For a manual restore, continue to stop the app and its workers first.
Check the restored data before restarting them.
