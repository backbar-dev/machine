#!/usr/bin/env bash
# =============================================================================
# test_restore_stops_apps.sh — A restore stops every app that uses its files
# =============================================================================
#
# restore.sh reads the snapshot into a private folder, then stops every
# container that uses the files, whatever kind of container it is, moves the
# files into place, and starts again only what was running. A restore that was
# killed is repeated from the same snapshot, or given up. When a backup holds
# only a copy that the app makes of its database, the restored rows reach the
# database that the app opens. This runs restore.sh
# and the pinned restic against real containers.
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
mkdir -p "$WORK/etc/services" "$WORK/deploy" "$WORK/bin" "$WORK/py"
# A stop just before restore.sh gives a file or folder a certain name: a signal
# and the end of the name are in $WORK/stop-at-name.
cat > "$WORK/py/sitecustomize.py" <<PY
import os, signal
at, rename = "$WORK/stop-at-name", os.rename
def stopped(a, b, **k):
    if os.path.exists(at):
        sig, end = open(at).read().split()
        if os.fspath(b).endswith(end):
            os.unlink(at)
            os.kill(int(open("$WORK/pid").read()), getattr(signal, "SIG" + sig))
            if sig == "KILL":
                os._exit(9)
    rename(a, b, **k)
os.rename = stopped
PY
cat > "$WORK/bin/mv" <<SH
#!/bin/bash
if [[ -e "$WORK/stop-at-placed" ]] && grep -qx \$'state\\tplaced' "\${@: -2:1}" 2> /dev/null; then
  kill -"\$(cat "$WORK/stop-at-placed")" "\$(cat "$WORK/pid")"; rm "$WORK/stop-at-placed"; exit 1
fi
exec "$(command -v mv)" "\$@"
SH
export PYTHONPATH="$WORK/py"
: > "$WORK/etc/config.env"
restic init -q -r "$REPO"

# restic, docker and restore-files.py as they are, with a place for a test to
# act: the script $WORK/hook runs before the files are moved into place, and
# $WORK/after after it. $WORK/kill holds a signal and a number: restore.sh gets
# the signal when that many files and folders have been moved. $WORK/stuck
# names a container that Docker does not stop, $WORK/silent makes the first
# docker ps after a stop fail, and $WORK/listed names a container that Docker
# lists as running once more after it has stopped. restore.sh sees only this
# test's containers, so that it stops no other on this computer.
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
cat > "$WORK/bin/cp" <<SH
#!/bin/bash
[[ ! -e "$WORK/no-copy" ]] || exit 1
[[ ! -e "$WORK/stop-at-copy" ]] || kill -"\$(cat "$WORK/stop-at-copy")" "\$(cat "$WORK/pid")"
exec "$(command -v cp)" "\$@"
SH
cat > "$WORK/bin/docker" <<SH
#!/bin/bash
[[ "\$1" != stop || ! -e "$WORK/listed" ]] || mv "$WORK/listed" "$WORK/listed-once-more"
[[ "\$1" != stop || ! -e "$WORK/silent" ]] || mv "$WORK/silent" "$WORK/silent-once"
if [[ "\$*" == "ps --quiet --no-trunc" && -e "$WORK/silent-once" ]]; then
  rm "$WORK/silent-once"; echo "Cannot connect to the Docker daemon" >&2; exit 1
fi
if [[ "\$*" == "ps --quiet --no-trunc" && -e "$WORK/listed-once-more" ]]; then
  "$real_docker" "\$@" --filter label=bbrs
  "$real_docker" inspect -f '{{.Id}}' "\$(cat "$WORK/listed-once-more")"
  rm "$WORK/listed-once-more"; exit
fi
[[ "\$*" != "ps --quiet --no-trunc" && "\$*" != "ps --all --quiet --no-trunc" ]] || exec "$real_docker" "\$@" --filter label=bbrs
[[ "\$1" != stop || ! -e "$WORK/kill-at-stop" ]] || { kill -KILL "\$(cat "$WORK/pid")"; exit 1; }
[[ "\$1" != start || ! -e "$WORK/kill-at-start" ]] || { "$real_docker" "\$@"; kill -KILL "\$(cat "$WORK/pid")"; exit 1; }
[[ "\$1" != start || ! -e "$WORK/no-start" ]] || exit 1
if [[ "\$1" == stop && -e "$WORK/stuck" ]]; then
  stuck="\$("$real_docker" inspect -f '{{.Id}}' "\$(cat "$WORK/stuck")")"
  args=(); for a in "\$@"; do [[ "\$a" == "\$stuck" ]] || args+=("\$a"); done
  "$real_docker" "\${args[@]}"; exit 1
fi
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
  check "the report names bbrs-$c" grep -qE "The restore now stops every container.* bbrs-$c( |\$)" "$WORK/r.log"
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

echo "--- A container that Docker still lists after it has stopped"
echo bbrs-inside > "$WORK/listed"
restore photos
check "the restore succeeds" same "$rc $(cat "$DATA/note.txt")" "0 saved"
check "Docker listed the container once more" no ls "$WORK"/listed*
check "every container is running again" all_running "${KEPT[@]}"

echo "--- Docker does not answer once after the stop, and then still lists the container"
echo bbrs-inside > "$WORK/listed"
touch "$WORK/silent"
restore photos
check "the restore succeeds" same "$rc $(cat "$DATA/note.txt")" "0 saved"
check "Docker failed once and listed the container once more" no ls "$WORK"/listed* "$WORK"/silent*
check "every container is running again" all_running "${KEPT[@]}"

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

echo "--- A restore that is killed once everything is in place"
touch "$WORK/kill-at-start"
restore photos
rm "$WORK/kill-at-start"
check "the record says that the files are in place" same "$rc $(record photos state)" "137 placed"
echo since > "$DATA/note.txt"
restore photos --dry-run
check "the dry run says that only the containers are started" same "$rc $(grep -c DRY-RUN "$WORK/r.log") $(record photos state)" "0 1 placed"
restore photos
check "a repeat keeps what the app has saved since" same "$rc $(cat "$DATA/note.txt")" "0 since"
check "every app runs again" all_running "${KEPT[@]}"
check "no record and no private folder is left" clean photos

echo "--- The backup repository cannot be read"
touch "$WORK/no-repository"
for args in "" --dry-run; do
  # shellcheck disable=SC2086  # no argument, or one
  restore photos $args
  check "${args:-a restore}: it is refused" refused photos
  check "${args:-a restore}: the report says why, and holds no Python error" same "$(grep -c 'could not be read' "$WORK/r.log") $(grep -c Traceback "$WORK/r.log")" "1 0"
done
rm "$WORK/no-repository"

echo "--- A service that was removed, and names that begin with _ or ."
printf 'snapshot\t%s\nstate\tchanging\n' "$saved" > "$WORK/unfinished/removed"
restore removed
check "the report names --give-up for a service that was removed" same "$rc $(grep -c -- '--service removed --give-up' "$WORK/r.log")" "1 1"
printf 'snapshot\t%s\nstate\tchanging\n' "$saved" > "$WORK/unfinished/other"
restore removed --give-up
check "its restore can be given up" same "$rc $(ls "$WORK/unfinished")" "0 other"
check "the report promises no deploy while another restore is unfinished, and no backup of a removed service" \
  same "$(grep -c 'deploys again\|backed up again' "$WORK/r.log") $(grep -c "The last restore of 'other' did not finish." "$WORK/r.log")" "0 1"
touch "$WORK/no-start"
restore photos
check "nor does the report on a container that does not start ask for a deploy" \
  same "$rc $(grep -c 'could not be started again' "$WORK/r.log") $(grep -c 'Deploy the server again' "$WORK/r.log")" "1 1 0"
