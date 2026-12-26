#!/usr/bin/env bash
# =============================================================================
# test_databases.sh — Live tests of a declared copy's backup methods
# =============================================================================
#
# Version 1 has four backup methods (owner, 2026-12-16): postgres, sqlite,
# files and none. This backs up one copy that uses all four, against real
# containers under the hardening the compose file writes (uid 65532,
# read-only root, no capabilities, no-new-privileges, memory and pids
# limits, volumes created empty), then restores each method and compares its
# rows or bytes with what was backed up, and runs the drill. Section 6
# replays the live cases of the review of #34 (H1 to M4, L1 to L4, L7) and
# of its re-checks (N1 to N3, G1 to G3c).
#
# Run on a machine with Docker:
#
#   bash backup/tests/integration/test_databases.sh
#
# It builds a small Linux runner (bash, python3, the docker client and the
# restic the backup role pins) and runs the tests inside it, with the Docker
# socket and /var/lib/docker/volumes mounted, so that backup.sh reads each
# volume at the path a server's plan names. Every container, volume and image
# it makes is named bbt34 and is removed at the end; it stops no container it
# did not start.
# =============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
RUNNER_IMAGE="bbt34-runner:local"
POSTGRES_IMAGE="postgres:16-alpine"
BUSYBOX_IMAGE="busybox:1.38.0"
COPY=bbt34

# ---------------------------------------------------------------------------
# Outside the runner: build it, run this script inside it, clean up.
# ---------------------------------------------------------------------------
if [[ "${BBT34_IN_RUNNER:-}" != 1 ]]; then
  build="$(mktemp -d)"
  trap 'rm -rf -- "${build:?}"' EXIT
  mkdir -p "$build/scripts" "$build/pins"
  cp "$REPO_ROOT/scripts/host-tools.py" "$build/scripts/"
  cp "$REPO_ROOT/pins/host-tools.yml" "$build/pins/"
  cat > "$build/Dockerfile" <<'EOF'
FROM docker:28-cli
RUN apk add --no-cache bash python3 util-linux coreutils findutils grep sed curl gawk sqlite
COPY . /src
RUN python3 /src/scripts/host-tools.py install /usr/local/bin restic && restic version
EOF
  docker build -q -t "$RUNNER_IMAGE" "$build" > /dev/null
  logs="${BBT34_LOGS:-$build/logs}"
  mkdir -p "$logs"
  rc=0
  docker run --rm --name bbt34-runner -e BBT34_IN_RUNNER=1 -v "$logs:/logs" \
    -v /var/run/docker.sock:/var/run/docker.sock \
    -v /var/lib/docker/volumes:/var/lib/docker/volumes \
    -v "$REPO_ROOT:/repo:ro" -w /repo "$RUNNER_IMAGE" bash /repo/backup/tests/integration/test_databases.sh || rc=$?
  docker image rm "$RUNNER_IMAGE" > /dev/null 2>&1 || true
  exit "$rc"
fi

# ---------------------------------------------------------------------------
# Inside the runner
# ---------------------------------------------------------------------------
# Keep registry reads outside the database and restore operations. Failure
# here stops the suite before the per-test status handling below.
python3 -I "$REPO_ROOT/scripts/ci-pull-image.py" "$POSTGRES_IMAGE" "$BUSYBOX_IMAGE"
FILES="/repo/ansible/roles/backup/files"
BACKUP="$FILES/backup.sh"
RESTORE="$FILES/restore.sh"
DRILL="$FILES/restore-drill.sh"
WORK="$(mktemp -d /tmp/bbt34.XXXXXX)"
export BACKUP_CONFIG_DIR="$WORK/restic" RESTIC_CACHE_DIR="$WORK/cache"
export BACKUP_STAMP_DIR="$WORK/success" SQLITE_STAGING_DIR="$WORK/sqlite" DRILL_STATE_DIR="$WORK/drill"
export BACKUP_NOTIFY=/bin/true RESTORE_DEPLOY_LOCK="$WORK/deploy.lock" RESTORE_DEPLOY_DIR="$WORK/deploy"
export RESTORE_STAGING_DIR="$WORK/staging" DRILL_MIN_FREE_MB=1 BACKUP_LOCK="$WORK/backup.lock"
export RESTORE_UNFINISHED_DIR="$WORK/unfinished"
mkdir -p "$BACKUP_CONFIG_DIR/services" "$RESTORE_DEPLOY_DIR"
# The deployed release restore.sh reads to find sign-in gateways: none here.
printf 'services:\n  web:\n    image: %s\n' "$BUSYBOX_IMAGE" > "$RESTORE_DEPLOY_DIR/docker-compose.yml"
# restore.sh sees only this test's own containers, so that it stops neither
# this runner, which mounts every volume, nor another on this computer.
mkdir -p "$WORK/bin"
cat > "$WORK/bin/docker" <<EOF
#!/bin/bash
real=$(command -v docker)
[ "\$*" != "ps --quiet --no-trunc" -a "\$*" != "ps --all --quiet --no-trunc" ] || set -- "\$@" --filter "name=^/?deploy-.*$COPY"
exec "\$real" "\$@"
EOF
sed "s@^DOCKER = .*@DOCKER = '$WORK/bin/docker'@; s@^COMPOSE_BIN = .*@COMPOSE_BIN = '$WORK/compose-bin'@" \
  /repo/ansible/roles/deploy-user/files/vps-compose-project > "$WORK/bin/launcher"
mkdir "$WORK/compose-bin"; ln -s ../bin/launcher "$WORK/compose-bin/docker"
export RESTORE_LAUNCHER="$WORK/bin/launcher"
chmod +x "$WORK/bin/docker" "$WORK/bin/launcher"
PATH="$WORK/bin:$PATH"
REPO="$WORK/repo"
export RESTIC_PASSWORD=bbt34-test
restic init -r "$REPO" --quiet > /dev/null
printf 'KEEP_DAILY=7\n' > "$BACKUP_CONFIG_DIR/config.env"

# Each test reads its command's status itself.
set +e
LOGS=/logs; [[ -d $LOGS ]] || LOGS="$WORK"
PASS=0 FAIL=0
pass() { echo "[PASS] $*"; PASS=$((PASS + 1)); }
fail() {
  echo "[FAIL] $*"; FAIL=$((FAIL + 1))
  { echo "=== FAIL: $*"; echo "${out:-}"; cat "$WORK/r.log" "$WORK/drill.log" 2>/dev/null; } >> "$LOGS/fail.log"
  # The runner keeps no files, so the last restore's report is shown here.
  [[ ! -f "$WORK/r.log" ]] || { echo "    The last restore's report:"; tail -n 8 "$WORK/r.log" | sed 's/^/    /'; }
}
check() { local what="$1"; shift; if "$@"; then pass "$what"; else fail "$what"; fi; }
header() { echo; echo "=== $* ==="; }

cleanup() {
  local c v
  for c in $(docker ps -a --format '{{.Names}}' | grep -E "^deploy-(deploy-)?$COPY" || true); do docker rm -f "$c" > /dev/null; done
  for v in $(docker volume ls -q | grep -E "^deploy_${COPY}_" || true); do docker volume rm "$v" > /dev/null; done
  rm -rf -- "${WORK:?}"
}
trap cleanup EXIT

HARDEN=(--user 65532:65532 --read-only --cap-drop ALL --security-opt no-new-privileges:true
        --memory 512m --pids-limit 128 --restart unless-stopped)

# volume OWNER SLUG: an empty volume owned by 65532, as the deploy makes it.
volume() {
  local v="deploy_${COPY}_$1_$2"
  docker volume create "$v" > /dev/null || return
  docker run --pull=never --rm -u 0 -v "$v:/v" "$BUSYBOX_IMAGE" chown 65532:65532 /v || return
  echo "$v"
}
path_of() { echo "/var/lib/docker/volumes/$1/_data"; }

postgres_start() {  # postgres_start SERVICE DB [NAME PROJECT LABEL]: as Compose makes it
  local svc="$1" v name="${3:-deploy-$COPY--$1-1}"
  v="$(volume "$svc" var_lib_postgresql_data)" || return
  docker run --pull=never -d --name "$name" "${HARDEN[@]}" --tmpfs /var/run/postgresql:size=1m --tmpfs /tmp:size=64m \
    --label "com.docker.compose.project=${4:-deploy}" --label "com.docker.compose.service=${5:-$COPY--$svc}" \
    -e POSTGRES_PASSWORD="pw-$svc" -e POSTGRES_DB="$2" \
    --mount "type=volume,src=$v,dst=/var/lib/postgresql/data,volume-nocopy" ${PG_MOUNT[@]+"${PG_MOUNT[@]}"} "$POSTGRES_IMAGE" > /dev/null || return 1
  for _ in $(seq 1 60); do
    docker exec "$name" psql -U postgres -d "$2" -c 'select 1' > /dev/null 2>&1 && return 0
    sleep 1
  done
  return 1
}
pq() { docker exec -i "deploy-$COPY--$1-1" psql -U postgres -d "$2" -At -c "$3"; }
snapshots() { restic -r "$REPO" snapshots --json --tag "$1" 2>/dev/null | python3 -c 'import json,sys; print(len(json.load(sys.stdin) or []))'; }
tree_sum() { (cd "$1" && find . -type f ! -name '*.sqlite*' -print0 | sort -z | xargs -0 sha256sum | sha256sum); }

