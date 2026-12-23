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
#   --no-gateway-ledger
#                    Restore a gateway without a ledger copy on purpose: the
#                    gateway then asks its administrators to repeat every
#                    removal made since the backup.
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
#   (tagged SERVICE_NAME-files) is restored to / only with the live database.
#   For a plan with PostgreSQL dumps or required SQLite folders,
#   --component @files --snapshot ID selects an older file snapshot.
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
# SIGN-IN GATEWAY (docs/09, "The gateway after a restore")
#   A service whose BACKUP_PATHS lie in the data volume of a gateway, a compose
#   service that sets RESTORE_GUARD_DIR, is restored so that the gateway signs
#   everyone out and repeats the removals made since the backup:
#     1. docker compose stop <gateway>, holding the deploy lock throughout;
#     2. the database's -wal, -shm and -journal files are removed, and the
#        files are restored;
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
DRY_RUN=false
NO_FILES=false
GATEWAY_LEDGER_DIR=""
NO_GATEWAY_LEDGER=false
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
                # database the server keeps for itself (#34 review, H1).
                [[ "${2:-}" =~ ^[a-z_][a-z0-9_]{0,33}$ ]] && [[ ! "$2" =~ ^(postgres|template0|template1)$ ]] \
                  || { echo "--target requires a plain lower-case database name of at most 34 characters, not postgres, template0 or template1" >&2; exit 1; }
                TARGET_DB_ARG="$2"; shift 2 ;;
    --host)     [[ "${2:-}" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,252}$ ]] || { echo "--host requires a host name" >&2; exit 1; }
                RESTORE_HOST="$2"; shift 2 ;;
    --list)     LIST_ONLY=true;    shift ;;
    --dry-run)  DRY_RUN=true;      shift ;;
    --no-files) NO_FILES=true;     shift ;;
    --component) [[ "${2:-}" =~ ^([a-z](-?[a-z0-9]){0,31}|@files)$ ]] || { echo "--component requires a part's name: a service, or @files" >&2; exit 1; }
                COMPONENT="$2"; shift 2 ;;
    --gateway-ledger-dir)
                [[ -n "${2:-}" && -d "${2:-}" ]] || { echo "--gateway-ledger-dir requires a directory" >&2; exit 1; }
                GATEWAY_LEDGER_DIR="$2"; shift 2 ;;
    --no-gateway-ledger) NO_GATEWAY_LEDGER=true; shift ;;
    *)
      echo "Unknown argument: $1" >&2
      echo "Usage: $0 [--service NAME]... [--snapshot ID] [--target DB] [--list] [--dry-run] [--no-files] [--component NAME] [--host NAME] [--gateway-ledger-dir DIR] [--no-gateway-ledger]" >&2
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

