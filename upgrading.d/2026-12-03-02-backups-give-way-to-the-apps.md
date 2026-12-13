## 2026-12-03 — Backups give way to the apps

Auto-apply: yes

The hourly backup now runs at the lowest CPU priority and reads and writes at
no more than 10 MB/s each way (`IOReadBandwidthMax`/`IOWriteBandwidthMax` on
`backup.service`). The virtio disks use mq-deadline, which ignores the
existing `IOWeight`, so a large service's copy could hold the disk: on
prod-reference-vps a sample-app page load waited 6 s behind the copy of its own
databases. Two per-service settings are new:

- `BACKUP_INTERVAL_HOURS=N` backs a service up every N hours instead of every
  run; backup-freshness allows N + 2 hours before alerting.
- `BACKUP_EXCLUDE` now also stops the consistent SQLite copy of a matching
  database, not only the snapshot of the live file.

**Operator action:** the site play installs the unit and scripts. Consider
`BACKUP_INTERVAL_HOURS` and `BACKUP_EXCLUDE` for any service whose data is
large, slow-changing or regenerable.