# =============================================================================
header "Setting up one copy with all four methods"
FILESV="$(volume app uploads)" || exit 1     # backup: files
# This database container also reads a folder that is backed up as files.
PG_MOUNT=(--mount "type=volume,src=$FILESV,dst=/uploads,readonly")
postgres_start db notices || exit 1
PG_MOUNT=()
postgres_start reports reports || exit 1
pq db notices "create table n (id int primary key, body text); insert into n select g, md5(g::text) from generate_series(1, 5000) g;" > /dev/null
pq reports reports "create table r (id int primary key, total numeric); insert into r select g, g * 1.5 from generate_series(1, 3000) g;" > /dev/null
SQLV="$(volume app data)" || exit 1          # backup: sqlite
NONEV="$(volume app thumbnails)" || exit 1   # backup: none
mkdir -p "$(path_of "$FILESV")/a/b"
head -c 300000 /dev/urandom > "$(path_of "$FILESV")/a/b/scan.pdf"
printf 'notice\n' > "$(path_of "$FILESV")/a/readme.txt"
# Plain files whose names end like SQLite's own, with no database beside
# them: r17 A2.2 copies them as they stand (round 19, B1).
printf 'plain\n' > "$(path_of "$FILESV")/a/notes-wal"
printf 'plain\n' > "$(path_of "$FILESV")/a/upload-journal"
python3 - "$(path_of "$SQLV")/app.sqlite" <<'EOF'
import sqlite3, sys
c = sqlite3.connect(sys.argv[1]); c.execute("pragma journal_mode=wal")
c.execute("create table visits (id integer primary key, who text)")
c.executemany("insert into visits (who) values (?)", [(f"person {i}",) for i in range(4000)])
c.commit()
EOF
printf 'cached\n' > "$(path_of "$NONEV")/thumb.png"
chown -R 65532:65532 "$(path_of "$FILESV")" "$(path_of "$SQLV")" "$(path_of "$NONEV")"
# The service file vps-secrets-render installs from the copy's backup.plan.
{
  printf 'RESTIC_REPOSITORY=%s\nRESTIC_PASSWORD=%s\n' "$REPO" "$RESTIC_PASSWORD"
  printf "# From the copy's backup.plan (backbar.yaml):\n"
  printf 'SERVICE_NAME=%s\nBACKUP_PATHS=%s:%s\nSQLITE_SNAPSHOT=true\nSQLITE_REQUIRED=%s\nBACKUP_EXCLUDE=\nOPTIONAL=false\n' \
    "$COPY" "$(path_of "$FILESV")" "$(path_of "$SQLV")" "$(path_of "$SQLV")"
  printf 'BACKUP_DUMPS=postgres:deploy-%s--db-1:postgres:notices,postgres:deploy-%s--reports-1:postgres:reports\n' "$COPY" "$COPY"
} > "$BACKUP_CONFIG_DIR/services/$COPY.env"
chmod 0600 "$BACKUP_CONFIG_DIR/services/$COPY.env"

# A writer that keeps adding visits while the backup runs, as an app would.
python3 - "$(path_of "$SQLV")/app.sqlite" > "$WORK/writer.out" 2>&1 <<'EOF' &
import sqlite3, sys, time
c = sqlite3.connect(sys.argv[1], timeout=30)
for i in range(400):
    c.execute("insert into visits (who) values (?)", (f"late {i}",)); c.commit(); time.sleep(0.005)
EOF
writer=$!

header "1. The backup"
out="$("$BACKUP" 2>&1)"; rc=$?
wait "$writer"; wrc=$?
check "the backup succeeds" [ "$rc" -eq 0 ]
check "no write of the app failed during it" [ "$wrc" -eq 0 ]
check "each PostgreSQL service is its own snapshot family" \
  bash -c "[ $(snapshots "$COPY-dump-db") = 1 ] && [ $(snapshots "$COPY-dump-reports") = 1 ]"
check "the files and the SQLite copy are one snapshot family" [ "$(snapshots "$COPY-files")" = 1 ]
check "no password was on a docker command line: each dump reads it inside its container" \
  bash -c "! grep -q -- 'pw-db\|pw-reports\|PGPASSWORD=pw' <<< \"\$1\"" _ "$out"
# grep reads to the end here: with -q it stops at the first match, which can end
# restic before it has removed its lock, and "forget" is refused later on.
check "files: plain files named like SQLite's side files, with no database beside them, are taken" \
  bash -c "restic -r $REPO ls latest --tag $COPY-files | grep '/a/notes-wal\$' > /dev/null && restic -r $REPO ls latest --tag $COPY-files | grep '/a/upload-journal\$' > /dev/null"
check "files: the live database's own -wal is left out, its consistent copy taken instead" \
  bash -c "! restic -r $REPO ls latest --tag $COPY-files | grep '$(path_of "$SQLV")/app.sqlite-wal\$' > /dev/null"
check "the volume with backup: none is in no snapshot" \
  bash -c "! restic -r $REPO ls latest --tag $COPY-files | grep thumbnails > /dev/null"

n_sum="$(pq db notices "select count(*) || ' ' || md5(string_agg(body, '' order by id)) from n")"
r_sum="$(pq reports reports "select count(*) || ' ' || sum(total) from r")"
first_files_sum="$(tree_sum "$(path_of "$FILESV")")"
first_files_id="$(restic -r "$REPO" snapshots --json --tag "$COPY-files" | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["id"])')"
# The rows the snapshot holds: the staged copy is one moment of the database.
s_rows="$(restic -r "$REPO" dump latest --tag "$COPY-files" "$SQLITE_STAGING_DIR/$COPY$(path_of "$SQLV")/app.sqlite" > "$WORK/staged.sqlite" \
  && sqlite3 "$WORK/staged.sqlite" 'pragma integrity_check; select count(*), max(id) from visits' | tr '\n' ' ')"
echo "    the snapshot's SQLite copy: $s_rows"
check "the SQLite copy in the snapshot is whole" grep -q '^ok ' <<< "$s_rows"
first_s_rows="$s_rows"

header "2. A dump that fails is recorded, and the other dump still runs"
printf 'second notice\n' > "$(path_of "$FILESV")/a/readme.txt"
f_sum="$(tree_sum "$(path_of "$FILESV")")"
docker stop "deploy-$COPY--reports-1" > /dev/null
out="$("$BACKUP" 2>&1)"; rc=$?
check "the run fails" [ "$rc" -ne 0 ]
check "and says which dump failed" grep -q "deploy-$COPY--reports-1 is not running" <<< "$out"
check "the other dump was still taken" [ "$(snapshots "$COPY-dump-db")" = 2 ]
check "the failed dump saved no snapshot, so the previous one is the latest" [ "$(snapshots "$COPY-dump-reports")" = 1 ]
check "the files were still taken" [ "$(snapshots "$COPY-files")" = 2 ]
# The files snapshot restore.sh restores is now this run's.
s_rows="$(restic -r "$REPO" dump latest --tag "$COPY-files" "$SQLITE_STAGING_DIR/$COPY$(path_of "$SQLV")/app.sqlite" > "$WORK/staged.sqlite" \
  && sqlite3 "$WORK/staged.sqlite" 'pragma integrity_check; select count(*), max(id) from visits' | tr '\n' ' ')"
docker start "deploy-$COPY--reports-1" > /dev/null
for _ in $(seq 1 30); do pq reports reports 'select 1' > /dev/null 2>&1 && break; sleep 1; done

header "3. postgres: each dump restored on its own, rows compared"
pq db notices "delete from n where id > 10; insert into n values (999999, 'later')" > /dev/null
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component db > "$WORK/r.log" 2>&1; rc=$?
check "the live restore of one database succeeds" [ "$rc" -eq 0 ]
check "L4: the advice to drop the kept database puts no password on a command line" \
  bash -c "grep -q 'PGPASSWORD=\"\\\$POSTGRES_PASSWORD\"' $WORK/r.log && ! grep -q 'PGPASSWORD=\.\.\.' $WORK/r.log"
check "M3: the restore's own database is gone once it is in place" \
  bash -c "[ \"\$(docker exec deploy-$COPY--db-1 psql -U postgres -d template1 -At -c \"select count(*) from pg_database where datname like 'restore_%'\")\" = 0 ]"
check "its rows match the dump" [ "$(pq db notices "select count(*) || ' ' || md5(string_agg(body, '' order by id)) from n")" = "$n_sum" ]
check "the database as it was is kept for rollback" \
  bash -c "pq() { docker exec deploy-$COPY--db-1 psql -U postgres -d template1 -At -c \"\$1\"; }; pq \"select count(*) from pg_database where datname like 'notices_pre_restore_%'\" | grep -qx 1"
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component reports --target reports_check > "$WORK/r.log" 2>&1; rc=$?
check "the other restores into a fresh database" [ "$rc" -eq 0 ]
check "its rows match the dump" [ "$(pq reports reports_check "select count(*) || ' ' || sum(total) from r")" = "$r_sum" ]
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --target x > "$WORK/r.log" 2>&1; rc=$?
check "--target without --component is refused for a copy with two dumps" [ "$rc" -ne 0 ]
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component nosuch --no-files > "$WORK/r.log" 2>&1; rc=$?
check "a --component the copy does not have is refused" [ "$rc" -ne 0 ]

