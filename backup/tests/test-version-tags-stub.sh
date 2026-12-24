#!/usr/bin/env bash
# =============================================================================
# test-version-tags-stub.sh — the version recorded with a backup when Docker
# hangs, when a container is replaced during the copy, and on every kind of
# snapshot.
# =============================================================================
#
# docker is a stub that keeps its containers in a file and applies the label
# filters it is given, so these faults happen when the test says so. The
# repositories are restic's own. test-version-tags.sh uses real containers.
#
# Needs restic, python3 and timeout.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FILES="$HERE/../../ansible/roles/backup/files"
BACKUP="${BACKUP_SCRIPT:-$FILES/backup.sh}"
W="$(cd "$(mktemp -d)" && pwd -P)"
trap 'rm -rf "$W"' EXIT
FAILED=0
pass() { echo "[PASS] $*"; }
fail() { echo "[FAIL] $*" >&2; FAILED=1; }

mkdir -p "$W/etc/services" "$W/files" "$W/bin"
echo data > "$W/files/data.txt"
: > "$W/etc/config.env"
export BACKUP_CONFIG_DIR="$W/etc" RESTIC_CACHE_DIR="$W/cache" SQLITE_STAGING_DIR="$W/stage" \
  BACKUP_LOCK="$W/lock" BACKUP_STAMP_DIR="$W/stamps" BACKUP_DOCKER_VOLUMES_DIR="$W/volumes" \
  RESTIC_PASSWORD=pw STUB="$W/stub" PATH="$W/bin:$PATH"
mkdir "$STUB"

cat > "$W/bin/docker" <<'PY'
#!/usr/bin/env python3
import json, os, sys, time
stub, a = os.environ["STUB"], sys.argv[1:]
rows = json.load(open(stub + "/containers.json"))
if a[0] == "exec":
    if os.path.exists(stub + "/after"):  # replaced while the dump runs
        os.replace(stub + "/after", stub + "/containers.json")
    print("-- PostgreSQL database dump complete")
    sys.exit()
version = a[0] == "ps" and "--filter" in a or a[:2] == ["image", "inspect"] or "StartedAt" in " ".join(a)
if version:
    open(stub + "/calls", "a").write(a[0] + "\n")
    if os.path.exists(stub + "/hang"):
        time.sleep(300)
    if os.path.exists(stub + "/slow"):
        time.sleep(float(open(stub + "/slow").read()))
if a[0] == "ps":
    if "--filter" not in a:
        print("\n".join(r["name"] for r in rows)); sys.exit()
    want = [a[i + 1].removeprefix("label=").split("=", 1) for i, x in enumerate(a) if x == "--filter"]
    print("\n".join(r["id"] for r in rows if all(r["labels"].get(k) == v for k, v in want)))
elif a[:2] == ["image", "inspect"]:
    print(next((r["data"] for r in rows if r["image_id"] == a[-1]), ""))
else:
    r = next((r for r in rows if a[-1] in (r["id"], r["name"])), None)
    if r is None:
        sys.exit(1)
    f = a[a.index("-f") + 1] if "-f" in a else a[a.index("--format") + 1]
    p = "com.docker.compose."
    print({"{{.State.Running}}": "true", "{{.HostConfig.Memory}}": "0",
           "{{.State.StartedAt}} {{.Image}} {{.Config.Image}}": f'{r["started"]} {r["image_id"]} {r["image"]}'}.get(
           f, r["labels"][p + "project"] + " " + r["labels"][p + "service"]))
PY
chmod +x "$W/bin/docker"

