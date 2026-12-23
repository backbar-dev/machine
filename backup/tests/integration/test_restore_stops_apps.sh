#!/usr/bin/env bash
# =============================================================================
# test_restore_stops_apps.sh — A restore stops every app that uses its files
# =============================================================================
#
# restore.sh stops every container that uses a folder before it restores the
# folder, whatever kind of container it is, and starts again only what was
# running. This runs restore.sh and the pinned restic against real containers.
#
# Run as root on Linux, with Docker and restic on the PATH:
#
#   sudo env PATH="$PATH" bash backup/tests/integration/test_restore_stops_apps.sh
#
# Every container and volume it makes is named bbrs, and is removed at the end.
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
  docker volume ls -q --filter label=bbrs | xargs -r docker volume rm > /dev/null
}
trap cleanup EXIT
cleanup

# volume NAME: a volume, and the path of its files on this server.
volume() { docker volume create --label bbrs "bbrs_$1" > /dev/null; echo "$VOLUMES/bbrs_$1/_data"; }
WORK="$(volume work)" DATA="$(volume data)"
volume other > /dev/null
REPO="$WORK/repo"
export RESTIC_PASSWORD=bbrs BACKUP_CONFIG_DIR="$WORK/etc" RESTIC_CACHE_DIR="$WORK/cache"
export SQLITE_STAGING_DIR="$WORK/sqlite" RESTORE_UNFINISHED_DIR="$WORK/unfinished" RESTORE_DEPLOY_DIR="$WORK/deploy"
export RESTORE_DEPLOY_LOCK="$WORK/deploy.lock" BACKUP_LOCK="$WORK/backup.lock" RESTORE_NO_CONFIRM=true
mkdir -p "$WORK/etc/services" "$WORK/deploy" "$WORK/bin"
: > "$WORK/etc/config.env"
restic init -q -r "$REPO"

# restic and docker as they are, with a place for a test to act: the script
# $WORK/hook runs before each restic restore, and $WORK/after after it.
# $WORK/stuck names a container that Docker does not stop. restore.sh sees
# only this test's containers, so that it stops no other on this computer.
real_restic="$(command -v restic)" real_docker="$(command -v docker)"
cat > "$WORK/bin/restic" <<SH
#!/bin/bash
[[ "\$1" == restore ]] || exec "$real_restic" "\$@"
"$real_docker" ps --filter label=bbrs --format '{{.Names}}' | sort > "$WORK/during"
[[ ! -e "$WORK/hook" ]] || . "$WORK/hook"
"$real_restic" "\$@"; rc=\$?
[[ ! -e "$WORK/after" ]] || . "$WORK/after"
exit \$rc
SH
cat > "$WORK/bin/docker" <<SH
#!/bin/bash
[[ "\$*" != "ps --quiet --no-trunc" ]] || exec "$real_docker" "\$@" --filter label=bbrs
if [[ "\$1" == stop && -e "$WORK/stuck" ]]; then
  stuck="\$("$real_docker" inspect -f '{{.Id}}' "\$(cat "$WORK/stuck")")"
  args=(); for a in "\$@"; do [[ "\$a" == "\$stuck" ]] || args+=("\$a"); done
  "$real_docker" "\${args[@]}"; exit 1
fi
exec "$real_docker" "\$@"
SH
# The deployed release, which has no sign-in gateway.
printf '#!/bin/bash\necho "{\\"services\\": {}}"\n' > "$WORK/bin/compose"
chmod +x "$WORK/bin/"*
export RESTORE_COMPOSE="$WORK/bin/compose"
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
restore() { rc=0; rm -f "$WORK/during"; "$RESTORE" --service "$1" > "$WORK/r.log" 2>&1 || rc=$?; }
said() { grep -qF -- "$1" "$WORK/r.log"; }
no_restic() { [[ $rc -ne 0 && ! -e "$WORK/during" ]]; }
# The command that an earlier restore's report gives.
start_as_told() { bash -c "$(sed -n 's/.*Start them with: //p' "$WORK/r.log")" > /dev/null; }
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
cat > "$WORK/hook" <<SH
"$real_docker" inspect -f '{{.HostConfig.RestartPolicy.Name}}' bbrs-reader bbrs-retry > "$WORK/policies"
SH
restore photos
rm -f "$WORK/hook"
check "the restore succeeds" same "$rc $(cat "$DATA/note.txt")" "0 saved"
check "only the container that does not use the folder runs during the restore" same "$(cat "$WORK/during")" bbrs-bystander
check "no restart policy can start one meanwhile" same "$(sort -u "$WORK/policies")" unless-stopped
for c in "${KEPT[@]}" once; do
  check "the report names bbrs-$c" grep -qE "Stopping every container.* bbrs-$c( |\$)" "$WORK/r.log"