header "4. files and sqlite: restored in place, bytes and rows compared"
# An interrupted restore can leave a staged database absent from this snapshot.
# Its live file has since changed.
staged_dir="$SQLITE_STAGING_DIR/$COPY$(path_of "$SQLV")"
later_db="$(path_of "$SQLV")/later.sqlite"
mkdir -p "$staged_dir" "$SQLITE_STAGING_DIR/other-copy"
cp "$WORK/staged.sqlite" "$staged_dir/later.sqlite"
sqlite3 "$later_db" 'create table later(value); insert into later values (2)'
cp "$later_db" "$WORK/later.sqlite"
printf 'other copy\n' > "$SQLITE_STAGING_DIR/other-copy/pending"
# The initial deploy can leave a process holding the still-empty database.
reader="deploy-$COPY-1"
docker run --pull=never -d --name "$reader" "${HARDEN[@]}" --stop-timeout 1 \
  --label com.docker.compose.project=deploy --label "com.docker.compose.service=$COPY" \
  --mount "type=volume,src=$SQLV,dst=/data,readonly" "$BUSYBOX_IMAGE" \
  sh -c 'exec 3</data/app.sqlite; exec sleep 600' >/dev/null || exit 1
started="$(docker inspect -f '{{.State.StartedAt}}' "$reader")" || exit 1
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component @files --snapshot "$first_files_id" --dry-run > "$WORK/r.log" 2>&1; rc=$?
check "the dry run of the first files snapshot succeeds" [ "$rc" -eq 0 ]
check "the dry run reports a preview without claiming a restore" \
  bash -c "grep -q 'DRY-RUN: restic restore' $WORK/r.log && ! grep -q 'Restore complete' $WORK/r.log"
check "the dry run leaves the temporary SQLite copy in place" test -f "$staged_dir/later.sqlite"
check "the preview shows the interruption and restart condition" \
  bash -c "grep -q 'DRY-RUN: docker stop (every running container' $WORK/r.log && grep -q 'DRY-RUN: docker start .*stay stopped if it fails' $WORK/r.log"
check "preview leaves the reader running" [ "$(docker inspect -f '{{.State.StartedAt}}' "$reader")" = "$started" ]
sqlite3 "$(path_of "$SQLV")/app.sqlite" 'delete from visits where id > 100'
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component @files --snapshot "$first_files_id" > "$WORK/r.log" 2>&1; rc=$?
check "the restore of the first files snapshot succeeds" [ "$rc" -eq 0 ]
# Compare the two inodes inside the same container.
opened="$(docker exec "$reader" stat -Lc %i /proc/1/fd/3)" || exit 1
current="$(docker exec "$reader" stat -c %i /data/app.sqlite)" || exit 1
check "the running reader reopened the restored file" test "$opened" = "$current"
check "the files match the first snapshot byte for byte" [ "$(tree_sum "$(path_of "$FILESV")")" = "$first_files_sum" ]
live="$(sqlite3 "$(path_of "$SQLV")/app.sqlite" 'pragma integrity_check; select count(*), max(id) from visits' | tr '\n' ' ')"
check "SQLite integrity, count and last ID match the first snapshot" [ "$live" = "$first_s_rows" ]
check "the newer SQLite file is preserved byte for byte" cmp -s "$later_db" "$WORK/later.sqlite"
check "the other copy's staging is preserved" grep -qxF 'other copy' "$SQLITE_STAGING_DIR/other-copy/pending"
check "the private folder is removed" test ! -e "$RESTORE_STAGING_DIR"
rm -f "$(path_of "$FILESV")/a/b/scan.pdf"
printf 'changed\n' > "$(path_of "$FILESV")/a/readme.txt"
python3 -c 'import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); c.execute("delete from visits where id > 100"); c.commit()' "$(path_of "$SQLV")/app.sqlite"
# A folder in the place of its journal is found before the reader stops. One
# that is made later stops the SQLite copy; then retry.
blocked="$(path_of "$SQLV")/app.sqlite-journal"
mkdir "$blocked"
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component @files > "$WORK/r.log" 2>&1; rc=$?
check "a folder in the place of a side file is refused" bash -c "[ $rc -ne 0 ] && grep -qF '$blocked' '$WORK/r.log'"
check "the reader still runs, and there is no record" \
  [ "$(docker inspect -f '{{.State.Running}}' "$reader")" = true -a ! -e "$RESTORE_UNFINISHED_DIR/$COPY" ]
rmdir "$blocked"
cat > "$WORK/late.py" <<EOF
import os, runpy, sys
if sys.argv[1] == "place":
    os.mkdir("$blocked")
runpy.run_path("$FILES/restore-files.py", run_name="__main__")
EOF
RESTORE_FILES_HELPER="$WORK/late.py" RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component @files > "$WORK/r.log" 2>&1; rc=$?
check "the file restore reports a failed SQLite copy" [ "$rc" -ne 0 ]
check "the reader stays down on a failed placement" [ "$(docker inspect -f '{{.State.Running}}' "$reader")" = false ]
check "the failed restore leaves a record" [ -e "$RESTORE_UNFINISHED_DIR/$COPY" ]
rmdir "$blocked"
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component @files > "$WORK/r.log" 2>&1; rc=$?
check "the live restore of the files succeeds" [ "$rc" -eq 0 ]
check "the retry starts the reader that the failed restore stopped" [ "$(docker inspect -f '{{.State.Running}}' "$reader")" = true ]
check "the retry leaves no record and no private folder" [ ! -e "$RESTORE_UNFINISHED_DIR/$COPY" -a ! -e "$RESTORE_STAGING_DIR" ]
docker rm -f "$reader" >/dev/null || exit 1
check "the files match the snapshot byte for byte" [ "$(tree_sum "$(path_of "$FILESV")")" = "$f_sum" ]
live="$(sqlite3 "$(path_of "$SQLV")/app.sqlite" 'pragma integrity_check; select count(*), max(id) from visits' | tr '\n' ' ')"
echo "    the restored SQLite database: $live"
check "SQLite integrity, count and last ID match the latest snapshot" [ "$live" = "$s_rows" ]
check "the database is back in its own place, not in the staging folder" [ ! -e "$(path_of "$SQLV")$SQLITE_STAGING_DIR" ]