docker_start_all() { rm -f "$WORK/no-start"; docker start "${KEPT[@]/#/bbrs-}" > /dev/null; }
docker_start_all
restore other --give-up
check "the last one says that the server deploys again" said "The restore has been given up. The server deploys again."
touch "$WORK/no-start"
restore photos
docker_start_all
check "and then a deploy is what starts the container" said "Deploy the server again to start its apps (sudo vps-deploy)."
restic -q -r "$REPO" backup --tag _x-files "$DATA"
service _x "$DATA"
echo "KILL 1" > "$WORK/kill"
restore _x
rm "$WORK/kill"
check "a restore of _x is killed" same "$(record _x state)" changing
restore _x --give-up
check "and can be given up" same "$rc $(ls "$WORK/unfinished")" "0 "
docker start "${KEPT[@]/#/bbrs-}" > /dev/null
restic -q -r "$REPO" backup --tag .x-files "$DATA"
service .x "$DATA"
restore .x
check "a name that begins with a full stop is refused before anything is stopped" refused .x
rm "$WORK/etc/services/_x.env" "$WORK/etc/services/.x.env"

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
check "and names --give-up as the way to the latest one" said "To restore the latest snapshot, first run:"
check "it offers no choice, since a service with only files has none" no said "--list"
restore photos --give-up
bash -c "$(sed -n 's/.*To start them, run: //p' "$WORK/r.log")" > /dev/null
check "the snapshots that are left" same "$(latest photos)" "$other"
restore photos
check "another snapshot can then be restored" same "$rc $(cat "$DATA/note.txt") $(cat "$DATA/album/1.txt")" "0 older live"
check "and the apps run again" all_running "${KEPT[@]}"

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

echo "--- A container that runs for a moment during the restore"
visit() { echo "\"$real_docker\" run --pull=never --rm --label bbrs --name bbrs-visitor -v $1:/d $IMAGE true" > "$WORK/hook"; }
visit bbrs_other
restore photos
check "one that uses another volume is of no matter" same "$rc" 0
visit bbrs_data
restore photos
rm "$WORK/hook"
check "one that uses the folders makes the restore fail" no same "$rc" 0
check "the report names it" said "ran during the restore, and may have changed the folders: bbrs-visitor."
check "the record stays, and so do the stopped apps" same "$(record photos state) $(running app || echo down)" "changing down"

echo "--- An app that has run since the restore stopped"
docker start bbrs-app > /dev/null
echo newer > "$DATA/note.txt"
export RESTORE_NO_CONFIRM=false
restore photos < /dev/null
check "the repeat is refused" same "$rc $(cat "$DATA/note.txt") $(running app && echo up)" "1 newer up"
check "the report says why" said "These containers have run since the last restore stopped: bbrs-app. Anything that they have saved since then will be replaced."
restore photos <<< photos
export RESTORE_NO_CONFIRM=true
check "it goes on once a person has confirmed it" same "$rc $(cat "$DATA/note.txt")" "0 older"
check "and the apps run again" all_running "${KEPT[@]}"

echo "--- Folders that only the snapshot holds, or only the settings"
OTHER="$VOLUMES/bbrs_other/_data"
stage="$SQLITE_STAGING_DIR/moved"
mkdir -p "$stage$OTHER" "$stage$DATA"
echo older > "$DATA/note.txt"; echo older > "$OTHER/other.txt"
for f in "$OTHER" "$DATA"; do python3 -c 'import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); c.execute("CREATE TABLE t (x)"); c.commit()' "$stage$f/x.db"; done
restic -q -r "$REPO" backup --tag moved-files "$DATA" "$OTHER" "$stage"
rm -r "$stage"
service moved "$DATA"
now() { echo live > "$DATA/note.txt"; echo live > "$OTHER/other.txt"; }
now
since="$(started bystander)"
for args in --dry-run ""; do
  # shellcheck disable=SC2086  # no argument, or one
  restore moved $args
  check "${args:-a restore}: it names the folder that is not restored" said "The snapshot also holds folders that 'moved' does not back up now. They are not restored: $OTHER."
done
check "the other app keeps its files, and gets no database" same "$rc $(cat "$DATA/note.txt" "$OTHER/other.txt" | paste -sd ' ' -) $(ls "$OTHER")" "0 older live other.txt"
check "the app's own database is restored" test -f "$DATA/x.db"
check "the other app was not interrupted" same "$(started bystander)" "$since"
rm "$DATA/x.db"
service moved "$OUT/nowhere"
restore moved
check "a snapshot that holds none of the folders is refused" refused moved
check "the report says why" said "The snapshot holds none of the folders that 'moved' backs up now, so nothing has been restored."

# The snapshot holds the folder above, and not the one that is backed up now.
mkdir -p "$DATA/later"; echo live > "$DATA/later/a.txt"
service moved "$DATA/later"
now
for start in "" true; do
  RESTORE_START_DATABASES="$start" restore moved
  check "${start:+a rebuild: }a folder that is missing inside one that the snapshot holds is not taken for restored" refused moved
  check "${start:+a rebuild: }the report says why" said "The snapshot holds none of the folders that 'moved' backs up now, so nothing has been restored."
done
service moved "$DATA/album:$DATA/later"
echo changed > "$DATA/album/1.txt"
restore moved
check "with another folder beside it, it is a missing folder" same "$rc $(grep -cF "The snapshot does not hold these folders: $DATA/later. They keep" "$WORK/r.log") $(cat "$DATA/album/1.txt")" "1 1 changed"
restore moved --keep-missing-folders
check "and the other one is restored" same "$rc $(cat "$DATA/later/a.txt" "$DATA/note.txt" | paste -sd ' ' -) $(cat "$DATA/album/1.txt")" "0 live live live"
rm -r "$DATA/later"

service photos "$DATA:$OUT/nowhere"
now
restore photos
check "a folder that the server does not have either is named, and the restore goes on" same "$rc $(grep -c "they are empty on this server: $OUT/nowhere\." "$WORK/r.log")" "0 1"
service photos "$DATA:$OTHER"
missing="The snapshot does not hold these folders: $OTHER. They keep their present data, which may not fit the restored data."
now
since="$(started app)"
restore photos --dry-run
check "a dry run names the folder that the snapshot does not hold" same "$rc $(grep -cF "$missing" "$WORK/r.log")" "0 1"
restore photos
check "with nobody to confirm it, the restore is refused" refused photos
check "the report names the folder" said "$missing"
check "the report names the option" said "Nothing has been restored. To restore the rest, add --keep-missing-folders to this restore."
export RESTORE_NO_CONFIRM=false
restore photos < /dev/null
check "so it is when nothing can be typed" refused photos
check "the report names the option there too" said "add --keep-missing-folders"
restore photos <<< wrong
check "so it is when another name is typed" refused photos
check "no app was interrupted" same "$(started app)" "$since"
restore photos <<< photos
export RESTORE_NO_CONFIRM=true
check "the restore goes on once a person has confirmed it" same "$rc $(cat "$DATA/note.txt" "$OTHER/other.txt" | paste -sd ' ' -)" "0 older live"
now
RESTORE_START_DATABASES=true RESTORE_FOLDER_NOTES="$WORK/new/state/notes" restore photos
check "a rebuild does not ask" same "$rc $(cat "$DATA/note.txt")" "0 older"
check "it makes the folder for its notes on a new server" same "$(stat -c %a "$WORK/new/state") $(grep -cF "$missing" "$WORK/new/state/notes")" "700 1"
chmod 755 "$WORK/new/state"
RESTORE_START_DATABASES=true RESTORE_FOLDER_NOTES="$WORK/new/state/notes" restore photos
check "and leaves one that is there as it is" same "$rc $(stat -c %a "$WORK/new/state")" "0 755"
now
service moved "$OUT/nowhere"
RESTORE_START_DATABASES=true restore moved --service photos
check "a rebuild restores the other services, and fails" same "$rc $(cat "$DATA/note.txt") $(record moved state)" "1 older "
check "it names the service that was not restored" same "$(sed -n '/failed to restore/,$p' "$WORK/r.log" | grep -c '  - ')" 1
check "it says so at its end" grep -qF -- "  - moved" "$WORK/r.log"
check "its end names the folders of each service again" same \
  "$(sed -n '/are backed up now differ:/,$p' "$WORK/r.log" | grep -oF -e "They are not restored: $DATA; $OTHER." -e "none of the folders that 'moved' backs up now" -e "$missing" | paste -sd '|' -)" \
  "They are not restored: $DATA; $OTHER.|none of the folders that 'moved' backs up now|$missing"
