#!/usr/bin/env bash
# revoked-credentials.sh: the drill programme's stage 9, run as root ON a
# drill box by drill-rebuild.sh. It proves, with the real gateway image and
# the scaffold's own backup, restore and log-export scripts, that a restored
# gateway does not revive what was revoked after the backup (docs/09, "The
# gateway after a restore"):
#
#   1. a gateway with its restore guard (RESTORE_GUARD_DIR on its own named
#      volume) starts, and check-restore-guard.py accepts its compose file;
#   2. an administrator's authenticator is set up, and the data volume is
#      backed up with backup.sh; the snapshot holds nothing of the guard;
#   3. the authenticator is removed, after the backup (a recorded removal);
#   4. the scratch restore (restore-drill.sh) leaves the running gateway
#      alone: no restart, no restore found;
#   5. the same-host restore (restore.sh --service auth) stops the gateway,
#      restores, runs -after-restore and starts it; the gateway finds the
#      restore and repeats the removal, and -check-revocations passes;
#   6. log-export.sh ships the guard's ledger/ and never its generation;
#   7. a host rebuild: both volumes are deleted, a fresh gateway starts, and
#      restore.sh puts back the backup and the exported ledger; the gateway
#      repeats the removal from the copy, and -check-revocations passes and
#      says how far the copy reaches.
#
#   bash revoked-credentials.sh IMAGE
#
# IMAGE is the gateway image to drill, already on the box. Everything is
# synthetic: random keys made here, a local restic repository, an address
# at example.invalid. The compose project is "deploy", as on a server, so
# the volumes have their production names. Output ends with one line, the
# stage's reason in the report.
set -euo pipefail

IMAGE=${1:?usage: revoked-credentials.sh IMAGE}
SCAFFOLD=${SCAFFOLD:-/root/vps-base-template}
W=/root/drill/revoked
VOLS=/var/lib/docker/volumes
ADMIN=drill-admin@example.invalid
export COMPOSE_PROJECT_NAME=deploy

step() { printf '\n== %s\n' "$*"; }
pass() { echo "PASS $*"; }
die() { echo "FAIL $*"; exit 1; }
dc() { (cd "$W/deploy" && docker compose "$@"); }
gw() { dc run --rm --no-deps -T auth "$@"; }
wait_healthy() {
  local id _
  for _ in $(seq 1 60); do
    id=$(dc ps -q auth 2>/dev/null || true)
    [[ -n $id && $(docker inspect -f '{{.State.Health.Status}}' "$id" 2>/dev/null) == healthy ]] && return 0
    sleep 2
  done
  dc logs --no-color --tail 40 auth || true
  die "the gateway did not become healthy"
}
started_at() { docker inspect -f '{{.State.StartedAt}}' "$(dc ps -q auth)"; }
gen() { cat "$VOLS/deploy_auth_guard/_data/generation" 2>/dev/null || echo none; }

# The ledger copy is written from the Caddy image the scaffold pins, as on a
# server (restore.sh finds it in the release; the drill's project has none).
RESTORE_UTILITY_IMAGE=$(grep -m1 -oE 'image:[[:space:]]*caddy:[^[:space:]]+@sha256:[0-9a-f]{64}' "$SCAFFOLD/docker/caddy.base.yml" | sed -E 's/^image:[[:space:]]*//')
[[ -n $RESTORE_UTILITY_IMAGE ]] || die "no pinned Caddy image in the scaffold"
export RESTORE_UTILITY_IMAGE
docker pull -q "$RESTORE_UTILITY_IMAGE" >/dev/null || die "could not pull $RESTORE_UTILITY_IMAGE"
command -v restic >/dev/null || { apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq restic >/dev/null; }
command -v flock >/dev/null || die "flock is missing"

# --- 1. the gateway, as a server runs it ------------------------------------
step "1. a gateway with its restore guard"
if [[ -d $W/deploy ]]; then dc down -v --remove-orphans >/dev/null 2>&1 || true; fi
rm -rf "$W"
install -d -m 0700 "$W" "$W/deploy/apps/auth" "$W/restic-config/services" "$W/ledgers"
cat >"$W/deploy/docker-compose.yml" <<'EOF'
include:
  - apps/auth/docker-compose.yml
