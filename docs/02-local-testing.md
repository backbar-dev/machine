# Local Testing

Two test layers cover different things:

| Layer | What it tests | Tool |
|-------|---------------|------|
| Molecule `default` | All roles deploy correctly on Ubuntu 24.04, in restricted mode | Molecule + Docker |
| Molecule `backup` | Backup role deploys scripts/config with correct permissions | Molecule + Docker |
| Integration tests | `backup.sh` and `restore.sh` actually work end-to-end | Bash + Docker |

---

> **Run the heavy layers on a test box.** The Molecule scenarios and the
> integration tests build images and fill the disk. `scripts/drillbox/drillbox test .
> -- bash scripts/drillbox/molecule-on-box.sh default` (or `backup`, `ssh-socket`,
> `check-fresh`) runs one on a disposable Hetzner box and deletes the box afterwards
> (`docs/maintainers/drill-boxes.md`, "Running tests on a box").

## Molecule — role deployment tests

Molecule tests the Ansible roles against real containerised OS images before
running anything on a real server.

Molecule uses Docker. The [test box script](../scripts/drillbox/molecule-on-box.sh)
installs the test tools from [requirements.txt](../requirements.txt) and the
collections that this repository carries (`scripts/install-collections.py --molecule`).
To run these checks on a Mac with Molecule installed, start Docker Desktop
first.

```bash
docker info
molecule --version
```

### What the `default` scenario covers

Runs every role against **Ubuntu 24.04**, the one platform in
`molecule/default/molecule.yml`. The scenario converges in **restricted mode**
(`deploy_restricted_mode: true` with the signature gate in `converge.yml`), so
CI continuously proves the posture both production servers run. It verifies:
- The `deploy` user exists with the correct SSH key
- The deployed SSH key matches the configured `ansible_ssh_private_key_file`
- `authorized_keys`, sudoers, and the deploy helper script have the expected ownership and permissions
- Deploy's sudoers is the wrapper-only allowlist (`vps-deploy`, `vps-app-logs`, and `vps-app-manage` only when a verb is set) and carries no `NOPASSWD:ALL`
- Neither deploy nor `admin` is in the `docker` group; `admin` exists with full sudo
- SSH password authentication is disabled
- Root SSH login is disabled and SSH is restricted to `deploy` and `admin`
- Docker and the compose plugin are installed
- UFW is active and exposes exactly the expected ports
- `/opt/deploy` exists and is owned by `deploy`

> **Container limitations:** Kernel-level hardening (sysctl settings from
> `os_hardening`) is skipped inside Docker containers — those changes require
> a real kernel. Docker-in-Docker is also skipped — the Docker role installs
> Docker but doesn't start the daemon.

### Running the default scenario

```bash
# Full test run (create → converge → verify → destroy)
molecule test

# Step through manually (useful for debugging)
molecule create
molecule converge
molecule verify
molecule destroy

# Re-run without recreating containers
molecule converge && molecule verify

# Log in to a container for inspection
molecule login --host ubuntu-2404
```

### What the `backup` scenario covers

Tests the backup role in isolation (single Ubuntu container):
- `backup.sh` and `restore.sh` installed at `/opt/backup/` with correct permissions
- Config files at `/etc/restic/` with mode 0600
- Backup and backup-verify systemd units installed
- restic binary present and executable
- Scripts reject bad arguments (syntax smoke test)

### Running the backup scenario

```bash
molecule test -s backup

# Or step through:
molecule converge -s backup
molecule verify -s backup
```

### Verbose output

```bash
molecule converge -- -v      # verbose
molecule converge -- -vvv    # very verbose
```

### Troubleshooting

**`cgroups` error on first run**

```bash
# Docker Desktop → Settings → General
# Enable "Use Virtualization framework" and "Use Rosetta for x86/amd64..."
# Then restart Docker Desktop
```

**`image not found` or pull errors**

```bash
docker pull geerlingguy/docker-ubuntu2404-ansible:latest
```

**A verify assertion fails**

Run `molecule login --host ubuntu-2404` to inspect the container. The container
persists between `converge` and `verify`.

