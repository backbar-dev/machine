#!/usr/bin/env bash
# =============================================================================
# restore-drill.sh — Prove the backups restore, and record RPO/RTO evidence.
# =============================================================================
#
# For every configured service, restore the LATEST snapshot somewhere harmless
# and verify it:
#   - DB services:    restore.sh --snapshot ID --target drill_<time>_<pid> --no-files
#                     restores into a throwaway database in the live
#                     PostgreSQL container (the real restore path, including
#                     its checks), which is then dropped. The name is never
#                     made from the live database's, which PostgreSQL would
#                     cut to 63 characters and so could name the live one
#                     (#34 review, H1); the drill also fails if the live
#                     database is gone afterwards.
#   - A declared copy's service (backup.plan): each PostgreSQL dump is
#                     restored the same way, by restore.sh --component <name>
#                     --snapshot <the drilled one>, and BACKUP_PATHS as
#                     files-only. One report line each, the files as
#                     <copy>/@files.
#   - files-only:     restic restore into a scratch directory on disk
#                     ($DRILL_SCRATCH_DIR), asserted non-empty, then deleted.
#                     The drill first checks the disk has room for the
#                     restore plus $DRILL_MIN_FREE_MB to spare, and records
#                     FAIL (no room) rather than filling the disk. Each
#                     SQLite database is then put, in the scratch directory,
#                     where a restore would put it for the app to open
#                     (sqlite-live.py, restore-files.py), and its tables and
#                     their rows are compared with the backup's. No app runs.
#
# Live data is never touched: --no-files skips the restore-to-/ file step and
# the drill database name never equals the live one.
#
# Each drill appends a dated report to $DRILL_STATE_DIR recording, per service:
#   snapshot id, snapshot age (achieved RPO), restore duration (achieved RTO),
#   and PASS/FAIL. A FAIL exits non-zero so restore-drill.service fires its
#   OnFailure=notify@ push.
#
# USAGE
#   restore-drill.sh [--service NAME]... [--max-rpo-seconds N]
#
#   --service NAME        Drill only the named service(s). Default: all.
#   --max-rpo-seconds N   Fail a service whose latest snapshot is older than N
#                         seconds (default 93600 = 26 h; hourly backups plus
#                         slack). Set 0 to disable the age check.
# =============================================================================

set -euo pipefail

CONFIG_DIR="${BACKUP_CONFIG_DIR:-/etc/restic}"
GLOBAL_CONFIG="$CONFIG_DIR/config.env"
SERVICES_DIR="$CONFIG_DIR/services"
RESTIC_CACHE_DIR="${RESTIC_CACHE_DIR:-/var/cache/restic}"
DRILL_STATE_DIR="${DRILL_STATE_DIR:-/var/lib/backup-drill}"
# Files-only restores land on disk, not in /var/tmp: the hardened /var/tmp is
# a 256 MB tmpfs, so a larger restore failed there (a production server, 2026-12-03, two
# 187 MB copies of sample-app.db) and every byte it held was RAM.
DRILL_SCRATCH_DIR="${DRILL_SCRATCH_DIR:-$DRILL_STATE_DIR/scratch}"
# Space the host keeps free while a drill restore sits on disk.
DRILL_MIN_FREE_MB="${DRILL_MIN_FREE_MB:-1024}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RESTORE_SH="$SCRIPT_DIR/restore.sh"

MAX_RPO_SECONDS=93600
SERVICE_NAMES=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --service)  [[ -n "${2:-}" ]] || { echo "--service requires a NAME argument" >&2; exit 1; }
                SERVICE_NAMES+=("$2"); shift 2 ;;
    --max-rpo-seconds) MAX_RPO_SECONDS="$2"; shift 2 ;;
    *)
      echo "Unknown argument: $1" >&2
      echo "Usage: $0 [--service NAME]... [--max-rpo-seconds N]" >&2
      exit 1
      ;;
  esac
done

if [[ -f "$GLOBAL_CONFIG" ]]; then
  set -a
  # shellcheck source=/dev/null
  source "$GLOBAL_CONFIG"
  set +a
