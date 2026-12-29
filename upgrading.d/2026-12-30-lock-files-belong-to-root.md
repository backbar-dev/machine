## 2026-12-30 — Lock files belong to root

Auto-apply: yes

- Lock files belong to root and can be opened only by root. This covers the locks
  in `/run` that keep deploys, backups, restores, site plays and the AIDE check
  apart. The server creates them at start-up from `/etc/tmpfiles.d/vps-locks.conf`,
  and each script that takes one corrects its owner and mode first.
- A lock that a job holds during the update stays held.
- A job refuses a lock file that is a link, a folder or anything else that is not a
  regular file, and says so. Such a file stops every deploy, and the server sends
  an alert that names it.

**Operator actions.** None.