---

## Integration tests — backup + restore end-to-end

Tests that the backup and restore scripts work correctly against a real
PostgreSQL database and a local restic repository.

### Prerequisites

```bash
# macOS
brew install restic

# Debian/Ubuntu
apt install restic
```

Docker must be running. All database operations run via `docker exec` into the
PostgreSQL container — no system `psql` or `pg_dump` required.

### Running the tests

```bash
cd machine
bash backup/tests/integration/run_tests.sh
```

### What gets tested

| Test | What it validates |
|------|------------------|
| `test_dry_run_exits_zero` | `--dry-run` makes no changes, exits 0 |
| `test_backup_creates_snapshot` | A snapshot exists after backup |
| `test_retention_runs_clean` | Inline backup retention runs without prune |
| `test_verify_runs_retention_prune` | Verify mode runs `restic check` and `forget --prune` |
| `test_restore_into_alternate_db` | Rows match after restore to a different DB |
| `test_verify_passes` | Built-in table count check passes after good restore |
| `test_restore_rollback_on_failure` | Original DB is preserved when restore fails |
| `test_partial_failure_continues` | A bad service fails; other services still back up |
| `test_optional_service_skips_stopped_container` | `OPTIONAL=true` skips gracefully, exits 0 |
| `test_list_snapshots` | `--list` shows snapshots for a service |
| `test_retention_selfheals_stale_lock` | A lock orphaned by an unclean interruption is cleared unaided |

The `test_restore_rollback_on_failure` and `test_partial_failure_continues`
tests are the most important — they validate the reliability fixes in the
backup scripts (rollback on failure, per-service failure accumulation).

### The version recorded with each backup

`backup/tests/test-version-tags.sh` backs up real containers and reads the
image and data definition back from each snapshot. The test then runs
retention and pruning on the same history with and without those tags, and
checks that the same snapshots are kept. It needs Docker and restic.
`test-version-tags-stub.sh` covers a Docker that does not answer and a
container replaced during the backup. That test needs only restic.

```bash
bash backup/tests/test-version-tags.sh
bash backup/tests/test-version-tags-stub.sh
```

### A declared copy's methods, live

`backup/tests/integration/test_databases.sh` backs up one copy that uses all
four of version 1's methods (`postgres` twice, `sqlite`, `files` and
`none`), with each container under the compose file's hardening, then
restores each method and compares its rows or bytes with the backup, and
runs the drill. The test builds a small Linux runner with the pinned restic,
so it needs only Docker, and it removes every container, volume and image
it made.

```bash
bash backup/tests/integration/test_databases.sh
```


## Testing rigour: the four escape classes

Every test escape in this platform's history falls into one of four classes.
When adding or reviewing a check, ask which of these it covers — and which it
silently doesn't:

1. **State transitions.** A check that boots a service on a fresh volume
   proves "vN+1 starts", not "vN+1 starts on vN's data" (the postgres 18
   escape, 2026-07-10). Upgrades are dynamic; test the transition, not just
   the destination.
2. **Fault injection.** Happy-path suites rot silently: the reboot drill
   validated clean reboots while an unclean reboot hung boot on cryptswap;
   the backup suite validated completed runs while a stale lock wedged
   retention. Kill things mid-flight in tests (see
   `test_retention_selfheals_stale_lock`).
3. **Guards without proof.** A CI check everyone believes covers something it
   doesn't is worse than no check. THE CONVENTION: **a new CI guard ships
   with evidence it fails on the defect it guards** — re-inject the bug (in a
   scratch clone or test fixture) and put the red run in the PR body. While
   red-teaming, verify the object under test first (grep the version/tag you
   think you're testing — a stale base once defeated three red-teams in a
   row by testing the wrong postgres).
4. **Monitor liveness.** Every check needs an answer to "who notices when
   THIS dies?" — an OnFailure hook, a drift check, a dead-man, or an explicit
   accepted risk. A silently-dead check is class 3 in slow motion.

---

Next: [03-provisioning-a-server.md](03-provisioning-a-server.md)