done
check "each one is running again" all_running "${KEPT[@]}"
check "with the restart policy it had" same "$(policy reader) $(policy retry)" "always:0 on-failure:3"
check "the report says that the one-off container cannot be started again" said "'bbrs-once' was started with --rm"
check "one that was down stays down" no running down
check "the other container was never interrupted" same "$(started bystander)" "$since"

echo "--- A container that cannot be stopped"
echo live > "$DATA/note.txt"
echo bbrs-inside > "$WORK/stuck"
restore photos
rm -f "$WORK/stuck"
check "the restore is refused before restic starts" no_restic
check "the files are as they were" same "$(cat "$DATA/note.txt")" live
check "the report names the container" said "are running and use the folders to restore: bbrs-inside."
check "the others are running again" all_running "${KEPT[@]}"
check "with the restart policy they had" same "$(policy reader)" always:0

echo "--- A container that is started during the restore"
echo "\"$real_docker\" start bbrs-down > /dev/null" > "$WORK/after"
restore photos
rm -f "$WORK/after"
check "the restore fails" no same "$rc" 0
check "the report names the container" said "use the folders to restore: bbrs-down."
check "the report says which containers stay stopped" said "These containers stay stopped:"
docker stop bbrs-down > /dev/null

echo "--- After a restore that failed or was killed"
restore photos
check "the next run finishes" same "$rc" 0
check "it says that the last one did not" said "The last restore of 'photos' did not finish. Restore 'photos' again"
check "it leaves the containers down" no running app
start_as_told
check "the command that it prints starts them" all_running "${KEPT[@]}"
check "with the restart policy they had" same "$(policy reader)" always:0
restore photos
check "a restore after one that finished says nothing of it" no said "did not finish"
for signal in KILL TERM; do
  echo "kill -$signal \$PPID; exit 1" > "$WORK/hook"
  restore photos
  rm -f "$WORK/hook"
  check "SIG$signal: the restore stops" no same "$rc" 0
  check "SIG$signal: the apps stay stopped" no running app
  restore photos
  check "SIG$signal: the next run finishes" same "$rc" 0
  check "SIG$signal: it says that the last one did not" said "The last restore of 'photos' did not finish."
  start_as_told
  check "SIG$signal: the command that it prints starts the apps" all_running "${KEPT[@]}"
done

echo "--- Docker does not answer"
mv "$WORK/bin/docker" "$WORK/docker.saved"
printf '#!/bin/bash\nexit 1\n' > "$WORK/bin/docker"; chmod +x "$WORK/bin/docker"
restore photos
mv "$WORK/docker.saved" "$WORK/bin/docker"
check "the restore is refused before restic starts" no_restic
check "the report says why" said "Docker did not list the running containers"

echo "--- A link inside the volume, and a folder above the files that is a link"
docker rm -f "${KEPT[@]/#/bbrs-}" > /dev/null
rm -rf "$DATA/album"; ln -s /nowhere "$DATA/album"
restore photos
check "a link in the volume is replaced by the restored folder" same "$rc $(cat "$DATA/album/1.txt")" "0 photograph"
mkdir -p "$WORK/disk/files" "$WORK/srv"
echo saved > "$WORK/disk/files/a.txt"
ln -s "$WORK/disk" "$WORK/srv/app"
restic -q -r "$REPO" backup --tag linked-files "$WORK/srv/app/files"
service linked "$WORK/srv/app/files"
echo live > "$WORK/disk/files/a.txt"
run linked -v "$WORK/disk/files:/files" "${SLEEP[@]}"
since="$(started linked)"
# As a folder of the server's own, and as Docker's folder of volumes.
for folder in "$WORK/none" "$WORK/srv/app"; do
  export BACKUP_DOCKER_VOLUMES_DIR="$folder"
  restore linked
  check "the restore is refused before restic starts" no_restic
  check "the report names the link" said "$WORK/srv/app is a link"
done
check "the link is as it was" test -L "$WORK/srv/app"
check "the files are as they were" same "$(cat "$WORK/disk/files/a.txt")" live
check "the app was not interrupted" same "$(started linked)" "$since"
rm "$WORK/srv/app"; mkdir "$WORK/srv/app"
restore linked
check "once the link is gone the restore succeeds" same "$rc $(cat "$WORK/srv/app/files/a.txt")" "0 saved"

echo
echo "$PASS passed, $FAIL failed"
[[ $FAIL -eq 0 ]]