# Restic leaves files that are absent from the selected snapshot in place.
# Clear this service's temporary staging so a retry only places SQLite copies
# from the snapshot it restores.
clear_sqlite_stage() {
  local service="$1"
  case "$service" in
    ''|.|..|*/*)
      warn "[$service] The service name must be a single directory name."
      return 1 ;;
  esac
  local base="${SQLITE_STAGING_DIR:-/var/lib/vps-backup/sqlite}"
  [[ -d "$base" ]] || return 0
  base="$(cd -P -- "$base" && pwd)" || return 1
  [[ -n "$base" && "$base" != / ]] || return 1
  local stage="$base/$service"
  if ! rm -rf -- "$stage"; then
    warn "[$service] Could not clear the SQLite staging directory $stage."
    return 1
  fi
}

# place_sqlite_copies SERVICE moves the consistent SQLite copies that
# backup.sh staged (SQLITE_STAGING_DIR/<service>/<original path>) back to their
# original paths, keeping the existing file's owner and mode, and removes any
# stale -wal/-shm/-journal beside them so SQLite cannot replay an old log
# onto the restored database.
place_sqlite_copies() {
  local stage="${SQLITE_STAGING_DIR:-/var/lib/vps-backup/sqlite}/$1"
  [[ -d "$stage" ]] || return 0
  # Callers test this function's status, so errexit cannot catch a failed copy.
  local placement_status=0
  python3 - "$stage" "$VOLUMES_DIR" <<'PY' || placement_status=$?
import errno, hashlib, os, secrets, shutil, stat, sys
stage, volumes = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2])
FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
failed = []


def open_folder(path):
    """Open an absolute path one part at a time, each beneath the last, making
    what is missing. Docker's own folder of volumes may be reached through a
    link, and nothing else."""
    start = "/"
    if path.startswith(volumes + "/"):
        start, path = os.path.realpath(volumes), path[len(volumes):]
    fd = os.open(start, FOLDER)
    for part in filter(None, path.split("/")):
        try:
            os.mkdir(part, 0o755, dir_fd=fd)
        except FileExistsError:
            pass
        below = os.open(part, FOLDER, dir_fd=fd)
        os.close(fd)
        fd = below
    return fd


def place(src, dest):
    name = os.path.basename(dest)
    folder = open_folder(os.path.dirname(dest))
    # A copy takes the mode and owner of the file it replaces, or else its
    # folder's owner.
    try:
        st = os.stat(name, dir_fd=folder, follow_symlinks=False)
        mode = st.st_mode & 0o777
    except FileNotFoundError:
        st = None
    if st is None or not stat.S_ISREG(st.st_mode):
        st, mode = os.fstat(folder), 0o644
    prefix = f".restore-{hashlib.sha256(os.fsencode(name)).hexdigest()[:16]}-"
    aside, tmp = [], prefix + secrets.token_hex(8)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)
    try:
        with open(src, "rb") as fin, open(fd, "wb") as fout:
            shutil.copyfileobj(fin, fout, 1 << 20)
            fout.flush()
            try:
                os.fchown(fd, st.st_uid, st.st_gid)
            except PermissionError:
                pass
            os.fchmod(fd, mode)
            os.fsync(fd)
        # The old database keeps its side files until the copy has its name.
        for side in ("-wal", "-shm", "-journal"):
            try:
                if stat.S_ISDIR(os.stat(name + side, dir_fd=folder, follow_symlinks=False).st_mode):
                    raise IsADirectoryError(errno.EISDIR, "a folder has the name of a side file", name + side)
                os.rename(name + side, tmp + side, src_dir_fd=folder, dst_dir_fd=folder)
            except FileNotFoundError:
                continue
            aside.append(side)
        os.replace(tmp, name, src_dir_fd=folder, dst_dir_fd=folder)
    except BaseException:
        for side in aside:
            os.rename(tmp + side, name + side, src_dir_fd=folder, dst_dir_fd=folder)
        try:
            os.remove(tmp, dir_fd=folder)
        except FileNotFoundError:
            pass
        raise
    os.fsync(folder)
    # The old side files go last, with any that a killed run left aside.
    for left in os.listdir(folder):
        if left.startswith(prefix):
            try:
                os.remove(left, dir_fd=folder)
            except IsADirectoryError:
                pass
    os.close(folder)


for root, _, files in os.walk(stage):
    for name in files:
        src = os.path.join(root, name)
        dest = src[len(stage):]
        try:
            place(src, dest)
        except OSError as e:
            failed.append(f"could not place {dest!r}: {e}")
            continue
        # As bytes: a name that is not UTF-8 would stop print() part way.
        sys.stdout.buffer.write(b"placed " + os.fsencode(dest) + b"\n")
sys.stdout.flush()
sys.exit("\n".join(failed) or 0)
PY
  rm -rf -- "$stage" || return 1
  return "$placement_status"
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

container_is_running() {
  local container_name="$1"
  [[ "$(docker inspect --format '{{.State.Running}}' "$container_name" 2>/dev/null || echo 'false')" == "true" ]]
}

# ---------------------------------------------------------------------------
# The sign-in gateway (see SIGN-IN GATEWAY above)
# ---------------------------------------------------------------------------

VOLUMES_DIR="${BACKUP_DOCKER_VOLUMES_DIR:-/var/lib/docker/volumes}"
VOLUMES_DIR="${VOLUMES_DIR%/}"
RESTORE_DEPLOY_DIR="${RESTORE_DEPLOY_DIR:-/opt/deploy}"
RESTORE_DEPLOY_LOCK="${RESTORE_DEPLOY_LOCK:-/run/vps-deploy.lock}"
GATEWAY_HEALTH_WAIT="${GATEWAY_HEALTH_WAIT:-180}"
# The gateway being restored, while it is stopped; read by _gateway_on_exit.
GATEWAY_STOPPED=""
SIDEFILES_DIR=""

# compose ARGS...: docker compose on the deployed release, as vps-deploy runs
# it (the real directory, the fixed project name). RESTORE_COMPOSE replaces
# "docker compose" in tests.
compose() {
  local dir
  dir="$(cd -P "$RESTORE_DEPLOY_DIR" 2>/dev/null && pwd)" || return 1
  # shellcheck disable=SC2086  # RESTORE_COMPOSE is a command and its words
  (cd "$dir" && COMPOSE_PROJECT_NAME=deploy ${RESTORE_COMPOSE:-docker compose} "$@")
}

# gateways: one line per compose service that sets RESTORE_GUARD_DIR,
# "service TAB guard-volume TAB data-volume..." with Docker's volume names.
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
    if not guard:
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
  real="$(python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$VOLUMES_DIR")"
  [[ "$real" == "$VOLUMES_DIR" ]] || printf '%s\n' --exclude "$real/*_guard"
}

# path_holds P T: P is T, or a directory above it. Both are canonical.
path_holds() { [[ -n "$1" && ( "$1" == / || "$2" == "$1" || "$2" == "$1"/* ) ]]; }

# canon_paths LIST: each colon-separated path of LIST in its canonical forms,
# one per line: normalised ("./", "//" and ".." resolved, as restic records
# a path) and with every link that exists resolved. A form that differs
# from the other is printed too, so a path is compared as written and as it
# lands on disk.
canon_paths() {
  python3 -c '
import os, sys
seen = set()
for p in sys.argv[1].split(":"):
    if not p.strip():
        continue
    for c in (os.path.normpath("/" + p.lstrip("/")) if p.startswith("/") else os.path.normpath(p),
              os.path.realpath(p)):
        if c not in seen:
            seen.add(c)
            print(c)
' "$1"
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
  restic snapshots "$@" --json 2>/dev/null | python3 -c '
import json, sys
s = json.load(sys.stdin)
if s:
    print(s[-1]["id"] + ":" + ":".join(s[-1].get("paths") or []))
'
}

# gateways_for_paths PATHS: one line, "service TAB guard-volume TAB
# data-volume", for each gateway whose data volume a colon-separated PATH
# names, lies inside, or lies above (the volumes directory, or "/"), so that
# a broad restore stops the gateway too. Every path, and the volumes
# directory, is compared in its canonical forms. Nothing when there is none.
# A path that holds or lies in the volumes directory, when the release
# cannot be read, stops the restore.
gateways_for_paths() {
  local list line p svc gvol vol v
  local -a fields paths vdirs
  while IFS= read -r p; do if [[ -n "$p" ]]; then paths+=("$p"); fi; done < <(canon_paths "$1")
  while IFS= read -r v; do if [[ -n "$v" ]]; then vdirs+=("$v"); fi; done < <(canon_paths "$VOLUMES_DIR")
  [[ ${#paths[@]} -gt 0 ]] || return 0
  if ! list="$(gateways)"; then
    for p in "${paths[@]}"; do
      for v in "${vdirs[@]}"; do
        if path_holds "$p" "$v" || path_holds "$v" "$p"; then
          die "[$SERVICE_NAME] The deployed release's compose configuration cannot be read in $RESTORE_DEPLOY_DIR, so restore.sh cannot tell whether $p holds a sign-in gateway's database. Nothing has been restored. Fix the release (sudo vps-deploy), or restore by hand (docs/gateway-restores.md)."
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

# The deploy lock (vps-deploy's), held from the stop to the start, so that no
# deploy starts the gateway on a half-restored database. A restore that took
# the locks for its whole run (take_run_locks) already holds it.
gateway_lock() {
  if "$RUN_LOCKS_HELD"; then
    :
  elif ! command -v flock >/dev/null 2>&1; then
    warn "flock is not installed, so the deploy lock is not held during the gateway's restore."
  else
    exec 8>>"$RESTORE_DEPLOY_LOCK" || die "cannot open the deploy lock $RESTORE_DEPLOY_LOCK"
    info "Waiting for the deploy lock ($RESTORE_DEPLOY_LOCK)..."
    flock -w 1800 8 || die "a deploy has held $RESTORE_DEPLOY_LOCK for 30 minutes; nothing has been stopped. Try again once it has finished."
  fi
  verify_release
}
# verify_release: the deployed release matches its manifest, so the compose
# calls that stop and start the gateway bring up only the files the stack
# gate judged. Run with the deploy lock held, so no deploy switches the
# release in between. RESTORE_VERIFY replaces vps-release in tests.
verify_release() {
  local dir
  dir="$(cd -P "$RESTORE_DEPLOY_DIR" 2>/dev/null && pwd)" \
    || die "[$SERVICE_NAME] the deployed release $RESTORE_DEPLOY_DIR cannot be read; nothing has been stopped."
  # shellcheck disable=SC2086  # RESTORE_VERIFY is a command and its words
  ${RESTORE_VERIFY:-/usr/local/sbin/vps-release verify} "$dir" >&2 \
    || die "[$SERVICE_NAME] the deployed release $dir differs from its manifest, so nothing has been stopped. Run sudo vps-deploy to bring the release back, then restore again."
}
gateway_unlock() { exec 8>&- 2>/dev/null || true; }

# take_run_locks: the deploy lock and the backup lock, held for the whole
# restore, so that no deploy recreates a container and no backup run takes
# a half-restored database or folder as its latest snapshot (#34 review,
# M3). The kernel releases both when the restore ends or dies.
BACKUP_LOCK="${BACKUP_LOCK:-/run/vps-backup.lock}"
RUN_LOCKS_HELD=false
take_run_locks() {
  if ! command -v flock > /dev/null 2>&1; then
    warn "flock is not installed, so the restore holds neither the deploy lock nor the backup lock."
    return 0
  fi
  exec 6>> "$RESTORE_DEPLOY_LOCK" || die "cannot open the deploy lock $RESTORE_DEPLOY_LOCK"
  if ! flock -n 6; then
    info "Waiting for the deploy lock ($RESTORE_DEPLOY_LOCK)..."
    flock -w 1800 6 || die "a deploy has held $RESTORE_DEPLOY_LOCK for 30 minutes; nothing has been restored. Try again once it has finished."
  fi
  exec 7>> "$BACKUP_LOCK" || die "cannot open the backup lock $BACKUP_LOCK"
  if ! flock -n 7; then
    info "Waiting for the backup run to finish ($BACKUP_LOCK)..."
    flock -w 1800 7 || die "a backup run has held $BACKUP_LOCK for 30 minutes; nothing has been restored. Try again once it has finished."
  fi
  RUN_LOCKS_HELD=true
}

# Set in each restore_service, which a multi-service restore runs in a
# subshell, where an EXIT trap from outside does not run.
_gateway_on_exit() {
  [[ -n "$GATEWAY_STOPPED" ]] || return 0
  local svc
  for svc in $GATEWAY_STOPPED; do
    warn "The sign-in gateway '$svc' is stopped, and the restore did not finish. Once its data is in place, run these from the deployed release (cd -P /opt/deploy; COMPOSE_PROJECT_NAME=deploy):"
    warn "  docker compose run --rm --no-deps -T $svc -after-restore"
    warn "  docker compose up -d $svc"
  done
  if [[ -n "$SIDEFILES_DIR" && -d "$SIDEFILES_DIR" ]]; then
    warn "The gateway database's -wal/-shm files from before the restore are kept in $SIDEFILES_DIR."
  fi
}

# gateway_stop SERVICE DATA-VOLUME: stop the gateway, and move its SQLite
# side files aside (to a root-only directory outside the volume), so that a
# write-ahead log from after the backup is never applied to the restored
# database. They are deleted once the restore has succeeded, and put back if
# it fails, so a failed restore loses nothing.
gateway_stop() {
  local svc="$1" data="$VOLUMES_DIR/$2/_data" f rel
  info "[$SERVICE_NAME] Stopping the sign-in gateway '$svc' for the restore..."
  compose stop "$svc" || die "[$SERVICE_NAME] could not stop the gateway '$svc'; nothing has been restored."
  GATEWAY_STOPPED="${GATEWAY_STOPPED:+$GATEWAY_STOPPED }$svc"
  [[ -d "$data" && ! -L "$data" ]] || return 0
  while IFS= read -r -d '' f; do
    rel="${f#"$data"/}"
    if ! { install -d -m 0700 "$SIDEFILES_DIR/$2/$(dirname "$rel")" && mv -f -- "$f" "$SIDEFILES_DIR/$2/$rel"; }; then
      warn "[$SERVICE_NAME] Could not move $f aside."
      return 1
    fi
    info "  moved aside $f"
  done < <(find "$data" -maxdepth 2 -type f \( -name '*.db-wal' -o -name '*.db-shm' -o -name '*.db-journal' \) -print0)
}

# sidefiles_put_back: after a failed restore, each side file goes back where
# it was, unless the restore has put a file there.
sidefiles_put_back() {
  local f rel vol
  [[ -n "$SIDEFILES_DIR" && -d "$SIDEFILES_DIR" ]] || return 0
  while IFS= read -r -d '' f; do
    rel="${f#"$SIDEFILES_DIR"/}" vol="${rel%%/*}"
    [[ -e "$VOLUMES_DIR/$vol/_data/${rel#*/}" ]] || mv -f -- "$f" "$VOLUMES_DIR/$vol/_data/${rel#*/}"
  done < <(find "$SIDEFILES_DIR" -type f -print0)
  warn "[$SERVICE_NAME] The restore failed; the database's side files are back in place."
  rm -rf -- "$SIDEFILES_DIR"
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
  [[ -f "$src" && ! -L "$src" ]] || return 0   # refused earlier unless --no-gateway-ledger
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
    || { warn "[$SERVICE_NAME] Could not install the ledger copy in $gvol."; return 1; }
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
  if [[ "$gvol" != "-" ]]; then gateway_install_ledger "$gvol" || return 1; fi
  info "[$SERVICE_NAME] Marking the restored database (-after-restore)..."
  out="$(compose run --rm --no-deps -T "$svc" -after-restore 2>&1)" || rc=$?
  printf '%s\n' "$out" | sed 's/^/  /'
  if [[ $rc -ne 0 ]]; then
    if grep -q 'flag provided but not defined' <<< "$out"; then
      # A gateway image from before restore detection: it cannot be told,
      # and starting it is what a restore did before. Said loudly.
      warn "[$SERVICE_NAME] The gateway image predates restore detection, so it cannot sign everyone out after this restore. Sign everyone out from its admin pages, and repeat any removal made since the backup."
    else
      warn "[$SERVICE_NAME] -after-restore failed (exit $rc), so the gateway '$svc' has been left stopped."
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
  local svc="$1" reason="$2" notifier="${BACKUP_NOTIFY:-/usr/local/bin/vps-notify}"
  [[ -x "$notifier" ]] || { warn "[$SERVICE_NAME] No notifier at $notifier, so no alert was sent."; return 0; }
  "$notifier" "Gateway restore of $svc needs a person" \
"$reason On the server, as root: cd -P /opt/deploy && COMPOSE_PROJECT_NAME=deploy docker compose run --rm --no-deps -T $svc -check-revocations. It lists what does not hold; remove each again from the gateway's admin pages, then run the check again until it passes (docs/gateway-restores.md)." \
    urgent rotating_light || warn "[$SERVICE_NAME] The alert could not be sent."
}

