## 2026-12-24 — The services take turns in the backup, and each has a time limit

Auto-apply: yes

A backup run no longer begins with the same service every time. Each service
that has had its turn goes to the end, so a slow one delays the others by a few
runs at most. When a run is stopped because its 55 minutes end, the alert
names the service that was running, the one that took the longest, those that had
failed and those that were not reached. These lines now stand first in the alert.

The file backup of one service, SQLite copies and upload together, may take 53
minutes, which is enough for about 10 GB of SQLite databases at the backup's disk
speed of 10 MB a second. A service that takes longer fails with the usual alert,
and the next one runs. For a shorter limit set `BACKUP_FILES_LIMIT`, in seconds,
in the service's own backup settings, or for every service in the backup's
`config.env`. The first upload of a lot of data may take several runs. Each
continues from what restic last recorded, which it does about every 10 minutes.

A SQLite database is not copied when the copy would leave less than 1 GB free on
the disk, except that each service may always copy 64 MB in all. Otherwise the
service's file backup fails, and the alert says how much more space the disk
needs.

A database that had gone when the backup came to copy it is sent as an alert,
once a day. The daily SQLite check spends at most 10 minutes on one volume
(`notify_sqlite_watch_volume_limit`), and a database it found corrupt stays
corrupt until it can be read again. Nothing needs doing on the server.
