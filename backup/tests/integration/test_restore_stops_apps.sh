#!/usr/bin/env bash
# =============================================================================
# test_restore_stops_apps.sh — A restore stops every app that uses its files
# =============================================================================
#
# restore.sh reads the snapshot into a private folder, then stops every
# container that uses the files, whatever kind of container it is, moves the
# files into place, and starts again only what was running. A restore that was
# killed is repeated from the same snapshot, or given up. An app
# of a new server is then backed up, drilled and restored. This runs
# restore.sh and the pinned restic against real containers.
#
# Run as root on Linux, with Docker and restic on the PATH:
#
#   sudo env PATH="$PATH" bash backup/tests/integration/test_restore_stops_apps.sh
#
# Every container, volume and folder it makes is named bbrs, and is removed at
# the end.
# =============================================================================

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
RESTORE="$REPO_ROOT/ansible/roles/backup/files/restore.sh"
IMAGE="busybox:1.38.0"
VOLUMES=/var/lib/docker/volumes
[[ "$(id -u)" == 0 ]] || { echo "Run this test as root." >&2; exit 2; }
python3 -I "$REPO_ROOT/scripts/ci-pull-image.py" "$IMAGE"

cleanup() {
  docker ps -aq --filter label=bbrs | xargs -r docker rm -f > /dev/null
  docker network ls -q --filter label=bbrs | xargs -r docker network rm > /dev/null
  docker volume ls -q --filter label=bbrs | xargs -r docker volume rm > /dev/null
  rm -rf -- "${OUT:?}"
}
OUT="$(mktemp -d /var/lib/bbrs.XXXXXX)"  # folders that are in no volume
trap cleanup EXIT
cleanup
mkdir -m 0755 "$OUT"

# volume NAME: a volume, and the path of its files on this server.
volume() { docker volume create --label bbrs "bbrs_$1" > /dev/null; echo "$VOLUMES/bbrs_$1/_data"; }
WORK="$(volume work)" DATA="$(volume data)"
volume other > /dev/null
REPO="$WORK/repo"
export RESTIC_PASSWORD=bbrs BACKUP_CONFIG_DIR="$WORK/etc" RESTIC_CACHE_DIR="$WORK/cache"
export SQLITE_STAGING_DIR="$WORK/sqlite" RESTORE_UNFINISHED_DIR="$WORK/unfinished" RESTORE_DEPLOY_DIR="$WORK/deploy"
export RESTORE_STAGING_DIR="$WORK/staging" RESTORE_FILES_HELPER="$WORK/bin/helper.py"
export RESTORE_ENGINE_JOURNAL="$WORK/journal" RESTORE_FOLDER_NOTES="$WORK/folder-notes"
export RESTORE_DEPLOY_LOCK="$WORK/deploy.lock" BACKUP_LOCK="$WORK/backup.lock" RESTORE_NO_CONFIRM=true
mkdir -p "$WORK/etc/services" "$WORK/deploy" "$WORK/bin"
: > "$WORK/etc/config.env"
restic init -q -r "$REPO"

# restic, docker and restore-files.py as they are, except that $WORK/kill holds
# a signal and a number: restore.sh gets the signal when that many files and
# folders have been moved. restore.sh sees only this test's containers, so
# that it stops no other on this computer.
real_restic="$(command -v restic)" real_docker="$(command -v docker)"
cat > "$WORK/bin/restic" <<SH
#!/bin/bash
[[ ! -e "$WORK/no-repository" ]] || { echo "Fatal: unable to open the repository" >&2; exit 1; }
[[ "\$1" != restore ]] || "$real_docker" ps --filter label=bbrs --format '{{.Names}}' | sort > "$WORK/reading"
exec "$real_restic" "\$@"
SH
cat > "$WORK/bin/helper.py" <<PY
import os, runpy, signal, subprocess, sys
work, real = "$WORK", "$REPO_ROOT/ansible/roles/backup/files/restore-files.py"
if sys.argv[1] == "place":
    with open(f"{work}/during", "w") as f:
        subprocess.run("'$real_docker' ps --filter label=bbrs --format '{{.Names}}' | sort", shell=True, stdout=f, check=True)
    if os.path.exists(f"{work}/kill"):
        sig, left = open(f"{work}/kill").read().split()
        left, rename = int(left), os.rename
        def counted(*a, **k):
            global left
            if left == 0:
                os.kill(int(open(f"{work}/pid").read()), getattr(signal, "SIG" + sig))
                os.kill(os.getpid(), signal.SIGKILL)
            left -= 1
            rename(*a, **k)
        os.rename = counted