header "5. The drill restores every part"
n_live="$(pq db notices "select count(*) || ' ' || md5(string_agg(body, '' order by id)) from n")"
"$DRILL" --service "$COPY" > "$WORK/drill.log" 2>&1; rc=$?
grep -E "^$COPY/" "$WORK/drill.log" "$DRILL_STATE_DIR"/*.report 2>/dev/null | sed 's/^/    /' | head -5
check "the drill passes" [ "$rc" -eq 0 ]
check "each dump and the files have a line of their own" \
  bash -c "for p in db reports @files; do grep -rqs \"$COPY/\$p | .* PASS\" $WORK/drill.log $DRILL_STATE_DIR || exit 1; done"
check "the drill databases are gone" \
  bash -c "[ \"\$(docker exec deploy-$COPY--db-1 psql -U postgres -d template1 -At -c \"select count(*) from pg_database where datname like 'drill_%' or datname like 'restore_%'\")\" = 0 ]"
check "H1: the drill left the live database as it was" \
  [ "$(pq db notices "select count(*) || ' ' || md5(string_agg(body, '' order by id)) from n")" = "$n_live" ]

# =============================================================================
header "6. The review of #34: its live cases"
ENV="$BACKUP_CONFIG_DIR/services/$COPY.env"
cp "$ENV" "$WORK/env.saved"
db_count() { docker exec "$1" psql -U postgres -d template1 -At -c "select count(*) from pg_database where datname like '$2'"; }
n_now="$(pq db notices "select count(*) || ' ' || md5(string_agg(body, '' order by id)) from n")"
nsnap_db="$(snapshots "$COPY-dump-db")"

echo "--- H1: --target is a plain name of at most 34 characters"
for t in "$(printf 'a%.0s' $(seq 1 35))" "$(printf 'a%.0s' $(seq 1 63))" postgres template1 'x"; drop database notices; --'; do
  RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component db --target "$t" > "$WORK/r.log" 2>&1; rc=$?
  check "H1: --target ${t:0:12}... (${#t} characters) is refused" [ "$rc" -ne 0 ]
done
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component db --target "$(printf 'a%.0s' $(seq 1 34))" > "$WORK/r.log" 2>&1; rc=$?
check "H1: --target of 34 characters is restored" [ "$rc" -eq 0 ]
check "H1: and the live database is as it was" [ "$(pq db notices "select count(*) || ' ' || md5(string_agg(body, '' order by id)) from n")" = "$n_now" ]

echo "--- H2: only the container the plan names, and only if its labels are the copy's"
# A copy named deploy-$COPY-y would own deploy-deploy-$COPY-y--db-1-1, which
# the old fallback took for $COPY-y's own deploy-$COPY-y--db-1.
OTHER="deploy-deploy-${COPY}y--db-1-1"
postgres_start yother notices "$OTHER" deploy "deploy-${COPY}y--db" || fail "the other copy's database did not start"
docker exec "$OTHER" psql -U postgres -d notices -c "create table other (who text); insert into other values ('the other copy')" > /dev/null
printf 'RESTIC_REPOSITORY=%s\nRESTIC_PASSWORD=%s\nSERVICE_NAME=%sy\nBACKUP_EXCLUDE=\nOPTIONAL=false\nBACKUP_DUMPS=postgres:deploy-%sy--db-1:postgres:notices\n' \
  "$REPO" "$RESTIC_PASSWORD" "$COPY" "$COPY" > "$BACKUP_CONFIG_DIR/services/${COPY}y.env"
out="$("$BACKUP" --service "${COPY}y" 2>&1)"; rc=$?
check "H2: the backup of a copy whose container is missing fails" [ "$rc" -ne 0 ]
check "H2: and dumps nothing from the other copy's container" [ "$(snapshots "${COPY}y-dump-db")" = 0 ]
check "L3: the failed dump says why" grep -q "deploy-${COPY}y--db-1" <<< "$out"
RESTORE_NO_CONFIRM=true "$RESTORE" --service "${COPY}y" --component db --target probe > "$WORK/r.log" 2>&1; rc=$?
check "H2: the restore of that copy is refused" [ "$rc" -ne 0 ]
check "H2: and the other copy's container gained no database" [ "$(db_count "$OTHER" probe)" = 0 ]
# A container with the exact name, but Compose's labels for another service.
postgres_start yimpostor notices "deploy-${COPY}y--db-1" deploy "other--db" || fail "the impostor did not start"
out="$("$BACKUP" --service "${COPY}y" 2>&1)"; rc=$?
check "H2: a container of that name whose labels are not the copy's is not dumped" \
  bash -c "[ $rc -ne 0 ] && [ $(snapshots "${COPY}y-dump-db") = 0 ]"
RESTORE_NO_CONFIRM=true "$RESTORE" --service "${COPY}y" --component db --target probe > "$WORK/r.log" 2>&1; rc=$?
check "H2: nor restored into" bash -c "[ $rc -ne 0 ] && [ \$(docker exec deploy-${COPY}y--db-1 psql -U postgres -d template1 -At -c \"select count(*) from pg_database where datname='probe'\") = 0 ]"
rm -f "$BACKUP_CONFIG_DIR/services/${COPY}y.env"
docker rm -f "$OTHER" "deploy-${COPY}y--db-1" > /dev/null

echo "--- M1, M2: the part's name"
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component x--db > "$WORK/r.log" 2>&1; rc=$?
check "M1: --component with -- is refused" [ "$rc" -ne 0 ]
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component files > "$WORK/r.log" 2>&1; rc=$?
check "M2: --component files names no part; the folders are @files" [ "$rc" -ne 0 ]

echo "--- L2: --list shows every family"
"$RESTORE" --service "$COPY" --list > "$WORK/r.log" 2>&1; rc=$?
check "L2: --list shows each dump's snapshots and the folders'" \
  bash -c "[ $rc -eq 0 ] && grep -q 'dump db' $WORK/r.log && grep -q 'dump reports' $WORK/r.log && grep -q '@files' $WORK/r.log"

echo "--- L1: --snapshot belongs to the part's own family"
other_id="$(restic -r "$REPO" snapshots --json --tag "$COPY-dump-reports" | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["short_id"])')"
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component db --snapshot "$other_id" --target probe > "$WORK/r.log" 2>&1; rc=$?
check "L1: a snapshot of the reports dump is refused for the db dump" \
  bash -c "[ $rc -ne 0 ] && grep -q 'not one of the family' $WORK/r.log && [ $(db_count deploy-$COPY--db-1 probe) = 0 ]"
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component @files --snapshot "$other_id" --dry-run > "$WORK/r.log" 2>&1; rc=$?
check "L1: the files component also refuses a dump snapshot" \
  bash -c "[ $rc -ne 0 ] && grep -q 'not one of the family' $WORK/r.log"
own_id="$(restic -r "$REPO" snapshots --json --tag "$COPY-dump-db" | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["short_id"])')"
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component db --snapshot "$own_id" --target probe > "$WORK/r.log" 2>&1; rc=$?
check "L1: one of its own is restored" [ "$rc" -eq 0 ]

echo "--- SQLite without PostgreSQL can restore an earlier files snapshot"
sed '/^BACKUP_DUMPS=/d' "$WORK/env.saved" > "$ENV" || exit 1
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component @files --snapshot "$first_files_id" --dry-run > "$WORK/r.log" 2>&1; rc=$?
check "SQLite-only: the earlier files snapshot previews successfully" [ "$rc" -eq 0 ]
check "SQLite-only: the preview names the selected snapshot" grep -Fq "DRY-RUN: restic restore $first_files_id --target " "$WORK/r.log"
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component @files --snapshot "$other_id" --dry-run > "$WORK/r.log" 2>&1; rc=$?
check "SQLite-only: the preview rejects a PostgreSQL snapshot" [ "$rc" -ne 0 ]
check "SQLite-only: the refusal identifies the snapshot family" grep -Fq 'not one of the family' "$WORK/r.log"
sqlite3 "$(path_of "$SQLV")/app.sqlite" 'delete from visits where id > 100' || exit 1
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component @files --snapshot "$first_files_id" > "$WORK/r.log" 2>&1; rc=$?
cp "$WORK/env.saved" "$ENV" || exit 1
check "SQLite-only: the earlier files snapshot restores" [ "$rc" -eq 0 ]
live="$(sqlite3 "$(path_of "$SQLV")/app.sqlite" 'pragma integrity_check; select count(*), max(id) from visits' | tr '\n' ' ')"
check "SQLite-only: integrity, count and last ID match the earlier snapshot" [ "$live" = "$first_s_rows" ]
check "SQLite-only: files match the earlier snapshot" [ "$(tree_sum "$(path_of "$FILESV")")" = "$first_files_sum" ]

echo "--- L7: snapshots from more than one host"
restic -r "$REPO" dump latest --tag "$COPY-dump-reports" "/deploy-$COPY--reports-1.sql" > "$WORK/reports.sql"
restic -r "$REPO" backup --quiet --stdin --stdin-filename "deploy-$COPY--reports-1.sql" --host elsewhere \
  --tag "$COPY-dump-reports" < "$WORK/reports.sql" > /dev/null
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component reports --target probe2 > "$WORK/r.log" 2>&1; rc=$?
check "L7: latest is refused when two hosts made the family's snapshots" \
  bash -c "[ $rc -ne 0 ] && grep -q 'more than one host' $WORK/r.log"
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component reports --target probe2 --host "$(hostname)" > "$WORK/r.log" 2>&1; rc=$?
check "L7: --host names this server's" [ "$rc" -eq 0 ]
restic -r "$REPO" forget --quiet --host elsewhere --tag "$COPY-dump-reports" --keep-last 0 > /dev/null 2>&1 \
  || restic -r "$REPO" forget --quiet "$(restic -r "$REPO" snapshots --json --host elsewhere | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["id"])')" > /dev/null

# put_dump FILE: a snapshot of FILE as the db dump's latest.
put_dump() {
  restic -r "$REPO" backup --quiet --stdin --stdin-filename "deploy-$COPY--db-1.sql" --tag "$COPY-dump-db" < "$1" > /dev/null
}
drop_latest_dump() {
  restic -r "$REPO" forget --quiet "$(restic -r "$REPO" snapshots --json --tag "$COPY-dump-db" --latest 1 | python3 -c 'import json,sys; print(json.load(sys.stdin)[-1]["id"])')" > /dev/null
}
restic -r "$REPO" dump latest --tag "$COPY-dump-db" "/deploy-$COPY--db-1.sql" > "$WORK/db.sql"

echo "--- A restore that was killed is repeated as the same restore"
cat > "$WORK/kill.py" <<EOF
import os, runpy, signal, sys
if sys.argv[1] == "place":
    os.killpg(os.getpgrp(), signal.SIGKILL)
runpy.run_path("$FILES/restore-files.py", run_name="__main__")
EOF
killed() {  # killed ARGS...: a restore that is killed as it begins to move files
  RESTORE_FILES_HELPER="$WORK/kill.py" RESTORE_NO_CONFIRM=true setsid -w "$RESTORE" --service "$COPY" "$@" > "$WORK/r.log" 2>&1; rc=$?
}
again() { RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" "$@" > "$WORK/r.log" 2>&1; rc=$?; }
recorded() { sed -n "s/^$1\t//p" "$RESTORE_UNFINISHED_DIR/$COPY" 2> /dev/null; }
row() { pq db notices "select count(*) from n where id = 777777"; }
pq db notices "insert into n values (777777, 'saved after the backup')" > /dev/null
killed --component @files --snapshot "$first_files_id"
check "a restore of the files is killed, and its record says so" [ "$rc $(recorded component) $(recorded state)" = "137 @files changing" ]
for args in "--component db" "--no-files" "--host elsewhere" "--snapshot $own_id"; do
  # shellcheck disable=SC2086  # an option and its value
  again $args
  check "a repeat with $args is refused, and names --give-up" \
    bash -c "[ $rc -ne 0 ] && grep -qF 'with other options than these: ${args%% *}. Nothing' $WORK/r.log && grep -q -- '--give-up' $WORK/r.log"
done
again --component db --target probe3
check "a restore into another database goes on beside it" [ "$rc $(recorded component) $(db_count "deploy-$COPY--db-1" probe3)" = "0 @files 1" ]
sed -i "s/^snapshot\t.*/snapshot\t$(printf 'f%.0s' {1..64})/" "$RESTORE_UNFINISHED_DIR/$COPY"
again
check "with its snapshot gone, the others are offered, since a part can be restored from any" \
  [ "$rc $(grep -cE 'To restore one of them, first run|--list' "$WORK/r.log")" = "1 2" ]