check "they are kept for the last lines of the rebuild" same "$(wc -l < "$WORK/folder-notes")" 3
# The settings hold the old folder again, and the rebuild is repeated.
service moved "$OTHER"
service photos "$DATA"
echo live > "$OTHER/other.txt"
docker stop bbrs-bystander > /dev/null
RESTORE_START_DATABASES=true restore moved --service photos
check "the repeat restores every service, and each has the data of its snapshot" same \
  "$rc $(cat "$DATA/note.txt" "$OTHER/other.txt" | paste -sd ' ' -) $(clean moved && clean photos && echo clean)" "0 older older clean"
check "only what is still different is named" same "$(cat "$WORK/folder-notes")" "[moved] The snapshot also holds folders that 'moved' does not back up now. They are not restored: $DATA."
docker start bbrs-bystander > /dev/null
rm -f "$OTHER/x.db"
service photos "$DATA:$OTHER"
now
echo "KILL 0" > "$WORK/kill"
restore photos --keep-missing-folders
rm "$WORK/kill"
check "the option is enough, and the record holds the folders of this restore" same "$(record photos folder)" "$DATA"
service photos "$OTHER:$DATA:$SQLITE_STAGING_DIR"
restore photos
check "the repeat restores the same folders, and does not ask again" same "$rc $(cat "$DATA/note.txt") $(grep -c 'does not hold these' "$WORK/r.log")" "0 older 0"
check "and the apps run again" all_running "${KEPT[@]}"
service photos "$DATA"

# A database that the settings name itself is in the snapshot as a copy only.
stage="$SQLITE_STAGING_DIR/single"
mkdir -p "$stage$DATA"
python3 -c 'import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); c.execute("CREATE TABLE t (x)"); c.commit()' "$stage$DATA/one.db"
restic -q -r "$REPO" backup --tag single-files "$stage"
rm -r "$stage"
service single "$DATA/one.db"
restore single
check "a database that the settings name is restored" same "$rc $(test -f "$DATA/one.db" && echo there)" "0 there"
check "the apps that use it are stopped, and not one that uses another folder" same "$(paste -sd ' ' - < "$WORK/during")" "bbrs-bystander bbrs-inside"
rm "$DATA/one.db" "$OTHER/other.txt"

echo "--- A folder in the place of a file"
rm "$DATA/note.txt"; mkdir -p "$DATA/note.txt/full"
since="$(started app)"
for args in "" --dry-run; do
  # shellcheck disable=SC2086  # no argument, or one
  restore photos $args
  check "${args:-a restore}: it is refused" refused photos
  check "${args:-a restore}: the report says what to do" said "'$DATA/note.txt' is a folder, and the restore needs the name for a file. Move the folder away"
done
check "the app was not interrupted" same "$(started app)" "$since"
rm -r "$DATA/note.txt"

echo "--- A folder in the volume that is now a link"
mkdir -m 0700 "$OUT/private"
mkdir "$OUT/bound"
for kind in volume bind; do
  if [[ $kind == volume ]]; then folder="$(volume rooty)" source=bbrs_rooty; else folder="$OUT/bound" source="$OUT/bound"; fi
  run "root-$kind" --user 0 --cap-drop ALL --security-opt no-new-privileges:true --read-only -v "$source:/d" "${SLEEP[@]}"
  docker exec "bbrs-root-$kind" sh -c 'mkdir /d/conf; echo saved > /d/conf/job'
  restic -q -r "$REPO" backup --tag "$kind-files" "$folder"
  service "$kind" "$folder"
  docker exec "bbrs-root-$kind" sh -c "rm -r /d/conf; ln -s $OUT/private /d/conf"
  restore "$kind"
  check "$kind: the restored folder takes the link's place" same "$rc $(test -L "$folder/conf" || cat "$folder/conf/job")" "0 saved"
  check "$kind: the other folder is as it was" same "$(ls -A "$OUT/private")" ""
  docker rm -f "bbrs-root-$kind" > /dev/null
done

echo "--- A database that is killed between its side file and itself"
SQL="$(volume sql)"
rows() { python3 -c 'import sqlite3, sys; print(*(r[0] for r in sqlite3.connect(sys.argv[1]).execute("SELECT x FROM t")))' "$SQL/app.db"; }
python3 -c 'import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); c.execute("PRAGMA journal_mode = WAL"); c.execute("CREATE TABLE t (x)"); c.execute("INSERT INTO t VALUES (1)"); c.commit()' "$SQL/app.db"
restic -q -r "$REPO" backup --tag sql-files "$SQL"
service sql "$SQL"
python3 -c 'import os, sqlite3, sys; c = sqlite3.connect(sys.argv[1]); c.execute("INSERT INTO t VALUES (2)"); c.commit(); os._exit(0)' "$SQL/app.db"
for next in --give-up ""; do
  echo "KILL 2" > "$WORK/kill"
  restore sql
  rm "$WORK/kill"
  check "the -wal file is set aside" test ! -e "$SQL/app.db-wal"
  if [[ -n "$next" ]]; then
    restore sql "$next"
    check "--give-up puts it back" same "$rc $(rows) $(find "$SQL" -name "*restore*" | wc -l)" "0 1 2 0"
    python3 -c 'import os, sqlite3, sys; c = sqlite3.connect(sys.argv[1]); c.execute("INSERT INTO t VALUES (3)"); c.commit(); os._exit(0)' "$SQL/app.db"
  else
    restore sql
    check "a repeat replaces the database" same "$rc $(rows) $(find "$SQL" -name "*restore*" | wc -l)" "0 1 0"
  fi
done

echo "--- An app that turns its folder into a chain of links"
mkdir -p "$OUT/chain/data"
run chain -v "$OUT/chain/data:/d" -v "$OUT/chain:/e" "${SLEEP[@]}"
python3 - "$OUT/chain" <<'PY'
import os, sys
os.chdir(sys.argv[1])
os.rename("data", "moved")
os.symlink("l1", "data")
for i in range(1, 1500):
    os.symlink(f"l{i + 1}", f"l{i}")
PY
# Python 3.13 and later can resolve them.
if ! python3 -c 'import os, sys; os.path.realpath(sys.argv[1])' "$OUT/chain/data" 2> /dev/null; then
  for args in "" --dry-run; do
    # shellcheck disable=SC2086  # no argument, or one
    restore photos $args
    check "${args:-a restore}: it is refused before a file is moved" refused photos
    check "${args:-a restore}: the report names the container, and does not blame Docker" \
      same "$(grep -c "The links in a folder of the container 'bbrs-chain' could not be resolved" "$WORK/r.log") $(grep -c 'Docker did not\|Traceback' "$WORK/r.log")" "1 0"
  done
fi
docker rm -f bbrs-chain > /dev/null

echo "--- An update of the app that did not finish"
# The deploy engine puts the data back from its own snapshot in the first three
# phases, and never in the others.
mkdir -p "$WORK/journal"
echo 20261224T000000Z-0123abcd > "$WORK/journal/current"
update() {  # update PHASE VOLUME-PATH
  printf '{"state": "activate", "safe": {"notes": {"phase": "%s", "volumes": [{"name": "v", "path": "%s"}]}}}\n' "$1" "$2" \
    > "$WORK/journal/20261224T000000Z-0123abcd.json"
}
for phase in placing checking checked restoring; do
  update "$phase" "$DATA"
  restore photos
  check "$phase: the restore is refused" refused photos
  check "$phase: the report says how to finish the update" said "An update of 'notes' did not finish. The next deploy tries to put its data back as it was before the update, so nothing has been restored."
  check "$phase: and how to finish it" said "To finish the update, run: sudo vps-deploy"
