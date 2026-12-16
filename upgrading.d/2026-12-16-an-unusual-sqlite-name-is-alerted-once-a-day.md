## 2026-12-16 — An unusual SQLite database name is alerted once a day

Auto-apply: yes

A SQLite database that `backup.sh` backs up as it stands, because its name
holds a control character or cannot be copied, is now named in an ntfy
alert once a day for each service, rather than on every hourly run. The
backup log still records it on every run. `/var/lib/vps-backup/alerts`
holds, for each service, the date and a SHA-256 digest of each name already
sent that day, so the file holds no name. When a copy of such a name fails
part way, `sqlite-snapshot.py` now removes the partial copy, so staging
holds nothing for it. Nothing needs doing on the server.