runpy.run_path(real, run_name="__main__")
PY
cat > "$WORK/bin/docker" <<SH
#!/bin/bash
[[ "\$*" != "ps --quiet --no-trunc" && "\$*" != "ps --all --quiet --no-trunc" ]] || exec "$real_docker" "\$@" --filter label=bbrs
exec "$real_docker" "\$@"
SH
# The deployed release, which has no sign-in gateway.
printf '#!/bin/bash\necho "{\\"services\\": {}}"\n' > "$WORK/bin/compose"
printf '#!/bin/bash\nshift; exec "$@"\n' > "$WORK/bin/launcher"
chmod +x "$WORK/bin/"*
export RESTORE_COMPOSE="$WORK/bin/compose" RESTORE_LAUNCHER="$WORK/bin/launcher"
export PATH="$WORK/bin:$PATH"

service() {  # service NAME PATHS
  printf 'RESTIC_REPOSITORY=%s\nRESTIC_PASSWORD=bbrs\nSERVICE_NAME=%s\nBACKUP_PATHS=%s\n' "$REPO" "$1" "$2" > "$WORK/etc/services/$1.env"
}
# run NAME ARGS...: a running container named bbrs-NAME.
run() { docker run --pull=never -d --label bbrs --name "bbrs-$1" --stop-timeout 1 "${@:2}" > /dev/null; }
running() { [[ "$(docker inspect -f '{{.State.Running}}' "bbrs-$1" 2> /dev/null)" == true ]]; }
all_running() { local c; for c in "$@"; do running "$c" || return 1; done; }
policy() { docker inspect -f '{{.HostConfig.RestartPolicy.Name}}:{{.HostConfig.RestartPolicy.MaximumRetryCount}}' "bbrs-$1"; }
started() { docker inspect -f '{{.State.StartedAt}}' "bbrs-$1"; }
# restore NAME ARGS...: $WORK/pid holds the process that a test can stop.
restore() {
  rc=0; rm -f "$WORK/during" "$WORK/reading"
  # shellcheck disable=SC2016  # expanded by the inner shell
  bash -c 'echo $$ > "$1/pid"; shift; exec "$@"' - "$WORK" "$RESTORE" --service "$@" > "$WORK/r.log" 2>&1 || rc=$?
}
record() { sed -n "s/^$2\t//p" "$WORK/unfinished/$1" 2> /dev/null; }  # record NAME WORD
clean() { [[ ! -e "$WORK/unfinished/$1" && ! -e "$WORK/staging" ]]; }  # no record, no private folder
latest() { restic -r "$REPO" snapshots --tag "$1-files" --json | python3 -c 'import json, sys; print(json.load(sys.stdin)[-1]["id"])'; }
said() { grep -qF -- "$1" "$WORK/r.log"; }
SLEEP=("$IMAGE" sleep 100000)

set +e
PASS=0 FAIL=0
check() {
  local what="$1"; shift
  if "$@"; then echo "[PASS] $what"; PASS=$((PASS + 1)); return; fi
  echo "[FAIL] $what"; FAIL=$((FAIL + 1)); tail -n 6 "$WORK/r.log" 2> /dev/null | sed 's/^/    /'
}
same() { [[ "$1" == "$2" ]]; }
no() { ! "$@"; }

mkdir -p "$DATA/album"
echo photograph > "$DATA/album/1.txt"
echo saved > "$DATA/note.txt"
chown -R 65532:65532 "$DATA"
restic -q -r "$REPO" backup --tag photos-files "$DATA"
service photos "$DATA"

