#!/usr/bin/env bash
# =============================================================================
# backup.sh — Back up PostgreSQL databases to Restic repositories.
# =============================================================================
#
# USAGE
#   backup.sh [--dry-run] [--verify] [--verify-only] [--service NAME]
#
#   --dry-run         Print every command that would run; make no changes.
#   --verify          After backing up, run `restic check`, apply retention with
#                     (reading CHECK_READ_DATA_SUBSET of the data packs, 5% by default),
#                     prune, and list recent snapshots.
#   --verify-only     Skip backup creation entirely and run verification mode
#                     only (restic check + retention/prune + recent snapshots).
#   --service NAME    Back up only the named service (default: all services).
#
# CONFIGURATION
#   Global config:   $BACKUP_CONFIG_DIR/config.env     (default: /etc/restic/config.env)
#   Per-service:     $BACKUP_CONFIG_DIR/services/*.env  (one file per database)
#
#   See backup/config.env.example and backup/services/service.env.example
#   in your server repo for templates.
#
# GLOBAL CONFIG VARIABLES (config.env)
#   AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, AWS_DEFAULT_REGION
#   KEEP_DAILY (default 7), KEEP_WEEKLY (default 4), KEEP_MONTHLY (default 6)
#   STOPPED_FAMILY_DAYS (default 14): a snapshot family whose newest snapshot
#     is older than this has stopped, and its snapshots older than
#     KEEP_MONTHLY calendar months are forgotten (see expire_stopped_family)
#   DUMP_MEMORY_WARN_PERCENT (default 50): after each database dump, warn
#     (log and vps-notify) when the dump's size is this share or more of the
#     database container's mem_limit; 0 warns whenever the container has a
#     limit, and "off" disables the check (see check_dump_size)
#   ALERT_EMAIL, SMTP_* and NOTIFY_ON_SUCCESS are ignored. Backup alerts go
#   to ntfy only: a failed run exits non-zero, and the OnFailure=notify@ hook
#   on backup.service and backup-verify.service sends the push. The failure
#   summary is written to the journal.
#
# PER-SERVICE VARIABLES (services/NAME.env)
#   SERVICE_NAME      Identifier used in tags and log messages.
#   RESTIC_REPOSITORY Restic repository URL (e.g. s3:s3.amazonaws.com/bucket/svc).
#   RESTIC_PASSWORD   Encryption passphrase for this service's repository.
#
#   DB_NAME           Database name inside the container. Leave empty (or omit)
#                     to mark this service as files-only — the DB-specific
#                     variables below are then ignored and BACKUP_PATHS becomes
#                     required.
#   CONTAINER_NAME    Docker container running PostgreSQL for this service:
#                     the exact container name, or the Compose service name,
#                     whose first container in the deploy project
#                     (deploy-<service>-1) is used. Nothing else matches.
#   DB_USER           PostgreSQL user inside the container.
#   DB_PASSWORD       Password (leave empty for trust/peer auth).
#   STDIN_FILENAME    Filename stored inside the snapshot (e.g. myapp-db.sql).
#
#   BACKUP_PATHS      Colon-separated host paths to back up alongside the database
#                     (e.g. /opt/apps/planka/data:/opt/apps/planka/backgrounds).
#                     Stored as a separate snapshot tagged SERVICE_NAME-files.
#                     Required for files-only services; optional otherwise.
#   BACKUP_EXCLUDE    Colon-separated paths/patterns to exclude from BACKUP_PATHS
#                     (e.g. /srv/data/apps/ha/media:/srv/data/apps/ha/tmp).
#                     Passed as --exclude to restic; supports globs.
#   BACKUP_INTERVAL_HOURS  Back this service up only every N hours (default 1:
#                     every run). A run skips the service while its last
#                     success (/var/lib/vps-backup/success/<service>) is less
#                     than N hours old, give or take 15 minutes, and
#                     vps-job-freshness allows N + 2 hours before alerting.
#                     For services whose data changes rarely but is large.
#                     A Docker volume named *_guard (a sign-in gateway's
#                     restore guard, under BACKUP_DOCKER_VOLUMES_DIR, default
#                     /var/lib/docker/volumes) is never backed up, whatever
#                     BACKUP_PATHS names (docs/gateway-restores.md).
#                     Nor are the volumes behind the server's demonstration
#                     gateway (docs/07-auth.md, "The reset").
#   SQLITE_SNAPSHOT   "true" (default): every SQLite database under BACKUP_PATHS is
#                     copied with SQLite's online backup API into
#                     SQLITE_STAGING_DIR/<service>/<original path> first, and the
#                     snapshot holds that consistent copy instead of the live
#                     .db/-wal/-shm, which restic would read at different moments.
#                     restore.sh moves the copies back. "false" backs up live files.
#                     A database matched by BACKUP_EXCLUDE is not copied. A file
#                     named X-wal, X-shm or X-journal is left out only beside a
#                     database X; any other file is backed up as it stands.
#   BACKUP_FILES_LIMIT  The seconds that the file backup of one service may take
#                     in all, SQLite copies and upload together (default 3180).
#                     A service that takes longer fails, and the next one runs.
#                     restic records what it has uploaded only after about 10
#                     minutes, and later on a slow link, so a first upload that
#                     needs several runs gets further only with about 15 minutes
#                     or more in each. Set it for every service in config.env, or
#                     for one in its own file. A run has 55 minutes for all
#                     services (TimeoutStartSec in backup.service), so a longer
#                     limit has no effect.
#   SQLITE_LIVE       The path on the server of the SQLite database that the app
#                     opens, when BACKUP_PATHS names only a folder in which the
#                     app puts copies of it. A restore puts the copy there too.
#                     Several paths are separated by colons. It is needed only
#                     when nothing else says which file that is, or to say that
#                     the database is left out on purpose.
#   SQLITE_REQUIRED   A declared copy's folders with backup: sqlite, from its
#                     backup.plan: the run fails when one holds no SQLite
#                     database to copy, though its files are still taken.
#   BACKUP_DUMPS      A declared copy's PostgreSQL dumps, from its backup.plan:
#                     a comma-separated list of postgres:container:user:database,
#                     one for each service. Each is dumped on its own, inside
#                     its container, which reads the password there, into its
#                     own snapshot tagged SERVICE_NAME-dump-<name>, where
#                     <name> is the compose service's name. A service file
#                     sets either BACKUP_DUMPS or DB_NAME, never both.
#   OPTIONAL          Set to "true" to skip this service gracefully (default: false).
#                     For DB services: skipped if the container is not running.
#                     For files-only services: skipped if no BACKUP_PATHS exist on disk.
#
# EXIT CODES
#   0   All services backed up successfully.
#   1   One or more steps failed; the summary is in the journal, and the
#       unit's OnFailure hook sends the ntfy push.
#
# LOCAL TESTING
#   BACKUP_CONFIG_DIR=./backup/local-test backup/backup.sh --dry-run
# =============================================================================

set -euo pipefail

# ---------------------------------------------------------------------------
# Arguments
# ---------------------------------------------------------------------------

DRY_RUN=false
VERIFY=false
VERIFY_ONLY=false
FILTER_SERVICE=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)  DRY_RUN=true;  shift ;;
    --verify)   VERIFY=true;   shift ;;
    --verify-only) VERIFY=true; VERIFY_ONLY=true; shift ;;
    --service)  [[ -n "${2:-}" ]] || { echo "--service requires a NAME argument" >&2; exit 1; }
                FILTER_SERVICE="$2"; shift 2 ;;
    *)
      echo "Unknown argument: $1" >&2
      echo "Usage: $0 [--dry-run] [--verify] [--verify-only] [--service NAME]" >&2
      exit 1
      ;;
  esac
done

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

CONFIG_DIR="${BACKUP_CONFIG_DIR:-/etc/restic}"
GLOBAL_CONFIG="$CONFIG_DIR/config.env"
SERVICES_DIR="$CONFIG_DIR/services"
RESTIC_CACHE_DIR="${RESTIC_CACHE_DIR:-/var/cache/restic}"

# Source global config (provides AWS creds and retention defaults).
# When run via systemd the EnvironmentFile directive also loads these, but
# sourcing here makes the script self-contained for manual runs.
if [[ -f "$GLOBAL_CONFIG" ]]; then
  set -a
  # shellcheck source=/dev/null
  source "$GLOBAL_CONFIG"
  set +a
fi

export XDG_CACHE_HOME="${XDG_CACHE_HOME:-$RESTIC_CACHE_DIR}"
export HOME="${HOME:-/root}"

# How long restic waits for a contended repository lock before giving up.
# A reboot can fire the hourly backup and the (missed) weekly verify catch-up
# jobs at the same instant — both timers are Persistent=true — and restic's
# check/prune holds an exclusive lock, so the backup would otherwise fail
# immediately with "repository is already locked". Passed as --retry-lock to
# every lock-taking restic command. Overridable via config.env.
RESTIC_RETRY_LOCK_DURATION="${RESTIC_RETRY_LOCK_DURATION:-5m}"

# The lock a backup run and restore.sh each hold for their whole run, and how
# long a run waits for a restore to finish before it fails.
BACKUP_LOCK="${BACKUP_LOCK:-/run/vps-backup.lock}"
BACKUP_LOCK_WAIT="${BACKUP_LOCK_WAIT:-3300}"

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

TIMESTAMP="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

log()  { echo "[$(date -u +%H:%M:%SZ)] $*"; }
info() { log "INFO  $*"; }
warn() { log "WARN  $*"; }
die()  { log "ERROR $*" >&2; exit 1; }

# restic_pattern PATH: PATH as a restic exclude pattern that matches PATH
# alone, with each of * ? [ ] and \ escaped as restic's pattern syntax asks.
restic_pattern() {
  local s="$1"
  s="${s//\\/\\\\}"
  s="${s//\*/\\*}"
  s="${s//\?/\\?}"
  s="${s//\[/\\[}"
  s="${s//\]/\\]}"
  printf '%s' "$s"
}

# notify_sqlite_warnings SERVICE LIST KIND: LIST holds the databases that
# sqlite-snapshot.py backed up as they stand (KIND names), or that had gone when
# it came to copy them (KIND gone), each followed by a NUL. Each name is sent to
# ntfy once a day for each service; the log keeps every run's warning.
# BACKUP_ALERT_STATE_DIR/<service>.sqlite-<KIND> records, by a SHA-256 of each
# name, the names already sent today.
notify_sqlite_warnings() {
  local service="$1" list="$2" kind="$3" title text names notifier="${BACKUP_NOTIFY:-/usr/local/bin/vps-notify}"
  local state_dir="${BACKUP_ALERT_STATE_DIR:-/var/lib/vps-backup/alerts}"
  [[ -s "$list" ]] || return 0
  if [[ "$kind" == gone ]]; then
    title="A SQLite database is missing from a backup"
    text="The ${service} backup found a SQLite database that had gone when it came to copy it, so this backup does not hold it. If this alert comes every day, find out why the app removes the file."
  else
    title="A SQLite database is backed up as it stands"
    text="The ${service} backup found a SQLite database whose name cannot be copied through SQLite's online backup, so the backup holds the live file, which may be torn if the app was writing to it. Rename the file if the app allows it."
  fi
  warn "[$service] $title."
  "$DRY_RUN" && return 0
  { mkdir -p "$state_dir" && chmod 700 "$state_dir"; } 2> /dev/null || true
  names="$(python3 -I - "$list" "$state_dir/$service.sqlite-$kind" "$(date -u +%Y-%m-%d)" <<'PY'
import hashlib, os, sys
list_path, state_path, today = sys.argv[1:4]
with open(list_path, "rb") as f:
    names = [n for n in f.read().split(b"\0") if n]
sent = set()
try:
    with open(state_path) as f:
        for line in f:
            day, _, digest = line.strip().partition(" ")
            if day == today:
                sent.add(digest)
except OSError:
    pass
new = []
for n in names:
    digest = hashlib.sha256(n).hexdigest()
    if digest not in sent:
        sent.add(digest)
        new.append(n)
# If the state cannot be written, the alert is still sent.
try:
    tmp = state_path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        f.writelines(f"{today} {d}\n" for d in sorted(sent))
    os.replace(tmp, state_path)
except OSError:
    pass
for n in new[:5]:
    print(ascii(os.fsdecode(n)))
if len(new) > 5:
    print(f"and {len(new) - 5} more")
PY
)" || names=""
  [[ -n "$names" ]] || return 0
  if [[ -x "$notifier" ]]; then
    "$notifier" "$title" \