# gateway_start SERVICE: start the gateway and check, once it has started,
# that every recorded removal holds. The check runs only after the start,
# because the start is what repeats the removals; before it, the check reports
# the restore as pending. Non-zero, with an urgent alert, when the gateway is
# unhealthy or the check fails. The gateway is never stopped for this.
gateway_start() {
  local svc="$1" out rc=0 health waited=0
  info "[$SERVICE_NAME] Starting the gateway '$svc'; it signs everyone out and repeats the recorded removals."
  compose up -d "$svc" || { warn "[$SERVICE_NAME] could not start the gateway '$svc'."; return 1; }
  GATEWAY_STOPPED="$(tr ' ' '\n' <<< "$GATEWAY_STOPPED" | grep -vxF -- "$svc" | tr '\n' ' ' | sed 's/ *$//')"
  # -check-revocations runs only on a started gateway: the start repeats the
  # removals, and before it the check reports the restore as pending.
  while health="$(gateway_container_health "$svc")"; [[ "$health" == starting || "$health" == restarting || "$health" == created ]] && (( waited < GATEWAY_HEALTH_WAIT )); do
    sleep 5; waited=$((waited + 5))
  done
  if [[ "$health" != healthy && "$health" != running ]]; then
    warn "[$SERVICE_NAME] The gateway '$svc' is $health after ${waited}s, so -check-revocations has not run; check its log (docker compose logs $svc)."
    gateway_alert "$svc" "After the restore the gateway is $health, not serving, after ${waited} s, so -check-revocations has not run. Read its log (docker compose logs $svc) first: a start refused for DATA_ENCRYPTION_KEY needs the key the backup was made with."
    return 1
  fi
  out="$(compose run --rm --no-deps -T "$svc" -check-revocations 2>&1)" || rc=$?
  printf '%s\n' "$out" | sed 's/^/  /'
  if [[ $rc -ne 0 ]] && grep -q 'flag provided but not defined' <<< "$out"; then
    warn "[$SERVICE_NAME] The gateway image cannot run -check-revocations."
    return 0
  fi
  if [[ $rc -ne 0 ]]; then
    local reason="After the restore, -check-revocations failed (exit $rc): not every recorded removal holds. The gateway '$svc' is serving, with everyone signed out, but a removal made since the backup may have come back."
    warn "[$SERVICE_NAME] -check-revocations failed (exit $rc): not every recorded removal holds."
    if grep -qi 'cannot be read' <<< "$out"; then
      reason+=" Some ledger lines cannot be read: if DATA_ENCRYPTION_KEY was rotated after the copy was made, set DATA_ENCRYPTION_KEY_PREVIOUS to the earlier key in the gateway's settings, deploy, and restore again."
      warn "[$SERVICE_NAME] Some ledger lines cannot be read. If DATA_ENCRYPTION_KEY was rotated after the copy was made, set DATA_ENCRYPTION_KEY_PREVIOUS to the earlier key in the gateway's settings, deploy, and restore again."
    fi
    gateway_alert "$svc" "$reason"
    return 1
  fi
}