done
restore photos --dry-run
check "the dry run says it too" said "An update of 'notes' did not finish"
update opening "$DATA"
restore photos
check "once the new version has begun to open, the restore goes on" same "$rc" 0
update checking "$VOLUMES/bbrs_other/_data"
restore photos
check "and so it does when the update is of another app's data" same "$rc" 0
# The way through when the deploy cannot finish the update either. The update has
# two volumes, and the service that is restored has one of them.
SNAPSHOTS="$(dirname "$VOLUMES")/backbar-snapshots"
own=20261224T000000Z-0123abcd--notes
half_updated() {  # half_updated PHASE: the update has changed both volumes
  rm -rf "$SNAPSHOTS" "$WORK/unfinished" "$WORK/staging"
  mkdir -p "$SNAPSHOTS/$own/volumes/v" "$SNAPSHOTS/$own/volumes/w"
  echo '{}' > "$SNAPSHOTS/$own/meta.json"
  echo before > "$SNAPSHOTS/$own/volumes/v/note.txt"; echo before > "$SNAPSHOTS/$own/volumes/w/other.txt"
  printf '{"state": "activate", "safe": {"notes": {"phase": "%s", "container": "c", "snapshot": "%s", "volumes": [{"name": "v", "path": "%s"}, {"name": "w", "path": "%s"}]}}}\n' \
    "$1" "$own" "$DATA" "$OTHER" > "$WORK/journal/20261224T000000Z-0123abcd.json"
  echo half > "$DATA/note.txt"; echo half > "$OTHER/other.txt"
}
in_journal() { python3 -c 'import json, sys; n = json.load(open(sys.argv[1]))["safe"]["notes"]; print(n["phase"], n["container"], n["snapshot"], *["replaced"] * (n.get("replaced") is True))' "$WORK/journal/20261224T000000Z-0123abcd.json"; }
engines_own() { (cd "$SNAPSHOTS/$own" 2> /dev/null && cat meta.json volumes/v/note.txt volumes/w/other.txt | paste -sd ' ' -); }
kept_data() { (cd "$SNAPSHOTS"/*--notes.before-restore && echo * "$(cat present/v/note.txt present/w/other.txt | paste -sd ' ' -)"); }
both() { cat "$DATA/note.txt" "$OTHER/other.txt" | paste -sd ' ' -; }

half_updated checking
run private --label vps-scaffold.private-check-of=notes -v bbrs_data:/data "${SLEEP[@]}"
restore photos
check "the report names the way through" said "add --replace-unfinished-update to this restore"
echo "The last restore" > "$WORK/unfinished.txt"; mkdir -p "$WORK/unfinished"; printf 'state\tprepared\n' > "$WORK/unfinished/another"
restore photos
check "with another restore unfinished, the report says first what comes before the deploy" same \
  "$(grep -oE "To give it up, run: .*--service another|To finish the update, run" "$WORK/r.log" | paste -sd '|' -)" \
  "To give it up, run: sudo /opt/backup/restore.sh --service another|To finish the update, run"
rm -r "$WORK/unfinished" "$WORK/unfinished.txt"
restore photos --replace-unfinished-update
check "with nobody to confirm the volume that is not restored, it is refused" refused photos
check "the report names the volume" said "The restore does not replace all the data of these volumes of 'notes': w. What it does not replace stays as the unfinished update has left it."
check "the report says where the older data will be" said "in update/volumes, in a folder of $SNAPSHOTS whose name ends in --notes.before-restore: w."
check "nothing has changed" same "$(both) $(in_journal) $(engines_own)" "half half checking c $own {} before before"
ways=(--replace-unfinished-update --keep-missing-folders)
touch "$WORK/no-copy"
restore photos "${ways[@]}"
rm "$WORK/no-copy"
check "nothing is replaced if the present data cannot be kept" same "$rc $(both) $(ls "$SNAPSHOTS") $(in_journal)" "1 half half $own checking c $own"
docker start bbrs-private > /dev/null
restore photos "${ways[@]}"
check "the restore then goes on, and leaves the other volume" same "$rc $(both)" "0 older half"
check "the present data is kept, with the engine's own snapshot" same "$(kept_data) $(find "$SNAPSHOTS" -mindepth 1 -maxdepth 1 | wc -l) $(cat "$SNAPSHOTS"/*/update/volumes/w/other.txt)" "present update half half 1 before"
check "only root can read it" same "$(stat -c %a "$SNAPSHOTS"/*--notes.before-restore)" 700
check "the journal says that the data is back and is not the engine's, and nothing else has changed in it" same "$(in_journal)" "restored c $own replaced"
check "the end says how to start the app" said "To start 'notes' again, run: sudo vps-deploy"
check "the engine's own check of the new version stays stopped, and the apps run" bash -c "! docker inspect -f '{{.State.Running}}' bbrs-private | grep -q true"
check "the other apps run again" all_running "${KEPT[@]}"
docker rm -f bbrs-private > /dev/null

# One volume had been put back when the engine was stopped. It must not take the
# files of a restore that is given up for that data.
half_updated restoring
rm -r "$SNAPSHOTS/$own/volumes/v"; echo before > "$DATA/note.txt"
echo "KILL 1" > "$WORK/kill"
restore photos "${ways[@]}"
rm "$WORK/kill"
check "the engine's snapshot holds every volume before a file is moved" same "$(engines_own)" "{} before before"
restore photos --give-up

# A stop at each step, and then a repeat or --give-up. The engine must find its
# own snapshot whole, or the files of the restore in place.
for sig in KILL TERM; do
  for at in copy .before-restore 0 1 0123abcd.json /update placed; do
    for next in "" --give-up; do
      half_updated checked
      case "$at" in
        copy) echo "$sig" > "$WORK/stop-at-copy" ;;
        [01]) echo "$sig $at" > "$WORK/kill" ;;
        placed) echo "$sig" > "$WORK/stop-at-placed" ;;
        *) echo "$sig $at" > "$WORK/stop-at-name" ;;
      esac
      restore photos "${ways[@]}"
      stopped=$rc
      rm -f "$WORK"/stop-at-* "$WORK/kill"
      what="$sig at '$at'"
      check "$what: the restore stops" test "$stopped" -ne 0
      if [[ -z "$next" ]]; then
        # TERM before the first move leaves no record, so the options are needed.
        if [[ -e "$WORK/unfinished/photos" ]]; then restore photos; else restore photos "${ways[@]}"; fi
        check "$what: the repeat finishes" same "$rc $(both) $(in_journal)" "0 older half restored c $own replaced"
        check "$what: the data from before the restore is kept" bash -c "grep -qx half '$SNAPSHOTS'/*--notes.before-restore/present/v/note.txt && ! grep -rqx older '$SNAPSHOTS'"
        check "$what: and so is the engine's snapshot" same "$(cat "$SNAPSHOTS"/*/update/volumes/w/other.txt)" before
        continue
      fi
      restore photos --give-up
      if [[ "$(in_journal)" == checked* ]]; then
        check "$what, given up: the engine's snapshot is whole" same "$(engines_own)" "{} before before"
        [[ "$(both)" == "half half" || "$at" == [1] || "$at" == *.json ]] || check "$what, given up: only a move changes the data" false
        ! said "has been given up" || check "$what, given up: the report says what the deploy does" said "The update of 'notes' is still unfinished. The next deploy tries to put its data back as it was before the update."
        check "$what, given up: it does not promise a deploy" no said "The server deploys again"
      else
        check "$what, given up: the files of the restore are in place" same "$(both) $(in_journal)" "older half restored c $own replaced"
      fi
    done
  done
done
rm -rf "$WORK/journal" "$SNAPSHOTS" "$WORK/unfinished"
unset PYTHONPATH
echo live > "$OTHER/other.txt"; rm "$OTHER/other.txt"
restore photos

