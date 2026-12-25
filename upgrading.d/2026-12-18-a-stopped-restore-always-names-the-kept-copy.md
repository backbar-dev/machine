## 2026-12-18 — A stopped restore always names the kept copy

Auto-apply: yes

`restore.sh` now names the database it kept from before the restore on
every exit, including a stop that arrives after the restored database has
been renamed in but before the restore has reported. A second signal that
arrives as the restore is exiting no longer skips the rollback, because the
exit ignores further signals before it starts.

A server repo needs no change.