EOF
# One app, because the gateway refuses a manifest that declares none.
printf '# The app-roles manifest: one synthetic app.\ndrill\tuser\tUser\tapp.drill.example.invalid\n@label\tdrill\tDrill app\n' \
  >"$W/deploy/apps/auth/app-roles.tsv"
chmod 0644 "$W/deploy/apps/auth/app-roles.tsv"
cat >"$W/deploy/apps/auth/.env" <<EOF
DOMAIN=drill.example.invalid
AUTH_PUBLIC_URL=https://auth.drill.example.invalid
COOKIE_DOMAIN=.drill.example.invalid
ADMIN_EMAILS=$ADMIN
SESSION_SECRET=$(openssl rand -hex 32)
DATA_ENCRYPTION_KEY=$(openssl rand -hex 32)
EMAIL_BACKEND=smtp
SMTP_HOST=mail.drill.example.invalid
EMAIL_FROM=Sign-in <auth@drill.example.invalid>
TOTP_ENABLED=true
APP_ROLES_FILE=/etc/vps-auth/app-roles.tsv
EOF
chmod 0600 "$W/deploy/apps/auth/.env"
cat >"$W/deploy/apps/auth/docker-compose.yml" <<EOF
services:
  auth:
    image: $IMAGE
    user: "65532:65532"
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    env_file: [./.env]
    environment:
      - RESTORE_GUARD_DIR=/guard
    volumes:
      - auth_data:/data
      - auth_guard:/guard
      - ./app-roles.tsv:/etc/vps-auth/app-roles.tsv:ro
    read_only: true
    tmpfs:
      - /tmp:size=16m
    mem_limit: 128m
    pids_limit: 128
    healthcheck:
      test: ["CMD", "/app", "-healthcheck"]
      interval: 3s
      timeout: 3s
      retries: 20
volumes:
  auth_data:
  auth_guard:
EOF
python3 -I "$SCAFFOLD/docker/check-restore-guard.py" "$W/deploy" || die "check-restore-guard.py refused the reference compose file"
pass "check-restore-guard.py accepts the gateway with its guard volume"
dc up -d auth >/dev/null
wait_healthy
gw -check-config >/dev/null 2>&1 || { gw -check-config || true; die "the gateway's -check-config fails with its guard volume"; }
pass "the gateway is healthy and its -check-config passes; generation $(gen)"

# --- 2. a credential, then the backup ---------------------------------------
step "2. an authenticator, then the backup"
gw -totp-enroll "$ADMIN" >/dev/null || die "-totp-enroll failed"
pass "an authenticator is set up for $ADMIN"
RESTIC_PASSWORD=drill restic -q init -r "$W/restic" >/dev/null
cat >"$W/restic-config/config.env" <<'EOF'
KEEP_DAILY=7
EOF
cat >"$W/restic-config/services/auth.env" <<EOF
SERVICE_NAME=auth
RESTIC_REPOSITORY=$W/restic
RESTIC_PASSWORD=drill
DB_NAME=
BACKUP_PATHS=$VOLS
EOF
chmod 0600 "$W/restic-config/services/auth.env"
# BACKUP_PATHS names the whole volumes directory, as a careless service
# file might: the guard must still be left out.
export BACKUP_CONFIG_DIR=$W/restic-config BACKUP_STAMP_DIR=$W/stamps SQLITE_STAGING_DIR=$W/sqlite-stage
bash "$SCAFFOLD/ansible/roles/backup/files/backup.sh" >"$W/backup.log" 2>&1 || { tail -20 "$W/backup.log"; die "backup.sh failed"; }
listing=$(RESTIC_PASSWORD=drill restic -r "$W/restic" ls latest)
grep -q '/deploy_auth_data/_data/auth.db$' <<<"$listing" || grep -q 'sqlite-stage/auth/.*auth.db$' <<<"$listing" \
  || die "the snapshot holds no gateway database"
