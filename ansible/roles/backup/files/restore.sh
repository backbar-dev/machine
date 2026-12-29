#!/usr/bin/env bash
# =============================================================================
# restore.sh — Restore one or more services from Restic snapshots.
# =============================================================================
#
# USAGE
#   restore.sh [--service NAME]... [OPTIONS]
#
#   --service NAME   Service to restore. Can be repeated. Omit to restore ALL
#                    services (disaster-recovery mode).
#   --snapshot ID    Restic snapshot ID for a database or an explicit @files component (default: latest).
#                    Only valid when restoring a single service.
#   --target DB      Restore the database into this name instead of the live
#                    database. A different target restores only the database.
#                    Only valid when restoring a single service.
#   --list           List available snapshots for a service and exit.
#                    Requires exactly one --service.
#   --json           With --list: print restic's own list of the snapshots of
#                    the service's folders, for vps-app-restore.
#   --stage          For vps-app-restore, with --component @files and a full
#                    snapshot ID: read the snapshot into the private folder,
#                    check it, and stop there. The apps go on.
#   --staged         Restore what --stage has read, without the repository.
#   --dry-run        Print commands without executing.
#   --component NAME Select a PostgreSQL dump by its Compose service name
#                    (such as db), or @files for the plan's folders.
#                    A plan with only files needs an explicit snapshot ID
#                    and a required SQLite folder to use @files.
#   --host NAME      Limit a dump or explicit file ID to host NAME. Needed when
#                    a dump's family holds snapshots from more than one host,
#                    as after a rebuild, so that latest is never another
#                    server's.
#   --no-files       Restore the database only; skip the BACKUP_PATHS file
#                    snapshot (which would otherwise be restored to /). Used by
#                    restore-drill.sh so a DB-only drill never touches live files.
#   --gateway-ledger-dir DIR
#                    After a host rebuild: DIR/<guard volume>/revocations.jsonl
#                    is the newest off-host copy of a sign-in gateway's record
#                    of removals (scaffold restore.sh extracts it from the log
#                    archive). It replaces the guard's ledger before the
#                    gateway starts on the restored database. See SIGN-IN
#                    GATEWAY below. A gateway with no copy there is refused
#                    before anything is stopped, unless --no-gateway-ledger.
#   --give-up        Do not finish a restore of --service NAME that was killed or
#                    failed. The files and databases stay as they are, and no
#                    app is started. With --dry-run it changes nothing.
#   --keep-missing-folders
#                    Go on when the snapshot does not hold every folder that
#                    the service backs up now. Those folders keep their data.
#                    Without it a person has to confirm that. A folder that
#                    only the snapshot holds is never restored.
#   --no-gateway-ledger
#                    Restore a gateway without a ledger copy on purpose: the
#                    gateway then asks its administrators to repeat every
#                    removal made since the backup.
#                    On a new server, one of these two options is needed: the
#                    guard there holds no record that reaches back to the
#                    backup, so without either the restore is refused before
#                    anything is stopped.
#
# CONFIGURATION
#   Global config:   $BACKUP_CONFIG_DIR/config.env     (default: /etc/restic/config.env)
#   Per-service:     $BACKUP_CONFIG_DIR/services/NAME.env
#
# SAFETY
#   When restoring to the live database, the script prints a warning and
#   requires interactive confirmation unless RESTORE_NO_CONFIRM=true is set.
#   Keep the PostgreSQL container running for restore.sh to use via docker exec.
#   Stop app containers and any other clients first so the live database has
#   no active connections before the script tries to rename it for rollback.
#
# FILE PATHS
#   If a service config sets BACKUP_PATHS, the most recent file snapshot
#   (tagged SERVICE_NAME-files) is restored only with the live database.
#   Restic writes the snapshot into a private folder first. The apps that use
#   the files are then stopped, and each file is moved into its place. A file
#   that the snapshot does not hold stays as it is.
#   Only the paths that BACKUP_PATHS holds now are restored. What else the
#   snapshot holds can belong to another app: it is named and left alone. When
#   the snapshot lacks a path of BACKUP_PATHS, a person confirms the restore of
#   the others, or --keep-missing-folders does.
#   Until the restore has finished, a record names its snapshot
#   (RESTORE_UNFINISHED_DIR). While the record is there the service is not
#   backed up, the server deploys nothing, and --service NAME alone repeats the
#   same restore: the same part, snapshots, host and gateway ledger. Other
#   options are refused. --give-up removes the record.
#   If the deploy engine has still to put the app's data back after an update
#   that was cut short, the restore is refused. --replace-unfinished-update
#   goes on: the present data is first copied beside the engine's snapshots.
#   Once the files are in place, the engine only starts the app again. Until
#   then its own snapshot stays, and a deploy after --give-up puts it back.
#   For a plan with PostgreSQL dumps or required SQLite folders,
#   --component @files --snapshot ID selects an older file snapshot.
#
# A COPY THAT THE APP MAKES
#   When the snapshot holds only a copy that the app makes of its SQLite
#   database, in a folder of its own, the copy is also put in the place of the
#   database that the app opens (sqlite-live.py finds it). The database that
#   was there is kept beside it. When nothing says for certain which file the
#   app opens, the restore is refused before anything is stopped, and
#   SQLITE_LIVE in the service file names the file.
#
# FILES-ONLY SERVICES
#   When DB_NAME and BACKUP_DUMPS are empty, only BACKUP_PATHS are restored.
#   The PostgreSQL rollback steps are skipped and --target is rejected.
#
# A DECLARED COPY (backbar.yaml)
#   A service file whose plan sets BACKUP_DUMPS is restored part by part: each
#   PostgreSQL dump as above, each into its own database, with the password
#   read inside its container, and then BACKUP_PATHS.
#
# SIGN-IN GATEWAY (docs/gateway-restores.md)
#   A service whose BACKUP_PATHS lie in the data volume of a gateway, a compose
#   service that sets RESTORE_GUARD_DIR, is restored so that the gateway signs
#   everyone out and repeats the removals made since the backup:
#     1. docker compose stop <gateway>, holding the deploy lock throughout;
#     2. the files are moved into place, and the old database's -wal, -shm and
#        -journal files are removed;
#     3. with --gateway-ledger-dir, the ledger copy replaces
#        <guard volume>/_data/ledger/revocations.jsonl (the guard's generation
#        file is never written);
#     4. docker compose run --rm --no-deps <gateway> -after-restore;
#     5. docker compose up -d <gateway>, then -check-revocations once it is
#        healthy, which must pass.
#   Only a restore of the live files does this: never with --no-files,
#   a different --target or --dry-run, so never in restore-drill.sh. The compose project is
#   the deployed release (RESTORE_DEPLOY_DIR, default /opt/deploy).
#
# EXAMPLES
#   # Restore one service (interactive confirmation for live DB)
#   restore.sh --service myapp
#
#   # Safe test restore into an alternate database
#   restore.sh --service myapp --target myapp_restore_test
#
#   # Restore a database dump from a specific snapshot
#   restore.sh --service myapp --snapshot abc1234
#
#   # Restore two services
#   restore.sh --service myapp --service planka
#
#   # Restore everything (disaster recovery)
#   restore.sh
#
#   # List available snapshots
#   restore.sh --service myapp --list
# =============================================================================

set -eEuo pipefail  # -E: ERR trap inherited by functions (required for rollback)

# ---------------------------------------------------------------------------
# Arguments
# ---------------------------------------------------------------------------

SERVICE_NAMES=()
SNAPSHOT="latest"
TARGET_DB_ARG=""
LIST_ONLY=false
LIST_JSON=false
STAGE=false
STAGED=false
DRY_RUN=false
NO_FILES=false
GATEWAY_LEDGER_DIR=""
NO_GATEWAY_LEDGER=false
GIVE_UP=false
REPLACE_UPDATE=false
KEEP_MISSING=false
COMPONENT=""
PG_PASSWORD_INSIDE=false
RESTORE_HOST=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --service)  [[ -n "${2:-}" ]] || { echo "--service requires a NAME argument" >&2; exit 1; }
                SERVICE_NAMES+=("$2"); shift 2 ;;
    --snapshot) SNAPSHOT="$2";     shift 2 ;;
    --target)   # A plain name of at most 34 characters, so that the names the
                # restore makes from it stay within PostgreSQL's 63, and not a
                # database the server keeps for itself.
                [[ "${2:-}" =~ ^[a-z_][a-z0-9_]{0,33}$ ]] && [[ ! "$2" =~ ^(postgres|template0|template1)$ ]] \
                  || { echo "--target requires a plain lower-case database name of at most 34 characters, not postgres, template0 or template1" >&2; exit 1; }
                TARGET_DB_ARG="$2"; shift 2 ;;
    --host)     [[ "${2:-}" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,252}$ ]] || { echo "--host requires a host name" >&2; exit 1; }
                RESTORE_HOST="$2"; shift 2 ;;
    --list)     LIST_ONLY=true;    shift ;;
    --json)     LIST_JSON=true;    shift ;;
    --stage)    STAGE=true;        shift ;;
    --staged)   STAGED=true;       shift ;;
    --dry-run)  DRY_RUN=true;      shift ;;
    --no-files) NO_FILES=true;     shift ;;
    --component) [[ "${2:-}" =~ ^([a-z](-?[a-z0-9]){0,31}|@files)$ ]] || { echo "--component requires a part's name: a service, or @files" >&2; exit 1; }
                COMPONENT="$2"; shift 2 ;;
    --gateway-ledger-dir)
                [[ -n "${2:-}" && -d "${2:-}" ]] || { echo "--gateway-ledger-dir requires a directory" >&2; exit 1; }
                GATEWAY_LEDGER_DIR="$(cd -- "$2" && pwd -P)"; shift 2 ;;
    --no-gateway-ledger) NO_GATEWAY_LEDGER=true; shift ;;
    --give-up)  GIVE_UP=true;      shift ;;
    --replace-unfinished-update) REPLACE_UPDATE=true; shift ;;
    --keep-missing-folders) KEEP_MISSING=true; shift ;;
    *)
      echo "Unknown argument: $1" >&2
      echo "Usage: $0 [--service NAME]... [--snapshot ID] [--target DB] [--list [--json]] [--stage | --staged] [--dry-run] [--no-files] [--component NAME] [--host NAME] [--gateway-ledger-dir DIR] [--no-gateway-ledger] [--give-up] [--replace-unfinished-update] [--keep-missing-folders]" >&2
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

if [[ -f "$GLOBAL_CONFIG" ]]; then
  set -a
  # shellcheck source=/dev/null
  source "$GLOBAL_CONFIG"
  set +a
fi

export XDG_CACHE_HOME="${XDG_CACHE_HOME:-$RESTIC_CACHE_DIR}"
export HOME="${HOME:-/root}"

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

log()  { echo "[$(date -u +%H:%M:%SZ)] $*"; }
# The script's own output, kept on fds 3 and 5 for the traps: a trap runs
# inside the interrupted command's redirections, such as a > /dev/null, and
# its messages must still reach the reader (#34 re-check, N1).
exec 3>&1 5>&2
info() { log "INFO  $*"; }
warn() { log "WARN  $*"; }
die()  { log "ERROR $*" >&2; exit 1; }

run() {
  if "$DRY_RUN"; then
    echo "DRY-RUN: $*"
  else
    "$@"
  fi
}

# ---------------------------------------------------------------------------
# The sign-in gateway (see SIGN-IN GATEWAY above)
# ---------------------------------------------------------------------------

VOLUMES_DIR="${BACKUP_DOCKER_VOLUMES_DIR:-/var/lib/docker/volumes}"
VOLUMES_DIR="${VOLUMES_DIR%/}"
RESTORE_DEPLOY_DIR="${RESTORE_DEPLOY_DIR:-/opt/deploy}"
RESTORE_DEPLOY_LOCK="${RESTORE_DEPLOY_LOCK:-/run/vps-deploy.lock}"
GATEWAY_HEALTH_WAIT="${GATEWAY_HEALTH_WAIT:-180}"
# The gateway being restored, while it is stopped; read by _files_on_exit.
GATEWAY_STOPPED=""
# The gateways restored without a record of the removals since the backup.
GATEWAY_NO_RECORD=""
# The gateways whose check found a gap in the record and nothing else. A
# restore that ends with one exits EXIT_RECORD_GAP, which scripts/server/lib/
# rebuild.sh reads: the data is restored, so a rebuild carries on. No tool run
# here exits with that code of its own.
GATEWAY_GAP=""
EXIT_RECORD_GAP=93
# The restore is complete, apart from a database that a person has to put in
# place (FILES_UNTOUCHED). A rebuild carries on after this code too.
EXIT_BY_HAND=94
BY_HAND=false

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

container_is_running() {
  local container_name="$1"
  [[ "$(docker inspect --format '{{.State.Running}}' "$container_name" 2>/dev/null || echo 'false')" == "true" ]]
}

# in_release COMMAND...: a command on the deployed release, as vps-deploy runs
# it: through the deploy's launcher, in the real directory, with the fixed
# project name.
RESTORE_LAUNCHER="${RESTORE_LAUNCHER:-/usr/local/lib/vps-scaffold/vps-compose-project}"
in_release() {
  local dir
  dir="$(cd -P "$RESTORE_DEPLOY_DIR" 2>/dev/null && pwd)" || return 1
  (cd "$dir" && COMPOSE_PROJECT_NAME=deploy "$RESTORE_LAUNCHER" "$dir" "$@")
}

# compose ARGS...: docker compose there. RESTORE_COMPOSE replaces "docker
# compose" in tests.
compose() {
  # shellcheck disable=SC2086  # RESTORE_COMPOSE is a command and its words
  in_release ${RESTORE_COMPOSE:-docker compose} "$@"
}

# need_launcher: refuse before anything is stopped when it is not installed.
need_launcher() {
  [[ -x "$RESTORE_LAUNCHER" ]] || die "[$SERVICE_NAME] $RESTORE_LAUNCHER is not installed, so restore.sh cannot start or stop the apps of the deployed release. Nothing$(more) has been restored. Run \`sudo vps-host-apply --notes-done\`, and then restore again."
}

# gateways: one line per compose service that sets RESTORE_GUARD_DIR,
# "service TAB guard-volume TAB data-volume..." with Docker's volume names. A
# demonstration gateway is not one of them, because no backup holds its data
# (docs/07-auth.md, "The reset"). The deploy lets only that gateway have the label.
# Only names are printed: the configuration holds the gateway's secrets.
gateways() {
  compose config --format json 2>/dev/null | python3 -c '
import json, sys
try:
    cfg = json.load(sys.stdin)
except ValueError:
    sys.exit(1)
vols = cfg.get("volumes") or {}
def real(name):
    v = vols.get(name) or {}
    return v.get("name") or name
for svc, s in sorted((cfg.get("services") or {}).items()):
    env = s.get("environment") or {}
    if isinstance(env, list):
        env = dict(e.split("=", 1) if "=" in e else (e, None) for e in env)
    guard = env.get("RESTORE_GUARD_DIR")
    if not guard or (s.get("labels") or {}).get("vps-scaffold.side") == "demonstration":
        continue
    guard = guard.rstrip("/") or "/"
    gvol, data = "", []
    for m in s.get("volumes") or []:
        if m.get("type") != "volume" or not m.get("source"):
            continue
        if (m.get("target") or "").rstrip("/") == guard:
            gvol = real(m["source"])
        else:
            data.append(real(m["source"]))
    print("\t".join([svc, gvol or "-"] + data))
'
}

# guard_excludes: restic --exclude arguments for every *_guard volume, so
# that no restore writes a gateway's guard, even from an old snapshot that
# holds one (backup.sh leaves the guards out of every new snapshot).
guard_excludes() {
  local real
  printf '%s\n' --exclude "$VOLUMES_DIR/*_guard"
  real="$(python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$VOLUMES_DIR" 2> /dev/null)" || return 1
  [[ "$real" == "$VOLUMES_DIR" ]] || printf '%s\n' --exclude "$real/*_guard"
}

