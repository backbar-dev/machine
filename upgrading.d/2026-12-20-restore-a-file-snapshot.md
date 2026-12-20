## 2026-12-20 — Restore files from the same backup as a database

Auto-apply: yes

A declared copy with database dumps and folders can now restore its folders
by snapshot ID. Use `--list` to find the file snapshot that belongs with
the selected dump. The two IDs are different. Without a selection each
component still restores its latest snapshot.

**Operator actions.** None for this update.