! grep -q '_guard' <<<"$listing" || die "the snapshot holds a guard path: $(grep '_guard' <<<"$listing" | head -3)"
pass "the backup holds the gateway's database and nothing of deploy_auth_guard"
# Restore only the gateway's volume from here on.
sed -i "s#^BACKUP_PATHS=.*#BACKUP_PATHS=$VOLS/deploy_auth_data/_data#" "$W/restic-config/services/auth.env"
bash "$SCAFFOLD/ansible/roles/backup/files/backup.sh" >>"$W/backup.log" 2>&1 || die "the second backup.sh failed"

# --- 3. the removal after the backup ----------------------------------------
step "3. the authenticator is removed after the backup"
gw -totp-remove "$ADMIN" >/dev/null || die "-totp-remove failed"
gw -check-revocations >"$W/check-0.txt" 2>&1 || { cat "$W/check-0.txt"; die "-check-revocations fails before any restore"; }
pass "the removal is recorded and holds; generation $(gen)"

# --- 4. the scratch restore leaves the gateway alone -----------------------
step "4. the scratch restore (restore-drill.sh)"
before_start=$(started_at) before_gen=$(gen)
DRILL_STATE_DIR=$W/drill-state DRILL_MIN_FREE_MB=1 \
  bash "$SCAFFOLD/ansible/roles/backup/files/restore-drill.sh" --max-rpo-seconds 0 >"$W/restore-drill.log" 2>&1 \
  || { tail -20 "$W/restore-drill.log"; die "restore-drill.sh failed"; }
[[ $(started_at) == "$before_start" ]] || die "the scratch restore restarted the gateway"
# The whole log is read first: under pipefail, grep -q leaving early could
# end docker by SIGPIPE and turn a match into a pass.
dc logs --no-color auth >"$W/auth-after-drill.log" 2>/dev/null || die "could not read the gateway's log after the scratch restore"
! grep -q 'restore: the database has been restored' "$W/auth-after-drill.log" || die "the gateway found a restore after the scratch restore"
pass "the scratch restore did not stop, mark or restart the gateway (generation $before_gen -> $(gen))"

# --- 5. same-host restore --------------------------------------------------
step "5. the same-host restore (restore.sh --service auth)"
# The drill's folder is not a release of a server's repository, so it has no
# manifest to compare it with.
export RESTORE_DEPLOY_DIR=$W/deploy RESTORE_DEPLOY_LOCK=$W/deploy.lock RESTORE_VERIFY=true
RESTORE_NO_CONFIRM=true bash "$SCAFFOLD/ansible/roles/backup/files/restore.sh" --service auth >"$W/restore-same.log" 2>&1 \
  || { tail -30 "$W/restore-same.log"; die "restore.sh --service auth failed"; }
grep -q 'stop auth\|Stopping the sign-in gateway' "$W/restore-same.log" || die "restore.sh did not stop the gateway"
grep -q 'after-restore' "$W/restore-same.log" || die "restore.sh did not run -after-restore"
wait_healthy
dc logs --no-color auth >"$W/gateway-same.log" 2>&1
grep -q 'restore: the database has been restored' "$W/gateway-same.log" || die "the gateway did not find the restore"
grep -q 'restore: the gateway has signed everyone out and repeated the recorded removals' "$W/gateway-same.log" \
  || die "the gateway did not report repeating the removals"
gw -check-revocations >"$W/check-same.txt" 2>&1 || { cat "$W/check-same.txt"; die "-check-revocations fails after the same-host restore"; }
pass "after the same-host restore the gateway signed everyone out, repeated the removal, and -check-revocations passes"
sed 's/^/  /' "$W/check-same.txt"

