## 2026-12-07 — The restore guard check reads every app, and a restore of / stops the gateway

Auto-apply: yes

This follows the gateway's restore guard and closes the three gaps the final
review of that change named.

- With Docker present, `check-restore-guard.py` reads every enabled app's
  configuration from Docker Compose, so a `RESTORE_GUARD_DIR` set through an
  `extends` file or an `env_file` outside the app's directory is still
  checked. Without Docker, a mention in any file the app names, to any
  depth, needs Docker to check.
- The check refuses a guard mounted through `volume.subpath`, and a second
  service that mounts the guard volume writable.
- The check refuses, in every enabled app, a writable mount of a guard
  volume other than the gateway's own, a writable bind of a guard's
  directory or of a directory above the volumes directory (directly, or
  through a local volume's `driver_opts`), a `volumes_from` that reaches a
  gateway's service, and any writable `volumes_from` a container. A writable
  mount whose bind source, volume `name` or `driver_opts` device holds a
  variable is refused as well, because the check reads the files without
  interpolation. Each may be taken `:ro` instead.
- `/opt/backup/restore.sh` decides which gateways to stop from the paths the
  latest snapshot holds as well as from `BACKUP_PATHS`, and compares each
  path in its canonical form (`./`, `//`, `..` and links resolved), so a
  restore of `/`, of a path written another way, or under a setting changed
  since the backup, stops and marks the gateway.

**Operator actions.** None. A server whose render now needs Docker is one
that already uses the guard.
