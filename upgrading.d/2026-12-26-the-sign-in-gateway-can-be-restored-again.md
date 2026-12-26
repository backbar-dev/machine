## 2026-12-26 — The sign-in gateway can be restored again

Auto-apply: yes

- `restore.sh` and the restore drill work again for an app with a setting that
  names a folder in one of its volumes. The sign-in gateway has such a setting,
  `RESTORE_GUARD_DIR`. In release v2026.12.26.2 its restore was refused with the
  Python error `IsADirectoryError` before anything was stopped, so a rebuild
  stopped before the sites opened, and its drill failed. Backups were not
  affected.
- A rebuild goes on when nothing says for certain whether a file in a backup is
  a copy of the database that an app opens, such as `uploads/backups/old.db` of
  an app with a PostgreSQL database. In that release none of the app's files
  came back, and the rebuild stopped. The files now go back to their own places,
  no database is changed, and the rebuild names the file and ends with code 94.
  A restore on a running server is still refused in this case.
- A rebuild that stops because `main` has a newer commit than the one whose data
  it restored now names both commits, and says to run it again with
  `--force-data`.
- A step of a rebuild waits up to 60 seconds for the step before it to let go of
  the server's rebuild lock. Until now it gave up at once and did not say why.

**Operator actions.** None.
