#!/usr/bin/env bash
# Checks for the backup, log-export and on-box restore handling of the
# sign-in gateway's restore guard, run by CI and by hand:
#
#   bash backup/tests/test-gateway-restore.sh
#
# The gateway keeps a generation in its database (the auth_data volume) and
# another in a second volume (*_guard). The guard volume's generation file is
# never backed up, exported or restored; its ledger of removals
# (ledger/revocations.jsonl) is exported with the logs and put back after a
# host rebuild.
#
# 1. backup.sh: nothing inside <volumes dir>/*_guard lands in a snapshot,
#    whether BACKUP_PATHS names a parent of the guard volume or the guard
#    volume itself (that entry is dropped with a warning, and a service left
#    with nothing fails).
# 2. log-export.sh: the role exports the guard's ledger directory, never the
#    guard volume's root, and the script never puts a guard volume's
#    generation file in an archive, even when told to export the whole
#    volume.
# 3. restore.sh: a files restore into a gateway's data volume stops the
#    gateway, clears the stale -wal/-shm/-journal, restores, installs the
#    ledger from --gateway-ledger-dir (replacing, never merging, never
#    touching the generation), runs -after-restore and starts the gateway
#    again, in that order. None of that happens for --no-files, --target,
#    --dry-run, another service, a compose config without the guard, or the
#    restore drill. A rebuild onto an empty guard volume replays the ledger
#    before -after-restore.
#
# No docker: a stub compose records every call and prints a canned
# `config --format json`. Needs restic and python3. Part 2 needs GNU cp
# (gcp on macOS) and a tar that reads zstd; it is skipped, with a message,
# without them.
# ok and bad always succeed, so 'test && ok || bad' cannot run both.
# shellcheck disable=SC2015
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
BACKUP_SCRIPT="$here/ansible/roles/backup/files/backup.sh"
RESTORE_SCRIPT="$here/ansible/roles/backup/files/restore.sh"
DRILL_SCRIPT="$here/ansible/roles/backup/files/restore-drill.sh"
LOG_EXPORT="$here/ansible/roles/log-export/files/log-export.sh"
LOG_DEFAULTS="$here/ansible/roles/log-export/defaults/main.yml"

failures=0
ok() { echo "ok: $1"; }
bad() { echo "FAIL: $1"; failures=$((failures + 1)); }

if ! command -v restic >/dev/null 2>&1; then
  echo "FAIL: restic is not installed (brew install restic / apt install restic)"
  exit 1
fi

# restic restores to the path it backed up, so the fixture must sit at its
# real path: on macOS mktemp's /var/folders is a symlink into /private.
if [[ "$(uname -s)" == Darwin ]]; then
  W="$(mktemp -d /private/tmp/gw-restore-XXXXXX)"
else
  W="$(mktemp -d)"
fi
trap 'rm -rf "$W"' EXIT

PW=gw-test-password
stubs="$W/bin"
mkdir -p "$stubs" "$W/config/services" "$W/cache" "$W/sqlite-stage" "$W/stamps" "$W/deploy"
cp "$here/backup/tests/integration/fixtures/config.env" "$W/config/config.env"

# vps-notify stand-in (the dump-size warning); never reached for files.
# It records each alert, one line: title TAB priority TAB message.
cat > "$stubs/vps-notify" <<'EOF'
#!/usr/bin/env bash
printf '%s\t%s\t%s\n' "$1" "${3:-}" "$2" >> "${STUB_NOTIFY_LOG:-/dev/null}"
exit 0
EOF
# docker: no container runs, unless STUB_PEER=1. Then the gateway's container
# runs until compose stops it, and a second one that reads its data volume
# until docker stops that. Every call is recorded beside compose's.
cat > "$stubs/docker" <<'EOF'
#!/usr/bin/env bash
calls="$(cut -f2 "${STUB_LOG:?}" 2>/dev/null)"
case "$1" in
  ps)
    [[ "${STUB_PEER:-0}" == 1 ]] || exit 0
    grep -qx 'stop auth' <<< "$calls" || echo gateway
    grep -qx 'docker stop peer' <<< "$calls" || echo peer ;;
  events) ;;
  inspect)
    [[ "$*" != *"range .Mounts"* ]] || exit 0
    for c in gateway peer; do
      [[ " $* " == *" $c "* ]] || continue
      svc=auth; [[ $c == gateway ]] || svc=peer
      if [[ "$*" == *".Config.Env"* ]]; then printf '[[{"Type":"volume","Name":"deploy_auth_data","Source":"","Destination":"/data","RW":true}],[],null,null]\n'; continue; fi
      printf '["%s","/%s",false,{"com.docker.compose.project":"deploy","com.docker.compose.service":"%s"},[{"Type":"volume","Name":"deploy_auth_data","Source":""}],"2026-01-01T00:00:00Z"]\n' "$c" "$c" "$svc"
    done ;;
  volume) ;;
  stop|start) printf '%s\tdocker %s\t\n' "$PWD" "$*" >> "$STUB_LOG" ;;
  *) exit 1 ;;
esac
EOF
# The ledger copy runs in a throwaway container as uid 65532 with only the
# guard volume mounted (RESTORE_DOCKER). This stand-in records the call and
# plays the container on the host: the volume named by -v VOL:/guard is the
# fixture's directory, and the script after -c runs with /guard pointing at
# it. GUARD_DOCKER_DRY=1 records only, to prove the root side writes nothing.
cat > "$stubs/guard-docker" <<'EOF'
#!/usr/bin/env bash
if [[ "$1" == inspect ]]; then
  # The gateway container: STUB_STATE (default running), STUB_HEALTH (default healthy).
  case "$3" in
    *State.Status*) echo "${STUB_STATE:-running}" ;;
    *) echo "${STUB_HEALTH:-healthy}" ;;
  esac
  exit 0
fi
printf '%s\n' "$*" >> "${STUB_GUARD_DOCKER_LOG:?}"
[[ "${GUARD_DOCKER_DRY:-0}" == 1 ]] && { cat > /dev/null; exit 0; }
vol="" script=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    -v) vol="${2%%:*}"; shift 2 ;;
    -c) script="$2"; shift 2 ;;
    *) shift ;;
  esac
done
dir="${BACKUP_DOCKER_VOLUMES_DIR:?}/$vol/_data"
exec sh -c "${script//\/guard/$dir}"
EOF
# flock is util-linux; macOS lacks it. This stand-in never contends.
if ! command -v flock >/dev/null 2>&1; then
  cat > "$stubs/flock" <<'EOF'
#!/usr/bin/env bash
while [[ $# -gt 0 ]]; do
  case "$1" in
    -w|-E|--timeout|--wait|--conflict-exit-code) shift 2 ;;
    -c) shift; exec bash -c "$1" ;;
    -*) shift ;;
    *) break ;;
  esac
done
target="${1:-}"; shift || true
[[ $# -eq 0 ]] && exit 0
[[ "$1" == -c ]] && { shift; exec bash -c "$1"; }
[[ "$target" =~ ^[0-9]+$ ]] || : >> "$target" 2>/dev/null || true
exec "$@"
EOF
fi

# The stub compose: records "<cwd><TAB><argv><TAB><state>" for every call,
# where state is what the restore had done by then, and prints the canned
# config for `config --format json`.
cat > "$stubs/compose" <<'EOF'
#!/usr/bin/env bash
data="${STUB_DATA:?}"; guard="${STUB_GUARD:?}"
db="$(cat "$data/auth.db" 2>/dev/null || echo none)"
wal=no; [[ -e "$data/auth.db-wal" ]] && wal=yes
ledger=none; [[ -f "$guard/ledger/revocations.jsonl" ]] && ledger="$(cksum < "$guard/ledger/revocations.jsonl" | awk '{print $1}')"
gen=none; [[ -e "$guard/generation" ]] && gen="$(tr -d '\n' < "$guard/generation")"
printf '%s\t%s\tdb=%s wal=%s ledger=%s gen=%s\n' "$PWD" "$*" "$db" "$wal" "$ledger" "$gen" >> "${STUB_LOG:?}"
case " $* " in
  *" config "*) cat "${STUB_CONFIG_JSON:?}" ;;
  *" -check-revocations"*) [[ "${STUB_CHECK_FAIL:-0}" == 1 ]] && { echo "2 recorded removals do not hold"; exit 1; }
    [[ "${STUB_CHECK_GAP:-0}" == 1 ]] && { echo "The record of removals has 1 lines that cannot be read."; exit 3; }
    echo "Every recorded removal holds." ;;
  " ps "*) echo stub-container ;;