fi

export XDG_CACHE_HOME="${XDG_CACHE_HOME:-$RESTIC_CACHE_DIR}"
export HOME="${HOME:-/root}"

log()  { echo "[$(date -u +%H:%M:%SZ)] $*"; }
info() { log "INFO  $*"; }
warn() { log "WARN  $*"; }
die()  { log "ERROR $*" >&2; exit 1; }

[[ -x "$RESTORE_SH" ]] || die "restore.sh not found/executable at $RESTORE_SH"

mkdir -p "$DRILL_STATE_DIR"
chmod 750 "$DRILL_STATE_DIR"
# Restored files are copies of live data, so only root may read them. A drill
# killed mid-restore (timeout, reboot) skips its EXIT trap; clear what it left.
mkdir -p "$DRILL_SCRATCH_DIR"
chmod 700 "$DRILL_SCRATCH_DIR"
find "$DRILL_SCRATCH_DIR" -mindepth 1 -maxdepth 1 -name 'restore-drill.*' -exec rm -rf {} +

RUN_STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
REPORT="$DRILL_STATE_DIR/drill-$RUN_STAMP.txt"

resolve_container_name() {
  # The container a service file names, matched exactly: the name itself, or
  # the compose service's first container in the deploy project,
  # deploy-<name>-1. Never a pattern, so that one copy's CONTAINER_NAME can
  # never reach another's container (a-db is not deploy-b-a-db-1).
  local requested="$1" name="" candidate
  local -a names=()
  while IFS= read -r name; do
    [[ -n "$name" ]] && names+=("$name")
  done < <(docker ps -a --format '{{.Names}}')
  for candidate in "$requested" "deploy-$requested-1"; do
    for name in "${names[@]}"; do
      if [[ "$name" == "$candidate" ]]; then
        echo "$name"
        return 0
      fi
    done
  done
  return 1
}

# Select once. Another backup can finish during the drill.
# Prints "<full_id> <age_seconds>" for the latest snapshot with the given tag,
# or "NONE 0" when the repository has no matching snapshot.
latest_snapshot() {
  local tag="$1"
  restic snapshots --json --latest 1 --tag "$tag" 2>/dev/null | python3 -c '
import json, re, sys
from datetime import datetime, timezone

try:
    snaps = json.load(sys.stdin) or []
except ValueError:
    sys.exit(1)
if not snaps:
    print("NONE 0")
    sys.exit(0)
# Restic returns one result per host and path. Keep the database restore
# refusal for ambiguous hosts before passing restore.sh an explicit ID.
if sys.argv[1] == "db" and len({s.get("hostname", "") for s in snaps}) > 1:
    sys.exit(f"the snapshots tagged {sys.argv[2]} come from more than one host")

def timestamp(snap):
    t = re.sub(r"(\.\d{6})\d+", r"\1", snap["time"]).replace("Z", "+00:00")
    return datetime.fromisoformat(t)

snap = max(snaps, key=timestamp)
sid = snap.get("id", "")
if not re.fullmatch("[0-9a-f]{64}", sid):
    sys.exit("invalid snapshot ID")
age = int((datetime.now(timezone.utc) - timestamp(snap)).total_seconds())
print(f"{sid} {age}")
' "$2" "$tag"
}

# Prints the size of the selected snapshot, or nothing when restic cannot
# say (the drill then goes ahead without the check).
restore_size() {
  (restic stats --json --mode restore-size "$1" 2>/dev/null || true) \
    | python3 -c '
import json, sys
try:
    print(int(json.load(sys.stdin)["total_size"]))
except (ValueError, KeyError, TypeError):
    pass
'
}

# Prints the bytes free on the filesystem holding the given directory.
free_bytes() {
  df -Pk "$1" | awk 'NR == 2 { print $4 * 1024 }'
}

format_mb() {
  echo "$(( ($1 + 1048575) / 1048576 )) MB"
}

format_duration() {
  local s="$1"
  printf '%dh%02dm%02ds' $((s / 3600)) $(((s % 3600) / 60)) $((s % 60))
}

