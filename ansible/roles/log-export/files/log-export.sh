#!/usr/bin/env bash
# =============================================================================
# log-export.sh — Ship a hash-chained log archive off-host (ISM-1988/1815).
# =============================================================================
#
# Installed by the log-export role, run by log-export.timer on its schedule
# (hourly by default).
#
#   1. journalctl --cursor-file  → everything new in the journal since the
#      last export (auditd, auth, sshd, sudo, app units — the lot).
#   2. Files under EXTRA_PATHS modified since the last run (raw audit.log
#      rotations, Caddy JSON access logs, kernel crash records archived by
#      systemd-pstore, and the sign-in gateway's record of removals, the
#      ledger/ of its restore guard, never the guard's generation).
#   2b. Each container's own log lines since the last save, one folder per
#      app (vps-container-logs; containers log with Docker's local driver,
#      so one app's flood can only fill its own files).
#   3. tar --zstd → archive; SHA-256 chained onto the previous archive's
#      hash in hash-chain.log (GENESIS for the first link).
#   4. upload (boto3) to $LOG_EXPORT_S3_URI/<host>/<year>/ — an Object-Locked,
#      write-only-credential bucket (see role defaults for the IAM shape).
#
# Failed uploads stay in $STATE_DIR/pending/ and are retried on the next run
# BEFORE the new archive, preserving chain order. Any remaining failure exits
# non-zero → OnFailure=notify@.
# =============================================================================

set -euo pipefail

ENV_FILE="${LOG_EXPORT_ENV:-/etc/vps-scaffold/log-export.env}"
# shellcheck source=/dev/null
[[ -r "$ENV_FILE" ]] && { set -a; source "$ENV_FILE"; set +a; }

S3_URI="${LOG_EXPORT_S3_URI:-}"
STATE_DIR="${STATE_DIR:-/var/lib/log-export}"
EXTRA_PATHS="${EXTRA_PATHS:-/var/log/audit:/var/lib/docker/volumes/caddy_logs/_data:/var/lib/systemd/pstore:/var/lib/docker/volumes/deploy_auth_guard/_data/ledger}"

log() { echo "[$(date -u +%H:%M:%SZ)] $*"; }

# A drill box holds production's settings, so it must not act on them
# (docs/09): with the drill-box marker present this does nothing.
DRILL_MARKER="${VPS_DRILL_MARKER:-/etc/vps-scaffold/drill-box}"
if [[ -e "$DRILL_MARKER" ]]; then
  log "this is a drill box ($DRILL_MARKER); nothing is exported, so production's bucket stays production's."
  exit 0
fi

if [[ -z "$S3_URI" ]]; then
  log "LOG_EXPORT_S3_URI not set — log export is configured but inert."
  exit 0
fi

HOST="$(hostname -s)"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
YEAR="$(date -u +%Y)"

# s3://bucket[/prefix] → bucket + optional key prefix
S3_PATH="${S3_URI#s3://}"
S3_BUCKET="${S3_PATH%%/*}"
S3_PREFIX="${S3_PATH#"$S3_BUCKET"}"
S3_PREFIX="${S3_PREFIX#/}"

# boto3 upload (awscli is no longer apt-installable on Ubuntu 24.04).
# upload_file does multipart automatically and s3:PutObject covers it.
s3_upload() {
  python3 - "$1" "$S3_BUCKET" "${S3_PREFIX:+$S3_PREFIX/}$2" <<'PY'
import sys
import boto3
from botocore.config import Config

path, bucket, key = sys.argv[1:4]
boto3.client("s3", config=Config(retries={"max_attempts": 3})).upload_file(path, bucket, key)
PY
}
PENDING="$STATE_DIR/pending"
WORK="$STATE_DIR/work"
CHAIN="$STATE_DIR/hash-chain.log"
CURSOR="$STATE_DIR/journal.cursor"
NEWER_STAMP="$STATE_DIR/last-run.stamp"
NEXT_STAMP="$NEWER_STAMP.next"

STAGE="$STATE_DIR/containers/staging"
mkdir -p "$PENDING" "$WORK"
chmod 750 "$STATE_DIR" "$PENDING" "$WORK"
# Container lines a crashed run had taken from staging go back there first,
# so they are not lost when the work directory is cleared.
if [[ -d "$WORK/containers" ]]; then
  mkdir -p "$STAGE"
  cp -a "$WORK/containers/." "$STAGE/"