sed -i "s/^snapshot\t.*/snapshot\t$first_files_id/" "$RESTORE_UNFINISHED_DIR/$COPY"
again
check "the repeat restores the same files" [ "$rc $(tree_sum "$(path_of "$FILESV")")" = "0 $first_files_sum" ]
check "and touches no database" [ "$(row)" = 1 ]

killed
pinned="$(recorded dump | sort)"
check "a restore of every part is killed, and its record names each dump's snapshot" [ "$rc $(grep -c . <<< "$pinned") $(row)" = "137 2 0" ]
pq db notices "insert into n values (777777, 'in a newer dump')" > /dev/null
docker exec "deploy-$COPY--db-1" pg_dump -U postgres notices > "$WORK/newer.sql"
put_dump "$WORK/newer.sql"
kept_first="$(recorded kept | cut -f3,4 | sed -n 's/^notices\t//p')"
killed
check "killed again, the record is the same" [ "$rc $(recorded dump | sort)" = "137 $pinned" ]
kept_names="$(recorded kept | cut -f3,4 | sed -n 's/^notices\t//p' | paste -sd ' ' -)"
check "and it still names the database as it was before the restore, first" \
  [ "${kept_names%% *} $(wc -w <<< "$kept_names") $(pq db "$kept_first" "select count(*) from n where id = 777777")" = "$kept_first 2 1" ]
again
check "the repeat restores the same dump, not a newer one" [ "$rc $(row)" = "0 0" ]
check "and says which copy is the oldest" \
  grep -qF "From the oldest to the newest they are: $kept_names. The oldest is the database as it was before the restore." "$WORK/r.log"
check "also at its end" grep -qF "preserved as: '$kept_first'" "$WORK/r.log"
drop_latest_dump

# As a database is renamed into place.
at_rename() {  # at_rename SIGNAL ARGS...: the restore gets it after the first rename
  local signal="$1"; shift
  mkdir -p "$WORK/shim"
  cat > "$WORK/shim/docker" <<EOF
#!/bin/bash
real=$(command -v docker)
if printf '%s ' "\$@" | grep -qE 'RENAME TO "notices_pre_restore_'; then "\$real" "\$@"; kill -$signal 0; sleep 5; exit 143; fi
exec "\$real" "\$@"
EOF
  chmod +x "$WORK/shim/docker"
  sleep 1  # a new second, so that the kept copy's name is new
  PATH="$WORK/shim:$PATH" RESTORE_NO_CONFIRM=true setsid -w "$RESTORE" --service "$COPY" "$@" > "$WORK/r.log" 2>&1; rc=$?
  rm -rf -- "$WORK/shim"
}
at_rename TERM
check "a restore stopped at the first rename puts the database back and leaves no record" \
  [ "$rc $(row)" = "143 0" -a ! -e "$RESTORE_UNFINISHED_DIR/$COPY" ]
at_rename KILL
check "one that is killed there has a record that says that a change was made" [ "$rc $(recorded state)" = "137 changing" ]
again --give-up --dry-run
check "the dry run of --give-up changes nothing" [ "$rc $(recorded state)" = "0 changing" -a -d "$RESTORE_STAGING_DIR" ]
check "and says what state the data is in" grep -q "Some files and databases may be from the snapshot" "$WORK/r.log"
again
check "the repeat finishes it" [ "$rc $(row)" = "0 0" -a ! -e "$RESTORE_UNFINISHED_DIR/$COPY" ]
for args in "" "--component db" --no-files; do
  row_in() { db_count "deploy-$COPY--db-1" "$1"; }
  pq db notices "insert into n values (777777, 'saved after the backup')" > /dev/null
  kept_before="$(row_in 'notices_pre_restore_%')"
  # shellcheck disable=SC2086  # no option, or one and its value
  at_rename KILL $args
  check "${args:-every part}: killed at the first rename, no database has the live name and the record names the kept one" \
    [ "$rc $(row_in notices) $(row_in 'notices_pre_restore_%') $(recorded kept | cut -f3,4 | grep -c '^notices	notices_pre_restore_')" = "137 0 $((kept_before + 1)) 1" ]
  again --give-up
  check "${args:-every part}: --give-up puts the database back with its newest row" \
    [ "$rc $(row) $(row_in 'notices_pre_restore_%')" = "0 1 $kept_before" -a ! -e "$RESTORE_UNFINISHED_DIR/$COPY" ]
  check "${args:-every part}: and says so" grep -q "The live database is notices, renamed back from notices_pre_restore_" "$WORK/r.log"
done
again --component db
check "a restore of one database leaves no record" [ "$rc $(row)" = "0 0" -a ! -e "$RESTORE_UNFINISHED_DIR/$COPY" ]
at_rename TERM --component db
check "nor does one that is stopped at the first rename" [ "$rc $(row)" = "143 0" -a ! -e "$RESTORE_UNFINISHED_DIR/$COPY" ]
pq db notices "insert into n values (777777, 'saved after the backup')" > /dev/null
file="$(find "$(path_of "$FILESV")" -type f ! -name '*.sqlite*' | sort | head -n 1)"
cp -p "$file" "$WORK/file.saved"
echo later >> "$file"  # a restore of the files would take this away
now="$(tree_sum "$(path_of "$FILESV")")"
at_rename KILL --component db
kept="$(recorded kept | cut -f4)"
again
check "a repeat of one database restores that alone, and keeps the one from before the first run" \
  [ "$rc $(row) $(tree_sum "$(path_of "$FILESV")") $(row_in "$kept")" = "0 0 $now 0" -a ! -e "$RESTORE_UNFINISHED_DIR/$COPY" ]
cp -p "$WORK/file.saved" "$file"
kept="$(sed -n "s/.*preserved as: '\(.*\)'/\1/p" "$WORK/r.log")"
check "under a new name" [ "$(pq db "$kept" "select count(*) from n where id = 777777")" = 1 ]
at_rename KILL --component db
docker stop "deploy-$COPY--db-1" > /dev/null
again --give-up
kept="$(sed -n "s/.*the database as it was is '\([^']*\)'.*/\1/p" "$WORK/r.log")"
bash -c "$(sed -n 's/.*To start the container, run: //p' "$WORK/r.log")" > /dev/null
for _ in $(seq 60); do docker exec "deploy-$COPY--db-1" pg_isready -q -h 127.0.0.1 -U postgres && break; sleep 1; done
check "without its container, --give-up names the kept database and prints the command" \
  [ "$rc $(row_in "$kept") $(grep -c 'ALTER DATABASE\|docker exec -it' "$WORK/r.log")" = "0 1 2" ]
docker exec "deploy-$COPY--db-1" psql -U postgres -d template1 -c "$(sed -n 's/.*Put it back with: //p' "$WORK/r.log")" > /dev/null
check "which works" [ "$(row)" = 0 ]
# The databases that the killed restores were filling are still there.
for left in $(docker exec "deploy-$COPY--db-1" psql -U postgres -d template1 -At -c "select datname from pg_database where datname like 'restore\_%'"); do
  docker exec "deploy-$COPY--db-1" psql -U postgres -d template1 -c "drop database \"$left\"" > /dev/null
done
n_now="$(pq db notices "select count(*) || ' ' || md5(string_agg(body, '' order by id)) from n")"

echo "--- Two dumps, and the second has no snapshot"
restic -r "$REPO" backup --quiet --host first-only --stdin --stdin-filename "deploy-$COPY--db-1.sql" --tag "$COPY-dump-db" < "$WORK/db.sql" > /dev/null
pq db notices "insert into n values (777777, 'after the backup')" > /dev/null
again --no-files --host first-only
check "the restore is refused before the first database is replaced" [ "$rc $(row)" = "1 1" -a ! -e "$RESTORE_UNFINISHED_DIR/$COPY" ]
check "so what it says is true" grep -q "holds no snapshot tagged $COPY-dump-reports from the host first-only. Nothing has been restored." "$WORK/r.log"
pq db notices "delete from n where id = 777777" > /dev/null
drop_latest_dump

echo "--- A database, and folders with no snapshot"
restic -r "$REPO" backup --quiet --stdin --stdin-filename solo.sql --tag solo < "$WORK/db.sql" > /dev/null
mkdir -p "$WORK/solo" "$WORK/solo-empty"; echo live > "$WORK/solo/a.txt"
solo() {  # solo PATHS: a service with one database
  printf 'RESTIC_REPOSITORY=%s\nRESTIC_PASSWORD=%s\nSERVICE_NAME=solo\nCONTAINER_NAME=deploy-%s--db-1\nDB_NAME=notices\nDB_USER=postgres\nDB_PASSWORD=%s\nSTDIN_FILENAME=solo.sql\nBACKUP_PATHS=%s\n' \
    "$REPO" "$RESTIC_PASSWORD" "$COPY" "$(docker exec "deploy-$COPY--db-1" printenv POSTGRES_PASSWORD)" "$1" > "$BACKUP_CONFIG_DIR/services/solo.env"
}
one() { RESTORE_NO_CONFIRM=true "$RESTORE" --service solo "$@" > "$WORK/r.log" 2>&1; rc=$?; }
later() { pq db notices "delete from n where id = 777777; insert into n values (777777, 'after the backup')" > /dev/null; }
kept="The snapshot does not hold these folders: $WORK/solo. They keep their present data"
solo "$WORK/solo"; later
one --dry-run
check "a dry run names the folder" [ "$rc $(grep -cF "$kept" "$WORK/r.log")" = "0 1" ]
one
check "with nobody to confirm it, the database is not replaced" [ "$rc $(row) $(grep -cF "$kept" "$WORK/r.log")" = "1 1 1" ]
check "the report names the option" grep -qF "Nothing has been restored. To restore the rest, add --keep-missing-folders" "$WORK/r.log"
one --keep-missing-folders
check "with the option the database is restored" [ "$rc $(row) $(cat "$WORK/solo/a.txt")" = "0 0 live" ]
solo "$WORK/solo-empty"; later
one
check "a folder that is empty here too is named, and the restore goes on" \
  [ "$rc $(row) $(grep -cF "and they are empty on this server: $WORK/solo-empty." "$WORK/r.log")" = "0 0 1" ]
