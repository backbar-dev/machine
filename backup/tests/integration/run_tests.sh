#!/usr/bin/env bash
# =============================================================================
# run_tests.sh — Integration tests for backup.sh and restore.sh
# =============================================================================
#
# WHAT IT TESTS
#   - Dry-run mode produces no snapshots
#   - Backup creates a restic snapshot
#   - Retention runs after backup once per repository
#   - Verify mode runs restic check plus retention/prune
#   - Verify-only mode does not create new snapshots
#   - Retention retries on transient lock contention
#   - Restore recreates data correctly in an alternate database
#   - Restore drill restores into a throwaway DB, records RPO/RTO, drops it
#   - Post-restore verification passes on good data
#   - Rollback: original database is recovered after a failed restore
#   - Partial failure: one bad service does not abort the others
#   - A failed or successful run sends no mail, even with ALERT_EMAIL and
#     SMTP_* set, and logs the failure summary
#   - OPTIONAL=true service skips a stopped container gracefully
#   - --list shows snapshots for a service
#   - BACKUP_PATHS: files are backed up and restored alongside the database
#   - Multi-service restore: --service a --service b restores both
#   - Files-only services (DB_NAME empty): backup creates only a files snapshot
#     and restore writes files back without touching any database
#   - SQLite under BACKUP_PATHS: a consistent copy is backed up, not the live
#     .db/-wal/-shm, and restore puts it back whole at its original path
#   - A snapshot family that has stopped (no new snapshot for STOPPED_FAMILY_DAYS)
#     is forgotten once older than KEEP_MONTHLY calendar months, the newest
#     included; a live family is left to the keep-* rules
#   - A family no configured service names (a renamed service's old tag) gets
#     the same retention and stopped-family expiry
#   - Each dump's size is compared with the database container's mem_limit,
#     and one at or past DUMP_MEMORY_WARN_PERCENT is logged and notified
#   - The restic pin and the role's floor are at least 0.20.0, with checksums
#   - A crafted snapshot (restic #22180) makes the drill fail and writes
#     nothing beside its scratch target; a snapshot restic made restores its
#     symlinks as links and sets setuid only where the snapshot recorded it
#   - An OPTIONAL service with one path missing backs up the others, and a
#     SQLite database named in BACKUP_PATHS is backed up as its staged copy
#     (restic 0.19 changes: #4467, #5767)
#
# PREREQUISITES
#   - Docker (for PostgreSQL container)
#   - restic at the role's pin or later: CI installs it with
#     scripts/host-tools.py install. An older restic fails
#     the crafted-snapshot test, as it should.
#
# USAGE
#   cd machine
#   bash backup/tests/integration/run_tests.sh                       every test
#   bash backup/tests/integration/run_tests.sh test_verify_passes    one or more
#
# =============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Machine root
REPO_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"

BACKUP_SCRIPT="$REPO_ROOT/ansible/roles/backup/files/backup.sh"
RESTORE_SCRIPT="$REPO_ROOT/ansible/roles/backup/files/restore.sh"
DRILL_SCRIPT="$REPO_ROOT/ansible/roles/backup/files/restore-drill.sh"

# PostgreSQL container settings
PG_CONTAINER="backup-integration-test-postgres"
PG_PORT=15432
PG_DB=testapp
PG_USER=testapp
PG_PASSWORD=testpass
PG_IMAGE="postgres:17-alpine@sha256:84962f84a57fd2e6333de040999ad81cb6497e10bbf428579955fec06c5db325"

RESTIC_REPO_DIR=""  # set in setup()
CONFIG_DIR=""       # set in setup()
REAL_RESTIC=""

PASS=0
FAIL=0

# ---------------------------------------------------------------------------
# Dependency check
# ---------------------------------------------------------------------------