# plan_component COPY CONTAINER: the compose service's own name, from
# CONTAINER less the known deploy-<copy>-- prefix and -1 suffix (M1).
plan_component() {
  local copy="$1" c="$2" n
  [[ "$c" == "deploy-$copy--"*-1 ]] || return 1
  n="${c#"deploy-$copy--"}"; n="${n%-1}"
  [[ "$n" =~ ^[a-z](-?[a-z0-9])*$ ]] || return 1
  printf '%s\n' "$n"
}

# plan_container COPY SERVICE CONTAINER: CONTAINER, by its exact name, is the
# one Compose made for the copy's service (H2).
plan_container() {
  local labels
  labels="$(docker inspect --type container -f '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}}' -- "$3" 2>/dev/null)" || return 1
  [[ "$labels" == "deploy $1--$2" ]]
}

# pg_has_db CONTAINER USER DB: DB exists, compared as PostgreSQL stores the
# name, its first 63 bytes. The password is read inside the container. The
# answer is read whole, never piped into grep -q, which under pipefail can end
# the docker client by SIGPIPE and read an existing database as missing.
pg_has_db() {
  local out
  # shellcheck disable=SC2016  # expanded by the container's shell
  out="$(docker exec "$1" sh -c 'PGPASSWORD="${POSTGRES_PASSWORD:-}" exec psql --username "$1" --no-password --dbname template1 --tuples-only --no-align --command "SELECT 1 FROM pg_database WHERE datname = left('"'"'$2'"'"', 63)"' sh "$2" "$3" < /dev/null 2>/dev/null)" || return 1
  [[ "$out" == 1 ]]
}

# A throwaway database's name, never made from the live one's.
drill_db_name() { printf 'drill_%s_%s\n' "$(date -u +%s)" "$$"; }

# What drill_databases found, for the line in the report.
DRILLED=""