esac
exit 0
EOF
chmod +x "$stubs"/*

# =============================================================================
# Shared fixture
# =============================================================================
VOL="$W/var/lib/docker/volumes"
DATA="$VOL/deploy_auth_data/_data"
GUARD="$VOL/deploy_auth_guard/_data"

export BACKUP_CONFIG_DIR="$W/config"
export RESTIC_CACHE_DIR="$W/cache"
export XDG_CACHE_HOME="$W/cache"
export SQLITE_STAGING_DIR="$W/sqlite-stage"
export BACKUP_STAMP_DIR="$W/stamps"
export BACKUP_NOTIFY="$stubs/vps-notify"
export BACKUP_DOCKER_VOLUMES_DIR="$VOL"
export STUB_GUARD_DOCKER_LOG="$W/guard-docker.log"
export STUB_NOTIFY_LOG="$W/notify.log"
export RESTORE_DOCKER="$stubs/guard-docker" RESTORE_UTILITY_IMAGE=stub/caddy:test
export RESTORE_STAGING_DIR="$W/staging" RESTORE_UNFINISHED_DIR="$W/unfinished" RESTORE_FOLDER_NOTES="$W/folder-notes"
# backup.sh and restore.sh each hold the backup lock for their whole run.
export BACKUP_LOCK="$W/backup.lock" RESTORE_DEPLOY_LOCK="$W/vps-deploy.lock"
export PATH="$stubs:$PATH"

# service_env <name> <BACKUP_PATHS> [repo]: a files-only service config.
service_env() {
  cat > "$W/config/services/$1.env" <<EOF
SERVICE_NAME=$1
RESTIC_REPOSITORY=${3:-$W/repos/$1}
RESTIC_PASSWORD=$PW
BACKUP_PATHS=$2
SQLITE_SNAPSHOT=false
EOF
}
snap_ls() {  # snap_ls <service>: every path in the latest snapshot
  RESTIC_PASSWORD="$PW" restic -r "$W/repos/$1" ls latest 2>/dev/null || true
}
run_backup() {  # run_backup <service>: sets brc, bout
  brc=0
  bout="$("$BACKUP_SCRIPT" --service "$1" 2>&1)" || brc=$?
}
guard_in() { grep -E '_guard(/|$)|/generation$' <<<"$1" || true; }

# The line that the server's own ledger holds: the lineage of the gateway whose
# database the backup holds, from before the backup.
OLD='{"old":1,"l":"a","t":1700000000}'
# lineage_db FILE LINEAGE: a gateway database that holds LINEAGE.
lineage_db() {
  rm -f "$1" "$1-wal" "$1-shm"
  python3 -c '
import sqlite3, sys
c = sqlite3.connect(sys.argv[1])
c.execute("CREATE TABLE restore_guard (id INTEGER PRIMARY KEY, lineage TEXT)")
c.execute("INSERT INTO restore_guard VALUES (1, ?)", (sys.argv[2],))
c.commit()
' "$1" "$2"
}

# guard_fixture: the gateway's two volumes, a third-party volume whose name
# merely ends in "guard", and a second gateway's guard.
guard_fixture() {
  rm -rf "${W:?}/var"
  mkdir -p "$DATA" "$GUARD/ledger" "$VOL/deploy_lifeguard/_data" \
    "$VOL/x_auth_quizbot_guard/_data/ledger" "$VOL/deploy_notes/_data" "$VOL/deploy_auth_data2/_data"
  printf 'db-v1' > "$DATA/auth.db"
  # auth.db stands for the database by its text; its lineage is in this one.
  lineage_db "$DATA/lineage.db" a
  printf 'gen-live\n' > "$GUARD/generation"
  printf '%s\n' "$OLD" > "$GUARD/ledger/revocations.jsonl"
  : > "$GUARD/ledger/.lock"
  printf 'gen-quizbot\n' > "$VOL/x_auth_quizbot_guard/_data/generation"
  printf '{"mb":1}\n' > "$VOL/x_auth_quizbot_guard/_data/ledger/revocations.jsonl"
  printf 'keep' > "$VOL/deploy_lifeguard/_data/keep.txt"
  printf 'notes-v1' > "$VOL/deploy_notes/_data/notes.txt"
  printf 'sib-v1' > "$VOL/deploy_auth_data2/_data/auth.db"
}

# =============================================================================
# 1. backup.sh never backs up a guard volume
# =============================================================================
echo "--- backup.sh"
guard_fixture

# backup_parent <service> <paths> <description>
backup_parent() {
  service_env "$1" "$2"
  run_backup "$1"
  local ls leaked
  ls="$(snap_ls "$1")"
  leaked="$(guard_in "$ls")"
  [[ $brc -eq 0 ]] && grep -q '/deploy_auth_data/_data/auth.db$' <<<"$ls" && [[ -z "$leaked" ]] \
    && ok "the guard volume is never in a backup of $3" || bad "the guard volume is never in a backup of $3 (exit $brc, leaked: $(tr '\n' ' ' <<<"$leaked")) $(tail -n3 <<<"$bout")"
  grep -q '/deploy_lifeguard/_data/keep.txt$' <<<"$ls" \
    && ok "a volume whose name merely ends in 'guard' is still backed up ($3)" || bad "a volume named deploy_lifeguard is still backed up ($3)"
}
backup_parent whole "$VOL" "the whole volumes dir"
backup_parent slash "$VOL/" "the volumes dir with a trailing slash"
backup_parent above "$W/var" "a parent above the volumes dir"
backup_parent dotted "$W/var/lib/docker/./volumes" "a volumes dir written with /./"

# backup_direct <service> <guard entry> <description>: the guard entry is
# dropped with a warning, and the data entry still backed up.
backup_direct() {
  service_env "$1" "$DATA:$2"
  run_backup "$1"
  local ls leaked
  ls="$(snap_ls "$1")"
  leaked="$(guard_in "$ls")"
  [[ $brc -eq 0 ]] && grep -q '/deploy_auth_data/_data/auth.db$' <<<"$ls" && [[ -z "$leaked" ]] \
    && ok "a BACKUP_PATHS entry naming $3 is dropped and the rest backed up" || bad "a BACKUP_PATHS entry naming $3 is dropped (exit $brc, leaked: $(tr '\n' ' ' <<<"$leaked")) $(tail -n3 <<<"$bout")"
  grep -i 'warn' <<<"$bout" | grep -q '_guard' \
    && ok "dropping $3 is logged as a warning naming the guard" || bad "dropping $3 is logged as a warning: $(tail -n5 <<<"$bout")"
}
backup_direct d-root "$GUARD" "the guard volume"
backup_direct d-slash "$GUARD/" "the guard volume with a trailing slash"
backup_direct d-vol "$VOL/deploy_auth_guard" "the guard volume's own directory"
backup_direct d-ledger "$GUARD/ledger" "the ledger inside the guard"
backup_direct d-gen "$GUARD/generation" "the generation file itself"
backup_direct d-dot "$VOL/./deploy_auth_guard/_data" "the guard volume written with /./"
backup_direct d-mb "$VOL/x_auth_quizbot_guard/_data" "a second gateway's guard volume"

# A symlink to the guard: restic keeps the link, never what it points at.
ln -s "$GUARD" "$W/guard-link"
service_env link "$DATA:$W/guard-link"
run_backup link
leaked="$(grep -E '/generation$|/revocations.jsonl$' <<<"$(snap_ls link)" || true)"
[[ -z "$leaked" ]] && ok "a symlink to the guard volume puts none of its files in a backup" || bad "a symlink to the guard volume leaked: $leaked"

for only in "$GUARD" "$GUARD/ledger"; do
  service_env only "$only" "$W/repos/only-$(basename "$only")"
  run_backup only
  leaked="$(guard_in "$(RESTIC_PASSWORD="$PW" restic -r "$W/repos/only-$(basename "$only")" ls latest 2>/dev/null || true)")"
  [[ $brc -ne 0 && -z "$leaked" ]] \
    && ok "a service whose only path is inside the guard ($(basename "$only")) fails and backs nothing up" || bad "a service whose only path is inside the guard fails (exit $brc, leaked: $leaked)"
done
rm -f "$W"/config/services/*.env

# =============================================================================
# 2. log-export: the ledger is exported, the generation never
# =============================================================================
echo "--- log-export.sh"
ledger_default="/var/lib/docker/volumes/deploy_auth_guard/_data/ledger"
python3 - "$LOG_DEFAULTS" "$ledger_default" <<'PY' && ok "the role exports exactly the guard's ledger directory and never the guard volume's root" || bad "log_export_extra_paths names the ledger and no guard volume root"
import re, sys
# Read the one block list without PyYAML, which CI's Python lacks: the items
# under "log_export_extra_paths:" up to the next top-level key.
paths, inside = [], False
for line in open(sys.argv[1]):
    if re.match(r"^log_export_extra_paths:\s*$", line):
        inside = True
        continue
    if inside:
        if re.match(r"^\S", line):
            break
        m = re.match(r"^\s+-\s+['\"]?([^'\"#\s]+)", line)
        if m:
            paths.append(m.group(1).rstrip("/"))
ledger = sys.argv[2]
guard_root = "/var/lib/docker/volumes/deploy_auth_guard/_data"
bad = [p for p in paths if p in (guard_root, "/var/lib/docker/volumes/deploy_auth_guard", "/var/lib/docker/volumes", "/var/lib/docker", "/var/lib", "/var", "")]
if paths.count(ledger) != 1 or bad:
    print("extra paths:", paths, file=sys.stderr)
    sys.exit(1)
PY

lx_stubs="$W/lx-bin"
mkdir -p "$lx_stubs"
printf '#!/usr/bin/env bash\nexit 1\n' > "$lx_stubs/python3"
printf '#!/usr/bin/env bash\nexit 0\n' > "$lx_stubs/journalctl"
gnu_cp=""
if cp --version 2>/dev/null | grep -q GNU; then gnu_cp="cp"
elif command -v gcp >/dev/null 2>&1; then gnu_cp="$(command -v gcp)"; printf '#!/usr/bin/env bash\nexec %q "$@"\n' "$gnu_cp" > "$lx_stubs/cp"
fi
if ! command -v sha256sum >/dev/null 2>&1; then
  printf '#!/usr/bin/env bash\nexec shasum -a 256 "$@"\n' > "$lx_stubs/sha256sum"
fi
chmod +x "$lx_stubs"/*

list_archive() {
  tar --zstd -tf "$1" 2>/dev/null || { command -v zstd >/dev/null 2>&1 && zstd -dc "$1" 2>/dev/null | tar -tf -; }
}
zstd_ok=0
mkdir -p "$W/probe/in" && : > "$W/probe/in/f"
if tar --zstd -C "$W/probe/in" -cf "$W/probe/p.tar.zst" . 2>/dev/null && list_archive "$W/probe/p.tar.zst" | grep -q '/f$'; then zstd_ok=1; fi

if [[ -z "$gnu_cp" ]]; then
  echo "skip: log-export checks need GNU cp (--parents); install coreutils"
elif ((zstd_ok == 0)); then
  echo "skip: log-export checks need a tar that writes and reads zstd"
else
  LXVOL="$W/lx/var/lib/docker/volumes"
  LXG="$LXVOL/x_auth_guard/_data"
  mkdir -p "$LXG/ledger" "$LXVOL/caddy_logs/_data"
  printf 'gen-secret\n' > "$LXG/generation"
  printf '{"removed":"a@example.org"}\n' > "$LXG/ledger/revocations.jsonl"
  : > "$LXG/ledger/.lock"
  printf '{"msg":"x"}\n' > "$LXVOL/caddy_logs/_data/access.log"
  : > "$W/lx-empty.env"

  # lx_case <name> <EXTRA_PATHS> <description> <want ledger: yes|any>
  lx_case() {
    local st="$W/lx-state/$1" rc=0 archive list
    mkdir -p "$st"
    PATH="$lx_stubs:$PATH" LOG_EXPORT_ENV="$W/lx-empty.env" STATE_DIR="$st" EXTRA_PATHS="$2" \
      VPS_DRILL_MARKER="$W/no-drill-marker" VPS_CONTAINER_LOGS="$W/no-saver" LOG_EXPORT_S3_URI=s3://test-bucket \
      bash "$LOG_EXPORT" > "$st.log" 2>&1 || rc=$?
    archive="$(find "$st/pending" -name 'logs-*.tar.zst' -type f 2>/dev/null | head -n1)"
    if [[ -z "$archive" ]]; then
      bad "$3: no archive was left in pending/ (exit $rc): $(tail -n3 "$st.log")"
      return
    fi
    list="$(list_archive "$archive")"
    if grep -Eq '_guard/_data/generation$|(^|/)generation$' <<<"$list"; then
      bad "generation is never exported: $3 put it in the archive"
    else
      ok "generation is never exported ($3)"
    fi
    if [[ "$4" == yes ]]; then
      grep -q '_guard/_data/ledger/revocations.jsonl$' <<<"$list" \
        && ok "the ledger is exported ($3)" || bad "the ledger is exported ($3): $(tr '\n' ' ' <<<"$list")"
    fi
  }
  lx_case ledger "$LXG/ledger" "EXTRA_PATHS names the ledger dir" yes
  lx_case root "$LXG" "EXTRA_PATHS names the whole guard volume" yes
  lx_case root-slash "$LXG/" "EXTRA_PATHS names the guard volume with a trailing slash" yes
  lx_case vols "$LXVOL" "EXTRA_PATHS names the whole volumes dir" any
  # Review L4: a guard reached through a link that does not end in _guard.
  ln -s "$LXG" "$W/lx/alias"
  lx_case link-slash "$W/lx/alias/" "EXTRA_PATHS names a link to the guard volume, with a trailing slash" any
  # A link planted inside an exported tree is never followed out of it.
  ln -s "$LXG/generation" "$LXVOL/caddy_logs/_data/planted"
  lx_case planted "$LXVOL/caddy_logs/_data" "a link planted in an exported tree" any
fi

# =============================================================================
# 3. restore.sh and the gateway
# =============================================================================
echo "--- restore.sh"
# The deploy's launcher, which records the folder and the project's name.
cat > "$stubs/launcher" <<'EOF'
#!/usr/bin/env bash
printf '%s %s %s\n' "$1" "$PWD" "$COMPOSE_PROJECT_NAME" >> "${STUB_LAUNCHER_LOG:?}"
shift
exec "$@"
EOF
chmod +x "$stubs/launcher"
export RESTORE_COMPOSE="$stubs/compose" RESTORE_LAUNCHER="$stubs/launcher" STUB_LAUNCHER_LOG="$W/launcher.log"
export RESTORE_DEPLOY_DIR="$W/deploy"
export RESTORE_DEPLOY_LOCK="$W/vps-deploy.lock"
# vps-release verify, which the restore runs once it holds the deploy lock:
# it passes unless STUB_VERIFY_FAIL is set, and records the directory.
cat > "$stubs/vps-release-verify" <<'EOF'
#!/bin/sh
echo "$1" >> "$STUB_VERIFY_LOG"
[ -z "$STUB_VERIFY_FAIL" ]
EOF
chmod +x "$stubs/vps-release-verify"
export RESTORE_VERIFY="$stubs/vps-release-verify" STUB_VERIFY_LOG="$W/verify.log" STUB_VERIFY_FAIL=""
RESTORE_GUARD_OWNER="$(id -u):$(id -g)"
export RESTORE_GUARD_OWNER
export STUB_LOG="$W/compose.log"
export STUB_DATA="$DATA" STUB_GUARD="$GUARD"
export STUB_CONFIG_JSON="$W/compose-config.json"

config_with_guard() {
  cat > "$STUB_CONFIG_JSON" <<'EOF'
{
  "name": "deploy",
  "services": {
    "auth": {
      "image": "ghcr.io/backbar-dev/interlock:v1",
      "environment": {"RESTORE_GUARD_DIR": "/guard", "AUTH_DB": "/data/auth.db"},
      "read_only": true,
      "volumes": [
        {"type": "volume", "source": "auth_data", "target": "/data"},
        {"type": "volume", "source": "auth_guard", "target": "/guard"}
      ]
    },
    "notes": {
      "image": "example/notes",
      "environment": {"NOTES_DIR": "/data"},
      "volumes": [{"type": "volume", "source": "notes", "target": "/data"}]
    }
  },
  "volumes": {
    "auth_data": {"name": "deploy_auth_data"},
    "auth_guard": {"name": "deploy_auth_guard"},
    "notes": {"name": "deploy_notes"}
  }
}
EOF
}
config_without_guard() {
  python3 - "$STUB_CONFIG_JSON" <<'PY'
import json, sys
c = json.load(open(sys.argv[1]))
del c["services"]["auth"]["environment"]["RESTORE_GUARD_DIR"]
c["services"]["auth"]["volumes"] = c["services"]["auth"]["volumes"][:1]
del c["volumes"]["auth_guard"]
json.dump(c, open(sys.argv[1], "w"))
PY
}

# A demonstration gateway beside it, whose data no backup holds (docs/07-auth.md).
config_with_demonstration() {
  python3 - "$STUB_CONFIG_JSON" <<'PY'
import json, sys
c = json.load(open(sys.argv[1]))
demo = json.loads(json.dumps(c["services"]["auth"]).replace('"auth_', '"auth_demo_'))
c["services"]["auth-demo"] = {**demo, "labels": {"vps-scaffold.side": "demonstration"}}
c["volumes"].update({f"auth_demo_{v}": {"name": f"deploy_auth_demo_{v}"} for v in ("data", "guard")})
json.dump(c, open(sys.argv[1], "w"))
PY
}

# restore_fixture: back up db-v1, then move the live state on: db-v2, a stale
# WAL/SHM/journal, the live generation and an older ledger.
restore_fixture() {
  guard_fixture
  rm -rf "$W/repos/auth" "$W/repos/notes" "$W/repos/auth2" "$W/sqlite-stage"/*
  rm -f "$W"/config/services/*.env "$STUB_LOG"
  config_with_guard
  service_env auth "$DATA"
  service_env notes "$VOL/deploy_notes/_data"
  service_env auth2 "$VOL/deploy_auth_data2/_data"
  # The snapshots are taken once and copied for each case: every case backs
  # up the same files at the same paths.
  local s
  for s in auth notes auth2; do
    if [[ ! -d "$W/repos-golden/$s" ]]; then
      run_backup "$s"
      [[ $brc -eq 0 ]] || { echo "setup: backup of $s failed: $bout" >&2; return 1; }
      mkdir -p "$W/repos-golden"
      cp -R "$W/repos/$s" "$W/repos-golden/$s"
    else
      cp -R "$W/repos-golden/$s" "$W/repos/$s"
    fi
  done
  printf 'db-v2' > "$DATA/auth.db"
  printf 'stale-wal' > "$DATA/auth.db-wal"
  printf 'stale-shm' > "$DATA/auth.db-shm"
  printf 'stale-journal' > "$DATA/auth.db-journal"
  printf 'notes-v2' > "$VOL/deploy_notes/_data/notes.txt"
  printf 'sib-v2' > "$VOL/deploy_auth_data2/_data/auth.db"
  printf 'sib-wal' > "$VOL/deploy_auth_data2/_data/auth.db-wal"
  rm -rf "$W/ledgers"
  mkdir -p "$W/ledgers/deploy_auth_guard"
  printf '{"new":1,"l":"a","t":1700000000}\n{"new":2}' > "$W/ledgers/deploy_auth_guard/revocations.jsonl"
  : > "$STUB_LOG"
}
do_restore() {  # do_restore <args...>: sets rrc, rout
  rrc=0
  rout="$(cd "$W" && RESTORE_NO_CONFIRM=true "$RESTORE_SCRIPT" "$@" 2>&1)" || rrc=$?
}
calls() { cut -f2 "$STUB_LOG" 2>/dev/null || true; }
first_line() {  # first_line <ERE>: line number of the first call matching
  calls | awk -v re="$1" '$0 ~ re { print NR; exit }'
}
call_state() {  # call_state <ERE>: the recorded state of the first matching call
  awk -F'\t' -v re="$1" '$2 ~ re { print $3; exit }' "$STUB_LOG" 2>/dev/null || true
}
STOP_RE='^stop( .*)? auth$'
AFTER_RE='^run( .*)? --rm( .*)? auth -after-restore$'
UP_RE='^up( .*)? -d( .*)? auth$'
no_gateway_calls() {  # no_gateway_calls <description>
  local hits
  hits="$(calls | grep -E '^(stop|up|start|restart|run) |-after-restore' || true)"
  [[ -z "$hits" ]] && ok "$1" || bad "$1: $(tr '\n' ';' <<<"$hits")"
}
mode_of() { stat -c %a "$1" 2>/dev/null || stat -f %Lp "$1"; }

# --- the gateway restore, in order -------------------------------------------
restore_fixture
do_restore --service auth --gateway-ledger-dir "$W/ledgers"
[[ $rrc -eq 0 ]] && ok "a gateway restore with a ledger succeeds" || bad "a gateway restore with a ledger succeeds (exit $rrc): $(tail -n5 <<<"$rout")"
s="$(first_line "$STOP_RE")"; a="$(first_line "$AFTER_RE")"; u="$(first_line "$UP_RE")"
[[ -n "$s" && -n "$a" && -n "$u" && "$s" -lt "$a" && "$a" -lt "$u" ]] \
  && ok "the gateway is stopped, then -after-restore runs, then the gateway is started" || bad "stop < -after-restore < up (stop=$s after=$a up=$u): $(calls | tr '\n' ';')"
[[ "$(call_state "$STOP_RE" | sed 's/.*db=\([^ ]*\) wal=\([^ ]*\).*/\1 \2/')" == "db-v2 yes" ]] \
  && ok "the gateway is stopped before its files are touched" || bad "the gateway is stopped before its files are touched: $(call_state "$STOP_RE")"
