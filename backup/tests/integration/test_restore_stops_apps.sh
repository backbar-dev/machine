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
export RESTORE_ENGINE_JOURNAL="$WORK/journal"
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
exec "$(command -v cp)" "\$@"
SH
cat > "$WORK/bin/docker" <<SH
#!/bin/bash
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
  check "$phase: the report says how to finish the update" said "An update of 'notes' did not finish, and the next deploy will put its data back as it was before the update, so nothing has been restored. To finish the update first, run: sudo vps-deploy"
done
restore photos --dry-run
check "the dry run says it too" said "An update of 'notes' did not finish"
update opening "$DATA"
restore photos
check "once the new version has begun to open, the restore goes on" same "$rc" 0
update checking "$VOLUMES/bbrs_other/_data"
restore photos
check "and so it does when the update is of another app's data" same "$rc" 0
# The way through when the deploy cannot finish the update either.
SNAPSHOTS="$(dirname "$VOLUMES")/backbar-snapshots"
own=20261224T000000Z-0123abcd--notes
mkdir -p "$SNAPSHOTS/$own/volumes"
printf '{"state": "activate", "safe": {"notes": {"phase": "checking", "container": "c", "snapshot": "%s", "volumes": [{"name": "v", "path": "%s"}]}}}\n' "$own" "$DATA" \
  > "$WORK/journal/20261224T000000Z-0123abcd.json"
run private --label vps-scaffold.private-check-of=notes -v bbrs_data:/data "${SLEEP[@]}"
echo half > "$DATA/note.txt"
restore photos
check "the report names the way through" said "add --replace-unfinished-update to this restore"
touch "$WORK/no-copy"
restore photos --replace-unfinished-update
rm "$WORK/no-copy"
check "nothing is replaced if the present data cannot be kept" same "$rc $(cat "$DATA/note.txt") $(ls "$SNAPSHOTS")" "1 half $own"
docker start bbrs-private > /dev/null
restore photos --replace-unfinished-update
kept="$(find "$SNAPSHOTS" -maxdepth 1 -name '*--notes.before-restore')"
check "the restore then goes on" same "$rc $(cat "$DATA/note.txt")" "0 older"
check "the present data is kept, with the engine's own snapshot" same "$(cat "$kept/present/v/note.txt") $(cd "$kept" && echo *) $(cd "$SNAPSHOTS" && echo *)" "half present update ${kept##*/}"
check "only root can read it" same "$(stat -c %a "$kept")" 700
check "the journal says that the data is back, and nothing else has changed in it" same \
  "$(python3 -c 'import json, sys; r = json.load(open(sys.argv[1])); n = r["safe"]["notes"]; print(r["state"], n["phase"], n["container"], n["snapshot"])' "$WORK/journal/20261224T000000Z-0123abcd.json")" "activate restored c $own"
check "the engine's own check of the new version stays stopped, and the apps run" bash -c "! docker inspect -f '{{.State.Running}}' bbrs-private | grep -q true"
check "the other apps run again" all_running "${KEPT[@]}"
docker rm -f bbrs-private > /dev/null
rm -r "$WORK/journal" "$kept"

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

echo
echo "$PASS passed, $FAIL failed"
[[ $FAIL -eq 0 ]]