rm "$BACKUP_CONFIG_DIR/services/solo.env"
# A copy with dumps, whose repository has no snapshot of its files.
cp "$BACKUP_CONFIG_DIR/services/$COPY.env" "$WORK/copy.env"
restic init --quiet -r "$WORK/dumps-only"
restic -r "$WORK/dumps-only" backup --quiet --stdin --stdin-filename "deploy-$COPY--db-1.sql" --tag "$COPY-dump-db" < "$WORK/db.sql" > /dev/null
printf 'RESTIC_REPOSITORY=%s\n' "$WORK/dumps-only" >> "$BACKUP_CONFIG_DIR/services/$COPY.env"
later
export RESTORE_FOLDER_NOTES="$WORK/folder-notes"
why="The backup repository holds no snapshot tagged $COPY-files, so nothing has been restored. To restore the databases alone, add --no-files to this restore."
for args in --dry-run ""; do
  # shellcheck disable=SC2086  # no argument, or one
  again $args
  check "${args:-a restore}: without a snapshot of the files it is refused, and says how to restore the databases" \
    [ "$rc $(row) $(grep -cF "$why" "$WORK/r.log")" = "1 1 1" ]
done
RESTORE_START_DATABASES=true again
check "a rebuild names it again at its end" [ "$rc $(grep -cF "$why" "$RESTORE_FOLDER_NOTES")" = "1 1" ]
unset RESTORE_FOLDER_NOTES
cp "$WORK/copy.env" "$BACKUP_CONFIG_DIR/services/$COPY.env"
pq db notices "delete from n where id = 777777" > /dev/null

echo "--- M4: a dump that is cut short, or fails part-way, is not taken for a restore"
pq db notices "insert into n values (888888, 'after the backup')" > /dev/null
n_now="$(pq db notices "select count(*) || ' ' || md5(string_agg(body, '' order by id)) from n")"
head -c "$(( $(wc -c < "$WORK/db.sql") * 2 / 3 ))" "$WORK/db.sql" > "$WORK/cut.sql"
put_dump "$WORK/cut.sql"
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component db > "$WORK/r.log" 2>&1; rc=$?
check "M4: a dump cut short is refused" [ "$rc" -ne 0 ]
check "M4: and the live database is as it was" [ "$(pq db notices "select count(*) || ' ' || md5(string_agg(body, '' order by id)) from n")" = "$n_now" ]
drop_latest_dump
python3 - "$WORK/db.sql" "$WORK/bad.sql" <<'EOF'
import sys
s = open(sys.argv[1]).read()
i = s.index("-- PostgreSQL database dump complete")
open(sys.argv[2], "w").write(s[:i] + "SELECT 1/0;\n" + s[i:])
EOF
put_dump "$WORK/bad.sql"
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component db > "$WORK/r.log" 2>&1; rc=$?
check "M4: a dump with a failing statement is refused (ON_ERROR_STOP)" [ "$rc" -ne 0 ]
check "M4: and the live database is as it was" [ "$(pq db notices "select count(*) || ' ' || md5(string_agg(body, '' order by id)) from n")" = "$n_now" ]
check "M4: and the restore's own database was dropped" [ "$(db_count "deploy-$COPY--db-1" 'restore_%')" = 0 ]
drop_latest_dump

echo "--- M3: a restore holds off the backup, and SIGTERM leaves the live database"
python3 - "$WORK/db.sql" "$WORK/slow.sql" <<'EOF'
import sys
s = open(sys.argv[1]).read()
i = s.index("-- PostgreSQL database dump complete")
open(sys.argv[2], "w").write(s[:i] + "SELECT pg_sleep(20);\n" + s[i:])
EOF
put_dump "$WORK/slow.sql"
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component db > "$WORK/r.log" 2>&1 &
rpid=$!
for _ in $(seq 1 30); do [ "$(db_count "deploy-$COPY--db-1" 'restore_%')" = 1 ] && break; sleep 1; done
out="$(BACKUP_LOCK_WAIT=2 "$BACKUP" --service "$COPY" 2>&1)"; brc=$?
check "M3: a backup run during the restore waits, then gives up without a snapshot" \
  bash -c "[ $brc -ne 0 ] && [ $(snapshots "$COPY-dump-db") = $(( nsnap_db + 1 )) ]"
check "M3: and says the backup lock is held" grep -qi "lock" <<< "$out"
kill -TERM "$rpid"; wait "$rpid"; rc=$?
check "M3: the restore stopped by SIGTERM exits as stopped" [ "$rc" -eq 143 ]
check "M3: and the live database is as it was" [ "$(pq db notices "select count(*) || ' ' || md5(string_agg(body, '' order by id)) from n")" = "$n_now" ]
check "M3: and the restore's own database was dropped" [ "$(db_count "deploy-$COPY--db-1" 'restore_%')" = 0 ]
drop_latest_dump

echo "--- N1, N2: a stop as either rename completes (the re-check's docker shim)"
# shim PATTERN: a docker that runs the command matching PATTERN, then stops
# restore.sh with SIGTERM, as a stop that ends the client after the server
# has done the statement.
shim() {
  mkdir -p "$WORK/shim"
  cat > "$WORK/shim/docker" <<EOF
#!/bin/bash
real=$(command -v docker)
if printf '%s ' "\$@" | grep -qE '$1'; then "\$real" "\$@"; kill -TERM \$PPID; exit 143; fi
exec "\$real" "\$@"
EOF
  chmod +x "$WORK/shim/docker"
}
marker() { pq db "$1" "select count(*) from n where id = 888888"; }
others() { docker exec "deploy-$COPY--db-1" psql -U postgres -d template1 -At -c "select count(*) from pg_database where datname like '$1'"; }
kept_before="$(others 'notices_pre_restore_%')"
mkdir -p "$WORK/tmpdir"
shim 'RENAME TO "notices_pre_restore_'
TMPDIR="$WORK/tmpdir" PATH="$WORK/shim:$PATH" RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component db > "$WORK/r.log" 2>&1; rc=$?
check "N1: a restore stopped as the live database is renamed aside exits as stopped" [ "$rc" -eq 143 ]
check "N1: the live database is back under its name, as it was" [ "$(marker notices)" = 1 ]
check "N1: no kept copy is left behind, and the restore's own database is dropped" \
  bash -c "[ \"\$1\" = \"$kept_before\" ] && [ \"\$2\" = 0 ]" _ "$(others 'notices_pre_restore_%')" "$(others 'restore_%')"
check "N1: and the restore says which database is live" grep -q "The live database is notices, renamed back from notices_pre_restore_" "$WORK/r.log"
# N1 again, with a docker whose output arrives in two writes, as a loaded
# runner's can. A check that stops reading after its first line ended the
# client by SIGPIPE, and under pipefail a database that existed read as
# missing: the stopped restore then put the restored database live and left
# the kept copy unreported (main 61154af, Backup Integration).
sleep 1
mkdir -p "$WORK/shim"
cat > "$WORK/shim/docker" <<EOF
#!/bin/bash
real=$(command -v docker)
split() { IFS= read -r l && printf '%s\n' "\$l"; sleep 0.2; cat; }
if printf '%s ' "\$@" | grep -qE 'RENAME TO "notices_pre_restore_'; then "\$real" "\$@"; kill -TERM \$PPID; exit 143; fi
"\$real" "\$@" | split; st=("\${PIPESTATUS[@]}")
[ "\${st[0]}" = 0 ] || exit "\${st[0]}"
exit "\${st[1]}"
EOF
chmod +x "$WORK/shim/docker"
TMPDIR="$WORK/tmpdir" PATH="$WORK/shim:$PATH" RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component db > "$WORK/r.log" 2>&1; rc=$?
check "N1, split output: the restore exits as stopped, and the live database is back as it was" \
  bash -c "[ $rc -eq 143 ] && [ \"\$1\" = 1 ]" _ "$(marker notices)"
check "N1, split output: no kept copy is left behind, and the restore's own database is dropped" \
  bash -c "[ \"\$1\" = \"$kept_before\" ] && [ \"\$2\" = 0 ]" _ "$(others 'notices_pre_restore_%')" "$(others 'restore_%')"
check "N1, split output: and the restore says which database is live" grep -q "The live database is notices, renamed back from notices_pre_restore_" "$WORK/r.log"
rm -rf -- "$WORK/shim"
sleep 1  # a new second, so that the kept copy's name is new
shim '"restore_[0-9_]+" RENAME TO "notices"'
TMPDIR="$WORK/tmpdir" PATH="$WORK/shim:$PATH" RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component db > "$WORK/r.log" 2>&1; rc=$?
check "N2: a restore stopped as the restored database is renamed in exits as stopped" [ "$rc" -eq 143 ]
check "N2: the restored database is live" [ "$(marker notices)" = 0 ]
check "N2: the database as it was is kept" [ "$(others 'notices_pre_restore_%')" = "$(( kept_before + 1 ))" ]
check "N2: and the restore says it completed, and names the kept copy" \
  bash -c "grep -q 'The restore completed before it was stopped' $WORK/r.log && grep -q \"kept as 'notices_pre_restore_\" $WORK/r.log"