fi
rm -rf "${WORK:?}"/*

# The next run's "newer than" mark is taken now, before the file trees are
# read, and moved into place once this run has archived what it found. A mark
# taken at the end would skip every file modified while the run was under
# way, such as an audit.log rotated mid-run.
touch "$NEXT_STAMP"

# --- 1. journal since last export (cursor-file is created/advanced for us) ---
journalctl --cursor-file="$CURSOR" -o export --no-pager > "$WORK/journal.export" || true

# --- 2. extra file trees, incremental on mtime ---
# A Docker volume path is resolved by name suffix when it does not exist as
# written: compose prefixes volume names with the project name, so the
# configured caddy_logs is <project>_caddy_logs on the box. Silently skipping
# a missing tree would drop the Caddy access logs from the off-host record
# without any sign, so every entry's outcome is logged and recorded in the
# archive (files/EXTRA_PATHS.txt).
resolve_extra_path() {
  local p="$1" vol sub match mp
  if [[ -e "$p" ]]; then
    printf '%s\n' "$p"
    return 0
  fi
  if [[ "$p" =~ ^/var/lib/docker/volumes/([^/]+)/_data(/.*)?$ ]] && command -v docker >/dev/null 2>&1; then
    vol="${BASH_REMATCH[1]}" sub="${BASH_REMATCH[2]}"
    match="$(docker volume ls -q 2>/dev/null | grep -E "(^|_)${vol}$" | head -n1 || true)"
    if [[ -n "$match" ]] && mp="$(docker volume inspect -f '{{ .Mountpoint }}' "$match" 2>/dev/null)" && [[ -e "$mp$sub" ]]; then
      printf '%s\n' "$mp$sub"
      return 0
    fi
  fi
  return 1
}

mkdir -p "$WORK/files"
MANIFEST="$WORK/files/EXTRA_PATHS.txt"
: > "$MANIFEST"
IFS=: read -ra extra <<< "$EXTRA_PATHS"
for p in "${extra[@]}"; do
  if ! resolved="$(resolve_extra_path "$p")"; then
    log "EXTRA_PATHS entry not found, skipped: $p"
    printf 'MISSING %s\n' "$p" >> "$MANIFEST"
    continue
  fi
  [[ "$resolved" == "$p" ]] || log "EXTRA_PATHS entry $p resolved to $resolved"
  printf 'OK %s -> %s\n' "$p" "$resolved" >> "$MANIFEST"
  # A sign-in gateway's restore guard (a Docker volume named *_guard) leaves
  # the box with its ledger/ only. Its generation file must never leave: a
  # copy put back after a rebuild would make the restored database look
  # current, and the restore would go unseen (docs/09, "The gateway after a
  # restore"). The filter holds whatever EXTRA_PATHS names, the whole
  # volume or the volumes directory included.
  # Each file is judged by its path as found and by its real path, so a guard
  # reached through a link is still a guard (review L4); the check-restore-
  # guard rule that every guard volume's name ends in _guard makes the name
  # the test.
  newer=(); [[ -f "$NEWER_STAMP" ]] && newer=(-newer "$NEWER_STAMP")
  while IFS= read -r -d '' f; do
    real="$(readlink -f -- "$f" 2>/dev/null || printf '%s' "$f")"
    for cand in "$f" "$real"; do
      case "$cand" in
        *_guard/_data/ledger/*) ;;
        *_guard/_data/*|*_guard/_data) continue 2 ;;
      esac
    done
    cp -a --parents "$f" "$WORK/files/" 2>/dev/null || true
  done < <(find "$resolved" -type f ${newer[@]+"${newer[@]}"} -print0 2>/dev/null)
done

# --- 2b. each container's own lines, one folder per app ---
# vps-container-logs saves them under the lock it shares with the deploy
# wrapper, which saves them too before it recreates a container; the staged
# folder is then moved into this archive in one rename.
SAVER="${VPS_CONTAINER_LOGS:-/usr/local/sbin/vps-container-logs}"
if [[ -x "$SAVER" ]]; then
  "$SAVER" save --state "$STATE_DIR" || log "vps-container-logs failed; staged container lines, if any, are still exported"
  (
    flock 9
    if [[ -d "$STAGE" ]]; then mv "$STAGE" "$WORK/containers"; fi
  ) 9>"$STATE_DIR/containers.lock"
fi

if [[ ! -s "$WORK/journal.export" ]] && ! find "$WORK/files" "$WORK/containers" -type f ! -name EXTRA_PATHS.txt -print -quit 2>/dev/null | grep -q .; then
  log "Nothing new to export."
  mv -f "$NEXT_STAMP" "$NEWER_STAMP"
  exit 0
fi

# --- 3. archive + hash chain ---
ARCHIVE="$PENDING/logs-$HOST-$STAMP.tar.zst"
tar --zstd -C "$WORK" -cf "$ARCHIVE" .

prev="GENESIS"
if [[ -s "$CHAIN" ]]; then
  prev="$(tail -n1 "$CHAIN" | awk '{print $NF}')"
fi
archive_sha="$(sha256sum "$ARCHIVE" | awk '{print $1}')"
link_sha="$(printf '%s %s' "$prev" "$archive_sha" | sha256sum | awk '{print $1}')"
printf '%s %s %s %s\n' "$STAMP" "$(basename "$ARCHIVE")" "$archive_sha" "$link_sha" >> "$CHAIN"
chmod 640 "$CHAIN"

# --- 4. upload pending archives oldest-first, then the chain file ---
fail=0
while IFS= read -r f; do
  base="$(basename "$f")"
  if s3_upload "$f" "$HOST/$YEAR/$base"; then
    log "Uploaded $base"
    rm -f "$f"
  else
    log "Upload FAILED for $base — kept in pending/"
    fail=1
  fi
done < <(find "$PENDING" -name 'logs-*.tar.zst' -type f | sort)

if ! s3_upload "$CHAIN" "$HOST/hash-chain.log"; then
  log "Upload FAILED for hash-chain.log"
  fail=1
fi

mv -f "$NEXT_STAMP" "$NEWER_STAMP"
rm -rf "${WORK:?}"/*

if [[ $fail -ne 0 ]]; then
  log "Log export finished with upload failures — will retry next run."
  exit 1
fi
log "Log export complete."
