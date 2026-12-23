#!/usr/bin/env bash
# =============================================================================
# test_restore_stops_apps.sh — A restore stops every app that uses its files
# =============================================================================
#
# restore.sh reads the snapshot into a private folder, then stops every
# container that uses the files, whatever kind of container it is, moves the
# files into place, and starts again only what was running. A restore that was
# killed is repeated from the same snapshot, or given up. This runs restore.sh
# and the pinned restic against real containers.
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
export RESTORE_STAGING_DIR="$WORK/staging" RESTORE_FILES_HELPER="$WORK/bin/helper.py"
export RESTORE_DEPLOY_LOCK="$WORK/deploy.lock" BACKUP_LOCK="$WORK/backup.lock" RESTORE_NO_CONFIRM=true
mkdir -p "$WORK/etc/services" "$WORK/deploy" "$WORK/bin"
: > "$WORK/etc/config.env"
restic init -q -r "$REPO"

# restic, docker and restore-files.py as they are, with a place for a test to
# act: the script $WORK/hook runs before the files are moved into place, and
# $WORK/after after it. $WORK/kill holds a signal and a number: restore.sh gets
# the signal when that many files and folders have been moved. $WORK/stuck
# names a container that Docker does not stop. restore.sh sees only this
# test's containers, so that it stops no other on this computer.
real_restic="$(command -v restic)" real_docker="$(command -v docker)"
cat > "$WORK/bin/restic" <<SH
#!/bin/bash
[[ "\$1" != restore ]] || "$real_docker" ps --filter label=bbrs --format '{{.Names}}' | sort > "$WORK/reading"
exec "$real_restic" "\$@"
SH
cat > "$WORK/bin/helper.py" <<PY
import os, runpy, signal, subprocess, sys
work, real = "$WORK", "$REPO_ROOT/ansible/roles/backup/files/restore-files.py"
def act(name):
    if os.path.exists(f"{work}/{name}"):
        subprocess.run(["bash", f"{work}/{name}"], check=True)
def stop(sig):
    os.kill(int(open(f"{work}/pid").read()), sig)
    os.kill(os.getpid(), signal.SIGKILL)
if sys.argv[1] == "place":
    with open(f"{work}/during", "w") as f:
        subprocess.run("'$real_docker' ps --filter label=bbrs --format '{{.Names}}' | sort", shell=True, stdout=f, check=True)
    act("hook")
    if os.path.exists(f"{work}/kill"):
        sig, left = open(f"{work}/kill").read().split()
        left, rename = int(left), os.rename
        def counted(*a, **k):
            global left
            if left == 0:
                stop(getattr(signal, "SIG" + sig))
            left -= 1
            rename(*a, **k)
        os.rename = counted
try:
    runpy.run_path(real, run_name="__main__")
finally:
    if sys.argv[1] == "place":
        act("after")
PY
cat > "$WORK/bin/docker" <<SH
#!/bin/bash
[[ "\$*" != "ps --quiet --no-trunc" ]] || exec "$real_docker" "\$@" --filter label=bbrs
[[ "\$1" != stop || ! -e "$WORK/kill-at-stop" ]] || { kill -KILL "\$(cat "$WORK/pid")"; exit 1; }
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
refused() { [[ $rc -ne 0 && ! -e "$WORK/during" ]] && clean "$1"; }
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
check "the restore is refused before a file is moved" refused photos
check "the files are as they were" same "$(cat "$DATA/note.txt")" live
check "the report names the container" said "are running and use the folders to restore: bbrs-inside."
check "the others are running again" all_running "${KEPT[@]}"

