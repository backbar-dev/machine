## 2026-12-23 — A restore run directly on a new server asks for the record of removals

Auto-apply: yes

`/opt/backup/restore.sh` now refuses to restore a sign-in gateway on a server
that holds no record of removals reaching back to the backup, unless it is
given `--gateway-ledger-dir DIR` or `--no-gateway-ledger`. It reads the lineage
of the gateway from the database in the backup, and looks for that lineage in
the server's record. When the two do not match, it gives the reason. It checks every gateway before it restores the first
service, and refuses before it stops anything, in one message that names both options. With `--dry-run` it
gives the same refusal. A restore made with `--no-gateway-ledger` there no
longer ends with "Every recorded removal holds". It asks for the administration
pages to be checked instead.

A copy given with `--gateway-ledger-dir` must belong to the gateway in the
backup, or the restore is refused before anything is stopped.

When a gateway that has `-accept-record-gap` reports a gap in its record and
nothing else, `restore.sh` finishes with a warning, an alert and exit code 93,
and a rebuild carries on. The alert gives the command that accepts the gap.

A restore on the server that made the backup, `scripts/restore.sh` and its
drills work as before, and a server has nothing to set. The backup time that
the restore prints is now always in UTC.
