## 2026-12-20 — Show the saved paths before a files-only restore

Auto-apply: yes

After a volume rename, `restore.sh` could display the new path while
restoring the old one. The preview and live run now show the roots
recorded in the latest snapshot they found, including SQLite staging
when present. Files still return to their recorded paths. Check the
restored data at the active mount before reopening the service.

**Operator actions.** None for this update.
