## 2026-12-24 — vps-app-restore puts an older copy of an app's data back

Auto-apply: yes

A server with `deploy_engine: deployd` gets the command `sudo vps-app-restore`.
It lists the apps whose data it can restore, and the backups and snapshots of
each. It keeps the present data in a snapshot before it restores a copy, and
gives the command that goes back to it. An app with its own PostgreSQL, an app
that writes to a folder of the server and the sign-in gateway are not covered.
Nothing needs doing on the server.