check_deps() {
  local missing=()
  command -v docker  &>/dev/null || missing+=(docker)
  command -v restic  &>/dev/null || missing+=(restic)
  if [[ ${#missing[@]} -gt 0 ]]; then
    echo "ERROR: missing required tools: ${missing[*]}" >&2
    echo "Install with: brew install restic  (macOS)" >&2
    echo "          or: apt install restic  (Debian/Ubuntu)" >&2
    exit 1
  fi

  REAL_RESTIC="$(command -v restic)"
}

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

header() {
  echo ""
  echo "━━━ $* ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
}
pass() { echo "[PASS] $*"; PASS=$((PASS + 1)); }
fail() { echo "[FAIL] $*" >&2; FAIL=$((FAIL + 1)); }

# ---------------------------------------------------------------------------
# Script wrappers
# ---------------------------------------------------------------------------

run_backup() {
  BACKUP_CONFIG_DIR="$CONFIG_DIR" "$BACKUP_SCRIPT" "$@"
}

run_restore() {
  BACKUP_CONFIG_DIR="$CONFIG_DIR" "$RESTORE_SCRIPT" "$@"
}

# ---------------------------------------------------------------------------
# PostgreSQL helpers (via docker exec — no system psql needed)
# ---------------------------------------------------------------------------

_psql() {
  # Run as the app user (PG_USER is set as the superuser in this test container)
  docker exec -i -e PGPASSWORD="$PG_PASSWORD" "$PG_CONTAINER" \
    psql --username "$PG_USER" --no-password "$@"
}

psql_retry() {
  local attempts=0
  while true; do
    if _psql "$@"; then
      return 0
    fi

    attempts=$((attempts + 1))
    if [[ "$attempts" -ge 20 ]]; then
      echo "ERROR: PostgreSQL did not accept stable psql connections in time." >&2
      return 1
    fi

    sleep 1
  done
}

wait_for_postgres() {
  local stable_checks=0
  echo -n "Waiting for PostgreSQL"

  for _ in $(seq 1 60); do
    if _psql --dbname postgres --tuples-only --command "SELECT 1" > /dev/null 2>&1 &&
       _psql --dbname "$PG_DB" --tuples-only --command "SELECT 1" > /dev/null 2>&1; then
      stable_checks=$((stable_checks + 1))
      if [[ "$stable_checks" -ge 3 ]]; then
        echo " ready."
        return 0
      fi
    else
      stable_checks=0
    fi

    sleep 1
    echo -n "."
  done

  echo ""
  echo "ERROR: PostgreSQL did not become stably ready in time." >&2
  docker logs "$PG_CONTAINER" 2>&1 | tail -n 50 >&2 || true
  return 1
}

ensure_database_exists() {
  local db_name="$1"
  local exists=""

  exists="$(_psql --dbname postgres --tuples-only \
    --command "SELECT 1 FROM pg_database WHERE datname = '${db_name}'" 2>/dev/null | tr -d ' ')"

  if [[ "$exists" == "1" ]]; then
    return 0
  fi

  if _psql --dbname postgres --command "CREATE DATABASE \"${db_name}\";" > /dev/null 2>&1; then
    return 0
  fi

  exists="$(_psql --dbname postgres --tuples-only \
    --command "SELECT 1 FROM pg_database WHERE datname = '${db_name}'" 2>/dev/null | tr -d ' ')"

  if [[ "$exists" == "1" ]]; then
    return 0
  fi

  echo "ERROR: database '${db_name}' was not available after PostgreSQL startup." >&2
  return 1
}

snapshot_count() {
  local repo_path="$1" password="$2"
  RESTIC_PASSWORD="$password" restic -r "$repo_path" snapshots --json 2>/dev/null \
    | python3 -c 'import json,sys; d=json.load(sys.stdin); print(len(d))'
}

# ---------------------------------------------------------------------------
# Setup / teardown
# ---------------------------------------------------------------------------

setup() {
  header "Setup"

  RESTIC_REPO_DIR="$(mktemp -d)"
  CONFIG_DIR="$(mktemp -d)"
  # backup.sh stages SQLite copies under root's /var/lib/vps-backup/sqlite by
  # default, and now refuses to back up when it cannot prepare that directory;
  # the tests run as a normal user, so every backup and restore stages here.
  SQLITE_STAGING_DIR="$(mktemp -d)"
  export SQLITE_STAGING_DIR
  # The scripts keep restic's cache in root's /var/cache/restic by default.
  # restic 0.20 stops when it cannot create its cache directory (0.17 only
  # warned), so the tests, which run as a normal user, keep it here.
  RESTIC_CACHE_DIR="$(mktemp -d)"
  export RESTIC_CACHE_DIR
  # backup.sh and restore.sh hold the backup lock, and restore.sh the deploy
  # lock, for their whole run; both live in root's /run on a server.
  BACKUP_LOCK="$(mktemp -d)/backup.lock"
  RESTORE_DEPLOY_LOCK="$(dirname "$BACKUP_LOCK")/deploy.lock"
  # restore.sh keeps its record of an unfinished restore in root's folder.
  RESTORE_UNFINISHED_DIR="$(mktemp -d)"
  RESTORE_STAGING_DIR="$RESTORE_UNFINISHED_DIR.staging"
  export BACKUP_LOCK RESTORE_DEPLOY_LOCK RESTORE_UNFINISHED_DIR RESTORE_STAGING_DIR

  # Start PostgreSQL container — POSTGRES_USER becomes the superuser,
  # which allows it to CREATE/ALTER/DROP databases in the tests below.
  docker run --pull=never -d --name "$PG_CONTAINER" \
    -e POSTGRES_DB="$PG_DB" \
    -e POSTGRES_USER="$PG_USER" \
    -e POSTGRES_PASSWORD="$PG_PASSWORD" \
    -p "127.0.0.1:${PG_PORT}:5432" \
    "$PG_IMAGE" \
    > /dev/null

  wait_for_postgres

  # CI can occasionally report PostgreSQL ready before POSTGRES_DB has been
  # fully created, so make that step explicit before seeding fixtures.
  ensure_database_exists "$PG_DB"

  # Seed the test database
  psql_retry --dbname "$PG_DB" < "$SCRIPT_DIR/seed.sql"
  echo "Test database seeded (3 users)."

  # Write global config
  cp "$SCRIPT_DIR/fixtures/config.env" "$CONFIG_DIR/config.env"

  # Write service config (inject runtime values)
  mkdir -p "$CONFIG_DIR/services"
  cat > "$CONFIG_DIR/services/testapp.env" <<EOF
SERVICE_NAME=testapp
CONTAINER_NAME=${PG_CONTAINER}
RESTIC_REPOSITORY=${RESTIC_REPO_DIR}/testapp
RESTIC_PASSWORD=test-repo-password
DB_NAME=${PG_DB}
DB_USER=${PG_USER}
DB_PASSWORD=${PG_PASSWORD}
STDIN_FILENAME=testapp-db.sql
OPTIONAL=false
EOF

  echo "Config written to $CONFIG_DIR"
}

teardown() {
  echo ""
  header "Teardown"
  docker rm -f "$PG_CONTAINER" 2>/dev/null || true
  [[ -n "$RESTIC_REPO_DIR" ]] && rm -rf "$RESTIC_REPO_DIR"
  [[ -n "$CONFIG_DIR" ]] && rm -rf "$CONFIG_DIR"
  [[ -n "${SQLITE_STAGING_DIR:-}" ]] && rm -rf "$SQLITE_STAGING_DIR"
  [[ -n "${RESTIC_CACHE_DIR:-}" ]] && rm -rf "$RESTIC_CACHE_DIR"
  echo "Done."
}

# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

test_dry_run_exits_zero() {
  header "test_dry_run_exits_zero"
  if run_backup --dry-run > /dev/null 2>&1; then
    pass "dry-run exits 0 and makes no changes"
  else
    fail "dry-run exited non-zero"
  fi
}

test_backup_creates_snapshot() {
  header "test_backup_creates_snapshot"
  run_backup > /dev/null 2>&1

  local count
  count="$(snapshot_count "${RESTIC_REPO_DIR}/testapp" "test-repo-password")"

  if [[ "$count" -ge 1 ]]; then
    pass "backup created $count snapshot(s)"
  else
    fail "no snapshots found after backup"
  fi
}

test_restore_drill() {
  header "test_restore_drill"
  local drill_state exit_code=0
  drill_state="$(mktemp -d)"

  BACKUP_CONFIG_DIR="$CONFIG_DIR" DRILL_STATE_DIR="$drill_state" \
    "$DRILL_SCRIPT" > /dev/null 2>&1 || exit_code=$?

  local report="$drill_state/latest.txt"
  local drill_db_exists
  drill_db_exists="$(_psql --dbname postgres --tuples-only \
    --command "SELECT 1 FROM pg_database WHERE datname = '${PG_DB}_drill'" 2>/dev/null | tr -d ' ')"

  if [[ "$exit_code" -ne 0 ]]; then
    fail "restore_drill: exited $exit_code"
  elif ! grep -Eq '^testapp \| mode=db \| snapshot=\S+ \| rpo=\S+ \| rto=\S+ \| PASS$' "$report" 2>/dev/null; then
    fail "restore_drill: no PASS row with RPO/RTO for testapp in $report"
  elif [[ "$drill_db_exists" == "1" ]]; then
    fail "restore_drill: throwaway database ${PG_DB}_drill was not dropped"
  else
    pass "restore_drill: PASS row with RPO/RTO recorded and drill DB dropped"
  fi

  rm -rf "$drill_state"
}

test_retention_runs_clean() {
  header "test_retention_runs_clean"
  # Run backup again to get a second snapshot, then verify retention still runs.
  local output
  output="$(run_backup 2>&1)"

  local count
  count="$(snapshot_count "${RESTIC_REPO_DIR}/testapp" "test-repo-password")"

  local retention_count
  retention_count="$(printf '%s\n' "$output" | grep -c "\[testapp\] Applying retention")"

  if [[ "$count" -ge 1 && "$retention_count" -eq 1 ]]; then
    pass "retention ran once per repository during backup ($count snapshot(s) kept)"
  else
    fail "expected one retention pass and snapshots to remain (count=$count retention_logs=$retention_count)"
  fi
}

test_verify_runs_retention_prune() {
  header "test_verify_runs_retention_prune"

  if run_backup --verify > /dev/null 2>&1; then
    pass "verify ran restic check and retention/prune cleanly"
  else
    fail "verify mode failed"
  fi
}

test_verify_only_does_not_create_snapshot() {
  header "test_verify_only_does_not_create_snapshot"

  run_backup --service testapp > /dev/null 2>&1

  local before after output
  before="$(snapshot_count "${RESTIC_REPO_DIR}/testapp" "test-repo-password")"
  output="$(run_backup --verify-only --service testapp 2>&1)"
  after="$(snapshot_count "${RESTIC_REPO_DIR}/testapp" "test-repo-password")"

  if [[ "$before" != "$after" ]]; then
    fail "verify-only created or removed snapshots unexpectedly (before=$before after=$after)"
  elif printf '%s\n' "$output" | grep -q "Backing up"; then
    fail "verify-only should not run backup creation"
  elif printf '%s\n' "$output" | grep -q "Running verification-only pass"; then
    pass "verify-only skipped backup creation and verified the repository"
  else
    fail "verify-only did not log the expected verification-only mode"
  fi
}

test_retention_retries_on_lock_contention() {
  header "test_retention_retries_on_lock_contention"

  local shim_dir shim_path state_file output exit_code=0 count
  shim_dir="$(mktemp -d)"
  shim_path="$shim_dir/restic"
  state_file="$shim_dir/forget-attempts"

  cat > "$shim_path" <<EOF
#!/usr/bin/env bash
set -euo pipefail
STATE_FILE="${state_file}"
REAL_RESTIC="${REAL_RESTIC}"

if [[ "\${1:-}" == "forget" ]]; then
  attempt=0
  [[ -f "\$STATE_FILE" ]] && attempt="\$(cat "\$STATE_FILE")"
  attempt=\$((attempt + 1))
  printf '%s' "\$attempt" > "\$STATE_FILE"
  if [[ "\$attempt" -le 2 ]]; then
    echo "repo already locked, waiting up to 0s for the lock" >&2
    echo "unable to create lock in backend: repository is already locked exclusively by PID 999 on integration-test by root (UID 0, GID 0)" >&2
    exit 1
  fi
fi

exec "\$REAL_RESTIC" "\$@"
EOF
  chmod +x "$shim_path"

  output="$(PATH="$shim_dir:$PATH" BACKUP_CONFIG_DIR="$CONFIG_DIR" "$BACKUP_SCRIPT" --service testapp 2>&1)" || exit_code=$?
  count="$(snapshot_count "${RESTIC_REPO_DIR}/testapp" "test-repo-password")"

  rm -rf "$shim_dir"

  if [[ "$exit_code" -ne 0 ]]; then
    fail "backup should succeed after transient lock contention retries (exit=$exit_code)"
  elif [[ "$count" -lt 1 ]]; then
    fail "backup did not save a snapshot while retrying retention"
  elif printf '%s\n' "$output" | grep -q "retention hit a repository lock; retrying"; then
    pass "retention retried on lock contention and the backup still succeeded"
  else
    fail "expected lock retry log output during retention"
  fi
}

test_retention_selfheals_stale_lock() {
  header "test_retention_selfheals_stale_lock"

  # Plant a GENUINE stale lock: a real restic process holds its shared lock
  # while blocked on stdin, then dies uncleanly (SIGKILL) — exactly what a
  # reboot mid-backup leaves behind (seen live 2026-07-10, when one repo's
  # retention then failed every hourly run until a manual unlock). The
  # backup script's retry wrapper must clear it and complete unaided.
  local repo="${RESTIC_REPO_DIR}/testapp" job_pid output exit_code=0 i=0
  local input="$CONFIG_DIR/retention-input" lock=""

  # Opening the FIFO read/write keeps stdin open without a second process.
  # Wait for a published lock, not the temporary file used to write it.
  mkfifo -m 600 "$input"
  RESTIC_REPOSITORY="$repo" RESTIC_PASSWORD="test-repo-password" \
    "$REAL_RESTIC" backup --stdin --stdin-filename chaos <>"$input" >/dev/null 2>&1 &
  job_pid=$!
  while (( i < 20 )); do
    lock="$(RESTIC_REPOSITORY="$repo" RESTIC_PASSWORD="test-repo-password" \
      "$REAL_RESTIC" list locks --no-lock 2>/dev/null)" || lock=""
    [[ "$lock" =~ ^[0-9a-f]{64}$ ]] && break
    sleep 0.2; i=$((i + 1))
  done
  kill -9 "$job_pid" 2>/dev/null || true
  wait "$job_pid" 2>/dev/null || true
  rm -f "$input"

  if [[ ! "$lock" =~ ^[0-9a-f]{64}$ || ! -f "$repo/locks/$lock" ]]; then
    fail "test setup: no complete stale lock was left behind"
    return
  fi

  # Exercise the script's retry immediately, without restic's five-minute wait.
  output="$(RESTIC_RETRY_LOCK_DURATION=0s BACKUP_CONFIG_DIR="$CONFIG_DIR" \
    "$BACKUP_SCRIPT" --service testapp 2>&1)" || exit_code=$?

  if [[ "$exit_code" -ne 0 ]]; then
    fail "backup should self-heal a stale lock without intervention (exit=$exit_code)"
  elif [[ -f "$repo/locks/$lock" ]]; then
    fail "retention left the planted lock $lock in place"
  elif [[ -n "$(ls "$repo/locks" 2>/dev/null)" ]]; then
    fail "another lock remained after retention cleared $lock"
  else
    pass "stale lock was cleared unaided and backup+retention succeeded"
    return
  fi
  printf '%s\n' "$output" >&2
}

test_restore_into_alternate_db() {
  header "test_restore_into_alternate_db"
  local target="testapp_restore_test"

  _psql --dbname postgres --command "DROP DATABASE IF EXISTS \"$target\";" > /dev/null

  RESTORE_NO_CONFIRM=true run_restore \
    --service testapp \
    --target "$target" > /dev/null 2>&1

  local count
  count="$(_psql --dbname "$target" --tuples-only \
    --command "SELECT COUNT(*) FROM users" | tr -d ' ')"

  if [[ "$count" -eq 3 ]]; then
    pass "restore: all 3 rows present in alternate database"
  else
    fail "restore: expected 3 rows, got '$count'"
  fi

  _psql --dbname postgres --command "DROP DATABASE IF EXISTS \"$target\";" > /dev/null
}

test_verify_passes() {
  header "test_verify_passes"
  local target="testapp_verify_test"

  _psql --dbname postgres --command "DROP DATABASE IF EXISTS \"$target\";" > /dev/null

  if RESTORE_NO_CONFIRM=true run_restore \
       --service testapp \
       --target "$target" > /dev/null 2>&1; then
    pass "restore with built-in verification passed"
  else
    fail "restore with built-in verification failed unexpectedly"
  fi

  _psql --dbname postgres --command "DROP DATABASE IF EXISTS \"$target\";" > /dev/null
}

test_restore_rollback_on_failure() {
  header "test_restore_rollback_on_failure"

  # Create a database with known sentinel data.
  local sentinel_db="rollback_test_db"
  _psql --dbname postgres --command "DROP DATABASE IF EXISTS \"$sentinel_db\";" > /dev/null
  _psql --dbname postgres --command "CREATE DATABASE \"$sentinel_db\";" > /dev/null
  _psql --dbname "$sentinel_db" --command \
    "CREATE TABLE sentinel (val INT); INSERT INTO sentinel VALUES (42);" > /dev/null

  # Write a service config that points to a non-existent restic repository.
  cat > "$CONFIG_DIR/services/rollback-test.env" <<EOF
SERVICE_NAME=rollback-test
CONTAINER_NAME=${PG_CONTAINER}
RESTIC_REPOSITORY=${RESTIC_REPO_DIR}/does-not-exist
RESTIC_PASSWORD=wrong-password
DB_NAME=${sentinel_db}
DB_USER=${PG_USER}
DB_PASSWORD=${PG_PASSWORD}
STDIN_FILENAME=rollback-test.sql
OPTIONAL=false
EOF

  # Attempt restore — must fail because the restic repository does not exist.
  local exit_code=0
  RESTORE_NO_CONFIRM=true BACKUP_CONFIG_DIR="$CONFIG_DIR" \
    "$RESTORE_SCRIPT" --service rollback-test > /dev/null 2>&1 || exit_code=$?

  if [[ "$exit_code" -eq 0 ]]; then
    fail "rollback test: restore should have failed but exited 0"
  else
    # The original database should have been rolled back.
    local val
    val="$(_psql --dbname "$sentinel_db" --tuples-only \
      --command "SELECT val FROM sentinel LIMIT 1" | tr -d ' ')"

    if [[ "$val" == "42" ]]; then
      pass "rollback: original database data preserved after failed restore"
    else
      fail "rollback: sentinel value not found (got '$val') — database was NOT rolled back"
    fi
  fi

  rm -f "$CONFIG_DIR/services/rollback-test.env"
  _psql --dbname postgres --command "DROP DATABASE IF EXISTS \"$sentinel_db\";" > /dev/null
}

test_restore_live_db_with_active_session_fails_cleanly() {
  header "test_restore_live_db_with_active_session_fails_cleanly"

  local sentinel_db="rename_blocked_db"
  _psql --dbname postgres --command "DROP DATABASE IF EXISTS \"$sentinel_db\";" > /dev/null
  _psql --dbname postgres --command "CREATE DATABASE \"$sentinel_db\";" > /dev/null
  _psql --dbname "$sentinel_db" --command \
    "CREATE TABLE sentinel (val INT); INSERT INTO sentinel VALUES (7);" > /dev/null

  cat > "$CONFIG_DIR/services/rename-blocked.env" <<EOF
SERVICE_NAME=rename-blocked
CONTAINER_NAME=${PG_CONTAINER}
RESTIC_REPOSITORY=${RESTIC_REPO_DIR}/rename-blocked
RESTIC_PASSWORD=rename-blocked-password
DB_NAME=${sentinel_db}
DB_USER=${PG_USER}
DB_PASSWORD=${PG_PASSWORD}
STDIN_FILENAME=rename-blocked.sql
OPTIONAL=false
EOF

  docker exec -d -e PGPASSWORD="$PG_PASSWORD" "$PG_CONTAINER" \
    psql --username "$PG_USER" --no-password --dbname "$sentinel_db" \
    --command "SELECT pg_sleep(15);" > /dev/null

  local attempts=0
  local session_count=0
  while [[ "$attempts" -lt 20 ]]; do
    session_count="$(_psql --dbname postgres --tuples-only --command \
      "SELECT COUNT(*) FROM pg_stat_activity WHERE datname = '${sentinel_db}' AND pid <> pg_backend_pid();" \
      | tr -d ' ')" || session_count=0
    if [[ "$session_count" -ge 1 ]]; then
      break
    fi
    attempts=$((attempts + 1))
    sleep 1
  done

  local output="" exit_code=0
  output="$(RESTORE_NO_CONFIRM=true BACKUP_CONFIG_DIR="$CONFIG_DIR" \
    "$RESTORE_SCRIPT" --service rename-blocked 2>&1)" || exit_code=$?

  local original_exists rollback_count val
  original_exists="$(_psql --dbname postgres --tuples-only \
    --command "SELECT COUNT(*) FROM pg_database WHERE datname = '${sentinel_db}'" | tr -d ' ')"
  rollback_count="$(_psql --dbname postgres --tuples-only \
    --command "SELECT COUNT(*) FROM pg_database WHERE datname LIKE '${sentinel_db}_pre_restore_%'" | tr -d ' ')"
  val="$(_psql --dbname "$sentinel_db" --tuples-only \
    --command "SELECT val FROM sentinel LIMIT 1" | tr -d ' ')"

  _psql --dbname postgres --command \
    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '${sentinel_db}' AND pid <> pg_backend_pid();" \
    > /dev/null

  rm -f "$CONFIG_DIR/services/rename-blocked.env"
  _psql --dbname postgres --command "DROP DATABASE IF EXISTS \"$sentinel_db\";" > /dev/null

  if [[ "$exit_code" -eq 0 ]]; then
    fail "rename_blocked: restore should have failed but exited 0"
  elif [[ "$original_exists" != "1" || "$rollback_count" != "0" || "$val" != "7" ]]; then
    fail "rename_blocked: expected original db to remain untouched (exists=$original_exists rollback_count=$rollback_count val=$val)"
  elif [[ "$output" == *"Rollback source"* ]]; then
    fail "rename_blocked: restore reported a rollback source even though rename never succeeded"
  else
    pass "rename_blocked: active session blocked rename without creating fake rollback state"
  fi
}

test_partial_failure_continues() {
  header "test_partial_failure_continues"

  # Add a service config with a blank SERVICE_NAME to trigger validation failure.
  # Alphabetically 'aaa-bad.env' sorts before 'testapp.env' so with the old
  # (broken) behaviour the script would exit before reaching testapp.
  cat > "$CONFIG_DIR/services/aaa-bad.env" <<EOF
SERVICE_NAME=
CONTAINER_NAME=nonexistent-container
RESTIC_REPOSITORY=${RESTIC_REPO_DIR}/bad
RESTIC_PASSWORD=test-password
DB_NAME=nonexistent
DB_USER=${PG_USER}
DB_PASSWORD=${PG_PASSWORD}
STDIN_FILENAME=bad.sql
EOF

  # Script should exit non-zero (aaa-bad.env fails) but still back up testapp.
  # Note: do NOT compare snapshot counts — restic's retention policy can prune
  # existing snapshots during the same run, keeping the count flat.
  # Instead, check that backup.sh logged success for the testapp service.
  local exit_code=0
  local output
  output="$(run_backup 2>&1)" || exit_code=$?

  rm -f "$CONFIG_DIR/services/aaa-bad.env"

  if [[ "$exit_code" -eq 0 ]]; then
    fail "partial failure: backup should exit non-zero when a service fails"
  elif echo "$output" | grep -q "\[testapp\] Backup complete"; then
    pass "partial failure: testapp backed up despite bad service failing (exit $exit_code)"
  else
    fail "partial failure: testapp was NOT backed up"
  fi
}

test_failure_sends_no_mail() {
  header "test_failure_sends_no_mail"
  # The fixture config still sets ALERT_EMAIL, SMTP_* and NOTIFY_ON_SUCCESS,
  # as a server may until its operator removes them. Mail commands on PATH
  # record any call; backup.sh must make none, on failure or on success, and
  # must log the failure summary for the journal instead.
  local shim_dir output exit_code=0 ok_output ok_exit=0 cmd
  shim_dir="$(mktemp -d)"
  for cmd in msmtp sendmail mail; do
    printf '#!/bin/sh\necho "%s" >> "%s/mail-calls"\n' "$cmd" "$shim_dir" > "$shim_dir/$cmd"
    chmod +x "$shim_dir/$cmd"
  done
  cat > "$CONFIG_DIR/services/aaa-bad.env" <<EOF
SERVICE_NAME=
CONTAINER_NAME=nonexistent-container
RESTIC_REPOSITORY=${RESTIC_REPO_DIR}/bad
RESTIC_PASSWORD=test-password
DB_NAME=nonexistent
DB_USER=${PG_USER}
DB_PASSWORD=${PG_PASSWORD}
STDIN_FILENAME=bad.sql
EOF
  output="$(PATH="$shim_dir:$PATH" run_backup 2>&1)" || exit_code=$?
  rm -f "$CONFIG_DIR/services/aaa-bad.env"
  ok_output="$(PATH="$shim_dir:$PATH" run_backup --service testapp 2>&1)" || ok_exit=$?

  if [[ "$exit_code" -eq 0 ]]; then
    fail "no_mail: a failed run should exit non-zero"
  elif [[ "$ok_exit" -ne 0 ]]; then
    fail "no_mail: the successful run failed (exit $ok_exit)"
  elif [[ -s "$shim_dir/mail-calls" ]]; then
    fail "no_mail: a mail command was called: $(tr '\n' ' ' < "$shim_dir/mail-calls")"
  elif ! grep -q "\[BACKUP FAILED\]" <<<"$output"; then
    fail "no_mail: the failure summary was not logged"
  elif grep -qi "notification\|ops@example.invalid\|not-a-real-password" <<<"$output$ok_output"; then
    fail "no_mail: the output mentions a notification, the address or the password"
  else
    pass "no_mail: no mail is sent with ALERT_EMAIL and SMTP_* set, and the failure summary is logged"
  fi
  rm -rf "$shim_dir"
}

test_optional_service_skips_stopped_container() {
  header "test_optional_service_skips_stopped_container"

  # Swap out testapp for an OPTIONAL service pointing at a non-existent container.
  mv "$CONFIG_DIR/services/testapp.env" "$CONFIG_DIR/services/testapp.env.bak"
  cat > "$CONFIG_DIR/services/optional.env" <<EOF
SERVICE_NAME=optional-svc
CONTAINER_NAME=nonexistent-container-12345
RESTIC_REPOSITORY=${RESTIC_REPO_DIR}/optional
RESTIC_PASSWORD=test-password
DB_NAME=nonexistent
DB_USER=nobody
DB_PASSWORD=
STDIN_FILENAME=optional.sql
OPTIONAL=true
EOF

  local exit_code=0
  local output
  output="$(run_backup 2>&1)" || exit_code=$?

  mv "$CONFIG_DIR/services/testapp.env.bak" "$CONFIG_DIR/services/testapp.env"
  rm -f "$CONFIG_DIR/services/optional.env"

  if [[ "$exit_code" -ne 0 ]]; then
    fail "optional service: backup exited non-zero ($exit_code) — optional skip should exit 0"
  elif echo "$output" | grep -q "skipping (OPTIONAL=true)"; then
    pass "optional service: stopped container skipped gracefully, overall exit 0"
  else
    fail "optional service: did not log expected skip message"
  fi
}

test_list_snapshots() {
  header "test_list_snapshots"

  local output
  output="$(BACKUP_CONFIG_DIR="$CONFIG_DIR" "$RESTORE_SCRIPT" --service testapp --list 2>&1)"

  if echo "$output" | grep -q "testapp"; then
    pass "--list shows testapp snapshots"
  else
    fail "--list did not show testapp snapshots"
  fi
}

test_backup_paths() {
  header "test_backup_paths"

  # Create a temp directory with test files that will be backed up.
  # On macOS, mktemp returns /var/... paths but /var is a symlink to /private/var.
  # Use /private/tmp directly to get a real (non-symlinked) path.
  local test_files_dir
  if [[ "$(uname -s)" == "Darwin" ]]; then
    test_files_dir="$(mktemp -d /private/tmp/backup-test-XXXXXX)"
  else
    test_files_dir="$(mktemp -d)"
  fi
  mkdir -p "$test_files_dir/data"
  echo "marker-content" > "$test_files_dir/data/marker.txt"
  echo "other-content"  > "$test_files_dir/data/other.txt"

  # Temporarily add BACKUP_PATHS to the testapp service config.
  cp "$CONFIG_DIR/services/testapp.env" "$CONFIG_DIR/services/testapp.env.bak"
  echo "BACKUP_PATHS=${test_files_dir}" >> "$CONFIG_DIR/services/testapp.env"

  # Run backup — should create a DB snapshot AND a files snapshot.
  run_backup --service testapp > /dev/null 2>&1

  local file_snap_count
  file_snap_count="$(RESTIC_PASSWORD=test-repo-password restic \
    -r "${RESTIC_REPO_DIR}/testapp" \
    snapshots --tag "testapp-files" --json 2>/dev/null \
    | python3 -c 'import json,sys; print(len(json.load(sys.stdin)))')"

  if [[ "$file_snap_count" -lt 1 ]]; then
    fail "backup_paths: no file snapshot found after backup"
    cp "$CONFIG_DIR/services/testapp.env.bak" "$CONFIG_DIR/services/testapp.env"
    rm -f "$CONFIG_DIR/services/testapp.env.bak"
    rm -rf "$test_files_dir"
    return
  fi

  # One snapshot, three restores. Both an edited file and a missing one
  # must stay that way until the live database and its files are requested.
  echo "newer-content" > "$test_files_dir/data/marker.txt"
  rm -f "$test_files_dir/data/other.txt"
  local target="testapp_paths_test" preview
  _psql --dbname postgres --command "DROP DATABASE IF EXISTS \"$target\";" > /dev/null

  if preview="$(run_restore --service testapp --target "$target" --dry-run 2>&1)" &&
    [[ "$preview" == *"psql $target"* && "$preview" != *"restic restore"* ]]; then
    pass "backup_paths: the alternate target previews only the database"
  else
    fail "backup_paths: wrong alternate-target preview"
  fi

  check_restore_paths "$test_files_dir" "$target" keep --target "$target"
  check_restore_paths "$test_files_dir" "$PG_DB" keep --no-files
  check_restore_paths "$test_files_dir" "$PG_DB" restore

  mv "$CONFIG_DIR/services/testapp.env.bak" "$CONFIG_DIR/services/testapp.env"
  rm -rf "$test_files_dir"
  _psql --dbname postgres --command "DROP DATABASE IF EXISTS \"$target\";" > /dev/null
}

check_restore_paths() {
  local dir="$1/data" target="$2" files="$3" count
  shift 3
  if [[ "$target" == "$PG_DB" ]]; then
    # Prove the database was actually replaced in both live restores.
    _psql --dbname "$PG_DB" --command "INSERT INTO users (name) VALUES ('after backup')" > /dev/null
  fi
  if ! RESTORE_NO_CONFIRM=true run_restore --service testapp "$@" > /dev/null 2>&1; then
    fail "backup_paths: restore into $target ($*) failed"
    return
  fi
  count="$(_psql --dbname "$target" --tuples-only --command "SELECT COUNT(*) FROM users" | tr -d ' ')" || count=0
  if [[ "$count" != 3 ]]; then
    fail "backup_paths: expected 3 restored rows in $target, found $count"
  elif [[ "$files" == keep ]]; then
    if grep -qx newer-content "$dir/marker.txt" && [[ ! -e "$dir/other.txt" ]]; then
      pass "backup_paths: $* restored the database and left the files alone"
    else
      fail "backup_paths: $* touched live files"
    fi
  elif grep -qx marker-content "$dir/marker.txt" && grep -qx other-content "$dir/other.txt"; then
    pass "backup_paths: the live restore recovered the database and both files"
  else
    fail "backup_paths: the live restore missed a file"
  fi
}


test_files_only_service() {
  header "test_files_only_service"

  # Create a directory with marker files outside any database.
  # See note in test_backup_paths re: /private/tmp on macOS.
  local files_dir
  if [[ "$(uname -s)" == "Darwin" ]]; then
    files_dir="$(mktemp -d /private/tmp/files-only-XXXXXX)"
  else
    files_dir="$(mktemp -d)"
  fi
  mkdir -p "$files_dir/config"
  echo "files-only-marker" > "$files_dir/config/app.yaml"

  cat > "$CONFIG_DIR/services/configsvc.env" <<EOF
SERVICE_NAME=configsvc
RESTIC_REPOSITORY=${RESTIC_REPO_DIR}/configsvc
RESTIC_PASSWORD=files-only-password
BACKUP_PATHS=${files_dir}
EOF

  # Backup: should create exactly one snapshot tagged configsvc-files,
  # and zero snapshots tagged configsvc (no DB snapshot).
  run_backup --service configsvc > /dev/null 2>&1

  local files_count db_count
  files_count="$(RESTIC_PASSWORD=files-only-password restic \
    -r "${RESTIC_REPO_DIR}/configsvc" \
    snapshots --tag "configsvc-files" --json 2>/dev/null \
    | python3 -c 'import json,sys; print(len(json.load(sys.stdin)))')"
  db_count="$(RESTIC_PASSWORD=files-only-password restic \
    -r "${RESTIC_REPO_DIR}/configsvc" \
    snapshots --tag "configsvc" --json 2>/dev/null \
    | python3 -c 'import json,sys; d=json.load(sys.stdin); print(sum(1 for s in d if "configsvc-files" not in s.get("tags", [])))')"

  if [[ "$files_count" -lt 1 || "$db_count" -ne 0 ]]; then
    fail "files_only: expected files snapshot and no db snapshot (files=$files_count db=$db_count)"
    rm -f "$CONFIG_DIR/services/configsvc.env"
    rm -rf "$files_dir"
    return
  fi

  # Reject --target on files-only.
  local target_exit=0 target_output
  target_output="$(RESTORE_NO_CONFIRM=true BACKUP_CONFIG_DIR="$CONFIG_DIR" \
    "$RESTORE_SCRIPT" --service configsvc --target whatever 2>&1)" || target_exit=$?
  if [[ "$target_exit" -eq 0 ]] || ! echo "$target_output" | grep -q "files-only"; then
    fail "files_only: --target should be rejected for files-only services (exit=$target_exit)"
    rm -f "$CONFIG_DIR/services/configsvc.env"
    rm -rf "$files_dir"
    return
  fi

  # Delete the files to simulate data loss, then restore.
  rm -rf "$files_dir"

  local exit_code=0
  RESTORE_NO_CONFIRM=true run_restore --service configsvc > /dev/null 2>&1 || exit_code=$?

  local marker_content
  marker_content="$(cat "$files_dir/config/app.yaml" 2>/dev/null || echo "")"

  rm -f "$CONFIG_DIR/services/configsvc.env"
  rm -rf "$files_dir"

  if [[ "$exit_code" -ne 0 ]]; then
    fail "files_only: restore exited $exit_code"
  elif [[ "$marker_content" == "files-only-marker" ]]; then
    pass "files_only: backup + restore round-trip without a database"
  else
    fail "files_only: marker not restored (got '$marker_content')"
  fi
}

test_restore_drill_files_only() {
  header "test_restore_drill_files_only"
  # See note in test_backup_paths re: /private/tmp on macOS.
  local files_dir drill_state
  if [[ "$(uname -s)" == "Darwin" ]]; then
    files_dir="$(mktemp -d /private/tmp/drill-files-XXXXXX)"
  else
    files_dir="$(mktemp -d)"
  fi
  drill_state="$(mktemp -d)"
  # The SQLite copy needs a staging directory the test can write; the default
  # is root's /var/lib/vps-backup/sqlite.
  local stage
  stage="$(mktemp -d)"
  echo "drill-marker" > "$files_dir/notes.txt"
  # This is a standalone database. There is no sibling called ledger.
  python3 -c 'import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); c.execute("create table t(x)"); c.execute("insert into t values (1)"); c.commit()' "$files_dir/ledger-journal"

  cat > "$CONFIG_DIR/services/drillfiles.env" <<EOF
SERVICE_NAME=drillfiles
RESTIC_REPOSITORY=${RESTIC_REPO_DIR}/drillfiles
RESTIC_PASSWORD=drill-files-password
BACKUP_PATHS=${files_dir}
SQLITE_REQUIRED=${files_dir}
SQLITE_SNAPSHOT=true
EOF
  SQLITE_STAGING_DIR="$stage" run_backup --service drillfiles > /dev/null 2>&1

  # A backup can finish after the drill measures the snapshot. Record the
  # real Restic arguments so a second lookup of "latest" fails this test.
  cat > "$drill_state/restic" <<'EOF'
#!/usr/bin/env bash
case "$1" in
  stats|restore) echo "$*" >> "$DRILL_STATE_DIR/selected" ;;
esac
exec "$DRILL_RESTIC" "$@"
EOF
  chmod +x "$drill_state/restic"
  local exit_code=0 snapshot
  snapshot="$(RESTIC_PASSWORD=drill-files-password "$REAL_RESTIC" -r "$RESTIC_REPO_DIR/drillfiles" snapshots --json --tag drillfiles-files \
    | python3 -c 'import json, sys; print(json.load(sys.stdin)[0]["id"])')"
  PATH="$drill_state:$PATH" DRILL_RESTIC="$REAL_RESTIC" BACKUP_CONFIG_DIR="$CONFIG_DIR" DRILL_STATE_DIR="$drill_state" \
    SQLITE_STAGING_DIR="$stage" "$DRILL_SCRIPT" --service drillfiles > /dev/null 2>&1 || exit_code=$?
  local report
  report="$(cat "$drill_state/latest.txt" 2>/dev/null || true)"
  local leftover
  leftover="$(find "$drill_state/scratch" -mindepth 1 -maxdepth 1 2>/dev/null | wc -l | tr -d ' ')"

  # A drill that would leave less than the spare: FAIL (no room), nothing restored.
  local tight_exit=0 tight_report
  BACKUP_CONFIG_DIR="$CONFIG_DIR" DRILL_STATE_DIR="$drill_state" DRILL_MIN_FREE_MB=999999999 \
    "$DRILL_SCRIPT" --service drillfiles > /dev/null 2>&1 || tight_exit=$?
  tight_report="$(cat "$drill_state/latest.txt" 2>/dev/null || true)"

  if [[ "$exit_code" -ne 0 ]]; then
    fail "drill_files_only: drill with room exited $exit_code"
  elif ! grep -Eq "^stats (.* )?$snapshot( |$)" "$drill_state/selected" ||
       ! grep -Eq "^restore (.* )?$snapshot( |$)" "$drill_state/selected" ||
       ! grep -Eq "^drillfiles [|] mode=files [|] snapshot=${snapshot:0:8} [|] rpo=[^ ]+ [|] rto=[^ ]+ [|] databases=1 tables=1 rows=1 [|] PASS$" <<< "$report"; then
    fail "drill_files_only: size, restore and report should use the measured snapshot"
  elif [[ "$leftover" -ne 0 ]]; then
    fail "drill_files_only: $leftover item(s) left in $drill_state/scratch"
  elif [[ "$(stat -c %a "$drill_state/scratch" 2>/dev/null || stat -f %Lp "$drill_state/scratch")" != "700" ]]; then
    fail "drill_files_only: scratch dir is not mode 700"
  elif [[ "$tight_exit" -eq 0 ]] || ! echo "$tight_report" | grep -q '^drillfiles | mode=files .* FAIL (no room: needs '; then
    fail "drill_files_only: a drill without room should FAIL (no room) (exit=$tight_exit)"
  else
    pass "drill_files_only: restores on disk, clears its scratch, refuses when the disk lacks room"
  fi

  rm -f "$CONFIG_DIR/services/drillfiles.env"
  rm -rf "$files_dir" "$drill_state" "$stage"
}

test_sqlite_consistent_copy() {
  header "test_sqlite_consistent_copy"
  local files_dir stage holder
  if [[ "$(uname -s)" == "Darwin" ]]; then
    files_dir="$(mktemp -d /private/tmp/sqlite-svc-XXXXXX)"
    stage="$(mktemp -d /private/tmp/sqlite-stage-XXXXXX)"
  else
    files_dir="$(mktemp -d)"
    stage="$(mktemp -d)"
  fi
  # A WAL database whose last writes are still in its -wal, held open by a
  # writer for the whole backup, as a running app holds it.
  python3 - "$files_dir/app.db" <<'PY'
import sqlite3, sys
c = sqlite3.connect(sys.argv[1])
c.execute("PRAGMA journal_mode=WAL")
c.execute("PRAGMA wal_autocheckpoint=0")
c.execute("CREATE TABLE t (n INTEGER)")
c.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(500)])
c.commit()
PY
  python3 -c 'import sqlite3,sys,time; c=sqlite3.connect(sys.argv[1]); c.execute("PRAGMA wal_autocheckpoint=0"); c.execute("INSERT INTO t VALUES (999)"); c.commit(); time.sleep(60)' "$files_dir/app.db" &
  holder=$!
  sleep 1
  echo "not a database" > "$files_dir/notes.txt"

  cat > "$CONFIG_DIR/services/sqlitesvc.env" <<EOF
SERVICE_NAME=sqlitesvc
RESTIC_REPOSITORY=${RESTIC_REPO_DIR}/sqlitesvc
RESTIC_PASSWORD=sqlite-password
BACKUP_PATHS=${files_dir}
SQLITE_STAGING_DIR=${stage}
EOF
  local out exit_code=0
  out="$(SQLITE_STAGING_DIR="$stage" run_backup --service sqlitesvc 2>&1)" || exit_code=$?
  kill "$holder" 2>/dev/null || true
  wait "$holder" 2>/dev/null || true

  local listing
  listing="$(RESTIC_PASSWORD=sqlite-password restic -r "${RESTIC_REPO_DIR}/sqlitesvc" ls latest 2>/dev/null)"
  if [[ "$exit_code" -ne 0 ]]; then
    fail "sqlite: backup exited $exit_code: $(tail -3 <<< "$out")"
  elif ! grep -qxF "${stage}/sqlitesvc${files_dir}/app.db" <<< "$listing"; then
    fail "sqlite: the staged copy is not in the snapshot"
  elif grep -qxF "${files_dir}/app.db" <<< "$listing"; then
    fail "sqlite: the live database is in the snapshot"
  elif ! grep -qxF "${files_dir}/notes.txt" <<< "$listing"; then
    fail "sqlite: an ordinary file was left out"
  elif [[ -d "$stage/sqlitesvc" ]]; then
    fail "sqlite: the staging copy was not removed after the backup"
  else
    rm -rf "$files_dir"
    exit_code=0
    local rout
    rout="$(SQLITE_STAGING_DIR="$stage" RESTORE_NO_CONFIRM=true run_restore --service sqlitesvc 2>&1)" || exit_code=$?
    local rows
    rows="$(python3 -c 'import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); print(c.execute("PRAGMA integrity_check").fetchone()[0], c.execute("select count(*) from t").fetchone()[0])' "$files_dir/app.db" 2>&1 || true)"
    if [[ "$exit_code" -ne 0 ]]; then
      fail "sqlite: restore exited $exit_code: $(tail -4 <<< "$rout")"
    elif [[ "$rows" != "ok 501" ]]; then
      fail "sqlite: the restored database is not whole (got '$rows', want 'ok 501')"
    elif [[ -e "$files_dir/app.db-wal" ]]; then
      fail "sqlite: a stale -wal was left beside the restored database"
    else
      pass "sqlite: a consistent copy is backed up and restored whole, writes still in the -wal included"
    fi
  fi
  rm -f "$CONFIG_DIR/services/sqlitesvc.env"
  rm -rf "$files_dir" "$stage"
}

