## 2026-12-15 — A copy declared in backbar.yaml is backed up as its storage says

Auto-apply: no — this change touches the files that enforce the deploy boundary, so the server asks a person before it applies it; run `sudo vps-host-apply --notes-done` once the scaffold bump has deployed

`render-backbar-compose.py` now writes `apps/<copy>/backup.plan` beside a
copy's compose file. The plan names the copy's data volumes in
`BACKUP_PATHS` and, for a service whose storage has `backup: postgres`, the
database dump. At each deploy `vps-secrets-render` appends the plan's
settings to the copy's restic service file in `/etc/restic/services/`, so
`secrets/backup/services/<copy>.env.sops` needs to hold only
`RESTIC_REPOSITORY` and `RESTIC_PASSWORD`. Where the secrets file also sets a
setting the plan decides, the plan's value is used. A server with no copy
declared in backbar.yaml carries no plan, and its backups do not change. The
backup coverage check counts a plan as its copy's service, treats the
copy's cache volumes as exempt, and warns when a plan has no service file to
say where the backup goes.

The change is in `vps-secrets-render`, one of the files that enforce the
deploy boundary. Read the diff of that file, then run
`sudo vps-host-apply --notes-done` on the server once the scaffold bump has
deployed.