st="$(call_state "$AFTER_RE")"
[[ "$st" == "db=db-v1 wal=no "* ]] \
  && ok "-after-restore runs on the restored database with no stale WAL" || bad "-after-restore runs on the restored database: $st"
[[ "$(cat "$DATA/auth.db")" == db-v1 ]] && ok "the database is restored" || bad "the database is restored: $(cat "$DATA/auth.db")"
left=""; for x in wal shm journal; do [[ -e "$DATA/auth.db-$x" ]] && left+=" auth.db-$x"; done
[[ -z "$left" ]] && ok "a stale -wal/-shm/-journal beside the restored database is gone" || bad "stale files left beside the restored database:$left"
[[ "$(cat "$GUARD/generation")" == gen-live ]] && ok "the generation file is never touched by a restore" || bad "the generation file changed: $(cat "$GUARD/generation")"
cmp -s "$W/ledgers/deploy_auth_guard/revocations.jsonl" "$GUARD/ledger/revocations.jsonl" \
  && ok "the ledger is replaced byte for byte, never merged" || bad "the ledger is replaced, not appended: $(cat "$GUARD/ledger/revocations.jsonl" 2>/dev/null)"
[[ "$(mode_of "$GUARD/ledger")" == 700 && "$(mode_of "$GUARD/ledger/revocations.jsonl")" == 600 ]] \
  && ok "the ledger dir is mode 700 and the file 600" || bad "ledger modes (dir $(mode_of "$GUARD/ledger"), file $(mode_of "$GUARD/ledger/revocations.jsonl"))"
want_ck="$(cksum < "$W/ledgers/deploy_auth_guard/revocations.jsonl" | awk '{print $1}')"
[[ "$st" == *"ledger=$want_ck "* ]] && ok "the ledger is in place before -after-restore runs" || bad "the ledger is in place before -after-restore: $st"
cwds="$(cut -f1 "$STUB_LOG" | sort -u)"
[[ "$cwds" == "$W/deploy" ]] && ok "compose runs from the deploy directory" || bad "compose runs from the deploy directory: $cwds"
[[ "$(calls | grep -cE "$AFTER_RE")" == 1 ]] && ok "-after-restore runs once" || bad "-after-restore runs once: $(calls | tr '\n' ';')"

# --- another container that uses the gateway's data ---------------------------
restore_fixture
STUB_PEER=1 do_restore --service auth --gateway-ledger-dir "$W/ledgers"
order="$(calls | grep -E "^docker |$STOP_RE|$AFTER_RE|$UP_RE" | tr '\n' ';')"
[[ $rrc -eq 0 && "$order" == "docker stop peer;stop auth;run --rm --no-deps -T auth -after-restore;docker start peer;up -d auth;" ]] \
  && ok "another container that uses the gateway's data is stopped first, and starts after -after-restore" || bad "another container that uses the gateway's data (exit $rrc): $order"