# A failed backup still saves the other files. Check the staged copies in
# the selected snapshot before taking any clients down or writing the files.
require_sqlite_copies() {
  local base="${SQLITE_STAGING_DIR:-/var/lib/vps-backup/sqlite}" stage
  # backup.sh records the physical path, even when the base is a symlink.
  stage="$(python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$base")/$SERVICE_NAME" || return 1
  local -a source=(latest --tag "${SERVICE_NAME}-files")
  if [[ -n "${1:-}" ]]; then source=("$1"); fi
  restic ls --json --recursive "${source[@]}" "$stage" | python3 -c '
import json, sys
stage = sys.argv[1]
missing = set(sys.argv[2].split(":"))
for line in sys.stdin:
    entry = json.loads(line)
    if entry.get("type") == "file":
        missing = {p for p in missing if not entry["path"].startswith(stage + p + "/")}
if missing:
    sys.exit("no SQLite database in " + " ".join(sorted(missing)))
' "$stage" "$SQLITE_REQUIRED"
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
      while IFS= read -r source; do
        [[ -z "$source" || ":$SQLITE_REQUIRED:" != *":$source:"* ]] || return 1
      done <<< "$mounts"
    fi
    held="$(cd -P "$RESTORE_DEPLOY_DIR" && COMPOSE_PROJECT_NAME=deploy /usr/local/sbin/vps-deploy-precheck --all-due --restore-database "$svc")" || return 1
    [[ -z "$held" ]] || return 1
    compose up -d --wait --no-build --no-recreate "$svc" || return 1
  fi
  container_is_running "$container"
}

# ---------------------------------------------------------------------------
# The apps that use the files being restored
# ---------------------------------------------------------------------------
#
# Every container that uses a folder is stopped before the folder is restored,
# whatever started it, and whether it writes there or only reads, so that each
# app opens the restored files when it starts. The deploy lock, held for the
# whole run, keeps a deploy from starting one before then.

# The stopped containers, each "id TAB name TAB restart policy to put back".
APPS_STOPPED=()
# Whether this service's restore has begun to change live data.
RESTORE_WRITING=false
# One file for each service whose restore began and did not finish. Each line
# is a run's process ID and the command that starts the containers it stopped.
RESTORE_UNFINISHED_DIR="${RESTORE_UNFINISHED_DIR:-/var/lib/vps-backup/restore-unfinished}"

# apps_using PATHS GATEWAYS: one line, "id TAB name TAB restart policy TAB
# removed when stopped", for each running container that mounts one of the
# colon-separated PATHS, a folder inside it or a folder above it. A container
# of a gateway (a gateways_for_paths line) is left to gateway_stop. The oldest
# comes first, so that a container starts after one whose network it shares.
apps_using() {
  local ids found
  command -v docker > /dev/null 2>&1 || return 0
  # A container can end between the two commands, so they are repeated.
  for _ in 1 2 3; do
    ids="$(docker ps --quiet --no-trunc)" || return 1
    [[ -n "$ids" ]] || return 0
    # shellcheck disable=SC2086  # one argument for each container
    if found="$(docker inspect --type container --format '[{{json .Id}},{{json .Name}},{{json .HostConfig.RestartPolicy}},{{json .HostConfig.AutoRemove}},{{json .Config.Labels}},{{json .Mounts}}]' -- $ids 2> /dev/null)"; then
      python3 -c '
import json, os, sys
paths, gateways, volumes = sys.argv[1:]
gateways = {line.split("\t")[0] for line in gateways.splitlines()}
def forms(p):
    return {os.path.normpath("/" + p.lstrip("/")), os.path.realpath(p)}
def inside(a, b):
    return b == "/" or a == b or a.startswith(b + "/")
restored = set().union(*(forms(p) for p in paths.split(":") if p))
for line in reversed(sys.stdin.read().splitlines()):
    cid, name, policy, removed, labels, mounts = json.loads(line)
    label = lambda key: (labels or {}).get("com.docker.compose." + key)
    if label("project") == "deploy" and label("service") in gateways and label("oneoff") != "True":
        continue
    used = set()
    for m in mounts or []:
        if m.get("Source"):
            used |= forms(m["Source"])
        if m.get("Type") == "volume" and m.get("Name"):
            used |= forms(volumes + "/" + m["Name"] + "/_data")
    if not any(inside(u, r) or inside(r, u) for u in used for r in restored):
        continue
    again = policy.get("Name") or "no"
    if again in ("no", "unless-stopped"):  # neither starts a container that was stopped
        again = "-"
    elif policy.get("MaximumRetryCount"):
        again += ":%d" % policy["MaximumRetryCount"]
    print(cid, name.lstrip("/"), again, "true" if removed else "false", sep="\t")
' "$1" "$2" "$VOLUMES_DIR" <<< "$found"
      return
    fi
  done
  return 1
}

# no_app_uses PATHS GATEWAYS: whether no container uses PATHS now.
no_app_uses() {
  local found
  if ! found="$(apps_using "$1" "$2")"; then
    warn "[$SERVICE_NAME] Docker did not list the running containers, so restore.sh cannot tell which of them use the folders to restore."
    return 1
  fi
  [[ -n "$found" ]] || return 0
  warn "[$SERVICE_NAME] These containers are running and use the folders to restore: $(cut -f2 <<< "$found" | paste -sd ' ' -)."
  return 1
}