"${text} This alert is sent once a day for each name.
${names}" \
      default warning || true
  fi
  return 0
}

# notify_app_copies LIST PATH...: send one alert for a service when its backup
# holds only a copy that the app makes of its SQLite database (sqlite-live.py).
# LIST holds the databases that were copied. BACKUP_ALERT_STATE_DIR/
# <service>.app-copies records what the alert was sent for. A service that sets
# SQLITE_LIVE has decided this.
notify_app_copies() {
  local list="$1" found copy database text="" state notifier="${BACKUP_NOTIFY:-/usr/local/bin/vps-notify}" volumes="${BACKUP_DOCKER_VOLUMES_DIR:-/var/lib/docker/volumes}"
  shift
  state="${BACKUP_ALERT_STATE_DIR:-/var/lib/vps-backup/alerts}/$SERVICE_NAME.app-copies"
  "$DRY_RUN" && return 0
  found="$(python3 -I "$(dirname "$0")/sqlite-live.py" warn "${volumes%/}" "$(IFS=:; echo "$*")" "${SQLITE_LIVE:-}" "$list" 2> /dev/null)" || return 0
  if [[ -z "$found" ]]; then rm -f -- "$state"; return 0; fi
  while IFS=$'\t' LC_ALL=C read -r copy database; do
    if [[ "$copy" == untouched ]]; then
      text+="The $SERVICE_NAME backup holds several copies that the app makes of $database, the database that the app opens, and nothing says which one to use. A restore puts the copies back, but leaves the database itself as it is, so a person has to put a copy in its place by hand. To back up the database itself, set BACKUP_PATHS to ${database%/*}."
    elif [[ -n "$database" ]]; then
      text+="The $SERVICE_NAME backup holds $copy, a copy that the app makes, and not $database, the database that the app opens. A restore puts the copy in the place of the database, so whatever the app saved after it made the copy is lost. To back up the database itself, set BACKUP_PATHS to ${database%/*}. If the database is left out on purpose, set SQLITE_LIVE to $database, and leave BACKUP_PATHS as it is."
    else
      text+="The $SERVICE_NAME backup holds $copy, which seems to be a copy that the app makes of its database, and nothing says which file the app opens. A restore on this server would be refused, and a rebuild would leave the database to a person. Set BACKUP_PATHS to the folder that holds the database itself, or set SQLITE_LIVE to the file that the app opens."
    fi
    text+=$'\n'
  done <<< "$found"
  # Dated copies have new names every day, which is no reason for a new alert.
  found="$(tr -s '0-9' '[0*]' <<< "$found" | sort -u)"
  if [[ -f "$state" ]] && [[ "$(cat -- "$state" 2> /dev/null)" == "$found" ]]; then return 0; fi
  warn "[$SERVICE_NAME] ${text%$'\n'}"
  [[ -x "$notifier" ]] || return 0
  "$notifier" "A backup holds only an app's own copy of its database" "${text}The settings are in the service file of $SERVICE_NAME (docs/09-recovery.md). This alert is sent once." default warning || return 0
  { mkdir -p "${state%/*}" && chmod 700 "${state%/*}" && printf '%s\n' "$found" > "$state"; } 2> /dev/null || true
}

# in_list WORD ITEM...: whether WORD is one of the ITEMs, compared exactly.
in_list() {
  local w="$1" i
  shift
  for i in "$@"; do [[ "$i" == "$w" ]] && return 0; done
  return 1
}

# ---------------------------------------------------------------------------
# Dry-run wrapper
# ---------------------------------------------------------------------------
# run CMD [ARGS…] executes CMD or prints "DRY-RUN: CMD ARGS" depending on
# --dry-run. Use for commands that make external changes; read-only commands
# (e.g. `restic snapshots`) can be called directly.

run() {
  if "$DRY_RUN"; then
    echo "DRY-RUN: $*"
  else
    "$@"
  fi
}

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
  warn "[$requested] No container is named $requested or deploy-$requested-1."
  return 1
}

# version_docker ARGS: docker, for reading a version only. A Docker that does
# not answer must not hold up the backup, so one call has at most
# VERSION_DOCKER_SECS and all of a run's calls together VERSION_TOTAL_SECS.
# Once a call has timed out, or the total is used up, the rest of the run
# asks no more. The count is in a file, because each service has its own shell.
VERSION_DOCKER_SECS="${VERSION_DOCKER_SECS:-20}"
VERSION_TOTAL_SECS="${VERSION_TOTAL_SECS:-60}"
version_docker() {
  local count="$RUN_STATE_DIR/version.seconds" used=0 limit rc=0 began=$SECONDS
  [[ -f "$count" ]] && used="$(cat "$count" 2>/dev/null)"
  [[ "$used" =~ ^[0-9]+$ ]] || used=0
  limit=$(( VERSION_TOTAL_SECS - used ))
  (( limit > 0 )) || return 1
  (( limit <= VERSION_DOCKER_SECS )) || limit=$VERSION_DOCKER_SECS
  timeout -k 5 "$limit" docker "$@" 2>/dev/null || rc=$?
  used=$(( used + SECONDS - began ))
  if [[ "$rc" == 124 || "$rc" == 137 ]]; then used=$VERSION_TOTAL_SECS; fi
  printf '%s\n' "$used" > "$count"
  return "$rc"
}

# read_version SERVICE: three lines, the container of the app and its version:
#   the container's ID
#   the image the container was made from
#   that image's run.backbar.data label, its data definition
# Each is "unknown" when it cannot be read, and the backup never fails for
# it. The app is the compose service named SERVICE in project deploy.
read_version() {
  local id="" found="" image="" image_id="" data="" started=""
  id="$(version_docker ps -a --no-trunc --quiet \
    --filter label=com.docker.compose.project=deploy \
    --filter "label=com.docker.compose.service=$1" \
    --filter label=com.docker.compose.oneoff=False)" || id=""
  # More than one container: which one made the data is not known.
  if [[ "$id" =~ ^[0-9a-f]{64}$ ]]; then
    found="$(version_docker inspect --type container -f '{{.State.StartedAt}} {{.Image}} {{.Config.Image}}' -- "$id")" || found=""
    read -r started image_id image <<< "$found" || true
    # A container that has never started has made no data (Docker gives the
    # year 1 as its start).
    if [[ ! "$started" =~ ^[0-9]{4}- || "$started" == 0001-* ]]; then image="" image_id=""; fi
  else
    id=unknown
  fi
  # A reference without a digest can name another image tomorrow, so the
  # image's own ID stands in for it.
  [[ "$image" =~ ^[A-Za-z0-9][A-Za-z0-9._/:-]{0,255}@sha256:[0-9a-f]{64}$ ]] || image="$image_id"
  [[ "$image" =~ @sha256:[0-9a-f]{64}$ || "$image" =~ ^sha256:[0-9a-f]{64}$ ]] || image=unknown
  if [[ "$image_id" =~ ^sha256:[0-9a-f]{64}$ ]]; then
    data="$(version_docker image inspect -f '{{index .Config.Labels "run.backbar.data"}}' -- "$image_id")" || data=""
  fi
  [[ "$data" =~ ^sha256:[0-9a-f]{64}$ ]] || data=unknown
  printf '%s\n' "$id" "$image" "$data"
}

# start_version SERVICE FAILURE-ID: reads the version before the copy, keeps
# it for confirm_version, and sets VERSION_ARGS, the two restic tags a restore
# shows beside the backup's time: backbar.image= and backbar.data=.
#
# Retention finds a repository's snapshot families by their tags, and counts
# only tags of letters, digits, dot, underscore and hyphen as a family
# (other_families). The "=" keeps both tags outside that set, so they never
# select a snapshot to keep or to forget. Keep the "=" in any tag added here.
start_version() {
  local seen id image data
  seen="$(read_version "$1")"
  printf '%s\n' "$seen" > "$RUN_STATE_DIR/${2//[^A-Za-z0-9_.:-]/_}.version" || true
  { read -r id; read -r image; read -r data; } <<< "$seen"
  : "$id"
  VERSION_ARGS=(--tag "backbar.image=$image" --tag "backbar.data=$data")
}