test_files_only_optional_skips_when_paths_missing() {
  header "test_files_only_optional_skips_when_paths_missing"

  cat > "$CONFIG_DIR/services/missing-files.env" <<EOF
SERVICE_NAME=missing-files
RESTIC_REPOSITORY=${RESTIC_REPO_DIR}/missing-files
RESTIC_PASSWORD=missing-files-password
BACKUP_PATHS=/nonexistent/path/that/does/not/exist
OPTIONAL=true
EOF

  local exit_code=0 output
  output="$(run_backup --service missing-files 2>&1)" || exit_code=$?

  rm -f "$CONFIG_DIR/services/missing-files.env"

  if [[ "$exit_code" -ne 0 ]]; then
    fail "files_only_optional: backup exited $exit_code (expected 0 with OPTIONAL=true)"
  elif echo "$output" | grep -q "No BACKUP_PATHS exist on disk — skipping (OPTIONAL=true)"; then
    pass "files_only_optional: missing paths skipped gracefully"
  else
    fail "files_only_optional: did not log expected skip message"
  fi
}

test_multi_service_restore() {
  header "test_multi_service_restore"

  # Create a second database in the same container with distinct data.
  _psql --dbname postgres --command "DROP DATABASE IF EXISTS testapp2;" > /dev/null
  _psql --dbname postgres --command "CREATE DATABASE testapp2;" > /dev/null
  _psql --dbname testapp2 --command \
    "CREATE TABLE items (name TEXT); INSERT INTO items VALUES ('alpha'), ('beta');" > /dev/null

  cat > "$CONFIG_DIR/services/testapp2.env" <<EOF
SERVICE_NAME=testapp2
CONTAINER_NAME=${PG_CONTAINER}
RESTIC_REPOSITORY=${RESTIC_REPO_DIR}/testapp2
RESTIC_PASSWORD=test-repo-password-2
DB_NAME=testapp2
DB_USER=${PG_USER}
DB_PASSWORD=${PG_PASSWORD}
STDIN_FILENAME=testapp2-db.sql
OPTIONAL=false
EOF

  # Back up both services.
  run_backup > /dev/null 2>&1

  # Drop both live databases to simulate data loss.
  _psql --dbname postgres --command "DROP DATABASE IF EXISTS testapp;" > /dev/null
  _psql --dbname postgres --command "DROP DATABASE IF EXISTS testapp2;" > /dev/null

  # Restore both with a single restore.sh invocation.
  local exit_code=0
  RESTORE_NO_CONFIRM=true run_restore \
    --service testapp \
    --service testapp2 > /dev/null 2>&1 || exit_code=$?

  local count1 count2
  count1="$(_psql --dbname testapp  --tuples-only --command "SELECT COUNT(*) FROM users" | tr -d ' ')" || count1=0
  count2="$(_psql --dbname testapp2 --tuples-only --command "SELECT COUNT(*) FROM items" | tr -d ' ')" || count2=0

  rm -f "$CONFIG_DIR/services/testapp2.env"
  _psql --dbname postgres --command "DROP DATABASE IF EXISTS testapp2;" > /dev/null

  if [[ "$exit_code" -ne 0 ]]; then
    fail "multi_service_restore: exited $exit_code"
  elif [[ "$count1" -eq 3 && "$count2" -eq 2 ]]; then
    pass "multi_service_restore: testapp ($count1 users) and testapp2 ($count2 items) both restored"
  else
    fail "multi_service_restore: unexpected counts (testapp: $count1, testapp2: $count2)"
  fi
}

