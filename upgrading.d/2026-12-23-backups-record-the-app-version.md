## 2026-12-23 — Record the app's version with each backup

Auto-apply: yes

Each backup now records the image that the app was running and that image's
data definition. Both appear as tags in the list of snapshots. A backup
records `unknown` for a value it cannot read, and still completes. Backups
made before this change have neither tag. Retention keeps the same backups
as before.