# N4: a stop after both renames, before the restore has said so. The date
# shim sends SIGTERM at the first log line after the restored database is
# renamed in, which is pg_restore_done's own.
sleep 1
rm -rf -- "$WORK/shim"; mkdir -p "$WORK/shim"; rm -f "$WORK/renamed" "$WORK/fired" "$WORK/pid"
cat > "$WORK/shim/docker" <<EOF
#!/bin/bash
real=$(command -v docker)
if printf '%s ' "\$@" | grep -qE '"restore_[0-9_]+" RENAME TO "notices"'; then "\$real" "\$@" && touch "$WORK/renamed"; exit; fi
exec "\$real" "\$@"
EOF
cat > "$WORK/shim/date" <<EOF
#!/bin/bash
if [ -e "$WORK/renamed" ] && [ ! -e "$WORK/fired" ]; then touch "$WORK/fired"; kill -TERM "\$(cat "$WORK/pid")"; fi
exec $(command -v date) "\$@"
EOF
chmod +x "$WORK/shim/docker" "$WORK/shim/date"
TMPDIR="$WORK/tmpdir" PATH="$WORK/shim:$PATH" RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component db > "$WORK/r.log" 2>&1 &
echo "$!" > "$WORK/pid"; wait "$!"; rc=$?
check "N4: a restore stopped after both renames, before it reports, exits as stopped" \
  bash -c "[ $rc -eq 143 ] && [ -e '$WORK/fired' ] && ! grep -q 'Pre-restore database preserved as' '$WORK/r.log'"
check "N4: the restored database is live, and the database as it was is kept" \
  bash -c "[ \"\$1\" = 0 ] && [ \"\$2\" = \"$(( kept_before + 2 ))\" ]" _ "$(marker notices)" "$(others 'notices_pre_restore_%')"
check "N4: and the restore says it completed, and names the kept copy" \
  bash -c "grep -q 'The restore completed before it was stopped' $WORK/r.log && grep -q \"kept as 'notices_pre_restore_\" $WORK/r.log"
# N5: a stream of SIGTERMs from the moment the live database is renamed
# aside. However one lands, the exit's rollback runs whole.
sleep 1
n5_sum="$(pq db notices "select count(*) || ' ' || md5(string_agg(body, '' order by id)) from n")"
rm -rf -- "$WORK/shim"; mkdir -p "$WORK/shim"
cat > "$WORK/shim/docker" <<EOF
#!/bin/bash
real=$(command -v docker)
if printf '%s ' "\$@" | grep -qE 'RENAME TO "notices_pre_restore_'; then
  "\$real" "\$@"
  ( for _ in \$(seq 1 400); do kill -TERM \$PPID 2>/dev/null || exit 0; sleep 0.005; done ) &
  exit 143
fi
exec "\$real" "\$@"
EOF
chmod +x "$WORK/shim/docker"
TMPDIR="$WORK/tmpdir" PATH="$WORK/shim:$PATH" RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component db > "$WORK/r.log" 2>&1; rc=$?
sleep 3  # the stream ends with the restore
check "N5: a restore under repeated SIGTERMs exits as stopped, with the live database back as it was" \
  bash -c "[ $rc -eq 143 ] && [ \"\$1\" = \"\$2\" ]" _ "$(pq db notices "select count(*) || ' ' || md5(string_agg(body, '' order by id)) from n")" "$n5_sum"
check "N5: no further kept copy is left, the restore's own database is dropped, and the report says so" \
  bash -c "[ \"\$1\" = \"$(( kept_before + 2 ))\" ] && [ \"\$2\" = 0 ] && grep -q 'renamed back from notices_pre_restore_' $WORK/r.log" _ "$(others 'notices_pre_restore_%')" "$(others 'restore_%')"
check "N5: both of restore.sh's rollback traps ignore a further signal as their first command" \
  bash -c "grep -qF \"trap 'trap \\\"\\\" INT TERM HUP; _rollback_on_exit \" '$RESTORE' && grep -qF \"trap 'trap \\\"\\\" INT TERM HUP; _rollback_db \" '$RESTORE'"
rm -rf -- "$WORK/shim"
check "N3: neither stopped restore left its work folder behind" [ -z "$(ls -A "$WORK/tmpdir")" ]

echo "--- The re-check's Lows: a second signal, a taken kept name, an unreachable server"
sleep 1
live_sum="$(pq db notices "select count(*) || ' ' || md5(string_agg(body, '' order by id)) from n")"
live_now() { pq db notices "select count(*) || ' ' || md5(string_agg(body, '' order by id)) from n"; }
shim 'RENAME TO "notices_pre_restore_|"notices_pre_restore_[0-9TZ]+" RENAME TO "notices"'
TMPDIR="$WORK/tmpdir" PATH="$WORK/shim:$PATH" RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component db > "$WORK/r.log" 2>&1; rc=$?
check "a second SIGTERM during the rollback does not stop it: the live database is back" \
  bash -c "[ $rc -eq 143 ] && [ \"\$1\" = \"\$2\" ] && grep -q 'renamed back from notices_pre_restore_' $WORK/r.log" _ "$(live_now)" "$live_sum"
rm -rf -- "$WORK/shim"
kept_now="$(others 'notices_pre_restore_%')"
taken=notices_pre_restore_20260101T000000Z
docker exec "deploy-$COPY--db-1" psql -U postgres -d template1 -c "create database \"$taken\"" > /dev/null
# The clock stands still for the kept name.
mkdir -p "$WORK/clock"
cat > "$WORK/clock/date" <<EOF
#!/bin/bash
case "\$*" in *+%Y%m%dT%H%M%SZ*) echo 20260101T000000Z ;; *) exec $(command -v date) "\$@" ;; esac
EOF
chmod +x "$WORK/clock/date"
PATH="$WORK/clock:$PATH" RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component db > "$WORK/r.log" 2>&1; rc=$?
check "a kept name an earlier database holds is never taken as this run's" \
  bash -c "[ $rc -ne 0 ] && [ \"\$1\" = \"\$3\" ] && grep -q 'already exist' $WORK/r.log && ! grep -q 'kept as' $WORK/r.log && [ \"\$2\" = 0 ]" _ "$(live_now)" "$(others 'restore_%')" "$live_sum"
docker exec "deploy-$COPY--db-1" psql -U postgres -d template1 -c "drop database \"$taken\"" > /dev/null
check "and the databases it found are as they were" [ "$(others 'notices_pre_restore_%')" = "$kept_now" ]
mkdir -p "$WORK/shim"
cat > "$WORK/shim/docker" <<EOF
#!/bin/bash
real=$(command -v docker)
if printf '%s ' "\$@" | grep -qE 'RENAME TO "notices_pre_restore_'; then "\$real" "\$@"; "\$real" stop deploy-$COPY--db-1 > /dev/null; kill -TERM \$PPID; exit 143; fi
exec "\$real" "\$@"
EOF
chmod +x "$WORK/shim/docker"
PATH="$WORK/shim:$PATH" RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component db > "$WORK/r.log" 2>&1; rc=$?
check "a rollback that cannot reach the database says so, and names the databases to check" \
  bash -c "[ $rc -eq 143 ] && grep -q 'could not reach deploy-$COPY--db-1; check the database by hand' $WORK/r.log && grep -q \"kept before the restore 'notices_pre_restore_\" $WORK/r.log"
rm -rf -- "$WORK/shim"
docker start "deploy-$COPY--db-1" > /dev/null
for _ in $(seq 1 30); do pq db template1 'select 1' > /dev/null 2>&1 && break; sleep 1; done
again --give-up
tmpleft="$(docker exec "deploy-$COPY--db-1" psql -U postgres -d template1 -At -c "select datname from pg_database where datname like 'restore_%'")"
[ -z "$tmpleft" ] || docker exec "deploy-$COPY--db-1" psql -U postgres -d template1 -c "drop database \"$tmpleft\"" > /dev/null
check "and --give-up then puts the live database back as it was" [ "$rc $(live_now)" = "0 $live_sum" -a ! -e "$RESTORE_UNFINISHED_DIR/$COPY" ]

echo "--- The check counts tables in any schema of the app's"
docker exec "deploy-$COPY--db-1" psql -U postgres -d template1 -c "create database schemas" > /dev/null
pq db schemas "create schema app; create table app.t (i int); insert into app.t values (1)" > /dev/null
docker exec "deploy-$COPY--db-1" pg_dump -U postgres schemas > "$WORK/schemas.sql"
put_dump "$WORK/schemas.sql"
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component db --target schemas_check > "$WORK/r.log" 2>&1; rc=$?
check "a dump whose tables are all outside public is restored" bash -c "[ $rc -eq 0 ] && [ \"\$(docker exec deploy-$COPY--db-1 psql -U postgres -d schemas_check -At -c 'select i from app.t')\" = 1 ]"
drop_latest_dump