# confirm_version ENV-FILE FAILURE-ID: reads the version again after a
# service's last snapshot, whether or not its backup succeeded. If the
# container was replaced during the copy, which version made the data is not
# known, so this run's snapshots are marked unknown. restic writes a new
# snapshot, with a new ID, in place of each; nothing in a run keeps an ID.
confirm_version() {
  local file="$RUN_STATE_DIR/${2//[^A-Za-z0-9_.:-]/_}.version" seen id image data entry part
  local SERVICE_NAME="" RESTIC_REPOSITORY="" RESTIC_PASSWORD="" BACKUP_DUMPS=""
  local left text notifier="${BACKUP_NOTIFY:-/usr/local/bin/vps-notify}"
  local -a which=() change=()
  [[ -f "$file" ]] || return 0
  seen="$(cat "$file")"
  { read -r id; read -r image; read -r data; } <<< "$seen"
  : "$id"
  [[ "$image" != unknown ]] || return 0  # then the data is unknown as well
  # shellcheck source=/dev/null
  source "$1"
  [[ "$(read_version "$SERVICE_NAME")" != "$seen" ]] || return 0
  warn "[$SERVICE_NAME] The app's container was replaced during the backup, or could not be read again, so the backup's version is recorded as unknown."
  export RESTIC_REPOSITORY RESTIC_PASSWORD
  which=(--tag "$SERVICE_NAME,$TIMESTAMP,backbar.image=$image" --tag "$SERVICE_NAME-files,$TIMESTAMP,backbar.image=$image")
  for entry in ${BACKUP_DUMPS//,/ }; do
    part="$(plan_component "$SERVICE_NAME" "$(cut -d: -f2 <<< "$entry")")" || continue
    which+=(--tag "$SERVICE_NAME-dump-$part,$TIMESTAMP,backbar.image=$image")
  done
  change=(--remove "backbar.image=$image" --add backbar.image=unknown)
  [[ "$data" == unknown ]] || change+=(--remove "backbar.data=$data" --add backbar.data=unknown)
  # restic saves the new snapshot first, and exits 0 even when the storage
  # then refuses to delete the old one (an append-only key). Only a second
  # listing shows that nothing still carries the old version.
  if restic tag --retry-lock "$RESTIC_RETRY_LOCK_DURATION" "${which[@]}" "${change[@]}" &&
     left="$(restic snapshots "${which[@]}" --json)" &&
     python3 -c 'import json, sys; sys.exit(bool(json.load(sys.stdin)))' <<< "$left"; then
    return 0
  fi
  text="The backup of $TIMESTAMP is complete, but the app version recorded with it may be wrong, because the app's container was replaced during the backup and the record could not be corrected. Treat the version of that backup as unknown."
  warn "[$SERVICE_NAME] $text"
  if [[ -x "$notifier" ]]; then "$notifier" "Backup of $SERVICE_NAME: version not known" "$text" default warning || true; fi
}

# ---------------------------------------------------------------------------
# Failure summary
# ---------------------------------------------------------------------------

# Backup alerts are ntfy only (owner decision 2026-12-06). The script sends no
# mail, whatever ALERT_EMAIL or SMTP_* the config still sets: it writes the
# summary to the journal, and the unit's OnFailure=notify@ hook pushes the
# failure to ntfy with a pointer to that journal.
log_failure_summary() {
  local subject="$1" body="$2" line
  warn "$subject"
  while IFS= read -r line; do
    warn "  $line"
  done <<<"$body"
}

RESTIC_LAST_OUTPUT=""

# A dump that has grown close to the database container's memory limit is the
# warning sign before pg_dump is killed inside it: an 800 MB dump was
# OOM-killed in a 256 MiB container (2026-09-15) and the first anyone knew was
# a missing backup. Reads the size restic recorded for the stdin file in the
# snapshot just written; a failure to read it is logged and never fails the
# backup.
check_dump_size() {
  # check_dump_size LABEL CONTAINER TAGS STDIN-NAME: TAGS select the snapshot
  # just written, as restic's comma-joined --tag (all must match).
  local service="$1" container="$2" tags="$3" stdin_name="$4" percent="${DUMP_MEMORY_WARN_PERCENT:-50}"
  [[ "$percent" == off ]] && return 0
  [[ "$percent" =~ ^[0-9]+$ ]] || { warn "[$service] DUMP_MEMORY_WARN_PERCENT must be a whole number or off, not '$percent'."; return 0; }
  local limit size
  limit="$(docker inspect -f '{{.HostConfig.Memory}}' "$container" 2>/dev/null || true)"
  [[ "$limit" =~ ^[0-9]+$ ]] && (( limit > 0 )) || return 0
  size="$(restic ls --json --no-lock latest --tag "$tags" 2>/dev/null \
    | STDIN_NAME="$stdin_name" python3 -I -c 'import json, os, sys
name = "/" + os.environ["STDIN_NAME"].lstrip("/")
for line in sys.stdin:
    try:
        n = json.loads(line)
    except ValueError:
        continue
    if n.get("path") == name and n.get("type") == "file":
        print(n.get("size", "")); break' 2>/dev/null || true)"
  if ! [[ "$size" =~ ^[0-9]+$ ]]; then
    info "[$service] The dump size could not be read from the snapshot."
    return 0
  fi
  local size_mib=$(( size / 1048576 )) limit_mib=$(( limit / 1048576 ))
  info "[$service] Dump size ${size_mib} MiB; the database container's mem_limit is ${limit_mib} MiB."
  if (( size * 100 >= limit * percent )); then
    warn "[$service] The dump (${size_mib} MiB) is ${percent}% or more of the database container's mem_limit (${limit_mib} MiB)."
    local notifier="${BACKUP_NOTIFY:-/usr/local/bin/vps-notify}"
    if [[ -x "$notifier" ]] && ! "$DRY_RUN"; then
      "$notifier" "Database dump nearing its container's memory limit" \
"The ${service} dump is ${size_mib} MiB and its database container ${container} has a mem_limit of ${limit_mib} MiB. pg_dump can be killed for exceeding the limit before a dump this size completes. Raise mem_limit in that database's compose file within the data tier, or reduce what the database holds (old rows, large payload columns)." \
        default warning || true
    fi
  fi
  return 0
}

normalise_error_detail() {
  printf '%s' "$1" | tr '\n' ' ' | sed -E 's/[[:space:]]+/ /g; s/^ //; s/ $//'
}

is_lock_contention_output() {
  local output="$1"
  [[ "$output" == *"repo already locked"* || "$output" == *"repository is already locked"* || "$output" == *"unable to create lock in backend"* ]]
}

run_restic_with_lock_retry() {
  local service_name="$1"
  local operation="$2"
  shift 2

  local max_attempts="${RESTIC_LOCK_RETRY_ATTEMPTS:-4}"
  local sleep_seconds="${RESTIC_LOCK_RETRY_INITIAL_DELAY_SEC:-2}"
  local attempt=1
  local output="" exit_code=0

  while true; do
    output="$("$@" 2>&1)" || exit_code=$?
    printf '%s\n' "$output"

    if [[ "${exit_code:-0}" -eq 0 ]]; then
      RESTIC_LAST_OUTPUT="$output"
      return 0
    fi

    if ! is_lock_contention_output "$output" || [[ "$attempt" -ge "$max_attempts" ]]; then
      RESTIC_LAST_OUTPUT="$output"
      return "${exit_code:-1}"
    fi

    warn "[$service_name] ${operation} hit a repository lock; retrying in ${sleep_seconds}s (attempt ${attempt}/${max_attempts})..."
    # Clear STALE locks before retrying: restic unlock only removes locks
    # whose owning process is verifiably gone, so it is safe against live
    # concurrent operations — but without it, a lock orphaned by an unclean
    # interruption mid-backup (power loss, reboot under IO pressure; seen
    # live 2026-07-10) defeats every retry until a human intervenes.
    restic unlock >/dev/null 2>&1 || true
    sleep "$sleep_seconds"
    sleep_seconds=$((sleep_seconds * 2))
    attempt=$((attempt + 1))
    exit_code=0
  done
}

# A snapshot family stops when its service stops producing that tag: DB_NAME
# emptied (a move to SQLite or files-only), BACKUP_PATHS removed, or the
# service's last run long past. restic's keep-daily/weekly/monthly count only
# periods THAT HAVE SNAPSHOTS, so a stopped family's last 7 daily, 4 weekly
# and 6 monthly snapshots stay "the newest" and are kept forever, and any
# retention promise made to the people in that data stops being true.
#
# After the ordinary forget, a family whose newest snapshot is older than
# STOPPED_FAMILY_DAYS (global config, default 14) is treated as stopped, and
# each of its snapshots older than KEEP_MONTHLY calendar months is forgotten,
# the newest included once it is that old. So a stopped family is gone
# KEEP_MONTHLY months after its last snapshot, the same horizon a live family
# gives its oldest monthly. A live family is never touched here, and nothing
# younger than KEEP_MONTHLY months is ever removed, so a backup that has merely
# been failing for a fortnight (vps-job-freshness alerts within hours) loses
# nothing it would otherwise have kept.
# Args: service label, tag, repo, password, B2 id, B2 key, keep_monthly.
expire_stopped_family() {
  local service_name="$1" tag="$2" repo="$3" password="$4"
  local b2_id="${5:-}" b2_key="${6:-}" keep_monthly="${7:-6}"
  local stopped_days="${STOPPED_FAMILY_DAYS:-14}"
  local listing="" plan="" state="" newest="" ids=()

  [[ "$stopped_days" =~ ^[0-9]+$ ]] && (( stopped_days >= 1 )) || stopped_days=14
  [[ "$keep_monthly" =~ ^[0-9]+$ ]] && (( keep_monthly >= 1 )) || keep_monthly=1

  if ! listing="$(RESTIC_REPOSITORY="$repo" RESTIC_PASSWORD="$password" \
      B2_ACCOUNT_ID="$b2_id" B2_ACCOUNT_KEY="$b2_key" \
      restic snapshots --no-lock --json --tag "$tag" 2>"$RUN_STATE_DIR/snapshots.err")"; then
    RESTIC_LAST_OUTPUT="$(cat "$RUN_STATE_DIR/snapshots.err" 2>/dev/null)"
    warn "[$service_name] Could not list the snapshots tagged $tag."
    return 1
  fi

  # Prints "<state> <newest>" on the first line (state: empty, live or
  # stopped), then one snapshot id per line to forget.
  if ! plan="$(printf '%s' "$listing" | python3 -c '
import json, re, sys
from datetime import datetime, timezone, timedelta

stopped_days, months = int(sys.argv[1]), int(sys.argv[2])
snaps = json.load(sys.stdin) or []
if not snaps:
    print("empty -")
    sys.exit(0)

def when(s):
    # Normalise restic RFC3339 nanosecond timestamps for fromisoformat.
    t = re.sub(r"(\.\d{6})\d+", r"\1", s["time"]).replace("Z", "+00:00")
    return datetime.fromisoformat(t).astimezone(timezone.utc)

def months_before(d, n):
    y, m = divmod(d.year * 12 + (d.month - 1) - n, 12)
    m += 1
    days = [31, 29 if (y % 4 == 0 and y % 100 != 0) or y % 400 == 0 else 28,
            31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]
    return d.replace(year=y, month=m, day=min(d.day, days))

now = datetime.now(timezone.utc)
newest = max(when(s) for s in snaps)
if now - newest < timedelta(days=stopped_days):
    print("live", newest.strftime("%Y-%m-%dT%H:%MZ"))
    sys.exit(0)
print("stopped", newest.strftime("%Y-%m-%dT%H:%MZ"))
horizon = months_before(now, months)
for s in snaps:
    if when(s) < horizon:
        print(s["id"])
' "$stopped_days" "$keep_monthly")"; then
    RESTIC_LAST_OUTPUT="$listing"
    warn "[$service_name] Could not read the snapshot list for tag $tag."
    return 1
  fi

  read -r state newest <<< "${plan%%$'\n'*}"
  # A read loop, not mapfile: the integration suite also runs on macOS's bash 3.2.
  local _id
  while IFS= read -r _id; do
    [[ "$_id" =~ ^[0-9a-f]{8,64}$ ]] && ids+=("$_id")
  done < <(printf '%s\n' "$plan" | tail -n +2)

  case "$state" in
    empty|live) return 0 ;;
    stopped) ;;
    *) warn "[$service_name] Unexpected snapshot plan for tag $tag."; return 1 ;;
  esac

  if [[ ${#ids[@]} -eq 0 ]] || [[ -z "${ids[0]:-}" ]]; then
    info "[$service_name] Tag $tag has stopped (newest snapshot $newest); nothing is older than ${keep_monthly} months yet."
    return 0
  fi

  info "[$service_name] Tag $tag has stopped (newest snapshot $newest); forgetting ${#ids[@]} snapshot(s) older than ${keep_monthly} months."
  if [[ "${DRY_RUN:-false}" == "true" ]]; then
    echo "DRY-RUN: restic forget --tag $tag ${ids[*]}"
    return 0
  fi

  if ! RESTIC_REPOSITORY="$repo" RESTIC_PASSWORD="$password" \
      B2_ACCOUNT_ID="$b2_id" B2_ACCOUNT_KEY="$b2_key" \
      run_restic_with_lock_retry "$service_name" "retention" \
      restic forget --retry-lock "$RESTIC_RETRY_LOCK_DURATION" "${ids[@]}"; then
    warn "[$service_name] Forgetting the stopped tag $tag failed."
    return 1
  fi
}

# The snapshot families in a repository that no configured service names: a
# service renamed (its old SERVICE_NAME), or one that shared this repository
# and has since left the configuration. Every snapshot carries its family tag
# and a timestamp tag; the families are the tags that are not timestamps.
# Prints one tag per line, skipping those in the comma-separated list $5.
# Args: service label, repo, password, B2 id, B2 key, handled tags.
other_families() {
  local service_name="$1" repo="$2" password="$3" b2_id="${4:-}" b2_key="${5:-}" handled="${6:-}"
  local listing=""
  if ! listing="$(RESTIC_REPOSITORY="$repo" RESTIC_PASSWORD="$password" \
      B2_ACCOUNT_ID="$b2_id" B2_ACCOUNT_KEY="$b2_key" \
      restic snapshots --no-lock --json 2>"$RUN_STATE_DIR/snapshots.err")"; then
    RESTIC_LAST_OUTPUT="$(cat "$RUN_STATE_DIR/snapshots.err" 2>/dev/null)"
    warn "[$service_name] Could not list the repository's snapshots to find other families."
    return 1
  fi
  printf '%s' "$listing" | python3 -c '
import json, re, sys
handled = {t for t in sys.argv[1].split(",") if t}
stamp = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
# A tag restic accepts on a command line without quoting surprises.
safe = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
tags = set()
for s in json.load(sys.stdin) or []:
    for t in s.get("tags") or []:
        if not stamp.match(t) and t not in handled and safe.match(t):
            tags.add(t)
print("\n".join(sorted(tags)))
' "$handled"
}

apply_retention() {
  local service_name="$1"
  local prune_mode="${2:-false}"
  local repo="$3"
  local password="$4"
  local b2_id="${5:-}"
  local b2_key="${6:-}"
  local keep_daily="${KEEP_DAILY:-7}"
  local keep_weekly="${KEEP_WEEKLY:-4}"
  local keep_monthly="${KEEP_MONTHLY:-6}"
  local -a forget_args=(
    --keep-daily "$keep_daily"
    --keep-weekly "$keep_weekly"
    --keep-monthly "$keep_monthly"
  )

  if [[ "$prune_mode" == "true" ]]; then
    info "[$service_name] Applying retention with prune (daily=$keep_daily, weekly=$keep_weekly, monthly=$keep_monthly)..."
  else
    info "[$service_name] Applying retention (daily=$keep_daily, weekly=$keep_weekly, monthly=$keep_monthly)..."
  fi

  local _b2_id_env="${b2_id:-${B2_ACCOUNT_ID:-}}"
  local _b2_key_env="${b2_key:-${B2_ACCOUNT_KEY:-}}"
  # restic's default grouping is host+paths, so the moment a service's
  # BACKUP_PATHS changes its old snapshots form a group of their own that the
  # keep-* rules never shrink again (a production server, 2026-10-31: July snapshots of
  # a superseded path set still "kept" in October). Group by host only and
  # select each snapshot family by its tag instead: the database dumps carry the
  # service name, the file snapshots carry "<service>-files". The two families
  # keep their own retention, and a path change no longer forks either of them.
  # $service_name may be a comma-joined list when several services share a
  # repository (queue_retention).
  local _label _tag
  for _label in ${service_name//,/ }; do
    for _tag in "$_label" "${_label}-files"; do
      if ! RESTIC_REPOSITORY="$repo" RESTIC_PASSWORD="$password" \
          B2_ACCOUNT_ID="$_b2_id_env" B2_ACCOUNT_KEY="$_b2_key_env" \
          run_restic_with_lock_retry "$service_name" "retention" \
          restic forget --retry-lock "$RESTIC_RETRY_LOCK_DURATION" \
            --group-by host --tag "$_tag" "${forget_args[@]}"; then
        warn "[$service_name] Retention application failed (tag $_tag)."
        return 1
      fi
      if ! expire_stopped_family "$service_name" "$_tag" "$repo" "$password" \
          "$_b2_id_env" "$_b2_key_env" "$keep_monthly"; then
        return 1
      fi
    done
  done

  # A family no configured service names (a renamed service's old tag, or a
  # service that has left a shared repository) gets the same keep-* rules and
  # the same stopped-family expiry, so it ages out instead of staying until
  # someone deletes it by hand. Each family is selected by its own tag, so the
  # rules never reach across families.
  local _handled="" _others=""
  for _label in ${service_name//,/ }; do
    _handled="${_handled},${_label},${_label}-files"
  done
  if ! _others="$(other_families "$service_name" "$repo" "$password" \
      "$_b2_id_env" "$_b2_key_env" "$_handled")"; then
    return 1
  fi
  for _tag in $_others; do
    case "$_tag" in
      *-dump-*) info "[$service_name] Applying the same retention to tag $_tag." ;;
      *) info "[$service_name] Tag $_tag belongs to no configured service; applying the same retention to it." ;;
    esac
    if [[ "${DRY_RUN:-false}" == "true" ]]; then
      echo "DRY-RUN: restic forget --group-by host --tag $_tag ${forget_args[*]}"
      continue
    fi
    if ! RESTIC_REPOSITORY="$repo" RESTIC_PASSWORD="$password" \
        B2_ACCOUNT_ID="$_b2_id_env" B2_ACCOUNT_KEY="$_b2_key_env" \
        run_restic_with_lock_retry "$service_name" "retention" \
        restic forget --retry-lock "$RESTIC_RETRY_LOCK_DURATION" \
          --group-by host --tag "$_tag" "${forget_args[@]}"; then
      warn "[$service_name] Retention application failed (tag $_tag)."
      return 1
    fi
    if ! expire_stopped_family "$service_name" "$_tag" "$repo" "$password" \
        "$_b2_id_env" "$_b2_key_env" "$keep_monthly"; then
      return 1
    fi
  done

  if [[ "$prune_mode" != "true" ]]; then
    info "[$service_name] Retention applied."
    return 0
  fi

  # Prune must run as its own command: `forget --prune` skips the prune phase
  # whenever that forget call removes no snapshots, and the hourly backup's
  # forget has usually already trimmed everything by the time the weekly
  # verify runs — so unreferenced packs accumulate in the repo indefinitely.
  if ! RESTIC_REPOSITORY="$repo" RESTIC_PASSWORD="$password" \
      B2_ACCOUNT_ID="$_b2_id_env" B2_ACCOUNT_KEY="$_b2_key_env" \
      run_restic_with_lock_retry "$service_name" "prune" \
      restic prune --retry-lock "$RESTIC_RETRY_LOCK_DURATION"; then
    warn "[$service_name] Retention prune failed."
    return 1
  fi
  info "[$service_name] Retention prune complete."
}

# ---------------------------------------------------------------------------
# Failure trap
# ---------------------------------------------------------------------------

_SUMMARY_LOGGED=false
RUN_STATE_DIR="$(mktemp -d /tmp/backup-state.XXXXXX)"

cleanup_run_state() {
  rm -rf "$RUN_STATE_DIR"
}

trap cleanup_run_state EXIT

# ---------------------------------------------------------------------------
# The order of the services
# ---------------------------------------------------------------------------
# The services take turns. One that has had its turn goes to the end, whatever
# came of it. When the run is stopped, the next one begins with the service that
# was running, because those before it had used up the time. Only when it was the
# first of the run, and so had all of the time, has it had its turn.
#
# TURNS_FILE holds the names of all services in the order of the next run, one on
# a line. A name is that of the service's file in SERVICES_DIR, which only root
# writes, and never anything that an app sets. Any other line is ignored, and a
# service that has no line goes first, so a missing or damaged file means the
# order of the names. It is saved before the first service starts and after each
# turn, so it is right however the run ends.
TURNS_FILE="${BACKUP_TURNS_FILE:-/var/lib/vps-backup/turns}"
TURNS=()
TURNS_UNSAVED=false
TURNS_WARNING="The order of the services could not be saved in $TURNS_FILE."
RUNNING=""
RUNNING_SINCE=0
WAITING=()
LONGEST=""
LONGEST_SECONDS=-1

read_turns() {  # read_turns NAME...: the names of all the services
  local line name
  local -a saved=()
  TURNS=()
  if [[ -f "$TURNS_FILE" && ! -L "$TURNS_FILE" ]]; then
    while IFS= read -r line; do
      if in_list "$line" "$@" && ! in_list "$line" ${saved[@]+"${saved[@]}"}; then
        saved+=("$line")
      fi
    done < <(head -c 65536 -- "$TURNS_FILE" 2> /dev/null)
  fi
  for name in "$@"; do
    in_list "$name" ${saved[@]+"${saved[@]}"} || TURNS+=("$name")
  done
  TURNS+=(${saved[@]+"${saved[@]}"})
}

had_its_turn() {  # had_its_turn NAME: NAME goes to the end
  local name
  local -a others=()
  for name in "${TURNS[@]}"; do
    [[ "$name" == "$1" ]] || others+=("$name")
  done
  TURNS=(${others[@]+"${others[@]}"} "$1")
  "$DRY_RUN" && return 0
  TURNS_UNSAVED=false
  { mkdir -p "$(dirname "$TURNS_FILE")" && [[ ! -d "$TURNS_FILE" ]] \
      && (umask 077; printf '%s\n' "${TURNS[@]}" > "$RUN_STATE_DIR/turns") \
      && cp -- "$RUN_STATE_DIR/turns" "$TURNS_FILE.new" && mv -f -- "$TURNS_FILE.new" "$TURNS_FILE"; } 2> /dev/null \
    || { TURNS_UNSAVED=true; warn "$TURNS_WARNING"; }
}

turn_ended() {  # keep the longest turn of this run
  local took=$((SECONDS - RUNNING_SINCE))
  if [[ "$took" -gt "$LONGEST_SECONDS" ]]; then
    LONGEST="$RUNNING"; LONGEST_SECONDS=$took
  fi
}

# ---------------------------------------------------------------------------
# The closing lines
# ---------------------------------------------------------------------------
# The last lines of a run that was stopped or that failed. They are kept in
# CLOSING_FILE as well, from which vps-notify-unit puts them first in the alert.
# The file begins with the run's INVOCATION_ID, which systemd sets, so that no
# alert quotes the lines of another run.
CLOSING_FILE="${BACKUP_CLOSING_FILE:-/run/vps-backup.closing}"
TOO_FULL="$RUN_STATE_DIR/too-full"   # a service and its missing MB on each line

disk_too_full_line() {  # disk_too_full_line NAME MB
  printf '%s' "The files of $1 were not backed up, because the server's disk is too full." \
    " Free at least $2 MB on the server, or enlarge the server's disk." \
    " The server tries again at the next backup."
}

closing() {
  warn "$1"
  "$DRY_RUN" || [[ -z "${INVOCATION_ID:-}" ]] || {
    [[ "$(head -c 64 -- "$CLOSING_FILE" | head -n 1)" == "$INVOCATION_ID" ]] || printf '%s\n' "$INVOCATION_ID" > "$CLOSING_FILE"
    printf '%s\n' "$1" >> "$CLOSING_FILE"
  } 2> /dev/null || true
}

# What stands last, and so is never cut from the alert.
end_closing() {
  local name mb
  ! "$TURNS_UNSAVED" || closing "$TURNS_WARNING"
  [[ -f "$TOO_FULL" ]] || return 0
  while IFS=$'\t' read -r name mb; do
    closing "$(disk_too_full_line "$name" "$mb")"
  done < "$TOO_FULL"
}

# staging_disk OPTIONS: what df says about the disk that holds the SQLite copies.
staging_disk() {
  local folder="${SQLITE_STAGING_DIR:-/var/lib/vps-backup/sqlite}"
  while [[ ! -d "$folder" && "$folder" == */* ]]; do folder="${folder%/*}"; done
  df "$1" -- "${folder:-/}" 2> /dev/null
}

# Whether the disk can hold more files. Freeing space does not help one that has
# no free inodes. Some file systems have no fixed number of them, and say 0 of 0.
has_inodes() {
  staging_disk -Pi | awk 'NR == 2 { ok = $2 == 0 || $4 > 0 } END { exit !ok }'
}

# The MB that the disk lacks until 1 GB is free, or nothing.
missing_space() {
  local free
  free="$(staging_disk -Pk | awk 'NR == 2 { print int($4 / 1024) }')"
  [[ "$free" =~ ^[0-9]+$ && "$free" -lt 1024 ]] || return 0
  echo $((1024 - free))
}

# systemd stops the run when its time (TimeoutStartSec) ends.
on_term() {
  trap '' TERM
  [[ -z "$RUNNING" ]] || turn_ended
  closing "The run was stopped${RUNNING:+ while it backed up $RUNNING}."
  [[ -z "$LONGEST" ]] || closing "The service that took the longest was $LONGEST: $LONGEST_SECONDS seconds."
  # main's own list.
  [[ -z "${failed_services[*]-}" ]] || closing "These services had failed before: ${failed_services[*]}"
  [[ -z "${WAITING[*]-}" ]] || closing "These services were not reached: ${WAITING[*]}"
  end_closing
  exit 143
}
trap on_term TERM

record_failure() {
  local failure_id="$1"
  local display_name="$2"
  local phase="$3"
  local snapshot_state="$4"
  local detail="${5:-}"
  local failure_file="$RUN_STATE_DIR/${failure_id//[^A-Za-z0-9_.:-]/_}.failure"

  # A service with several parts (dumps and files) can fail in more than one:
  # each failure is kept, the phases and details joined.
  if [[ -f "$failure_file" ]]; then
    phase="$(grep -m1 '^phase=' "$failure_file" | cut -d= -f2-),$phase"
    detail="$(grep -m1 '^detail=' "$failure_file" | cut -d= -f2-); $detail"
  fi
  {
    printf 'display=%s\n' "$display_name"
    printf 'phase=%s\n' "$phase"
    printf 'snapshot=%s\n' "$snapshot_state"
    printf 'detail=%s\n' "$(normalise_error_detail "$detail")"
  } > "$failure_file"
}

build_failure_body() {
  local journal_unit="$1"
  shift

  local body
  body="$(printf 'Backup FAILED on %s at %s.\n\nMode: %s\n\nFailure details:\n' \
    "$(hostname)" "$TIMESTAMP" "$journal_unit")"

  local failure_id="" failure_file="" display="" phase="" snapshot="" detail=""
  for failure_id in "$@"; do
    failure_file="$RUN_STATE_DIR/${failure_id//[^A-Za-z0-9_.:-]/_}.failure"
    display="$failure_id"
    phase="unknown"
    snapshot="unknown"
    detail=""

    if [[ -f "$failure_file" ]]; then
      display=$(grep -m1 '^display=' "$failure_file" | cut -d= -f2-)
      phase=$(grep -m1 '^phase=' "$failure_file" | cut -d= -f2-)
      snapshot=$(grep -m1 '^snapshot=' "$failure_file" | cut -d= -f2-)
      detail=$(grep -m1 '^detail=' "$failure_file" | cut -d= -f2-)
    fi

    body+=$(printf '  - %s: phase=%s, snapshot=%s\n' "$display" "$phase" "$snapshot")
    if [[ -n "$detail" ]]; then
      body+=$(printf '    detail: %s\n' "$detail")
    fi
  done

  body+=$(printf '\nCheck the system journal:\n  journalctl -u %s -n 100' "$journal_unit")
  printf '%s' "$body"
}

on_error() {
  local exit_code=$?
  local line_no="${1:-unknown}"
  local journal_unit="backup.service"

  if "$VERIFY_ONLY"; then
    journal_unit="backup-verify.service"
  fi

  warn "Backup failed at line $line_no (exit code $exit_code)."

  if ! "$_SUMMARY_LOGGED"; then
    local body
    body="$(printf \
      'Backup FAILED on %s at %s.\n\nScript: %s\nLine:   %s\nExit:   %s\nMode:   %s\n\nCheck the system journal:\n  journalctl -u %s -n 100' \
      "$(hostname)" "$TIMESTAMP" "$0" "$line_no" "$exit_code" "$journal_unit" "$journal_unit")"
    log_failure_summary "[BACKUP FAILED] $(hostname) — $TIMESTAMP" "$body"
    _SUMMARY_LOGGED=true
  fi
}

trap 'on_error $LINENO' ERR

# ---------------------------------------------------------------------------
# Per-service backup
# ---------------------------------------------------------------------------

# The gateway's restore guard volumes: Docker volumes named *_guard under
# BACKUP_DOCKER_VOLUMES_DIR (default /var/lib/docker/volumes). The scaffold's
# check-restore-guard.py refuses a guard volume named otherwise.
guard_volumes_dirs() {  # the volumes directory as written, and its real path when different
  local d="${BACKUP_DOCKER_VOLUMES_DIR:-/var/lib/docker/volumes}" real
  d="${d%/}"
  [[ -n "$d" && "$d" == /* ]] || return 1
  printf '%s\n' "$d"
  real="$(python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$d")" || return 1
  [[ "$real" == "$d" ]] || printf '%s\n' "$real"
}
guard_volume_globs() {  # one restic --exclude pattern per volumes directory
  local d dirs
  dirs="$(guard_volumes_dirs)" || return 1
  while IFS= LC_ALL=C read -r d; do
    printf '%s/*_guard\n' "$d"
    local v
    for v in $(demo_volumes); do printf '%s/%s\n' "$d" "$v"; done
  done <<< "$dirs"
}
# demo_volumes: the volumes behind the server's demonstration gateway, which
# are never backed up (docs/07-auth.md, "The reset"). They say so themselves,
# with the label that render-demo-side.py gives them. A server whose list
# cannot be read still backs up its real data.
demo_volumes() {
  command -v docker >/dev/null || return 0
  docker volume ls --quiet --filter label=vps-scaffold.side=demonstration || warn "The demonstration's volumes could not be listed, so a backup that names one includes it." >&2
}
# in_guard_volume PATH: is PATH a guard volume or inside one? It returns 0 or
# 1, or 2 when a link in PATH cannot be resolved.
in_guard_volume() {
  local d rest cand dirs forms demo
  demo=" $(demo_volumes | tr '\n' ' ')"
  dirs="$(guard_volumes_dirs)" || return 2
  forms="$(python3 -c '
import os, sys
for p in (sys.argv[1], os.path.realpath(sys.argv[1])):
    sys.stdout.buffer.write(os.fsencode(os.path.normpath(p)) + b"\n")
' "$1" 2> /dev/null)" || return 2
  while IFS= LC_ALL=C read -r cand; do
    while IFS= LC_ALL=C read -r d; do
      [[ "$cand" == "$d"/* ]] || continue
      rest="${cand#"$d"/}"
      [[ "${rest%%/*}" == *_guard || "$demo" == *" ${rest%%/*} "* ]] && return 0
    done <<< "$dirs"
  done <<< "$forms"
  return 1
}

# plan_component COPY CONTAINER: the compose service's own name, from
# CONTAINER less the known deploy-<copy>-- prefix and -1 suffix; it fails for
# a container that is not the copy's (#34 review, M1).
plan_component() {
  local copy="$1" c="$2" n
  [[ "$c" == "deploy-$copy--"*-1 ]] || return 1
  n="${c#"deploy-$copy--"}"; n="${n%-1}"
  [[ "$n" =~ ^[a-z](-?[a-z0-9])*$ ]] || return 1
  printf '%s\n' "$n"
}

# plan_container COPY SERVICE CONTAINER: CONTAINER, by its exact name, is the
# one Compose made for the copy's service: project deploy, service
# <copy>--<service>. A declared copy's dump never falls back to a looser
# name, which could reach another copy's container (#34 review, H2).
plan_container() {
  local labels
  labels="$(docker inspect --type container -f '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}}' -- "$3" 2>/dev/null)" || return 1
  [[ "$labels" == "deploy $1--$2" ]]
}

# dump_one LABEL CONTAINER USER DATABASE: one PostgreSQL dump, streamed into
# its own snapshot, tagged LABEL-dump-<name>. pg_dump runs inside the
# database's container and reads the password there, so it never appears on
# a command line on the server. restic's --stdin-from-command saves no
# snapshot when the dump fails, so the previous one stays the latest.
dump_one() {
  local label="$1" container="$2" user="$3" db="$4"
  local name tag file err="$RUN_STATE_DIR/dump.err" resolved="$container" why
  DUMP_FAILURE=""
  if ! name="$(plan_component "$label" "$container")"; then
    DUMP_FAILURE="the container $container is not one of $label's, so its database was not dumped"
    return 1
  fi
  tag="${label}-dump-${name}"
  file="${container}.sql"
  if ! plan_container "$label" "$name" "$container"; then
    DUMP_FAILURE="no container named $container belongs to $label's service $name, so its database was not dumped"
    return 1
  fi
  if [[ "$(docker inspect -f '{{.State.Running}}' -- "$container" 2>/dev/null)" != true ]]; then
    DUMP_FAILURE="the container $container is not running, so its database was not dumped"
    return 1
  fi
  if "$DRY_RUN"; then
    echo "DRY-RUN: restic backup --stdin-from-command --stdin-filename $file --tag $tag -- docker exec $resolved pg_dump $db"
    return 0
  fi
  info "[$label] Dumping $db from $resolved..."
  # shellcheck disable=SC2016  # expanded by the container's shell
  if ! restic backup --stdin-from-command --stdin-filename "$file" \
      --retry-lock "$RESTIC_RETRY_LOCK_DURATION" --tag "$tag" --tag "$TIMESTAMP" \
      ${VERSION_ARGS[@]+"${VERSION_ARGS[@]}"} -- \
      docker exec "$resolved" sh -c 'PGPASSWORD="${POSTGRES_PASSWORD:-}" exec pg_dump --username "$1" --no-password "$2"' sh "$user" "$db" \
      2>"$err"; then
    cat "$err" >&2
    # PostgreSQL's own reason: the last line that is not restic's report of
    # the failed command. restic passes the command's own lines on with a
    # "subprocess docker: " prefix, which is dropped.
    why="$(grep -v '^[[:space:]]*$' "$err" | sed -E 's/^subprocess [^:]*: //' \
      | grep -viE '^(Fatal|error|unable)[: ]|exit (code|status)' | tail -n1)"
    [[ -n "$why" ]] || why="$(grep -v '^[[:space:]]*$' "$err" | tail -n1)"
    [[ -n "$why" ]] || why="neither pg_dump nor restic gave a reason"
    DUMP_FAILURE="the dump of $db from $name failed: $why"
    return 1
  fi
  cat "$err" >&2
  check_dump_size "$label" "$resolved" "$tag,$TIMESTAMP" "$file"
}

# run_dumps: each of a declared copy's PostgreSQL dumps, on its own. A dump
# that fails is recorded and the others still run.
run_dumps() {
  local entry kind container user db failed=0
  for entry in ${BACKUP_DUMPS//,/ }; do
    IFS=: read -r kind container user db <<< "$entry"
    if [[ "$kind" != postgres ]]; then
      DUMP_FAILURE="the dump kind $kind is not one this backup takes"
    elif dump_one "$SERVICE_NAME" "$container" "$user" "$db"; then
      continue
    fi
    warn "[$SERVICE_NAME] $DUMP_FAILURE"
    record_failure "$failure_id" "$SERVICE_NAME" "dump" "previous dump kept" "$DUMP_FAILURE"
    failed=1
  done
  return "$failed"
}

backup_service() {
  local env_file="$1"
  local failure_id="$2"
  local success_file="$RUN_STATE_DIR/${failure_id//[^A-Za-z0-9_.:-]/_}.backed_up"

  # Reset per-service variables before sourcing to prevent bleed-through
  # between services.
  local SERVICE_NAME="" CONTAINER_NAME="" DB_NAME="" DB_USER="" DB_PASSWORD=""
  local RESTIC_REPOSITORY="" RESTIC_PASSWORD="" STDIN_FILENAME="" BACKUP_PATHS="" BACKUP_EXCLUDE=""
  local OPTIONAL="false" BACKUP_INTERVAL_HOURS="" BACKUP_DUMPS="" SQLITE_REQUIRED="" SQLITE_LIVE=""
  local BACKUP_FILES_LIMIT="${BACKUP_FILES_LIMIT:-3180}"
  local RESOLVED_CONTAINER_NAME=""

  # shellcheck source=/dev/null
  source "$env_file"

  # Files-only mode: triggered by an empty (or unset) DB_NAME. Such services
  # skip the database step entirely and only snapshot BACKUP_PATHS. A
  # declared copy's plan lists its dumps in BACKUP_DUMPS instead, and may
  # have no BACKUP_PATHS at all.
  local FILES_ONLY="false" PLAN_DUMPS="false"
  if [[ -z "${DB_NAME:-}" ]]; then
    FILES_ONLY="true"
  fi
  if [[ -n "$BACKUP_DUMPS" ]]; then
    PLAN_DUMPS="true"
    if ! "$FILES_ONLY"; then
      warn "[$env_file] sets both DB_NAME and a plan's BACKUP_DUMPS — skipping this service."
      record_failure "$failure_id" "$(basename "$env_file" .env)" "config" "no snapshot attempted" \
        "the service file sets both a single dump (DB_NAME) and a plan's dumps"
      return 1
    fi
  fi

  # Validate required variables.
  local var missing=0
  local -a required_vars=(SERVICE_NAME RESTIC_REPOSITORY RESTIC_PASSWORD)
  if "$PLAN_DUMPS"; then
    :
  elif "$FILES_ONLY"; then
    required_vars+=(BACKUP_PATHS)
  else
    required_vars+=(CONTAINER_NAME DB_USER STDIN_FILENAME)
  fi
  for var in "${required_vars[@]}"; do
    if [[ -z "${!var:-}" ]]; then
      warn "[$env_file] \$$var is not set — skipping this service."
      missing=1
    fi
  done
  if [[ $missing -ne 0 ]]; then
    record_failure "$failure_id" "$(basename "$env_file" .env)" "config" "no snapshot attempted" \
      "required service configuration is missing"
    return 1
  fi

  # A restore that did not finish has left files from before it and after it
  # side by side, and a backup of them would become the latest one.
  if [[ -e "${RESTORE_UNFINISHED_DIR:-/var/lib/vps-backup/restore-unfinished}/$SERVICE_NAME" ]]; then
    warn "[$SERVICE_NAME] The last restore of '$SERVICE_NAME' did not finish, so it has not been backed up."
    warn "  To finish the restore, run: sudo /opt/backup/restore.sh --service $SERVICE_NAME"
    warn "  To leave the files as they are, run: sudo /opt/backup/restore.sh --service $SERVICE_NAME --give-up"
    record_failure "$failure_id" "$SERVICE_NAME" "restore" "no snapshot attempted" \
      "the last restore of '$SERVICE_NAME' did not finish. Finish it with sudo /opt/backup/restore.sh --service $SERVICE_NAME, or add --give-up to leave the files as they are"
    return 1
  fi

  # A service backed up every N hours is skipped while its last success is
  # recent. 15 minutes of slack keeps the timer's jitter from pushing a due
  # run back a whole cycle.
  if [[ "${BACKUP_INTERVAL_HOURS:-}" =~ ^[0-9]+$ ]] && (( BACKUP_INTERVAL_HOURS > 1 )) \
     && [[ "$DRY_RUN" != "true" ]]; then
    local _stamp="${BACKUP_STAMP_DIR:-/var/lib/vps-backup/success}/$SERVICE_NAME" _last=0
    [[ -f "$_stamp" ]] && _last="$(cat "$_stamp" 2>/dev/null)"
    [[ "$_last" =~ ^[0-9]+$ ]] || _last=0
    if (( $(date -u +%s) - _last < BACKUP_INTERVAL_HOURS * 3600 - 900 )); then
      info "--- Service: $SERVICE_NAME: not due (every ${BACKUP_INTERVAL_HOURS} h) ---"
      return 0
    fi
  fi

  if "$PLAN_DUMPS"; then
    info "--- Service: $SERVICE_NAME (declared copy) ---"
  elif "$FILES_ONLY"; then
    info "--- Service: $SERVICE_NAME (files-only) ---"

    if [[ "$OPTIONAL" == "true" ]]; then
      local -a _opt_paths
      IFS=: LC_ALL=C read -ra _opt_paths <<< "$BACKUP_PATHS"
      local _path any_exist=false
      for _path in "${_opt_paths[@]}"; do
        if [[ -e "$_path" ]]; then
          any_exist=true
          break
        fi
      done
      if ! "$any_exist"; then
        warn "[$SERVICE_NAME] No BACKUP_PATHS exist on disk — skipping (OPTIONAL=true)."
        return 0
      fi
    fi
  else
    if ! RESOLVED_CONTAINER_NAME="$(resolve_container_name "$CONTAINER_NAME")"; then
      if [[ "$OPTIONAL" == "true" ]]; then
        warn "[$SERVICE_NAME] Container '$CONTAINER_NAME' is not available — skipping (OPTIONAL=true)."
        return 0
      fi
      warn "[$SERVICE_NAME] Container '$CONTAINER_NAME' could not be resolved."
      record_failure "$failure_id" "$SERVICE_NAME" "container" "no snapshot attempted" \
        "container '$CONTAINER_NAME' could not be resolved"
      return 1
    fi

    info "--- Service: $SERVICE_NAME ---"

    # If OPTIONAL=true, check container is running before attempting the backup.
    if [[ "$OPTIONAL" == "true" ]]; then
      local running
      running="$(docker inspect --format '{{.State.Running}}' "$RESOLVED_CONTAINER_NAME" 2>/dev/null || echo 'false')"
      if [[ "$running" != "true" ]]; then
        warn "[$SERVICE_NAME] Container '$RESOLVED_CONTAINER_NAME' is not running — skipping (OPTIONAL=true)."
        return 0
      fi
    fi

    info "[$SERVICE_NAME] Backing up ${DB_NAME} from container ${RESOLVED_CONTAINER_NAME}..."
  fi

  if "$DRY_RUN"; then
    if "$PLAN_DUMPS"; then
      run_dumps || true
      [[ -n "${BACKUP_PATHS:-}" ]] && \
        echo "DRY-RUN: restic backup ${BACKUP_PATHS//:/ } --tag ${SERVICE_NAME}-files"
    elif "$FILES_ONLY"; then
      echo "DRY-RUN: restic backup ${BACKUP_PATHS//:/ } --tag ${SERVICE_NAME}-files"
    else
      echo "DRY-RUN: docker exec $RESOLVED_CONTAINER_NAME pg_dump $DB_NAME | restic backup --stdin --stdin-filename $STDIN_FILENAME --tag $SERVICE_NAME"
      [[ -n "${BACKUP_PATHS:-}" ]] && \
        echo "DRY-RUN: restic backup ${BACKUP_PATHS//:/ } --tag ${SERVICE_NAME}-files"
    fi
    return 0
  fi

  # The version that made this backup, on each of its snapshots.
  local -a VERSION_ARGS=()
  start_version "$SERVICE_NAME" "$failure_id"

  # Export per-service restic credentials so all restic calls use them.
  export RESTIC_REPOSITORY RESTIC_PASSWORD

  # Initialise the repository if this is the first run.
  if ! restic snapshots --no-lock &>/dev/null; then
    info "[$SERVICE_NAME] Initialising new Restic repository at ${RESTIC_REPOSITORY}..."
    if ! restic init; then
      warn "[$SERVICE_NAME] Failed to initialise Restic repository."
      record_failure "$failure_id" "$SERVICE_NAME" "repository-init" "no snapshot attempted" \
        "restic init failed"
      return 1
    fi
  fi

  # Dump the database via docker exec directly into restic (no temp file).
  # Using the container's own pg_dump avoids version mismatches.
  if ! "$FILES_ONLY"; then
    if ! docker exec \
        -e PGPASSWORD="${DB_PASSWORD:-}" \
        "$RESOLVED_CONTAINER_NAME" \
        pg_dump \
          --username "$DB_USER" \
          --no-password \
          "$DB_NAME" \
      | restic backup \
          --stdin \
          --stdin-filename "$STDIN_FILENAME" \
          --retry-lock "$RESTIC_RETRY_LOCK_DURATION" \
          --tag "$SERVICE_NAME" \
          --tag "$TIMESTAMP" \
          ${VERSION_ARGS[@]+"${VERSION_ARGS[@]}"}; then
      warn "[$SERVICE_NAME] Database backup failed."
      record_failure "$failure_id" "$SERVICE_NAME" "backup" "snapshot not saved" \
        "database snapshot upload failed"
      return 1
    fi

    info "[$SERVICE_NAME] Backup complete."
    check_dump_size "$SERVICE_NAME" "$RESOLVED_CONTAINER_NAME" "$SERVICE_NAME,$TIMESTAMP" "$STDIN_FILENAME"
  fi

  # A declared copy's dumps, each into its own snapshot. A dump that fails is
  # recorded and the others still run; the service then fails after its
  # files are backed up.
  local dumps_failed=false
  if "$PLAN_DUMPS"; then
    run_dumps || dumps_failed=true
  fi

  # Back up file paths if configured (separate snapshot, tagged SERVICE_NAME-files).
  # For files-only services this is the only snapshot. The retention pass below
  # covers both DB and file snapshots, selecting each family by its tag.
  if [[ -n "${BACKUP_PATHS:-}" ]]; then
    info "[$SERVICE_NAME] Backing up file paths..."
    local -a _paths _excludes=()
    IFS=: LC_ALL=C read -ra _paths <<< "$BACKUP_PATHS"
    # A configured path that is not on disk is a configuration fault, not a
    # partial success: restic would log "does not exist, skipping" and exit 0,
    # and the service would report success for months with that path missing
    # (a production server: the Authelia user list moved directories in July and was
    # silently absent from its repository until 2026-10-31). Fail the service
    # so the run's failure path (the journal summary and the ntfy push)
    # carries it. OPTIONAL services back up the paths that exist, having
    # already passed the any-exist check. The missing ones are left off the
    # command line here, because restic 0.19 and later exit 3 when a path it
    # is given does not exist (restic #4467), which would fail the service.
    local _p _missing=""
    local -a _present=()
    for _p in "${_paths[@]}"; do
      if [[ -e "$_p" ]]; then
        _present+=("$_p")
      else
        _missing="${_missing:+$_missing, }$_p"
      fi
    done
    if [[ -n "$_missing" ]]; then
      if [[ "$OPTIONAL" != "true" ]]; then
        warn "[$SERVICE_NAME] BACKUP_PATHS entry does not exist on disk: $_missing"
        record_failure "$failure_id" "$SERVICE_NAME" "file-backup" \
          "$("$FILES_ONLY" && echo "snapshot not saved" || echo "database snapshot saved")" \
          "configured backup path missing on disk: $_missing"
        return 1
      fi
      if [[ ${#_present[@]} -gt 0 ]]; then
        warn "[$SERVICE_NAME] BACKUP_PATHS entry does not exist on disk, left out (OPTIONAL=true): $_missing"
        _paths=("${_present[@]}")
      fi
    fi
    # The sign-in gateway's restore guard (docs/gateway-restores.md)
    # is never backed up: a guard restored with its database could
    # not tell the restore from the live pair, and every removal made since
    # the backup would come back. Any Docker volume named *_guard is left
    # out, whether BACKUP_PATHS names it, a path inside it, or a directory
    # above it. Its ledger/ leaves the box with the logs instead.
    local _guard_globs
    if ! _guard_globs="$(guard_volume_globs)"; then
      record_failure "$failure_id" "$SERVICE_NAME" "file-backup" \
        "$("$FILES_ONLY" && echo "snapshot not saved" || echo "database snapshot saved")" \
        "could not resolve the Docker volumes directory"
      return 1
    fi
    local -a _kept=()
    local _gp _in
    for _gp in "${_paths[@]}"; do
      _in=0; in_guard_volume "$_gp" || _in=$?
      if [[ $_in -eq 2 ]]; then
        record_failure "$failure_id" "$SERVICE_NAME" "file-backup" \
          "$("$FILES_ONLY" && echo "snapshot not saved" || echo "database snapshot saved")" \
          "could not resolve the links in $_gp"
        return 1
      elif [[ $_in -eq 0 ]]; then
        warn "[$SERVICE_NAME] BACKUP_PATHS names $_gp, inside a gateway's restore guard or a demonstration's volume, which is never backed up; leaving it out."
      else
        _kept+=("$_gp")
      fi
    done
    if [[ ${#_kept[@]} -eq 0 ]]; then
      warn "[$SERVICE_NAME] Every BACKUP_PATHS entry is inside a restore guard or a demonstration's volume, so there is nothing to back up."
      record_failure "$failure_id" "$SERVICE_NAME" "file-backup" \
        "$("$FILES_ONLY" && echo "snapshot not saved" || echo "database snapshot saved")" \
        "every backup path is inside a restore guard or a demonstration's volume, which is never backed up"
      return 1
    fi
    _paths=("${_kept[@]}")
    while IFS= LC_ALL=C read -r _gp; do
      [[ -n "$_gp" ]] && _excludes+=(--exclude "$_gp")
    done <<< "$_guard_globs"
    if [[ -n "${BACKUP_EXCLUDE:-}" ]]; then
      local _exc
      while IFS= LC_ALL=C read -r -d: _exc || [[ -n "$_exc" ]]; do
        _excludes+=(--exclude "$_exc")
      done <<< "${BACKUP_EXCLUDE}:"
    fi
    local files_phase="file-backup"
    local files_snapshot_state="database snapshot saved"
    if "$FILES_ONLY"; then
      files_snapshot_state="snapshot not saved"
    fi
    # One limit for the copies and the upload together.
    local _began=$SECONDS _left _late="" _short _rc
    reached_limit() {  # reached_limit STATUS: whether timeout ended the command
      [[ "$1" -eq 124 || ( "$1" -eq 137 && $((SECONDS - _began)) -ge "$BACKUP_FILES_LIMIT" ) ]] || return 1
      _late=" at its limit of $BACKUP_FILES_LIMIT seconds"
    }
    if [[ ! "$BACKUP_FILES_LIMIT" =~ ^[1-9][0-9]{0,6}$ ]]; then
      warn "[$SERVICE_NAME] BACKUP_FILES_LIMIT is not a number of seconds, so 3180 is used."
      BACKUP_FILES_LIMIT=3180
    fi
    # Consistent copies of any SQLite databases (2026-11-04 review): the live
    # files are left out and the staged copies backed up in their place.
    local _stage="" _db _list
    local -a _dbs=() _copied=()
    if [[ "${SQLITE_SNAPSHOT:-true}" == "true" ]]; then
      _stage="${SQLITE_STAGING_DIR:-/var/lib/vps-backup/sqlite}/${SERVICE_NAME}"
      rm -rf -- "$_stage"
      # Checked by hand: this function runs where errexit is suspended, and an
      # empty staging path once made the helper copy the databases into the
      # current directory (2026-12-04: a test run left one inside the repo).
      # The real path: a staging path through a symlink would be restored as
      # a directory in place of the link.
      local _said=""
      if ! _said="$(LC_ALL=C mkdir -p "$_stage" 2>&1)" || ! chmod 0700 "$(dirname "$_stage")" "$_stage" \
         || ! _stage="$(cd "$_stage" && pwd -P)" || [[ -z "$_stage" || "$_stage" == / ]]; then
        warn "[$SERVICE_NAME] The SQLite staging directory could not be prepared.${_said:+ $_said}"
        if [[ "$_said" == *"No space left on device"* ]]; then
          _short="$(missing_space)"
          [[ -z "$_short" ]] || ! has_inodes || printf '%s\t%s\n' "$SERVICE_NAME" "$_short" >> "$TOO_FULL"
        fi
        record_failure "$failure_id" "$SERVICE_NAME" "$files_phase" "$files_snapshot_state" \
          "SQLite staging directory unavailable"
        return 1
      fi
      # The helper prints each database's path followed by a NUL: a file
      # name may hold a line break, and read line by line one name could
      # become two, the second a pattern such as * that leaves every folder
      # out of the snapshot.
      _list="$RUN_STATE_DIR/sqlite.list"
      local _helper_err="$RUN_STATE_DIR/sqlite.err" _odd="$RUN_STATE_DIR/sqlite.odd" _gone="$RUN_STATE_DIR/sqlite.gone" _space="$RUN_STATE_DIR/sqlite.space"
      _rc=0
      rm -f -- "$_odd" "$_gone" "$_space"
      "$(dirname "$0")/with-limit" 30 "$BACKUP_FILES_LIMIT" env -i PATH="$PATH" SQLITE_SNAPSHOT_ODD_LIST="$_odd" SQLITE_SNAPSHOT_GONE_LIST="$_gone" SQLITE_SNAPSHOT_SPACE_FILE="$_space" SQLITE_SNAPSHOT_EXCLUDE="${BACKUP_EXCLUDE:-}${BACKUP_EXCLUDE:+:}$(tr '\n' ':' <<< "$_guard_globs")" \
        python3 -I "${SQLITE_SNAPSHOT_HELPER:-$(dirname "$0")/sqlite-snapshot.py}" "$_stage" "${_paths[@]}" > "$_list" 2> "$_helper_err" || _rc=$?
      # The helper's messages stay in the log, and a database it backs up as
      # it stands (an unusual name) is also sent as an alert, once a day.
      cat -- "$_helper_err" >&2
      notify_sqlite_warnings "$SERVICE_NAME" "$_odd" names
      notify_sqlite_warnings "$SERVICE_NAME" "$_gone" gone
      rm -f -- "$_helper_err" "$_odd" "$_gone"
      if [[ "$_rc" -ne 0 ]]; then
        # The helper says how much space is missing in a file of its own.
        _short="$(head -c 20 -- "$_space" 2> /dev/null || true)"
        if reached_limit "$_rc"; then
          :
        elif [[ "$_rc" -eq 3 ]]; then
          _late=": opening the databases took too long"
        elif [[ "$_short" =~ ^[0-9]+$ ]] && has_inodes; then
          _late=": the disk needs $_short MB more free space"
          printf '%s\t%s\n' "$SERVICE_NAME" "$_short" >> "$TOO_FULL"
        fi
        warn "[$SERVICE_NAME] A consistent SQLite copy failed$_late."
        record_failure "$failure_id" "$SERVICE_NAME" "$files_phase" "$files_snapshot_state" \
          "consistent SQLite copy failed$_late"
        rm -rf -- "$_stage"
        return 1
      fi
      # read has LC_ALL=C, for itself alone, so that it takes each name as bytes.
      while IFS= LC_ALL=C read -r -d '' _db; do
        _dbs+=("$_db")
        # One that has gone is listed, to be left out, but has no copy.
        [[ -f "$_stage$_db" ]] && _copied+=("$_db")
      done < "$_list"
      notify_app_copies "$_list" "${_paths[@]}"
      rm -f -- "$_list"
      if [[ ${#_dbs[@]} -gt 0 ]]; then
        local _pat
        for _db in "${_dbs[@]}"; do
          # restic reads an exclude as a pattern, so a name's * ? [ ] and \
          # are escaped: a database named * must leave out itself, not its
          # whole folder.
          _pat="$(restic_pattern "$_db")"
          _excludes+=(--exclude "$_pat" --exclude "$_pat-wal" --exclude "$_pat-shm" --exclude "$_pat-journal")
        done
        # restic 0.19 and later never apply an exclude to a path named on the
        # command line (restic #5767), so a database named in BACKUP_PATHS
        # itself is taken off the line; its staged copy stands in for it.
        local -a _kept=()
        for _p in "${_paths[@]}"; do
          if [[ -f "$_p" ]] && in_list "$_p" "${_dbs[@]}"; then
            continue
          fi
          _kept+=("$_p")
        done
        _paths=(${_kept[@]+"${_kept[@]}"})
        _paths+=("$_stage")
        info "[$SERVICE_NAME] Consistent copies of ${#_copied[@]} SQLite database(s) staged."
      fi
    fi
    _left=$((BACKUP_FILES_LIMIT - (SECONDS - _began)))
    [[ "$_left" -gt 0 ]] || _left=1
    _rc=0
    # ${arr[@]+...} keeps the empty-excludes expansion legal under set -u on
    # bash 3.2 (macOS), where a bare "${arr[@]}" on an empty array is fatal.
    "$(dirname "$0")/with-limit" 30 "$_left" restic backup \
      "${_paths[@]}" \
      ${_excludes[@]+"${_excludes[@]}"} \
      --retry-lock "$RESTIC_RETRY_LOCK_DURATION" \
      --tag "${SERVICE_NAME}-files" \
      --tag "$TIMESTAMP" \
      ${VERSION_ARGS[@]+"${VERSION_ARGS[@]}"} || _rc=$?
    if [[ "$_rc" -ne 0 ]]; then
      reached_limit "$_rc" || true
      warn "[$SERVICE_NAME] File backup failed$_late."
      record_failure "$failure_id" "$SERVICE_NAME" "$files_phase" "$files_snapshot_state" \
        "file snapshot upload failed$_late"
      [[ -n "$_stage" ]] && rm -rf -- "$_stage"
      return 1
    fi
    [[ -n "$_stage" ]] && rm -rf -- "$_stage"
    info "[$SERVICE_NAME] File backup complete."
    # backup: sqlite (r17 A2.2): a folder that held no SQLite database to
    # copy fails the night, though its files were still taken.
    local _req _found _missing=()
    for _req in ${SQLITE_REQUIRED//:/ }; do
      _found=false
      for _db in ${_copied[@]+"${_copied[@]}"}; do
        [[ "$_db" == "$_req"/* ]] && _found=true
      done
      "$_found" || _missing+=("$_req")
    done
    if [[ ${#_missing[@]} -gt 0 && "$DRY_RUN" != "true" ]]; then
      warn "[$SERVICE_NAME] backup: sqlite found no SQLite database to copy in ${_missing[*]}."
      record_failure "$failure_id" "$SERVICE_NAME" "$files_phase" "file snapshot saved" \
        "no SQLite database in ${_missing[*]}"
      return 1
    fi
  fi
  "$dumps_failed" && return 1

  : > "$success_file"
  # A lasting record of this service's last success, read by
  # vps-job-freshness, which alerts when a backup silently stops.
  if [[ "$DRY_RUN" != "true" ]]; then
    local stamps="${BACKUP_STAMP_DIR:-/var/lib/vps-backup/success}"
    if mkdir -p "$stamps" 2>/dev/null; then
      date -u +%s > "$stamps/$SERVICE_NAME" 2>/dev/null || true
    fi
  fi
}

# ---------------------------------------------------------------------------
# Optional post-backup verification
# ---------------------------------------------------------------------------

verify_service() {
  local env_file="$1"
  local failure_id="$2"
  local success_file="$RUN_STATE_DIR/${failure_id//[^A-Za-z0-9_.:-]/_}.verified"

  local SERVICE_NAME="" RESTIC_REPOSITORY="" RESTIC_PASSWORD=""
  local CONTAINER_NAME="" DB_NAME="" DB_USER="" DB_PASSWORD=""
  local STDIN_FILENAME="" OPTIONAL="false"
  # shellcheck source=/dev/null
  source "$env_file"

  export RESTIC_REPOSITORY RESTIC_PASSWORD

  info "[$SERVICE_NAME] Verifying repository integrity..."
  # CHECK_READ_DATA_SUBSET (config.env, e.g. "10%") makes the check read a sample of
  # the data packs, not just metadata, so silent blob corruption is caught before a
  # restore needs it.
  local check_args=()
  # Default 5% (2026-11-04 review: unset, the weekly check read metadata
  # only). "none" keeps the metadata-only check.
  local subset="${CHECK_READ_DATA_SUBSET:-5%}"
  if [[ -n "$subset" && "$subset" != "none" ]]; then
    check_args+=("--read-data-subset=${subset}")
  fi
  # ${arr[@]+...}: an empty array is fatal under set -u on bash 3.2 (macOS),
  # which is where the integration suite is run by hand.
  if ! run restic check --retry-lock "$RESTIC_RETRY_LOCK_DURATION" ${check_args[@]+"${check_args[@]}"}; then
    warn "[$SERVICE_NAME] Repository verification failed."
    record_failure "$failure_id" "$SERVICE_NAME [verify]" "verify" "no backup attempted" \
      "restic check failed"
    return 1
  fi
  info "[$SERVICE_NAME] Repository OK."

  info "[$SERVICE_NAME] Recent snapshots:"
  if ! restic snapshots --latest 5; then
    warn "[$SERVICE_NAME] Failed to list recent snapshots."
    record_failure "$failure_id" "$SERVICE_NAME [verify]" "snapshot-list" "no backup attempted" \
      "failed to list recent snapshots"
    return 1
  fi

  : > "$success_file"
}

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

main() {
  local journal_unit="backup.service"
  local run_mode_label="backup"

  if "$VERIFY_ONLY"; then
    journal_unit="backup-verify.service"
    run_mode_label="verify-only"
  elif "$VERIFY"; then
    run_mode_label="backup+verify"
  fi

  info "================================================================="
  info "Backup started — $TIMESTAMP"
  "$DRY_RUN" && info "(dry-run mode — no changes will be made)"
  info "Mode: $run_mode_label"
  info "Config: $CONFIG_DIR"
  info "================================================================="

  # The backup lock, which restore.sh also takes, so that no backup runs
  # while a database or folder is being restored and a half-restored copy
  # never becomes the latest snapshot (#34 review, M3). The kernel releases
  # it when the job ends or dies.
  if ! "$DRY_RUN"; then
    if command -v flock > /dev/null 2>&1; then
      exec 9>> "$BACKUP_LOCK" || die "The backup lock $BACKUP_LOCK cannot be opened."
      if ! flock -n 9; then
        info "A restore holds $BACKUP_LOCK; waiting up to ${BACKUP_LOCK_WAIT}s for it to finish..."
        flock -w "$BACKUP_LOCK_WAIT" 9 \
          || die "A restore has held $BACKUP_LOCK for ${BACKUP_LOCK_WAIT}s, so this run backed nothing up."
      fi
      # No restore runs now, so a copy that restic was writing for one that
      # was killed is of no use.
      rm -rf -- "${RESTORE_STAGING_DIR:-/var/lib/vps-backup/restore-staging}"
    else
      warn "flock is not installed, so this run does not hold the backup lock."
    fi
  fi

  # Collect service env files.
  local service_files=()

  if [[ -n "$FILTER_SERVICE" ]]; then
    local target="$SERVICES_DIR/${FILTER_SERVICE}.env"
    [[ -f "$target" ]] || die "Service config not found: $target"
    service_files=("$target")
  else
    # Glob — the [[ -f ]] guard handles the no-match case on all bash versions.
    for f in "$SERVICES_DIR"/*.env; do
      [[ -f "$f" ]] && service_files+=("$f")
    done
    [[ ${#service_files[@]} -gt 0 ]] || die "No service configs found in $SERVICES_DIR/"
  fi

  # In the order of their turns.
  local -a names=()
  local f name
  for f in "$SERVICES_DIR"/*.env; do
    [[ -f "$f" ]] && names+=("$(basename "$f" .env)")
  done
  read_turns "${names[@]}"
  if [[ -z "$FILTER_SERVICE" ]]; then
    service_files=()
    for name in "${TURNS[@]}"; do service_files+=("$SERVICES_DIR/$name.env"); done
    info "The order of this run: ${TURNS[*]}"
  fi

  info "Services to back up: ${#service_files[@]}"

  # Run each service in a subshell so a failure in one does not abort the
  # others. Failures are accumulated and reported together at the end.
  local failed_services=()
  local failed_failure_ids=()
  local retention_labels=()
  local retention_repos=()
  local retention_passwords=()
  local retention_b2_ids=()
  local retention_b2_keys=()
  local env_file="" failure_label="" failure_id=""

  queue_retention() {
    local label="$1"
    local repo="$2"
    local password="$3"
    local b2_id="${4:-}"
    local b2_key="${5:-}"
    local idx=0

    for idx in "${!retention_repos[@]}"; do
      if [[ "${retention_repos[$idx]}" == "$repo" && "${retention_passwords[$idx]}" == "$password" ]]; then
        case ",${retention_labels[$idx]}," in
          *",$label,"*) ;;
          *) retention_labels[idx]="${retention_labels[$idx]},$label" ;;
        esac
        return 0
      fi
    done

    retention_labels+=("$label")
    retention_repos+=("$repo")
    retention_passwords+=("$password")
    retention_b2_ids+=("$b2_id")
    retention_b2_keys+=("$b2_key")
  }

  if ! "$VERIFY_ONLY"; then
    WAITING=()
    for env_file in "${service_files[@]}"; do WAITING+=("$(basename "$env_file" .env)"); done
    for env_file in "${service_files[@]}"; do
      failure_label="$(basename "$env_file" .env)"
      failure_id="backup:${failure_label}"
      local backed_up=true
      WAITING=(${WAITING[@]+"${WAITING[@]:1}"})
      RUNNING="$failure_label" RUNNING_SINCE=$SECONDS
      # The first has the whole run, so this is its turn even if it is stopped.
      [[ "$env_file" != "${service_files[0]}" ]] || had_its_turn "$failure_label"
      ( backup_service "$env_file" "$failure_id" ) || backed_up=false
      had_its_turn "$failure_label"
      turn_ended
      RUNNING=""
      ( confirm_version "$env_file" "$failure_id" ) || true
      if ! "$backed_up"; then
        failed_services+=("$failure_label")
        failed_failure_ids+=("$failure_id")
        continue
      fi

      if [[ ! -f "$RUN_STATE_DIR/${failure_id//[^A-Za-z0-9_.:-]/_}.backed_up" ]]; then
        continue
      fi

      local SERVICE_NAME="" RESTIC_REPOSITORY="" RESTIC_PASSWORD=""
      local _saved_b2_id="${B2_ACCOUNT_ID:-}" _saved_b2_key="${B2_ACCOUNT_KEY:-}"
      # shellcheck source=/dev/null
      source "$env_file"
      local _svc_b2_id="${B2_ACCOUNT_ID:-}" _svc_b2_key="${B2_ACCOUNT_KEY:-}"
      B2_ACCOUNT_ID="$_saved_b2_id" B2_ACCOUNT_KEY="$_saved_b2_key"
      queue_retention "$SERVICE_NAME" "$RESTIC_REPOSITORY" "$RESTIC_PASSWORD" "$_svc_b2_id" "$_svc_b2_key"
    done

    local idx=0
    for idx in "${!retention_repos[@]}"; do
      if ! apply_retention "${retention_labels[$idx]}" "false" "${retention_repos[$idx]}" "${retention_passwords[$idx]}" "${retention_b2_ids[$idx]}" "${retention_b2_keys[$idx]}"; then
        failure_label="${retention_labels[$idx]}"
        failure_id="retention:${failure_label}"
        failed_services+=("$failure_label")
        failed_failure_ids+=("$failure_id")
        record_failure "$failure_id" "$failure_label" "retention" "snapshot saved" "$RESTIC_LAST_OUTPUT"
      fi
    done
  fi

  if "$VERIFY"; then
    info "================================================================="
    if "$VERIFY_ONLY"; then
      info "Running verification-only pass..."
    else
      info "Running post-backup verification..."
    fi
    retention_labels=()
    retention_repos=()
    retention_passwords=()
    retention_b2_ids=()
    retention_b2_keys=()
    for env_file in "${service_files[@]}"; do
      failure_label="$(basename "$env_file" .env)"
      failure_id="verify:${failure_label}"
      if ! ( verify_service "$env_file" "$failure_id" ); then
        failed_services+=("${failure_label} [verify]")
        failed_failure_ids+=("$failure_id")
        continue
      fi

      if [[ ! -f "$RUN_STATE_DIR/${failure_id//[^A-Za-z0-9_.:-]/_}.verified" ]]; then
        continue
      fi

      local SERVICE_NAME="" RESTIC_REPOSITORY="" RESTIC_PASSWORD=""
      local _saved_b2_id="${B2_ACCOUNT_ID:-}" _saved_b2_key="${B2_ACCOUNT_KEY:-}"
      # shellcheck source=/dev/null
      source "$env_file"
      local _svc_b2_id="${B2_ACCOUNT_ID:-}" _svc_b2_key="${B2_ACCOUNT_KEY:-}"
      B2_ACCOUNT_ID="$_saved_b2_id" B2_ACCOUNT_KEY="$_saved_b2_key"
      queue_retention "$SERVICE_NAME" "$RESTIC_REPOSITORY" "$RESTIC_PASSWORD" "$_svc_b2_id" "$_svc_b2_key"
    done

    local idx=0
    for idx in "${!retention_repos[@]}"; do
      if ! apply_retention "${retention_labels[$idx]}" "true" "${retention_repos[$idx]}" "${retention_passwords[$idx]}" "${retention_b2_ids[$idx]}" "${retention_b2_keys[$idx]}"; then
        failure_label="${retention_labels[$idx]}"
        failure_id="verify-retention:${failure_label}"
        failed_services+=("${failure_label} [verify]")
        failed_failure_ids+=("$failure_id")
        record_failure "$failure_id" "${failure_label} [verify]" "retention-prune" "no backup attempted" "$RESTIC_LAST_OUTPUT"
      fi
    done
  fi

  if [[ ${#failed_services[@]} -gt 0 ]]; then
    warn "================================================================="
    warn "The following services failed:"
    for svc in "${failed_services[@]}"; do
      warn "  - $svc"
    done
    warn "================================================================="
    local body
    body="$(build_failure_body "$journal_unit" "${failed_failure_ids[@]}")"
    _SUMMARY_LOGGED=true
    log_failure_summary "[BACKUP FAILED] $(hostname) — $TIMESTAMP" "$body"
    closing "These services failed: ${failed_services[*]}"
    end_closing
    exit 1
  fi

  info "================================================================="
  info "All services backed up successfully."
  info "================================================================="
}

main