# linked_folder PATHS: the first folder on the way to one of PATHS that is a
# link, if there is one. restic would put a folder of its own in the link's
# place, and the restored files would miss the folder that the link leads to.
# Below a volume's _data folder a link is the app's own, and restic restores it.
linked_folder() {
  python3 -c '
import os, sys
volumes = os.path.normpath(sys.argv[2])
for p in filter(None, sys.argv[1].split(":")):
    p = os.path.normpath(p)
    in_volume = p.startswith(volumes + "/")
    ways = [p.split("/")[1:][:volumes.count("/") + 2 if in_volume else None]]
    if volumes.startswith(p.rstrip("/") + "/"):
        ways.append(volumes.split("/")[1:])
    for way in ways:
        for i in range(len(way)):
            folder = "/" + "/".join(way[:i + 1])
            if os.path.islink(folder):
                print(folder)
                sys.exit()
' "$1" "$VOLUMES_DIR"
}

# stop_apps PATHS GATEWAYS: stop every container that uses PATHS, and keep
# what start_apps needs. When one cannot be stopped, those that were are
# started again and nothing has been restored.
stop_apps() {
  local found id name policy removed link
  local -a ids=()
  link="$(linked_folder "$1")" || return 1
  if [[ -n "$link" ]]; then
    warn "[$SERVICE_NAME] $link is a link, and a restore would put a folder in its place. The folders have not been restored. Replace the link with a mount of the folder it leads to (a bind mount in /etc/fstab), then restore again."
    return 1
  fi
  # When Docker does not answer, no_app_uses below says so.
  found="$(apps_using "$1" "$2")" || found=""
  if [[ -n "$found" ]]; then
    info "[$SERVICE_NAME] Stopping every container that uses the folders to restore: $(cut -f2 <<< "$found" | paste -sd ' ' -)"
    while IFS=$'\t' read -r id name policy removed; do
      ids+=("$id")
      if [[ "$removed" == true ]]; then
        warn "[$SERVICE_NAME] '$name' was started with --rm, so Docker removes it when it stops and restore.sh cannot start it again."
        continue
      fi
      APPS_STOPPED+=("$id"$'\t'"$name"$'\t'"$policy")
      # Docker itself would start an "always" container again when it restarts.
      [[ "$policy" == - ]] || docker update --restart unless-stopped "$id" > /dev/null || true
    done <<< "$found"
    docker stop "${ids[@]}" > /dev/null || true
  fi
  no_app_uses "$1" "$2" && return 0
  warn "[$SERVICE_NAME] The folders have not been restored."
  "$RESTORE_WRITING" || start_apps || true
  return 1
}