# --- 6. the log export ships ledger/ only -----------------------------------
step "6. the log export"
install -d -m 0700 "$W/fakebin" "$W/export-state"
printf '#!/bin/sh\nexit 1\n' >"$W/fakebin/python3"; chmod 0755 "$W/fakebin/python3"
: >"$W/log-export.env"
# The whole guard volume is named, as a careless setting might: generation
# must still stay behind. The upload is made to fail, so the archive is kept.
PATH=$W/fakebin:$PATH LOG_EXPORT_ENV=$W/log-export.env LOG_EXPORT_S3_URI=s3://drill-no-bucket \
  VPS_DRILL_MARKER=$W/no-marker VPS_CONTAINER_LOGS=$W/no-saver STATE_DIR=$W/export-state \
  EXTRA_PATHS="$VOLS/deploy_auth_guard/_data/ledger:$VOLS/deploy_auth_guard/_data" \
  bash "$SCAFFOLD/ansible/roles/log-export/files/log-export.sh" >"$W/log-export.log" 2>&1 || true
archive=$(find "$W/export-state/pending" -name 'logs-*.tar.zst' | sort | tail -n 1)
[[ -n $archive ]] || { tail -20 "$W/log-export.log"; die "log-export.sh made no archive"; }
members=$(tar --zstd -tf "$archive")
grep -q 'deploy_auth_guard/_data/ledger/revocations.jsonl$' <<<"$members" || die "the archive holds no ledger"
others=$(grep '_guard/_data/.' <<<"$members" | grep -v '_guard/_data/ledger/' || true)
[[ -z $others ]] || die "the archive holds a file of the guard outside its ledger folder: $others"
pass "the archive holds ledger/revocations.jsonl and nothing else of the guard"

# --- 7. a host rebuild -----------------------------------------------------
step "7. a host rebuild"
dc down -v >/dev/null 2>&1
[[ ! -e $VOLS/deploy_auth_guard ]] || die "the guard volume survived down -v"
dc up -d auth >/dev/null
wait_healthy
pass "a fresh gateway started on empty volumes, as the first deploy of a rebuilt host does (generation $(gen))"
# The ledger, extracted from the archive as scaffold restore.sh does.
x=$(mktemp -d)
tar --zstd -xf "$archive" -C "$x" "./files$VOLS/deploy_auth_guard/_data/ledger/revocations.jsonl" 2>/dev/null \
  || tar --zstd -xf "$archive" -C "$x" "files$VOLS/deploy_auth_guard/_data/ledger/revocations.jsonl"
install -d -m 0700 "$W/ledgers/deploy_auth_guard"
install -m 0600 "$(find "$x" -name revocations.jsonl)" "$W/ledgers/deploy_auth_guard/revocations.jsonl"
rm -rf "$x"
# A link planted where the ledger goes, as a compromised gateway could plant
# one: the copy must replace it from inside the container, and nothing on the
# host may be written through it (review H2).
install -d -m 0755 /root/drill/victim
dc stop auth >/dev/null 2>&1
rm -rf "$VOLS/deploy_auth_guard/_data/ledger"
ln -s /root/drill/victim "$VOLS/deploy_auth_guard/_data/ledger"
RESTORE_NO_CONFIRM=true bash "$SCAFFOLD/ansible/roles/backup/files/restore.sh" --service auth \
  --gateway-ledger-dir "$W/ledgers" >"$W/restore-rebuild.log" 2>&1 \
  || { tail -30 "$W/restore-rebuild.log"; die "restore.sh --gateway-ledger-dir failed"; }
cmp -s "$W/ledgers/deploy_auth_guard/revocations.jsonl" "$VOLS/deploy_auth_guard/_data/ledger/revocations.jsonl" \
  || grep -q 'Ledger installed' "$W/restore-rebuild.log" || die "the ledger was not installed"
[[ -z $(ls -A /root/drill/victim) && $(stat -c '%u %a' /root/drill/victim) == "0 755" ]] \
  || die "the planted ledger link let something write on the host: $(ls -la /root/drill/victim)"
[[ -d $VOLS/deploy_auth_guard/_data/ledger && ! -L $VOLS/deploy_auth_guard/_data/ledger ]] \
  || die "the planted ledger link was not replaced"
[[ $(stat -c '%u %a' "$VOLS/deploy_auth_guard/_data/ledger/revocations.jsonl") == "65532 600" ]] \
  || die "the ledger copy is not owned by 65532 with mode 600"
