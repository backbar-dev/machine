## 2026-12-26 — The sign-in gateway can be restored again

Auto-apply: yes

- `restore.sh` and the restore drill work again for an app with a setting that
  names a folder in one of its volumes. The sign-in gateway has such a setting,
  `RESTORE_GUARD_DIR`. In release v2026.12.26.2 its restore was refused with the
  Python error `IsADirectoryError` before anything was stopped, so a rebuild
  stopped before the sites opened, and its drill failed. Backups were not
  affected.

**Operator actions.** None.