test_stopped_family_ages_out() {
  header "test_stopped_family_ages_out"
  # restic's keep-* rules count only periods that have snapshots, so a family
  # that stops (DB_NAME emptied, a service retired) would be kept forever.
  # backup.sh forgets a stopped family's snapshots once they are older than
  # KEEP_MONTHLY calendar months, and leaves a live family to keep-*.
  local files_dir repo="${RESTIC_REPO_DIR}/retiredsvc" pw="retired-password"
  if [[ "$(uname -s)" == "Darwin" ]]; then
    files_dir="$(mktemp -d /private/tmp/retired-XXXXXX)"
  else
    files_dir="$(mktemp -d)"
  fi
  echo "retired-marker" > "$files_dir/data.txt"

  ago() { python3 -c 'import sys,datetime as d; print((d.datetime.now(d.timezone.utc)-d.timedelta(days=int(sys.argv[1]))).strftime("%Y-%m-%d %H:%M:%S"))' "$1"; }
  snap() { RESTIC_PASSWORD="$pw" restic -r "$repo" backup --quiet --time "$(ago "$1")" --tag "$2" "$files_dir" > /dev/null; }
  ids_for() {
    RESTIC_PASSWORD="$pw" restic -r "$repo" snapshots --json --tag "$1" 2>/dev/null \
      | python3 -c 'import json,sys; print(" ".join(sorted(s["short_id"] for s in json.load(sys.stdin))))'
  }

  RESTIC_PASSWORD="$pw" restic -r "$repo" init > /dev/null 2>&1
  # A stopped database family: two snapshots beyond six months, one within.
  snap 400 retiredsvc; snap 250 retiredsvc; snap 60 retiredsvc
  # The live files family: an old snapshot that keep-monthly still keeps.
  snap 400 retiredsvc-files

  local keep_recent old_live
  keep_recent="$(RESTIC_PASSWORD="$pw" restic -r "$repo" snapshots --json --tag retiredsvc 2>/dev/null \
    | python3 -c 'import json,sys; d=sorted(json.load(sys.stdin), key=lambda s: s["time"]); print(d[-1]["short_id"])')"
  old_live="$(ids_for retiredsvc-files)"

  cat > "$CONFIG_DIR/services/retiredsvc.env" <<EOF
SERVICE_NAME=retiredsvc
RESTIC_REPOSITORY=${repo}
RESTIC_PASSWORD=${pw}
BACKUP_PATHS=${files_dir}
EOF

  local output exit_code=0
  output="$(KEEP_MONTHLY=6 run_backup --service retiredsvc 2>&1)" || exit_code=$?

  local stopped_left files_left
  stopped_left="$(ids_for retiredsvc)"
  files_left="$(ids_for retiredsvc-files)"

  rm -f "$CONFIG_DIR/services/retiredsvc.env"
  rm -rf "$files_dir"

  if [[ "$exit_code" -ne 0 ]]; then
    fail "stopped_family: backup exited $exit_code"
    printf '%s\n' "$output" | tail -20 >&2
  elif [[ "$stopped_left" != "$keep_recent" ]]; then
    fail "stopped_family: expected only the 60-day snapshot ($keep_recent) to remain, got '$stopped_left'"
  elif ! grep -q "Tag retiredsvc has stopped" <<< "$output"; then
    fail "stopped_family: the log does not say the tag has stopped"
  elif [[ " $files_left " != *" $old_live "* ]]; then
    fail "stopped_family: the live files family lost its old snapshot ($old_live; left '$files_left')"
  else
    pass "stopped_family: stopped snapshots older than six months forgotten; live family left to keep-*"
  fi
}