echo "--- r17: backup: sqlite fails a night with no database to copy"
sed "s|^SQLITE_REQUIRED=.*|SQLITE_REQUIRED=$(path_of "$FILESV")|" "$WORK/env.saved" > "$ENV"
# File history can span hosts even when the dumps all come from this one.
restic -r "$REPO" backup --quiet --host elsewhere --tag "$COPY-files" \
  --stdin --stdin-filename history.txt <<< 'earlier copy' || exit 1
nfiles="$(snapshots "$COPY-files")"
out="$("$BACKUP" --service "$COPY" 2>&1)"; rc=$?
check "sqlite: the run fails and says which folder held none" \
  bash -c "[ $rc -ne 0 ] && grep -q 'found no SQLite database to copy in $(path_of "$FILESV")' <<< \"\$1\"" _ "$out"
check "sqlite: the folder's files were still taken" [ "$(snapshots "$COPY-files")" = "$(( nfiles + 1 ))" ]
# The other volume has a staged database. It cannot satisfy this folder.
printf 'newer notice\n' > "$(path_of "$FILESV")/a/readme.txt"
# A full restore must discover the missing SQLite copy before changing PostgreSQL.
pq db notices "insert into n values (777777, 'after the partial backup')" > /dev/null || exit 1
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" > "$WORK/r.log" 2>&1; rc=$?
check "sqlite: the full restore fails" [ "$rc" -ne 0 ]
check "sqlite: the full restore identifies the incomplete folder" \
  grep -Fq "no SQLite database in $(path_of "$FILESV")" "$WORK/r.log"
check "sqlite: the live PostgreSQL database keeps the later row" \
  [ "$(pq db notices "select body from n where id = 777777")" = "after the partial backup" ]
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component @files --dry-run > "$WORK/r.log" 2>&1; rc=$?
check "sqlite: the preview flags the missing copy" [ "$rc" -ne 0 ]
RESTORE_NO_CONFIRM=true "$RESTORE" --service "$COPY" --component @files > "$WORK/r.log" 2>&1; rc=$?
check "sqlite: the file restore fails on the missing copy" [ "$rc" -ne 0 ]
check "sqlite: the missing folder is identified" grep -Fq "no SQLite database in $(path_of "$FILESV")" "$WORK/r.log"
check "sqlite: the failed restore did not write the files" grep -qx 'newer notice' "$(path_of "$FILESV")/a/readme.txt"
"$DRILL" --service "$COPY" > "$WORK/drill.log" 2>&1; rc=$?
check "sqlite: the drill fails for the partial snapshot" [ "$rc" -ne 0 ]
check "sqlite: the drill identifies the missing folder in @files" \
  grep -Fq "FAIL (integrity: no SQLite database in $(path_of "$FILESV"))" <<< "$(grep -F "$COPY/@files |" "$WORK/drill.log")"
cp "$WORK/env.saved" "$ENV"

echo "--- L3: a dump that fails says why"
sed 's/:postgres:notices,/:postgres:nosuchdb,/' "$WORK/env.saved" > "$ENV"
out="$("$BACKUP" --service "$COPY" 2>&1)"; rc=$?
check "L3: the run fails and names the reason" bash -c "[ $rc -ne 0 ] && grep -q 'nosuchdb.*failed: .*does not exist' <<< \"\$1\"" _ "$out"
cp "$WORK/env.saved" "$ENV"

# =============================================================================
header "7. Crafted SQLite file names (the re-check of #34, G1 to G5)"
# Each case: a folder of plain files and one SQLite database whose name restic
# would read as a pattern, holds a line break, or is not valid UTF-8. Every
# plain file must be in the snapshot, and the run must succeed. A database
# backed up as it stands is sent to the notifier as well as the log.
G_NOTIFY="$WORK/g-notify"
export BACKUP_ALERT_STATE_DIR="$WORK/alerts"
cat > "$G_NOTIFY" <<EOF
#!/usr/bin/env bash
printf '%s\n' "\$1" >> $(printf '%q' "$WORK/g-sent")
EOF
chmod +x "$G_NOTIFY"
mkdb() { python3 -c 'import os,sqlite3,sys; c=sqlite3.connect(os.fsencode(sys.argv[1])); c.execute("create table t(x)"); c.execute("insert into t values (1)"); c.commit()' "$1"; }
gcase() {  # gcase LABEL NAME
  local label="$1" name="$2" dir="$WORK/g/$1" listing
  mkdir -p "$dir/uploads/sub"
  printf 'pdf\n' > "$dir/uploads/report.pdf"; printf 'jpg\n' > "$dir/uploads/sub/photo.jpg"; printf 'top\n' > "$dir/top.txt"
  mkdb "$dir/uploads/$name"
  printf 'RESTIC_REPOSITORY=%s\nRESTIC_PASSWORD=%s\nSERVICE_NAME=g%s\nBACKUP_PATHS=%s\nSQLITE_SNAPSHOT=true\nBACKUP_EXCLUDE=\nOPTIONAL=false\n' \
    "$REPO" "$RESTIC_PASSWORD" "$label" "$dir" > "$BACKUP_CONFIG_DIR/services/g$label.env"
  rm -f "$WORK/g-sent"
  out="$(BACKUP_NOTIFY="$G_NOTIFY" "$BACKUP" --service "g$label" 2>&1)"; rc=$?
  listing="$(restic -r "$REPO" ls latest --tag "g$label-files" 2>/dev/null)"
  rm -f "$BACKUP_CONFIG_DIR/services/g$label.env"
  check "$label: the run succeeds" [ "$rc" -eq 0 ]
  check "$label: every plain file is in the snapshot" \
    bash -c "for f in uploads/report.pdf uploads/sub/photo.jpg top.txt; do grep -qxF \"$dir/\$f\" <<< \"\$1\" || exit 1; done" _ "$listing"
  LISTING="$listing"
}
gagain() {  # gagain LABEL: back the case up again, as the next run would
  local label="$1" dir="$WORK/g/$1"
  printf 'RESTIC_REPOSITORY=%s\nRESTIC_PASSWORD=%s\nSERVICE_NAME=g%s\nBACKUP_PATHS=%s\nSQLITE_SNAPSHOT=true\nBACKUP_EXCLUDE=\nOPTIONAL=false\n' \
    "$REPO" "$RESTIC_PASSWORD" "$label" "$dir" > "$BACKUP_CONFIG_DIR/services/g$label.env"
  rm -f "$WORK/g-sent"
  out="$(BACKUP_NOTIFY="$G_NOTIFY" "$BACKUP" --service "g$label" 2>&1)"; rc=$?
  rm -f "$BACKUP_CONFIG_DIR/services/g$label.env"
}
gcase G1 '*'
check "G1: the database named * is taken as its consistent copy, not live" \
  bash -c "grep -qxF \"$SQLITE_STAGING_DIR/gG1$WORK/g/G1/uploads/*\" <<< \"\$1\" && ! grep -qxF \"$WORK/g/G1/uploads/*\" <<< \"\$1\"" _ "$LISTING"
gcase G2 '[rp]*'
check "G2: the database named [rp]* is taken as its consistent copy, not live" \
  bash -c "grep -qxF \"$SQLITE_STAGING_DIR/gG2$WORK/g/G2/uploads/[rp]*\" <<< \"\$1\" && ! grep -qxF \"$WORK/g/G2/uploads/[rp]*\" <<< \"\$1\"" _ "$LISTING"
gcase G3b $'x\n*'
check "G3b: a database whose name holds a line break is backed up as it stands, with a warning" \
  bash -c "grep -q 'control character in its name' <<< \"\$1\" && grep -qxF '$WORK/g/G3b/uploads/x' <<< \"\$2\"" _ "$out" "$LISTING"
check "G3b: and the warning is sent as an alert" grep -qF 'backed up as it stands' "$WORK/g-sent"
gcase G3c $'x\nphoto.jpg'
check "G3c: and its name's second line removes no other file" grep -q 'control character in its name' <<< "$out"
gcase G4 $'x\xff*'
check "G4: a database whose name is not UTF-8 is taken as its consistent copy, not live" \
  bash -c "grep -qxF \"$SQLITE_STAGING_DIR/gG4$WORK/g/G4/uploads/\$2\" <<< \"\$1\" && ! grep -qxF \"$WORK/g/G4/uploads/\$2\" <<< \"\$1\"" _ "$LISTING" $'x\xff*'
check "G4: and no alert is sent for it" test ! -s "$WORK/g-sent"
# G5: one name's alert is sent once a day; the log keeps every run's warning.
gcase G5 $'y\n*'
check "G5: the first run sends the alert" grep -qF 'backed up as it stands' "$WORK/g-sent"
gagain G5
check "G5: a second run the same day succeeds and logs the warning again" \
  bash -c "[ $rc -eq 0 ] && grep -q 'control character in its name' <<< \"\$1\"" _ "$out"
check "G5: and sends no second alert" test ! -s "$WORK/g-sent"
check "G5: the state file holds no name, only a date and a digest, and is 0600" \
  bash -c "grep -qxE '[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9a-f]{64}' \"\$1\" && [ \"\$(stat -c %a \"\$1\")\" = 600 ]" _ "$BACKUP_ALERT_STATE_DIR/gG5.sqlite-names"
sed -i 's/^[0-9-]* /2000-01-01 /' "$BACKUP_ALERT_STATE_DIR/gG5.sqlite-names"
gagain G5
check "G5: a run on a later day sends the alert again" grep -qF 'backed up as it stands' "$WORK/g-sent"

echo
echo "$PASS passed, $FAIL failed"
[[ $FAIL -eq 0 ]]