containers() {  # containers FILE ROW...: NAME SERVICE VERSION PROJECT STARTED ID
  python3 - "$@" <<'PY'
import json, sys
rows = []
for a in sys.argv[2:]:
    name, svc, v, project, started, cid = a.split()
    rows.append({"name": name, "id": cid * 64, "image": f"ghcr.io/x/app:{v}@sha256:{v * 64}", "image_id": "sha256:" + v * 64,
                 "data": "sha256:" + v * 64, "started": started,
                 "labels": {"com.docker.compose.project": project, "com.docker.compose.service": svc, "com.docker.compose.oneoff": "False"}})
json.dump(rows, open(sys.argv[1], "w"))
PY
}
NOW=2026-12-23T00:00:00Z NEVER=0001-01-01T00:00:00Z
service() {  # service NAME LINE...: one service with its own repository
  local n="$1"; shift
  printf '%s\n' "SERVICE_NAME=$n" "RESTIC_REPOSITORY=$W/repo-$n" RESTIC_PASSWORD=pw "$@" > "$W/etc/services/$n.env"
}
run() { "$BACKUP" "$@" > "$W/log" 2>&1; }
versions() {  # versions NAME: family and version of each snapshot, sorted
  restic -r "$W/repo-$1" snapshots --json | python3 -c '
import json, sys
for s in json.load(sys.stdin):
    v = dict(t.split("=", 1) for t in s["tags"] if "=" in t)
    fam = next(t for t in s["tags"] if "=" not in t and t[:2] != "20")
    n = sum("backbar" in t for t in s["tags"])
    show = lambda x: x if x == "unknown" else x[-1]
    print(fam, show(v["backbar.image"]), show(v["backbar.data"]), n)' | LC_ALL=C sort | tr '\n' ';'
}
expect() {  # expect NAME VERSIONS WHAT
  local got; got="$(versions "$1")"
  if [[ "$got" == "$2" ]]; then pass "$3"; else tail -15 "$W/log" >&2; fail "$3: got '$got', expected '$2'"; fi
}
one() {  # one NAME WHAT EXPECTED ROW...: a files-only service among those containers
  local n="$1" what="$2" want="$3"; shift 3
  containers "$STUB/containers.json" "$@"
  service "$n" "BACKUP_PATHS=$W/files"
  run --service "$n" || fail "$what: the backup failed"
  expect "$n" "$n-files $want 2;" "$what"
}

one plain "the app's version is recorded" "1 1" "deploy-plain-1 plain 1 deploy $NOW a"
one never "a container that never started is not the version" "unknown unknown" "deploy-never-1 never 1 deploy $NEVER a"
one two "two containers: neither is taken as the version" "unknown unknown" \
  "deploy-two-1 two 1 deploy $NOW a" "deploy-two-2 two 2 deploy $NOW b"
one other "another project's container is not the app" "1 1" \
  "other-other-1 other 2 other $NOW b" "deploy-other-1 other 1 deploy $NOW a"

# Every kind of snapshot, with the container the same and then replaced
# during the first dump: by another version, and by the same version again.
for case in "same|1 1|a 1" "replaced|unknown unknown|b 2" "remade|unknown unknown|b 1"; do
  IFS='|' read -r what want after <<< "$case"
  read -r id v <<< "$after"
  for kind in single plan; do
    n="$kind$what"
    app="deploy-$n-1 $n 1 deploy $NOW a" db="deploy-$n--db-1 $n--db 3 deploy $NOW c" db2="deploy-$n--more-1 $n--more 3 deploy $NOW d"
    containers "$STUB/containers.json" "$app" "$db" "$db2"
    containers "$STUB/after" "deploy-$n-1 $n $v deploy $NOW $id" "$db" "$db2"
    if [[ "$kind" == single ]]; then
      service "$n" "CONTAINER_NAME=deploy-$n--db-1" DB_NAME=app DB_USER=app STDIN_FILENAME=app.sql "BACKUP_PATHS=$W/files"
      all="$n $want 2;$n-files $want 2;"
    else
      service "$n" "BACKUP_DUMPS=postgres:deploy-$n--db-1:app:app,postgres:deploy-$n--more-1:app:app" "BACKUP_PATHS=$W/files"
      all="$n-dump-db $want 2;$n-dump-more $want 2;$n-files $want 2;"
    fi
    run --service "$n" || fail "$n: the backup failed"
    expect "$n" "$all" "a $kind database and its files, the container $what"
  done
