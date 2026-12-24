## 2026-12-24 — Restores stop every app that uses the files, and can be repeated

Auto-apply: yes

`/opt/backup/restore.sh` now reads a snapshot into a private folder while the
apps run. It then stops every running container that uses the files, moves the
files into place and starts the same containers again. The disk needs free
space for the whole snapshot. When there is too little, the script says how
much is missing and stops nothing.

A restore that fails or is killed leaves its apps stopped and a record in
`/var/lib/vps-backup/restore-unfinished/`. Until the restore is repeated, the
service is not backed up and the server deploys nothing. The server sends an
alert at once and then once a day. Run `restore.sh --service NAME` to finish
the same restore, or add `--give-up` to leave the files as they are (docs/09,
"A restore that did not finish").

A restore writes only to the folders that the service backs up now. If the
snapshot does not hold one of them, the script asks before it restores the
others, or needs `--keep-missing-folders`.

Nothing needs doing on the server.