# path_holds P T: P is T, or a directory above it. Both are canonical.
path_holds() { [[ -n "$1" && ( "$1" == / || "$2" == "$1" || "$2" == "$1"/* ) ]]; }

# canon_paths LIST: each colon-separated path of LIST in its canonical forms,
# one per line: normalised ("./", "//" and ".." resolved, as restic records
# a path) and with every link that exists resolved. A form that differs
# from the other is printed too, so a path is compared as written and as it
# lands on disk. The paths are written, and read, as bytes. When one cannot be
# resolved, it prints that path alone, and fails.
canon_paths() {
  python3 -c '
import os, sys
found = {}
for p in sys.argv[1].split(":"):
    if not p.strip():
        continue
    try:
        real = os.path.realpath(p)
    except (OSError, RecursionError):
        sys.stdout.buffer.write(os.fsencode(p))
        sys.exit(1)
    found[os.path.normpath("/" + p.lstrip("/")) if p.startswith("/") else os.path.normpath(p)] = None
    found[real] = None
for c in found:
    sys.stdout.buffer.write(os.fsencode(c) + b"\n")
' "$1" 2> /dev/null
}

# list_snapshots TAG: one short line for each of a family's snapshots. The
# UTC time is the run's own tag, which its dumps and files share.
list_snapshots() {
  local found
  found="$(restic snapshots --tag "$1" --json)" || die "The snapshots tagged $1 could not be listed."
  python3 -c '
import datetime, json, re, sys
rows = [("ID", "UTC time", "Host", "App version", "Data")]
for s in json.load(sys.stdin) or []:
    tags = s.get("tags") or []
    at = next((t for t in tags if re.fullmatch(r"\d{4}(-\d\d){2}T(\d\d:){2}\d\dZ", t)), None)
    if at is None:  # restic gives the time in the zone of the host that saved it
        when = re.sub(r"\.\d+", "", s["time"]).replace("Z", "+00:00")
        at = datetime.datetime.fromisoformat(when).astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    v = dict(t.split("=", 1) for t in tags if t.startswith("backbar.") and "=" in t)
    image, data = v.get("backbar.image", "not recorded"), v.get("backbar.data", "not recorded")
    m = re.fullmatch(r"(?:(?:.*/)?([^/@]+)@)?sha256:([0-9a-f]{12})[0-9a-f]{52}", image)
    if m:
        image = (m[1][:40] + "@" if m[1] else "image ") + m[2]
    m = re.fullmatch(r"sha256:([0-9a-f]{12})[0-9a-f]{52}", data)
    rows.append((s["short_id"], at, s.get("hostname", "")[:40], image[:53], m[1] if m else data[:12]))
if len(rows) == 1:
    print("  No snapshots.")
    sys.exit()
width = [max(len(r[i]) for r in rows) for i in range(5)]
for r in rows:
    print("  " + "  ".join(c.ljust(w) for c, w in zip(r, width)).rstrip())
' <<< "$found"
}

# Read the full ID and paths in one selection. Another host can add a
# backup between checking the paths and restoring the files.
file_snapshot() {
  local listed
  listed="$(restic snapshots "$@" --json 2> /dev/null)" || return 1
  python3 -c '
import json, sys
s = json.load(sys.stdin)
if s:
    print(s[-1]["id"] + ":" + ":".join(s[-1].get("paths") or []))
' <<< "$listed"
}

# more: " more", for "Nothing more has been restored", when this restore, or one
# that did not finish, may have restored something.
SOMETHING_PLACED=false
more() {
  local f
  if "$SOMETHING_PLACED"; then printf ' more'; return 0; fi
  # The locks are taken before a service is chosen, so any record counts then.
  for f in "$RESTORE_UNFINISHED_DIR"/${SERVICE_NAME:-*}; do
    if [[ -f "$f" ]] && ! grep -qxF $'state\tprepared' "$f"; then printf ' more'; return 0; fi
  done
}

repository_unread() { warn "[$SERVICE_NAME] The backup repository could not be read. Nothing$(more) has been restored."; }

# count_file_snapshots: how many snapshots of its files the service has.
count_file_snapshots() {
  local listed
  listed="$(restic snapshots --tag "${SERVICE_NAME}-files" --json 2> /dev/null)" || { repository_unread >&2; return 1; }
  python3 -c 'import json, sys; print(len(json.load(sys.stdin) or []))' <<< "$listed"
}

# gateways_for_paths PATHS: one line, "service TAB guard-volume TAB
# data-volume", for each gateway whose data volume a colon-separated PATH
# names, lies inside, or lies above (the volumes directory, or "/"), so that
# a broad restore stops the gateway too. Every path, and the volumes
# directory, is compared in its canonical forms. Nothing when there is none.
# A path that cannot be resolved stops the restore, and so does one that holds
# or lies in the volumes directory when the release cannot be read.
gateways_for_paths() {
  local list line p svc gvol vol v resolved volumes
  local -a fields paths vdirs
  if ! resolved="$(canon_paths "$1")" || ! volumes="$(canon_paths "$VOLUMES_DIR")"; then
    die "[$SERVICE_NAME] The links in the path '${volumes:-$resolved}' could not be resolved, so restore.sh cannot tell whether the path holds a sign-in gateway's database. Nothing$(more) has been restored."
  fi
  while IFS= LC_ALL=C read -r p; do if [[ -n "$p" ]]; then paths+=("$p"); fi; done <<< "$resolved"
  while IFS= LC_ALL=C read -r v; do if [[ -n "$v" ]]; then vdirs+=("$v"); fi; done <<< "$volumes"
  [[ ${#paths[@]} -gt 0 ]] || return 0
  if ! list="$(gateways)"; then
    for p in "${paths[@]}"; do
      for v in "${vdirs[@]}"; do
        if path_holds "$p" "$v" || path_holds "$v" "$p"; then
          need_launcher
          log "ERROR [$SERVICE_NAME] The deployed release's compose configuration cannot be read in $RESTORE_DEPLOY_DIR, so restore.sh cannot tell whether $p holds a sign-in gateway's database. Nothing$(more) has been restored. Fix the release$(ledger_unplaced || echo " (sudo vps-deploy)"), or restore by hand (docs/gateway-restores.md)." >&2
          say_deploys_wait >&2
          exit 1
        fi
      done
    done
    return 0
  fi
  while IFS= read -r line; do
    [[ -n "$line" ]] || continue
    IFS=$'\t' read -r -a fields <<< "$line"
    svc="${fields[0]}" gvol="${fields[1]}"
    for vol in "${fields[@]:2}"; do
      for p in "${paths[@]}"; do
        for v in "${vdirs[@]}"; do
          if path_holds "$p" "$v/$vol" || path_holds "$v/$vol" "$p"; then
            printf '%s\t%s\t%s\n' "$svc" "$gvol" "$vol"
            continue 3
          fi
        done
      done
    done
  done <<< "$list"
}

# verify_release: the deployed release matches its manifest, so the compose
# calls that stop and start the gateway bring up only the files the stack
# gate judged. Run with the deploy lock held, so no deploy switches the
# release in between. RESTORE_VERIFY replaces vps-release in tests.
verify_release() {
  local dir
  need_launcher
  dir="$(cd -P "$RESTORE_DEPLOY_DIR" 2>/dev/null && pwd)" \
    || die "[$SERVICE_NAME] The deployed release in $RESTORE_DEPLOY_DIR cannot be read, so restore.sh does not stop or start its containers."
  # shellcheck disable=SC2086  # RESTORE_VERIFY is a command and its words
  ${RESTORE_VERIFY:-/usr/local/sbin/vps-release verify} "$dir" >&2 && return 0
  log "ERROR [$SERVICE_NAME] The deployed release $dir differs from its manifest, so restore.sh does not stop or start its containers. Undo the changes that are listed above, and then restore again.$(ledger_unplaced || echo " If they cannot be undone, push a new commit to the server repository, run sudo vps-deploy, and then restore again.")" >&2
  say_deploys_wait >&2
  exit 1
}

# ledger_unplaced: whether an unfinished restore has still to put a gateway's
# record of removals back. A deploy would start that gateway without it.
ledger_unplaced() {
  local f
  for f in "$RESTORE_UNFINISHED_DIR"/*; do
    [[ -f "$f" ]] || continue
    ! grep -qxF $'state\tprepared' "$f" && grep -q $'^gateway\t.*\tledger$' "$f" && return 0
  done
  return 1
}

# say_deploys_wait: a deploy is refused while a restore is unfinished, so
# advice to deploy comes with the command that must be run before it.
say_deploys_wait() {
  local f
  if ledger_unplaced; then
    warn "  Do not give the restore up. The next deploy would then start the sign-in gateway before its record of removals has been put back. The server repository holds each file as it was deployed."
    return 0
  fi
  for f in "$RESTORE_UNFINISHED_DIR"/*; do
    [[ ! -f "$f" ]] || warn "  Before a deploy, the restore of '${f##*/}' has to be given up. To give it up, run: $RESTORE_COMMAND --service ${f##*/} --give-up"
  done
}

# take_run_locks: the deploy lock and the backup lock, held for the whole
# restore, so that no deploy recreates a container and no backup run takes
# a half-restored database or folder as its latest snapshot (#34 review,
# M3). The kernel releases both when the restore ends or dies.
BACKUP_LOCK="${BACKUP_LOCK:-/run/vps-backup.lock}"
# The deploy engine's journal: "current" names the run that has not finished.
RESTORE_ENGINE_JOURNAL="${RESTORE_ENGINE_JOURNAL:-/var/lib/vps-deploy/journal}"
RUN_LOCKS_HELD=false
STAGE_KEPT=false
take_run_locks() {
  if ! command -v flock > /dev/null 2>&1; then
    warn "The command flock is not installed, so the restore holds neither the deploy lock nor the backup lock."
    return 0
  fi
  # Lock files belong to root and can be opened only by root (common role).
  if [[ -e /etc/tmpfiles.d/vps-locks.conf ]] && ! systemd-tmpfiles --create --prefix="$RESTORE_DEPLOY_LOCK" /etc/tmpfiles.d/vps-locks.conf; then
    die "$RESTORE_DEPLOY_LOCK cannot be used as a lock, so nothing$(more) has been restored."
  fi
  exec 6>> "$RESTORE_DEPLOY_LOCK" || die "The deploy lock $RESTORE_DEPLOY_LOCK cannot be opened, so nothing$(more) has been restored."
  if ! flock -n 6; then
    info "Waiting for the deploy lock ($RESTORE_DEPLOY_LOCK)..."
    flock -w 1800 6 || die "A deploy has held $RESTORE_DEPLOY_LOCK for 30 minutes, so nothing$(more) has been restored. Try again once the deploy has finished."
  fi
  # Lock files belong to root and can be opened only by root (common role).
  if [[ -e /etc/tmpfiles.d/vps-locks.conf ]] && ! systemd-tmpfiles --create --prefix="$BACKUP_LOCK" /etc/tmpfiles.d/vps-locks.conf; then
    die "$BACKUP_LOCK cannot be used as a lock, so nothing$(more) has been restored."
  fi
  exec 7>> "$BACKUP_LOCK" || die "The backup lock $BACKUP_LOCK cannot be opened, so nothing$(more) has been restored."
  if ! flock -n 7; then
    info "Waiting for the backup run to finish ($BACKUP_LOCK)..."
    flock -w 1800 7 || die "A backup run has held $BACKUP_LOCK for 30 minutes, so nothing$(more) has been restored. Try again once the backup run has finished."
  fi
  RUN_LOCKS_HELD=true
}

# How a person runs Compose here, as root. /opt/deploy is a link to a folder
# with another name, so without the project's name Compose would make a second
# set of containers and volumes. Each command that is printed begins with this.
PRINTED_COMPOSE="cd -P /opt/deploy && COMPOSE_PROJECT_NAME=deploy docker compose"

# gateway_commands SERVICE STEP...: the commands for a person. A STEP is "up",
# or an option of the gateway's own program.
gateway_commands() {
  local svc="$1" step
  shift
  for step in "$@"; do
    if [[ "$step" == up ]]; then warn "  $PRINTED_COMPOSE up -d $svc"; else warn "  $PRINTED_COMPOSE run --rm --no-deps -T $svc $step"; fi
  done
}

# gateway_stop SERVICE: stop the gateway.
gateway_stop() {
  info "[$SERVICE_NAME] Stopping the sign-in gateway '$1' for the restore..."
  GATEWAY_STOPPED="${GATEWAY_STOPPED:+$GATEWAY_STOPPED }$1"
  compose stop "$1" || die "[$SERVICE_NAME] The sign-in gateway '$1' could not be stopped, so its files have not been restored."
}

# utility_image: a digest-pinned image with a shell, for the ledger copy:
# the Caddy image the scaffold pins, which every server has pulled.
utility_image() {
  local dir img
  if [[ -n "${RESTORE_UTILITY_IMAGE:-}" ]]; then printf '%s\n' "$RESTORE_UTILITY_IMAGE"; return 0; fi
  dir="$(cd -P "$RESTORE_DEPLOY_DIR" 2>/dev/null && pwd)" || return 1
  img="$(grep -oE 'image:[[:space:]]*caddy:[^[:space:]]+@sha256:[0-9a-f]{64}' "$dir/scaffold/docker/caddy.base.yml" 2>/dev/null | head -n1 | sed -E 's/^image:[[:space:]]*//')"
  [[ -n "$img" ]] || return 1
  printf '%s\n' "$img"
}

# ledger_copy GUARD-VOLUME: the copy for that guard in --gateway-ledger-dir.
ledger_copy() { printf '%s\n' "$GATEWAY_LEDGER_DIR/$1/revocations.jsonl"; }

# ledger_newest FILE: the time of the newest line in a ledger copy (its clear
# "t" field), or "unknown".
ledger_newest() {
  python3 -c '
import datetime, json, sys
t = 0
for line in open(sys.argv[1], encoding="utf-8", errors="replace"):
    try:
        v = json.loads(line).get("t") or 0
    except (ValueError, AttributeError):
        continue
    t = max(t, int(v))
if t > 10**11:
    t //= 1000
print(datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if t else "unknown")
' "$1" 2>/dev/null || echo unknown
}

# backup_lineage DATA-VOLUME SELECTOR...: the lineage of the gateway whose
# database a snapshot holds, from its restore_guard table. When there is not
# exactly one, it prints why instead, and returns 1. The database is read as a copy in a
# directory of root's own, which is deleted at once. backup.sh stages its
# consistent copies under the original path, so a file belongs to the volume
# wherever its path goes through DATA-VOLUME/_data.
backup_lineage() (
  dvol="$1"; shift
  umask 077
  work="$(mktemp -d)" || { echo "the server has no room to read the backup"; exit 1; }
  trap 'rm -rf -- "$work"' EXIT
  restic ls --json "$@" > "$work/ls" 2>/dev/null || { echo "the backup cannot be read"; exit 1; }
  python3 -c '
import json, os, sys
for line in sys.stdin:
    e = json.loads(line)
    p = e.get("path") or ""
    if e.get("type") == "file" and "/" + sys.argv[1] + "/_data/" in p and p.endswith(".db") and "\n" not in p:
        sys.stdout.buffer.write(os.fsencode(p) + b"\n")
' "$dvol" < "$work/ls" > "$work/paths" 2>/dev/null || { echo "the backup cannot be read"; exit 1; }
  n=0
  while IFS= LC_ALL=C read -r path; do
    n=$((n + 1))
    restic dump "$@" "$path" > "$work/$n.db" 2>/dev/null || { echo "the backup cannot be read"; exit 1; }
    # A write-ahead log is in a snapshot taken without the staged copies.
    restic dump "$@" "$path-wal" > "$work/$n.db-wal" 2>/dev/null || rm -f "$work/$n.db-wal"
  done < "$work/paths"
  python3 -c '
import glob, sqlite3, sys
found, damaged = set(), False
files = glob.glob(sys.argv[1] + "/*.db")
for f in files:
    try:
        c = sqlite3.connect(f)
        if c.execute("SELECT 1 FROM sqlite_master WHERE name = ?", ("restore_guard",)).fetchone():
            found.update(r[0] for r in c.execute("SELECT lineage FROM restore_guard") if r[0])
    except sqlite3.Error:
        damaged = True
if len(found) == 1:
    print(found.pop())
    sys.exit()
if found:
    print("the backup holds the databases of more than one gateway")
elif damaged:
    print("a database in the backup cannot be read")
elif files:
    print("the backup is from before the gateway kept a record")
else:
    print("the backup holds no gateway database")
sys.exit(1)
' "$work" 2>/dev/null
)

# guard_record_reaches DIRECTORY SNAPSHOT-TIME LINEAGE: the record of removals
# in DIRECTORY holds LINEAGE, the one of the gateway that the backup was
# taken of, from no later than the backup (to the minute). On the server the
# backup came from it does, since a gateway writes to it from its first start.
# On a new server the record is missing, or holds the new gateway's lineage
# alone, whenever that began. A line without a time or a lineage counts for
# nothing. Nothing the gateway could have put in place of the directory or the
# file is followed or waited for. A SNAPSHOT-TIME of "any" compares the lineage
# alone: a copy that lacks its first lines is for -check-revocations to report.
guard_record_reaches() {
  python3 -c '
import datetime, json, os, sys
try:
    d = os.open(sys.argv[1], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    f = os.open("revocations.jsonl", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=d)
    data = os.fdopen(f, encoding="utf-8", errors="replace").read()
    taken = float("inf")
    if sys.argv[2] != "any":
        taken = datetime.datetime.strptime(sys.argv[2], "%Y-%m-%d %H:%M UTC").replace(tzinfo=datetime.timezone.utc).timestamp()
except (OSError, ValueError):
    sys.exit(1)
times = []
for line in data.splitlines():
    try:
        e = json.loads(line)
        if e["l"] == sys.argv[3]:
            times.append(int(e["t"]))
    except (ValueError, TypeError, KeyError):
        continue
sys.exit(0 if times and min(times) < taken + 60 else 1)
' "$1" "$2" "$3"
}

# gateway_install_ledger GUARD-VOLUME: after a rebuild, the off-host copy of
# the record of removals replaces the guard's own. The copy is written inside
# a throwaway container as uid 65532 with only the guard volume mounted, so
# no root process ever resolves a path in a directory the gateway can write
# (a link planted there resolves inside the container). Only ledger/ is
# written, never the guard's generation file, and the copy is never merged.
gateway_install_ledger() {
  local gvol="$1" src img
  [[ -n "$GATEWAY_LEDGER_DIR" ]] || return 0
  src="$(ledger_copy "$gvol")"
  if [[ ! -f "$src" || -L "$src" ]]; then
    # Without --no-gateway-ledger the copy was there when the restore began.
    "$NO_GATEWAY_LEDGER" && return 0
    warn "[$SERVICE_NAME] The ledger copy could not be written to the volume $gvol."
    return 1
  fi
  img="$(utility_image)" || { warn "[$SERVICE_NAME] No utility image (scaffold/docker/caddy.base.yml) to install the ledger with."; return 1; }
  # shellcheck disable=SC2016  # expanded by the container's shell
  ${RESTORE_DOCKER:-docker} run --rm -i --network none --user 65532:65532 --read-only \
    --cap-drop ALL --security-opt no-new-privileges:true -v "$gvol:/guard" --entrypoint /bin/sh "$img" -c '
      set -e; umask 077
      [ ! -L /guard/ledger ] || rm -f /guard/ledger
      mkdir -p /guard/ledger; chmod 700 /guard/ledger
      t=/guard/ledger/.revocations.jsonl.restore-tmp
      rm -f "$t"; cat > "$t"; chmod 600 "$t"
      mv -f "$t" /guard/ledger/revocations.jsonl' < "$src" \
    || { warn "[$SERVICE_NAME] The ledger copy could not be written to the volume $gvol."; return 1; }
  info "[$SERVICE_NAME] Ledger installed in $gvol from the off-host copy: $(grep -c . "$src") lines, the newest from $(ledger_newest "$src")."
}

# gateway_container_health SERVICE: "healthy", "starting", "unhealthy",
# "running" (no healthcheck), the container's state when it is not running
# ("exited", "restarting", ...), or "missing". Stopped containers count, so a
# gateway that dies at start is never taken for one that has not reported.
gateway_container_health() {
  local id state health
  id="$(compose ps -a -q "$1" 2>/dev/null | head -n1)"
  [[ -n "$id" ]] || { echo missing; return 0; }
  state="$(${RESTORE_DOCKER:-docker} inspect -f '{{.State.Status}}' "$id" 2>/dev/null || echo missing)"
  [[ "$state" == running ]] || { echo "$state"; return 0; }
  health="$(${RESTORE_DOCKER:-docker} inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$id" 2>/dev/null || true)"
  echo "${health:-running}"
}

# gateway_mark SERVICE GUARD-VOLUME: put back the ledger and mark the
# restored database. Returns non-zero, with the gateway still stopped, when
# either fails.
gateway_mark() {
  local svc="$1" gvol="$2" out rc=0
  if [[ "$gvol" != "-" ]]; then
    gateway_install_ledger "$gvol" || return 1
    if ledger_to_place "$svc" "$gvol"; then
      LEDGERS_PLACED+=" $svc"
      write_record changing || return 1
    fi
  fi
  info "[$SERVICE_NAME] Marking the restored database (-after-restore)..."
  out="$(compose run --rm --no-deps -T "$svc" -after-restore 2>&1)" || rc=$?
  printf '%s\n' "$out" | sed 's/^/  /'
  if [[ $rc -ne 0 ]]; then
    if grep -q 'flag provided but not defined' <<< "$out"; then
      # A gateway image from before restore detection: it cannot be told,
      # and starting it is what a restore did before. Said loudly.
      warn "[$SERVICE_NAME] The gateway image predates restore detection, so it cannot sign everyone out after this restore. Sign everyone out from its admin pages, and repeat any removal made since the backup."
    else
      warn "[$SERVICE_NAME] The gateway's command -after-restore failed (exit $rc), so the sign-in gateway '$svc' stays stopped."
      return 1
    fi
  fi
}

# gateway_alert SERVICE REASON: the urgent alert after a gateway restore that
# did not finish cleanly. The gateway is never stopped for it: it keeps
# serving, with everyone signed out (owner's decision, 7 December 2026,
# docs/gateway-restores.md), so a person must finish the job; the alert says
# what failed and how.
gateway_alert() {
  local svc="$1" reason="$2" finish="${3:-}" notifier="${BACKUP_NOTIFY:-/usr/local/bin/vps-notify}"
  [[ -x "$notifier" ]] || { warn "[$SERVICE_NAME] No notifier at $notifier, so no alert was sent."; return 0; }
  local run="$PRINTED_COMPOSE run --rm --no-deps -T $svc"
  if [[ "$finish" == gap ]]; then
    finish="Remove again, from the gateway's admin pages, any access whose removal the record may have lost. Then accept the gap on the server, as root: $run -accept-record-gap (docs/gateway-restores.md)."
  else
    finish="On the server, as root: $run -check-revocations. It lists what does not hold; remove each again from the gateway's admin pages, then run the check again until it passes (docs/gateway-restores.md)."
  fi
  "$notifier" "Gateway restore of $svc needs a person" "$reason $finish" \
    urgent rotating_light || warn "[$SERVICE_NAME] The alert could not be sent."
}

# gateway_start SERVICE: start the gateway and check, once it has started,
# that every recorded removal holds. The check runs only after the start,
# because the start is what repeats the removals; before it, the check reports
# the restore as pending. Non-zero, with an urgent alert, when the gateway is
# unhealthy or the check fails. A gap in the record that nobody has accepted,
# with every other removal holding (exit 3 from the check), is alerted and
# noted in GATEWAY_GAP, and is no failure: running the restore again would not
# fill it. The gateway is never stopped for this.
gateway_start() {
  local svc="$1" out rc=0 health waited=0
  if [[ " $GATEWAY_STOPPED " != *" $svc "* && "$(gateway_container_health "$svc")" =~ ^(running|healthy|unhealthy|starting)$ ]]; then
    info "[$SERVICE_NAME] The gateway '$svc' is running already, so restore.sh only checks the recorded removals."
  else
    info "[$SERVICE_NAME] Starting the gateway '$svc'; it signs everyone out and repeats the recorded removals."
  fi
  if ! compose up -d "$svc"; then
    warn "[$SERVICE_NAME] The sign-in gateway '$svc' could not be started, so -check-revocations has not run. Run these commands as root:"
    gateway_commands "$svc" up -check-revocations
    return 1
  fi
  GATEWAY_STOPPED="$(tr ' ' '\n' <<< "$GATEWAY_STOPPED" | grep -vxF -- "$svc" | tr '\n' ' ' | sed 's/ *$//')"
  # -check-revocations runs only on a started gateway: the start repeats the
  # removals, and before it the check reports the restore as pending.
  while health="$(gateway_container_health "$svc")"; [[ "$health" == starting || "$health" == restarting || "$health" == created ]] && (( waited < GATEWAY_HEALTH_WAIT )); do
    sleep 5; waited=$((waited + 5))
  done
  if [[ "$health" != healthy && "$health" != running ]]; then
    warn "[$SERVICE_NAME] The gateway '$svc' is $health after ${waited}s, so -check-revocations has not run; check its log. As root, run: $PRINTED_COMPOSE logs $svc"
    gateway_alert "$svc" "After the restore the gateway is $health, not serving, after ${waited} s, so -check-revocations has not run. Read its log first (as root: $PRINTED_COMPOSE logs $svc): a start refused for DATA_ENCRYPTION_KEY needs the key the backup was made with."
    return 1
  fi
  out="$(compose run --rm --no-deps -T "$svc" -check-revocations 2>&1)" || rc=$?
  if [[ " $GATEWAY_NO_RECORD " == *" $svc "* ]]; then
    # With nothing to compare, the check passes and proves nothing.
    printf '%s\n' "$out" | sed '/Every recorded removal holds/d; s/^/  /'
    warn "[$SERVICE_NAME] The gateway '$svc' had no record of removals to compare with the backup, so check its administration pages against what you expect."
  else
    printf '%s\n' "$out" | sed 's/^/  /'
  fi
  if [[ $rc -ne 0 ]] && grep -q 'flag provided but not defined' <<< "$out"; then
    warn "[$SERVICE_NAME] The gateway image cannot run -check-revocations."
    return 0
  fi
  if [[ $rc -ne 0 ]]; then
    local finish="" reason="After the restore, -check-revocations failed (exit $rc): not every recorded removal holds. The gateway '$svc' is serving, with everyone signed out, but a removal made since the backup may have come back."
    if [[ $rc -eq 3 ]]; then
      finish=gap
      GATEWAY_GAP+=" $svc"
      reason="After the restore, the gateway '$svc' is serving, with everyone signed out, and every removal that it can read in its record holds. The record has a gap, so a removal made since the backup may be missing from it."
      warn "[$SERVICE_NAME] The gateway '$svc' is restored, and its record of removals has a gap. Remove again by hand any access whose removal the record may have lost, then run -accept-record-gap."
    else
      warn "[$SERVICE_NAME] -check-revocations failed (exit $rc): not every recorded removal holds."
    fi
    if grep -qi 'cannot be read' <<< "$out"; then
      reason+=" Some ledger lines cannot be read: if DATA_ENCRYPTION_KEY was rotated after the copy was made, set DATA_ENCRYPTION_KEY_PREVIOUS to the earlier key in the gateway's settings, deploy, and restore again."
      warn "[$SERVICE_NAME] Some ledger lines cannot be read. If DATA_ENCRYPTION_KEY was rotated after the copy was made, set DATA_ENCRYPTION_KEY_PREVIOUS to the earlier key in the gateway's settings, deploy, and restore again."
    fi
    gateway_alert "$svc" "$reason" "$finish"
    [[ $rc -eq 3 ]] || return 1
  fi
}

# A failed backup still saves the other files. Check the staged copies in
# the selected snapshot before taking any clients down or writing the files.
require_sqlite_copies() {
  local stage listed
  # backup.sh records the physical path, even when the base is a symlink.
  stage="$(sqlite_staging)" || return 1
  local -a source=(latest --tag "${SERVICE_NAME}-files")
  if [[ -n "${1:-}" ]]; then source=("$1"); fi
  listed="$(restic ls --json --recursive "${source[@]}" "$stage" 2> /dev/null)" || { repository_unread; return 1; }
  python3 -c '
import json, sys
stage = sys.argv[1]
missing = set(sys.argv[2].split(":"))
for line in sys.stdin:
    entry = json.loads(line)
    if entry.get("type") == "file":
        missing = {p for p in missing if not entry["path"].startswith(stage + p + "/")}
if missing:
    sys.exit("The snapshot holds no SQLite database in " + " ".join(sorted(missing)) + ". Nothing" + sys.argv[3] + " has been restored.")
' "$stage" "$SQLITE_REQUIRED" "$(more)" <<< "$listed"
}

# A fresh rebuild creates containers before restoring. Only the database
# selected by the dump may start, with its own volume setup. A separate
# restore still requires the operator to have the database running.
database_ready() {
  local container="$1" labels svc held mounts source
  if [[ "${RESTORE_START_DATABASES:-}" == true ]] && ! "$DRY_RUN"; then
    "$RUN_LOCKS_HELD" || return 1
    verify_release
    labels="$(docker inspect --type container -f '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}}' -- "$container")" || return 1
    [[ "$labels" =~ ^deploy\ ([a-zA-Z0-9][a-zA-Z0-9_.-]*)$ ]] || return 1
    svc="${BASH_REMATCH[1]}"
    # A dump target must not itself be a client of a missing SQLite copy.
    if [[ -n "$SQLITE_REQUIRED" ]]; then
      mounts="$(docker inspect --type container -f '{{range .Mounts}}{{println .Source}}{{end}}' -- "$container")" || return 1
      while IFS= LC_ALL=C read -r source; do
        [[ -z "$source" || ":$SQLITE_REQUIRED:" != *":$source:"* ]] || return 1
      done <<< "$mounts"
    fi
    held="$(in_release /usr/local/sbin/vps-deploy-precheck --all-due --restore-database "$svc")" || return 1
    [[ -z "$held" ]] || return 1
    compose up -d --wait --no-build --no-recreate "$svc" || return 1
  fi
  container_is_running "$container"
}

# ---------------------------------------------------------------------------
# The files
# ---------------------------------------------------------------------------
#
# prepare_files does everything that can be done, or refused, while the apps
# still run: it has restic write the snapshot into a private folder and checks
# it. stop_files_apps writes the record and stops the apps. restore_live_files
# then moves the files into place (restore-files.py) and starts the apps again.
# The deploy lock, held for the whole run, keeps a deploy from starting them
# before then.

FILES_HELPER="${RESTORE_FILES_HELPER:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/restore-files.py}"
LIVE_HELPER="$(dirname "${BASH_SOURCE[0]}")/sqlite-live.py"
RESTORE_COMMAND="sudo /opt/backup/restore.sh"
RESTORE_STAGING_DIR="${RESTORE_STAGING_DIR:-/var/lib/vps-backup/restore-staging}"
# One file for each service whose restore began and did not finish: a word and
# its values on each line, separated by tabs.
#   snapshot   the file snapshot's full ID
#   state      "prepared", "changing" once live data changes, or "placed"
#   component  --component, and
#   host       --host, when they were given
#   dump       a dump's tag and its snapshot's full ID
#   kept       a database that was renamed: its container and user, its own
#              name and the name that it is kept under
#   gateway    a sign-in gateway whose data the snapshot holds, and "ledger"
#              while its ledger copy has still to be put in place, or
#              "no-record" when it has no record of removals to compare with
#   ledger     --gateway-ledger-dir, or
#   no-ledger  --no-gateway-ledger, for that gateway
#   app        the ID and name of a container that the restore stopped
#   database   a database that the app opens, the name that the one before the
#              restore is kept under, and the copy that replaces it
#   untouched  a database that the app opens and that this restore leaves as it
#              is, the newest of the app's own copies, and the time of that copy
# .NAME.aside beside it is restore-files.py's own (ASIDE), and .NAME.new is a
# record that is being written.
RESTORE_UNFINISHED_DIR="${RESTORE_UNFINISHED_DIR:-/var/lib/vps-backup/restore-unfinished}"
# The snapshot that prepare_files prepared: its ID, its paths, the live folders
# that they lead to, the gateways, Docker's volumes and folders, and where the
# snapshot holds the SQLite copies.
# FILES_HELD is what the snapshot holds, and FILES_PATHS what of it is restored.
FILES_SNAP="" FILES_HELD="" FILES_PATHS="" FILES_LIVE="" FILES_GWS="" FILES_VOLUMES="" FILES_SQLITE=""
# The databases that the app opens and that the snapshot holds only as a copy,
# each "path TAB name of the kept one TAB path of the copy" (sqlite-live.py).
# Their paths are in FILES_PATHS too, once the snapshot has been read.
FILES_DATABASES=()
# The databases that the app opens and that stay as they are, each "path TAB
# newest copy TAB time". The snapshot holds several copies of them, or a fourth
# field says why the copy cannot be used. In a rebuild the path is "-" when
# nothing says which file the app opens, and the copy too when nothing was found.
FILES_UNTOUCHED=()
# Whether this run has written the record, and the state it holds.
FILES_BEGUN=false RECORD_STATE=""
# What an earlier run's record holds.
RECORD_SNAP="" RECORD_FOUND=false RECORD_COMPONENT="" RECORD_HOST="" RECORD_LEDGER="" RECORD_NO_LEDGER=false
# The unfinished updates that the restore replaces, each "service TAB name of
# the folder that keeps the present data", and their volumes that it does not.
UPDATES=() UPDATE_NAMES=() UNCOVERED=""
# Its gateways, each "service TAB word".
RECORD_GATEWAYS=()
# The paths that it restores, separated by colons.
RECORD_PATHS=""
# The state before the database that is being renamed into place.
RECORD_BEFORE=""
# The snapshot of each dump, each "tag TAB id".
DUMP_SNAPS=()
# The databases that were renamed, each "container TAB user TAB name TAB kept
# name", the oldest first.
DBS_KEPT=()
# The names that earlier runs kept the database being restored under.
KEPT_BEFORE=()
# Whether this run has chosen the snapshot of every dump.
DUMPS_CHOSEN=false
# The gateways whose ledger copy this run has put in place.
LEDGERS_PLACED=""
# The stopped containers, each "id TAB name".
APPS_STOPPED=()
# The database containers that a dump is restored into, which keep running.
DATABASES=()

# service_name_ok: a record, and the commands that name it, need a plain name.
service_name_ok() {
  [[ ! "$SERVICE_NAME" =~ ^[A-Za-z0-9_][A-Za-z0-9._-]*$ ]] || return 0
  warn "The service name '$SERVICE_NAME' can hold only letters, digits, full stops, hyphens and underscores, and cannot begin with a full stop or a hyphen."
  return 1
}

record_file() { printf '%s/%s\n' "$RESTORE_UNFINISHED_DIR" "$SERVICE_NAME"; }
aside_file() { printf '%s/.%s.aside\n' "$RESTORE_UNFINISHED_DIR" "$SERVICE_NAME"; }

forget_record() {
  RECORD_FOUND=false RECORD_SNAP="" RECORD_STATE="" RECORD_COMPONENT="" RECORD_HOST="" RECORD_LEDGER="" RECORD_NO_LEDGER=false RECORD_PATHS=""
  RECORD_GATEWAYS=() UPDATES=() APPS_STOPPED=() DUMP_SNAPS=() DBS_KEPT=() FILES_DATABASES=() FILES_UNTOUCHED=()
}

read_record() {
  local word value name
  forget_record
  [[ -f "$(record_file)" ]] || return 0
  RECORD_FOUND=true
  while IFS=$'\t' LC_ALL=C read -r word value name; do
    case "$word" in
      folder) RECORD_PATHS+="${RECORD_PATHS:+:}$value" ;;
      snapshot) RECORD_SNAP="$value" ;;
      state) RECORD_STATE="$value" ;;
      component) RECORD_COMPONENT="$value" ;;
      host) RECORD_HOST="$value" ;;
      update) UPDATES+=("$value"$'\t'"$name") ;;
      dump) DUMP_SNAPS+=("$value"$'\t'"$name") ;;
      kept) DBS_KEPT+=("$value"$'\t'"$name") ;;
      gateway) RECORD_GATEWAYS+=("$value"$'\t'"$name") ;;
      ledger) RECORD_LEDGER="$value" ;;
      no-ledger) RECORD_NO_LEDGER=true ;;
      app) APPS_STOPPED+=("$value"$'\t'"$name") ;;
      database) FILES_DATABASES+=("$value"$'\t'"$name") ;;
      untouched) FILES_UNTOUCHED+=("$value"$'\t'"$name") ;;
    esac
  done < "$(record_file)"
}