done
if grep -q 'recorded as unknown' "$W/log"; then pass "a replaced container is named in the log"; else fail "nothing in the log says why the version is unknown"; fi

# A dump that was saved before the files failed is marked as well.
n=half
containers "$STUB/containers.json" "deploy-$n-1 $n 1 deploy $NOW a" "deploy-$n--db-1 $n--db 3 deploy $NOW c"
containers "$STUB/after" "deploy-$n-1 $n 2 deploy $NOW b" "deploy-$n--db-1 $n--db 3 deploy $NOW c"
service "$n" "CONTAINER_NAME=deploy-$n--db-1" DB_NAME=app DB_USER=app STDIN_FILENAME=app.sql "BACKUP_PATHS=$W/absent"
if run --service "$n"; then fail "a missing folder did not fail the backup"; fi
expect "$n" "$n unknown unknown 2;" "a dump saved before the files failed is marked unknown too"

# An earlier backup keeps its own version when a later one is marked unknown.
n=earlier
containers "$STUB/containers.json" "deploy-$n-1 $n 1 deploy $NOW a" "deploy-$n--db-1 $n--db 3 deploy $NOW c"
service "$n" "CONTAINER_NAME=deploy-$n--db-1" DB_NAME=app DB_USER=app STDIN_FILENAME=app.sql
run --service "$n" || fail "$n: the backup failed"
sleep 1
containers "$STUB/after" "deploy-$n-1 $n 2 deploy $NOW b" "deploy-$n--db-1 $n--db 3 deploy $NOW c"
KEEP_LAST=5 run --service "$n" || fail "$n: the backup failed"
expect "$n" "$n 1 1 2;$n unknown unknown 2;" "an earlier backup keeps its version"

# Storage that lets nothing be deleted: restic tag saves the relabelled copy,
# leaves the original and still exits 0. The listing after it may fail too.
real="$(command -v restic)"
cat > "$W/bin/restic" <<SH
#!/usr/bin/env bash
if [[ "\$1" == snapshots && -e "$STUB/no-list" && -e "$STUB/tagged" ]]; then echo "the storage did not answer" >&2; exit 1; fi
if [[ "\$1" != tag ]]; then exec "$real" "\$@"; fi
touch "$STUB/tagged"
if [[ -e "$STUB/keep" ]]; then cp -R "\$RESTIC_REPOSITORY/snapshots" "$STUB/kept"; fi
"$real" "\$@"; rc=\$?
if [[ -e "$STUB/keep" ]]; then cp -Rn "$STUB/kept/." "\$RESTIC_REPOSITORY/snapshots/"; rm -rf "$STUB/kept"; fi
exit "\$rc"
SH
# shellcheck disable=SC2016  # the stub expands them
printf '#!/usr/bin/env bash\nprintf "%%s|%%s\\n" "$1" "$2" >> "%s/alerts"\n' "$STUB" > "$W/bin/notify"
chmod +x "$W/bin/restic" "$W/bin/notify"
export BACKUP_NOTIFY="$W/bin/notify"
for case in "keep|the original could not be deleted|1" "no-list|the snapshots could not be listed again|1" "none|the record was corrected|0"; do
  IFS='|' read -r fault what want <<< "$case"
  n="tag-$fault"
  rm -f "$STUB/tagged" "$STUB/alerts"; touch "$STUB/$fault" "$STUB/alerts"
  containers "$STUB/containers.json" "deploy-$n-1 $n 1 deploy $NOW a" "deploy-$n--db-1 $n--db 3 deploy $NOW c"
  containers "$STUB/after" "deploy-$n-1 $n 2 deploy $NOW b" "deploy-$n--db-1 $n--db 3 deploy $NOW c"
  service "$n" "CONTAINER_NAME=deploy-$n--db-1" DB_NAME=app DB_USER=app STDIN_FILENAME=app.sql
  KEEP_LAST=5 run --service "$n" || true
  rm -f "$STUB/$fault"
  logged="$(grep -c 'may be wrong' "$W/log" || true)" sent="$(grep -c "Backup of $n: version not known" "$STUB/alerts" || true)"
  if [[ -e "$STUB/tagged" && "$logged" == "$want" && "$sent" == "$want" ]]; then
    pass "$what: $want warning in the log and $want alert"
  else
    tail -15 "$W/log" >&2; fail "$what: $logged in the log and $sent alerts, expected $want"
  fi