echo "--- The snapshot is read first, and put in place later"
steps="$(volume steps)"
run steps -v bbrs_steps:/data "${SLEEP[@]}"
sql() { python3 -c 'import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); print(*[r[0] for r in c.execute(sys.argv[2])]); c.commit()' "$steps/app.db" "$1"; }
sql "create table s(w)" > /dev/null; sql "insert into s values('saved')" > /dev/null
mkdir -p "$SQLITE_STAGING_DIR/steps$steps"; cp "$steps/app.db" "$SQLITE_STAGING_DIR/steps$steps/"
restic -q -r "$REPO" backup --tag steps-files --exclude "$steps/app.db" "$steps" "$SQLITE_STAGING_DIR/steps"
service steps "$steps"; echo "SQLITE_REQUIRED=$steps" >> "$WORK/etc/services/steps.env"
sql "insert into s values('later')" > /dev/null
part=(--component @files --snapshot "$(latest steps)")
since="$(started steps)"
restore steps "${part[@]}" --staged
check "nothing is restored that has not been read" same "$rc $(sql 'select w from s') $(started steps)" "1 saved later $since"
touch "$WORK/no-repository"
restore steps "${part[@]}" --stage
check "a repository that does not answer: nothing is left" same "$rc $(ls -d "$WORK"/staging* 2> /dev/null)" "1 "
rm "$WORK/no-repository"
restore steps "${part[@]}" --stage
check "reading changes nothing, and the app goes on" same "$rc $(sql 'select w from s') $(started steps)" "0 saved later $since"
touch "$WORK/no-repository"
restore steps "${part[@]}" --staged
check "putting it in place needs no repository" same "$rc $(sql 'select w from s')" "0 saved"
check "the app runs again, and nothing is left" same "$(running steps && ls -d "$WORK"/staging* 2> /dev/null)" ""
rm "$WORK/no-repository"
restore steps "${part[@]}" --stage
echo TERM 0 > "$WORK/kill"
restore steps "${part[@]}" --staged
rm "$WORK/kill"
check "a step that is cut short gives no advice to repeat it" no said "To finish the restore, run"
restore steps --give-up
service steps "$steps:$OTHER"; echo "SQLITE_REQUIRED=$steps" >> "$WORK/etc/services/steps.env"
restore steps "${part[@]}" --stage
check "a backup that lacks a folder of today is not read" same "$rc $(ls -d "$WORK"/staging* 2> /dev/null)" "1 "
check "the reason is that it lacks a folder" said "does not hold every folder that 'steps' backs up now"
docker rm -f bbrs-steps > /dev/null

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
mkdir -p "$OUT/disk/files" "$OUT/srv"
echo saved > "$OUT/disk/files/a.txt"
ln -s "$OUT/disk" "$OUT/srv/app"
restic -q -r "$REPO" backup --tag linked-files "$OUT/srv/app/files"
service linked "$OUT/srv/app/files"
run linked -v "$OUT/disk/files:/files" "${SLEEP[@]}"
echo live > "$OUT/disk/files/a.txt"
restore linked
check "a link that root made is followed" same "$rc $(cat "$OUT/disk/files/a.txt") $(readlink "$OUT/srv/app")" "0 saved $OUT/disk"
check "the app that uses the folder behind it is stopped" same "$(cat "$WORK/during")" bbrs-bystander
echo live > "$OUT/disk/files/a.txt"
since="$(started linked)"
chmod 0777 "$OUT/srv"
for args in "" --dry-run; do
  # shellcheck disable=SC2086  # no argument, or one
  restore linked $args
  check "${args:-a restore}: a link in a folder that others can change is refused" refused linked
  check "${args:-a restore}: the report names it" said "'$OUT/srv/app'"
done
check "the files are as they were" same "$(cat "$OUT/disk/files/a.txt")" live
check "the app was not interrupted" same "$(started linked)" "$since"

echo "--- Volumes that are mounted from elsewhere"
mkdir -p "$OUT/device"
docker volume create --label bbrs --opt type=none --opt o=bind --opt "device=$OUT/device" bbrs_device > /dev/null
run device -v bbrs_device:/data "${SLEEP[@]}"
echo saved > "$OUT/device/a.txt"
restic -q -r "$REPO" backup --tag device-files "$VOLUMES/bbrs_device/_data"
service device "$VOLUMES/bbrs_device/_data"
echo live > "$OUT/device/a.txt"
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
  check "${args:-a restore}: the report names it" said "The volume 'bbrs_nfs'"
done

# An app that keeps its data in app.db and puts a copy of it into snapshot/
# every second. At its start it makes an empty app.db when there is none.
cat > "$WORK/bin/db" <<'PY'
#!/usr/bin/env python3
import os, sqlite3, sys
what, path, *rows = sys.argv[1:]
if what == "make":
    os.makedirs(os.path.dirname(path), exist_ok=True)
    c = sqlite3.connect(path)
    c.execute("PRAGMA journal_mode=wal")
    c.execute("CREATE TABLE notes (text)")
    c.executemany("INSERT INTO notes VALUES (?)", [(r,) for r in rows])
    c.commit()
else:
    c = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
    print(*[r[0] for r in c.execute("SELECT text FROM notes")])
c.close()
PY
chmod +x "$WORK/bin/db"
db() { python3 -I "$WORK/bin/db" "$@"; }
mkdir "$OUT/seed"; db make "$OUT/seed/empty.db"
# shellcheck disable=SC2016  # expanded by the container's shell
KIT='[ -s "$SQLITE_PATH" ] || cp /seed/empty.db "$SQLITE_PATH"
while :; do mkdir -p "${SNAPSHOT_PATH%/*}"; cp "$SQLITE_PATH" "$SNAPSHOT_PATH.new"; mv "$SNAPSHOT_PATH.new" "$SNAPSHOT_PATH"; sleep 1; done'
kit() {  # kit NAME [DOCKER-ARGUMENT]...: the app, with a volume of its own
  docker volume create --label bbrs "bbrs_$1" > /dev/null
  "${KIT_START:-run}" "$1" -v "bbrs_$1:/data" -v "$OUT/seed:/seed:ro" -e SQLITE_PATH=/data/app.db -e SNAPSHOT_PATH=/data/snapshot/app.db "${@:2}" "$IMAGE" sh -c "$KIT"
}
created() { docker create --pull=never --label bbrs --name "bbrs-$1" --stop-timeout 1 "${@:2}" > /dev/null; }
backup() { "$REPO_ROOT/ansible/roles/backup/files/backup.sh" --service "$1" > "$WORK/b.log" 2>&1; }
export BACKUP_STAMP_DIR="$WORK/stamps" BACKUP_ALERT_STATE_DIR="$WORK/alerts" DRILL_STATE_DIR="$WORK/drills" BACKUP_NOTIFY="$WORK/bin/notify"
# shellcheck disable=SC2016  # expanded by the script that it writes
printf '#!/bin/bash\nprintf "%%s\\n" "$1: $2" >> "%s/sent"\n' "$WORK" > "$WORK/bin/notify"; chmod +x "$WORK/bin/notify"
drill() { rc=0; "$REPO_ROOT/ansible/roles/backup/files/restore-drill.sh" --service "$1" > "$WORK/r.log" 2>&1 || rc=$?; }
settled() { sleep 2.5; }  # the app has made its next copy

echo "--- An app whose service backs up only the copy that the app makes"
KITDATA="$VOLUMES/bbrs_kit/_data"
docker volume create --label bbrs bbrs_kit > /dev/null
db make "$KITDATA/app.db" first second
kit kit; settled
service kit "$KITDATA/snapshot"
check "the backup succeeds" backup kit
docker stop bbrs-kit > /dev/null; rm "$KITDATA/app.db"; db make "$KITDATA/app.db" newer
docker start bbrs-kit > /dev/null; settled
restore kit
settled
check "one service: the database that the app opens holds the restored rows" same "$rc $(db rows "$KITDATA/app.db")" "0 first second"
check "one service: and so does the next copy that the app makes" same "$(db rows "$KITDATA/snapshot/app.db")" "first second"