# --- the release is compared with its manifest first (review of #32, H2) -----
grep -qx "$W/deploy" "$W/verify.log" 2>/dev/null \
  && ok "the restore compares the deployed release with its manifest" || bad "the restore did not verify the release: $(cat "$W/verify.log" 2>/dev/null)"
restore_fixture
STUB_VERIFY_FAIL=1 do_restore --service auth --gateway-ledger-dir "$W/ledgers"
[[ $rrc -ne 0 && -z "$(first_line "$STOP_RE")" && "$(cat "$DATA/auth.db")" == db-v2 ]] \
  && ok "a release that differs from its manifest stops the restore before the gateway is stopped" \
  || bad "a release that differs from its manifest (exit $rrc): $(calls | tr '\n' ';')"
[[ "$rout" == *"run sudo vps-deploy"* && "$rout" != *--give-up* ]] \
  && ok "it says what brings a matching release" || bad "the advice after a release that differs: $rout"
# A deploy is refused while a restore is unfinished.
mkdir -p "$W/unfinished"
printf 'snapshot\tx\nstate\tchanging\n' > "$W/unfinished/notes"
STUB_VERIFY_FAIL=1 do_restore --service auth --gateway-ledger-dir "$W/ledgers"
[[ $rrc -ne 0 && "$rout" == *"run sudo vps-deploy"*"Before a deploy, the restore of 'notes' has to be given up."*"--service notes --give-up"* ]] \
  && ok "with an unfinished restore, it says that this has to be given up before a deploy" || bad "the advice while a restore is unfinished (exit $rrc): $rout"
rm "$W/unfinished/notes"
# While a gateway's record of removals has still to be put back, a deploy would
# start the gateway without it.
printf 'snapshot\tx\nstate\tchanging\ngateway\tauth\tledger\n' > "$W/unfinished/notes"
STUB_VERIFY_FAIL=1 do_restore --service auth --gateway-ledger-dir "$W/ledgers"
[[ $rrc -ne 0 && "$rout" == *"Undo the changes that are listed above"*"Do not give the restore up."* && "$rout" != *"run sudo vps-deploy"* && "$rout" != *"has to be given up"* ]] \
  && ok "before the record of removals is put back, it advises neither a deploy nor --give-up" || bad "the advice before the record is put back (exit $rrc): $rout"
rm "$W/unfinished/notes"

# --- without --gateway-ledger-dir: -after-restore still runs, ledger kept -----
restore_fixture
do_restore --service auth
[[ $rrc -eq 0 && -n "$(first_line "$AFTER_RE")" && -n "$(first_line "$UP_RE")" ]] \
  && ok "a gateway restore without a ledger dir still runs -after-restore and starts the gateway" || bad "a gateway restore without a ledger dir (exit $rrc): $(calls | tr '\n' ';') $(tail -n3 <<<"$rout")"
[[ "$(cat "$GUARD/ledger/revocations.jsonl")" == "$OLD" ]] \
  && ok "without a ledger dir the ledger on the box is left alone" || bad "without a ledger dir the ledger is left alone: $(cat "$GUARD/ledger/revocations.jsonl")"

# --- a ledger dir with nothing for this guard -----------------------------------
restore_fixture
rm -rf "$W/ledgers/deploy_auth_guard"; mkdir -p "$W/ledgers/deploy_other_guard"
printf '{"other":1}\n' > "$W/ledgers/deploy_other_guard/revocations.jsonl"
do_restore --service auth --gateway-ledger-dir "$W/ledgers"
# Review M3: a ledger dir with no copy for this guard is refused before
# anything is stopped, unless --no-gateway-ledger says so on purpose.
[[ $rrc -ne 0 && "$(cat "$GUARD/ledger/revocations.jsonl")" == "$OLD" && -z "$(first_line "$STOP_RE")" ]] \
  && ok "a ledger dir with no copy for this guard is refused before anything is stopped" || bad "a ledger dir with no copy for this guard (exit $rrc): $(calls | tr '\n' ';')"
[[ "$(cat "$DATA/auth.db")" == db-v2 && -e "$DATA/auth.db-wal" && "$(cat "$GUARD/generation")" == gen-live ]] \
  && ok "the refused restore leaves the gateway's files and guard alone" || bad "the refused restore changed the gateway's files"
restore_fixture
rm -rf "$W/ledgers/deploy_auth_guard"; mkdir -p "$W/ledgers/deploy_other_guard"
printf '{"other":1}\n' > "$W/ledgers/deploy_other_guard/revocations.jsonl"
do_restore --service auth --gateway-ledger-dir "$W/ledgers" --no-gateway-ledger
[[ $rrc -eq 0 && "$(cat "$GUARD/ledger/revocations.jsonl")" == "$OLD" && -n "$(first_line "$AFTER_RE")" ]] \
  && ok "with --no-gateway-ledger, another guard's ledger is never installed into this one" || bad "--no-gateway-ledger with another guard's copy (exit $rrc): $(cat "$GUARD/ledger/revocations.jsonl")"

# --- an existing ledger that is a symlink is replaced, not written through ------
restore_fixture
printf 'victim' > "$W/victim"
rm -f "$GUARD/ledger/revocations.jsonl"; ln -s "$W/victim" "$GUARD/ledger/revocations.jsonl"
do_restore --service auth --gateway-ledger-dir "$W/ledgers"
[[ "$(cat "$W/victim")" == victim && ! -L "$GUARD/ledger/revocations.jsonl" ]] \
  && ok "installing the ledger never writes through a symlink" || bad "installing the ledger wrote through a symlink (victim: $(cat "$W/victim"))"

# --- disaster mode: every service, as the orchestrator runs it -------------------
restore_fixture
do_restore --gateway-ledger-dir "$W/ledgers"
[[ $rrc -eq 0 && "$(calls | grep -cE "$AFTER_RE")" == 1 && "$(calls | grep -cE '^stop ')" == 1 ]] \
  && ok "restoring every service runs -after-restore once, for the gateway alone" || bad "restoring every service (exit $rrc): $(calls | tr '\n' ';') $(tail -n3 <<<"$rout")"
cmp -s "$W/ledgers/deploy_auth_guard/revocations.jsonl" "$GUARD/ledger/revocations.jsonl" \
  && ok "restoring every service installs the ledger" || bad "restoring every service installs the ledger"

# --- the cases that must never touch the gateway --------------------------------
untouched() {  # untouched <description>: live state as restore_fixture left it
  local why=""
  [[ "$(cat "$DATA/auth.db")" == db-v2 ]] || why+=" auth.db=$(cat "$DATA/auth.db");"
  [[ -e "$DATA/auth.db-wal" ]] || why+=" the WAL was removed;"
  [[ "$(cat "$GUARD/generation")" == gen-live ]] || why+=" generation changed;"
  [[ "$(cat "$GUARD/ledger/revocations.jsonl" 2>/dev/null)" == "$OLD" ]] || why+=" ledger changed;"
  [[ -z "$why" ]] && ok "$1" || bad "$1:$why"
}

restore_fixture
do_restore --service auth --no-files --gateway-ledger-dir "$W/ledgers"
no_gateway_calls "--no-files never runs -after-restore, stop or up"
untouched "--no-files leaves the gateway's files and guard alone"

restore_fixture
do_restore --service auth --target scratch_db --gateway-ledger-dir "$W/ledgers"
no_gateway_calls "--target never runs -after-restore, stop or up"
untouched "--target leaves the gateway's files and guard alone"

restore_fixture
do_restore --service auth --dry-run --gateway-ledger-dir "$W/ledgers"
no_gateway_calls "--dry-run never runs -after-restore, stop or up"
untouched "--dry-run installs no ledger and removes no WAL"

restore_fixture
do_restore --service notes --gateway-ledger-dir "$W/ledgers"
no_gateway_calls "a service whose path is not a gateway data volume never runs -after-restore"
[[ "$(cat "$VOL/deploy_notes/_data/notes.txt")" == notes-v1 ]] && ok "that service is still restored" || bad "the notes service is restored (exit $rrc)"
untouched "a non-gateway restore leaves the gateway alone"

restore_fixture
do_restore --service auth2 --gateway-ledger-dir "$W/ledgers"
no_gateway_calls "a volume whose name begins with the data volume's (deploy_auth_data2) is not the gateway's"
[[ ! -e "$VOL/deploy_auth_data2/_data/auth.db-wal" ]] && ok "the old WAL of a database that is replaced is removed in any volume" || bad "the old WAL is still beside the restored database"

restore_fixture
config_without_guard
do_restore --service auth --gateway-ledger-dir "$W/ledgers"
no_gateway_calls "a compose config without RESTORE_GUARD_DIR never runs -after-restore"
[[ "$(cat "$DATA/auth.db")" == db-v1 && "$(cat "$GUARD/ledger/revocations.jsonl")" == "$OLD" ]] \
  && ok "without the guard the files are restored and no ledger is installed" || bad "without the guard (exit $rrc): auth.db=$(cat "$DATA/auth.db") ledger=$(cat "$GUARD/ledger/revocations.jsonl")"

# --- the restore drill ------------------------------------------------------------
restore_fixture
drc=0
dout="$(RESTORE_NO_CONFIRM=true DRILL_STATE_DIR="$W/drill" DRILL_SCRATCH_DIR="$W/drill/scratch" DRILL_MIN_FREE_MB=1 \
  "$DRILL_SCRIPT" --service auth --max-rpo-seconds 0 2>&1)" || drc=$?
[[ $drc -eq 0 ]] && ok "the restore drill of the gateway passes" || bad "the restore drill of the gateway passes (exit $drc): $(tail -n5 <<<"$dout")"
no_gateway_calls "the scratch restore never runs -after-restore, stop or up"
untouched "the scratch restore leaves the live data dir and guard unchanged"

# =============================================================================
# 4. A rebuild replays revocations (fresh host, empty guard volume)
# =============================================================================
restore_fixture
rm -rf "$GUARD"; mkdir -p "$GUARD"
do_restore --service auth --gateway-ledger-dir "$W/ledgers"
[[ $rrc -eq 0 ]] && ok "a rebuild restore onto an empty guard volume succeeds" || bad "a rebuild restore onto an empty guard volume (exit $rrc): $(tail -n5 <<<"$rout")"
cmp -s "$W/ledgers/deploy_auth_guard/revocations.jsonl" "$GUARD/ledger/revocations.jsonl" \
  && ok "a rebuild replays revocations: the ledger is installed byte-identical" || bad "a rebuild replays revocations: ledger not installed byte-identical"
st="$(call_state "$AFTER_RE")"
[[ "$st" == *"ledger=$want_ck gen=none" ]] \
  && ok "a rebuild runs -after-restore with the ledger installed and no generation made up" || bad "a rebuild runs -after-restore after installing the ledger: ${st:-no -after-restore call}"
a="$(first_line "$AFTER_RE")"; u="$(first_line "$UP_RE")"
[[ -n "$a" && -n "$u" && "$a" -lt "$u" ]] && ok "a rebuild starts the gateway after -after-restore" || bad "a rebuild starts the gateway after -after-restore (after=$a up=$u)"
[[ ! -e "$GUARD/generation" ]] && ok "a rebuild never creates the generation file" || bad "a rebuild created the generation file"

