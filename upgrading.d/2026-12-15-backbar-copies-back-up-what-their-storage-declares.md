## 2026-12-15 — A copy declared in backbar.yaml is backed up as its storage says

Auto-apply: no — this change touches the files that enforce the deploy boundary, so the server asks a person before it applies it; run `sudo vps-host-apply --notes-done` once the scaffold bump has deployed

`render-backbar-compose.py` now writes `apps/<copy>/backup.plan` beside a
copy's compose file. Version 1 has four backup methods. The plan names the
copy's `files` and `sqlite` volumes in `BACKUP_PATHS`, and lists each
service whose storage has `backup: postgres` in `BACKUP_DUMPS`, by the
copy's exact container name, so each PostgreSQL service is dumped, kept and
restored on its own, under the snapshot tag `<copy>-dump-<service>`. Each
dump runs `pg_dump` inside its container, which reads the password there,
so no password is on a command line on the server, and a dump that fails
saves no snapshot and does not stop the others. A volume with
`backup: none`, or with `mariadb` or `stopped`, which come later, is listed
in `UNBACKED_VOLUMES`, and the backup coverage report shows it as not backed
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
dump, `--component files` the folders, and `--target` needs `--component`;
the restore drill gives each dump and the folders a report line of their
own.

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