done
expect tag-keep "tag-keep 1 1 2;tag-keep unknown unknown 2;" "both copies are there when the original could not be deleted"
rm "$W/bin/restic"

# The list a person reads. A snapshot from outside backup.sh has no time tag,
# and restic's own time is in the zone of the host that saved it.
TZ=Australia/Melbourne restic -r "$W/repo-plansame" backup --quiet --tag plansame-files --time "2026-12-23 09:30:00" "$W/files"
"$FILES/restore.sh" --service plansame --list > "$W/list" 2>&1 || fail "restore.sh --list failed"
widest="$(awk '{ if (length($0) > w) w = length($0) } END { print w }' "$W/list")"
if [[ "$widest" -le 120 ]] && grep -q 'app:1@111111111111  *111111111111$' "$W/list"; then
  pass "restore.sh --list shows the version on a line of at most 120 columns ($widest)"
else
  cat "$W/list" >&2; fail "restore.sh --list is $widest columns wide, or does not show the version"
fi
cat "$W/list"
if grep -q ' 2026-12-22T22:30:00Z ' "$W/list"; then pass "a snapshot with no time tag is listed in UTC"; else fail "a snapshot with no time tag is not listed in UTC"; fi

# The same list for vps-app-restore: restic's own JSON, and nothing else.
if "$FILES/restore.sh" --service plansame --list --json 2> /dev/null | python3 -c '
import json, sys
all = json.load(sys.stdin)
sys.exit(not (all and all[0]["id"] and any("backbar.image=" in t for s in all for t in s["tags"])))'; then
  pass "restore.sh --list --json prints restic's own list"
else
  fail "restore.sh --list --json does not print restic's own list"
fi

# A Docker that never answers: every service is still backed up, soon.
rm -f "$W"/etc/services/*.env "$STUB/calls"
containers "$STUB/containers.json" "deploy-h1-1 h1 1 deploy $NOW a"
for n in h1 h2 h3; do service "$n" "BACKUP_PATHS=$W/files"; done
touch "$STUB/hang"
began=$SECONDS rc=0
VERSION_DOCKER_SECS=2 timeout 90 "$BACKUP" > "$W/log" 2>&1 || rc=$?
took=$(( SECONDS - began ))
rm "$STUB/hang"
if [[ "$rc" == 0 && "$(wc -l < "$STUB/calls")" -eq 1 ]]; then
  pass "a Docker that hangs is asked once in the run, which took $took s"
else
  tail -15 "$W/log" >&2; fail "a hanging Docker: exit $rc after $took s and $(wc -l < "$STUB/calls") calls"
fi
for n in h1 h2 h3; do expect "$n" "$n-files unknown unknown 2;" "$n is backed up while Docker hangs"; done

# A Docker that answers slowly: the run's calls have a total limit.
rm -f "$STUB/calls"
containers "$STUB/containers.json" "deploy-h1-1 h1 1 deploy $NOW a" "deploy-h2-1 h2 1 deploy $NOW b" "deploy-h3-1 h3 1 deploy $NOW c"
echo 2 > "$STUB/slow"
VERSION_TOTAL_SECS=5 run || fail "the backup failed with a slow Docker"
rm "$STUB/slow"
calls="$(wc -l < "$STUB/calls")"
if [[ "$calls" -ge 2 && "$calls" -le 3 ]]; then pass "a slow Docker is asked no more once the total is used"; else fail "a slow Docker was asked $calls times"; fi

exit "$FAILED"