test_stopped_family_newest_goes() {
  header "test_stopped_family_newest_goes"
  # A service whose database family stopped long ago: every snapshot in it,
  # the newest included, is forgotten.
  local files_dir repo="${RESTIC_REPO_DIR}/gonesvc" pw="gone-password"
  if [[ "$(uname -s)" == "Darwin" ]]; then
    files_dir="$(mktemp -d /private/tmp/gone-XXXXXX)"
  else
    files_dir="$(mktemp -d)"
  fi
  echo "gone-marker" > "$files_dir/data.txt"
  local when
  RESTIC_PASSWORD="$pw" restic -r "$repo" init > /dev/null 2>&1
  for when in 300 250; do
    RESTIC_PASSWORD="$pw" restic -r "$repo" backup --quiet --tag gonesvc \
      --time "$(python3 -c 'import sys,datetime as d; print((d.datetime.now(d.timezone.utc)-d.timedelta(days=int(sys.argv[1]))).strftime("%Y-%m-%d %H:%M:%S"))' "$when")" \
      "$files_dir" > /dev/null
  done

  cat > "$CONFIG_DIR/services/gonesvc.env" <<EOF
SERVICE_NAME=gonesvc
RESTIC_REPOSITORY=${repo}
RESTIC_PASSWORD=${pw}
BACKUP_PATHS=${files_dir}
EOF

  local exit_code=0 left
  KEEP_MONTHLY=6 run_backup --service gonesvc > /dev/null 2>&1 || exit_code=$?
  left="$(RESTIC_PASSWORD="$pw" restic -r "$repo" snapshots --json --tag gonesvc 2>/dev/null \
    | python3 -c 'import json,sys; print(len(json.load(sys.stdin)))')"

  rm -f "$CONFIG_DIR/services/gonesvc.env"
  rm -rf "$files_dir"

  if [[ "$exit_code" -ne 0 ]]; then
    fail "stopped_family_newest: backup exited $exit_code"
  elif [[ "$left" -ne 0 ]]; then
    fail "stopped_family_newest: expected the whole stopped family gone, $left left"
  else
    pass "stopped_family_newest: a family stopped beyond six months is forgotten, newest included"
  fi
}

test_stopped_family_retired_optional() {
  header "test_stopped_family_retired_optional"
  # A retired service kept as OPTIONAL=true with its paths gone: the hourly
  # run skips it, but the weekly verify still ages out its stopped families.
  local repo="${RESTIC_REPO_DIR}/retiredopt" pw="retiredopt-password" src
  if [[ "$(uname -s)" == "Darwin" ]]; then
    src="$(mktemp -d /private/tmp/retiredopt-XXXXXX)"
  else
    src="$(mktemp -d)"
  fi
  echo "retired" > "$src/data.txt"
  RESTIC_PASSWORD="$pw" restic -r "$repo" init > /dev/null 2>&1
  local when
  for when in 300 30; do
    RESTIC_PASSWORD="$pw" restic -r "$repo" backup --quiet --tag retiredopt \
      --time "$(python3 -c 'import sys,datetime as d; print((d.datetime.now(d.timezone.utc)-d.timedelta(days=int(sys.argv[1]))).strftime("%Y-%m-%d %H:%M:%S"))' "$when")" \
      "$src" > /dev/null
  done
  rm -rf "$src"

  cat > "$CONFIG_DIR/services/retiredopt.env" <<EOF
SERVICE_NAME=retiredopt
RESTIC_REPOSITORY=${repo}
RESTIC_PASSWORD=${pw}
BACKUP_PATHS=/nonexistent/retiredopt
OPTIONAL=true
EOF

  local count_cmd='import json,sys; print(len(json.load(sys.stdin)))'
  local hourly_exit=0 verify_exit=0 after_hourly left
  KEEP_MONTHLY=6 run_backup --service retiredopt > /dev/null 2>&1 || hourly_exit=$?
  after_hourly="$(RESTIC_PASSWORD="$pw" restic -r "$repo" snapshots --json --tag retiredopt 2>/dev/null | python3 -c "$count_cmd")"
  KEEP_MONTHLY=6 run_backup --verify-only --service retiredopt > /dev/null 2>&1 || verify_exit=$?
  left="$(RESTIC_PASSWORD="$pw" restic -r "$repo" snapshots --json --tag retiredopt 2>/dev/null | python3 -c "$count_cmd")"

  rm -f "$CONFIG_DIR/services/retiredopt.env"

  if [[ "$hourly_exit" -ne 0 ]]; then
    fail "retired_optional: the hourly run failed ($hourly_exit) instead of skipping"
  elif [[ "$after_hourly" -ne 2 ]]; then
    fail "retired_optional: the hourly run changed the snapshots ($after_hourly left)"
  elif [[ "$verify_exit" -ne 0 ]]; then
    fail "retired_optional: the weekly verify failed ($verify_exit)"
  elif [[ "$left" -ne 1 ]]; then
    fail "retired_optional: expected only the 30-day snapshot to remain, $left left"
  else
    pass "retired_optional: the weekly verify ages out a retired OPTIONAL service"
  fi
}

test_other_family_ages_out() {
  header "test_other_family_ages_out"
  # A family no configured service names (here a service renamed from
  # "oldname" to "newname" in the same repository) gets the same keep-* rules
  # and stopped-family expiry, so it ages out with no hand deletion. A live
  # family of another name is left to the keep-* rules.
  local files_dir repo="${RESTIC_REPO_DIR}/renamedsvc" pw="renamed-password"
  if [[ "$(uname -s)" == "Darwin" ]]; then
    files_dir="$(mktemp -d /private/tmp/renamed-XXXXXX)"
  else
    files_dir="$(mktemp -d)"
  fi
  echo "renamed-marker" > "$files_dir/data.txt"

  ago() { python3 -c 'import sys,datetime as d; print((d.datetime.now(d.timezone.utc)-d.timedelta(days=int(sys.argv[1]))).strftime("%Y-%m-%d %H:%M:%S"))' "$1"; }
  stamp() { python3 -c 'import sys,datetime as d; print((d.datetime.now(d.timezone.utc)-d.timedelta(days=int(sys.argv[1]))).strftime("%Y-%m-%dT%H:%M:%SZ"))' "$1"; }
  snap() { RESTIC_PASSWORD="$pw" restic -r "$repo" backup --quiet --time "$(ago "$1")" --tag "$2" --tag "$(stamp "$1")" "$files_dir" > /dev/null; }
  count() {
    RESTIC_PASSWORD="$pw" restic -r "$repo" snapshots --json --tag "$1" 2>/dev/null \
      | python3 -c 'import json,sys; print(len(json.load(sys.stdin)))'
  }

  RESTIC_PASSWORD="$pw" restic -r "$repo" init > /dev/null 2>&1
  # The old name's database family: two snapshots beyond six months, one within.
  snap 400 oldname; snap 250 oldname; snap 60 oldname
  # The old name's files family, stopped long ago: every snapshot goes.
  snap 300 oldname-files; snap 280 oldname-files
  # A live family of another name: twelve daily snapshots, so keep-daily 7
  # leaves seven of them plus what keep-weekly and keep-monthly keep.
  local d
  for d in 1 2 3 4 5 6 7 8 9 10 11 12; do snap "$d" othersvc-files; done

  cat > "$CONFIG_DIR/services/newname.env" <<EOF
SERVICE_NAME=newname
RESTIC_REPOSITORY=${repo}
RESTIC_PASSWORD=${pw}
BACKUP_PATHS=${files_dir}
EOF

  local output exit_code=0
  output="$(KEEP_MONTHLY=6 run_backup --service newname 2>&1)" || exit_code=$?

  local old_db old_files other new_files
  old_db="$(count oldname)"; old_files="$(count oldname-files)"
  other="$(count othersvc-files)"; new_files="$(count newname-files)"

  rm -f "$CONFIG_DIR/services/newname.env"
  rm -rf "$files_dir"

  if [[ "$exit_code" -ne 0 ]]; then
    fail "other_family: backup exited $exit_code"
    printf '%s\n' "$output" | tail -20 >&2
  elif [[ "$old_db" -ne 1 ]]; then
    fail "other_family: expected only the 60-day oldname snapshot to remain, $old_db left"
  elif [[ "$old_files" -ne 0 ]]; then
    fail "other_family: expected the stopped oldname-files family gone, $old_files left"
  elif [[ "$other" -lt 7 || "$other" -ge 12 ]]; then
    fail "other_family: the live othersvc-files family should be trimmed by keep-* only (7 to 11 left), $other left"
  elif [[ "$new_files" -ne 1 ]]; then
    fail "other_family: the configured service's own snapshot is missing ($new_files)"
  elif ! grep -q "Tag oldname belongs to no configured service" <<< "$output"; then
    fail "other_family: the log does not name the other family"
  else
    pass "other_family: a renamed service's families age out under the same retention; a live family keeps keep-*"
  fi
}

# ---------------------------------------------------------------------------
# Restores stay inside their target (CRM-010). The monthly drill restores as
# root, so a restore that follows a symlink out of its target, or makes a file
# setuid that the snapshot did not record, would act as root on the server.
# ---------------------------------------------------------------------------

# A temporary directory whose path has no symlink in it (macOS's /var is one).
real_tmpdir() {
  if [[ "$(uname -s)" == "Darwin" ]]; then
    mktemp -d "/private/tmp/$1-XXXXXX"
  else
    mktemp -d
  fi
}

# Prints one line for the given directory and for everything under it: path,
# type, mode, link count, size, the link target and the content's hash. Two
# prints differ when anything in the tree was added, removed, rewritten,
# re-linked or chmod-ed.
tree_print() {
  python3 - "$1" <<'PY'
import hashlib, os, stat, sys
root = sys.argv[1]
def line(p):
    st = os.lstat(p)
    kind = stat.S_IFMT(st.st_mode)
    extra = ""
    if stat.S_ISLNK(st.st_mode):
        extra = os.readlink(p)
    elif stat.S_ISREG(st.st_mode):
        extra = hashlib.sha256(open(p, "rb").read()).hexdigest()
    rel = os.path.relpath(p, root)
    print(f"{rel}|{kind:o}|{stat.S_IMODE(st.st_mode):o}|{st.st_nlink}|{st.st_size}|{st.st_mtime_ns}|{extra}")
line(root)
for d, dirs, files in os.walk(root):
    for n in sorted(dirs + files):
        line(os.path.join(d, n))
PY
}

# The pinned restic, and the floor the role enforces, are at least 0.20.0.
# host-tools.py refuses a pin that lacks an architecture or a checksum.
test_restic_version_floor() {
  header "test_restic_version_floor"
  local out
  if out="$(python3 - "$REPO_ROOT" <<'PY'
import re, runpy, sys
root = sys.argv[1]
def ver(s):
    return tuple(int(x) for x in s.split("."))
tools = runpy.run_path(root + "/scripts/host-tools.py")
pin = tools["parse"](open(root + "/pins/host-tools.yml").read())["restic"]["amd64"][0][1:]
floor = re.search(r'^backup_restic_minimum_version: "([0-9.]+)"$',
                  open(root + "/ansible/roles/backup/defaults/main.yml").read(), re.M)
if not floor:
    sys.exit("backup_restic_minimum_version is missing")
if ver(floor.group(1)) < (0, 20, 0):
    sys.exit(f"the floor {floor.group(1)} is below 0.20.0 (restic #22180)")
if ver(pin) < ver(floor.group(1)):
    sys.exit(f"the pin {pin} is below the floor {floor.group(1)}")
print(pin)
PY
)"; then
    pass "version_floor: restic $out is pinned, at or above the 0.20.0 floor, with both checksums"
  else
    fail "version_floor: $out"
  fi
}

# The drill, given a snapshot shaped like restic #22180 (a symlink "a" to a
# folder beside the target, then a directory "a" whose entries would be
# written through it), restores nothing outside its scratch target and
# reports the service as failed. The repository was built by
# fixtures/crafted-22180/craft22180.go; a restic before 0.20.0 overwrites the
# canary's victim2 and turns victim into a symlink.
test_restore_drill_refuses_crafted_snapshot() {
  header "test_restore_drill_refuses_crafted_snapshot"
  local work state scratch before after exit_code=0 report rver
  work="$(real_tmpdir crafted)"
  state="$work/state"
  scratch="$state/scratch"
  cp -R "$SCRIPT_DIR/fixtures/crafted-22180/repo" "$work/repo"
  # The canary sits where the snapshot's symlink points: ../canary, seen from
  # the drill's scratch target $scratch/restore-drill.XXXXXX.
  mkdir -p "$scratch/canary"
  echo precious > "$scratch/canary/victim"
  echo precious > "$scratch/canary/victim2"
  chmod 700 "$scratch" "$scratch/canary"
  before="$(tree_print "$scratch/canary")"

  cat > "$CONFIG_DIR/services/crafted.env" <<EOF
SERVICE_NAME=crafted
RESTIC_REPOSITORY=${work}/repo
RESTIC_PASSWORD=crm-010-crafted-fixture
BACKUP_PATHS=/crafted
EOF
  BACKUP_CONFIG_DIR="$CONFIG_DIR" DRILL_STATE_DIR="$state" \
    "$DRILL_SCRIPT" --service crafted --max-rpo-seconds 0 > "$work/drill.log" 2>&1 || exit_code=$?
  after="$(tree_print "$scratch/canary")"
  report="$(cat "$state/latest.txt" 2>/dev/null || true)"
  local others
  others="$(cd "$scratch" && find . -mindepth 1 -maxdepth 1 ! -name canary | tr '\n' ' ')"
  rver="$(restic version 2>/dev/null | awk '{print $2}')"

  if [[ "$before" != "$after" ]]; then
    fail "crafted_snapshot: the restore changed files outside its target (restic $rver; restic 0.20.0 or later is needed): $(diff <(echo "$before") <(echo "$after") | head -5 | tr '\n' ' ')"
  elif [[ -n "$others" ]]; then
    fail "crafted_snapshot: the drill left $others beside the canary"
  elif [[ "$exit_code" -eq 0 ]]; then
    fail "crafted_snapshot: the drill passed a snapshot restic should refuse (restic $rver)"
  elif ! grep -Eq '^crafted \| mode=files \| snapshot=\S+ \| rpo=\S+ \| rto=n/a \| FAIL \(restore error\)$' <<< "$report"; then
    fail "crafted_snapshot: no 'FAIL (restore error)' row for the crafted service: $(grep '^crafted' <<< "$report")"
  else
    pass "crafted_snapshot: nothing outside the scratch target changed, and the drill reported the restore error"
  fi
  rm -f "$CONFIG_DIR/services/crafted.env"
  chmod -R u+w "$work" 2>/dev/null || true
  rm -rf "$work"
}

