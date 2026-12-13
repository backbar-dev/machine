## 2026-12-09 — The server cleans up its own disk at 80%

Auto-apply: yes

`vps-disk-reclaim` runs every 15 minutes in the background slice. At or above
80% on the root file system or on Docker's data directory, it removes only what
is safe to remove: unused Docker images and the build cache, release directories
beyond the retention `vps-release prune` already defines, the journal over its
cap, the apt cache, and rotated rsyslog copies that the log export has already
shipped. It logs what each step freed. If the use is still at or above 85%
afterwards, it sends one ntfy alert that names the five largest consumers and
what was freed, at most once every six hours. It never touches a Docker volume,
app data, backups, the restic cache or `/opt/deploy`. `vps-disk-watch` no longer
announces the 80% level on those file systems, because the clean-up handles it,
and still announces 90%. The thresholds are fixed, and no inventory setting
changes them; `notify_disk_reclaim_enabled: false` switches the timer off. No
operator action is needed (docs/08, "Disk use").
