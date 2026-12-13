## 2026-12-07 — Alerts when one Docker volume grows too large

Auto-apply: yes

`vps-disk-watch` now runs every 15 minutes instead of hourly, and once an hour
it also measures each Docker volume. It alerts through ntfy when one volume
holds more than 25% or 40% of its file system, or grows by more than 1 GB in
an hour, and judges a volume listed in `notify_disk_watch_volume_limits_mb`
against its own ceiling instead (docs/08, "Disk use"). No operator action is
needed. A server with a volume that is expected to be large, such as a
document store, should list it in `notify_disk_watch_volume_limits_mb` in the
inventory, so that its alerts mean something.