echo "--- A container that is started during the restore"
echo "\"$real_docker\" start bbrs-down > /dev/null" > "$WORK/after"
restore photos
rm -f "$WORK/after"
check "the restore fails" no same "$rc" 0
check "the report names the container" said "use the folders to restore: bbrs-down."
check "the report says which containers stay stopped" said "These containers stay stopped:"
restore photos
check "the next run finishes" same "$rc $(cat "$DATA/note.txt")" "0 saved"
check "it says that the last one did not" said "The last restore of 'photos' did not finish."
check "it starts what the last one stopped" all_running "${KEPT[@]}" down
docker stop bbrs-down > /dev/null
restore photos
check "a restore after one that finished says nothing of it" no said "did not finish"

echo "--- A restore that is killed, again and again"
saved="$(latest photos)"
live() {  # newer files, and a newer backup of them
  echo live > "$DATA/note.txt"; echo live > "$DATA/album/1.txt"; echo kept > "$DATA/new.txt"
}
for signal in KILL TERM; do
  live
  restic -q -r "$REPO" backup --tag photos-files "$DATA"
  for moved in 0 1 1; do
    echo "$signal $moved" > "$WORK/kill"
    restore photos
    check "SIG$signal after $moved: the restore stops" no same "$rc" 0
    check "SIG$signal after $moved: the apps stay stopped" no running app
    check "SIG$signal after $moved: the record names the apps" same "$(record photos app | grep -c .)" "${#KEPT[@]}"
    check "SIG$signal after $moved: and the same snapshot" same "$(record photos snapshot)" "${pinned:=$(record photos snapshot)}"
  done
  rm -f "$WORK/kill"
  live
  restic -q -r "$REPO" backup --tag photos-files "$DATA"
  restore photos
  check "SIG$signal: the next run finishes, with the same snapshot" said "uses the same snapshot, $pinned"
  check "SIG$signal: the apps are running again" all_running "${KEPT[@]}"
  check "SIG$signal: a file that the snapshot lacks is kept" same "$rc $(cat "$DATA/new.txt")" "0 kept"
  check "SIG$signal: no record and no private folder is left" clean photos
  pinned=""
done
touch "$WORK/kill-at-stop"
restore photos
rm "$WORK/kill-at-stop"
check "a restore that is killed before anything stops has a record" same "$(record photos state)" prepared
restore photos
check "and the next run finishes" same "$rc" 0

echo "--- The snapshot in the record is gone"
restic -q -r "$REPO" forget "$saved" "$(latest photos)" > /dev/null
rm "$DATA/new.txt"; echo older > "$DATA/note.txt"
restic -q -r "$REPO" backup --tag photos-files "$DATA"
other="$(latest photos)"
echo changed > "$DATA/album/1.txt"
restic -q -r "$REPO" backup --tag photos-files "$DATA"
echo "KILL 1" > "$WORK/kill"
restore photos
rm "$WORK/kill"
gone="$(latest photos)"
restic -q -r "$REPO" forget "$gone" > /dev/null
restore photos
check "the restore stops" no same "$rc" 0
check "the report says that the snapshot is gone" said "its snapshot $gone is no longer in the backup repository"
check "the record stays, and so do the stopped apps" same "$(record photos snapshot) $(running app || echo down)" "$gone down"
restore photos --component @files --snapshot "$other"
check "another snapshot can be chosen" same "$rc $(cat "$DATA/note.txt") $(cat "$DATA/album/1.txt")" "0 older live"
check "and the apps run again" all_running "${KEPT[@]}"

echo "--- A restore that is given up"
echo "KILL 1" > "$WORK/kill"
restore photos
rm "$WORK/kill"
check "the killed restore leaves its private folder" test -d "$WORK/staging"
before="$(cd "$DATA" && find . -type f -exec cksum {} + | sort)"
restore photos --give-up
check "the restore is given up" same "$rc" 0
check "the report says what state the files are in" said "Some files and databases can be from the snapshot"
check "the files are as they were left" same "$(cd "$DATA" && find . -type f -exec cksum {} + | sort)" "$before"
check "no record and no private folder is left" clean photos
check "the apps are not started" no running app
bash -c "$(sed -n 's/.*To start them, run: //p' "$WORK/r.log")" > /dev/null
check "the command that it prints starts them" all_running "${KEPT[@]}"
restore photos --give-up
check "a restore that finished cannot be given up" said "No restore of 'photos' is unfinished"