# A snapshot restic made itself, of a tree holding symlinks that point at the
# canary (relative and absolute) and one setuid file: the drill restores it
# without touching the canary, and the restore the drill runs leaves the
# links as links and sets the setuid bit only where the snapshot recorded it.
test_restore_stays_inside_target() {
  header "test_restore_stays_inside_target"
  local work src repo state scratch canary before after exit_code=0 target
  work="$(real_tmpdir inside)"
  src="$work/src"
  repo="$work/repo"
  state="$work/state"
  scratch="$state/scratch"
  canary="$scratch/canary"
  mkdir -p "$src/data/sub" "$canary"
  echo precious > "$canary/victim"
  echo plain > "$src/data/plain.txt"
  echo nested > "$src/data/sub/nested.txt"
  echo tool > "$src/data/suid-recorded"
  chmod 4755 "$src/data/suid-recorded"
  echo tool > "$src/data/not-suid"
  chmod 0755 "$src/data/not-suid"
  ln -s ../../canary/victim "$src/data/sub/rel-out"
  ln -s "$canary/victim" "$src/data/abs-out"
  ln -s "$canary" "$src/data/dir-out"
  chmod 700 "$scratch" "$canary"

  export RESTIC_PASSWORD=inside-target-password
  restic -r "$repo" init > /dev/null 2>&1
  (cd "$src" && restic -r "$repo" backup data --tag inside-files > /dev/null 2>&1)
  cat > "$CONFIG_DIR/services/inside.env" <<EOF
SERVICE_NAME=inside
RESTIC_REPOSITORY=${repo}
RESTIC_PASSWORD=${RESTIC_PASSWORD}
BACKUP_PATHS=${src}/data
EOF
  before="$(tree_print "$canary")"
  BACKUP_CONFIG_DIR="$CONFIG_DIR" DRILL_STATE_DIR="$state" \
    "$DRILL_SCRIPT" --service inside --max-rpo-seconds 0 > "$work/drill.log" 2>&1 || exit_code=$?
  after="$(tree_print "$canary")"

  # The drill's own restore, kept for inspection: the drill deletes its copy.
  target="$scratch/kept"
  restic -r "$repo" restore latest --tag inside-files --target "$target" > /dev/null 2>&1 || true
  local recorded restored links
  recorded="$(restic -r "$repo" ls --json latest --tag inside-files 2>/dev/null | python3 -c '
import json, sys
SETUID = 1 << 23  # Go os.ModeSetuid, as restic records a mode
for line in sys.stdin:
    n = json.loads(line)
    if n.get("struct_type") == "node" and n.get("mode", 0) & SETUID:
        print(n["path"].lstrip("/"))
' | sort)"
  restored="$(cd "$target" && find . -perm -4000 | sed 's#^\./##' | sort)"
  links="$(cd "$target" && find . -type l | sort | tr '\n' ' ')"
  unset RESTIC_PASSWORD

  if [[ "$exit_code" -ne 0 ]]; then
    fail "inside_target: the drill failed: $(tail -3 "$work/drill.log" | tr '\n' ' ')"
  elif [[ "$before" != "$after" ]]; then
    fail "inside_target: the canary beside the target changed during the drill"
  elif [[ "$(tree_print "$canary")" != "$before" ]]; then
    fail "inside_target: the canary changed during the restore"
  elif [[ "$recorded" != "data/suid-recorded" ]]; then
    fail "inside_target: the snapshot should record one setuid file, got '$recorded'"
  elif [[ "$restored" != "$recorded" ]]; then
    fail "inside_target: setuid files restored ('$restored') differ from those recorded ('$recorded')"
  elif [[ "$links" != "./data/abs-out ./data/dir-out ./data/sub/rel-out " ]]; then
    fail "inside_target: the symlinks were not restored as symlinks (got '$links')"
  else
    pass "inside_target: the drill left the canary alone; links stay links and only the recorded file is setuid"
  fi
  rm -f "$CONFIG_DIR/services/inside.env"
  chmod -R u+w "$work" 2>/dev/null || true
  rm -rf "$work"
}

# restic 0.19 and later exit 3 when a path on the command line does not exist
# (restic #4467). An OPTIONAL service with one path missing still backs up the
# others and succeeds, as it did under 0.17.
test_optional_service_backs_up_present_paths() {
  header "test_optional_service_backs_up_present_paths"
  local files_dir exit_code=0 out listing
  files_dir="$(real_tmpdir optpaths)"
  echo kept > "$files_dir/kept.txt"
  cat > "$CONFIG_DIR/services/optpaths.env" <<EOF
SERVICE_NAME=optpaths
RESTIC_REPOSITORY=${RESTIC_REPO_DIR}/optpaths
RESTIC_PASSWORD=optpaths-password
BACKUP_PATHS=${files_dir}:/nonexistent/optpaths-missing
OPTIONAL=true
EOF
  out="$(run_backup --service optpaths 2>&1)" || exit_code=$?
  listing="$(RESTIC_PASSWORD=optpaths-password restic -r "${RESTIC_REPO_DIR}/optpaths" ls latest 2>/dev/null || true)"
  if [[ "$exit_code" -ne 0 ]]; then
    fail "optional_paths: backup exited $exit_code: $(tail -3 <<< "$out" | tr '\n' ' ')"
  elif ! grep -qxF "$files_dir/kept.txt" <<< "$listing"; then
    fail "optional_paths: the present path is not in the snapshot"
  elif ! grep -q "left out (OPTIONAL=true): /nonexistent/optpaths-missing" <<< "$out"; then
    fail "optional_paths: the missing path was not reported"
  else
    pass "optional_paths: an OPTIONAL service backs up the paths present and names the missing one"
  fi
  rm -f "$CONFIG_DIR/services/optpaths.env"
  rm -rf "$files_dir"
}

# restic 0.19 and later never apply an exclude to a path named on the command
# line (restic #5767). A SQLite database named in BACKUP_PATHS itself is still
# backed up as its consistent staged copy, and the live file stays out.
test_sqlite_named_database_path() {
  header "test_sqlite_named_database_path"
  local files_dir stage exit_code=0 out listing
  files_dir="$(real_tmpdir sqlnamed)"
  stage="$(real_tmpdir sqlnamed-stage)"
  python3 -c 'import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); c.execute("create table t(x)"); c.execute("insert into t values (1)"); c.commit()' "$files_dir/app.db"
  echo note > "$files_dir/notes.txt"
  cat > "$CONFIG_DIR/services/sqlnamed.env" <<EOF
SERVICE_NAME=sqlnamed
RESTIC_REPOSITORY=${RESTIC_REPO_DIR}/sqlnamed
RESTIC_PASSWORD=sqlnamed-password
BACKUP_PATHS=${files_dir}/app.db:${files_dir}/notes.txt
SQLITE_STAGING_DIR=${stage}
EOF
  out="$(SQLITE_STAGING_DIR="$stage" run_backup --service sqlnamed 2>&1)" || exit_code=$?
  listing="$(RESTIC_PASSWORD=sqlnamed-password restic -r "${RESTIC_REPO_DIR}/sqlnamed" ls latest 2>/dev/null || true)"
  if [[ "$exit_code" -ne 0 ]]; then
    fail "sqlite_named: backup exited $exit_code: $(tail -3 <<< "$out" | tr '\n' ' ')"
  elif grep -qxF "$files_dir/app.db" <<< "$listing"; then
    fail "sqlite_named: the live database named in BACKUP_PATHS is in the snapshot"
  elif ! grep -qxF "${stage}/sqlnamed${files_dir}/app.db" <<< "$listing"; then
    fail "sqlite_named: the staged copy is not in the snapshot"
  elif ! grep -qxF "$files_dir/notes.txt" <<< "$listing"; then
    fail "sqlite_named: the other named file is not in the snapshot"
  else
    pass "sqlite_named: a database named in BACKUP_PATHS is backed up as its staged copy only"
  fi
  rm -f "$CONFIG_DIR/services/sqlnamed.env"
  rm -rf "$files_dir" "$stage"
}

# A SQLite database whose name restic would read as a pattern (G1 *, G2
# [rp]*), which holds a line break (G3b x<newline>*, G3c x<newline>photo.jpg),
# or which is not valid UTF-8 (G4 x<0xff>*) must leave every other file in
# the snapshot, and the run must succeed. A database backed up as it stands
# is reported to the notifier as well as the log.
test_sqlite_crafted_names() {
  header "test_sqlite_crafted_names"
  local label name files_dir stage exit_code out listing ok f notifier sent
  notifier="$(real_tmpdir crafted-notify)/notify"
  sent="${notifier%/notify}/sent"
  cat > "$notifier" <<EOF
#!/usr/bin/env bash
printf '%s\n' "\$1" >> $(printf '%q' "$sent")
EOF
  chmod +x "$notifier"
  for label in G1 G2 G3b G3c G4; do
    case "$label" in
      G1) name='*' ;;
      G2) name='[rp]*' ;;
      G3b) name=$'x\n*' ;;
      G3c) name=$'x\nphoto.jpg' ;;
      G4) name=$'x\xff*' ;;
    esac
    rm -f "$sent"
    files_dir="$(real_tmpdir "crafted$label")"
    stage="$(real_tmpdir "crafted$label-stage")"
    mkdir -p "$files_dir/uploads/sub"
    printf 'pdf\n' > "$files_dir/uploads/report.pdf"
    printf 'jpg\n' > "$files_dir/uploads/sub/photo.jpg"
    printf 'top\n' > "$files_dir/top.txt"
    if ! python3 -c 'import os,sqlite3,sys; c=sqlite3.connect(os.fsencode(sys.argv[1])); c.execute("create table t(x)"); c.execute("insert into t values (1)"); c.commit()' "$files_dir/uploads/$name" 2>/dev/null; then
      # macOS's APFS refuses a name that is not valid UTF-8; Linux runs it.
      echo "[SKIP] crafted_names $label: this filesystem refuses the name"
      rm -rf "$files_dir" "$stage"
      continue
    fi
    cat > "$CONFIG_DIR/services/crafted.env" <<EOF
SERVICE_NAME=crafted
RESTIC_REPOSITORY=${RESTIC_REPO_DIR}/crafted$label
RESTIC_PASSWORD=crafted-password
BACKUP_PATHS=${files_dir}
EOF
    exit_code=0
    out="$(SQLITE_STAGING_DIR="$stage" BACKUP_NOTIFY="$notifier" BACKUP_ALERT_STATE_DIR="${notifier%/notify}/alerts" \
      run_backup --service crafted 2>&1)" || exit_code=$?
    listing="$(RESTIC_PASSWORD=crafted-password restic -r "${RESTIC_REPO_DIR}/crafted$label" ls latest 2>/dev/null || true)"
    ok=true
    for f in uploads/report.pdf uploads/sub/photo.jpg top.txt; do
      grep -qxF "$files_dir/$f" <<< "$listing" || ok=false
    done
    if [[ "$exit_code" -ne 0 ]]; then
      fail "crafted_names $label: backup exited $exit_code:"$'\n'"$out"
    elif ! "$ok"; then
      fail "crafted_names $label: a plain file is missing from the snapshot"
    elif [[ "$label" == G1 || "$label" == G2 || "$label" == G4 ]] && { grep -qxF "$files_dir/uploads/$name" <<< "$listing" \
         || ! grep -qxF "${stage}/crafted${files_dir}/uploads/$name" <<< "$listing"; }; then
      fail "crafted_names $label: the database is not taken as its consistent copy alone"
    elif [[ "$label" == G3* ]] && { ! grep -q 'control character in its name' <<< "$out" \
         || ! grep -qxF "$files_dir/uploads/x" <<< "$listing" \
         || ! grep -qF 'backed up as it stands' "$sent" 2>/dev/null; }; then
      fail "crafted_names $label: the database is not backed up as it stands, with a warning and an alert"
    elif [[ "$label" != G3* ]] && [[ -s "$sent" ]]; then
      fail "crafted_names $label: an alert was sent for a database that was copied"
    else
      pass "crafted_names $label: every other file is in the snapshot"
    fi
    rm -f "$CONFIG_DIR/services/crafted.env"
    rm -rf "$files_dir" "$stage"
  done
  rm -rf "${notifier%/notify}"
}

# Each database under BACKUP_PATHS is left out of the upload by four exclusions,
# whatever its name. When an argument does not reach restic, there is no upload.
test_every_exclusion_reaches_restic() {
  header "test_every_exclusion_reaches_restic"
  local files_dir tmp out exit_code=0 got want=0 name
  files_dir="$(real_tmpdir exclusions)"; tmp="$(real_tmpdir exclusions-tmp)"
  mkdir "$tmp/bin"
  for name in 'plain.db' 'a b.db' '*' $'x\xff*' $'y\xc3'; do
    python3 -c 'import os,sqlite3,sys; c=sqlite3.connect(os.fsencode(sys.argv[1])); c.execute("create table t(x)"); c.commit()' \
      "$files_dir/$name" 2>/dev/null || continue  # macOS refuses a name that is not valid UTF-8
    want=$((want + 4))
  done
  # shellcheck disable=SC2016  # for the script that it writes
  printf '#!/usr/bin/env bash\n[[ "$1" != backup ]] || printf "%%s\\0" "$@" > %q\nexec %q "$@"\n' "$tmp/args" "$(command -v restic)" > "$tmp/bin/restic"
  # Used by with-limit alone: its last argument is lost.
  # shellcheck disable=SC2016  # for the script that it writes
  printf 'case "$0" in */with-limit) printf() { local f="$1"; shift; builtin printf "$f" "${@:1:$#-1}"; } ;; esac\n' > "$tmp/lose"
  chmod +x "$tmp/bin/restic"
  cat > "$CONFIG_DIR/services/exclusions.env" <<EOF
SERVICE_NAME=exclusions
RESTIC_REPOSITORY=${RESTIC_REPO_DIR}/exclusions
RESTIC_PASSWORD=exclusions-password
BACKUP_PATHS=${files_dir}
EOF
  out="$(LC_ALL=C.UTF-8 PATH="$tmp/bin:$PATH" SQLITE_STAGING_DIR="$tmp/stage" run_backup --service exclusions 2>&1)" || exit_code=$?
  got="$(python3 -c 'import sys
a = open(sys.argv[1], "rb").read().split(b"\0")
print(sum(x == b"--exclude" and y.startswith(sys.argv[2].encode()) for x, y in zip(a, a[1:])))' "$tmp/args" "$files_dir/" 2>/dev/null)" || got=none
  if [[ "$exit_code" -eq 0 && "$got" == "$want" ]]; then
    pass "exclusions: all $want exclusions of the databases reach restic"
  else
    fail "exclusions: $got of $want reached restic (exit $exit_code): $out"
  fi
  rm -f "$tmp/args"; exit_code=0
  out="$(BASH_ENV="$tmp/lose" PATH="$tmp/bin:$PATH" SQLITE_SNAPSHOT=false run_backup --service exclusions 2>&1)" || exit_code=$?
  if [[ "$exit_code" -ne 0 && ! -e "$tmp/args" ]] && grep -q 'arguments arrived, so the command was not run' <<< "$out" \
     && grep -q 'File backup failed' <<< "$out"; then
    pass "exclusions: when an argument is lost, there is no upload and the service fails"
  else
    fail "exclusions: an argument was lost, but the upload ran or the service did not fail (exit $exit_code): $out"
  fi
  rm -f "$CONFIG_DIR/services/exclusions.env"
  rm -rf "$files_dir" "$tmp"
}