# =============================================================================
# 4. Regressions from the independent review of #362 (H1, H2, M2, M3, M4, L1, L2)
# =============================================================================
echo "--- review regressions"

# L5, the owner's decision: when -check-revocations fails after the start,
# the gateway keeps serving and one urgent alert names the failure and the
# command that finishes the job. The check runs only after the start.
restore_fixture; : > "$STUB_NOTIFY_LOG"
STUB_CHECK_FAIL=1 do_restore --service auth --gateway-ledger-dir "$W/ledgers"
alert="$(cat "$STUB_NOTIFY_LOG")"
[[ "$(grep -c . <<<"$alert")" == 1 && "$(cut -f2 <<<"$alert")" == urgent ]] \
  && ok "L5: a failed -check-revocations sends one urgent alert" || bad "L5: the alerts sent: ${alert:-none}"
[[ "$alert" == *"auth"* && "$alert" == *"-check-revocations failed (exit 1)"* && "$alert" == *"docker compose run --rm --no-deps -T auth -check-revocations"* ]] \
  && ok "L5: the alert names the failure and the command that finishes the job" || bad "L5: the alert text: $alert"
u="$(first_line "$UP_RE")"; c="$(first_line '-check-revocations$')"
[[ -n "$u" && -n "$c" && "$c" -gt "$u" ]] && ! calls | awk -v u="$u" 'NR > u' | grep -qE '^(stop|down|kill|rm) ' \
  && ok "L5: the check runs after the start, and the gateway is not stopped afterwards" || bad "L5: the calls: $(calls | tr '\n' ';')"
# A gateway that dies at its start (a refused DATA_ENCRYPTION_KEY, say) is
# never checked: before the start the check only reports the restore as
# pending. The alert says it is not serving.
restore_fixture; : > "$STUB_NOTIFY_LOG"
STUB_STATE=exited do_restore --service auth --gateway-ledger-dir "$W/ledgers"
alert="$(cat "$STUB_NOTIFY_LOG")"
[[ $rrc -ne 0 && -z "$(first_line '-check-revocations$')" && "$(cut -f2 <<<"$alert")" == urgent && "$alert" == *"is exited, not serving"* ]] \
  && ok "L5: a gateway that dies at start is never checked, and one urgent alert says it is not serving" || bad "L5: a gateway that died at start (exit $rrc): $(calls | tr '\n' ';') / $alert"
restore_fixture; : > "$STUB_NOTIFY_LOG"
GATEWAY_HEALTH_WAIT=0 STUB_HEALTH=unhealthy do_restore --service auth --gateway-ledger-dir "$W/ledgers"
[[ $rrc -ne 0 && -z "$(first_line '-check-revocations$')" && "$(grep -c . "$STUB_NOTIFY_LOG")" == 1 ]] \
  && ok "L5: an unhealthy gateway is never checked, and is alerted once" || bad "L5: unhealthy (exit $rrc): $(calls | tr '\n' ';')"
restore_fixture; : > "$STUB_NOTIFY_LOG"
do_restore --service auth --gateway-ledger-dir "$W/ledgers"
[[ $rrc -eq 0 && ! -s "$STUB_NOTIFY_LOG" ]] && ok "L5: a passing check sends no alert" || bad "L5: a passing restore (exit $rrc) alerted: $(cat "$STUB_NOTIFY_LOG")"
restore_fixture; : > "$STUB_NOTIFY_LOG"
STUB_CHECK_FAIL=1 do_restore --service auth --dry-run --gateway-ledger-dir "$W/ledgers"
[[ ! -s "$STUB_NOTIFY_LOG" ]] && ok "L5: a dry run sends no alert" || bad "L5: a dry run alerted"

# H1: a restore of every service fails when the gateway's check fails.
restore_fixture
STUB_CHECK_FAIL=1 do_restore --gateway-ledger-dir "$W/ledgers"
[[ $rrc -ne 0 ]] && grep -q -- '- auth' <<<"$rout" \
  && ok "H1: restoring every service fails, naming auth, when -check-revocations fails" || bad "H1: every-service restore with a failing check exited $rrc"
restore_fixture
STUB_CHECK_FAIL=1 do_restore --service auth --gateway-ledger-dir "$W/ledgers"
[[ $rrc -ne 0 ]] && ok "H1: restoring the gateway alone fails when -check-revocations fails" || bad "H1: single restore with a failing check exited $rrc"

# A gap in the record, with every removal in it holding, is alerted with the
# command that accepts it, and has an exit code of its own: the data is back.
for all in "" yes; do
  restore_fixture; : > "$STUB_NOTIFY_LOG"
  if [[ -n "$all" ]]; then STUB_CHECK_GAP=1 do_restore --gateway-ledger-dir "$W/ledgers"
  else STUB_CHECK_GAP=1 do_restore --service auth --gateway-ledger-dir "$W/ledgers"; fi
  alert="$(cat "$STUB_NOTIFY_LOG")"
  [[ $rrc -eq 93 && "$(cat "$DATA/auth.db")" == db-v1 && "$rout" != *"failed to restore"* \
    && "$(grep -c . <<<"$alert")" == 1 && "$alert" == *"-T auth -accept-record-gap"* && "$alert" == *DATA_ENCRYPTION_KEY_PREVIOUS* \
    && "$alert" != *"until it passes"* ]] \
    && ok "a gap alone exits 93, and the alert names -accept-record-gap${all:+ (every service)}" || bad "a gap alone${all:+, every service} (exit $rrc): $alert / $rout"
done

# A gap has the first call on the exit code of a rebuild, and the file that
# nobody can place in another service is still in the notes for its end.
restore_fixture
stray="$VOL/deploy_stray/_data"; mkdir -p "$stray/backups"
python3 -c 'import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); c.execute("CREATE TABLE t (x)"); c.commit()' "$stray/backups/old.db"
service_env stray "$stray"; sed -i.bak 's/^SQLITE_SNAPSHOT=.*/SQLITE_SNAPSHOT=true/' "$W/config/services/stray.env"; rm "$W/config/services/stray.env.bak"
SQLITE_STAGING_DIR="$W/stray-copies" run_backup stray
STUB_CHECK_GAP=1 SQLITE_STAGING_DIR="$W/stray-copies" RESTORE_START_DATABASES=true RESTORE_FOLDER_NOTES="$W/rebuild/folders" \
  do_restore --gateway-ledger-dir "$W/ledgers"
[[ $rrc -eq 93 ]] && grep -q "^stray: nothing says whether '$stray/backups/old.db'" "$W/rebuild/rebuild-by-hand" \
  && ok "a gap does not hide the file that nobody can place" || bad "a gap and a file that nobody can place (exit $rrc, backup $brc): $(tail -n 20 <<<"$rout")"
rm -rf "$W/config/services/stray.env" "$VOL/deploy_stray"

# Another service that fails is not hidden by a gap, nor a gap by it, whichever
# comes first.
for name in aa zz; do
  restore_fixture; : > "$STUB_NOTIFY_LOG"
  service_env "$name" "$VOL/deploy_notes/_data"; rm -rf "$W/repos/$name"
  STUB_CHECK_GAP=1 do_restore --gateway-ledger-dir "$W/ledgers"
  alert="$(cat "$STUB_NOTIFY_LOG")"
  [[ $rrc -eq 1 && "$(grep -c '^.*  - ' <<<"$rout")" == 1 && "$rout" == *"  - $name"* && "$(cat "$DATA/auth.db")" == db-v1 \
    && "$(grep -c . <<<"$alert")" == 1 && "$alert" == *"-T auth -accept-record-gap"* ]] \
    && ok "a gap and the failure of $name are both reported" || bad "a gap and the failure of $name (exit $rrc): $alert / $rout"
  rm -f "$W/config/services/$name.env"
done

# H1: a snapshot of the gateway that restic cannot read, every service: the
# run fails, and the gateway was never stopped.
restore_fixture
real_restic="$(command -v restic)"
cat > "$stubs/restic" <<EOF
#!/usr/bin/env bash
if [[ "\$1" == restore && "\$RESTIC_REPOSITORY" == */auth ]]; then echo "simulated restore failure" >&2; exit 1; fi
exec "$real_restic" "\$@"
EOF
chmod +x "$stubs/restic"
do_restore --gateway-ledger-dir "$W/ledgers"
rm -f "$stubs/restic"
[[ $rrc -ne 0 ]] && ok "H1: a failed file restore fails a restore of every service" || bad "H1: a failed file restore exited $rrc"
[[ -z "$(first_line "$STOP_RE")" && ! -e "$W/unfinished/auth" ]] \
  && ok "H1: the gateway was not stopped, and the restore has left no record" || bad "H1: after a snapshot that could not be read: $(calls | tr '\n' ';')"
# M4 + L1: a file that cannot be moved into place: the gateway is not marked
# or started, the side files are put back, the commands that finish the job
# are printed, and a record keeps the service from being backed up.
restore_fixture
rm "$DATA/auth.db"; mkdir "$DATA/auth.db"; printf live > "$DATA/auth.db/file"
do_restore --gateway-ledger-dir "$W/ledgers"
[[ $rrc -ne 0 && -z "$(first_line "$STOP_RE")" && ! -e "$W/unfinished/auth" && "$rout" == *"'$DATA/auth.db' is a folder"* ]] \
  && ok "a folder in the place of the database is found before the gateway is stopped" || bad "a folder in the place of the database (exit $rrc): $(calls | tr '\n' ';')"
restore_fixture
cat > "$stubs/late.py" <<EOF
import os, runpy, sys
if sys.argv[1] == "place" and not os.path.isdir("$DATA/auth.db"):
    os.unlink("$DATA/auth.db")
    os.makedirs("$DATA/auth.db/full")
runpy.run_path("$(dirname "$RESTORE_SCRIPT")/restore-files.py", run_name="__main__")
EOF
RESTORE_FILES_HELPER="$stubs/late.py" do_restore --gateway-ledger-dir "$W/ledgers"
[[ $rrc -ne 0 && -n "$(first_line "$STOP_RE")" && -z "$(first_line "$AFTER_RE")" && -z "$(first_line "$UP_RE")" ]] \
  && ok "H1: after a file that could not be placed the gateway is neither marked nor started" || bad "H1: after a file that could not be placed: $(calls | tr '\n' ';')"
[[ "$(cat "$DATA/auth.db-wal" 2>/dev/null)" == stale-wal && "$(cat "$DATA/auth.db-shm" 2>/dev/null)" == stale-shm ]] \
  && ok "M4: a failed restore puts the database's -wal and -shm back" || bad "M4: the side files after a failed restore: wal=$(cat "$DATA/auth.db-wal" 2>/dev/null || echo gone)"
[[ "$rout" == *"To finish the restore, run: sudo /opt/backup/restore.sh --service auth"* && "$rout" != *"up -d auth"* ]] \
  && ok "L1: a failed every-service restore prints the command that finishes the gateway's restore, and none that starts the gateway" || bad "L1: no finishing commands in the output"