# Both file-only services and the @files part of a dump plan restore into
# scratch. A partial backup must fail the same way in both reports.
drill_files() {
  local svc="$1" mode="$2" snapshot="$3" rpo_note="$4"
  local snap_id="${snapshot:0:8}"
  local need free spare
  need="$(restore_size "$snapshot")"
  free="$(free_bytes "$DRILL_SCRATCH_DIR")"
  spare=$(( DRILL_MIN_FREE_MB * 1048576 ))
  if [[ -n "$need" && -n "$free" ]] && (( need + spare > free )); then
    warn "[$svc] Not enough disk for the drill: the restore needs $(format_mb "$need") and $(format_mb "$free") is free, keeping ${DRILL_MIN_FREE_MB} MB spare."
    echo "$svc | mode=$mode | snapshot=$snap_id | $rpo_note | rto=n/a | FAIL (no room: needs $(format_mb "$need"), $(format_mb "$free") free)" >> "$REPORT"
    return 1
  fi
  [[ -n "$need" ]] || warn "[$svc] Could not read the restore size; drilling without the disk-space check."

  info "[$svc] Drilling files-only restore of snapshot $snap_id into $DRILL_SCRATCH_DIR..."
  local scratch
  if ! scratch="$(mktemp -d "$DRILL_SCRATCH_DIR/restore-drill.XXXXXX")"; then
    echo "$svc | mode=$mode | snapshot=$snap_id | $rpo_note | rto=n/a | FAIL (restore error)" >> "$REPORT"
    return 1
  fi
  # shellcheck disable=SC2064  # expand scratch now, not at trap time
  trap "rm -rf -- '$scratch'" EXIT

  if ! restic restore "$snapshot" --target "$scratch" > /dev/null; then
    warn "[$svc] restic restore failed."
    echo "$svc | mode=$mode | snapshot=$snap_id | $rpo_note | rto=n/a | FAIL (restore error)" >> "$REPORT"
    return 1
  fi
  if ! find "$scratch" -type f -print -quit | grep -q .; then
    warn "[$svc] Restored snapshot contains no files."
    echo "$svc | mode=$mode | snapshot=$snap_id | $rpo_note | rto=n/a | FAIL (empty restore)" >> "$REPORT"
    return 1
  fi
  # Check regular files only. Never follow a restored symlink outside the
  # scratch directory. A dangling link in this copy is harmless.
  local bad_dbs
  local base="${SQLITE_STAGING_DIR:-/var/lib/vps-backup/sqlite}"
  if ! bad_dbs="$(python3 - "$scratch" "$base" "$SERVICE_NAME" "$SQLITE_REQUIRED" <<'PY'
import os, sqlite3, stat, sys
from pathlib import Path
scratch, base, service, required = sys.argv[1:]
# A failed backup can contain regular files and even a valid database in
# another folder. Count only the staged copies for this service.
stage = os.path.join(scratch, os.path.realpath(base).lstrip("/"), service)
missing = set(filter(None, required.split(":")))
bad = []

def unreadable(error):
    raise error

for root, _, files in os.walk(scratch, onerror=unreadable):
    for name in files:
        p = os.path.join(root, name)
        # Only databases are staged. A standalone database can itself
        # have a name like ledger-journal.
        if not p.startswith(stage + "/") and name.endswith(("-wal", "-shm", "-journal")):
            continue
        if not stat.S_ISREG(os.lstat(p).st_mode):
            continue
        try:
            with open(p, "rb") as f:
                if f.read(16) != b"SQLite format 3\x00":
                    continue
            c = sqlite3.connect(Path(p).absolute().as_uri() + "?mode=ro", uri=True)
            r = c.execute("PRAGMA integrity_check").fetchone()[0]
            c.close()
            if r != "ok":
                bad.append(os.path.basename(p))
            elif missing:
                missing = {folder for folder in missing if not p.startswith(stage + folder + "/")}
        except Exception:
            bad.append(os.path.basename(p))
if missing:
    bad.append("no SQLite database in " + " ".join(sorted(missing)))
print(" ".join(bad))
PY
)"; then
    echo "$svc | mode=$mode | snapshot=$snap_id | $rpo_note | rto=n/a | FAIL (restore error)" >> "$REPORT"
    return 1
  fi
  if [[ -n "$bad_dbs" ]]; then
    warn "[$svc] Restored SQLite database(s) failed the integrity check: $bad_dbs"
    echo "$svc | mode=$mode | snapshot=$snap_id | $rpo_note | rto=n/a | FAIL (integrity: $bad_dbs)" >> "$REPORT"
    return 1
  fi
  if ! DRILLED="$(drill_databases "$svc" "$snapshot" "$scratch")"; then
    warn "[$svc] ${DRILLED:=The databases could not be put in place}."
    echo "$svc | mode=$mode | snapshot=$snap_id | $rpo_note | rto=n/a | FAIL ($DRILLED)" >> "$REPORT"
    return 1
  fi
}