write_record() {  # write_record STATE
  local file new svc gvol folders=":$FILES_PATHS:" at
  # The folders of the snapshot alone: a repeat adds the databases again.
  for at in ${FILES_DATABASES[@]+"${FILES_DATABASES[@]%%$'\t'*}"}; do folders="${folders/":$at:"/:}"; done
  folders="${folders#:}" folders="${folders%:}"
  file="$(record_file)" new="$RESTORE_UNFINISHED_DIR/.$SERVICE_NAME.new"
  if ! { install -d -m 0700 "$RESTORE_UNFINISHED_DIR" && {
           printf 'snapshot\t%s\nstate\t%s\n' "$FILES_SNAP" "$1"
           [[ -z "$FILES_SNAP" ]] || printf 'folder\t%s\n' "${folders//:/$'\n'folder$'\t'}"
           [[ ${#FILES_DATABASES[@]} -eq 0 ]] || printf 'database\t%s\n' "${FILES_DATABASES[@]}"
           [[ ${#FILES_UNTOUCHED[@]} -eq 0 ]] || printf 'untouched\t%s\n' "${FILES_UNTOUCHED[@]}"
           [[ -z "$COMPONENT" ]] || printf 'component\t%s\n' "$COMPONENT"
           [[ -z "$RESTORE_HOST" ]] || printf 'host\t%s\n' "$RESTORE_HOST"
           [[ ${#UPDATES[@]} -eq 0 ]] || printf 'update\t%s\n' "${UPDATES[@]}"
           [[ ${#DUMP_SNAPS[@]} -eq 0 ]] || printf 'dump\t%s\n' "${DUMP_SNAPS[@]}"
           [[ ${#DBS_KEPT[@]} -eq 0 ]] || printf 'kept\t%s\n' "${DBS_KEPT[@]}"
           if [[ -n "$FILES_GWS" ]]; then
             [[ -z "$GATEWAY_LEDGER_DIR" ]] || printf 'ledger\t%s\n' "$GATEWAY_LEDGER_DIR"
             if "$NO_GATEWAY_LEDGER" || [[ -n "$GATEWAY_NO_RECORD" ]]; then printf 'no-ledger\n'; fi
           fi
           while IFS=$'\t' read -r svc gvol _; do
             [[ -n "$svc" ]] || continue
             if ledger_to_place "$svc" "$gvol"; then
               printf 'gateway\t%s\tledger\n' "$svc"
             elif [[ " $GATEWAY_NO_RECORD " == *" $svc "* ]]; then
               printf 'gateway\t%s\tno-record\n' "$svc"
             else
               printf 'gateway\t%s\n' "$svc"
             fi
           done <<< "$FILES_GWS"
           [[ ${#APPS_STOPPED[@]} -eq 0 ]] || printf 'app\t%s\n' "${APPS_STOPPED[@]}"
         } > "$new" && sync "$new" && mv -f -- "$new" "$file" && sync "$RESTORE_UNFINISHED_DIR"; }; then
    warn "[$SERVICE_NAME] The record of this restore could not be written to $file."
    return 1
  fi
  RECORD_STATE="$1" FILES_BEGUN=true
}

remove_record() {
  rm -f -- "$(record_file)" "$RESTORE_UNFINISHED_DIR/.$SERVICE_NAME.new" "$(aside_file)"
  FILES_BEGUN=false
  forget_record
}

clear_staging() { rm -rf -- "${RESTORE_STAGING_DIR:?}" "${RESTORE_STAGING_DIR:?}".{read,new}; }

# keep_staged ID and load_staged ID: what --stage found out about the snapshot
# that it read, for --staged. A folder without it was not read in full.
keep_staged() {
  local v
  for v in "$FILES_SNAP" "$FILES_PATHS" "$FILES_SQLITE" "$FILES_LIVE"; do
    if [[ -z "$v" || "$v" == *$'\n'* ]]; then
      warn "[$SERVICE_NAME] The snapshot has a folder whose name holds a line break, so it cannot be restored in this way."
      return 1
    fi
  done
  (umask 077; printf '%s\n' "$FILES_SNAP" "$FILES_PATHS" "$FILES_SQLITE" "$FILES_LIVE" ${FILES_DATABASES[@]+"${FILES_DATABASES[@]}"} \
     ${FILES_UNTOUCHED[@]+"${FILES_UNTOUCHED[@]/#/untouched$'\t'}"} > "$RESTORE_STAGING_DIR.new") \
    && sync && mv -f "$RESTORE_STAGING_DIR.new" "$RESTORE_STAGING_DIR.read" && sync
}
load_staged() {
  local -a had=()
  local line
  mapfile -t had 2> /dev/null < "$RESTORE_STAGING_DIR.read" || true
  if [[ ${#had[@]} -lt 4 || "${had[0]}" != "$1" || ! -d "$RESTORE_STAGING_DIR" ]]; then
    warn "[$SERVICE_NAME] The snapshot $1 has not been read into $RESTORE_STAGING_DIR, so nothing has been stopped or restored."
    return 1
  fi
  FILES_SNAP="${had[0]}" FILES_PATHS="${had[1]}" FILES_SQLITE="${had[2]}" FILES_LIVE="${had[3]}" FILES_DATABASES=() FILES_UNTOUCHED=()
  for line in "${had[@]:4}"; do
    if [[ "$line" == untouched$'\t'* ]]; then FILES_UNTOUCHED+=("${line#*$'\t'}"); else FILES_DATABASES+=("$line"); fi
  done
  no_update_unfinished || return 1
  FILES_GWS="$(gateways_for_paths "$FILES_PATHS")" || return 1
  if [[ -n "$FILES_GWS" ]]; then
    warn "[$SERVICE_NAME] The snapshot holds the data of a sign-in gateway, so nothing has been stopped or restored."
    return 1
  fi
  if ! FILES_VOLUMES="$(docker_places)"; then
    warn "[$SERVICE_NAME] Docker did not list its volumes, so nothing has been stopped or restored."
    return 1
  fi
}

app_names() { printf '%s\n' ${APPS_STOPPED[@]+"${APPS_STOPPED[@]}"} | cut -f2 | paste -sd ' ' -; }

report_unfinished() {  # report_unfinished [SERVICE]: of every service, or of all but SERVICE
  local f
  # The engine puts the data back itself, and nobody has to finish anything.
  ! "$STAGED" || return 0
  for f in "$RESTORE_UNFINISHED_DIR"/*; do
    [[ -f "$f" && "${f##*/}" != "${1:-}" ]] || continue
    warn "The last restore of '${f##*/}' did not finish. Until it does, '${f##*/}' is not backed up and the server deploys nothing."
    warn "  To finish the restore, run: $RESTORE_COMMAND --service ${f##*/}"
    warn "  To leave the files as they are, run: $RESTORE_COMMAND --service ${f##*/} --give-up"
  done
}

# ledger_to_place SERVICE GUARD-VOLUME: whether this gateway's ledger copy has
# still to be put in place. --no-gateway-ledger lets one without a copy past.
ledger_to_place() {
  local src
  [[ -n "$GATEWAY_LEDGER_DIR" && "$2" != "-" && " $LEDGERS_PLACED " != *" $1 "* ]] || return 1
  src="$(ledger_copy "$2")"
  [[ -f "$src" && ! -L "$src" ]] || ! "$NO_GATEWAY_LEDGER"
}

# say_give_up [WHY]: the command that ends an unfinished restore.
say_give_up() { warn "  ${1:-To leave the files as they are, run}: $RESTORE_COMMAND --service $SERVICE_NAME --give-up"; }

# repeat_options: a restore after one that did not finish is the same restore,
# so its part, snapshots, host and gateway ledger come from the record. Other
# options are refused. A --target of another name leaves everything live alone,
# so it goes on as if there were no record.
repeat_options() {
  local other="" id
  "$RECORD_FOUND" || return 0
  if [[ -n "$TARGET_DB_ARG" && "$TARGET_DB_ARG" != "${DB_NAME:-}" && ",${BACKUP_DUMPS:-}," != *":$TARGET_DB_ARG,"* ]]; then
    forget_record
    return 0
  fi
  [[ -z "$COMPONENT" || "$COMPONENT" == "$RECORD_COMPONENT" ]] || other+=" --component"
  [[ -z "$RESTORE_HOST" || "$RESTORE_HOST" == "$RECORD_HOST" ]] || other+=" --host"
  # A record without a snapshot of the files belongs to a restore of a
  # database alone.
  ! "$NO_FILES" || [[ -z "$RECORD_SNAP" ]] || other+=" --no-files"
  if [[ "$SNAPSHOT" != latest ]]; then
    for id in "$RECORD_SNAP" ${DUMP_SNAPS[@]+"${DUMP_SNAPS[@]#*$'\t'}"} none; do [[ "$id" != "$SNAPSHOT"* ]] || break; done
    [[ "$id" != none ]] || other+=" --snapshot"
  fi
  if [[ ${#RECORD_GATEWAYS[@]} -gt 0 ]]; then
    [[ -z "$GATEWAY_LEDGER_DIR" || "$GATEWAY_LEDGER_DIR" == "$RECORD_LEDGER" ]] || other+=" --gateway-ledger-dir"
    ! "$NO_GATEWAY_LEDGER" || "$RECORD_NO_LEDGER" || other+=" --no-gateway-ledger"
  fi
  if [[ -n "$other" ]]; then
    warn "[$SERVICE_NAME] The last restore did not finish, and it was started with other options than these:$other. Nothing more has been restored."
    warn "  To finish the restore, run: $RESTORE_COMMAND --service $SERVICE_NAME"
    say_give_up
    return 1
  fi
  if [[ "$RECORD_STATE" != placed && -n "$RECORD_LEDGER" && ! -d "$RECORD_LEDGER" ]]; then
    warn "[$SERVICE_NAME] The last restore did not finish, and its --gateway-ledger-dir, $RECORD_LEDGER, is no longer there. Put the folder back, and restore again."
    say_give_up
    return 1
  fi
  COMPONENT="$RECORD_COMPONENT" RESTORE_HOST="$RECORD_HOST" SNAPSHOT=latest
  [[ -n "$RECORD_SNAP" ]] || NO_FILES=true
  if [[ ${#RECORD_GATEWAYS[@]} -gt 0 ]]; then GATEWAY_LEDGER_DIR="$RECORD_LEDGER" NO_GATEWAY_LEDGER="$RECORD_NO_LEDGER"; fi
}

# say_database_kept LIVE KEPT: the commands that put a kept database back.
say_database_kept() {
  warn "  If '$1' is missing, the database as it was is '$2'. Put it back with: ALTER DATABASE \"$2\" RENAME TO \"$1\";"
  warn "  To run that command, first run: $(psql_command)"
}

# kept_names LIVE: every name that LIVE of CONTAINER_NAME is kept under, the
# oldest first. Each run that was killed can have added one.
kept_names() {
  local entry container live kept
  for entry in ${DBS_KEPT[@]+"${DBS_KEPT[@]}"}; do
    IFS=$'\t' read -r container _ live kept <<< "$entry"
    [[ "$container $live" != "$CONTAINER_NAME $1" ]] || printf '%s\n' "$kept"
  done
}

# say_kept LIVE NAME...: the kept copies of LIVE, the oldest first.
say_kept() {
  local live="$1"
  shift
  case $# in
    0) ;;
    1) warn "[$SERVICE_NAME] The database as it was before the restore is kept as '$1'." ;;
    *) warn "[$SERVICE_NAME] The restore was repeated, so $# copies of the database '$live' are kept. From the oldest to the newest they are: $*. The oldest is the database as it was before the restore." ;;
  esac
}

# put_back_database LIVE: an unfinished restore had renamed LIVE. The newest of
# its kept copies gets the name back, unless a database has that name again.
# DBS_KEPT then holds the copies that are still kept.
put_back_database() {
  local entry container live kept newest="" rc=0
  local -a names=() left=()
  while IFS= read -r kept; do [[ -z "$kept" ]] || names+=("$kept"); done <<< "$(kept_names "$1")"
  [[ ${#names[@]} -gt 0 ]] || return 0
  if ! _psql_admin template1 --tuples-only --command "SELECT 1" > /dev/null 2>&1; then
    warn "[$SERVICE_NAME] The restore did not finish, and restore.sh could not reach $CONTAINER_NAME, so the database '$1' may be missing."
    warn "  To start the container, run: docker start $CONTAINER_NAME"
    say_database_kept "$1" "${names[${#names[@]}-1]}"
    [[ ${#names[@]} -eq 1 ]] || say_kept "$1" "${names[@]}"
    return 1
  fi
  for entry in "${DBS_KEPT[@]}"; do
    IFS=$'\t' read -r container _ live kept <<< "$entry"
    if [[ "$container $live" == "$CONTAINER_NAME $1" ]]; then
      db_exists "$kept" || continue
      newest="$kept"
    fi
    left+=("$entry")
  done
  if [[ -n "$newest" ]] && ! db_exists "$1"; then
    _rename_db "$newest" "$1" || true
    if db_exists "$1" && ! db_exists "$newest"; then
      warn "[$SERVICE_NAME] The live database is $1, renamed back from $newest."
      for entry in "${!left[@]}"; do [[ "${left[$entry]}" != "$CONTAINER_NAME"$'\t'*$'\t'"$newest" ]] || unset "left[$entry]"; done
    else
      warn "[$SERVICE_NAME] The restore did not finish, and no database is named '$1'."
      say_database_kept "$1" "$newest"
      rc=1
    fi
  fi
  DBS_KEPT=(${left[@]+"${left[@]}"})
  names=()
  while IFS= read -r kept; do [[ -z "$kept" ]] || names+=("$kept"); done <<< "$(kept_names "$1")"
  [[ $rc -ne 0 && ${#names[@]} -eq 1 ]] || say_kept "$1" ${names[@]+"${names[@]}"}
  return "$rc"
}

# service_setting NAME: one setting of the service's file, for give_up, which
# does not read the file for itself.
service_setting() {
  (set +eu; trap - ERR
   # shellcheck source=/dev/null
   source "$SERVICES_DIR/$SERVICE_NAME.env" > /dev/null 2>&1; printf '%s' "${!1:-}") || true
}

# give_up: a person will not finish the last restore of SERVICE_NAME.
give_up() {
  local svc word stopped="" why line entry live kept="" seen="" others again state ledger_dir updates
  local -a gateways=() steps=()
  read_record
  if ! "$RECORD_FOUND"; then
    "$DRY_RUN" || clear_staging
    info "[$SERVICE_NAME] No restore of '$SERVICE_NAME' is unfinished."
    return 0
  fi
  case "$RECORD_STATE" in
    prepared) info "[$SERVICE_NAME] The restore had not begun to change anything, so the folders and databases are as they were before it." ;;
    placed) info "[$SERVICE_NAME] Every file to restore from the snapshot $RECORD_SNAP is in place." ;;
    *) warn "[$SERVICE_NAME] The restore stopped before it had finished. Some files and databases may be from the snapshot ${RECORD_SNAP:-${DUMP_SNAPS[0]#*$'\t'}}, and the others are from before the restore." ;;
  esac
  if "$DRY_RUN"; then
    info "  (dry-run mode — no changes will be made)"
    return 0
  fi
  # The newest rows of a database that was not replaced can be in a side file
  # that was set aside.
  if ! why="$(python3 -I "$FILES_HELPER" undo "$(aside_file)" 2>&1)"; then
    warn "[$SERVICE_NAME] The -wal, -shm or -journal file of a database could not be put back, so the restore has not been given up:"
    while IFS= read -r line; do warn "  $line"; done <<< "$why"
    return 1
  fi
  [[ -z "$why" ]] || while IFS= read -r line; do warn "[$SERVICE_NAME] $line"; done <<< "$why"
  if [[ ${#FILES_DATABASES[@]} -gt 0 ]]; then
    if ! why="$(docker_places)" || ! kept="$(python3 -I "$FILES_HELPER" unkeep "$VOLUMES_DIR" "$why" "$(printf '%s\n' "${FILES_DATABASES[@]}" | cut -f 1,2)" 2>&1)"; then
      warn "[$SERVICE_NAME] The second name that the restore gave to a database could not be removed, so the restore has not been given up. Run the command again."
      [[ -z "$kept" ]] || while IFS= read -r line; do warn "  $line"; done <<< "$kept"
      return 1
    fi
  fi
  DB_PASSWORD="$(service_setting DB_PASSWORD)" PG_PASSWORD_INSIDE=false
  [[ -z "$(service_setting BACKUP_DUMPS)" ]] || PG_PASSWORD_INSIDE=true
  for entry in ${DBS_KEPT[@]+"${DBS_KEPT[@]}"}; do
    IFS=$'\t' read -r CONTAINER_NAME DB_USER live _ <<< "$entry"
    [[ "$seen" != *"|$CONTAINER_NAME $live|"* ]] || continue
    seen+="|$CONTAINER_NAME $live|"
    put_back_database "$live" || true
  done
  clear_staging
  [[ ${#APPS_STOPPED[@]} -eq 0 ]] || stopped="$(app_names)"
  state="$RECORD_STATE" ledger_dir="$RECORD_LEDGER" gateways=(${RECORD_GATEWAYS[@]+"${RECORD_GATEWAYS[@]}"})
  again="$RESTORE_COMMAND --service $SERVICE_NAME"
  # A plan with only files takes no --component without a snapshot.
  [[ -z "$RECORD_COMPONENT" || -z "$(service_setting BACKUP_DUMPS)" ]] || again+=" --component $RECORD_COMPONENT"
  [[ -z "$RECORD_HOST" ]] || again+=" --host $RECORD_HOST"
  ! "$RECORD_NO_LEDGER" || again+=" --no-gateway-ledger"
  # Until the files are in place, the engine still has its own snapshot.
  FILES_PATHS="$RECORD_PATHS" updates="$(engine_updates find | sed -n 's/^update\t//p' | paste -sd ' ' -)"
  if [[ "$state" != prepared ]]; then
    for entry in ${UPDATES[@]+"${UPDATES[@]}"}; do
      info "[$SERVICE_NAME] The data of '${entry%%$'\t'*}' as it was before the restore is kept in $ENGINE_SNAPSHOTS/${entry#*$'\t'}/present for up to 7 days."
    done
  fi
  while IFS= LC_ALL=C read -r live; do
    [[ -z "$live" ]] || info "[$SERVICE_NAME] The database '${live%.before-restore-*}' as it was before the restore is kept as '$live'."
  done <<< "$kept"
  remove_record
  others="$(report_unfinished)" why="[$SERVICE_NAME] The restore has been given up."
  if [[ -f "$SERVICES_DIR/$SERVICE_NAME.env" ]]; then
    if [[ -z "$others$updates" ]]; then why+=" The server deploys again, and '$SERVICE_NAME' is backed up again."
    else why+=" '$SERVICE_NAME' is backed up again."; fi
  elif [[ -z "$others$updates" ]]; then
    why+=" The server deploys again."
  fi
  info "$why"
  [[ -z "$others" ]] || printf '%s\n' "$others"
  if [[ -n "$updates" ]]; then
    warn "[$SERVICE_NAME] The update of '$updates' is still unfinished. The next deploy tries to put its data back as it was before the update. Do not start '$updates' before that deploy."
    [[ -n "$others" ]] || warn "  To deploy now, run: sudo vps-deploy"
  fi
  if [[ -n "$stopped" ]]; then
    warn "[$SERVICE_NAME] The containers that the restore stopped have not been started. To start them${updates:+ after that deploy}, run: docker start $stopped"
  fi
  # The gateway comes last, because a deploy can start it within minutes.
  for entry in ${gateways[@]+"${gateways[@]}"}; do
    IFS=$'\t' read -r svc word <<< "$entry"
    if [[ "$word" == ledger && "$state" != prepared ]]; then
      warn "[$SERVICE_NAME] The record of removals for the sign-in gateway '$svc' was not put back, so access that was removed since the backup may come back. Do not start the gateway. The next deploy starts the gateway and may come within minutes, so put the record back before then:"
      [[ -d "$ledger_dir" ]] || warn "  First put back the folder $ledger_dir, which is no longer there."
      warn "  $again --gateway-ledger-dir $(printf '%q' "$ledger_dir")"
      warn "[$SERVICE_NAME] If a deploy has started the gateway already, check which recorded removals do not hold. Run these commands as root:"
      gateway_commands "$svc" -check-revocations
      continue
    fi
    case "$state" in
      prepared) steps=(up) ;;
      placed) steps=(up -check-revocations) ;;
      *) steps=(-after-restore up) ;;
    esac
    warn "[$SERVICE_NAME] The sign-in gateway '$svc' may be stopped, and the next deploy may start it within minutes. Run these commands as root before then, in this order:"
    gateway_commands "$svc" "${steps[@]}"
  done
}

# docker_places: one JSON line, [name, driver, options], for each volume, and
# one, "folder", for each folder that a container can write to.
docker_places() {
  local names ids found
  command -v docker > /dev/null 2>&1 || return 0
  # One can be removed between two commands, so they are repeated.
  for _ in 1 2 3; do
    if ! names="$(docker volume ls --quiet)" || ! ids="$(docker ps --all --quiet --no-trunc)"; then
      sleep 1
      continue
    fi
    # shellcheck disable=SC2086  # one argument for each volume or container
    if found="$({ [[ -z "$names" ]] || docker volume inspect --format '[{{json .Name}},{{json .Driver}},{{json .Options}}]' -- $names; } 2> /dev/null &&
                { [[ -z "$ids" ]] || docker inspect --type container --format '{{range .Mounts}}{{if .RW}}{{if .Source}}{{json .Source}}{{"\n"}}{{end}}{{end}}{{end}}' -- $ids; } 2> /dev/null)"; then
      grep . <<< "$found" | sort -u || true
      return 0
    fi
  done
  return 1
}

# apps_using PATHS GATEWAYS [SINCE]: one line, "id TAB name TAB removed when
# stopped" (true, false or private), for each running container that mounts one of the colon-separated
# PATHS, a folder inside it or a folder above it. A container of a gateway (a
# gateways_for_paths line) is left to gateway_stop, and one of DATABASES keeps
# running. The oldest comes first, so that a container starts after one whose
# network it shares.
# With SINCE, a time, it is each one that started after then, running or not.
# Of one that is already removed, Docker's events (the last 256) still tell the
# volumes but no other folder, so it counts too when PATHS are not all volumes.
# When it fails, it prints the name of the container whose folder has links that
# could not be resolved, or nothing.
apps_using() {
  local ids found events=""
  local -a all=()
  command -v docker > /dev/null 2>&1 || return 0
  if [[ -n "${3:-}" ]]; then
    all=(--all)
    events="$(docker events --since "$3" --until "$(utc_now)" --filter event=start --filter event=mount --format '{{json .}}')" || return 1
  fi
  for _ in 1 2 3; do
    # Docker may not answer once, on a server that is busy.
    ids="$(docker ps ${all[@]+"${all[@]}"} --quiet --no-trunc)" || { sleep 1; continue; }
    [[ -n "$ids$events" ]] || return 0
    # shellcheck disable=SC2086  # one argument for each container
    if found="$([[ -z "$ids" ]] || docker inspect --type container --format '[{{json .Id}},{{json .Name}},{{json .HostConfig.AutoRemove}},{{json .Config.Labels}},{{json .Mounts}},{{json .State.StartedAt}}]' -- $ids 2> /dev/null)"; then
      python3 -c '
import json, os, sys
paths, gateways, volumes, since, events, *databases = sys.argv[1:]
gateways = {line.split("\t")[0] for line in gateways.splitlines()}
def forms(p):
    return {os.path.normpath("/" + p.lstrip("/")), os.path.realpath(p)}
def forms_of(container, p):
    try:
        return forms(p)
    except (OSError, RecursionError):
        print(container)
        sys.exit(1)
def inside(a, b):
    return b == "/" or a == b or a.startswith(b + "/")
restored = set().union(*(forms(p) for p in paths.split(":") if p))
def order(time):
    second, _, part = time.rstrip("Z").partition(".")
    return second, part.ljust(9, "0")
found = [json.loads(line) for line in reversed(sys.stdin.read().splitlines()) if line]
if since:
    found = [f for f in found if order(f[5]) >= order(since)]
elsewhere = not all(any(inside(r, v) for v in forms(volumes)) for r in restored)
started, mounted, here, using = {}, {}, {f[0] for f in found}, []
for event in map(json.loads, events.splitlines()):
    actor = event["Actor"]
    attributes = actor.get("Attributes") or {}
    if event["Type"] == "container":
        started[actor["ID"]] = attributes
    elif event["Type"] == "volume":
        mounted.setdefault(attributes.get("container"), []).append({"Type": "volume", "Name": actor["ID"]})
for cid, attributes in started.items():
    if cid not in here:
        mounts = mounted.get(cid, []) + [{"Source": "/"}] * elsewhere
        found.append([cid, attributes.get("name", cid), True, attributes, mounts, ""])
for cid, name, removed, labels, mounts, _ in found:
    name = name.lstrip("/")
    label = lambda key: (labels or {}).get("com.docker.compose." + key)
    if label("project") == "deploy" and label("service") in gateways and label("oneoff") != "True" or name in databases:
        continue
    used = set()
    for m in mounts or []:
        if m.get("Source"):
            used |= forms_of(name, m["Source"])
        if m.get("Type") == "volume" and m.get("Name"):
            used |= forms_of(name, volumes + "/" + m["Name"] + "/_data")
    if any(inside(u, r) or inside(r, u) for u in used for r in restored):
        # A new version that the deploy engine was checking is not started again.
        private = "vps-scaffold.private-check-of" in (labels or {})
        using.append((cid, name, "private" if private else "true" if removed else "false"))
for line in using:
    print(*line, sep="\t")
' "$1" "$2" "$VOLUMES_DIR" "${3:-}" "$events" ${DATABASES[@]+"${DATABASES[@]}"} <<< "$found"
      return
    fi
  done
  return 1
}

utc_now() { python3 -c 'import datetime; print(datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"))'; }

# say_unlisted CONTAINER: why apps_using failed.
say_unlisted() {
  if [[ -n "$1" ]]; then
    warn "[$SERVICE_NAME] The links in a folder of the container '$1' could not be resolved, so restore.sh cannot tell whether the container uses the folders to restore. Stop the container, and restore again."
  else
    warn "[$SERVICE_NAME] Docker did not list its containers, so restore.sh cannot tell which of them use the folders to restore."
  fi
}

# no_app_uses [SINCE]: whether no container uses the files now, or has used
# them since SINCE.
no_app_uses() {
  local found
  if ! found="$(apps_using "$FILES_PATHS:$FILES_LIVE" "$FILES_GWS")"; then
    say_unlisted "$found"
    return 1
  fi
  if [[ -n "$found" ]]; then
    warn "[$SERVICE_NAME] These containers are running and use the folders to restore: $(cut -f2 <<< "$found" | paste -sd ' ' -)."
    return 1
  fi
  [[ -n "${1:-}" ]] || return 0
  if ! found="$(apps_using "$FILES_PATHS:$FILES_LIVE" "$FILES_GWS" "$1")"; then
    say_unlisted "$found"
    return 1
  fi
  [[ -n "$found" ]] || return 0
  warn "[$SERVICE_NAME] These containers ran during the restore, and may have changed the folders: $(cut -f2 <<< "$found" | paste -sd ' ' -)."
  return 1
}

# confirm_newer_data: once a restore has changed live data, its apps stay
# stopped. If something has started one since, what it saved is replaced by a
# repeat, so a person has to say so.
confirm_newer_data() {
  local found svc confirmation=""
  "$RECORD_FOUND" && [[ "$RECORD_STATE" != prepared ]] || return 0
  # When Docker does not answer, the restore stops before it moves a file.
  found="$(apps_using "$FILES_PATHS" "$FILES_GWS" | cut -f2)" || found=""
  while IFS=$'\t' read -r svc _; do
    [[ -n "$svc" ]] || continue
    case "$(gateway_container_health "$svc" < /dev/null)" in
      running|healthy|unhealthy|starting) found+=$'\n'"$svc" ;;
    esac
  done <<< "$FILES_GWS"
  [[ -n "$found" ]] || return 0
  warn "[$SERVICE_NAME] These containers have run since the last restore stopped: $(grep . <<< "$found" | paste -sd ' ' -). Anything that they have saved since then will be replaced."
  "$DRY_RUN" && return 0
  if [[ "${RESTORE_NO_CONFIRM:-false}" == "true" ]]; then
    warn "RESTORE_NO_CONFIRM=true — skipping confirmation prompt."
    return 0
  fi
  read -r -p "  Type the service name to confirm: " confirmation || true
  [[ "$confirmation" == "$SERVICE_NAME" ]] || die "The name does not match, so nothing more has been restored."
}

start_apps() {
  local entry id name others failed=""
  [[ ${#APPS_STOPPED[@]} -gt 0 ]] || return 0
  for entry in "${APPS_STOPPED[@]}"; do
    IFS=$'\t' read -r id name <<< "$entry"
    docker start "$id" > /dev/null || failed+=" $name"
  done
  APPS_STOPPED=()
  if [[ -n "$failed" ]]; then
    others="$(report_unfinished "$SERVICE_NAME")"
    warn "[$SERVICE_NAME] These containers could not be started again:$failed.$([[ -n "$others" ]] || echo " Deploy the server again to start its apps (sudo vps-deploy).")"
    [[ -z "$others" ]] || printf '%s\n' "$others"
    return 1
  fi
  info "[$SERVICE_NAME] The stopped containers are running again."
}

# _files_on_exit: a restore that ends early starts the containers again only
# if it has changed nothing. Otherwise it says which of them stay stopped.
_files_on_exit() {
  local svc stopped
  "$DRY_RUN" || "$STAGE_KEPT" || clear_staging || true
  "$FILES_BEGUN" || return 0
  if [[ "$RECORD_STATE" == prepared ]]; then
    start_apps || true
    for svc in $GATEWAY_STOPPED; do
      compose up -d "$svc" < /dev/null && continue
      warn "[$SERVICE_NAME] The sign-in gateway '$svc' could not be started. Run these commands as root:"
      gateway_commands "$svc" up
    done
    GATEWAY_STOPPED=""
    remove_record
    return 0
  fi
  stopped="$(app_names)${GATEWAY_STOPPED:+ $GATEWAY_STOPPED}"
  "$STAGED" || [[ "$RECORD_STATE" == placed || -z "$stopped" ]] || warn "[$SERVICE_NAME] These containers stay stopped: ${stopped# }."
  report_unfinished
}

# in_repository TAG ID: whether the snapshot of an unfinished restore is still
# there.
in_repository() {
  local listed
  if ! listed="$(restic snapshots --tag "$1" --json 2> /dev/null)"; then
    repository_unread
    return 1
  fi
  if ! python3 -c 'import json, sys; sys.exit(sys.argv[1] not in {s["id"] for s in json.load(sys.stdin) or []})' "$2" <<< "$listed"; then
    warn "[$SERVICE_NAME] The last restore did not finish, and its snapshot $2 is no longer in the backup repository. Nothing more has been restored."
    # Only a plan's folders can be restored from another snapshot than the latest.
    if [[ "$1" == "$SERVICE_NAME-files" && -z "${BACKUP_DUMPS:-}" && ( -n "${DB_NAME:-}" || -z "${SQLITE_REQUIRED:-}" ) ]]; then
      say_give_up "To restore the latest snapshot, first run"
    else
      warn "  To see the snapshots that can be restored, run: $RESTORE_COMMAND --service $SERVICE_NAME --list"
      say_give_up "To restore one of them, first run"
    fi
    return 1
  fi
}

# dump_snapshot TAG: the snapshot chosen for the dump TAG, if there is one.
dump_snapshot() {
  local entry
  for entry in ${DUMP_SNAPS[@]+"${DUMP_SNAPS[@]}"}; do
    [[ "${entry%%$'\t'*}" != "$1" ]] || printf '%s\n' "${entry#*$'\t'}"
  done
}

# choose_dump TAG: choose the dump's snapshot, before anything is stopped. An
# unfinished restore has chosen it already.
choose_dump() {
  local snap
  snap="$(dump_snapshot "$1")"
  if [[ -n "$snap" ]]; then
    in_repository "$1" "$snap"
    return
  fi
  if ! snap="$(resolve_snapshot "$1" 2>&1)"; then
    warn "[$SERVICE_NAME] ${snap##*$'\n'} Nothing$(more) has been restored."
    return 1
  fi
  DUMP_SNAPS+=("$1"$'\t'"$snap")
}

# check_gateway_records GATEWAYS SELECTOR...: refuse, before anything is
# stopped, a restore of a gateway (a gateways_for_paths line) that lacks the
# record of removals it needs, or that was given the record of another gateway.
# The dry run makes the same check. It fills
# GATEWAY_NO_RECORD, and a guard volume of "-" is skipped.
check_gateway_records() {
  local gws="$1" svc gvol dvol src snap_time lineage why
  shift
  [[ -n "$gws" ]] || return 0
  snap_time="$(restic snapshots "$@" --json 2>/dev/null \
    | python3 -c '
import datetime, json, re, sys
s = json.load(sys.stdin)
if not s:
    sys.exit(1)
# restic gives the time in the zone of the server that made the backup.
t = datetime.datetime.fromisoformat(re.sub(r"\.\d+", "", s[-1]["time"]).replace("Z", "+00:00"))
print(t.astimezone(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))
' 2>/dev/null || echo unknown)"
  while IFS=$'\t' read -r svc gvol dvol; do
    [[ -n "$svc" && "$gvol" != "-" ]] || continue
    src="$(ledger_copy "$gvol")" why=""
    lineage="$(backup_lineage "$dvol" "$@")" || { why="$lineage"; lineage=""; }
    if [[ -n "$GATEWAY_LEDGER_DIR" && -f "$src" && ! -L "$src" ]]; then
      if [[ -n "$why" ]] || ! guard_record_reaches "$(dirname "$src")" any "$lineage"; then
        warn "[$SERVICE_NAME] restore.sh could not match this backup of the gateway '$svc' to the copy for $gvol in --gateway-ledger-dir, because ${why:-the copy belongs to another gateway}. Nothing has been stopped or restored. Pass the copy that belongs to the backup, or take the copy out and add --no-gateway-ledger to restore without one."
        return 1
      fi
      info "[$SERVICE_NAME] Gateway '$svc': the backup was taken at $snap_time, and the ledger copy for $gvol reaches $(ledger_newest "$src")."
    elif [[ -n "$GATEWAY_LEDGER_DIR" ]] && ! "$NO_GATEWAY_LEDGER"; then
      warn "[$SERVICE_NAME] --gateway-ledger-dir has no copy for $gvol (the guard of '$svc'), so nothing has been stopped or restored. Pass the right copy, or add --no-gateway-ledger to restore without it."
      return 1
    elif [[ -n "$why" ]] || ! guard_record_reaches "$VOLUMES_DIR/$gvol/_data/ledger" "$snap_time" "$lineage"; then
      # scripts/restore.sh asks for the record before a rebuild, and a
      # drill goes without one, so only a restore run directly is refused.
      if ! "$NO_GATEWAY_LEDGER" && [[ "${RESTORE_START_DATABASES:-}" != true ]]; then
        warn "[$SERVICE_NAME] restore.sh could not match this backup to this server's record of removals for the gateway '$svc', because ${why:-the record holds nothing of the gateway in the backup from before the backup was taken}. Nothing has been stopped or restored. Pass the record with --gateway-ledger-dir DIR, or restore without it with --no-gateway-ledger."
        return 1
      fi
      GATEWAY_NO_RECORD+=" $svc"
    fi
  done <<< "$gws"
}

# folders_to_restore ID HELD: which of the paths HELD of a snapshot are restored,
# as "restore-files.py folders" prints them. A folder that the service does not
# back up now can belong to another app. A repeat restores what the first run did.
folders_to_restore() {
  local stage path inner listed=""
  local -a ask=()
  stage="$(sqlite_staging)" || return 1
  if [[ ":$2:" == *":$stage:"* ]]; then
    listed="$(restic ls --json --recursive "$1" "$stage" 2> /dev/null)" || return 1
  fi
  # A folder inside one that the snapshot holds can still be missing in it.
  inner="$(python3 -I "$FILES_HELPER" inner "$2" "$stage" "${RECORD_PATHS:-$BACKUP_PATHS}")" || return 1
  if [[ -n "$inner" ]]; then
    while IFS= LC_ALL=C read -r path; do ask+=("$path"); done <<< "$inner"
    listed+=$'\n'"$(restic ls --json "$1" "${ask[@]}" 2> /dev/null)" || return 1
  fi
  python3 -I "$FILES_HELPER" folders "$2" "$stage" "${RECORD_PATHS:-$BACKUP_PATHS}" <<< "$listed"
}
restored_paths() { sed -n 's/^restore\t//p' <<< "$1" | paste -sd: -; }

# note_folders LINE: say that the folders of the snapshot and of the settings
# differ. During a rebuild the line is also kept, for the summary at its end.
RESTORE_FOLDER_NOTES="${RESTORE_FOLDER_NOTES:-/var/lib/vps-backup/rebuild-folders}"
# In a rebuild, one line for each database of FILES_UNTOUCHED, for the end.
RESTORE_BY_HAND_NOTES="${RESTORE_BY_HAND_NOTES:-$(dirname "$RESTORE_FOLDER_NOTES")/rebuild-by-hand}"
note_folders() {
  warn "$1"
  if [[ "${RESTORE_START_DATABASES:-}" == true ]] && ! "$DRY_RUN"; then printf '%s\n' "$1" >> "$RESTORE_FOLDER_NOTES"; fi
}

# confirm_missing FOLDERS: a folder that the snapshot does not hold keeps its
# data, and so does a volume in UNCOVERED, so the app may then see data of two
# different times. A person confirms it. A rebuild goes on, because a new server
# has no data that could be mixed in.
confirm_missing() {
  local confirmation="" line
  [[ -n "$1$UNCOVERED" ]] || return 0
  [[ -z "$1" ]] || note_folders "[$SERVICE_NAME] The snapshot does not hold these folders: $1. They keep their present data, which may not fit the restored data."
  while IFS= read -r line; do [[ -z "$line" ]] || warn "$line"; done <<< "$UNCOVERED"
  if "$DRY_RUN" || "$KEEP_MISSING" || [[ "${RESTORE_START_DATABASES:-}" == true ]]; then return 0; fi
  if [[ "${RESTORE_NO_CONFIRM:-false}" == "true" ]] || ! read -r -p "  Type the service name to confirm: " confirmation; then
    warn "[$SERVICE_NAME] Nothing$(more) has been restored. To restore the rest, add --keep-missing-folders to this restore."
    return 1
  fi
  [[ "$confirmation" == "$SERVICE_NAME" ]] || die "The name does not match, so nothing$(more) has been restored."
}

# choose_snapshot [ID]: sets FILES_SNAP and FILES_HELD. ID is a full ID that
# the caller has found among this service's snapshots. Without one, the
# snapshot of an unfinished restore is used, or else the latest.
choose_snapshot() {
  local selected
  local -a selector=(latest --tag "${SERVICE_NAME}-files")
  if [[ -n "${1:-}" ]]; then
    selector=("$1")
  elif [[ -n "$RECORD_SNAP" ]]; then
    in_repository "${SERVICE_NAME}-files" "$RECORD_SNAP" || return 1
    info "[$SERVICE_NAME] The last restore did not finish, so this one uses the same snapshot, $RECORD_SNAP."
    selector=("$RECORD_SNAP")
  fi
  if ! selected="$(file_snapshot "${selector[@]}")" || [[ ! "$selected" =~ ^[0-9a-f]{64}:. ]]; then
    warn "[$SERVICE_NAME] The folders of the snapshot could not be read from the backup repository. Nothing$(more) has been restored."
    return 1
  fi
  FILES_SNAP="${selected%%:*}" FILES_HELD="${selected#*:}"
}

# sqlite_staging: where backup.sh put this service's SQLite copies, which is
# also where the snapshot holds them.
sqlite_staging() {
  python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "${SQLITE_STAGING_DIR:-/var/lib/vps-backup/sqlite}/$SERVICE_NAME"
}

# find_databases: set FILES_DATABASES, or refuse when a copy that an app made
# is in the snapshot and nothing says which file the app opens.
find_databases() {
  local listed found path copy at now kept
  [[ $((${#FILES_DATABASES[@]} + ${#FILES_UNTOUCHED[@]})) -eq 0 ]] || return 0  # a repeat uses the same places
  listed="$(restic ls --json --recursive "$FILES_SNAP" 2> /dev/null)" || { repository_unread; return 1; }
  if ! found="$(python3 -I "$LIVE_HELPER" find "$VOLUMES_DIR" "$FILES_PATHS" "$FILES_SQLITE" "$SERVICE_NAME" "${SQLITE_LIVE:-}" 2>&1 <<< "$listed")"; then
    if [[ "${RESTORE_START_DATABASES:-}" == true ]] && grep -qx 'Traceback (most recent call last):' <<< "$found"; then
      # A fault in the search. There is no live database to protect yet.
      found="${found##*$'\n'}"
      FILES_UNTOUCHED+=("-"$'\t-\t-\t'"${found//$'\t'/ }")
      warn "[$SERVICE_NAME] The search for the database that the app opens has failed (${found//$'\t'/ }). The restore puts every file in its own place."
      return 0
    fi
    warn "[$SERVICE_NAME] It is not certain that the app would open what this snapshot holds, so nothing has been stopped or restored:"
    while IFS= read -r path; do warn "  $path"; done <<< "$found"
    return 1
  fi
  now="$(date -u +%Y%m%dT%H%M%SZ)"
  while IFS=$'\t' LC_ALL=C read -r path copy at; do
    [[ -n "$path" ]] || continue
    if [[ "$path" == untouched ]]; then
      FILES_UNTOUCHED+=("$copy"$'\t'"$at")
      warn "[$SERVICE_NAME] The snapshot holds several copies that the app made of its database '$copy', and nothing says which one to use. The restore puts these copies in their own places, and leaves '$copy' as it is."
      continue
    fi
    if [[ "$path" == unsure ]]; then
      FILES_UNTOUCHED+=("-"$'\t'"$copy"$'\t'"$at")
      warn "[$SERVICE_NAME] The snapshot holds '$copy', which seems to be a copy that the app makes of its database, and nothing says for certain which file the app opens. The restore puts every file in its own place."
      continue
    fi
    kept="${path##*/}.before-restore-$now"
    FILES_DATABASES+=("$path"$'\t'"$kept"$'\t'"$copy")
    info "[$SERVICE_NAME] The snapshot holds the database '$path' only as a copy that the app made, '$copy'. The app made that copy at $at or earlier, so the copy holds nothing that was saved later. The restore puts the copy in the place of the database too."
    [[ ! -f "$path" ]] || info "[$SERVICE_NAME] The database that is there now is kept as '${path%/*}/$kept'."
  done <<< "$found"
  [[ ${#FILES_DATABASES[@]} -gt 0 ]] || return 0
  path="$(printf '%s\n' "${FILES_DATABASES[@]%%$'\t'*}" | paste -sd: -)"
  if ! found="$(gateways_for_paths "$path")"; then return 1; fi
  while IFS= read -r path; do
    if [[ -n "$path" && $'\n'"$FILES_GWS"$'\n' != *$'\n'"$path"$'\n'* ]]; then
      warn "[$SERVICE_NAME] The database that the app opens is in a volume of the sign-in gateway '${path%%$'\t'*}', whose folders this service does not back up. Nothing$(more) has been restored."
      return 1
    fi
  done <<< "$found"
}

# place_databases: in the private folder, a second copy of each of
# FILES_DATABASES, for the place where the app opens it. The rest of the
# restore then treats that place like any other path.
place_databases() {
  local entry path kept copy held why at side size live
  local -a sides placed=()
  [[ ${#FILES_DATABASES[@]} -gt 0 ]] || return 0
  for entry in "${FILES_DATABASES[@]}"; do
    IFS=$'\t' LC_ALL=C read -r path kept copy <<< "$entry"
    held="$RESTORE_STAGING_DIR$FILES_SQLITE$copy"
    [[ -f "$held" ]] || held="$RESTORE_STAGING_DIR$copy"
    if [[ "$(head -c 15 -- "$held" 2> /dev/null)" != "SQLite format 3" ]]; then
      warn "[$SERVICE_NAME] The file '$copy' in the snapshot is not an SQLite database, so nothing has been stopped or restored."
      return 1
    fi
    at="$RESTORE_STAGING_DIR$FILES_SQLITE$path" size="$(stat -c %s -- "$held")"
    # The newest rows of a file that was backed up as it stood can be in the
    # -wal or -journal file beside it. A copy that backup.sh made has neither.
    sides=()
    for side in -wal -journal; do
      if [[ -s "$held$side" ]]; then sides+=("$side"); size=$((size + $(stat -c %s -- "$held$side"))); fi
    done
    # What stands in the way there is found, and the space is counted, as for
    # the other files, before anything is stopped.
    if ! why="$(python3 -I -c 'import json, os, sys; print(json.dumps({"path": sys.argv[1], "type": "file", "size": int(sys.argv[2])}))' "$path" "$size" \
                | FILES_PATHS="$path" files_helper check 2>&1)"; then
      warn "[$SERVICE_NAME] The database that the app opens cannot be restored, so nothing has been stopped or restored:"
      while IFS= read -r entry; do warn "  $entry"; done <<< "$why"
      return 1
    fi
    live="$why"
    if ! mkdir -p "$(dirname "$at")" || ! rm -f -- "$at"{,-wal,-shm,-journal} || ! cp --sparse=always --reflink=auto -- "$held" "$at"; then
      warn "[$SERVICE_NAME] The database '$copy' could not be copied in $RESTORE_STAGING_DIR, so nothing has been stopped or restored."
      return 1
    fi
    if [[ ${#sides[@]} -gt 0 ]]; then
      for side in "${sides[@]}"; do cp -- "$held$side" "$at$side" || return 1; done
      if ! why="$(python3 -I "$LIVE_HELPER" fold "$at" 2>&1)"; then
        # The other files, and the other services of a rebuild, do not wait.
        why="${why##*$'\n'}"
        FILES_UNTOUCHED+=("$path"$'\t'"$copy"$'\t'"$(date -u -r "$held" '+%Y-%m-%d %H:%M:%S UTC')"$'\t'"The rows in the file '$copy${sides[0]}' could not be read (${why//$'\t'/ })")
        warn "[$SERVICE_NAME] The restore leaves the database '$path' as it is, because the rows in the file '$copy${sides[0]}' could not be read: $why"
        rm -f -- "$at"{,-wal,-shm,-journal}
        continue
      fi
    fi
    placed+=("$entry") FILES_LIVE+=":$live"
    FILES_PATHS+=":$path"
  done
  FILES_DATABASES=(${placed[@]+"${placed[@]}"})
  sync
}

files_helper() {  # files_helper MODE [PLAN]: restore-files.py with this snapshot
  python3 -I "$FILES_HELPER" "$1" "$VOLUMES_DIR" "$FILES_PATHS" "$FILES_SQLITE" "$RESTORE_STAGING_DIR" "$FILES_VOLUMES" "$(aside_file)" "${@:2}"
}

# engine_updates MODE [SERVICE NAME]...: the updates in the deploy engine's
# journal that were cut short before they opened, and whose data the restore
# would replace. The next deploy puts the engine's snapshot back over such data
# (docs/deploy-engine.md, "Updates that change data"). The engine does nothing
# with a record that it cannot read. NAME is a folder beside its snapshots.
#   find    one line for each: "update TAB service", and "volume TAB service TAB
#           volume TAB yes or no" for each of its volumes that the restore does
#           not replace: whether there is a copy from before the update.
#   keep    copy the present data of each SERVICE into NAME. The engine's
#           snapshot stays, and holds every volume afterwards, so that a deploy
#           after --give-up puts all the data back.
#   settle  the files are in place: the journal says that the data is back, so
#           that the next deploy only starts the app again, and then the
#           engine's snapshot is moved into NAME.
ENGINE_SNAPSHOTS="$(dirname "$VOLUMES_DIR")/backbar-snapshots"
engine_updates() {
  python3 -c '
import json, os, shutil, subprocess, sys
journal, paths, root, mode, *names = sys.argv[1:]
names = dict(zip(names[::2], names[1::2]))
def forms(p):
    return {os.path.normpath("/" + p.lstrip("/")), os.path.realpath(p)}
def beneath(a, b):
    return (a + "/").startswith(b.rstrip("/") + "/")
def sync(folder):
    fd = os.open(folder, os.O_RDONLY)
    os.fsync(fd)
    os.close(fd)
def copy(a, b):
    subprocess.run(["cp", "-a", "--", a, b], check=True)
try:
    with open(journal + "/current") as f:
        name = f.read().strip().removesuffix(".json")
    with open(f"{journal}/{name}.json") as f:
        record = json.load(f)
    safe = record.get("safe") or {}
except (OSError, ValueError):
    sys.exit()
paths = [p for p in paths.split(":") if p]
restored = set().union(*map(forms, paths))
# An app can change what a link leads to, so only the link that Docker may have
# for its own folder counts here.
docker = os.path.dirname(root)
whole = {os.path.normpath(p) for p in paths}
whole |= {os.path.realpath(docker) + p[len(docker):] for p in whole if p.startswith(docker + "/")}
def replaced(update):
    return update.get("phase") in ("placing", "checking", "checked", "restoring") and any(
        beneath(a, b) or beneath(b, a) for v in update.get("volumes") or [] for a in forms(v["path"]) for b in restored)
for service, update in sorted(safe.items()):
    if mode != "find" and service not in names:
        continue
    own = update.get("snapshot") or ""
    own = f"{root}/{own}" if own and "/" not in own else ""
    there = bool(own) and os.path.exists(own + "/meta.json")
    before = lambda v: there and os.path.lexists(own + "/volumes/" + v["name"])
    if mode == "find" and replaced(update):
        print("update", service, sep="\t")
        for v in update["volumes"]:
            back = there and update["phase"] == "restoring" and not before(v)
            if not back and not any(beneath(os.path.normpath(v["path"]), p) for p in whole):
                print("volume", service, v["name"], "yes" if before(v) else "no", sep="\t")
    elif mode == "keep" and replaced(update) and not os.path.lexists(f"{root}/{names[service]}"):
        kept = f"{root}/{names[service]}"
        os.umask(0o077)
        try:
            if os.path.lexists(kept + ".partial"):
                shutil.rmtree(kept + ".partial")
            os.makedirs(kept + ".partial/present")
            os.mkdir(kept + ".partial/back")
            for v in update["volumes"]:
                if not os.path.lexists(v["path"]):
                    continue
                copy(v["path"], kept + ".partial/present/" + v["name"])
                if there and not before(v):
                    # The engine has put this one back already.
                    copy(v["path"], kept + ".partial/back/" + v["name"])
                    os.sync()
                    os.rename(kept + ".partial/back/" + v["name"], own + "/volumes/" + v["name"])
                    sync(own + "/volumes")
            os.rmdir(kept + ".partial/back")
            os.sync()
            os.rename(kept + ".partial", kept)
            sync(root)
        except (OSError, subprocess.CalledProcessError) as e:
            print(e, file=sys.stderr)
            shutil.rmtree(kept + ".partial", ignore_errors=True)
            sys.exit(1)
    elif mode == "settle":
        if replaced(update):
            update["phase"] = "restored"
            update["replaced"] = True
            new = f"{journal}/.{name}.restore"
            with open(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
                json.dump(record, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.rename(new, f"{journal}/{name}.json")
            sync(journal)
        kept = f"{root}/{names[service]}"
        if update.get("phase") == "restored" and there and os.path.isdir(kept) and not os.path.lexists(kept + "/update"):
            os.rename(own, kept + "/update")
            sync(root)
' "$RESTORE_ENGINE_JOURNAL" "$FILES_PATHS" "$ENGINE_SNAPSHOTS" "$@"
}

# update_names: the arguments of engine_updates for UPDATES.
update_names() { UPDATE_NAMES=(); local e; for e in ${UPDATES[@]+"${UPDATES[@]}"}; do UPDATE_NAMES+=("${e%%$'\t'*}" "${e#*$'\t'}"); done; }

# no_update_unfinished: refuse a restore that the next deploy would undo, unless
# it is to replace the update. It names the volumes that keep the update's data.
no_update_unfinished() {
  local found word svc volume copied names="" where
  local -A yes=() no=()
  UNCOVERED=""
  found="$(engine_updates find)" || return 1
  [[ -n "$found" ]] || return 0
  names="$(sed -n 's/^update\t//p' <<< "$found" | paste -sd ' ' -)"
  if ! "$REPLACE_UPDATE" && [[ ${#UPDATES[@]} -eq 0 ]]; then
    warn "[$SERVICE_NAME] An update of '$names' did not finish. The next deploy tries to put its data back as it was before the update, so nothing$(more) has been restored."
    say_deploys_wait
    ledger_unplaced || warn "  To finish the update, run: sudo vps-deploy"
    warn "  If the update is still unfinished after that deploy, add --replace-unfinished-update to this restore. The present data is then kept for up to 7 days."
    return 1
  fi
  info "[$SERVICE_NAME] An update of '$names' did not finish. The restore first keeps a copy of its present data, and then replaces the data."
  # A repeat has the names, and the answer, of the first run.
  [[ ${#UPDATES[@]} -eq 0 ]] || return 0
  while IFS=$'\t' read -r word svc volume copied; do
    if [[ "$word" == update ]]; then
      # The daily timer deletes a folder with such a name after its time.
      UPDATES+=("$svc"$'\t'"$(date -u +%Y%m%dT%H%M%SZ)-$(od -An -N4 -tx1 /dev/urandom | tr -d ' \n')--$svc.before-restore")
    elif [[ "$copied" == yes ]]; then yes[$svc]+=" $volume"
    else no[$svc]+=" $volume"; fi
  done <<< "$found"
  for svc in $names; do
    [[ -n "${yes[$svc]:-}${no[$svc]:-}" ]] || continue
    where="a folder of $ENGINE_SNAPSHOTS whose name ends in --$svc.before-restore"
    UNCOVERED+="[$SERVICE_NAME] The restore does not replace all the data of these volumes of '$svc':${yes[$svc]:-}${no[$svc]:-}. What it does not replace stays as the unfinished update has left it."$'\n'
    [[ -z "${yes[$svc]:-}" ]] || UNCOVERED+="  Once the restore has finished, the data from before the update is kept for up to 7 days in update/volumes, in $where:${yes[$svc]}."$'\n'
    [[ -z "${no[$svc]:-}" ]] || UNCOVERED+="  The server has no copy from before the update of:${no[$svc]}."$'\n'
  done
}

# keep_unfinished_update: with every app stopped, copy the present data. Once
# the restore has changed something, the copy of the first run is the one.
keep_unfinished_update() {
  local e
  [[ ${#UPDATES[@]} -gt 0 && "$RECORD_STATE" == prepared ]] || return 0
  update_names
  if ! engine_updates keep "${UPDATE_NAMES[@]}"; then
    warn "[$SERVICE_NAME] The present data could not be copied, so nothing has been restored."
    return 1
  fi
  for e in "${UPDATES[@]}"; do info "[$SERVICE_NAME] The present data of '${e%%$'\t'*}' is kept in $ENGINE_SNAPSHOTS/${e#*$'\t'} for up to 7 days."; done
}

settle_updates() {
  [[ ${#UPDATES[@]} -gt 0 ]] || return 0
  update_names
  engine_updates settle "${UPDATE_NAMES[@]}" && return 0
  warn "[$SERVICE_NAME] The files are in place, but the deploy engine's record of the unfinished update could not be changed in $RESTORE_ENGINE_JOURNAL."
  return 1
}

# choose_folders: sets FILES_PATHS, what of FILES_HELD is restored, and names
# the rest.
choose_folders() {
  local why other
  if ! why="$(folders_to_restore "$FILES_SNAP" "$FILES_HELD")"; then
    repository_unread
    return 1
  fi
  FILES_PATHS="$(restored_paths "$why")"
  other="$(sed -n 's/^other\t//p' <<< "$why" | paste -sd ';' - | sed 's/;/; /g')"
  [[ -z "$other" ]] || note_folders "[$SERVICE_NAME] The snapshot also holds folders that '$SERVICE_NAME' does not back up now. They are not restored: $other."
  if [[ -z "$FILES_PATHS" ]]; then
    note_folders "[$SERVICE_NAME] The snapshot holds none of the folders that '$SERVICE_NAME' backs up now, so nothing$(more) has been restored. To move the data by hand, see docs/09-recovery.md, \"A snapshot of other folders\"."
    return 1
  fi
}

# confirm_folders: take the folders that the snapshot does not hold out of what
# "restore-files.py check" printed, FILES_LIVE, and have them confirmed.
confirm_folders() {
  local why
  if "$STAGE" && grep -q -a -E $'^(empty|missing)\t' <<< "$FILES_LIVE"; then
    warn "[$SERVICE_NAME] The backup does not hold every folder that '$SERVICE_NAME' backs up now, so nothing has been stopped or restored."
    return 1
  fi
  why="$(sed -n 's/^empty\t//p' <<< "$FILES_LIVE" | paste -sd ';' - | sed 's/;/; /g')"
  [[ -z "$why" ]] || note_folders "[$SERVICE_NAME] The snapshot does not hold these folders, and they are empty on this server: $why."
  confirm_missing "$(sed -n 's/^missing\t//p' <<< "$FILES_LIVE" | paste -sd ';' - | sed 's/;/; /g')" || return 1
  FILES_LIVE="$(sed '/^\(empty\|missing\)\t/d' <<< "$FILES_LIVE" | paste -sd: -)"
}

# find_file_snapshot: whether the service has a snapshot of its files. When a
# service with one database has none, its folders keep their data, which is
# confirmed like that of a missing folder, and BACKUP_PATHS is emptied.
find_file_snapshot() {
  local count
  [[ -z "$RECORD_SNAP" ]] || return 0
  count="$(count_file_snapshots)" || return 1
  [[ "$count" -lt 1 ]] || return 0
  if [[ -z "$DB_NAME" ]]; then
    note_folders "[$SERVICE_NAME] The backup repository holds no snapshot tagged $SERVICE_NAME-files, so nothing$(more) has been restored.$([[ -z "$BACKUP_DUMPS" || -n "$COMPONENT" ]] || echo " To restore the databases alone, add --no-files to this restore.")"
    return 1
  fi
  warn "[$SERVICE_NAME] The backup repository holds no snapshot tagged $SERVICE_NAME-files, so only the database can be restored."
  if ! "$RECORD_FOUND"; then
    FILES_PATHS="" FILES_SQLITE="$(sqlite_staging)" || return 1
    if ! FILES_VOLUMES="$(docker_places)"; then
      warn "[$SERVICE_NAME] Docker did not list its volumes, so nothing has been stopped or restored."
      return 1
    fi
    FILES_LIVE="$(files_helper check "$BACKUP_PATHS" < /dev/null)" || return 1
    confirm_folders || return 1
  fi
  BACKUP_PATHS=""
}

# prepare_files [SHOW_PATHS [ID]]: everything that can be done or refused
# before an app is stopped. --dry-run ends once the refusals have been checked.
prepare_files() {
  local line why rc=0
  local -a excludes=()
  if "$STAGED"; then
    load_staged "${2:-}" || return 1
    place_databases
    return
  fi
  choose_snapshot "${2:-}" || return 1
  FILES_SQLITE="$(sqlite_staging)" || return 1
  if "${1:-false}"; then info "  Snapshot paths: $FILES_HELD"; fi
  choose_folders || return 1
  no_update_unfinished || return 1
  FILES_GWS="$(gateways_for_paths "$FILES_PATHS")" || return 1
  if [[ -n "$FILES_GWS" ]]; then
    # The ledger copies are checked before anything is stopped.
    check_gateway_records "$FILES_GWS" "$FILES_SNAP" || return 1
    verify_release
  fi
  confirm_newer_data
  if [[ -n "$SQLITE_REQUIRED" && ( -z "$FILES_GWS" || -n "$BACKUP_DUMPS" ) ]]; then
    require_sqlite_copies "$FILES_SNAP" || return 1
  fi
  if ! FILES_VOLUMES="$(docker_places)"; then
    warn "[$SERVICE_NAME] Docker did not list its volumes, so nothing has been stopped or restored."
    return 1
  fi
  # An app that cannot be judged is named before anything is stopped.
  if ! why="$(apps_using "$FILES_PATHS" "$FILES_GWS")"; then
    say_unlisted "$why"
    return 1
  fi
  find_databases || return 1
  "$DRY_RUN" || clear_staging || return 1
  FILES_LIVE="$({ restic ls --json --recursive "$FILES_SNAP" || echo '{"unread": true}'; } | files_helper check "${RECORD_PATHS:-$BACKUP_PATHS}" 2>&1)" || rc=$?
  if [[ $rc -ne 0 ]]; then
    warn "[$SERVICE_NAME] These files cannot be restored, so nothing has been stopped or restored:"
    while IFS= read -r line; do warn "  $line"; done <<< "$FILES_LIVE"
    return 1
  fi
  confirm_folders || return 1
  "$DRY_RUN" && return 0

  if ! why="$(guard_excludes)"; then
    warn "[$SERVICE_NAME] The real path of $VOLUMES_DIR could not be read, so nothing has been stopped or restored."
    return 1
  fi
  while IFS= LC_ALL=C read -r line; do excludes+=("$line"); done <<< "$why"
  info "[$SERVICE_NAME] The restore now reads the snapshot $FILES_SNAP into $RESTORE_STAGING_DIR. The apps still run."
  if ! install -d -m 0700 "$RESTORE_STAGING_DIR" \
     || ! restic restore --sparse "$FILES_SNAP" --target "$RESTORE_STAGING_DIR" "${excludes[@]}"; then
    warn "[$SERVICE_NAME] The snapshot could not be read in full, so nothing has been stopped or restored."
    return 1
  fi
  if ! why="$(python3 -I "$FILES_HELPER" copies "$RESTORE_STAGING_DIR" "$FILES_SQLITE" "$FILES_PATHS" 2>&1)"; then
    warn "[$SERVICE_NAME] $why Nothing has been stopped or restored."
    return 1
  fi
  sync
  if "$STAGE"; then
    keep_staged || return 1
    STAGE_KEPT=true
    return 0
  fi
  place_databases
}

# stop_files_apps: write the record, then stop every container that uses the
# files. When one cannot be stopped, _files_on_exit starts the others again.
stop_files_apps() {
  local found id name removed deadline
  local -a ids=()
  # When Docker does not answer, no_app_uses below says so.
  found="$(apps_using "$FILES_PATHS:$FILES_LIVE" "$FILES_GWS")" || found=""
  while IFS=$'\t' read -r id name removed; do
    [[ -n "$id" ]] || continue
    ids+=("$id")
    if [[ "$removed" == true ]]; then
      warn "[$SERVICE_NAME] The container '$name' was started with --rm, so Docker removes the container when it stops, and restore.sh cannot start it again."
    elif [[ "$removed" != private && "$(printf '%s\n' ${APPS_STOPPED[@]+"${APPS_STOPPED[@]}"})" != *"$id"* ]]; then
      APPS_STOPPED+=("$id"$'\t'"$name")
    fi
  done <<< "$found"
  # What an earlier run changed stays changed until this one has finished.
  if [[ -z "$RECORD_STATE" || "$RECORD_STATE" == prepared ]]; then write_record prepared; else write_record changing; fi || return 1
  if [[ ${#ids[@]} -gt 0 ]]; then
    info "[$SERVICE_NAME] The restore now stops every container that uses the folders to restore: $(cut -f2 <<< "$found" | paste -sd ' ' -)"
    docker stop "${ids[@]}" > /dev/null || true
    # Docker can go on listing a container for a moment after it has stopped.
    deadline="$((SECONDS + 10))"
    while (( SECONDS < deadline )) && found="$(apps_using "$FILES_PATHS:$FILES_LIVE" "$FILES_GWS")" && [[ -n "$found" ]]; do
      sleep 0.5
    done
  fi
  no_app_uses && keep_unfinished_update && return 0
  warn "[$SERVICE_NAME] The folders have not been restored."
  return 1
}

# restore_live_files [SHOW_PATHS [ID]]: put the files of a snapshot in their
# live folders. Every gateway whose data they hold is stopped first (under the
# deploy lock), its ledger copy put back and its database marked before it
# starts again. No guard volume is ever written. Returns non-zero on any
# failure, never by errexit alone (a multi-service restore runs this inside a
# condition, where errexit is off).
restore_live_files() {
  local svc gvol line why since
  if ! "$FILES_BEGUN"; then
    prepare_files "$@" || return 1
    stop_files_apps || return 1
  fi
  # What a container saved before the files are moved is replaced anyway.
  since="$(utc_now)"
  while IFS=$'\t' read -r svc _; do
    [[ -z "$svc" ]] || gateway_stop "$svc" < /dev/null
  done <<< "$FILES_GWS"

  info "[$SERVICE_NAME] The restore now moves the files into place."
  write_record changing || return 1
  if ! why="$(files_helper place "$(printf '%s\n' ${FILES_DATABASES[@]+"${FILES_DATABASES[@]}"} | cut -f 1,2)" 2>&1)"; then
    warn "[$SERVICE_NAME] The file restore failed:"
    while IFS= read -r line; do warn "  $line"; done <<< "$why"
    return 1
  fi
  [[ -z "$why" ]] || printf '%s\n' "$why"
  no_app_uses "$since" || return 1
  info "[$SERVICE_NAME] File paths restored."
  for line in ${FILES_DATABASES[@]+"${FILES_DATABASES[@]}"}; do
    IFS=$'\t' LC_ALL=C read -r svc gvol _ <<< "$line"
    svc="${svc%/*}/$gvol"
    [[ ! -f "$svc" ]] || warn "[$SERVICE_NAME] The database as it was before the restore is kept as '$svc'. Delete this file, and any '-wal' or '-journal' file of the same name, once you do not need them."
  done

  say_untouched

  while IFS=$'\t' read -r svc gvol _; do
    [[ -z "$svc" ]] || gateway_mark "$svc" "$gvol" < /dev/null || return 1
  done <<< "$FILES_GWS"
  # The record must not reach the disk before the files that it speaks of.
  sync
  settle_updates || return 1
  write_record placed || true
  start_all
}

# say_untouched: what a person does about FILES_UNTOUCHED. The names are kept
# until the end, because the record goes once the restore has finished.
say_untouched() {
  local entry path copy at why
  for entry in ${FILES_UNTOUCHED[@]+"${FILES_UNTOUCHED[@]}"}; do
    IFS=$'\t' LC_ALL=C read -r path copy at why <<< "$entry"
    BY_HAND=true
    if [[ "$path$copy" == -- ]]; then
      why="the search for the database that the app opens has failed ($why), so the app may have started without its records. If the backup holds the database only as a copy that the app makes, put that copy in its place by hand"
    elif [[ "$path" == - ]]; then
      why="nothing says whether '$copy', from $at or earlier, is a copy of the database that the app opens, so the app may have started without its records. If the app opens another file, set SQLITE_LIVE in the settings of $SERVICE_NAME to that file and restore $SERVICE_NAME again. If '$copy' is only a file, set SQLITE_LIVE to '$copy', and nothing else is left to do"
    fi
    if [[ "$path" == - ]]; then
      [[ "${RESTORE_START_DATABASES:-}" != true ]] || printf '%s\n' "$SERVICE_NAME: $why." >> "$RESTORE_BY_HAND_NOTES"
      warn "[$SERVICE_NAME] The files are in their own places, but $why (docs/09-recovery.md, \"A backup of the app's own copy\")."
      continue
    fi
    [[ "${RESTORE_START_DATABASES:-}" != true ]] || printf '%s\n' "$SERVICE_NAME: the app started without its records in '$path'. They are still in '$copy', which the app made at $at or earlier." >> "$RESTORE_BY_HAND_NOTES"
    warn "[$SERVICE_NAME] The database that the app opens, '$path', has not been restored. ${why:-The snapshot holds several copies of it}. What the snapshot holds is in its own place now. The newest copy is '$copy', which the app made at $at or earlier. To use a copy, stop the app, put the copy in the place of the database and start the app again (docs/09-recovery.md, \"Several copies of one database\")."
  done
}

# say_complete TEXT: the last line of a restore.
say_complete() {
  if "$BY_HAND"; then
    warn "The restore of $SERVICE_NAME is not complete: a database that the app opens may not hold its records. The warning above says what is left to do."
  else
    info "Restore complete — $1."
  fi
}

# start_all: start the apps and the gateways again. The restore has finished
# then, whether or not each of them started.
start_all() {
  local svc others failed=0
  start_apps || failed=1
  while IFS=$'\t' read -r svc _; do
    [[ -z "$svc" ]] || gateway_start "$svc" < /dev/null || failed=1
  done <<< "$FILES_GWS"
  if [[ ${#UPDATES[@]} -gt 0 ]]; then
    others="$(report_unfinished "$SERVICE_NAME")"
    [[ -z "$others" ]] || printf '%s\n' "$others"
    for svc in "${UPDATES[@]%%$'\t'*}"; do
      warn "[$SERVICE_NAME] To start '$svc' again${others:+ once no restore is unfinished}, run: sudo vps-deploy"
    done
  fi
  remove_record
  return "$failed"
}

# finish_placed: an earlier run put everything in place, and stopped before it
# had started every app. What the apps have saved since then stays.
finish_placed() {
  local entry svc word live kept seen=""
  local -a names
  info "[$SERVICE_NAME] The last restore had put its data in place, so this one only starts the containers again."
  FILES_GWS="$(printf '%s\n' ${RECORD_GATEWAYS[@]+"${RECORD_GATEWAYS[@]}"})"
  while IFS=$'\t' read -r svc word; do
    [[ "$word" != no-record ]] || GATEWAY_NO_RECORD+=" $svc"
  done <<< "$FILES_GWS"
  if "$DRY_RUN"; then
    [[ ${#APPS_STOPPED[@]} -eq 0 ]] || echo "DRY-RUN: docker start $(app_names)"
    while IFS=$'\t' read -r svc _; do
      [[ -z "$svc" ]] || echo "DRY-RUN: start the sign-in gateway '$svc', and check the recorded removals"
    done <<< "$FILES_GWS"
    return 0
  fi
  [[ -z "$FILES_GWS" ]] || verify_release
  for entry in ${DBS_KEPT[@]+"${DBS_KEPT[@]}"}; do
    IFS=$'\t' read -r CONTAINER_NAME _ live _ <<< "$entry"
    [[ "$seen" != *"|$CONTAINER_NAME $live|"* ]] || continue
    seen+="|$CONTAINER_NAME $live|" names=()
    while IFS= read -r kept; do names+=("$kept"); done <<< "$(kept_names "$live")"
    say_kept "$live" "${names[@]}"
  done
  say_untouched
  start_all || return 1
  say_complete "$SERVICE_NAME"
}

# ---------------------------------------------------------------------------
# Per-service state — updated by restore_service(), read by _rollback_db.
# Not declared local so the ERR trap can access them from any call depth.
# ---------------------------------------------------------------------------

ROLLBACK_DB=""
TARGET_DB=""
SERVICE_NAME=""
CONTAINER_NAME=""
DB_NAME=""
DB_USER=""
DB_PASSWORD=""
RESTIC_REPOSITORY=""
RESTIC_PASSWORD=""
STDIN_FILENAME=""
BACKUP_PATHS=""

# ---------------------------------------------------------------------------
# PostgreSQL helpers (via docker exec)
# ---------------------------------------------------------------------------

_psql_admin() {
  # Admin operations (CREATE/DROP/ALTER DATABASE). No stdin needed. The
  # callers connect to template1, never postgres, so that a database named
  # postgres can be renamed, dropped and restored like any other.
  _psql "$@" < /dev/null
}

_psql_app() {
  # App user queries. Uses -i so stdin can be piped (e.g. SQL dump from restic).
  _psql "$@"
}

_psql() {
  # A declared copy's dump reads the password inside its container, so that
  # it never appears on a command line on the server; a hand-written service
  # file may still set DB_PASSWORD.
  if "$PG_PASSWORD_INSIDE"; then
    # shellcheck disable=SC2016  # expanded by the container's shell
    docker exec -i "$CONTAINER_NAME" sh -c 'PGPASSWORD="${POSTGRES_PASSWORD:-}" exec psql --username "$0" --no-password "$@"' "$DB_USER" "$@"
  else
    docker exec -e PGPASSWORD="${DB_PASSWORD:-}" -i "$CONTAINER_NAME" \
      psql --username "$DB_USER" --no-password "$@"
  fi
}

db_exists() {
  # PostgreSQL keeps only a name's first 63 bytes, so the name is compared as
  # PostgreSQL will store it. The answer is read whole, never
  # piped into grep -q: under pipefail, grep leaving early can end the docker
  # client by SIGPIPE, and a database that exists then reads as missing. The
  # rollback judges each rename by this answer, so a false "missing" made a
  # stopped restore put the restored database live and leave the kept copy
  # unreported (Machine main 61154af, Backup Integration N1).
  local db="$1" out
  out="$(_psql_admin --tuples-only --no-align \
    --command "SELECT 1 FROM pg_database WHERE datname = left('$db', 63)" \
    template1 2>/dev/null)" || return 1
  [[ "$out" == 1 ]]
}

# ---------------------------------------------------------------------------
# Rollback trap
# ---------------------------------------------------------------------------
# A dump is restored into a database of its own, RESTORE_TMP_DB, and renamed
# into place only once it has loaded whole and been checked, so a restore
# that fails or is stopped part-way leaves the live database as it was. If
# it fails between the two renames, after the live database was renamed to
# ROLLBACK_DB, this renames it back. Runs on ERR, and on exit, which a stop
# by SIGINT or SIGTERM reaches too. Uses script-level globals set by
# restore_service().
RESTORE_TMP_DB=""
RESTORE_VERIFIED=false
RESTORE_WORK=""
ROLLBACK_ARMED=false

# _drop_db NAME: drop NAME. WITH (FORCE) ends the load's own session, which
# a stop can leave behind; PostgreSQL before 13 has no FORCE, and takes the
# plain drop.
_drop_db() {
  _psql_admin template1 --command "DROP DATABASE IF EXISTS \"$1\" WITH (FORCE);" > /dev/null 2>&1 \
    || _psql_admin template1 --command "DROP DATABASE IF EXISTS \"$1\";" > /dev/null 2>&1
}
# psql_command: the command that opens psql in the database's container.
psql_command() {
  # shellcheck disable=SC2016  # printed for the reader, not expanded
  printf 'docker exec -it %s sh -c %s\n' "$CONTAINER_NAME" \
    "'PGPASSWORD=\"\$POSTGRES_PASSWORD\" exec psql -U $DB_USER -d template1'"
}
_rename_db() {
  _psql_admin template1 --command "ALTER DATABASE \"$1\" RENAME TO \"$2\";" > /dev/null 2>&1
}

# database_unchanged: the live database is the one from before the restore.
# When nothing else had changed, the record says so again.
database_unchanged() {
  [[ "$RECORD_BEFORE" != prepared ]] || write_record prepared || true
  RECORD_BEFORE=""
}

# database_placed: the restored database is live. That ends a restore of a
# database alone, so its record goes. With files, the record stays until they
# are in place too.
# Its dumps and kept databases stay known, for the record of the next dump.
database_placed() {
  local -a dumps=(${DUMP_SNAPS[@]+"${DUMP_SNAPS[@]}"}) dbs=(${DBS_KEPT[@]+"${DBS_KEPT[@]}"})
  SOMETHING_PLACED=true
  [[ -z "$FILES_SNAP" ]] && { "$FILES_BEGUN" || "$RECORD_FOUND"; } || return 0
  remove_record
  DUMP_SNAPS=(${dumps[@]+"${dumps[@]}"}) DBS_KEPT=(${dbs[@]+"${dbs[@]}"})
}

# _rollback_db: after a restore that did not finish, read which of the three
# databases exist, rather than trust how far the script got, because a stop
# can kill the docker client while its statement still completes in the
# container (#34 re-check, N1). Then put the live name back on a database,
# drop the restore's own, and say which database is live and which is kept.
_rollback_db() {
  trap - ERR
  # A second Ctrl-C or SIGTERM must not stop the rollback part-way; they
  # take effect again once it is done. Each trap that calls this ignores
  # them first, as its own first command.
  trap '' INT TERM HUP
  _rollback_db_now
  trap 'exit 130' INT
  trap 'exit 143' TERM HUP
}

# _rollback_on_exit: the EXIT trap's rollback. The script is ending, so a
# further signal is ignored to the end, and Bash runs no second EXIT trap: a
# signal taken here would skip the rollback, and the gateway's report too.
_rollback_on_exit() {
  trap - ERR
  _rollback_db_now
}

_rollback_db_now() {
  if [[ -n "${RESTORE_WORK:-}" ]]; then
    rm -rf -- "${RESTORE_WORK:?}"
    RESTORE_WORK=""
  fi
  # Both renames done, and the restore stopped or failed before it said
  # so: the restored database is live, and the kept copy is named here.
  if [[ -z "${RESTORE_TMP_DB:-}" ]] && ! "$ROLLBACK_ARMED" && [[ -n "${ROLLBACK_DB:-}" ]]; then
    warn "The restore completed before it was stopped: '$TARGET_DB' is the restored database."
    say_kept "$TARGET_DB" ${KEPT_BEFORE[@]+"${KEPT_BEFORE[@]}"} "$ROLLBACK_DB"
    ROLLBACK_DB=""
    database_placed
    return 0
  fi
  [[ -n "${RESTORE_TMP_DB:-}" ]] || "$ROLLBACK_ARMED" || return 0
  local tmp="${RESTORE_TMP_DB:-}" kept="" has_target=false has_tmp=false has_kept=false live="" note="" verified="$RESTORE_VERIFIED"
  "$ROLLBACK_ARMED" && kept="$ROLLBACK_DB"
  RESTORE_TMP_DB="" ROLLBACK_ARMED=false ROLLBACK_DB=""
  # Without the server, nothing below can be read; say what to check.
  if ! _psql_admin template1 --tuples-only --command "SELECT 1" > /dev/null 2>&1; then
    warn "The restore did not finish, and restore.sh could not reach $CONTAINER_NAME; check the database by hand."
    local where="  The live database is named '$TARGET_DB'"
    [[ -z "$kept" ]] || where+=", the copy kept before the restore '$kept'"
    [[ -z "$tmp" ]] || where+=", and the restore's own database '$tmp'"
    warn "$where."
    return 0
  fi
  db_exists "$TARGET_DB" && has_target=true
  [[ -n "$tmp" ]] && db_exists "$tmp" && has_tmp=true
  [[ -n "$kept" ]] && db_exists "$kept" && has_kept=true

  if "$has_target" && [[ -n "$tmp" ]] && ! "$has_tmp" && "$verified"; then
    # Stopped as the restored database was renamed in, after the rename
    # had completed (N2).
    RESTORE_VERIFIED=false
    warn "The restore completed before it was stopped: '$TARGET_DB' is the restored database."
    "$has_kept" && say_kept "$TARGET_DB" ${KEPT_BEFORE[@]+"${KEPT_BEFORE[@]}"} "$kept"
    database_placed
    return 0
  fi
  RESTORE_VERIFIED=false
  # Each rename is judged by what exists afterwards, not by the client's
  # status, which a stop can end after the server has done it.
  if "$has_target"; then
    database_unchanged
    live="$TARGET_DB, as it was before the restore"
  elif "$has_kept" && { _rename_db "$kept" "$TARGET_DB" || :; db_exists "$TARGET_DB"; } && ! db_exists "$kept"; then
    database_unchanged
    live="$TARGET_DB, renamed back from $kept"
    has_kept=false
  elif "$has_tmp" && "$verified" && { _rename_db "$tmp" "$TARGET_DB" || :; db_exists "$TARGET_DB"; } && ! db_exists "$tmp"; then
    database_placed
    live="$TARGET_DB, the restored and verified database"
    has_tmp=false
  fi
  if "$has_tmp"; then
    _drop_db "$tmp" || note="; drop the restore's own database '$tmp' by hand"
  fi
  if [[ -n "$live" ]]; then
    warn "The restore did not finish. The live database is $live${note}."
    "$has_kept" && say_kept "$TARGET_DB" ${KEPT_BEFORE[@]+"${KEPT_BEFORE[@]}"} "$kept"
  else
    warn "The restore did not finish, and no database is named '$TARGET_DB'."
    if "$has_kept"; then
      warn "  The database as it was is '$kept'. Put it back with: ALTER DATABASE \"$kept\" RENAME TO \"$TARGET_DB\";"
    elif "$has_tmp"; then
      warn "  The restore's own database is '$tmp'."
    fi
  fi
  return 0
}

trap 'trap "" INT TERM HUP; _rollback_db >&3 2>&5' ERR
trap 'exit 130' INT
trap 'exit 143' TERM HUP

# ---------------------------------------------------------------------------
# Confirm destructive operations
# ---------------------------------------------------------------------------

confirm_destructive() {
  local target="$1" real="$2"
  [[ "$target" == "$real" ]] || return 0

  if [[ "${RESTORE_NO_CONFIRM:-false}" == "true" ]]; then
    warn "RESTORE_NO_CONFIRM=true — skipping confirmation prompt."
    return 0
  fi

  echo ""
  echo "  ╔══════════════════════════════════════════════════════════╗"
  echo "  ║              ⚠  DESTRUCTIVE OPERATION  ⚠                ║"
  echo "  ║                                                          ║"
  printf "  ║  You are about to overwrite the database '%s'.\n" "$target"
  echo "  ║  ALL EXISTING DATA WILL BE REPLACED.                     ║"
  echo "  ║                                                          ║"
  printf "  ║  Snapshot: %s\n" "$SNAPSHOT"
  echo "  ║                                                          ║"
  echo "  ║  To restore safely without this prompt, use --target     ║"
  echo "  ║  with a different database name, verify the data, then   ║"
  echo "  ║  swap databases manually.                                ║"
  echo "  ╚══════════════════════════════════════════════════════════╝"
  echo ""
  read -r -p "  Type the database name to confirm: " confirmation

  [[ "$confirmation" == "$target" ]] || die "Confirmation did not match — aborting."
}

log_live_restore_prereqs() {
  local target="$1" real="$2"
  [[ "$target" == "$real" ]] || return 0

  warn "Live restore prerequisites:"
  warn "  - Keep the PostgreSQL container running for docker exec."
  warn "  - Stop app containers and any other database clients first."
  warn "  - Restore will fail if the live database still has active sessions."
}

# resolve_snapshot TAG: the full id of the snapshot to restore from TAG's
# family: --snapshot's, which must belong to that family, or
# the latest. When the family holds snapshots from more than one host and
# --host is not given, it refuses rather than take another server's (L7).
resolve_snapshot() {
  local listed
  listed="$(restic snapshots --json --tag "$1" ${RESTORE_HOST:+--host "$RESTORE_HOST"} 2> /dev/null)" \
    || { echo "The backup repository could not be read." >&2; return 1; }
  python3 -c '
import json, sys
want, tag, host = sys.argv[1], sys.argv[2], sys.argv[3]
snaps = json.load(sys.stdin) or []
if not snaps:
    sys.exit(f"The backup repository holds no snapshot tagged {tag}" + (f" from the host {host}." if host else "."))
if want == "latest":
    hosts = sorted({s.get("hostname", "") for s in snaps})
    if len(hosts) > 1 and not host:
        sys.exit(f"The snapshots tagged {tag} come from more than one host: {(chr(44) + chr(32)).join(hosts)}. Choose one of them with --host.")
    print(max(snaps, key=lambda s: s["time"])["id"])
else:
    found = [s["id"] for s in snaps if s["id"] == want or s.get("short_id") == want or (len(want) >= 8 and s["id"].startswith(want))]
    if len(found) != 1:
        sys.exit(f"The snapshot {want} is not one of the family tagged {tag}.")
    print(found[0])
' "$SNAPSHOT" "$1" "$RESTORE_HOST" <<< "$listed"
}

# pg_restore_into TAG: restore TAG's dump into a database of the restore's
# own, check it, then rename it into place as TARGET_DB, keeping an existing
# TARGET_DB renamed for rollback. psql stops at the first error and loads the
# dump in one transaction, and the dump must end with pg_dump's completion
# line, so a truncated or failed load is never taken for a restore.
# Uses the globals restore_service sets. Called only where
# errexit holds, never in a condition.
pg_restore_into() {
  local tag="$1" snap tmp tail_pid table_count rollback_db="" kept
  "$DUMPS_CHOSEN" || choose_dump "$tag" || exit 1
  snap="$(dump_snapshot "$tag")"
  info "  Snapshot: $snap"
  # What an earlier run that was killed renamed gets its name back first.
  put_back_database "$TARGET_DB" || die "[$SERVICE_NAME] Nothing more has been restored."
  KEPT_BEFORE=()
  while IFS= read -r kept; do [[ -z "$kept" ]] || KEPT_BEFORE+=("$kept"); done <<< "$(kept_names "$TARGET_DB")"
  tmp="restore_$(date -u +%Y%m%d%H%M%S)_$$"
  ! db_exists "$tmp" || die "[$SERVICE_NAME] A database named '$tmp' already exists; nothing$(more) has been restored."
  info "Creating the restore's own database '$tmp'..."
  RESTORE_TMP_DB="$tmp" RESTORE_VERIFIED=false
  _psql_admin template1 --command "CREATE DATABASE \"$tmp\";" > /dev/null

  # The dump's last bytes, read beside the load, show whether it is whole.
  # The work folder is removed on every exit, by _rollback_db (N3).
  RESTORE_WORK="$(mktemp -d)"
  mkfifo "$RESTORE_WORK/end.fifo"
  tail -c 256 "$RESTORE_WORK/end.fifo" > "$RESTORE_WORK/end" &
  tail_pid=$!
  restic dump "$snap" "/$STDIN_FILENAME" \
    | tee "$RESTORE_WORK/end.fifo" \
    | _psql_app -v ON_ERROR_STOP=1 --single-transaction --quiet --dbname "$tmp" > /dev/null
  wait "$tail_pid"
  grep -q -- '-- PostgreSQL database dump complete' "$RESTORE_WORK/end" \
    || die "[$SERVICE_NAME] The dump in snapshot $snap does not end with pg_dump's completion line, so it is not whole; '$TARGET_DB' is untouched."
  rm -rf -- "${RESTORE_WORK:?}"
  RESTORE_WORK=""

  # Every table outside PostgreSQL's own schemas counts, whatever schema the
  # app keeps them in.
  info "Verifying restore..."
  table_count="$(_psql_app --dbname "$tmp" --tuples-only \
    --command "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema NOT IN ('pg_catalog', 'information_schema') AND table_schema NOT LIKE 'pg\_%'" \
    | tr -d ' \n')"
  info "  Tables in restored database: $table_count"
  [[ "$table_count" -gt 0 ]] || \
    die "[$SERVICE_NAME] Restore verification failed — the restored dump has no tables in any schema of its own; '$TARGET_DB' is untouched."
  info "  Verification passed."
  RESTORE_VERIFIED=true

  # Into place: the live database is renamed aside, then the restored one in.
  # The rollback is armed before each rename is sent, since a stop can end
  # the client after the server has done it (N1).
  if db_exists "$TARGET_DB"; then
    # The kept name must be new, so that a database of that name found
    # later is this run's: an earlier restore's copy from the same second
    # is never named as ours. PID would not fit in 63 characters beside a
    # 34-character name, so a taken second is waited out.
    local tries=0
    while rollback_db="${TARGET_DB:0:34}_pre_restore_$(date -u +%Y%m%dT%H%M%SZ)"; db_exists "$rollback_db"; do
      (( ++tries < 5 )) || die "[$SERVICE_NAME] Databases named ${TARGET_DB}_pre_restore_ with this time already exist; '$TARGET_DB' is untouched."
      sleep 1
    done
    info "Preserving '$TARGET_DB' -> '$rollback_db' for rollback safety..."
  fi
  # A restore that is killed between the two renames leaves no live database,
  # so the record names the kept one first. A database that is not the live one
  # (--target) has no record.
  if "$FILES_BEGUN" || [[ -n "$rollback_db" && "$TARGET_DB" == "$DB_NAME" ]]; then
    RECORD_BEFORE=prepared
    [[ -z "$FILES_SNAP" ]] || RECORD_BEFORE="$RECORD_STATE"
    [[ -z "$rollback_db" ]] || DBS_KEPT+=("$CONTAINER_NAME"$'\t'"$DB_USER"$'\t'"$TARGET_DB"$'\t'"$rollback_db")
    write_record changing || die "[$SERVICE_NAME] The database '$TARGET_DB' has not been changed."
  fi
  if [[ -n "$rollback_db" ]]; then
    ROLLBACK_DB="$rollback_db" ROLLBACK_ARMED=true
    _psql_admin template1 \
      --command "ALTER DATABASE \"$TARGET_DB\" RENAME TO \"$rollback_db\";" > /dev/null
  fi
  _psql_admin template1 --command "ALTER DATABASE \"$tmp\" RENAME TO \"$TARGET_DB\";" > /dev/null
  # One command, so a signal finds the state before it or after it. After
  # it, ROLLBACK_DB still names the kept copy, until pg_restore_done has
  # printed it, and _rollback_db_now names it on any exit before that.
  RESTORE_TMP_DB="" RESTORE_VERIFIED=false ROLLBACK_ARMED=false RECORD_BEFORE=""
  database_placed
}

# pg_restore_done: the restore has succeeded; clear the rollback marker and
# say what to do with the database kept for rollback.
pg_restore_done() {
  # The kept copy's name is cleared only once it has been printed, so that a
  # stop before then still has the exit trap name it.
  local _preserved="$ROLLBACK_DB"

  info "================================================================="
  say_complete "$SERVICE_NAME -> $TARGET_DB"
  info "================================================================="

  if [[ -n "$_preserved" ]]; then
    echo ""
    echo "  Pre-restore database preserved as: '${KEPT_BEFORE[0]:-$_preserved}'"
    [[ ${#KEPT_BEFORE[@]} -eq 0 ]] || say_kept "$TARGET_DB" "${KEPT_BEFORE[@]}" "$_preserved"
    echo "  Verify the restore, then drop it. psql reads the password inside the"
    echo "  container, so it is never on a command line:"
    printf '    %s\n' "$(psql_command)"
    printf '    DROP DATABASE "%s";\n' ${KEPT_BEFORE[@]+"${KEPT_BEFORE[@]}"} "$_preserved"
    echo ""
  fi
  ROLLBACK_DB=""

  if [[ "$TARGET_DB" != "$DB_NAME" ]]; then
    echo ""
    echo "  Restored into '$TARGET_DB' (not the live database '$DB_NAME')."
    echo "  To promote to live, stop the app then run:"
    echo ""
    echo "    DROP DATABASE \"$DB_NAME\";"
    echo "    ALTER DATABASE \"$TARGET_DB\" RENAME TO \"$DB_NAME\";"
    echo ""
  fi
}

# ---------------------------------------------------------------------------
# A declared copy's dumps (BACKUP_DUMPS)
# ---------------------------------------------------------------------------
#
# Each PostgreSQL dump is its own snapshot family, tagged
# <service>-dump-<name> (backup.sh). --component NAME restores only that one,
# <name> being the compose service's own name, or @files for BACKUP_PATHS, a
# name no service can take. --target restores a dump into another database,
# and needs --component naming one dump.

# plan_component COPY CONTAINER: the compose service's own name, from
# CONTAINER less the known deploy-<copy>-- prefix and -1 suffix; it fails for
# a container that is not the copy's.
plan_component() {
  local copy="$1" c="$2" n
  [[ "$c" == "deploy-$copy--"*-1 ]] || return 1
  n="${c#"deploy-$copy--"}"; n="${n%-1}"
  [[ "$n" =~ ^[a-z](-?[a-z0-9])*$ ]] || return 1
  printf '%s\n' "$n"
}

# plan_container COPY SERVICE CONTAINER: CONTAINER, by its exact name, is the
# one Compose made for the copy's service: project deploy, service
# <copy>--<service>. A declared copy's restore never falls back to a looser
# name, which could reach another copy's container.
plan_container() {
  local labels
  labels="$(docker inspect --type container -f '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}}' -- "$3" 2>/dev/null)" || return 1
  [[ "$labels" == "deploy $1--$2" ]]
}

restore_dump() {
  local kind container user db name tag resolved SNAPSHOT="$SNAPSHOT"
  IFS=: read -r kind container user db <<< "$1"
  if ! name="$(plan_component "$SERVICE_NAME" "$container")"; then
    warn "[$SERVICE_NAME] The container $container is not one of $SERVICE_NAME's."
    return 1
  fi
  tag="${SERVICE_NAME}-dump-${name}"
  [[ -z "$(dump_snapshot "$tag")" ]] || SNAPSHOT="$(dump_snapshot "$tag")"
  resolved="$container"
  if ! plan_container "$SERVICE_NAME" "$name" "$container"; then
    warn "[$SERVICE_NAME] No container named $container belongs to $SERVICE_NAME's service $name; nothing$(more) has been restored."
    return 1
  fi
  if ! database_ready "$resolved"; then
    warn "[$SERVICE_NAME] The database container $container is not running; keep it up for the restore."
    return 1
  fi
  CONTAINER_NAME="$resolved" DB_USER="$user" DB_NAME="$db" STDIN_FILENAME="${container}.sql"
  TARGET_DB="${TARGET_DB_ARG:-$db}"
  info "================================================================="
  info "Restoring $SERVICE_NAME's $kind database: $db from $resolved"
  info "  Snapshot:  $SNAPSHOT (tag $tag)"
  info "  Target DB: $TARGET_DB"
  "$DRY_RUN" && info "  (dry-run mode — no changes will be made)"
  info "================================================================="
  log_live_restore_prereqs "$TARGET_DB" "$db"
  confirm_destructive "$TARGET_DB" "$db"
  if "$DRY_RUN"; then
    echo "DRY-RUN: restic dump $SNAPSHOT --tag $tag /$STDIN_FILENAME | $kind $TARGET_DB in $resolved"
    return 0
  fi
  if [[ "$kind" != postgres ]]; then
    warn "[$SERVICE_NAME] The dump kind $kind is not one restore.sh knows."
    return 1
  fi
  PG_PASSWORD_INSIDE=true
  pg_restore_into "$tag"
  pg_restore_done
}

# preview_file_restore [SHOW_PATHS [ID]]: check what a restore would refuse,
# and print what it would do.
preview_file_restore() {
  local svc gvol
  prepare_files "$@" || return 1
  echo "DRY-RUN: restic restore $FILES_SNAP --target $RESTORE_STAGING_DIR (every *_guard volume excluded)"
  echo "DRY-RUN: docker stop (every running container that uses the folders to restore)"
  while IFS=$'\t' read -r svc _; do
    [[ -z "$svc" ]] || echo "DRY-RUN: stop the sign-in gateway '$svc'"
  done <<< "$FILES_GWS"
  echo "DRY-RUN: move the files into place, and remove the -wal and -shm of each database that is replaced"
  echo "DRY-RUN: docker start (the same containers, once the restore has finished; they stay stopped if it fails)"
  while IFS=$'\t' read -r svc gvol _; do
    [[ -n "$svc" ]] || continue
    [[ -z "$GATEWAY_LEDGER_DIR" ]] || echo "DRY-RUN: install $(ledger_copy "$gvol") as the ledger of $gvol, as uid 65532 in a container"
    echo "DRY-RUN: mark the restored database (-after-restore), start the sign-in gateway '$svc', and check the recorded removals"
  done <<< "$FILES_GWS"
}

restore_plan_service() {
  local entry any=false files=false n file_id=""
  export RESTIC_REPOSITORY RESTIC_PASSWORD
  if [[ -n "$TARGET_DB_ARG" && ( -z "$COMPONENT" || "$COMPONENT" == @files ) ]] ||
     [[ "$SNAPSHOT" != latest && -z "$COMPONENT" ]]; then
    warn "[$SERVICE_NAME] --target and --snapshot apply to one part of $SERVICE_NAME: add --component with its name."
    return 1
  fi
  if [[ -n "${BACKUP_PATHS:-}" ]] && [[ -z "$COMPONENT" || "$COMPONENT" == @files ]]; then
    any=true
    if "$NO_FILES"; then
      info "[$SERVICE_NAME] --no-files: skipping file snapshot restore."
      [[ "$SNAPSHOT" == latest ]] || return 1
    else
      files=true
    fi
  fi
  if "$STAGED"; then
    file_id="$SNAPSHOT"
  elif "$files" && [[ "$SNAPSHOT" != latest ]] && ! file_id="$(resolve_snapshot "${SERVICE_NAME}-files" 2>&1)"; then
    warn "[$SERVICE_NAME] ${file_id##*$'\n'} Nothing$(more) has been restored."
    return 1
  fi
  if "$files" && [[ -z "$file_id" ]]; then find_file_snapshot || return 1; fi
  # A dump replaces its database as soon as it succeeds, so whatever can stop
  # another dump or the files from being restored is found first.
  if ! "$DRY_RUN"; then
    for entry in ${BACKUP_DUMPS//,/ }; do
      n="$(plan_component "$SERVICE_NAME" "$(cut -d: -f2 <<< "$entry")")" || continue
      [[ -n "$COMPONENT" && "$COMPONENT" != "$n" ]] || choose_dump "${SERVICE_NAME}-dump-$n" || return 1
    done
    DUMPS_CHOSEN=true
  fi
  if "$files" && ! "$DRY_RUN"; then
    while IFS=: read -r _ n _; do [[ -z "$n" ]] || DATABASES+=("$n"); done <<< "${BACKUP_DUMPS//,/$'\n'}"
    prepare_files true "$file_id" || return 1
    ! "$STAGE" || return 0
    stop_files_apps || return 1
  fi
  for entry in ${BACKUP_DUMPS//,/ }; do
    n="$(plan_component "$SERVICE_NAME" "$(cut -d: -f2 <<< "$entry")")" || n=""
    [[ -z "$COMPONENT" || "$COMPONENT" == "$n" ]] || continue
    any=true
    # Called plainly, never in a condition: errexit and the ERR trap must
    # stay on, so a failed PostgreSQL step rolls its database back.
    restore_dump "$entry"
  done
  if "$files" && "$DRY_RUN"; then
    preview_file_restore true "$file_id" || return 1
  elif "$files"; then
    restore_live_files || return 1
  fi
  "$any" || { warn "[$SERVICE_NAME] has no part named $COMPONENT."; return 1; }
  "$DRY_RUN" || say_complete "$SERVICE_NAME"
}

# ---------------------------------------------------------------------------
# Per-service restore
# ---------------------------------------------------------------------------

restore_service() {
  # A multi-service restore runs this in a subshell, where the main shell's
  # EXIT trap does not run.
  trap 'trap "" INT TERM HUP; _rollback_on_exit >&3 2>&5; _files_on_exit >&3 2>&5' EXIT
  local env_file="$1"
  local resolved_container_name="" SQLITE_REQUIRED="" SQLITE_LIVE=""

  # Reset per-service state. Not declared local — _rollback_db must see these.
  ROLLBACK_DB="" ROLLBACK_ARMED=false RESTORE_TMP_DB=""
  SERVICE_NAME="" CONTAINER_NAME="" DB_NAME="" DB_USER="" DB_PASSWORD=""
  RESTIC_REPOSITORY="" RESTIC_PASSWORD="" STDIN_FILENAME="" BACKUP_PATHS="" UNCOVERED=""
  BACKUP_DUMPS="" PG_PASSWORD_INSIDE=false
  FILES_SNAP="" FILES_BEGUN=false DATABASES=() RECORD_BEFORE="" LEDGERS_PLACED=""
  KEPT_BEFORE=() DUMPS_CHOSEN=false SOMETHING_PLACED=false

  [[ -f "$env_file" ]] || { warn "Service config not found: $env_file"; return 1; }

  # shellcheck source=/dev/null
  source "$env_file"

  [[ -z "$SERVICE_NAME" ]] || service_name_ok || return 1
  read_record
  repeat_options || return 1
  if [[ "$RECORD_STATE" == placed ]]; then
    finish_placed || return 1
    return 0
  fi

  # Use the same file snapshot selection for a required SQLite copy, with or
  # without PostgreSQL. Leave ordinary files-only restores alone.
  if [[ -n "${BACKUP_DUMPS:-}" ||
        ( -z "${DB_NAME:-}" && -n "${BACKUP_PATHS:-}" && -n "$SQLITE_REQUIRED" &&
          "$COMPONENT" == @files && ( "$SNAPSHOT" != latest || -n "$RECORD_SNAP" ) ) ]]; then
    if [[ -n "${DB_NAME:-}" ]]; then
      warn "[$env_file] sets both DB_NAME and a plan's BACKUP_DUMPS — skipping."
      return 1
    fi
    [[ -n "${SERVICE_NAME:-}" && -n "${RESTIC_REPOSITORY:-}" && -n "${RESTIC_PASSWORD:-}" ]] \
      || { warn "[$env_file] SERVICE_NAME, RESTIC_REPOSITORY and RESTIC_PASSWORD must be set — skipping."; return 1; }
    restore_plan_service
    return
  fi
  if [[ -n "$COMPONENT" ]]; then
    warn "[$env_file] --component needs a PostgreSQL plan or @files with a snapshot ID for a required SQLite folder."
    return 1
  fi

  # Files-only mode: triggered by an empty (or unset) DB_NAME.
  local files_only="false"
  if [[ -z "${DB_NAME:-}" ]]; then
    files_only="true"
  fi

  # Validate required variables.
  local var missing=0
  local -a required_vars=(SERVICE_NAME RESTIC_REPOSITORY RESTIC_PASSWORD)
  if "$files_only"; then
    required_vars+=(BACKUP_PATHS)
  else
    required_vars+=(CONTAINER_NAME DB_USER STDIN_FILENAME)
  fi
  for var in "${required_vars[@]}"; do
    if [[ -z "${!var:-}" ]]; then
      warn "[$env_file] \$$var is not set — skipping."
      missing=1
    fi
  done
  [[ $missing -eq 0 ]] || return 1

  if "$files_only"; then
    if "$NO_FILES"; then
      warn "[$SERVICE_NAME] --no-files with a files-only service leaves nothing to restore."
      return 1
    fi
    if [[ -n "$TARGET_DB_ARG" ]]; then
      warn "[$SERVICE_NAME] --target does not apply to files-only services."
      return 1
    fi
    if [[ "$SNAPSHOT" != "latest" ]]; then
      warn "[$SERVICE_NAME] A files-only restore needs a required SQLite folder and --component @files to select a snapshot."
      return 1
    fi

    export RESTIC_REPOSITORY RESTIC_PASSWORD

    info "================================================================="
    info "Restoring service: $SERVICE_NAME (files-only)"
    "$DRY_RUN" && info "  (dry-run mode — no changes will be made)"
    info "================================================================="

    info "[$SERVICE_NAME] Checking for file snapshots..."
    find_file_snapshot || return 1

    if "$DRY_RUN"; then
      preview_file_restore true || return 1
      return 0
    fi

    restore_live_files true || return 1

    info "================================================================="
    say_complete "$SERVICE_NAME (files-only)"
    info "================================================================="
    return 0
  fi

  if ! resolved_container_name="$(resolve_container_name "$CONTAINER_NAME")"; then
    warn "[$SERVICE_NAME] Container '$CONTAINER_NAME' could not be resolved."
    return 1
  fi
  CONTAINER_NAME="$resolved_container_name"

  if ! database_ready "$CONTAINER_NAME"; then
    warn "[$SERVICE_NAME] Container '$CONTAINER_NAME' is not running."
    warn "[$SERVICE_NAME] Keep the PostgreSQL container up for restore.sh and stop app containers instead."
    return 1
  fi

  export RESTIC_REPOSITORY RESTIC_PASSWORD

  [[ -z "$(dump_snapshot "$SERVICE_NAME")" ]] || SNAPSHOT="$(dump_snapshot "$SERVICE_NAME")"

  # TARGET_DB: honour --target for single-service runs, else use the real DB name.
  TARGET_DB="${TARGET_DB_ARG:-$DB_NAME}"
  # File snapshots have only one destination, the live root. Make the
  # same choice for the preview and the restore.
  if [[ "$TARGET_DB" != "$DB_NAME" ]] || "$NO_FILES"; then
    BACKUP_PATHS=""
  fi

  info "================================================================="
  info "Restoring service: $SERVICE_NAME"
  info "  Container: $CONTAINER_NAME"
  info "  Snapshot:  $SNAPSHOT"
  info "  Target DB: $TARGET_DB"
  [[ -n "${BACKUP_PATHS:-}" ]] && info "  File paths: $BACKUP_PATHS"
  "$DRY_RUN" && info "  (dry-run mode — no changes will be made)"
  info "================================================================="

  log_live_restore_prereqs "$TARGET_DB" "$DB_NAME"
  confirm_destructive "$TARGET_DB" "$DB_NAME"

  if [[ -n "$BACKUP_PATHS" ]]; then
    info "[$SERVICE_NAME] Checking for file snapshots..."
    find_file_snapshot || return 1
  fi

  if "$DRY_RUN"; then
    echo "DRY-RUN: restic dump $SNAPSHOT --tag $SERVICE_NAME /$STDIN_FILENAME | psql $TARGET_DB"
    if [[ -n "$BACKUP_PATHS" ]]; then
      preview_file_restore true || return 1
    fi
    return 0
  fi

  if [[ -n "$BACKUP_PATHS" ]]; then
    DATABASES=("$CONTAINER_NAME")
    choose_dump "$SERVICE_NAME" || return 1
    DUMPS_CHOSEN=true
    prepare_files || return 1
    stop_files_apps || return 1
  fi
  pg_restore_into "$SERVICE_NAME"
  if [[ -n "$BACKUP_PATHS" ]]; then
    restore_live_files || return 1
  fi

  pg_restore_done
}

# check_service_gateways ENV-FILE: check_gateway_records for the files that
# restore_service would restore for one service. It says nothing when all is
# well, and leaves every other problem for restore_service to report. It is
# called in a subshell, which it may leave.
check_service_gateways() {
  local id gws selected
  local -a selector
  set +eE
  trap - ERR EXIT
  RESTIC_REPOSITORY="" RESTIC_PASSWORD="" SERVICE_NAME="" DB_NAME="" BACKUP_PATHS="" BACKUP_DUMPS=""
  [[ -f "$1" ]] || exit 0
  # shellcheck source=/dev/null
  source "$1"
  export RESTIC_REPOSITORY RESTIC_PASSWORD
  # A repeat takes its options and its snapshot from the record.
  read_record
  repeat_options > /dev/null 2>&1 || exit 0
  [[ "$RECORD_STATE" != placed ]] || exit 0
  if "$NO_FILES" || [[ -z "$BACKUP_PATHS" || ( -n "$COMPONENT" && "$COMPONENT" != @files ) ||
       ( -n "$TARGET_DB_ARG" && "$TARGET_DB_ARG" != "$DB_NAME" ) ]]; then
    exit 0
  fi
  selector=(latest --tag "${SERVICE_NAME}-files")
  if [[ "$SNAPSHOT" != latest && "$COMPONENT" == @files ]]; then
    id="$(resolve_snapshot "${SERVICE_NAME}-files" 2>/dev/null)" || exit 0
    selector=("$id")
  fi
  [[ -z "$RECORD_SNAP" ]] || selector=("$RECORD_SNAP")
  selected="$(file_snapshot "${selector[@]}")" || exit 0
  [[ -n "$selected" ]] || exit 0
  selected="${selected%%:*}:$(restored_paths "$(folders_to_restore "${selected%%:*}" "${selected#*:}")")" || exit 0
  [[ -n "${selected#*:}" ]] || exit 0
  gws="$(gateways_for_paths "${selected#*:}")" || exit 1
  info() { :; }
  check_gateway_records "$gws" "${selected%%:*}" || exit 1
}

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

main() {
  if "$GIVE_UP"; then
    [[ ${#SERVICE_NAMES[@]} -eq 1 ]] || die "The option --give-up needs exactly one --service."
    SERVICE_NAME="${SERVICE_NAMES[0]}"
    service_name_ok || exit 1
    take_run_locks
    give_up
    exit 0
  fi

  # Collect service env files.
  local service_files=()

  if [[ ${#SERVICE_NAMES[@]} -gt 0 ]]; then
    for name in "${SERVICE_NAMES[@]}"; do
      local f="$SERVICES_DIR/${name}.env"
      if [[ ! -f "$f" ]]; then
        SERVICE_NAME="$name"
        # Its restore can have stopped before the service was removed.
        [[ ! -f "$(record_file)" ]] || say_give_up "The last restore of '$name' did not finish. To give it up, run"
        die "Service config not found: $f"
      fi
      service_files+=("$f")
    done
  else
    for f in "$SERVICES_DIR"/*.env; do
      [[ -f "$f" ]] && service_files+=("$f")
    done
    [[ ${#service_files[@]} -gt 0 ]] || die "No service configs found in $SERVICES_DIR/"
  fi

  if "$STAGE" || "$STAGED"; then
    if "$STAGE" && "$STAGED" || "$DRY_RUN" || "$NO_FILES" || [[ ${#SERVICE_NAMES[@]} -ne 1 || "$COMPONENT" != @files || ! "$SNAPSHOT" =~ ^[0-9a-f]{64}$ ]]; then
      die "The options --stage and --staged each need one --service, --component @files and a full snapshot ID."
    fi
  fi

  # Options that only make sense for a single service.
  if [[ ${#service_files[@]} -gt 1 ]]; then
    [[ -z "$TARGET_DB_ARG" ]] || \
      die "--target can only be used with a single --service"
    [[ "$SNAPSHOT" == "latest" ]] || \
      die "--snapshot can only be used with a single --service"
  fi

  # List mode — show snapshots for one service and exit.
  if "$LIST_ONLY"; then
    [[ ${#service_files[@]} -eq 1 ]] || die "--list requires exactly one --service"
    # shellcheck source=/dev/null
    source "${service_files[0]}"
    export RESTIC_REPOSITORY RESTIC_PASSWORD
    if "$LIST_JSON"; then
      restic snapshots --tag "${SERVICE_NAME}-files" --json || die "The snapshots of $SERVICE_NAME's folders could not be listed."
      exit 0
    fi
    if [[ -n "${BACKUP_DUMPS:-}" ]]; then
      # A declared copy: each dump's family, then the files.
      local entry part
      for entry in ${BACKUP_DUMPS//,/ }; do
        part="$(plan_component "$SERVICE_NAME" "$(cut -d: -f2 <<< "$entry")")" || continue
        info "Snapshots of $SERVICE_NAME's dump $part (--component $part):"
        list_snapshots "${SERVICE_NAME}-dump-$part"
      done
      if [[ -n "${BACKUP_PATHS:-}" ]]; then
        info "Snapshots of $SERVICE_NAME's folders (--component @files):"
        list_snapshots "${SERVICE_NAME}-files"
      fi
    elif [[ -z "${DB_NAME:-}" ]]; then
      info "Snapshots for service '$SERVICE_NAME' (files-only, repository: $RESTIC_REPOSITORY):"
      list_snapshots "${SERVICE_NAME}-files"
    else
      info "Snapshots for service '$SERVICE_NAME' (repository: $RESTIC_REPOSITORY):"
      list_snapshots "$SERVICE_NAME"
    fi
    exit 0
  fi

  if ! "$DRY_RUN"; then
    take_run_locks
    report_unfinished
    if [[ "${RESTORE_START_DATABASES:-}" == true ]]; then
      # A new server has not backed anything up, so nothing has made the folder.
      (umask 077; mkdir -p "$(dirname "$RESTORE_FOLDER_NOTES")")
      : > "$RESTORE_FOLDER_NOTES"
      : > "$RESTORE_BY_HAND_NOTES"
    fi
  fi

  # Every gateway is checked before the first service is restored, so that a
  # refusal always finds everything as it was.
  local refused=0 f
  for f in "${service_files[@]}"; do
    "$STAGED" || (check_service_gateways "$f") || refused=1
  done
  [[ $refused -eq 0 ]] || exit 1

  if [[ ${#service_files[@]} -eq 1 ]]; then
    # Single service: direct call so the ERR trap and rollback work at this level.
    restore_service "${service_files[0]}"
    [[ -z "$GATEWAY_GAP" ]] || exit "$EXIT_RECORD_GAP"
    if "$BY_HAND"; then exit "$EXIT_BY_HAND"; fi
  else
    # Multiple services: run each in a subshell. The ERR trap is inherited (-E)
    # so rollback fires correctly inside each subshell. Failures are accumulated.
    local failed_services=()
    local gap=false line
    local -a by_hand=()
    for env_file in "${service_files[@]}"; do
      # Not "if ! ( ... )": inside a condition Bash ignores errexit, in the
      # subshell too, so a failed step would not stop the service.
      local rc=0
      set +e
      ( set -e; restore_service "$env_file"; [[ -z "$GATEWAY_GAP" ]] || exit "$EXIT_RECORD_GAP"; if "$BY_HAND"; then exit "$EXIT_BY_HAND"; fi )
      rc=$?
      set -e
      if [[ $rc -eq $EXIT_RECORD_GAP ]]; then gap=true; rc=0; fi
      if [[ $rc -eq $EXIT_BY_HAND ]]; then by_hand+=("$(basename "$env_file" .env)"); rc=0; fi
      [[ $rc -eq 0 ]] || failed_services+=("$(basename "$env_file" .env)")
    done

    if [[ "${RESTORE_START_DATABASES:-}" == true && -s "$RESTORE_FOLDER_NOTES" ]] && ! "$DRY_RUN"; then
      warn "The folders of these snapshots and the folders that are backed up now differ:"
      while IFS= LC_ALL=C read -r line; do warn "  $line"; done < "$RESTORE_FOLDER_NOTES"
    fi
    if [[ ${#by_hand[@]} -gt 0 ]]; then
      warn "It is not certain that the database that the app opens has been restored for: ${by_hand[*]}. The warnings above say what is left to do."
    fi
    if [[ ${#failed_services[@]} -gt 0 ]]; then
      warn "================================================================="
      warn "The following services failed to restore:"
      for svc in "${failed_services[@]}"; do
        warn "  - $svc"
      done
      warn "================================================================="
      exit 1
    fi
    if "$gap"; then exit "$EXIT_RECORD_GAP"; fi
    if [[ ${#by_hand[@]} -gt 0 ]]; then exit "$EXIT_BY_HAND"; fi
  fi
}

main
