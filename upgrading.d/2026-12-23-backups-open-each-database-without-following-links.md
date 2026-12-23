## 2026-12-23 — Backups open each database without following links

Auto-apply: yes

`sqlite-snapshot.py` now opens each database without following links. A link in
the folders above the path that a service backs up still works when only root
can change those folders. A database that is replaced while it is being opened is
tried again. If it still cannot be opened that way, the service's file backup
fails with the usual alert. Nothing needs doing on the server.