# Each path in a service's settings, and each guard volume's pattern, is a
# value of its own, whatever bytes it ends with.
test_settings_with_unusual_file_names() {
  header "test_settings_with_unusual_file_names"
  local files_dir tmp odd=$'\xc3' out exit_code=0 got want
  files_dir="$(real_tmpdir oddsettings)"; tmp="$(real_tmpdir oddsettings-tmp)"
  if ! mkdir "$files_dir/one$odd" 2>/dev/null; then
    echo "[SKIP] unusual_settings: this file system refuses the name"
    rm -rf "$files_dir" "$tmp"; return 0
  fi
  mkdir "$tmp/bin" "$files_dir/two" "$tmp/volumes$odd"
  echo kept > "$files_dir/one$odd/kept.txt"; echo kept > "$files_dir/two/kept.txt"
  # shellcheck disable=SC2016  # for the script that it writes
  printf '#!/usr/bin/env bash\n[[ "$1" != backup ]] || printf "%%s\\0" "$@" > %q\nexec %q "$@"\n' "$tmp/args" "$(command -v restic)" > "$tmp/bin/restic"
  chmod +x "$tmp/bin/restic"
  odd_run() {  # odd_run PATHS EXCLUDES OPTIONAL
    rm -f "$tmp/args"; exit_code=0
    printf 'SERVICE_NAME=oddsettings\nRESTIC_REPOSITORY=%q\nRESTIC_PASSWORD=odd-password\nBACKUP_PATHS=%q\nBACKUP_EXCLUDE=%q\nOPTIONAL=%s\n' \
      "${RESTIC_REPO_DIR}/oddsettings" "$1" "$2" "$3" > "$CONFIG_DIR/services/oddsettings.env"
    out="$(LC_ALL=C.UTF-8 PATH="$tmp/bin:$PATH" BACKUP_DOCKER_VOLUMES_DIR="$tmp/volumes$odd" run_backup --service oddsettings 2>&1)" || exit_code=$?
  }
  sent() {  # sent VALUE...: did each reach restic as an argument of its own?
    python3 -c 'import os, sys
a = open(sys.argv[1], "rb").read().split(b"\0")
sys.exit(not all(os.fsencode(v) in a for v in sys.argv[2:]))' "$tmp/args" "$@" 2>/dev/null
  }
  odd_run "$files_dir/two" "$files_dir/a$odd:$files_dir/b" false
  if sent "$files_dir/a$odd" "$files_dir/b"; then
    pass "unusual_settings: each exclusion reaches restic"
  else
    fail "unusual_settings: an exclusion did not reach restic: $out"
  fi
  if sent "$tmp/volumes$odd/*_guard"; then
    pass "unusual_settings: the guard volumes' pattern reaches restic"
  else
    fail "unusual_settings: the guard volumes' pattern did not reach restic: $(tr '\0' ' ' < "$tmp/args" 2>/dev/null)"
  fi
  odd_run "$files_dir/two:$files_dir/one$odd" "" false
  if [[ "$exit_code" -eq 0 ]] && sent "$files_dir/two" "$files_dir/one$odd"; then
    pass "unusual_settings: each path reaches restic"
  else
    fail "unusual_settings: a path did not reach restic (exit $exit_code): $out"
  fi
  odd_run "$files_dir/missing:$files_dir/one$odd" "" true
  if [[ "$exit_code" -eq 0 ]] && sent "$files_dir/one$odd"; then
    pass "unusual_settings: an OPTIONAL service finds the path that is there"
  else
    fail "unusual_settings: an OPTIONAL service missed a path that is there (exit $exit_code): $out"
  fi
  rm -f "$CONFIG_DIR/services/oddsettings.env"
  rm -rf "$files_dir" "$tmp"
}

# One service's file backup, copies and upload together, has a time limit, and a
# database that had gone when it came to be copied is sent as an alert.
test_files_limit_and_missing_database() {
  header "test_files_limit_and_missing_database"
  local files_dir tmp out began took exit_code=0 restic_bin
  files_dir="$(real_tmpdir fileslimit)"; tmp="$(real_tmpdir fileslimit-tmp)"
  echo data > "$files_dir/a.txt"
  restic_bin="$(command -v restic)"
  mkdir "$tmp/bin"
  printf 'import time\ntime.sleep(60)\n' > "$tmp/slow.py"
  printf 'import os\nwith open(os.environ["SQLITE_SNAPSHOT_GONE_LIST"], "wb") as f:\n    f.write(b"/srv/app.db\\0")\n' > "$tmp/gone.py"
  # shellcheck disable=SC2016  # for the script that it writes
  printf '#!/usr/bin/env bash\n[[ "$1" != backup ]] || exec sleep 60\nexec %q "$@"\n' "$restic_bin" > "$tmp/bin/restic"
  # shellcheck disable=SC2016  # for the script that it writes
  printf '#!/usr/bin/env bash\nprintf "%%s\\n" "$1" >> %q\n' "$tmp/sent" > "$tmp/notify"
  chmod +x "$tmp/bin/restic" "$tmp/notify"
  limit_run() {  # limit_run HELPER LIMIT PATH-PREFIX
    cat > "$CONFIG_DIR/services/fileslimit.env" <<EOF
SERVICE_NAME=fileslimit
RESTIC_REPOSITORY=${RESTIC_REPO_DIR}/fileslimit
RESTIC_PASSWORD=fileslimit-password
BACKUP_PATHS=${files_dir}
BACKUP_FILES_LIMIT=$2
EOF
    exit_code=0; began=$SECONDS
    out="$(PATH="$3$PATH" SQLITE_SNAPSHOT_HELPER="$1" SQLITE_STAGING_DIR="$tmp/stage" BACKUP_NOTIFY="$tmp/notify" \
      BACKUP_ALERT_STATE_DIR="$tmp/alerts" run_backup --service fileslimit 2>&1)" || exit_code=$?
    took=$((SECONDS - began))
  }
  limit_run "$tmp/slow.py" 2 ""
  if [[ "$exit_code" -ne 0 && "$took" -lt 45 ]] && grep -q 'SQLite copy failed at its limit of 2 seconds' <<< "$out"; then
    pass "files_limit: copies that take longer than the limit are stopped, and the service fails"
  else
    fail "files_limit: the copies were not stopped (exit $exit_code after ${took}s): $out"
  fi
  limit_run "$tmp/gone.py" 2 "$tmp/bin:"
  if [[ "$exit_code" -ne 0 && "$took" -lt 45 ]] && grep -q 'File backup failed at its limit of 2 seconds' <<< "$out"; then
    pass "files_limit: an upload that takes longer than the limit is stopped, and the service fails"
  else
    fail "files_limit: the upload was not stopped (exit $exit_code after ${took}s): $out"
  fi
  limit_run "$tmp/gone.py" 600 ""
  if [[ "$exit_code" -eq 0 && "$(grep -c 'missing from a backup' "$tmp/sent")" -eq 1 ]]; then
    pass "files_limit: a database that had gone is sent as an alert once a day"
  else
    fail "files_limit: expected one alert (exit $exit_code): $(cat "$tmp/sent" 2>/dev/null) $out"
  fi
  rm -f "$CONFIG_DIR/services/fileslimit.env"
}

# The services take turns: whatever one of them costs, each of the others is
# reached within a few runs. A run has 14 seconds here instead of 55 minutes, and
# restic and docker are stand-ins that take as long as the case says.
test_services_take_turns() {
  header "test_services_take_turns"
  local tmp name case out got status longest run_id=0 pids=""
  tmp="$(real_tmpdir turns)"
  mkdir -p "$tmp/bin" "$tmp/data"
  echo data > "$tmp/data/a.txt"
  cat > "$tmp/bin/restic" <<'EOF'
#!/usr/bin/env bash
[[ "$1" == backup ]] || { [[ "$1" != snapshots ]] || echo '[]'; exit 0; }
tag="$(printf '%s\n' "$@" | grep -A1 -x -e --tag | sed -n 2p)"
if [[ " $* " == *" --stdin "* ]]; then cat > /dev/null; [[ ! -f "$CASE/dump-fails" ]] || exit 1; fi
[[ "$tag" != "$(cat "$CASE/refused" 2>/dev/null)" ]] || exit 1
[[ ! -f "$CASE/sleep/$tag" ]] || sleep "$(cat "$CASE/sleep/$tag")"
echo "$tag" >> "$CASE/done"
EOF
  cat > "$tmp/bin/docker" <<'EOF'
#!/usr/bin/env bash
case "$1" in
  ps) echo a-db ;;
  exec) sleep "$(cat "$CASE/sleep/dump")"; [[ ! -f "$CASE/dump-fails" ]] || exit 1; echo dump ;;
esac
EOF
  chmod +x "$tmp/bin/restic" "$tmp/bin/docker"
  # run.py SECONDS LOG COMMAND...: stop every process of the command after that
  # time, as systemd does, and then kill what is left.
  cat > "$tmp/run.py" <<'EOF'
import os, signal, subprocess, sys, time
def family(top):
    rows = [tuple(map(int, r.split())) for r in
            subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True).stdout.splitlines()]
    found = [top]
    for pid in found:
        found += [p for p, parent in rows if parent == pid]
    return found
with open(sys.argv[2], "wb") as log:
    p = subprocess.Popen(sys.argv[3:], stdout=log, stderr=log)
try:
    p.wait(float(sys.argv[1]))
except subprocess.TimeoutExpired:
    group = family(p.pid)
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in group:
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                pass
        try:
            p.wait(5)
            break
        except subprocess.TimeoutExpired:
            pass