count_snapshots() { RESTIC_PASSWORD="$PW" restic -r "$W/repos/auth" snapshots --json | python3 -c 'import json, sys; print(len(json.load(sys.stdin)))'; }
before="$(count_snapshots)"
run_backup auth
[[ $brc -ne 0 && "$(count_snapshots)" == "$before" && "$bout" == *"The last restore of 'auth' did not finish"* ]] \
  && ok "a service whose restore did not finish is not backed up, and the run fails" || bad "a backup after a restore that did not finish (exit $brc): $(tail -n5 <<<"$bout")"
rm -rf "$DATA/auth.db"
do_restore --service auth --gateway-ledger-dir "$W/ledgers"
run_backup auth
[[ $rrc -eq 0 && $brc -eq 0 && "$(count_snapshots)" == "$((before + 1))" ]] \
  && ok "once the restore has finished the service is backed up again" || bad "a backup after the finished restore (restore $rrc, backup $brc): $(tail -n5 <<<"$bout")"

# M4: a successful restore deletes the side files.
restore_fixture
do_restore --service auth --gateway-ledger-dir "$W/ledgers"
[[ $rrc -eq 0 && -z "$(find "$DATA" -name '*-wal' -o -name '*-shm' -o -name '*-journal' -o -name '.restore-*')" && ! -e "$W/staging" ]] \
  && ok "M4: a successful restore leaves no side file and no private folder" || bad "M4: files after a successful restore (exit $rrc)"

# H2: the ledger is written only from inside a container as uid 65532 with
# the guard volume alone mounted; the root side writes nothing in the guard,
# so a link planted there leads nowhere.
restore_fixture
printf 'victim' > "$W/victim"; chmod 0644 "$W/victim"
mkdir -p "$W/victimdir"; chmod 0755 "$W/victimdir"
rm -rf "$GUARD/ledger"; ln -s "$W/victimdir" "$GUARD/ledger"
: > "$STUB_GUARD_DOCKER_LOG"
GUARD_DOCKER_DRY=1 do_restore --service auth --gateway-ledger-dir "$W/ledgers"
[[ -z "$(ls -A "$W/victimdir")" && "$(mode_of "$W/victimdir")" == 755 && "$(cat "$W/victim")" == victim ]] \
  && ok "H2: a link planted as the guard's ledger leads root nowhere" || bad "H2: the link's target was written: $(ls -la "$W/victimdir")"
dargs="$(cat "$STUB_GUARD_DOCKER_LOG")"
[[ "$dargs" == *"--user 65532:65532"* && "$dargs" == *"--network none"* && "$dargs" == *"-v deploy_auth_guard:/guard"* \
   && "$dargs" == *"--read-only"* && "$dargs" == *"--cap-drop ALL"* && "$dargs" != *"/data"* ]] \
  && ok "H2: the copy runs in a container as 65532, offline, with only the guard volume" || bad "H2: the container call: $dargs"

# M2: a restore never writes a guard, even from an old snapshot holding one.
restore_fixture
printf 'old-gen' > "$GUARD/generation"
service_env vols "$VOL"
rm -rf "$W/repos/vols"
RESTIC_PASSWORD=$PW restic -q -r "$W/repos/vols" init >/dev/null
RESTIC_PASSWORD=$PW restic -q -r "$W/repos/vols" backup --tag vols-files "$VOL" >/dev/null
printf 'live-gen' > "$GUARD/generation"
do_restore --service vols --gateway-ledger-dir "$W/ledgers"
[[ "$(cat "$GUARD/generation")" == live-gen ]] \
  && ok "M2: restoring a snapshot that holds a guard leaves the live generation alone" || bad "M2: generation now $(cat "$GUARD/generation")"
# L2: that path lies above the gateway's data volume, so the gateway is
# stopped and marked as for its own path.
[[ $rrc -eq 0 && -n "$(first_line "$STOP_RE")" && -n "$(first_line "$AFTER_RE")" ]] \
  && ok "L2: a path above the data volume stops and marks the gateway" || bad "L2: parent path restore (exit $rrc): $(calls | tr '\n' ';')"

# Final review, gap 2: BACKUP_PATHS of "/" (or "//") holds every volume, so
# the gateway is stopped and marked as for its own path. The snapshot is the
# volumes directory's, restored to / as any file restore is.
for rootp in / //; do
  restore_fixture
  service_env vols "$rootp" "$W/repos/vols"
  rm -rf "$W/repos/vols"
  RESTIC_PASSWORD=$PW restic -q -r "$W/repos/vols" init >/dev/null
  # Without the side files, as backup.sh's consistent SQLite copies leave them.
  RESTIC_PASSWORD=$PW restic -q -r "$W/repos/vols" backup --tag vols-files \
    --exclude '*.db-wal' --exclude '*.db-shm' --exclude '*.db-journal' "$VOL" >/dev/null
  do_restore --service vols --gateway-ledger-dir "$W/ledgers"
  [[ $rrc -eq 0 && -n "$(first_line "$STOP_RE")" && -n "$(first_line "$AFTER_RE")" && ! -e "$DATA/auth.db-wal" ]] \
    && ok "gap 2: BACKUP_PATHS=$rootp stops and marks the gateway, and its WAL is not replayed" || bad "gap 2: BACKUP_PATHS=$rootp (exit $rrc): $(calls | tr '\n' ';')"
done

# Review of #389, finding 1: the gateway is stopped and marked whatever form
# the path takes. vol_case <BACKUP_PATHS at restore> <snapshot path> <why> [config function].
# The snapshot holds the volumes directory, or the given path, without the
# side files, as backup.sh's staged copies leave them.
vol_case() {
  restore_fixture
  [[ -z "${4:-}" ]] || "$4"
  service_env vols "$1" "$W/repos/vols"
  rm -rf "$W/repos/vols"
  RESTIC_PASSWORD=$PW restic -q -r "$W/repos/vols" init >/dev/null
  printf 'db-snap' > "$DATA/auth.db"
  RESTIC_PASSWORD=$PW restic -q -r "$W/repos/vols" backup --tag vols-files \
    --exclude '*.db-wal' --exclude '*.db-shm' --exclude '*.db-journal' "$2" >/dev/null
  printf 'db-v2' > "$DATA/auth.db"
  do_restore --service vols --gateway-ledger-dir "$W/ledgers"
  [[ $rrc -eq 0 && -n "$(first_line "$STOP_RE")" && -n "$(first_line "$AFTER_RE")" && "$(cat "$DATA/auth.db")" == db-snap && "$(calls)" != *auth-demo* ]] \
    && ok "finding 1: $3: the gateway is stopped and marked, and its database restored" || bad "finding 1: $3 (exit $rrc, db $(cat "$DATA/auth.db")): $(calls | tr '\n' ';')"
}
vol_case "$VOL/./deploy_auth_data" "$VOL/deploy_auth_data" "BACKUP_PATHS with ./ (…/volumes/./deploy_auth_data)"
vol_case "${VOL%/volumes}//volumes" "$VOL" "BACKUP_PATHS with // (…/docker//volumes)"
vol_case "$VOL/../volumes" "$VOL" "BACKUP_PATHS with ../ (…/volumes/../volumes)"
vol_case "$VOL" "$VOL" "the volumes directory, with a demonstration gateway on the server" config_with_demonstration
vol_case "$VOL/caf"$'\xc3'":$DATA" "$DATA" "BACKUP_PATHS with a name that is not UTF-8"
# The configuration changed since the backup: BACKUP_PATHS now names another
# volume, but the snapshot holds the gateway's, which is left alone.
restore_fixture
service_env vols "$VOL/deploy_notes/_data" "$W/repos/vols"
do_restore --service vols --gateway-ledger-dir "$W/ledgers"
[[ $rrc -ne 0 && -z "$(first_line "$STOP_RE")" && "$(cat "$DATA/auth.db")" == db-v2 && "$rout" == *"They are not restored: $DATA."* && "$rout" == *"none of the folders that 'vols' backs up now"* ]] \
  && ok "a gateway's volume that the service no longer backs up is left alone" || bad "a gateway's volume that is no longer in BACKUP_PATHS (exit $rrc): $rout"
# Many links, one after the other. Python 3.12 and earlier cannot resolve them.
restore_fixture
LINKS="$VOL/links/_data"
mkdir -p "$LINKS"
python3 - "$LINKS" <<'PY'
import os, sys
for i in range(1500):
    os.symlink(f"l{i + 1}", f"{sys.argv[1]}/l{i}")
PY
RESTIC_PASSWORD=$PW restic -q -r "$W/repos/links" init >/dev/null
RESTIC_PASSWORD=$PW restic -q -r "$W/repos/links" backup --tag links-files \
  --exclude '*.db-wal' --exclude '*.db-shm' --exclude '*.db-journal' "$DATA" "$LINKS/l0" >/dev/null
service_env links "$LINKS/l0:$DATA" "$W/repos/links"
do_restore --service links --gateway-ledger-dir "$W/ledgers"
if python3 -c 'import os, sys; os.path.realpath(sys.argv[1])' "$LINKS/l0" 2> /dev/null; then
  [[ -n "$(first_line "$STOP_RE")" ]] && ok "a path of many links: the gateway is stopped" || bad "a path of many links (exit $rrc): $(calls | tr '\n' ';')"
else
  [[ $rrc -ne 0 && "$(cat "$DATA/auth.db")" == db-v2 && ! -e "$W/unfinished/links" && -z "$(first_line "$STOP_RE")" && "$rout" == *"The links in the path '$LINKS/l0' could not be resolved"* && "$rout" != *Traceback* ]] \
    && ok "a path whose links cannot be resolved is refused" || bad "a path of many links (exit $rrc, db $(cat "$DATA/auth.db")): $rout"
fi
# backup.sh cannot tell whether such a path leads into a guard volume.
mkdir -p "$W/unresolved"
cat > "$W/unresolved/python3" <<EOF
#!/usr/bin/env bash
[[ "\$*" != *os.path.realpath*" $DATA" ]] || exit 1
exec "$(command -v python3)" "\$@"
EOF
chmod +x "$W/unresolved/python3"
PATH="$W/unresolved:$PATH" run_backup auth
[[ $brc -ne 0 && "$bout" == *"could not resolve the links in $DATA"* ]] \
  && ok "a path whose links cannot be resolved is not backed up" || bad "a backup of a path that cannot be resolved (exit $brc): $(tail -n5 <<< "$bout")"
rm -f "$W/config/services/links.env"
rm -f "$W/config/services/vols.env"

