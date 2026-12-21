## 2026-12-21 — Restore SQLite before the first app start

Auto-apply: no — Review the rebuild change, apply the site play, then run `sudo vps-host-apply --notes-done`.

A rebuild creates the volumes before it starts the apps. It starts the databases needed for dump restoration and puts the saved files in place. If the first app start fails, fix the cause and rerun the rebuild without `--force-data`. Machine keeps the restored data.
