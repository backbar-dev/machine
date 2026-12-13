## 2026-12-05 — A backup stops when its SQLite staging directory cannot be prepared

Auto-apply: yes

`backup.sh` copies each SQLite database into a staging directory
(`/var/lib/vps-backup/sqlite/<service>` by default) before restic reads it.
That step ran where errexit is suspended, so when the directory could not be
created the staging path came out empty, and the copy helper resolved an
empty path to the current directory. A test run on a laptop left a copy of
a test database inside the repository that way (#228). Run as root with the
same failure, the helper's destination would have been the live database
itself.

`backup.sh` now records a failure for the service ("SQLite staging directory
unavailable") when the directory cannot be prepared, and
`sqlite-snapshot.py` refuses an empty, relative or `/` staging directory and
any copy whose destination is the live database. A healthy server is
unaffected: root can always create the default directory.

**Operator actions.** None from the 2026-12-06 entry on, whose site play
installs the backup scripts. With a scaffold older than that, `site-quick.yml`
does not install them: run the server repo's `ansible/backup.yml` instead.