docker rm -f bbrs-kit > /dev/null; docker volume rm bbrs_kit > /dev/null
KIT_START=created kit kit
rc=0; RESTORE_START_DATABASES=true "$RESTORE" > "$WORK/r.log" 2>&1 || rc=$?
docker start bbrs-kit > /dev/null; settled
check "a new server: the database that the app opens holds the restored rows" same "$(db rows "$KITDATA/app.db")" "first second"
check "a new server: and so does the next copy that the app makes" same "$(db rows "$KITDATA/snapshot/app.db")" "first second"
drill kit
check "the drill passes" same "$rc" 0
check "the drill names the database that the app opens" said "$KITDATA/app.db"
check "and reports its tables and rows" said "databases=1 tables=1 rows=2 | PASS"
check "and says when the app made the copy" grep -qE "app.db comes from a copy that the app made at 20[0-9-]+ [0-9:]+ UTC" "$WORK/r.log"
check "and has no warning about rows" no said "holds no rows"
# A drill with a step that loses the rows on the way.
cp -a "$REPO_ROOT/ansible/roles/backup/files" "$WORK/files"
cat >> "$WORK/files/restore-files.py" <<'PY'
    import glob, sqlite3
    for path in glob.glob(sys.argv[3] + "/**/app.db", recursive=True):
        with sqlite3.connect(path) as c:
            c.execute("DELETE FROM notes")
PY
sed -i 's/^        sys.exit(bool(failed))$/        pass/; s/^    sys.exit(bool(failed))$/    pass/' "$WORK/files/restore-files.py"
rc=0; "$WORK/files/restore-drill.sh" --service kit > "$WORK/r.log" 2>&1 || rc=$?
check "a drill whose database comes back without its rows fails" same "$rc $(grep -c 'FAIL (.*app.db does not hold the tables and rows' "$WORK/r.log")" "1 1"

echo "--- The database that is replaced is kept, with its newest rows"
kept() { find "$1" -maxdepth 1 -name 'app.db.before-restore-*Z'; }
docker stop bbrs-kit > /dev/null
python3 -I - "$KITDATA/app.db" <<'PY'
import os, sqlite3, sys
c = sqlite3.connect(sys.argv[1])
c.execute("PRAGMA journal_mode=wal")
c.execute("INSERT INTO notes VALUES ('newest')")
c.commit()
os._exit(0)  # the row stays in the -wal file
PY
docker start bbrs-kit > /dev/null
for moved in 0 1 2; do
  echo "KILL $moved" > "$WORK/kill"
  restore kit
  check "killed after $moved: the record names the database that the app opens" same "$(record kit state) $(record kit database | cut -f 1)" "changing $KITDATA/app.db"
  check "killed after $moved: the database is never missing" test -s "$KITDATA/app.db"
  : "${first:="$(kept "$KITDATA")"}"
done
rm "$WORK/kill"
restore kit; settled
check "its repeat puts the copy in the same place" same "$rc $(db rows "$KITDATA/app.db")" "0 first second"
check "the first run's kept database is the only one" same "$(kept "$KITDATA")" "$first"
check "the kept database holds the newest rows" same "$(python3 -I -c 'import sqlite3, sys; print(*[r[0] for r in sqlite3.connect(sys.argv[1]).execute("SELECT text FROM notes")])' "$first")" "first second newest"
check "the report names the kept database" said "is kept as '$first'"
restore kit --dry-run
check "a dry run says when the copy was made" grep -qE "The app made that copy at 20[0-9-]+ [0-9:]+ UTC or earlier" "$WORK/r.log"
rm -f "$KITDATA"/app.db.before-restore-*

echo "--- The service backs up the whole folder now"
service kit "$KITDATA"
restore kit
check "an older snapshot of the copy alone asks about the rest of the folder" refused kit
restore kit --keep-missing-folders; settled
check "and is then restored to the database that the app opens" same "$rc $(db rows "$KITDATA/app.db")" "0 first second"
drill kit
check "the drill passes with the older snapshot" same "$rc $(grep -c 'rows=2 | PASS' "$WORK/r.log")" "0 1"
rm -f "$KITDATA"/app.db.before-restore-* "$WORK/sent"
docker stop bbrs-kit > /dev/null; rm "$KITDATA/app.db"; db make "$KITDATA/app.db" whole
backup kit
docker start bbrs-kit > /dev/null; settled
restore kit
check "a new snapshot is restored as it is" same "$rc $(db rows "$KITDATA/app.db") $(kept "$KITDATA")" "0 whole "
check "and sends no alert" no test -e "$WORK/sent"

echo "--- A restore in two steps of a backup of the copy alone"
service kit "$KITDATA/snapshot"; echo "SQLITE_REQUIRED=$KITDATA/snapshot" >> "$WORK/etc/services/kit.env"
backup kit; id="$(latest kit)"
docker stop bbrs-kit > /dev/null; rm "$KITDATA/app.db"; db make "$KITDATA/app.db" newer; docker start bbrs-kit > /dev/null
restore kit --component @files --snapshot "$id" --stage
check "the first step changes nothing" same "$rc $(db rows "$KITDATA/app.db")" "0 newer"
touch "$WORK/no-repository"
restore kit --component @files --snapshot "$id" --staged; settled
rm "$WORK/no-repository"
check "the second reaches the database that the app opens, without the repository" same "$rc $(db rows "$KITDATA/app.db") $(db rows "$(kept "$KITDATA")")" "0 whole newer"
rm -f "$KITDATA"/app.db.before-restore-* "$WORK/sent" "$WORK/alerts/kit.app-copies"

echo "--- The alert about a backup of the copy alone"
service kit "$KITDATA/snapshot"
backup kit; backup kit
check "it is sent once" same "$(grep -c "A backup holds only an app's own copy" "$WORK/sent")" 1
check "it names the setting, the folder and SQLITE_LIVE" grep -q "set BACKUP_PATHS to $KITDATA\. .*set SQLITE_LIVE to $KITDATA/app.db" "$WORK/sent"
rm "$WORK/sent" "$WORK/alerts/kit.app-copies"
echo "SQLITE_LIVE=$KITDATA/app.db" >> "$WORK/etc/services/kit.env"; backup kit
check "it is not sent with SQLITE_LIVE" no test -e "$WORK/sent"
service kit "$KITDATA/snapshot:$KITDATA/app.db"; backup kit
check "nor when another path holds the database" no test -e "$WORK/sent"

echo "--- Nothing says which file the app opens"
MUTE="$VOLUMES/bbrs_mute/_data"
docker volume create --label bbrs bbrs_mute > /dev/null
db make "$MUTE/snapshot/copy.db" saved; db make "$MUTE/app.db" live
run mute -v bbrs_mute:/data "${SLEEP[@]}"
service mute "$MUTE/snapshot"
check "the backup still succeeds" backup mute
check "the alert says that a restore would be refused" grep -q "A restore on this server would be refused" "$WORK/sent"
since="$(started mute)"
for args in "" --dry-run; do
  # shellcheck disable=SC2086  # no argument, or one
  restore mute $args
  check "${args:-a restore}: it is refused before a container is stopped" same "$rc $(started mute) $(db rows "$MUTE/app.db")" "1 $since live"
  check "${args:-a restore}: the report names the copy and the setting" same "$(grep -c "$MUTE/snapshot/copy.db" "$WORK/r.log") $(grep -c 'Set SQLITE_LIVE' "$WORK/r.log")" "1 1"
done
drill mute
check "the drill fails" same "$rc $(grep -c 'FAIL (a restore on the running server would be refused' "$WORK/r.log")" "1 1"
mkdir "$OUT/away"; ln -s "$OUT/away" "$MUTE/link"
for wrong in "$OUT/away/app.db" "$MUTE/../../bbrs_other/_data/app.db" "$MUTE/link/app.db" "$VOLUMES/bbrs_other/_data/app.db" app.db; do
  service mute "$MUTE/snapshot"; echo "SQLITE_LIVE=$wrong" >> "$WORK/etc/services/mute.env"
  restore mute
  check "SQLITE_LIVE=$wrong is refused" same "$rc $(started mute) $(ls "$OUT/away")" "1 $since "
done
service mute "$MUTE/snapshot"; echo "SQLITE_LIVE=$MUTE/app.db" >> "$WORK/etc/services/mute.env"
restore mute
check "with SQLITE_LIVE the copy goes to that file" same "$rc $(db rows "$MUTE/app.db") $(db rows "$(kept "$MUTE")")" "0 saved live"
drill mute
check "and the drill passes" same "$rc" 0

