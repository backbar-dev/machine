## 2026-12-23 — Open each database as its owner

Auto-apply: yes
Urgent: yes

The backup and the daily SQLite check now open each database as its owner, in a
process that can reach only the database's folder. A database that its app
replaces meanwhile is tried again, and the backup leaves out one that has gone.
Opening a database may take 60 seconds, and opening all those of one service, or
of one volume in the daily check, 180 seconds. After that the service's file
backup fails, or the check leaves out the rest of that volume, and the others go
on.

A failed run of the daily check now sends an alert.

The backup, the daily check and `restore.sh` have one rule for links. A link is
followed only in the folders above the path that a service backs up, and only
where nobody but root can write.

A database whose owner cannot read it or enter its folder can no longer be
copied, so the service's file backup fails with the usual alert. Give the
owner access to the file and its folder. Nothing else needs doing on the server.
