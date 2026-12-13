## 2026-12-07 — The gateway's restore guard is never backed up, and restores mark the gateway

Auto-apply: yes

The sign-in gateway (vps-scaffold-auth 0fb9a4c) detects a restore of its
database through a second volume, its restore guard, and repeats the
removals made since the backup from a ledger kept there
([docs/gateway-restores.md](../docs/gateway-restores.md)). The platform now
does its part:

- `backup.sh` never backs up a Docker volume named `*_guard`.
- The log export ships `deploy_auth_guard/_data/ledger` every hour, and
  never a guard's `generation` file.
- `/opt/backup/restore.sh` stops a gateway with a guard before it restores
  the gateway's data, and moves the database's `-wal` and `-shm` files aside
  until the restore has succeeded. It then runs `-after-restore`, starts the
  gateway and runs `-check-revocations`. With `--gateway-ledger-dir` it first
  puts back the ledger copy from a rebuild, writing it from a container as
  uid 65532. No restore ever writes a guard volume, and a restore of every
  service now fails when any service fails. None of this happens in a
  scratch restore.
- `scripts/restore.sh` takes `--gateway-ledger` and `--no-gateway-ledger`,
  and `fetch-gateway-ledger.py` fetches the newest ledger copy.
- The renderer refuses `RESTORE_GUARD_DIR` without its own named volume. It
  reads Docker Compose's own configuration, so a server whose apps mention
  the variable needs Docker Compose to render.
- The renderer writes `@contract N` when `apps/auth/auth.caddy` declares
  `# guard-contract: N` on its first line, and server CI runs `-check-guards`
  then. Both are dormant until a server copies such a catalogue.

None of this changes a server that has not added the guard: the host plays
apply unattended, and a restore without a guard runs as before.

**Operator actions.** To turn the guard on, pin a gateway image built from
0fb9a4c or later, and in the same change add `RESTORE_GUARD_DIR=/guard`, the
`auth_guard:/guard` volume and its top-level declaration to
`apps/auth/docker-compose.yml` (`read_only: true` is already set), then
render and commit. A second gateway adds its own `auth_<name>_guard` volume,
and lists its ledger in `log_export_extra_paths` in the inventory with the
four defaults kept. Do not copy a catalogue with `# guard-contract:` yet.