echo "--- A rebuild with a file that nobody can place, in an app without an SQLite database"
STRAY="$VOLUMES/bbrs_stray/_data" GOOD="$VOLUMES/bbrs_good/_data"
for name in stray good; do docker volume create --label bbrs "bbrs_$name" > /dev/null; run "$name" -v "bbrs_$name:/data" "${SLEEP[@]}"; done
db make "$STRAY/uploads/backups/old.db" old; echo photograph > "$STRAY/uploads/1.txt"; echo saved > "$GOOD/note.txt"
service stray "$STRAY"; service good "$GOOD"
check "the backups succeed" eval "backup stray && backup good"
mkdir -p "$WORK/two/services"; cp "$WORK/etc/config.env" "$WORK/two/"; cp "$WORK/etc/services/"{stray,good}.env "$WORK/two/services/"
all() { rc=0; BACKUP_CONFIG_DIR="$WORK/two" RESTORE_START_DATABASES=true "$RESTORE" > "$WORK/r.log" 2>&1 || rc=$?; }
rm -r "$STRAY/uploads" "$GOOD/note.txt"
all
check "the files of both apps are back, and the restore ends with 94" same "$rc $(cat "$STRAY/uploads/1.txt" "$GOOD/note.txt" | tr '\n' ' ')$(db rows "$STRAY/uploads/backups/old.db")" "94 photograph saved old"
check "the report names the file and SQLITE_LIVE" said "set SQLITE_LIVE to '$STRAY/uploads/backups/old.db'"
check "the notes for the end of the rebuild name it once" same "$(grep -c "^stray: .*'$STRAY/uploads/backups/old.db'" "$WORK/rebuild-by-hand") $(wc -l < "$WORK/rebuild-by-hand")" "1 1"
check "it does not end as a complete restore of that app" no said "Restore complete — stray"
check "both apps run, and no record is left" eval "all_running stray good && clean stray && clean good"
echo later > "$STRAY/uploads/2.txt"
restore stray
check "on a running server the restore is still refused, and nothing changes" same "$rc $(cat "$STRAY/uploads/2.txt")" "1 later"
echo "KILL 1" > "$WORK/kill"; RESTORE_START_DATABASES=true restore stray; rm -f "$WORK/kill"
check "a rebuild that is killed leaves the file in its record" same "$(record stray untouched | cut -f 1,2)" "-	$STRAY/uploads/backups/old.db"
all
check "the next run finishes, and names the file again" same "$rc $(grep -c "nothing says whether '$STRAY/uploads/backups/old.db'" "$WORK/rebuild-by-hand") $(cat "$STRAY/uploads/1.txt")" "94 1 photograph"
touch "$WORK/kill-at-start"; RESTORE_START_DATABASES=true restore stray; rm "$WORK/kill-at-start"
check "a rebuild that is killed while it starts the app has its files in place" same "$(record stray state)" placed
all
check "the next run only starts the app, and still names the file and ends with 94" same "$rc $(grep -c "nothing says whether '$STRAY/uploads/backups/old.db'" "$WORK/rebuild-by-hand")" "94 1"
check "no record is left, and the app runs" eval "clean stray && all_running stray"
# A fault in the program that looks for the database.
cp -a "$REPO_ROOT/ansible/roles/backup/files" "$WORK/broken"
sed -i 's/^def find(.*/&\n    raise IsADirectoryError("a fault")/' "$WORK/broken/sqlite-live.py"
rm "$STRAY/uploads/1.txt"
rc=0; BACKUP_CONFIG_DIR="$WORK/two" RESTORE_START_DATABASES=true "$WORK/broken/restore.sh" > "$WORK/r.log" 2>&1 || rc=$?
check "a fault in the search does not stop a rebuild" same "$rc $(cat "$STRAY/uploads/1.txt") $(grep -c "^\(stray\|good\): the search .* has failed (IsADirectoryError: a fault)" "$WORK/rebuild-by-hand")" "94 photograph 2"
rc=0; "$WORK/broken/restore.sh" --service good > "$WORK/r.log" 2>&1 || rc=$?
check "on a running server it still refuses the restore" same "$rc $(running good && echo runs)" "1 runs"
echo "SQLITE_LIVE=$STRAY/uploads/backups/old.db" >> "$WORK/two/services/stray.env"
all
check "with SQLITE_LIVE the next run is complete" same "$rc $(wc -c < "$WORK/rebuild-by-hand")" "0 0"

echo "--- A restore that is given up leaves no second name of the live database"
wal() {  # wal DATABASE FIRST LAST: rows that stay in the -wal file
  python3 -I - "$@" <<'PY'
import os, sqlite3, sys
c = sqlite3.connect(sys.argv[1])
c.execute("PRAGMA journal_mode=wal")
c.execute("PRAGMA wal_autocheckpoint=0")
c.executemany("INSERT INTO notes VALUES (?)", [(f"row{i}",) for i in range(int(sys.argv[2]), int(sys.argv[3]))])
c.commit()
os._exit(0)
PY
}
folded() { python3 -I -c 'import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); print(c.execute("SELECT count(*) FROM notes").fetchone()[0], c.execute("PRAGMA integrity_check").fetchone()[0])' "$1"; }
TWICE="$VOLUMES/bbrs_twice/_data"
docker volume create --label bbrs bbrs_twice > /dev/null
db make "$TWICE/snapshot/app.db" saved; db make "$TWICE/app.db" live
service twice "$TWICE/snapshot"; echo "SQLITE_LIVE=$TWICE/app.db" >> "$WORK/etc/services/twice.env"
backup twice
wal "$TWICE/app.db" 0 300
echo "KILL 0" > "$WORK/kill"; restore twice; rm "$WORK/kill"
check "killed before the replacement: both names are the live database" test "$(kept "$TWICE")" -ef "$TWICE/app.db"
# The app writes the first rows into the database, and more into a new -wal.
folded "$TWICE/app.db" > /dev/null; wal "$TWICE/app.db" 300 3300
restore twice --give-up
check "given up: the second names are gone" same "$rc $(find "$TWICE" -name '*before-restore*' | wc -l)" "0 0"
check "given up: no kept database is announced" no said "is kept as"
check "the live database holds every row" same "$(folded "$TWICE/app.db")" "3301 ok"
rm -f "$TWICE"/app.db*; wal_from() { db make "$TWICE/app.db" live; wal "$TWICE/app.db" 0 300; }; wal_from
echo "KILL 0" > "$WORK/kill"; restore twice; rm "$WORK/kill"
folded "$TWICE/app.db" > /dev/null; wal "$TWICE/app.db" 300 3300
restore twice
check "a repeat after the app was used keeps every row" same "$rc $(db rows "$TWICE/app.db") $(folded "$(kept "$TWICE")")" "0 saved 3301 ok"
for moved in 1 2 3 4 5; do
  rm -rf "$TWICE"/app.db*; wal_from
  echo "KILL $moved" > "$WORK/kill"; restore twice; rm "$WORK/kill"
  [[ "$rc" == 0 || "$(db rows "$TWICE/app.db")" != saved ]] || break
  restore twice --give-up
done
restore twice --give-up
check "given up after the replacement: the older database stays and is named" same "$rc $(folded "$(kept "$TWICE")") $(grep -c 'is kept as' "$WORK/r.log")" "0 301 ok 1"

echo "--- A copy that was backed up as it stood, with rows beside it"
for side in wal journal; do
  RAW="$VOLUMES/bbrs_raw$side/_data"
  docker volume create --label bbrs "bbrs_raw$side" > /dev/null
  db make "$RAW/snapshot/app.db" one; db make "$RAW/app.db" live
  if [[ $side == wal ]]; then wal "$RAW/snapshot/app.db" 0 2; else
    python3 -I - "$RAW/snapshot/app.db" <<'PY'