echo "--- Docker does not answer"
mv "$WORK/bin/docker" "$WORK/docker.saved"
printf '#!/bin/bash\nexit 1\n' > "$WORK/bin/docker"; chmod +x "$WORK/bin/docker"
restore photos
mv "$WORK/docker.saved" "$WORK/bin/docker"
check "the restore is refused before a file is moved" refused photos
check "the report says why" said "Docker did not list its volumes"

echo "--- A link inside the volume"
docker rm -f "${KEPT[@]/#/bbrs-}" bbrs-down > /dev/null
rm -rf "$DATA/album"; ln -s /nowhere "$DATA/album"
restore photos
check "the restored folder takes its place" same "$rc $(test -L "$DATA/album" || cat "$DATA/album/1.txt")" "0 live"

echo "--- A folder above the files that is a link"
mkdir -p "$WORK/disk/files" "$WORK/srv"
echo saved > "$WORK/disk/files/a.txt"
ln -s "$WORK/disk" "$WORK/srv/app"
restic -q -r "$REPO" backup --tag linked-files "$WORK/srv/app/files"
service linked "$WORK/srv/app/files"
run linked -v "$WORK/disk/files:/files" "${SLEEP[@]}"
echo live > "$WORK/disk/files/a.txt"
restore linked
check "a link that root made is followed" same "$rc $(cat "$WORK/disk/files/a.txt") $(readlink "$WORK/srv/app")" "0 saved $WORK/disk"
check "the app that uses the folder behind it is stopped" same "$(cat "$WORK/during")" bbrs-bystander
echo live > "$WORK/disk/files/a.txt"
since="$(started linked)"
chmod 0777 "$WORK/srv"
for args in "" --dry-run; do
  # shellcheck disable=SC2086  # no argument, or one
  restore linked $args
  check "${args:-a restore}: a link in a folder that others can change is refused" refused linked
  check "${args:-a restore}: the report names it" said "'$WORK/srv/app'"
done
check "the files are as they were" same "$(cat "$WORK/disk/files/a.txt")" live
check "the app was not interrupted" same "$(started linked)" "$since"

echo "--- Volumes that are mounted from elsewhere"
mkdir -p "$WORK/device"
docker volume create --label bbrs --opt type=none --opt o=bind --opt "device=$WORK/device" bbrs_device > /dev/null
run device -v bbrs_device:/data "${SLEEP[@]}"
echo saved > "$WORK/device/a.txt"
restic -q -r "$REPO" backup --tag device-files "$VOLUMES/bbrs_device/_data"
service device "$VOLUMES/bbrs_device/_data"
echo live > "$WORK/device/a.txt"
restore device
check "the app reads the restored files" same "$rc $(docker exec bbrs-device cat /data/a.txt)" "0 saved"
docker stop bbrs-device > /dev/null
check "nothing is left in the folder beneath the mount" same "$(ls -A "$VOLUMES/bbrs_device/_data")" ""
docker volume create --label bbrs --opt type=nfs --opt o=addr=192.0.2.1 --opt device=:/export bbrs_nfs > /dev/null
echo saved > "$VOLUMES/bbrs_nfs/_data/a.txt"
restic -q -r "$REPO" backup --tag nfs-files "$VOLUMES/bbrs_nfs/_data"
service nfs "$VOLUMES/bbrs_nfs/_data"
for args in "" --dry-run; do
  # shellcheck disable=SC2086  # no argument, or one
  restore nfs $args
  check "${args:-a restore}: a volume that restore.sh cannot write to is refused" refused nfs
  check "${args:-a restore}: the report names it" said "the volume 'bbrs_nfs'"
done

echo
echo "$PASS passed, $FAIL failed"
[[ $FAIL -eq 0 ]]
