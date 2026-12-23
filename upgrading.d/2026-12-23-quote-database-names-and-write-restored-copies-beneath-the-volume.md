## 2026-12-23 — Quote database names, and write restored copies beneath the volume's folder

Auto-apply: yes
Urgent: yes

The daily SQLite check now quotes each database's file name, so every character
belongs to the name. `restore.sh` now writes each restored SQLite copy beneath
its volume's folder, through a temporary file of its own. A restore stops and
names the database when a folder on the way to it is a link. Only Docker's
folder of volumes may be one. Nothing needs doing on the server.