# stop_apps_before_dumps SELECTOR...: stop_apps for the file snapshot that is
# restored after the databases, so that a refusal comes before the first of them.
stop_apps_before_dumps() {
  local selected gws
  selected="$(file_snapshot "$@")" || return 1
  [[ -n "${selected#*:}" ]] || return 0
  gws="$(gateways_for_paths "$BACKUP_PATHS:${selected#*:}")" || return 1
  stop_apps "${selected#*:}" "$gws"
}

# apps_start_command: the command that starts the stopped containers.
apps_start_command() {
  local entry name policy updates="" start=""
  for entry in "${APPS_STOPPED[@]}"; do
    IFS=$'\t' read -r _ name policy <<< "$entry"
    [[ "$policy" == - ]] || updates+="docker update --restart $policy $name && "
    start+=" $name"
  done
  [[ -z "$start" ]] || printf '%sdocker start%s\n' "$updates" "$start"
}

start_apps() {
  local entry id name policy failed=""
  [[ ${#APPS_STOPPED[@]} -gt 0 ]] || return 0
  for entry in "${APPS_STOPPED[@]}"; do
    IFS=$'\t' read -r id name policy <<< "$entry"
    if ! docker start "$id" > /dev/null; then
      failed+=" $name"
    elif [[ "$policy" != - ]]; then
      docker update --restart "$policy" "$id" > /dev/null \
        || warn "[$SERVICE_NAME] '$name' is running, and its restart policy is now unless-stopped. Put it back with: docker update --restart $policy $name"
    fi
  done
  APPS_STOPPED=()
  if [[ -n "$failed" ]]; then
    warn "[$SERVICE_NAME] These containers could not be started again:$failed. Deploy the server again to start its apps (sudo vps-deploy)."
    return 1
  fi
  info "[$SERVICE_NAME] The stopped containers are running again."
}

# restore_begins, restore_finished: the record of a restore that has begun to
# change live data. A record that a later run finds is of one that was killed
# or failed.
restore_begins() {
  local record="$RESTORE_UNFINISHED_DIR/$SERVICE_NAME"
  "$RESTORE_WRITING" && return 0
  if ! { install -d -m 0700 "$RESTORE_UNFINISHED_DIR" \
         && printf '%s\t%s\n' "$$" "$(apps_start_command)" >> "$record" && sync "$record"; }; then
    warn "[$SERVICE_NAME] Could not write $record, so the folders have not been restored."
    return 1
  fi
  RESTORE_WRITING=true
}
restore_finished() {
  local run command
  while IFS=$'\t' read -r run command; do
    [[ "$run" == "$$" || -z "$command" ]] \
      || warn "[$SERVICE_NAME] An earlier restore did not finish, and it stopped containers. Start them with: $command"
  done < "$RESTORE_UNFINISHED_DIR/$SERVICE_NAME"
  rm -f -- "${RESTORE_UNFINISHED_DIR:?}/${SERVICE_NAME:?}"
  RESTORE_WRITING=false
}
report_unfinished() {
  local f
  for f in "$RESTORE_UNFINISHED_DIR"/*; do
    [[ -f "$f" ]] || continue
    warn "The last restore of '${f##*/}' did not finish. Restore '${f##*/}' again before you start the apps that use its data."
  done
}

# _apps_on_exit: a restore that ends early starts the containers again only if
# it has changed nothing. Otherwise it says which of them stay stopped.
_apps_on_exit() {
  [[ ${#APPS_STOPPED[@]} -gt 0 ]] || return 0
  if ! "$RESTORE_WRITING"; then
    start_apps || true
    return 0
  fi
  warn "[$SERVICE_NAME] The restore did not finish. These containers stay stopped: $(printf '%s\n' "${APPS_STOPPED[@]}" | cut -f2 | paste -sd ' ' -)."
  warn "  Restore '$SERVICE_NAME' again first. Then start the containers with: $(apps_start_command)"
}

# restore_live_files [SHOW_PATHS [FILE_ID]]: restore the selected files to /, the
# live paths. Every gateway whose data the paths hold is stopped first (under
# the deploy lock), its side files moved aside, its ledger copy put back and
# its database marked before it starts again. No guard volume is ever
# written by restic. Returns non-zero on any failure, never by errexit alone
# (a multi-service restore runs this inside a condition, where errexit is off).
restore_live_files() {
  local show_file_paths="${1:-false}"
  local -a selector=(latest --tag "${SERVICE_NAME}-files")
  if [[ -n "${2:-}" ]]; then
    selector=("$2")  # Full ID already resolved within this service's file family.
  fi
  local gws line svc gvol dvol src failed=0 snap_time
  local -a g_svc=() g_guard=() g_data=() excludes=()
  # The paths the snapshot holds are what the restore writes; a BACKUP_PATHS
  # changed since the backup must not let a gateway's database past.
  local selected snap
  if ! selected="$(file_snapshot "${selector[@]}")" || [[ ! "$selected" =~ ^[0-9a-f]{64}:. ]]; then
    warn "[$SERVICE_NAME] Could not read the snapshot's paths; nothing has been restored."
    return 1
  fi
  selector=("${selected%%:*}")
  snap="${selected#*:}"
  if "$show_file_paths" && [[ -n "$snap" ]]; then
    info "  Snapshot paths: $snap"
  fi
  gws="$(gateways_for_paths "$BACKUP_PATHS:$snap")" || return 1
  while IFS=$'\t' read -r svc gvol dvol; do
    [[ -n "$svc" ]] || continue
    g_svc+=("$svc") g_guard+=("$gvol") g_data+=("$dvol")
  done <<< "$gws"
  while IFS= read -r line; do excludes+=("$line"); done < <(guard_excludes)

  if [[ ${#g_svc[@]} -gt 0 ]]; then
    # The ledger copies are checked before anything is stopped.
    snap_time="$(restic snapshots "${selector[@]}" --json 2>/dev/null \
      | python3 -c 'import json,sys; s=json.load(sys.stdin); print(s[-1]["time"][:16].replace("T"," ")+" UTC" if s else "unknown")' 2>/dev/null || echo unknown)"
    for i in "${!g_svc[@]}"; do
      [[ -n "$GATEWAY_LEDGER_DIR" && "${g_guard[$i]}" != "-" ]] || continue
      src="$(ledger_copy "${g_guard[$i]}")"
      if [[ -f "$src" && ! -L "$src" ]]; then
        info "[$SERVICE_NAME] Gateway '${g_svc[$i]}': the backup was taken at $snap_time, and the ledger copy for ${g_guard[$i]} reaches $(ledger_newest "$src")."
      elif ! "$NO_GATEWAY_LEDGER"; then
        warn "[$SERVICE_NAME] --gateway-ledger-dir has no copy for ${g_guard[$i]} (the guard of '${g_svc[$i]}'), so nothing has been stopped or restored. Pass the right copy, or add --no-gateway-ledger to restore without it."
        return 1
      fi
    done
  fi

  clear_sqlite_stage "$SERVICE_NAME" || return 1
  if [[ ${#g_svc[@]} -eq 0 && -n "$SQLITE_REQUIRED" ]]; then
    require_sqlite_copies "${selector[0]}" || return 1
  fi
  stop_apps "$snap" "$gws" || return 1
  if [[ ${#g_svc[@]} -gt 0 ]]; then
    gateway_lock
    SIDEFILES_DIR="${RESTORE_SIDEFILE_DIR:-/var/lib/vps-backup/restore-sidefiles}/$SERVICE_NAME-$(date -u +%Y%m%dT%H%M%SZ)"
    for i in "${!g_svc[@]}"; do
      gateway_stop "${g_svc[$i]}" "${g_data[$i]}" || { sidefiles_put_back; gateway_unlock; return 1; }
    done
  fi

  info "[$SERVICE_NAME] Restoring file paths (${selector[0]} snapshot)..."
  if ! no_app_uses "$snap" "" || ! restore_begins \
     || ! restic restore "${selector[@]}" --target / "${excludes[@]}" \
     || ! no_app_uses "$snap" "" || ! place_sqlite_copies "$SERVICE_NAME"; then
    warn "[$SERVICE_NAME] The file restore failed."
    sidefiles_put_back
    gateway_unlock
    return 1
  fi
  info "[$SERVICE_NAME] File paths restored."
  [[ -z "$SIDEFILES_DIR" ]] || rm -rf -- "${SIDEFILES_DIR:?}"

  for i in "${!g_svc[@]}"; do
    gateway_mark "${g_svc[$i]}" "${g_guard[$i]}" || { gateway_unlock; return 1; }
  done
  restore_finished
  start_apps || failed=1
  for i in "${!g_svc[@]}"; do
    gateway_start "${g_svc[$i]}" || failed=1
  done
  gateway_unlock
  return "$failed"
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
  # PostgreSQL will store it (#34 review, H1). The answer is read whole, never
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
_rename_db() {
  _psql_admin template1 --command "ALTER DATABASE \"$1\" RENAME TO \"$2\";" > /dev/null 2>&1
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
    warn "The database as it was before the restore is kept as '$ROLLBACK_DB'."
    ROLLBACK_DB=""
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
    "$has_kept" && warn "The database as it was before the restore is kept as '$kept'."
    return 0
  fi
  RESTORE_VERIFIED=false
  # Each rename is judged by what exists afterwards, not by the client's
  # status, which a stop can end after the server has done it.
  if "$has_target"; then
    live="$TARGET_DB, as it was before the restore"
  elif "$has_kept" && { _rename_db "$kept" "$TARGET_DB" || :; db_exists "$TARGET_DB"; } && ! db_exists "$kept"; then
    live="$TARGET_DB, renamed back from $kept"
    has_kept=false
  elif "$has_tmp" && "$verified" && { _rename_db "$tmp" "$TARGET_DB" || :; db_exists "$TARGET_DB"; } && ! db_exists "$tmp"; then
    live="$TARGET_DB, the restored and verified database"
    has_tmp=false
  fi
  if "$has_tmp"; then
    _drop_db "$tmp" || note="; drop the restore's own database '$tmp' by hand"
  fi
  if [[ -n "$live" ]]; then
    warn "The restore did not finish. The live database is $live${note}."
    "$has_kept" && warn "The database as it was before the restore is kept as '$kept'."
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
# family: --snapshot's, which must belong to that family (#34 review, L1), or
# the latest. When the family holds snapshots from more than one host and
# --host is not given, it refuses rather than take another server's (L7).
resolve_snapshot() {
  restic snapshots --json --tag "$1" ${RESTORE_HOST:+--host "$RESTORE_HOST"} 2>/dev/null \
    | python3 -c '
import json, sys
want, tag, host = sys.argv[1], sys.argv[2], sys.argv[3]
snaps = json.load(sys.stdin) or []
if not snaps:
    sys.exit(f"no snapshot with tag {tag}" + (f" from host {host}" if host else ""))
if want == "latest":
    hosts = sorted({s.get("hostname", "") for s in snaps})
    if len(hosts) > 1 and not host:
        sys.exit(f"the snapshots tagged {tag} come from more than one host ({chr(44).join(hosts)}); name one with --host")
    print(max(snaps, key=lambda s: s["time"])["id"])
else:
    found = [s["id"] for s in snaps if s["id"] == want or s.get("short_id") == want or (len(want) >= 8 and s["id"].startswith(want))]
    if len(found) != 1:
        sys.exit(f"the snapshot {want} is not one of the family tagged {tag}")
    print(found[0])
' "$SNAPSHOT" "$1" "$RESTORE_HOST"
}

# pg_restore_into TAG: restore TAG's dump into a database of the restore's
# own, check it, then rename it into place as TARGET_DB, keeping an existing
# TARGET_DB renamed for rollback. psql stops at the first error and loads the
# dump in one transaction, and the dump must end with pg_dump's completion
# line, so a truncated or failed load is never taken for a restore (#34
# review, M4). Uses the globals restore_service sets. Called only where
# errexit holds, never in a condition.
pg_restore_into() {
  local tag="$1" snap tmp tail_pid table_count rollback_db
  if ! snap="$(resolve_snapshot "$tag" 2>&1)"; then
    die "[$SERVICE_NAME] ${snap##*$'\n'}; nothing has been restored."
  fi
  info "  Snapshot: $snap"
  tmp="restore_$(date -u +%Y%m%d%H%M%S)_$$"
  ! db_exists "$tmp" || die "[$SERVICE_NAME] A database named '$tmp' already exists; nothing has been restored."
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
    ROLLBACK_DB="$rollback_db" ROLLBACK_ARMED=true
    _psql_admin template1 \
      --command "ALTER DATABASE \"$TARGET_DB\" RENAME TO \"$rollback_db\";" > /dev/null
  fi
  _psql_admin template1 --command "ALTER DATABASE \"$tmp\" RENAME TO \"$TARGET_DB\";" > /dev/null
  # One command, so a signal finds the state before it or after it. After
  # it, ROLLBACK_DB still names the kept copy, until pg_restore_done has
  # printed it, and _rollback_db_now names it on any exit before that.
  RESTORE_TMP_DB="" RESTORE_VERIFIED=false ROLLBACK_ARMED=false
}

# pg_restore_done: the restore has succeeded; clear the rollback marker and
# say what to do with the database kept for rollback.
pg_restore_done() {
  # The kept copy's name is cleared only once it has been printed, so that a
  # stop before then still has the exit trap name it.
  local _preserved="$ROLLBACK_DB"

  info "================================================================="
  info "Restore complete — $SERVICE_NAME -> $TARGET_DB."
  info "================================================================="

  if [[ -n "$_preserved" ]]; then
    echo ""
    echo "  Pre-restore database preserved as: '$_preserved'"
    echo "  Verify the restore, then drop it. psql reads the password inside the"
    echo "  container, so it is never on a command line (#34 review, L4):"
    # shellcheck disable=SC2016  # printed for the reader, not expanded
    printf '    docker exec -it %s sh -c %s\n' "$CONTAINER_NAME" \
      "'PGPASSWORD=\"\$POSTGRES_PASSWORD\" exec psql -U $DB_USER -d template1'"
    printf '    DROP DATABASE "%s";\n' "$_preserved"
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
# <copy>--<service>. A declared copy's restore never falls back to a looser
# name, which could reach another copy's container (#34 review, H2).
plan_container() {
  local labels
  labels="$(docker inspect --type container -f '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}}' -- "$3" 2>/dev/null)" || return 1
  [[ "$labels" == "deploy $1--$2" ]]
}

restore_dump() {
  local kind container user db name tag resolved
  IFS=: read -r kind container user db <<< "$1"
  if ! name="$(plan_component "$SERVICE_NAME" "$container")"; then
    warn "[$SERVICE_NAME] The container $container is not one of $SERVICE_NAME's."
    return 1
  fi
  tag="${SERVICE_NAME}-dump-${name}"
  resolved="$container"
  if ! plan_container "$SERVICE_NAME" "$name" "$container"; then
    warn "[$SERVICE_NAME] No container named $container belongs to $SERVICE_NAME's service $name; nothing has been restored."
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

# Preview the interruption without querying or stopping containers.
preview_file_restore() {
  if [[ -n "$SQLITE_REQUIRED" && -z "${2:-}" ]]; then
    # When the preview has listed paths, check that same snapshot.
    require_sqlite_copies "${3:-${1:-}}" || return 1
  fi
  echo "DRY-RUN: docker stop (every running container that uses the folders to restore)"
  echo "DRY-RUN: restic restore ${1:-latest --tag ${SERVICE_NAME}-files} --target / (every *_guard volume excluded)"
  echo "DRY-RUN: docker start (the same containers, once the restore has finished; they stay stopped if it fails)"
}

restore_plan_service() {
  local entry any=false n file_id="" selected
  export RESTIC_REPOSITORY RESTIC_PASSWORD
  if [[ -n "$TARGET_DB_ARG" && ( -z "$COMPONENT" || "$COMPONENT" == @files ) ]] ||
     [[ "$SNAPSHOT" != latest && -z "$COMPONENT" ]]; then
    warn "[$SERVICE_NAME] --target and --snapshot apply to one part of $SERVICE_NAME: add --component with its name."
    return 1
  fi
  # A dump replaces its database as soon as it succeeds. For a whole copy,
  # check required SQLite data first and keep that file snapshot for later.
  if [[ -z "$COMPONENT" && -n "${BACKUP_PATHS:-}" && -n "$SQLITE_REQUIRED" ]] && ! "$NO_FILES"; then
    selected="$(file_snapshot latest --tag "${SERVICE_NAME}-files")" || return 1
    file_id="${selected%%:*}"
    [[ "$file_id" =~ ^[0-9a-f]{64}$ ]] || { warn "[$SERVICE_NAME] No file snapshots found."; return 1; }
    require_sqlite_copies "$file_id" || return 1
  fi
  if [[ -z "$COMPONENT" && -n "${BACKUP_PATHS:-}" ]] && ! "$NO_FILES" && ! "$DRY_RUN"; then
    if [[ -n "$file_id" ]]; then set -- "$file_id"; else set -- latest --tag "${SERVICE_NAME}-files"; fi
    stop_apps_before_dumps "$@" || return 1
  fi
  for entry in ${BACKUP_DUMPS//,/ }; do
    n="$(plan_component "$SERVICE_NAME" "$(cut -d: -f2 <<< "$entry")")" || n=""
    [[ -z "$COMPONENT" || "$COMPONENT" == "$n" ]] || continue
    any=true
    # Called plainly, never in a condition: errexit and the ERR trap must
    # stay on, so a failed PostgreSQL step rolls its database back.
    restore_dump "$entry"
    [[ ${#APPS_STOPPED[@]} -eq 0 ]] || restore_begins
  done
  if [[ -n "${BACKUP_PATHS:-}" ]] && [[ -z "$COMPONENT" || "$COMPONENT" == @files ]]; then
    any=true
    if "$NO_FILES"; then
      info "[$SERVICE_NAME] --no-files: skipping file snapshot restore."
      [[ "$SNAPSHOT" == latest ]] || return 1
    elif [[ -n "$file_id" || "$SNAPSHOT" != latest ]]; then
      if [[ -z "$file_id" ]] && ! file_id="$(resolve_snapshot "${SERVICE_NAME}-files" 2>&1)"; then
        warn "[$SERVICE_NAME] ${file_id##*$'\n'}; nothing has been restored."
        return 1
      fi
      if "$DRY_RUN"; then
        preview_file_restore "$file_id" || return 1
      else
        restore_live_files true "$file_id"
      fi
    elif "$DRY_RUN"; then
      preview_file_restore || return 1
    else
      restore_live_files
    fi
  fi
  "$any" || { warn "[$SERVICE_NAME] has no part named $COMPONENT."; return 1; }
  "$DRY_RUN" || info "Restore complete — $SERVICE_NAME."
}

# ---------------------------------------------------------------------------
# Per-service restore
# ---------------------------------------------------------------------------

restore_service() {
  # A multi-service restore runs this in a subshell, where the main shell's
  # EXIT trap does not run.
  trap 'trap "" INT TERM HUP; _rollback_on_exit >&3 2>&5; _apps_on_exit >&3 2>&5; _gateway_on_exit >&3 2>&5' EXIT
  local env_file="$1"
  local resolved_container_name="" SQLITE_REQUIRED=""

  # Reset per-service state. Not declared local — _rollback_db must see these.
  ROLLBACK_DB="" ROLLBACK_ARMED=false RESTORE_TMP_DB=""
  SERVICE_NAME="" CONTAINER_NAME="" DB_NAME="" DB_USER="" DB_PASSWORD=""
  RESTIC_REPOSITORY="" RESTIC_PASSWORD="" STDIN_FILENAME="" BACKUP_PATHS=""
  BACKUP_DUMPS="" PG_PASSWORD_INSIDE=false
  APPS_STOPPED=() RESTORE_WRITING=false

  [[ -f "$env_file" ]] || { warn "Service config not found: $env_file"; return 1; }

  # shellcheck source=/dev/null
  source "$env_file"

  # Use the same file snapshot selection for a required SQLite copy
  # with or without PostgreSQL. Leave ordinary files-only restores alone.
  if [[ -n "${BACKUP_DUMPS:-}" ||
        ( -z "${DB_NAME:-}" && -n "${BACKUP_PATHS:-}" && -n "$SQLITE_REQUIRED" &&
          "$COMPONENT" == @files && "$SNAPSHOT" != latest ) ]]; then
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

    if "$DRY_RUN"; then
      local gws snap selected
      if selected="$(file_snapshot latest --tag "${SERVICE_NAME}-files")" && [[ -n "${selected#*:}" ]]; then
        info "  Snapshot paths: ${selected#*:}"
      fi
      snap="${selected#*:}"
      gws="$(gateways_for_paths "$BACKUP_PATHS:$snap")"
      [[ -z "$gws" ]] || cut -f1 <<< "$gws" | sed 's/^/DRY-RUN: docker compose stop /; s/$/ (a sign-in gateway), and move its database'"'"'s -wal and -shm aside/'
      preview_file_restore "" "$gws" "${selected%%:*}" || return 1
      while IFS=$'\t' read -r svc gvol _; do
        [[ -n "$svc" ]] || continue
        [[ -z "$GATEWAY_LEDGER_DIR" ]] || echo "DRY-RUN: install $(ledger_copy "$gvol") as the ledger of $gvol, as uid 65532 in a container"
        echo "DRY-RUN: docker compose run --rm --no-deps -T $svc -after-restore; docker compose up -d $svc; -check-revocations"
      done <<< "$gws"
      return 0
    fi

    info "[$SERVICE_NAME] Checking for file snapshots..."
    local file_snap_count
    file_snap_count="$(restic snapshots --tag "${SERVICE_NAME}-files" --json 2>/dev/null \
      | python3 -c 'import json,sys; print(len(json.load(sys.stdin)))')"

    if [[ "$file_snap_count" -lt 1 ]]; then
      warn "[$SERVICE_NAME] No file snapshots found — nothing to restore."
      return 1
    fi

    restore_live_files true || return 1

    info "================================================================="
    info "Restore complete — $SERVICE_NAME (files-only)."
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

  if "$DRY_RUN"; then
    echo "DRY-RUN: restic dump $SNAPSHOT --tag $SERVICE_NAME /$STDIN_FILENAME | psql $TARGET_DB"
    if [[ -n "$BACKUP_PATHS" ]]; then
      preview_file_restore || return 1
    fi
    return 0
  fi

  if [[ -n "$BACKUP_PATHS" ]]; then
    stop_apps_before_dumps latest --tag "${SERVICE_NAME}-files" || return 1
  fi
  pg_restore_into "$SERVICE_NAME"
  [[ ${#APPS_STOPPED[@]} -eq 0 ]] || restore_begins

  if [[ -n "$BACKUP_PATHS" ]]; then
    info "[$SERVICE_NAME] Checking for file snapshots..."
    local file_snap_count
    file_snap_count="$(restic snapshots --tag "${SERVICE_NAME}-files" --json 2>/dev/null \
      | python3 -c 'import json,sys; print(len(json.load(sys.stdin)))')"

    if [[ "$file_snap_count" -gt 0 ]]; then
      restore_live_files || return 1
    else
      warn "[$SERVICE_NAME] No file snapshots found — skipping file restore."
    fi
  fi

  pg_restore_done
}

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

main() {
  # Collect service env files.
  local service_files=()

  if [[ ${#SERVICE_NAMES[@]} -gt 0 ]]; then
    for name in "${SERVICE_NAMES[@]}"; do
      local f="$SERVICES_DIR/${name}.env"
      [[ -f "$f" ]] || die "Service config not found: $f"
      service_files+=("$f")
    done
  else
    for f in "$SERVICES_DIR"/*.env; do
      [[ -f "$f" ]] && service_files+=("$f")
    done
    [[ ${#service_files[@]} -gt 0 ]] || die "No service configs found in $SERVICES_DIR/"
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
    if [[ -n "${BACKUP_DUMPS:-}" ]]; then
      # A declared copy: each dump's family, then the files (#34 review, L2).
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
  fi

  if [[ ${#service_files[@]} -eq 1 ]]; then
    # Single service: direct call so the ERR trap and rollback work at this level.
    restore_service "${service_files[0]}"
  else
    # Multiple services: run each in a subshell. The ERR trap is inherited (-E)
    # so rollback fires correctly inside each subshell. Failures are accumulated.
    local failed_services=()
    for env_file in "${service_files[@]}"; do
      # Not "if ! ( ... )": inside a condition Bash ignores errexit, in the
      # subshell too, so a failed step would not stop the service.
      local rc=0
      set +e
      ( set -e; restore_service "$env_file" )
      rc=$?
      set -e
      [[ $rc -eq 0 ]] || failed_services+=("$(basename "$env_file" .env)")
    done

    if [[ ${#failed_services[@]} -gt 0 ]]; then
      warn "================================================================="
      warn "The following services failed to restore:"
      for svc in "${failed_services[@]}"; do
        warn "  - $svc"
      done
      warn "================================================================="
      exit 1
    fi
  fi
}

main
