## 2026-12-23 — Record the app's version with each backup

Auto-apply: yes

Each backup now records the image that the app was running and that image's
data definition. A backup records `unknown` for a value it cannot read, and
still completes. Retention keeps the same backups as before.

`/opt/backup/restore.sh --service <copy> --list` now prints one short line for
each snapshot, with the version that made it. Backups made before this change
are shown as `not recorded`. The version is recorded only when `SERVICE_NAME`
is the name of the app's Compose service.