echo "--- Every kind of container that uses the folder is stopped, and no other"
run app -v bbrs_data:/data "${SLEEP[@]}"
run reader --restart always -v bbrs_data:/data:ro "${SLEEP[@]}"
run retry --restart on-failure:3 --label com.docker.compose.project=another -v bbrs_data:/data "${SLEEP[@]}"
run once --rm -v bbrs_data:/data "${SLEEP[@]}"
run inside -v "$DATA/album:/album:ro" "${SLEEP[@]}"
run above -v "$VOLUMES/bbrs_data:/all:ro" "${SLEEP[@]}"
run shares --network container:bbrs-app --volumes-from bbrs-app "${SLEEP[@]}"
run down -v bbrs_data:/data "${SLEEP[@]}"; docker stop bbrs-down > /dev/null
run bystander -v bbrs_other:/data "${SLEEP[@]}"
KEPT=(app reader retry inside above shares)
since="$(started bystander)"
rm -f "$DATA/note.txt"
restore photos
check "the restore succeeds" same "$rc $(cat "$DATA/note.txt")" "0 saved"
check "every container runs while the snapshot is read" grep -qx bbrs-app "$WORK/reading"
check "only the container that does not use the folder runs while the files are moved" same "$(cat "$WORK/during")" bbrs-bystander
check "no record and no private folder is left" clean photos
for c in "${KEPT[@]}" once; do
  check "the report names bbrs-$c" grep -qE "The restore now stops every container.* bbrs-$c( |\$)" "$WORK/r.log"
done
check "each one is running again" all_running "${KEPT[@]}"
check "with the restart policy it had" same "$(policy reader) $(policy retry)" "always:0 on-failure:3"
check "the report says that the one-off container cannot be started again" said "'bbrs-once' was started with --rm"
check "one that was down stays down" no running down
check "the other container was never interrupted" same "$(started bystander)" "$since"

echo "--- A restore that is killed"
live() {  # newer files, and a newer backup of them
  echo live > "$DATA/note.txt"; echo live > "$DATA/album/1.txt"; echo kept > "$DATA/new.txt"
}
live
echo "KILL 1" > "$WORK/kill"
restore photos
rm "$WORK/kill"
check "the restore stops" no same "$rc" 0
check "the apps stay stopped" no running app
check "the record names the apps" same "$(record photos app | grep -c .)" "${#KEPT[@]}"
pinned="$(record photos snapshot)"
live
restic -q -r "$REPO" backup --tag photos-files "$DATA"
restore photos
check "the next run finishes, with the same snapshot" said "uses the same snapshot, $pinned"
check "the files are the snapshot's" same "$rc $(cat "$DATA/note.txt")" "0 saved"
check "the apps are running again" all_running "${KEPT[@]}"
check "a file that the snapshot lacks is kept" same "$(cat "$DATA/new.txt")" kept
check "no record and no private folder is left" clean photos

echo "--- A restore that is given up"
echo "KILL 1" > "$WORK/kill"
restore photos
rm "$WORK/kill"
check "the killed restore leaves its private folder" test -d "$WORK/staging"
before="$(cd "$DATA" && find . -type f -exec cksum {} + | sort)"
restore photos --give-up --dry-run
check "the dry run of --give-up changes nothing" same "$rc $(record photos state) $(ls -d "$WORK/staging")" "0 changing $WORK/staging"
touch "$WORK/no-repository"
restore photos
rm "$WORK/no-repository"
check "a repeat that cannot read the repository does not say that nothing was restored" said "The backup repository could not be read. Nothing more has been restored."
restore photos --give-up
check "the restore is given up" same "$rc" 0
check "the report says that both go on" said "The server deploys again, and 'photos' is backed up again."
check "the report says what state the files are in" said "Some files and databases may be from the snapshot"
check "the files are as they were left" same "$(cd "$DATA" && find . -type f -exec cksum {} + | sort)" "$before"
check "no record and no private folder is left" clean photos
check "the apps are not started" no running app
bash -c "$(sed -n 's/.*To start them, run: //p' "$WORK/r.log")" > /dev/null
check "the command that it prints starts them" all_running "${KEPT[@]}"
restore photos --give-up
check "a restore that finished cannot be given up" said "No restore of 'photos' is unfinished"

