## 2026-12-15 — A copy declared in backbar.yaml is backed up as its storage says

Auto-apply: no — this change touches the files that enforce the deploy boundary, so the server asks a person before it applies it; run `sudo vps-host-apply --notes-done` once the scaffold bump has deployed

`render-backbar-compose.py` now writes `apps/<copy>/backup.plan` beside a
copy's compose file. Version 1 has four backup methods, and a `data` folder
that states no `backup` uses `files` (revision 17). The plan names the
copy's `files` and `sqlite` volumes in `BACKUP_PATHS`, and the `sqlite`
ones in `SQLITE_REQUIRED` too, so that a night that finds no SQLite database
there fails. In both, each SQLite database is copied through SQLite's online
backup, and a file named `X-wal`, `X-shm` or `X-journal` is left out only
beside a database `X`; `sqlite-snapshot.py` now copies any other such file
as it stands, or as a database when it is one. `backup.sh` escapes each
database's name before restic reads it as an exclude pattern, and reads the
helper's list NUL-separated, so a database named `*`, `[rp]*` or with a line
break in its name no longer leaves its folder, or every folder of the
service, out of the snapshot. The helper handles each path as bytes, so a
database whose name is not valid UTF-8 is copied like any other, where it
once left the service with no file snapshot at all. A name with a control
character, or one that is not UTF-8 and still cannot be copied, is backed up
as it stands. The log records it on every run, and an ntfy alert names it
once a day; `/var/lib/vps-backup/alerts` holds a digest of each name already
sent that day. These faults
were in every earlier release. The plan lists each
service whose storage has `backup: postgres` in `BACKUP_DUMPS`, by the
copy's exact container name, so each PostgreSQL service is dumped, kept and
restored on its own, under the snapshot tag `<copy>-dump-<service>`. Each
dump runs `pg_dump` inside its container, which reads the password there,
so no password is on a command line on the server, and a dump that fails
saves no snapshot and does not stop the others. A volume with
`backup: none` is listed in `UNBACKED_VOLUMES`, and the backup coverage report shows it as not backed
up by the platform. The plan also sets `BACKUP_EXCLUDE` and `OPTIONAL`, so
it alone decides what is taken.
`vps-secrets-render` reads a plan only beside a `backbar.yaml`, refuses one
that names anything but the copy's own volumes and container, and appends
its settings to the copy's restic service file in `/etc/restic/services/`.
`secrets/backup/services/<copy>.env.sops` then needs to hold only
`RESTIC_REPOSITORY` and `RESTIC_PASSWORD`, and may add
`BACKUP_INTERVAL_HOURS`.

The backup set is now installed after the declaration gate rather than when
the release is prepared: `vps-release backup-set`, which `vps-deploy` and
`vps-deployd` call before the switch, or a second render with
`--restic-only` on a checkout. A copy the gate holds keeps the service file
already installed, because its containers keep the previous release.

`backup.sh`, `restore.sh` and `restore-drill.sh` now find a database's
container by its exact name, or by its compose service name as
`deploy-<service>-1`, and no longer by a pattern that could match another
app's container. A service file whose `CONTAINER_NAME` relied on a looser
match, such as part of a container's name, must name the container or its
compose service exactly. `restore.sh` runs its database commands while
connected to `template1`, so a database named `postgres` can be restored in
place. For a declared copy, `restore.sh --component <service>` restores one
dump, `--component @files` the folders, and `--target` needs `--component`;
`--list` shows each dump's snapshots and the folders'. A declared copy's
dump is restored and drilled only from the container named in the plan, and
only once Docker's labels show that the container is the copy's service.
The restore drill gives each dump and the folders a report line of their
own, and drills into a database named `drill_<time>_<process>`, never one
made from the live database's name.

`restore.sh` now loads a dump into a database of its own, with `psql`
stopping at the first error inside one transaction, and accepts the dump
only if it ends with `pg_dump`'s completion line. Only then is the live
database renamed aside and the restored one renamed into place, so a
restore that fails, or is stopped with Ctrl-C or SIGTERM, leaves the live
database as it was. A restore stopped while it renames reads which
databases exist, puts the live name back on one, and says which database is
live and which is kept. `--target` takes a plain name of at most 34 characters,
and `--snapshot` must name a snapshot of the dump being restored. When a
dump's snapshots come from more than one host, as after a rebuild, the
restore asks for `--host` rather than take another server's. `restore.sh`
holds the deploy lock and the backup lock (`/run/vps-backup.lock`) for its
whole run, and `backup.sh` takes the backup lock too, so a backup run waits
for a restore to finish rather than save a half-restored database.

A server with no copy declared in backbar.yaml carries no plan, and its
backups do not change apart from the exact container match. The backup
coverage check counts a plan as its copy's service and treats the copy's own
cache volumes as exempt. On a server that keeps backups, it fails when a
plan has no service file to say where the backup goes.

An automatic rollback, in `vps-deploy` and in deployd, installs the backup
set of the release it returns to. A copy the deploy holds keeps its
installed backup file, and its plan is not read, so one held copy's
malformed plan does not stop the other copies' backups. `vps-deploy` stops
the app declaration check after ten minutes, as deployd already did, and
refuses the deploy as it does when the check cannot run.

The changes are in `vps-secrets-render`, `vps-release` and `vps-deploy`,
which enforce the deploy boundary, and in the backup scripts. Read their
diffs, then run `sudo vps-host-apply --notes-done` on the server once the
scaffold bump has deployed. Until then the installed `vps-secrets-render`
ignores plans, so keep each copy's existing backup settings
(`BACKUP_PATHS`, `CONTAINER_NAME` and the rest) in its secrets file until
the host apply has run, and remove them afterwards.