pass "the ledger copy replaced a planted link from inside the container (65532, 600); the host target is untouched"
wait_healthy
dc logs --no-color auth >"$W/gateway-rebuild.log" 2>&1
grep -q 'restore: the database has been restored' "$W/gateway-rebuild.log" || die "the rebuilt gateway did not find the restore"
grep -q 'repeated the recorded removals' "$W/gateway-rebuild.log" || die "the rebuilt gateway did not report repeating the removals"
gw -check-revocations >"$W/check-rebuild.txt" 2>&1 || { cat "$W/check-rebuild.txt"; die "-check-revocations fails after the rebuild"; }
sed 's/^/  /' "$W/check-rebuild.txt"
reach=$(grep -m1 'record of removals holds' "$W/check-rebuild.txt" || echo "the ledger's reach was not reported")
pass "after the rebuild the gateway repeated the removal from the exported ledger, and -check-revocations passes"

# --- 8. a ledger copy with a line it did not seal: the urgent alert (L5) ---
step "8. a rebuild with a ledger copy that holds a line the gateway did not seal"
# The gateway refuses a line it did not seal, so the record has a gap and
# -check-revocations fails after the start. restore.sh must not exit 0. It
# must send one urgent alert that gives the finishing command, and leave the
# gateway serving (the owner's decision, 7 December 2026). Once an
# administrator accepts the gap, the check passes.
dc down -v >/dev/null 2>&1
dc up -d auth >/dev/null
wait_healthy
printf '{"l":"forged","n":1,"g":1,"t":%s,"k":"passkey","a":["x"]}\n' "$(date +%s)" >>"$W/ledgers/deploy_auth_guard/revocations.jsonl"
# shellcheck disable=SC2016  # the $1, $2 and $3 belong to the stand-in
printf '#!/bin/sh\nprintf "%%s\\t%%s\\t%%s\\n" "$1" "$3" "$2" >> %s\n' "$W/alerts.log" >"$W/fakebin/vps-notify"
chmod 0755 "$W/fakebin/vps-notify"; : >"$W/alerts.log"
rc=0
BACKUP_NOTIFY=$W/fakebin/vps-notify RESTORE_NO_CONFIRM=true GATEWAY_HEALTH_WAIT=90 \
  bash "$SCAFFOLD/ansible/roles/backup/files/restore.sh" --service auth \
  --gateway-ledger-dir "$W/ledgers" >"$W/restore-rotated.log" 2>&1 || rc=$?
[[ $rc -ne 0 ]] || { tail -20 "$W/restore-rotated.log"; die "restore.sh passed although the ledger copy holds a forged line"; }
[[ $(grep -c . "$W/alerts.log") == 1 && $(cut -f2 "$W/alerts.log") == urgent ]] \
  || die "restore.sh did not send exactly one urgent alert: $(cat "$W/alerts.log")"
grep -Eq -- "-(accept-record-gap|check-revocations)" "$W/alerts.log" || die "the alert does not give the finishing command"
state=$(docker inspect -f '{{.State.Status}}' "$(dc ps -aq auth)" 2>/dev/null || echo gone)
[[ $state == running ]] || die "the gateway was not left running: $state"
pass "with a forged ledger line, restore.sh failed after the start, sent one urgent alert, and left the gateway serving"
sed 's/^/  alert: /' "$W/alerts.log" | cut -c1-400
if [[ $rc -eq 93 ]]; then
  gw -accept-record-gap >"$W/accept.txt" 2>&1 || { cat "$W/accept.txt"; die "-accept-record-gap failed"; }
  gw -check-revocations >"$W/check-accepted.txt" 2>&1 || { cat "$W/check-accepted.txt"; die "-check-revocations fails although the gap was accepted"; }
  pass "once the gap is accepted, -check-revocations passes"
fi

dc down -v >/dev/null 2>&1 || true
echo "a restored gateway revived nothing, same host and rebuilt; a failed check alerts and keeps serving; ${reach}"