import os, sqlite3, sys
c = sqlite3.connect(sys.argv[1], isolation_level=None)
c.execute("PRAGMA journal_mode=delete")
c.execute("PRAGMA cache_size=1")
c.execute("PRAGMA cache_spill=1")
c.executemany("INSERT INTO notes VALUES (?)", [("two",), ("three",)])
c.execute("BEGIN")
c.executemany("INSERT INTO notes VALUES (?)", [("unfinished" * 50,)] * 2000)
os._exit(0)  # the change is half in the file, and -journal takes it back
PY
  fi
  check "$side: the copy has the file" test -s "$RAW/snapshot/app.db-$side"
  service "raw$side" "$RAW/snapshot"; printf 'SQLITE_SNAPSHOT=false\nSQLITE_LIVE=%s\n' "$RAW/app.db" >> "$WORK/etc/services/raw$side.env"
  check "$side: the backup succeeds" backup "raw$side"
  restore "raw$side"
  check "$side: the database that the app opens holds every row" same "$rc $(folded "$RAW/app.db")" "0 3 ok"
done
drill rawwal
check "the drill counts the rows of the -wal file" said "tables=1 rows=3 | PASS"
sed -i 's/^    if result != "ok":$/    if True:/' "$WORK/files/sqlite-live.py"
rc=0; "$WORK/files/restore.sh" --service rawwal > "$WORK/r.log" 2>&1 < /dev/null || rc=$?
check "rows that cannot be read: the database stays as it is, and a person is told" same "$rc $(grep -c "app.db', has not been restored" "$WORK/r.log") $(db rows "$VOLUMES/bbrs_rawwal/_data/app.db" | wc -w)" "94 1 3"

echo "--- A -journal file that names another file of the server"
VICTIM="$WORK/victim"; echo root > "$VICTIM"; chmod 600 "$VICTIM"
RAW="$VOLUMES/bbrs_rawjournal/_data"
rm -f "$RAW"/app.db* "$RAW/snapshot"/*; db make "$RAW/app.db" live; db make "$RAW/snapshot/app.db" one
python3 -I - "$RAW/snapshot/app.db" "$VICTIM" <<'PY'
import os, sqlite3, struct, sys
if os.fork() == 0:
    c = sqlite3.connect(sys.argv[1], isolation_level=None)
    c.execute("PRAGMA journal_mode=delete")
    c.execute("PRAGMA cache_size=1")
    c.execute("BEGIN")
    c.executemany("INSERT INTO notes VALUES (?)", [("unfinished" * 50,)] * 2000)
    os._exit(0)
os.wait()
name = sys.argv[2].encode()
with open(sys.argv[1] + "-journal", "ab") as f:
    f.write(struct.pack(">I", 0x40000000 // 4096 + 1) + name + struct.pack(">II", len(name), sum(name)) + bytes.fromhex("d9d505f920a163d7"))
PY
cp -a "$RAW/snapshot" "$WORK/plain"
check "the backup succeeds" backup rawjournal
echo gone > "$RAW/snapshot/app.db"
restore rawjournal
check "the restore leaves that file, and the database as it is" same "$(cat "$VICTIM") $rc $(db rows "$RAW/app.db")" "root 94 live"
check "it puts the other files back" cmp -s "$RAW/snapshot/app.db" "$WORK/plain/app.db"
check "the report names the -journal file" grep -q "The rows in the file '$RAW/snapshot/app.db-journal' could not be read" "$WORK/r.log"
drill rawjournal
check "a drill leaves that file, and fails" same "$(cat "$VICTIM") $rc" "root 1"
# The file is a real danger: SQLite itself, without these checks, deletes it.
folded "$WORK/plain/app.db" > /dev/null
check "without the check SQLite deletes the file" no test -e "$VICTIM"

docker volume create --label bbrs bbrs_empty > /dev/null
db make "$VOLUMES/bbrs_empty/_data/snapshot/app.db"; db make "$VOLUMES/bbrs_empty/_data/app.db" live
service empty "$VOLUMES/bbrs_empty/_data/snapshot"; backup empty; drill empty
check "the drill warns about a copy without rows" same "$rc $(grep -c "app.db holds no rows" "$WORK/r.log")" "0 1"

echo "--- Several copies of one database"
DATED="$VOLUMES/bbrs_dated/_data"
docker volume create --label bbrs bbrs_dated > /dev/null
db make "$DATED/app.db" live
for day in 24 25 26; do db make "$DATED/backups/app-2026-12-$day.db" "day$day"; touch -d "2026-12-$day 03:00 UTC" "$DATED/backups/app-2026-12-$day.db"; done
touch -d "2026-12-27 03:00 UTC" "$DATED/backups/app-2026-12-25.db"  # the newest by its time
run dated -v bbrs_dated:/data -e DB=/data/app.db "${SLEEP[@]}"
service dated "$DATED/backups"; echo "SQLITE_LIVE=$DATED/app.db" >> "$WORK/etc/services/dated.env"
rm -f "$WORK/sent"; backup dated
db make "$DATED/backups/app-2026-12-28.db" day28; touch -d "2026-12-23 03:00 UTC" "$DATED/backups/app-2026-12-28.db"; backup dated
check "the alert is sent once with SQLITE_LIVE too" same "$(grep -c "leaves the database itself as it is" "$WORK/sent")" 1
rm "$DATED/backups/app-2026-12-24.db"
restore dated
check "the copies are back, and the database is untouched" same "$rc $(db rows "$DATED/backups/app-2026-12-24.db") $(db rows "$DATED/app.db") $(kept "$DATED")" "94 day24 live "
check "the report names the newest copy and the database" grep -q "'$DATED/app.db', has not been restored.*The newest copy is '$DATED/backups/app-2026-12-25.db'" "$WORK/r.log"
check "and does not end as a complete restore" no said "Restore complete"
check "the app runs again, and no record is left" same "$(docker inspect -f '{{.State.Running}}' bbrs-dated) $(test -e "$WORK/unfinished/dated" && echo left)" "true "
echo "KILL 1" > "$WORK/kill"; restore dated; rm "$WORK/kill"
restore dated
check "its repeat says the same" same "$rc $(grep -c 'has not been restored' "$WORK/r.log")" "94 1"
drill dated
check "the drill says that a person has to put it in place" said "database-by-hand=yes databases=4"
echo "SQLITE_LIVE=$DATED/backups/app-2026-12-26.db" >> "$WORK/etc/services/dated.env"
restore dated
check "SQLITE_LIVE can name one of the copies" same "$rc $(db rows "$DATED/app.db")" "0 live"

echo "--- Each service of a new server, with its own Compose file, settings and backup file"
# The files are Theatre's, from which a server repository is made, and those of
# Gas and Monitor, as they are today. A setting or a mount that one of them
# gains is therefore tested as well. The folders of an app are apps/NAME.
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
  fetch theatre && fetch gas && fetch monitor || return 1
  mv "$WORK/from/theatre" "$SERVER" && cp -a "$WORK/from/gas/deploy/apps/." "$WORK/from/monitor/deploy/apps/." "$SERVER/apps/" || return 1
  sed -i 's#ghcr.io/OWNER/REPO:#ghcr.io/backbar-dev/gas:#' "$SERVER/apps/starterapp/docker-compose.yml"
  rm -rf "$SERVER/scaffold" && mkdir "$SERVER/scaffold" && cp -a "$REPO_ROOT/." "$SERVER/scaffold" || return 1
  echo DOMAIN=server.example.org > "$SERVER/.env"
  APPS=()
  for file in "$SERVER"/apps/*/docker-compose.yml; do
    app="$(basename "$(dirname "$file")")"; APPS+=("$app")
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
export RESTORE_DEPLOY_DIR="$SERVER" RESTORE_COMPOSE="docker compose -f docker-compose.yml -f bbrs.json" RESTORE_VERIFY=true
LIVE="$REPO_ROOT/ansible/roles/backup/files/sqlite-live.py"
new_server > "$WORK/r.log" 2>&1; rc=$?
check "the services start" same "$rc" 0
check "the gateway, ntfy, the starter app and Monitor are among them" same "$(printf '%s\n' "${APPS[@]}" | grep -cxE 'auth|ntfy|starterapp|monitor')" 4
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