# drill_databases SVC SNAPSHOT SCRATCH: what a restore does with the SQLite
# databases, beneath SCRATCH/live. When one would not come back whole where the
# app opens it, it prints why, and fails. DRILLED counts them for the report.
drill_databases() {
  local svc="$1" snapshot="$2" scratch="$3" stage found listed copy path held rows tables=0 total=0 n=0
  local volumes="${BACKUP_DOCKER_VOLUMES_DIR:-/var/lib/docker/volumes}" live="$3/live" again="$3/again" db byhand="" why
  local -A place=() counts=() made=()
  local -a files=()
  stage="$(python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "${SQLITE_STAGING_DIR:-/var/lib/vps-backup/sqlite}/$SERVICE_NAME")" || return 1
  listed="$(restic ls --json --recursive "$snapshot" 2> /dev/null)" || { echo "the snapshot could not be listed"; return 1; }
  if ! found="$(python3 -I "$SCRIPT_DIR/sqlite-live.py" find "${volumes%/}" "$BACKUP_PATHS" "$stage" "$svc" "${SQLITE_LIVE:-}" 2>&1 <<< "$listed")"; then
    while IFS= read -r path; do warn "[$svc] $path" >&2; done <<< "$found"
    echo "a restore on the running server would be refused, because it is not certain which database the app opens"
    return 1
  fi
  while IFS=$'\t' LC_ALL=C read -r path copy held _; do
    if [[ "$path" == untouched ]]; then
      warn "[$svc] A restore leaves the database that the app opens, $copy, as it is, because the snapshot holds several copies of it. The newest is $held." >&2
      byhand="database-by-hand=yes "
      continue
    fi
    [[ -z "$path" ]] || { place["$copy"]="$path" made["$path"]="$held"; }
  done <<< "$found"
  mkdir -p "$live" "$again"
  while IFS= LC_ALL=C read -r -d '' held; do
    # The integrity check leaves -wal and -shm files beside a copy.
    if [[ "$held" == *-wal || "$held" == *-shm ]] && [[ -f "${held%-*}" && "$(head -c 15 -- "$held" 2> /dev/null | tr -d '\0')" != "SQLite format 3" ]]; then continue; fi
    files+=("$held")
  done < <(for copy in ${place[@]+"${!place[@]}"}; do [[ -f "$scratch$stage$copy" ]] || printf '%s\0' "$scratch$copy"; done
           [[ ! -d "$scratch$stage" ]] || find "$scratch$stage" -type f -print0)
  for held in ${files[@]+"${files[@]}"}; do
    copy="${held#"$scratch$stage"}"; copy="${copy#"$scratch"}" path="$live${place["$copy"]:-$copy}"
    # As restore.sh does with a database that was backed up as it stood.
    if [[ "$held" != "$scratch$stage"/* ]] && [[ -s "$held-wal" || -s "$held-journal" ]] \
       && ! why="$(python3 -I "$SCRIPT_DIR/sqlite-live.py" fold "$held" 2>&1)"; then
      warn "[$svc] ${why##*$'\n'}" >&2
      echo "the -wal or -journal file of $copy could not be read"
      return 1
    fi
    if ! counts["$path"]="$(python3 -I "$SCRIPT_DIR/sqlite-live.py" counts "$held" 2> /dev/null)"; then echo "$copy could not be read"; return 1; fi
    mkdir -p "$(dirname "$again$stage$path")" && mv -- "$held" "$again$stage$path" || return 1
  done
  [[ ${#counts[@]} -gt 0 ]] || return 0
  if ! found="$(python3 -I "$SCRIPT_DIR/restore-files.py" place "$live${volumes%/}" "$live" "$stage" "$again" "" "$scratch/aside" 2>&1 > /dev/null)"; then
    warn "[$svc] $found" >&2
    echo "the databases could not be put in place"
    return 1
  fi
  for path in "${!counts[@]}"; do
    db="${path#"$live"}"
    if [[ "$(python3 -I "$SCRIPT_DIR/sqlite-live.py" counts "$path" 2> /dev/null)" != "${counts["$path"]}" ]]; then
      echo "$db does not hold the tables and rows of the backup"
      return 1
    fi
    rows="$(python3 -c 'import json, sys; c = json.loads(sys.argv[1]); print(len(c), sum(v or 0 for v in c.values()))' "${counts["$path"]}")"
    info "[$svc] The restored database $db holds ${rows% *} tables and ${rows#* } rows, as the backup does." >&2
    if [[ -n "${made["$db"]:-}" ]]; then
      info "[$svc] $db comes from a copy that the app made at ${made["$db"]} or earlier, so the copy holds nothing that was saved later." >&2
      [[ "${rows#* }" != 0 ]] || warn "[$svc] The copy that would become $db holds no rows. Check that the app still makes its copy." >&2
    fi
    n=$((n + 1)) tables=$((tables + ${rows% *})) total=$((total + ${rows#* }))
  done
  echo "${byhand}databases=$n tables=$tables rows=$total | "
}

# drill_component SVC LABEL MODE TAG ARGS...: one part of a declared copy's
# service, in its own subshell so that its EXIT trap cleans up. MODE is dump
# (ARGS: kind container user database) or scratch (the files, restored into
# a scratch directory).
drill_component() {
  local svc="$1" label="$2" mode="$3" tag="$4"
  shift 4
  local selection snapshot snap_id age rpo_note rpo_fail="" start rto
  if ! selection="$(latest_snapshot "$tag" "$mode")"; then
    echo "$label | mode=$mode | snapshot=n/a | rpo=n/a | rto=n/a | FAIL (restore error)" >> "$REPORT"
    return 1
  fi
  read -r snapshot age <<< "$selection"
  snap_id="${snapshot:0:8}"
  if [[ "$snap_id" == "NONE" ]]; then
    warn "[$label] No snapshot with tag '$tag' found — nothing to drill."
    echo "$label | mode=$mode | snapshot=NONE | rpo=n/a | rto=n/a | FAIL (no snapshot)" >> "$REPORT"
    return 1
  fi
  rpo_note="rpo=$(format_duration "$age")"
  if [[ "$MAX_RPO_SECONDS" -gt 0 && "$age" -gt "$MAX_RPO_SECONDS" ]]; then
    rpo_fail="latest snapshot older than $(format_duration "$MAX_RPO_SECONDS")"
  fi
  start="$(date +%s)"
  if [[ "$mode" == scratch ]]; then
    drill_files "$label" "$mode" "$snapshot" "$rpo_note" || return 1
  else
    local kind="$1" container="$2" user="$3" db="$4" part drill_db
    mode="dump-$kind"
    drill_db="$(drill_db_name)"
    if ! part="$(plan_component "$SERVICE_NAME" "$container")" || ! plan_container "$SERVICE_NAME" "$part" "$container"; then
      echo "$label | mode=$mode | snapshot=$snap_id | $rpo_note | rto=n/a | FAIL (no container $container of $SERVICE_NAME)" >> "$REPORT"
      return 1
    fi
    if pg_has_db "$container" "$user" "$drill_db"; then
      echo "$label | mode=$mode | snapshot=$snap_id | $rpo_note | rto=n/a | FAIL (a database named $drill_db already exists)" >> "$REPORT"
      return 1
    fi
    DRILL_CLEANUP_CONTAINER="$container" DRILL_CLEANUP_DB="$drill_db" DRILL_CLEANUP_USER="$user"
    drop_plan_drill_db() {
      # shellcheck disable=SC2016  # expanded by the container's shell
      docker exec "$DRILL_CLEANUP_CONTAINER" sh -c 'PGPASSWORD="${POSTGRES_PASSWORD:-}" exec psql --username "$1" --no-password --dbname template1 --command "DROP DATABASE IF EXISTS \"$2\";"' sh "$DRILL_CLEANUP_USER" "$DRILL_CLEANUP_DB" < /dev/null > /dev/null 2>&1 || true
    }
    trap drop_plan_drill_db EXIT
    if ! RESTORE_NO_CONFIRM=true "$RESTORE_SH" --service "$svc" --component "$part" --snapshot "$snapshot" \
         --target "$drill_db" --no-files > /dev/null; then
      echo "$label | mode=$mode | snapshot=$snap_id | $rpo_note | rto=n/a | FAIL (restore error)" >> "$REPORT"
      return 1
    fi
    drop_plan_drill_db
    if ! pg_has_db "$container" "$user" "$db"; then
      echo "$label | mode=$mode | snapshot=$snap_id | $rpo_note | rto=n/a | FAIL (the live database $db is gone)" >> "$REPORT"
      return 1
    fi
  fi
  rto="$(( $(date +%s) - start ))"
  if [[ -n "$rpo_fail" ]]; then
    echo "$label | mode=$mode | snapshot=$snap_id | $rpo_note | rto=$(format_duration "$rto") | FAIL ($rpo_fail)" >> "$REPORT"
    return 1
  fi
  info "[$label] Drill passed — RPO $(format_duration "$age"), RTO $(format_duration "$rto")."
  echo "$label | mode=$mode | snapshot=$snap_id | $rpo_note | rto=$(format_duration "$rto") | ${DRILLED}PASS" >> "$REPORT"
}

# drill_plan_service SVC: every part of a declared copy's service.
drill_plan_service() {
  local svc="$1" entry name failed=0 kind container user db
  for entry in ${BACKUP_DUMPS//,/ }; do
    IFS=: read -r kind container user db <<< "$entry"
    if ! name="$(plan_component "$SERVICE_NAME" "$container")"; then
      echo "$svc/? | mode=dump-$kind | snapshot=n/a | rpo=n/a | rto=n/a | FAIL ($container is not one of $SERVICE_NAME's containers)" >> "$REPORT"
      failed=1
      continue
    fi
    ( drill_component "$svc" "$svc/$name" dump "${SERVICE_NAME}-dump-${name}" "$kind" "$container" "$user" "$db" ) || failed=1
  done
  if [[ -n "$BACKUP_PATHS" ]]; then
    ( drill_component "$svc" "$svc/@files" scratch "${SERVICE_NAME}-files" ) || failed=1
  fi
  return "$failed"
}

# ---------------------------------------------------------------------------
# Per-service drill — always invoked in a subshell, so env vars never bleed
# across services, a failure in one service does not abort the rest, and the
# EXIT traps below clean up when the subshell ends however it ends.
# ---------------------------------------------------------------------------

drill_service() {
  local env_file="$1"
  local svc
  svc="$(basename "$env_file" .env)"

  local SERVICE_NAME="" CONTAINER_NAME="" DB_NAME="" DB_USER="" DB_PASSWORD=""
  # shellcheck disable=SC2034  # reset before source to prevent bleed-through
  local RESTIC_REPOSITORY="" RESTIC_PASSWORD="" STDIN_FILENAME="" BACKUP_PATHS=""
  local BACKUP_DUMPS="" SQLITE_REQUIRED="" SQLITE_LIVE=""
  # shellcheck source=/dev/null
  source "$env_file"

  if [[ -n "$BACKUP_DUMPS" ]]; then
    [[ -n "$SERVICE_NAME" && -n "$RESTIC_REPOSITORY" && -n "$RESTIC_PASSWORD" ]] \
      || { warn "[$svc] Incomplete service config — cannot drill."; return 1; }
    export RESTIC_REPOSITORY RESTIC_PASSWORD
    drill_plan_service "$svc"
    return
  fi

  [[ -n "$SERVICE_NAME" && -n "$RESTIC_REPOSITORY" && -n "$RESTIC_PASSWORD" ]] \
    || { warn "[$svc] Incomplete service config — cannot drill."; return 1; }

  export RESTIC_REPOSITORY RESTIC_PASSWORD

  local files_only="false" tag="$SERVICE_NAME"
  if [[ -z "${DB_NAME:-}" ]]; then
    files_only="true"
    tag="${SERVICE_NAME}-files"
  fi

  local selection snapshot snap_id age mode=db
  [[ "$files_only" == true ]] && mode=files
  if ! selection="$(latest_snapshot "$tag" "$mode")"; then
    echo "$svc | mode=$mode | snapshot=n/a | rpo=n/a | rto=n/a | FAIL (restore error)" >> "$REPORT"
    return 1
  fi
  read -r snapshot age <<< "$selection"
  snap_id="${snapshot:0:8}"
  if [[ "$snap_id" == "NONE" ]]; then
    warn "[$svc] No snapshot with tag '$tag' found — nothing to drill."
    echo "$svc | mode=$mode | snapshot=NONE | rpo=n/a | rto=n/a | FAIL (no snapshot)" >> "$REPORT"
    return 1
  fi

  local rpo_note rpo_fail=""
  rpo_note="rpo=$(format_duration "$age")"
  if [[ "$MAX_RPO_SECONDS" -gt 0 && "$age" -gt "$MAX_RPO_SECONDS" ]]; then
    rpo_fail="latest snapshot older than $(format_duration "$MAX_RPO_SECONDS")"
  fi

  local start rto
  start="$(date +%s)"

  if [[ "$files_only" == "true" ]]; then
    drill_files "$svc" "$mode" "$snapshot" "$rpo_note" || return 1
  else
    local container
    if ! container="$(resolve_container_name "$CONTAINER_NAME")"; then
      warn "[$svc] Container '$CONTAINER_NAME' could not be resolved."
      echo "$svc | mode=db | snapshot=$snap_id | $rpo_note | rto=n/a | FAIL (no container)" >> "$REPORT"
      return 1
    fi

    local drill_db
    drill_db="$(drill_db_name)"
    # Subshell-scope copies for the EXIT trap: drill_service's locals are
    # already gone by the time the subshell teardown runs the trap.
    DRILL_CLEANUP_CONTAINER="$container"
    DRILL_CLEANUP_DB="$drill_db"
    DRILL_CLEANUP_USER="$DB_USER"
    DRILL_CLEANUP_PASSWORD="${DB_PASSWORD:-}"
    # shellcheck disable=SC2329  # run by the EXIT trap below
    drop_drill_db() {
      docker exec -e PGPASSWORD="${DRILL_CLEANUP_PASSWORD:-}" "${DRILL_CLEANUP_CONTAINER:-}" \
        psql --username "${DRILL_CLEANUP_USER:-}" --no-password --dbname postgres \
        --command "DROP DATABASE IF EXISTS \"${DRILL_CLEANUP_DB:-}\";" < /dev/null > /dev/null 2>&1 || true
    }
    trap drop_drill_db EXIT

    info "[$svc] Drilling DB restore of snapshot $snap_id into throwaway database '$drill_db'..."

    # The real restore path: restore.sh verifies the restored DB is non-empty.
    if ! RESTORE_NO_CONFIRM=true "$RESTORE_SH" --service "$svc" --snapshot "$snapshot" --target "$drill_db" --no-files > /dev/null; then
      warn "[$svc] restore.sh failed."
      echo "$svc | mode=db | snapshot=$snap_id | $rpo_note | rto=n/a | FAIL (restore error)" >> "$REPORT"
      return 1
    fi
  fi

  rto="$(( $(date +%s) - start ))"

  if [[ -n "$rpo_fail" ]]; then
    warn "[$svc] Restore succeeded but RPO check failed: $rpo_fail."
    echo "$svc | mode=$mode | snapshot=$snap_id | $rpo_note | rto=$(format_duration "$rto") | FAIL ($rpo_fail)" >> "$REPORT"
    return 1
  fi

  info "[$svc] Drill passed — RPO $(format_duration "$age"), RTO $(format_duration "$rto")."
  echo "$svc | mode=$mode | snapshot=$snap_id | $rpo_note | rto=$(format_duration "$rto") | ${DRILLED}PASS" >> "$REPORT"
}

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

main() {
  local service_files=()

  if [[ ${#SERVICE_NAMES[@]} -gt 0 ]]; then
    local name
    for name in "${SERVICE_NAMES[@]}"; do
      local f="$SERVICES_DIR/${name}.env"
      [[ -f "$f" ]] || die "Service config not found: $f"
      service_files+=("$f")
    done
  else
    local f
    for f in "$SERVICES_DIR"/*.env; do
      [[ -f "$f" ]] && service_files+=("$f")
    done
    [[ ${#service_files[@]} -gt 0 ]] || die "No service configs found in $SERVICES_DIR/"
  fi

  {
    echo "Restore drill — $(hostname) — $RUN_STAMP"
    echo "max RPO: $(format_duration "$MAX_RPO_SECONDS") | services: ${#service_files[@]}"
    echo "---"
  } > "$REPORT"

  info "Restore drill started — report: $REPORT"

  local failed=0 env_file=""
  for env_file in "${service_files[@]}"; do
    if ! ( drill_service "$env_file" ); then
      failed=$((failed + 1))
    fi
  done

  {
    echo "---"
    echo "RESULT: $([[ $failed -eq 0 ]] && echo PASS || echo "FAIL ($failed service(s))")"
  } >> "$REPORT"

  ln -sf "$(basename "$REPORT")" "$DRILL_STATE_DIR/latest.txt"
  cat "$REPORT"

  [[ $failed -eq 0 ]] || die "Restore drill failed for $failed service(s) — see $REPORT"
  info "Restore drill complete — all services PASS."
}

main