# =============================================================================
# 5. Run directly without the record of removals
# =============================================================================
# On a new server the guard's own ledger is missing, or starts after the
# backup. Without either ledger option the restore, and its dry run, refuse
# before anything is stopped, and nothing says that every removal holds when
# there was no record to compare with.
echo "--- restore.sh without the record of removals"
LEDGER="$GUARD/ledger/revocations.jsonl"
ledger_at() { printf '{"l":"%s","n":%s,"g":%s,"t":%s,"s":"x"}\n' "${3:-a}" "$1" "$1" "$2"; }
before_backup=1700000000
after_backup=$(($(date +%s) + 120))
refused() {  # refused <description> [reason]
  [[ $rrc -ne 0 && -z "$(first_line "$STOP_RE")" && "$(cat "$DATA/auth.db")" == db-v2 && -e "$DATA/auth.db-wal" \
    && "$rout" == *"--gateway-ledger-dir DIR"* && "$rout" == *"--no-gateway-ledger"* && "$rout" != *"Every recorded removal holds"* \
    && "$(grep -c "could not match this backup to this server's record of removals" <<<"$rout")" == 1 \
    && "$rout" == *", because ${2:-the record holds nothing of the gateway in the backup from before the backup was taken}. Nothing"* ]] \
    && ok "refused, naming both options: $1" || bad "refused, naming both options: $1 (exit $rrc): $(calls | tr '\n' ';') $rout"
}
no_record() {  # no_record <description>
  [[ $rrc -eq 0 && "$(cat "$DATA/auth.db")" == db-v1 && "$rout" != *"Every recorded removal holds"* \
    && "$rout" == *"had no record of removals to compare"* ]] \
    && ok "restored, and says that there was no record: $1" || bad "restored, and says that there was no record: $1 (exit $rrc): $rout"
}
compared() {  # compared <description>
  [[ $rrc -eq 0 && "$(cat "$DATA/auth.db")" == db-v1 && "$rout" == *"Every recorded removal holds"* \
    && "$rout" != *"had no record of removals"* ]] \
    && ok "restored and compared with the record: $1" || bad "restored and compared with the record: $1 (exit $rrc): $rout"
}

restore_fixture; rm -f "$LEDGER"
do_restore --service auth; refused "no ledger"
restore_fixture; rm -rf "${GUARD:?}"/*
do_restore --service auth; refused "an empty guard volume"
restore_fixture; : > "$LEDGER"
do_restore --service auth; refused "an empty ledger"
restore_fixture; ledger_at 1 "$after_backup" > "$LEDGER"
do_restore --service auth; refused "a new gateway's own ledger, begun after the backup"
restore_fixture; ledger_at 1 "$before_backup" b > "$LEDGER"
do_restore --service auth; refused "a new gateway's own ledger, begun before the backup was taken elsewhere"
restore_fixture; { ledger_at 1 "$before_backup" b; ledger_at 9 "$after_backup"; } > "$LEDGER"
do_restore --service auth; refused "the backup's lineage only from after the backup"
restore_fixture; printf '{"l":"a","n":1}\nnot a line\n{"l":"a","t":"soon"}\n[]\n' > "$LEDGER"
do_restore --service auth; refused "a ledger with no time in any line"
restore_fixture; ledger_at 1 "$before_backup" > "$W/elsewhere"; rm -f "$LEDGER"; ln -s "$W/elsewhere" "$LEDGER"
do_restore --service auth; refused "a link in place of the ledger"
restore_fixture; rm -f "$LEDGER"; mkfifo "$LEDGER"
do_restore --service auth; refused "a pipe in place of the ledger"
restore_fixture; rm -f "$LEDGER"
do_restore; refused "restoring every service"
restore_fixture; rm -f "$LEDGER"; mv "$W/config/services/auth.env" "$W/config/services/zz.env"
do_restore; refused "restoring every service, the gateway last"
[[ "$(cat "$VOL/deploy_notes/_data/notes.txt")" == notes-v2 && "$rout" != *"File paths restored"* && "$rout" != *"Restoring"* ]] \
  && ok "a refusal comes before the first service is restored" || bad "a refusal after a service was restored: $rout"

# from_backup <lineage>...: one database for each, backed up as backup.sh
# does, with the staged copies when STAGED is set; the ledger holds "a".
from_backup() {
  local l n=0 list=""
  restore_fixture; ledger_at 1 "$before_backup" > "$LEDGER"
  rm -f "$DATA"/*.db*
  for l in "$@"; do n=$((n + 1)); lineage_db "$DATA/g$n.db" "$l"; done
  rm -rf "$W/repos/auth"
  [[ -z "${STAGED:-}" ]] || sed -i.bak 's/SQLITE_SNAPSHOT=false/SQLITE_SNAPSHOT=true/' "$W/config/services/auth.env"
  rm -f "$W/config/services/auth.env.bak"
  run_backup auth
  [[ $brc -eq 0 ]] || bad "setup: a backup with the lineages $*: $bout"
  printf 'db-v2' > "$DATA/auth.db"; printf 'stale-wal' > "$DATA/auth.db-wal"
}
from_backup b; do_restore --service auth; refused "a backup of another gateway"
from_backup; do_restore --service auth; refused "a backup with no gateway database" "the backup holds no gateway database"
from_backup a b; do_restore --service auth; refused "a backup with two lineages" "the backup holds the databases of more than one gateway"
from_backup ""; do_restore --service auth; refused "a backup from before the gateway had a lineage" "the backup is from before the gateway kept a record"
from_backup a; printf 'no database at all, and longer than a header of one hundred bytes, so that SQLite reads it and finds that out.' > "$DATA/g1.db"
rm -rf "$W/repos/auth"; run_backup auth; do_restore --service auth; refused "a backup whose database is damaged" "a database in the backup cannot be read"

# wrong_copy <description> <reason>: a copy that is not the backup's is
# refused before anything is stopped, and the server's own record stays.
wrong_copy() {
  local before opt; before="$(cksum < "$LEDGER")"
  for opt in "" --no-gateway-ledger; do
    : > "$STUB_LOG"
    do_restore --service auth --gateway-ledger-dir "$W/ledgers" ${opt:+"$opt"}
    [[ $rrc -ne 0 && $rrc -ne 93 && -z "$(first_line "$STOP_RE")" && "$(cat "$DATA/auth.db")" == db-v2 && "$(cksum < "$LEDGER")" == "$before" \
      && "$rout" == *"in --gateway-ledger-dir, because $2. Nothing"* ]] \
      && ok "a copy is refused${opt:+ with $opt}: $1" || bad "a copy is refused${opt:+ with $opt}: $1 (exit $rrc): $rout"
  done
}
COPY="$W/ledgers/deploy_auth_guard/revocations.jsonl"
restore_fixture; ledger_at 1 "$before_backup" b > "$COPY"; wrong_copy "another gateway's" "the copy belongs to another gateway"
restore_fixture; : > "$COPY"; wrong_copy "an empty one" "the copy belongs to another gateway"
from_backup a b; ledger_at 1 "$before_backup" > "$COPY"; wrong_copy "two gateways in the backup" "the backup holds the databases of more than one gateway"
restore_fixture; ledger_at 7 "$after_backup" > "$COPY"
do_restore --service auth --gateway-ledger-dir "$W/ledgers"; compared "a copy that lacks its first lines"
for staged in "" yes; do
  STAGED="$staged" from_backup a; do_restore --service auth
  [[ $rrc -eq 0 && -n "$(first_line "$AFTER_RE")" && "$rout" == *"Every recorded removal holds"* ]] \
    && ok "the backup's own lineage is found${staged:+ in a staged copy}" || bad "the backup's own lineage${staged:+, staged} (exit $rrc): $rout"
done
# A lineage still in the write-ahead log of a database backed up as it lay.
restore_fixture; ledger_at 1 "$before_backup" > "$LEDGER"
rm -f "$DATA"/*.db*
python3 -c '
import os, sqlite3, sys
c = sqlite3.connect(sys.argv[1]); c.execute("PRAGMA journal_mode=wal")
c.execute("CREATE TABLE restore_guard (id INTEGER PRIMARY KEY, lineage TEXT)")
c.execute("INSERT INTO restore_guard VALUES (1, ?)", ("a",)); c.commit()
os._exit(0)  # without a checkpoint
' "$DATA/auth.db"
rm -rf "$W/repos/auth"; run_backup auth
do_restore --service auth
[[ $rrc -eq 0 && "$rout" == *"Every recorded removal holds"* ]] \
  && ok "a lineage in the write-ahead log is found" || bad "a lineage in the write-ahead log (exit $rrc): $rout"

restore_fixture; rm -f "$LEDGER"
do_restore --service auth --no-gateway-ledger; no_record "--no-gateway-ledger, and no ledger"
restore_fixture; ledger_at 1 "$after_backup" > "$LEDGER"
do_restore --service auth --no-gateway-ledger; no_record "--no-gateway-ledger, and a new gateway's own ledger"
restore_fixture; rm -f "$LEDGER"
RESTORE_START_DATABASES=true do_restore --service auth; no_record "a drill run by scripts/restore.sh"

restore_fixture; rm -f "$LEDGER"
do_restore --service auth --gateway-ledger-dir "$W/ledgers"; compared "a copy of the ledger is given"
restore_fixture; { ledger_at 1 "$before_backup"; ledger_at 2 "$after_backup"; } > "$LEDGER"
do_restore --service auth; compared "the server that made the backup"
restore_fixture; ledger_at 1 "$before_backup" > "$LEDGER"
do_restore --service auth --no-gateway-ledger; compared "the server that made the backup, with --no-gateway-ledger"

# The dry run gives the same answers.
restore_fixture; rm -f "$LEDGER"
do_restore --service auth --dry-run; refused "a dry run with no ledger"
no_gateway_calls "a refused dry run calls no gateway command"
restore_fixture; rm -f "$LEDGER"
do_restore --service auth --dry-run --no-gateway-ledger
[[ $rrc -eq 0 && "$rout" == *"DRY-RUN: stop the sign-in gateway 'auth'"* ]] \
  && ok "a dry run with --no-gateway-ledger shows the plan" || bad "a dry run with --no-gateway-ledger (exit $rrc): $rout"
restore_fixture; ledger_at 1 "$before_backup" > "$LEDGER"
do_restore --service auth --dry-run
[[ $rrc -eq 0 && "$rout" == *"DRY-RUN: stop the sign-in gateway 'auth'"* ]] \
  && ok "a dry run on the server that made the backup shows the plan" || bad "a dry run on the server that made the backup (exit $rrc): $rout"

echo "--- a restore that did not finish"
# killer WHERE: restore.sh gets SIGKILL before the files are moved into place
# (place), as it stops the gateway (stop), as it marks the database (mark) or
# as it starts the gateway (start).
# With "gone" the ledger copy is removed as the files are moved.
cat > "$stubs/killer.py" <<EOF
import os, runpy, signal, sys
if sys.argv[1] == "place" and os.environ.get("KILL_AT") == "place":
    os.kill(int(open(os.environ["KILL_PID"]).read()), signal.SIGKILL)
    sys.exit(1)
if sys.argv[1] == "place" and os.environ.get("KILL_AT") == "gone":
    os.unlink("$W/ledgers/deploy_auth_guard/revocations.jsonl")
runpy.run_path("$(dirname "$RESTORE_SCRIPT")/restore-files.py", run_name="__main__")
EOF
cp "$stubs/compose" "$stubs/compose.real"
cat > "$stubs/compose" <<EOF
#!/usr/bin/env bash
if [[ "\$1" == stop && "\${KILL_AT:-}" == stop ]]; then kill -KILL "\$(cat "\$KILL_PID")"; exit 1; fi
if [[ "\$*" == *-after-restore* && "\${KILL_AT:-}" == mark ]]; then kill -KILL "\$(cat "\$KILL_PID")"; exit 1; fi
if [[ "\$1" == up && "\${KILL_AT:-}" == start ]]; then kill -KILL "\$(cat "\$KILL_PID")"; exit 1; fi
exec "$stubs/compose.real" "\$@"
EOF
export KILL_PID="$W/kill.pid"
# killed WHERE ARGS...: a restore of auth that is killed there.
killed() {
  local at="$1"; shift
  # shellcheck disable=SC2016  # expanded by the inner shell
  { KILL_AT="$at" RESTORE_FILES_HELPER="$stubs/killer.py" RESTORE_NO_CONFIRM=true \
      bash -c 'echo $$ > "$KILL_PID"; exec "$@"' - "$RESTORE_SCRIPT" --service auth "$@" > /dev/null 2>&1; } 2> /dev/null || true
}
record() { sed -n "s/^$1\t//p" "$W/unfinished/auth" 2> /dev/null || true; }

restore_fixture
killed place --gateway-ledger-dir "$W/ledgers"
[[ "$(record state)" == changing && "$(record ledger)" == "$W/ledgers" ]] \
  && ok "the record of a killed restore keeps the ledger folder" || bad "the record: $(cat "$W/unfinished/auth" 2>&1)"
do_restore --service auth --no-gateway-ledger
[[ $rrc -ne 0 && "$rout" == *"with other options than these: --no-gateway-ledger."* && "$rout" == *"--service auth --give-up"* ]] \
  && ok "a repeat with another ledger option is refused" || bad "a repeat with --no-gateway-ledger (exit $rrc): $rout"
mv "$W/ledgers" "$W/ledgers.away"
do_restore --service auth
[[ $rrc -ne 0 && "$rout" == *"$W/ledgers, is no longer there"* ]] \
  && ok "a repeat without the ledger folder is refused" || bad "a repeat without the folder (exit $rrc): $rout"
mv "$W/ledgers.away" "$W/ledgers"
do_restore --service auth
[[ $rrc -eq 0 && ! -e "$W/unfinished/auth" ]] && cmp -s "$W/ledgers/deploy_auth_guard/revocations.jsonl" "$GUARD/ledger/revocations.jsonl" \
  && ok "the repeat puts the same ledger copy back" || bad "the repeat (exit $rrc): $rout"

# Everything is in place, and the gateway has still to start.
restore_fixture
killed start --gateway-ledger-dir "$W/ledgers"
[[ "$(record state)" == placed ]] || bad "setup: a restore killed as it starts the gateway: $(cat "$W/unfinished/auth" 2>&1)"
cp "$W/unfinished/auth" "$W/placed"
printf since > "$DATA/auth.db"
mv "$W/ledgers" "$W/ledgers.away"
: > "$STUB_LOG"
do_restore --service auth
mv "$W/ledgers.away" "$W/ledgers"
[[ $rrc -eq 0 && "$(cat "$DATA/auth.db")" == since && ! -e "$W/unfinished/auth" && -z "$(first_line "$STOP_RE")$(first_line "$AFTER_RE")" \
  && -n "$(first_line "$UP_RE")" && "$(calls | grep -c -- '-check-revocations$')" == 1 ]] \
  && [[ "$rout" == *"The gateway 'auth' is running already"* && "$rout" != *"it signs everyone out"* ]] \
  && ok "with everything in place, a repeat only starts the gateway and makes the check" || bad "a repeat with everything in place (exit $rrc): $(calls | tr '\n' ';') $rout"
cp "$W/placed" "$W/unfinished/auth"
do_restore --service auth --give-up
[[ $rrc -eq 0 && "$rout" == *"up -d auth"* && "$rout" != *-after-restore* && "$(tail -n1 <<< "$rout")" == *"-T auth -check-revocations" ]] \
  && ok "giving up then prints the start and the check, and prints them last" || bad "giving up with everything in place (exit $rrc): $rout"

for at in stop place mark; do
  restore_fixture
  # shellcheck disable=SC2046  # an option and its value, or nothing
  killed "$at" $([[ $at == place ]] || echo --gateway-ledger-dir "$W/ledgers")
  state="$(record state)"
  do_restore --service auth --give-up
  if [[ $at == stop ]]; then
    [[ $rrc -eq 0 && "$state" == prepared && "$rout" != *-after-restore* && "$rout" == *"docker compose up -d auth"* && "$rout" == *"had not begun to change anything"* ]] \
      && ok "giving up before a file was moved does not ask for -after-restore" || bad "giving up at $at ($state, exit $rrc): $rout"
  else
    [[ $rrc -eq 0 && "$state" == changing && "$rout" == *-after-restore* && "$rout" == *"docker compose up -d auth"* && "$rout" != *"was not put back"* ]] \
      && ok "giving up after that does ($at)" || bad "giving up at $at ($state, exit $rrc): $rout"
  fi
done

# The ledger copy had still to be put in place.
restore_fixture
killed place --gateway-ledger-dir "$W/ledgers"
do_restore --service auth --give-up
[[ $rrc -eq 0 && "$rout" == *"record of removals for the sign-in gateway 'auth' was not put back"* && "$rout" == *"-T auth -check-revocations"* && "$rout" != *"up -d"* ]] \
  && ok "giving up before the ledger copy is in place says so, and prints no command that starts the gateway" || bad "giving up without the ledger (exit $rrc): $rout"
[[ "$rout" != *"First put back the folder"* && "$(tail -n1 <<< "$rout")" == *"-T auth -check-revocations" ]] \
  && ok "the gateway comes last in what it prints" || bad "the order after giving up: $rout"
printed="$(sed -n 's/.*sudo \/opt\/backup\/restore.sh \(.*--gateway-ledger-dir .*\)/\1/p' <<< "$rout")"
restore_fixture
killed place --gateway-ledger-dir "$W/ledgers"
mv "$W/ledgers" "$W/ledgers.away"
do_restore --service auth --give-up
mv "$W/ledgers.away" "$W/ledgers"
[[ $rrc -eq 0 && "$rout" == *"First put back the folder $W/ledgers,"*"--gateway-ledger-dir $W/ledgers"* ]] \
  && ok "with the ledger folder missing, it says to put the folder back first" || bad "giving up without the ledger folder (exit $rrc): $rout"
# shellcheck disable=SC2086  # the printed options
do_restore $printed
[[ $rrc -eq 0 && -n "$printed" ]] && cmp -s "$W/ledgers/deploy_auth_guard/revocations.jsonl" "$GUARD/ledger/revocations.jsonl" \
  && ok "the command that it prints puts the ledger copy in place" || bad "the printed command, $printed (exit $rrc): $rout"

restore_fixture
KILL_AT=gone RESTORE_FILES_HELPER="$stubs/killer.py" do_restore --service auth --gateway-ledger-dir "$W/ledgers"
[[ $rrc -ne 0 && "$(record state)" == changing && "$rout" == *"The ledger copy could not be written"* && "$rout" == *"These containers stay stopped: auth."* && "$rout" != *"up -d"* ]] \
  && ok "a ledger copy that is gone stops the restore, and no command that starts the gateway is printed" || bad "a ledger copy that is gone (exit $rrc): $rout"
# The check of the gateway's record looks at the snapshot of the restore that
# is repeated, not at a newer one, which here holds another gateway.
restore_fixture
killed place --gateway-ledger-dir "$W/ledgers"
mv "$W/unfinished" "$W/unfinished.away"
rm "$DATA/lineage.db"; lineage_db "$DATA/lineage.db" b
run_backup auth
[[ $brc -eq 0 ]] || bad "setup: the newer backup: $bout"
mv "$W/unfinished.away" "$W/unfinished"
do_restore --service auth
[[ $rrc -eq 0 && ! -e "$W/unfinished/auth" ]] \
  && ok "a repeat checks the record against its own snapshot" || bad "a repeat after a newer backup (exit $rrc): $rout"
# A drill goes without a record. So does its repeat, as the record says.
restore_fixture
rm -rf "$GUARD/ledger"
RESTORE_START_DATABASES=true killed place
[[ -e "$W/unfinished/auth" ]] && grep -qx no-ledger "$W/unfinished/auth" \
  && ok "the record says that the restore goes without a ledger copy" || bad "the record of a drill: $(cat "$W/unfinished/auth" 2>&1)"
do_restore --service auth
[[ $rrc -eq 0 && ! -e "$W/unfinished/auth" ]] \
  && ok "the repeat goes without one too" || bad "the repeat of a drill (exit $rrc): $rout"

# /opt/deploy is a link to a folder with another name, so a compose command
# without the project's name would start a second gateway, with no accounts.
bare="$(grep -nE 'docker compose' "$RESTORE_SCRIPT" | grep -vE '^[0-9]+: *#' | grep -vE 'COMPOSE_PROJECT_NAME=deploy docker compose|in_release \$\{RESTORE_COMPOSE:-docker compose\} "\$@"' || true)"
bare+="$(grep -nE 'docker compose (run|up|start|stop|exec|logs)' "$here/docs/gateway-restores.md" "$here/docs/09-recovery.md" | grep -v 'COMPOSE_PROJECT_NAME=deploy docker compose' || true)"
[[ -z "$bare" ]] && ok "every compose command for a person names the project" || bad "a compose command without the project's name: $bare"
restore_fixture
killed mark
do_restore --service auth --give-up
[[ "$(grep -c 'docker compose' <<< "$rout")" == 2 && "$(grep -c '  cd -P /opt/deploy && COMPOSE_PROJECT_NAME=deploy docker compose ' <<< "$rout")" == 2 ]] \
  && ok "each command that --give-up prints is complete by itself" || bad "the commands that --give-up prints: $rout"

# restore.sh runs Compose through the deploy's launcher, or not at all.
restore_fixture
: > "$STUB_LAUNCHER_LOG"
do_restore --service auth --gateway-ledger-dir "$W/ledgers"
real="$(cd -P "$RESTORE_DEPLOY_DIR" && pwd)"
[[ $rrc -eq 0 && "$(sort -u "$STUB_LAUNCHER_LOG")" == "$real $real deploy" && "$(wc -l < "$STUB_LAUNCHER_LOG")" -eq "$(wc -l < "$STUB_LOG")" ]] \
  && ok "every compose command goes through the deploy's launcher" || bad "the launcher's calls (exit $rrc): $(cat "$STUB_LAUNCHER_LOG")"
restore_fixture
RESTORE_LAUNCHER="$W/none" do_restore --service auth --gateway-ledger-dir "$W/ledgers"
[[ $rrc -ne 0 && ! -s "$STUB_LOG" && "$(cat "$DATA/auth.db")" == db-v2 && ! -e "$W/unfinished/auth" && "$rout" == *"$W/none is not installed"*"Nothing has been restored."* ]] \
  && ok "without the launcher nothing is started, stopped or restored" || bad "a restore without the launcher (exit $rrc, $(calls | tr '\n' ';')): $rout"

if ((failures)); then echo "$failures check(s) failed"; exit 1; fi
echo "all gateway restore checks passed"
