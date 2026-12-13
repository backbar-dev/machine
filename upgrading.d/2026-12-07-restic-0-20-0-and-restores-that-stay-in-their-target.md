## 2026-12-07 — restic 0.20.0, and restores that stay inside their target

Auto-apply: yes

The backup role now installs restic 0.20.0 in place of 0.17.3, with the
release's checksums pinned, and refuses a pin below 0.20.0. Before 0.20.0, a
snapshot holding a symlink and a directory of the same name could make
`restic restore` write through the symlink to files outside the restore
target (restic #22180). The monthly restore drill restores as root, so anyone
holding the backup credentials could have used a planted snapshot to write
as root on the server. restic 0.20.0 refuses such a snapshot, and the drill
then reports that service as failed.

The repositories keep their format (version 2), so restic 0.17.3 and 0.20.0
read the same repositories, and nothing is converted. Four changes in
restic 0.19 and 0.20 reach the backup scripts, and each is handled here or needs nothing:

- restic now exits 3 when a path on its command line does not exist. An
  OPTIONAL service whose `BACKUP_PATHS` names a missing path now leaves that
  path off the command line and logs it, and backs up the rest, as before.
- restic no longer applies an exclude to a path named on its command line. A
  SQLite database named directly in `BACKUP_PATHS` is now taken off the
  command line, and its consistent staged copy stands in for it, as before.
- restic now stops when it cannot create its cache directory, where 0.17.3
  only warned. The role creates `/var/cache/restic` for root, so the
  scheduled jobs are unaffected; a person running the scripts as another
  user sets `RESTIC_CACHE_DIR` to a directory that user can write.
- `prune` repacks small pack files more readily, so the weekly verify may
  upload a little more on its first run.

The restore drill's SQLite check now reads regular files only. It used to
follow restored symlinks, which read outside the scratch target and failed
the drill whenever a restored symlink dangled.

No action is needed. A server installs 0.20.0 at its next host apply, and
`restic version` on the box then reports 0.20.0. To restore from a laptop,
use restic 0.20.0 or later there too.
