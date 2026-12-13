## 2026-12-06 — check-server-files warns about a volume with no backup

Auto-apply: yes

`check-server-files.sh` now lists the named volumes that the apps declare and
warns about each volume that no backup service covers. The warning never
fails CI; in a pull request it shows as an annotation on the app's compose
file. Nothing changes on a server.

After the pointer bump, read the warnings once. For a volume that holds data
worth keeping, add a backup service (docs/03, step 9). For a cache or a
volume rebuilt from git, add a line to `backup/exempt-volumes.txt` with the
volume's name and the reason (docs/14, "Backup coverage"). To see every
volume with its status, run
`python3 scaffold/scripts/server/check-backup-coverage.py --report`.