backup() { "$REPO_ROOT/ansible/roles/backup/files/backup.sh" --service "$1" > "$WORK/b.log" 2>&1; }
export BACKUP_STAMP_DIR="$WORK/stamps" BACKUP_ALERT_STATE_DIR="$WORK/alerts" DRILL_STATE_DIR="$WORK/drills" BACKUP_NOTIFY="$WORK/bin/notify"
# shellcheck disable=SC2016  # expanded by the script that it writes
printf '#!/bin/bash\nprintf "%%s\\n" "$1: $2" >> "%s/sent"\n' "$WORK" > "$WORK/bin/notify"; chmod +x "$WORK/bin/notify"
drill() { rc=0; "$REPO_ROOT/ansible/roles/backup/files/restore-drill.sh" --service "$1" > "$WORK/r.log" 2>&1 || rc=$?; }

echo "--- The starter app of a new server, with its own Compose file, settings and backup file"
# The files are Theatre's, from which a server repository is made, and those of
# Gas, as they are today. The folders of an app are apps/NAME.
SERVER="$WORK/server"
fetch() {  # fetch NAME: the files of a public repository
  mkdir -p "$WORK/from/$1"
  curl -fsSL --proto '=https' --retry 3 "https://codeload.github.com/backbar-dev/$1/tar.gz/refs/heads/main" | tar -xz -C "$WORK/from/$1" --strip-components=1
}
rand() { python3 -I -c 'import secrets; print(secrets.token_hex(32))'; }
stack() { (cd "$SERVER" && COMPOSE_PROJECT_NAME=deploy docker compose "$@"); }
labelled() { stack -f docker-compose.yml -f bbrs.json "$@"; }
new_server() {
  local app file key pub
  if [[ -n "$(docker ps -aq --filter label=com.docker.compose.project=deploy)$(docker volume ls -q --filter label=com.docker.compose.project=deploy)" ]]; then
    echo "This computer has a server's containers or volumes, so the test does not touch them."; return 1
  fi
  fetch theatre && fetch gas || return 1
  mv "$WORK/from/theatre" "$SERVER" && cp -a "$WORK/from/gas/deploy/apps/." "$SERVER/apps/" || return 1
  sed -i 's#ghcr.io/OWNER/REPO:#ghcr.io/backbar-dev/gas:#' "$SERVER/apps/starterapp/docker-compose.yml"
  rm -rf "$SERVER/scaffold" && mkdir "$SERVER/scaffold" && cp -a "$REPO_ROOT/." "$SERVER/scaffold" || return 1
  echo DOMAIN=server.example.org > "$SERVER/.env"
  for file in "$SERVER"/apps/*/docker-compose.yml; do
    app="$(basename "$(dirname "$file")")"
    grep -q "apps/$app/" "$SERVER/docker-compose.yml" || echo "  - apps/$app/docker-compose.yml" >> "$SERVER/docker-compose.yml"
    [[ ! -f "$SERVER/apps/$app/backup.env.example" ]] || mv "$SERVER/apps/$app/backup.env.example" "$SERVER/backup/services/$app.env.example"
    sed 's/CHANGE_ME/server/g; /=$/d' "$SERVER/apps/$app/.env.example" > "$SERVER/apps/$app/.env"
  done
  # The gateway's settings are those that a new server has (apps/auth/deploy.sh).
  image="$(sed -n 's/^ *image: *//p' "$SERVER/apps/auth/docker-compose.yml")"
  python3 -I "$REPO_ROOT/scripts/ci-pull-image.py" "$image" || return 1
  { read -r key; read -r pub; } < <(docker run --rm --label bbrs "$image" -gen-signing-key)
  echo "$pub" > "$SERVER/apps/auth/signing-keys.pub"
  printf '%s\n' ADMIN_EMAILS=admin@example.org EMAIL_BACKEND=smtp "EMAIL_FROM=Sign-in <signin@example.org>" SMTP_HOST=mail.example.org \
    COOKIE_DOMAIN=.server.example.org DEFAULT_REDIRECT=https://starterapp.server.example.org \
    "SESSION_SECRET=$(rand)" "DATA_ENCRYPTION_KEY=$(rand)" "AUTH_SIGNING_KEY=$key" > "$SERVER/apps/auth/.env"
  (cd "$SERVER" && bash scaffold/docker/render-caddy-routes.sh > /dev/null) || return 1
  chmod -R go+rX "$SERVER"
  stack config --format json | python3 -I -c '
import json, sys
c = json.load(sys.stdin)
print(json.dumps({k: {n: {"labels": {"bbrs": ""}} for n in c.get(k) or {}} for k in ("services", "volumes", "networks")}))' > "$WORK/bbrs.json" || return 1
  mv "$WORK/bbrs.json" "$SERVER/bbrs.json"
  while read -r image; do python3 -I "$REPO_ROOT/scripts/ci-pull-image.py" "$image" || return 1; done < <(stack config --images "${APPS[@]}")
  labelled up -d --wait --wait-timeout 180 "${APPS[@]}"
}
# databases PATHS EXCLUDED: each SQLite database there with its tables, and
# nothing about the rows, since a running app adds some.
databases() {
  python3 -I - "$1" "$2" <<'PY'
import os, sqlite3, sys
for top in sys.argv[1].split(":"):
    for root, _, files in os.walk(top):
        if any((root + "/").startswith(e + "/") for e in sys.argv[2].split(":") if e):
            continue
        for path in sorted(os.path.join(root, f) for f in files):
            with open(path, "rb") as f:
                if f.read(16) != b"SQLite format 3\0":
                    continue
            c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            print(path, *[r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")])
            c.close()
PY
}
healthy() {  # healthy APP: within two minutes, without a new start
  local end=$((SECONDS + 120))
  until [[ "$(docker inspect -f '{{.State.Status}} {{.State.Health.Status}}' "deploy-$1-1" 2> /dev/null)" == "running healthy" ]]; do
    [[ $SECONDS -lt $end ]] || return 1
    sleep 2
  done
}
APPS=(starterapp)
export RESTORE_DEPLOY_DIR="$SERVER" RESTORE_COMPOSE="docker compose -f docker-compose.yml -f bbrs.json" RESTORE_VERIFY=true
LIVE="$REPO_ROOT/ansible/roles/backup/files/sqlite-live.py"
new_server > "$WORK/r.log" 2>&1; rc=$?
check "the app starts" same "$rc" 0
[[ $rc -eq 0 ]] || { labelled logs --tail 10; APPS=(); }
for app in "${APPS[@]}"; do
  sed -e '/^RESTIC_/d' "$SERVER/backup/services/$app.env.example" > "$WORK/etc/services/$app.env"
  printf 'RESTIC_REPOSITORY=%s\nRESTIC_PASSWORD=bbrs\n' "$REPO" >> "$WORK/etc/services/$app.env"
  paths="$(sed -n 's/^BACKUP_PATHS=//p' "$WORK/etc/services/$app.env")" left_out="$(sed -n 's/^BACKUP_EXCLUDE=//p' "$WORK/etc/services/$app.env")"
  rm -f "$WORK/sent"; before="$(databases "$paths" "$left_out")"
  check "$app: the app has made its database" test -n "$before"
  check "$app: the backup succeeds" backup "$app"
  check "$app: and sends no alert" no test -e "$WORK/sent"
  cut -d ' ' -f 1 <<< "$before" | tr '\n' '\0' > "$WORK/names"
  check "$app: warn has nothing to say" same "$(python3 -I "$LIVE" warn "$VOLUMES" "$paths" "" "$WORK/names" 2>&1; echo $?)" 0
  restic -r "$REPO" ls --json --recursive "$(latest "$app")" > "$WORK/listing"
  check "$app: find leaves every file in its place" same "$(python3 -I "$LIVE" find "$VOLUMES" "$paths" "$SQLITE_STAGING_DIR/$app" "$app" "" < "$WORK/listing" 2>&1; echo $?)" 0
  drill "$app"
  check "$app: the drill passes" same "$rc $(grep -c "databases=$(wc -l <<< "$before") .*| PASS" "$WORK/r.log")" "0 1"
  while read -r path _; do rm -f -- "$path"{,-wal,-shm}; done <<< "$before"
  restore "$app"
  check "$app: the restore succeeds" same "$rc" 0
  check "$app: every database is back" same "$(databases "$paths" "$left_out")" "$before"
  check "$app: no database was kept aside" no grep -rq . <(find "$VOLUMES"/deploy_* -name '*.before-restore-*')
  check "$app: the app runs, and its health check passes" healthy "$app"
done

echo
echo "$PASS passed, $FAIL failed"
[[ $FAIL -eq 0 ]]