sys.exit(p.returncode & 0xFF)
EOF
  turns_case() {  # turns_case NAME SERVICE...: a case with these services
    local dir="$tmp/$1" service; shift
    mkdir -p "$dir/config/services" "$dir/sleep"
    printf 'BACKUP_FILES_LIMIT=60\nKEEP_DAILY=7\n' > "$dir/config/config.env"
    for service in "$@"; do
      printf 'SERVICE_NAME=%s\nRESTIC_REPOSITORY=/repo-%s\nRESTIC_PASSWORD=x\nBACKUP_PATHS=%s\n' \
        "$service" "$service" "$tmp/data" > "$dir/config/services/$service.env"
      echo 4 > "$dir/sleep/$service-files"
    done
  }
  turns_run() {  # turns_run NAME SECONDS: one run of the case
    local dir="$tmp/$1"
    : > "$dir/done"
    run_id=$((run_id + 1))
    CASE="$dir" PATH="$tmp/bin:$PATH" BACKUP_CONFIG_DIR="$dir/config" BACKUP_TURNS_FILE="$dir/state/turns" \
      SQLITE_STAGING_DIR="$dir/stage" BACKUP_ALERT_STATE_DIR="$dir/alerts" BACKUP_STAMP_DIR="$dir/stamps" \
      BACKUP_LOCK="$dir/lock" BACKUP_CLOSING_FILE="$dir/closing" INVOCATION_ID="${BY_HAND-run$run_id}" python3 "$tmp/run.py" "$2" "$dir/log" "$BACKUP_SCRIPT"
  }

  # One slow dump, two services that are slow within their limit, and a slow dump
  # that also fails. The healthy b and c do not fit into a run beside them.
  turns_case slow-dump a b c
  turns_case two-slow a1 a2 b c
  turns_case failing-dump a b c
  for case in slow-dump failing-dump; do
    printf 'CONTAINER_NAME=a-db\nDB_NAME=x\nDB_USER=x\nSTDIN_FILENAME=x.sql\n' >> "$tmp/$case/config/services/a.env"
    echo 11 > "$tmp/$case/sleep/dump"
  done
  : > "$tmp/failing-dump/dump-fails"
  echo 6 > "$tmp/two-slow/sleep/a1-files"; echo 6 > "$tmp/two-slow/sleep/a2-files"
  for case in slow-dump two-slow failing-dump; do
    ( for _ in 1 2 3 4 5 6 7 8; do
        turns_run "$case" 14 || true
        { tr '\n' ' ' < "$tmp/$case/done"; echo; } >> "$tmp/$case/history"
        cat "$tmp/$case/log" >> "$tmp/$case/logs"
      done ) &
    pids="$pids $!"
  done
  # shellcheck disable=SC2086  # one argument for each process
  wait $pids
  for case in slow-dump two-slow failing-dump; do
    # The most runs in a row without b, or without c.
    longest="$(awk '{ for (i = 1; i <= 2; i++) { n = i == 1 ? "b-files" : "c-files"
      if (index($0, n)) gap[i] = 0; else if (++gap[i] > most) most = gap[i] } } END { print most + 0 }' "$tmp/$case/history")"
    if [[ "$longest" -le 2 ]] && grep -q 'was stopped' "$tmp/$case/logs"; then
      pass "turns ($case): the healthy services miss at most $longest runs in a row"
    else
      fail "turns ($case): a healthy service missed $longest runs in a row, or no run was stopped: $(cat "$tmp/$case/history")"
    fi
  done

  # What a stopped run says. a fails, b takes long, c is running, d is not reached.
  turns_case says a b c d
  echo 60 > "$tmp/says/sleep/c-files"; echo a-files > "$tmp/says/refused"
  status=0; turns_run says 14 || status=$?
  out="$(cat "$tmp/says/log")"; got="$(tr '\n' ' ' < "$tmp/says/state/turns")"
  if [[ "$status" -eq 143 && "$got" == "c d a b " ]] \
     && grep -q 'stopped while it backed up c\.' <<< "$out" && grep -qE 'took the longest was c: [0-9]+ seconds' <<< "$out" \
     && grep -q 'had failed before: a$' <<< "$out" && grep -q 'not reached: d$' <<< "$out"; then
    pass "turns: a stopped run names the running, the longest, the failed and the unreached services"
  else
    fail "turns: a stopped run (exit $status, order '$got'): $out"
  fi

  # The record. Only the exact names of the service files count in it.
  echo 0 > "$tmp/says/sleep/c-files"; echo none > "$tmp/says/refused"
  for name in a b d; do echo 0 > "$tmp/says/sleep/$name-files"; done
  sed -i.bak 's/^SERVICE_NAME=c/SERVICE_NAME=d/' "$tmp/says/config/services/c.env"; rm "$tmp/says/config/services/c.env.bak"
  printf '\0\377../b\nd.env\nD\nc\nc\n\n*\na\n' > "$tmp/says/state/turns"
  status=0; turns_run says 120 || status=$?
  if [[ "$status" -eq 0 ]] && grep -q 'order of this run: b d c a$' "$tmp/says/log"; then
    pass "turns: only the exact names of service files count in the record"
  else
    fail "turns: a damaged record was misread (exit $status): $(cat "$tmp/says/log")"
  fi
  rm "$tmp/says/state/turns"; mkdir "$tmp/says/state/turns"
  status=0; turns_run says 120 || status=$?
  if [[ "$status" -eq 0 ]] && grep -q 'order of this run: a b c d$' "$tmp/says/log" \
     && grep -q 'order of the services could not be saved' "$tmp/says/log"; then
    pass "turns: without a record, the order is that of the names"
  else
    fail "turns: an unreadable record (exit $status): $(cat "$tmp/says/log")"
  fi

  # A stopped run and a failed one both end with that warning.
  local warning="The order of the services could not be saved in $tmp/says/state/turns."
  echo 60 > "$tmp/says/sleep/b-files"
  status=0; turns_run says 14 || status=$?
  out="$(tail -n 1 "$tmp/says/log")"; got="$(tail -n 1 "$tmp/says/closing")"
  echo 0 > "$tmp/says/sleep/b-files"; echo a-files > "$tmp/says/refused"
  local failed=0; turns_run says 120 || failed=$?
  echo none > "$tmp/says/refused"
  if [[ "$status" -eq 143 && "$out" == *"$warning" && "$got" == "$warning" && "$failed" -eq 1 ]] \
     && [[ "$(tail -n 1 "$tmp/says/log")" == *"$warning" ]] \
     && [[ "$(cat "$tmp/says/closing")" == "run$run_id"$'\n'"These services failed: a"$'\n'"$warning" ]]; then
    pass "closing: a stopped run and a failed one end with the order that could not be saved"
  else
    fail "closing: exit $status and $failed, last lines '$out', '$got', closing: $(cat "$tmp/says/closing") log: $(cat "$tmp/says/log")"
  fi

  # The missing space comes from the helper's own file, never from its messages.
  cat > "$tmp/nospace.py" <<'EOF'
import os, sys
with open(os.environ["SQLITE_SNAPSHOT_SPACE_FILE"], "w") as f:
    f.write("973")
sys.exit("could not copy '/a the disk needs 9000 MB more free space.db'")
EOF
  status=0; SQLITE_SNAPSHOT_HELPER="$tmp/nospace.py" turns_run says 120 || status=$?
  if [[ "$status" -ne 0 ]] \
     && grep -q 'detail: consistent SQLite copy failed: the disk needs 973 MB more free space$' "$tmp/says/log" \
     && ! grep -q 'detail:.*9000' "$tmp/says/log"; then
    pass "space: the alert says how much space is missing"
  else
    fail "space: exit $status: $(cat "$tmp/says/log")"
  fi
  mv "$tmp/says/closing" "$tmp/closing"
  SQLITE_SNAPSHOT_HELPER="$tmp/nospace.py" BY_HAND="" turns_run says 120 || true
  if [[ ! -e "$tmp/says/closing" ]] && grep -q 'disk is too full' "$tmp/says/log"; then
    pass "closing: a run that a person started leaves no lines for a later alert"
  else
    fail "closing: a run by hand left lines, or did not print them: $(cat "$tmp/says/log")"
  fi
  mv "$tmp/closing" "$tmp/says/closing"
  # One plain line for each of the four services, after everything else.
  local plain
  plain="$(grep -c 'were not backed up, because the server.s disk is too full. Free at least 973 MB .* The server tries again at the next backup\.$' "$tmp/says/closing" || true)"
  if [[ "$plain" -eq 4 && "$(tail -n 1 "$tmp/says/log")" == *"The files of "*" were not backed up, because the server's disk is too full."* ]]; then
    pass "space: a service without space gets a plain line at the very end"
  else
    fail "space: $plain plain lines: $(cat "$tmp/says/closing") log: $(cat "$tmp/says/log")"
  fi
  # A disk so full that the staging folder cannot be made.
  printf '#!/usr/bin/env bash\n[[ "$*" != *stage* ]] || { echo "mkdir: No space left on device" >&2; exit 1; }\nexec /bin/mkdir "$@"\n' > "$tmp/bin/mkdir"
  printf '#!/usr/bin/env bash\nprintf "h\\nd 9 9 204800 9%%%% /\\n"\n' > "$tmp/bin/df"
  chmod +x "$tmp/bin/mkdir" "$tmp/bin/df"
  status=0; turns_run says 120 || status=$?
  if [[ "$status" -eq 1 ]] && grep -q 'The files of a were not backed up.* Free at least 824 MB' <<< "$(tail -n 4 "$tmp/says/log")"; then
    pass "space: a disk that is full already gets the same line"
  else
    fail "space: a full disk, exit $status: $(cat "$tmp/says/log")"
  fi
  # The same without free inodes: 200 MB are free, but freeing more does not help.
  # shellcheck disable=SC2016  # for the script that it writes
  printf '#!/usr/bin/env bash\n[[ "$1" == *i* ]] && free=0 || free=204800\nprintf "h\\nd 9 9 $free 9%%%% /\\n"\n' > "$tmp/bin/df"
  status=0; turns_run says 120 || status=$?
  if [[ "$status" -eq 1 ]] && ! grep -q 'disk is too full' "$tmp/says/log"; then
    pass "space: a disk without free inodes does not get that line"
  else
    fail "space: no inodes, exit $status: $(cat "$tmp/says/log")"
  fi
  rm "$tmp/bin/mkdir" "$tmp/bin/df"
  unset -f turns_case turns_run
  rm -rf "$tmp"
}

# A database backed up as it stands is named in an alert once a day for each
# service and name; every run's log still carries the warning.
test_sqlite_odd_name_alert_once_a_day() {
  header "test_sqlite_odd_name_alert_once_a_day"
  local files_dir stage tmp notifier sent alerts state out exit_code=0
  files_dir="$(real_tmpdir oddalert)"
  stage="$(real_tmpdir oddalert-stage)"
  tmp="$(real_tmpdir oddalert-notify)"
  notifier="$tmp/notify"; sent="$tmp/sent"; alerts="$tmp/alerts"; state="$alerts/oddalert.sqlite-names"
  cat > "$notifier" <<EOF
#!/usr/bin/env bash
printf '%s\n' "\$1" >> $(printf '%q' "$sent")
EOF
  chmod +x "$notifier"
  python3 -c 'import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); c.execute("create table t(x)"); c.commit()' "$files_dir/"$'y\n*'
  cat > "$CONFIG_DIR/services/oddalert.env" <<EOF
SERVICE_NAME=oddalert
RESTIC_REPOSITORY=${RESTIC_REPO_DIR}/oddalert
RESTIC_PASSWORD=oddalert-password
BACKUP_PATHS=${files_dir}
EOF
  # odd_run: back up once more; prints nothing, sets out and exit_code.
  odd_run() {
    exit_code=0
    out="$(SQLITE_STAGING_DIR="$stage" BACKUP_NOTIFY="$notifier" BACKUP_ALERT_STATE_DIR="$alerts" \
      run_backup --service oddalert 2>&1)" || exit_code=$?
  }
  odd_run
  local first second third
  first="$(grep -c 'backed up as it stands' "$sent" 2>/dev/null || true)"
  odd_run
  second="$(grep -c 'backed up as it stands' "$sent" 2>/dev/null || true)"
  local logged=false
  [[ "$exit_code" -eq 0 ]] && grep -q 'control character in its name' <<< "$out" && logged=true
  local state_ok=false
  if grep -qxE '[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9a-f]{64}' "$state" 2>/dev/null \
     && [[ "$(stat -c %a "$state" 2>/dev/null || stat -f %Lp "$state")" == 600 ]]; then
    state_ok=true
  fi
  sed -i.bak 's/^[0-9-]* /2000-01-01 /' "$state" 2>/dev/null; rm -f "$state.bak"
  odd_run
  third="$(grep -c 'backed up as it stands' "$sent" 2>/dev/null || true)"
  if [[ "$first" != 1 ]]; then
    fail "odd_alert: the first run sent $first alerts, not 1"
  elif [[ "$second" != 1 ]] || ! "$logged"; then
    fail "odd_alert: a second run the same day sent another alert, or did not log the warning"
  elif ! "$state_ok"; then
    fail "odd_alert: the state file is not one 0600 line of a date and a digest"
  elif [[ "$third" != 2 ]]; then
    fail "odd_alert: a run on a later day did not send the alert again"
  else
    pass "odd_alert: the alert is sent once a day, and every run logs the warning"
  fi
  unset -f odd_run
  rm -f "$CONFIG_DIR/services/oddalert.env"
  rm -rf "$files_dir" "$stage" "$tmp"
}

test_dump_size_warning() {
  header "test_dump_size_warning"
  # Give the database container a memory limit, then back up with a
  # threshold every dump crosses (0) and with the default (50 %), which a
  # seed database of a few kilobytes never reaches.
  local notifier out_low out_default
  notifier="$(mktemp)"
  # shellcheck disable=SC2016  # $1 belongs to the stub, not to this script
  printf '#!/bin/sh\necho "$1" >> "%s.sent"\n' "$notifier" > "$notifier"
  chmod +x "$notifier"
  docker update --memory 256m --memory-swap 256m "$PG_CONTAINER" > /dev/null
  out_low="$(DUMP_MEMORY_WARN_PERCENT=0 BACKUP_NOTIFY="$notifier" run_backup --service testapp 2>&1 || true)"
  out_default="$(BACKUP_NOTIFY="$notifier" run_backup --service testapp 2>&1 || true)"
  if ! grep -q "Dump size .* mem_limit is 256 MiB" <<<"$out_default"; then
    fail "dump_size: the dump size and the limit are not logged"
  elif ! grep -q "is 0% or more of the database container's mem_limit (256 MiB)" <<<"$out_low"; then
    fail "dump_size: a dump past the threshold is not warned about"
  elif [[ "$(grep -c "nearing its container's memory limit" "${notifier}.sent" 2>/dev/null || true)" != 1 ]]; then
    fail "dump_size: expected exactly one notice (the low threshold run)"
  elif grep -q "or more of the database container's mem_limit" <<<"$out_default"; then
    fail "dump_size: a small dump under the default threshold was warned about"
  else
    pass "dump_size: the dump is compared with the container's mem_limit, and only a large one is reported"
  fi
  rm -f "$notifier" "${notifier}.sent"
}

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

check_deps
python3 -I "$REPO_ROOT/scripts/ci-pull-image.py" "$PG_IMAGE"
trap teardown EXIT
setup

if [[ $# -gt 0 ]]; then
  for one in "$@"; do "$one"; done
else
  test_dry_run_exits_zero
  test_backup_creates_snapshot
  test_restore_drill
  test_retention_runs_clean
  test_verify_runs_retention_prune
  test_verify_only_does_not_create_snapshot
  test_retention_retries_on_lock_contention
  test_retention_selfheals_stale_lock
  test_restore_into_alternate_db
  test_verify_passes
  test_restore_rollback_on_failure
  test_restore_live_db_with_active_session_fails_cleanly
  test_partial_failure_continues
  test_failure_sends_no_mail
  test_optional_service_skips_stopped_container
  test_list_snapshots
  test_backup_paths
  test_files_only_service
  test_restore_drill_files_only
  test_sqlite_consistent_copy
  test_files_only_optional_skips_when_paths_missing
  test_multi_service_restore
  test_stopped_family_ages_out
  test_stopped_family_newest_goes
  test_stopped_family_retired_optional
  test_other_family_ages_out
  test_dump_size_warning
  test_restic_version_floor
  test_restore_drill_refuses_crafted_snapshot
  test_restore_stays_inside_target
  test_optional_service_backs_up_present_paths
  test_sqlite_named_database_path
  test_sqlite_crafted_names
  test_every_exclusion_reaches_restic
  test_settings_with_unusual_file_names
  test_sqlite_odd_name_alert_once_a_day
  test_files_limit_and_missing_database
  test_services_take_turns
fi

header "Results"
printf "  Passed: %d\n" "$PASS"
printf "  Failed: %d\n" "$FAIL"
echo ""

if [[ "$FAIL" -gt 0 ]]; then
  exit 1
fi

echo "All tests passed."
