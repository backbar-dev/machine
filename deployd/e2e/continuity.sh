#!/usr/bin/env bash
# continuity.sh: CRM-008, HB-008 and HB-031 on the rig (setup.sh), as root.
# Each scenario runs deploys of the records app under continuous traffic
# (writers, readers, a 20-second stream always in flight, plain GETs), then
# dumps the app's records and runs check-continuity.py over the request log,
# the dump and the engine's journal.
#
#   sudo bash continuity.sh <loadgen> bluegreen 50    50 blue/green deploys
#   sudo bash continuity.sh <loadgen> stopfirst 10    10 stop-first deploys
#   sudo bash continuity.sh <loadgen> unhealthy       a candidate that never becomes ready
#   sudo bash continuity.sh <loadgen> hb031-compatible    an added column, rolled back
#   sudo bash continuity.sh <loadgen> hb031-incompatible  a renamed column: held, never rolled back
#   sudo bash continuity.sh <loadgen> hb031-control       the renamed column declared compatible: must FAIL
#   sudo bash continuity.sh <loadgen> broken 5        with the e2e_broken engine (no drain): must FAIL
#
# The hb031-incompatible and hb031-control scenarios leave the table in its
# renamed form, so they run last, each after reset-records, which empties the
# records app's volume and brings r1 back:
#   sudo bash continuity.sh <loadgen> reset-records A scenario whose result is the expected one exits 0; the
# two controls expect the check to fail. Results go to /root/e2e/<scenario>-<time>/.
set -uo pipefail
loadgen="$1" scenario="$2" n="${3:-1}"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
E=/root/e2e W="$E/server"
run="$E/$scenario-$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$run"
export GIT_SSH_COMMAND="ssh -i /etc/vps-scaffold/deploy-key -o UserKnownHostsFile=/etc/vps-scaffold/known_hosts"
C="$W/apps/records/docker-compose.yml"
say() { echo "$(date -u +%T) $*" | tee -a "$run/summary.txt"; }

set_image()     { sed -i "s|^    image: .*|    image: $(cat "$E/records-$1")|" "$C"; }
set_label()     { sed -i "s|^      vps-scaffold.deploy.$1: .*|      vps-scaffold.deploy.$1: $2|" "$C"; }
set_env()       { sed -i "s|^      $1: .*|      $1: \"$2\"|" "$C"; }
push() { git -C "$W" commit -qam "e2e: $1" && git -C "$W" push -q origin main; }
deploy() {  # deploy NAME: one deploy; prints its exit and the engine's state
  local rc=0
  [[ -n "${load_pid:-}" ]] && clock_mark "before $1"
  /usr/local/sbin/vps-deploy >"$run/$1.log" 2>&1 || rc=$?
  echo "$rc $(/usr/local/sbin/vps-deployd status | python3 -c 'import json,sys; print(json.load(sys.stdin).get("state"))')"
}
other() { for f in "$E"/records-r1 "$E"/records-r2; do [[ "$(cat "$f")" != "$(sed -n 's/^    image: //p' "$C")" ]] && basename "$f" | sed 's/records-//' && return; done; }

# clock_mark NAME appends the wall clock, the monotonic clock and the
# timesync offset to $run/clock.jsonl: at the start and end of the traffic
# and before each deploy under it. check-continuity.py compares each mark
# with the one before it, so a step out and back within the run is caught
# too: a wall clock that stepped makes every time comparison unsafe, so the
# run fails.
clock_mark() {
  local off
  off="$(timedatectl timesync-status 2>/dev/null | sed -n 's/^ *Offset: *//p' | head -n1)"
  python3 -I -c 'import json, sys, time; print(json.dumps({"mark": sys.argv[1], "wall": time.time(), "mono": time.monotonic(), "offset": sys.argv[2]}))' \
    "$1" "${off:-unknown}" >>"$run/clock.jsonl"
}
start_load() {
  "$loadgen" -t records.e2e.test/healthz -t web.e2e.test/ -w 1 -o "$run/load" -log "$run/requests.jsonl" \
    -records records.e2e.test -writers 3 -h2writers 3 -readers 2 -stream records.e2e.test -run "$scenario-$$" &
  clock_mark start
  load_pid=$!
  sleep 25   # a stream is in flight before the first deploy
}
stop_load() {
  kill -TERM "$load_pid"; wait "$load_pid" 2>/dev/null
  clock_mark end
  sleep 30   # the job queue finishes the last fiftieth records
  curl -s -k --resolve records.e2e.test:443:127.0.0.1 -o "$run/dump.json" -w '%{http_code}' https://records.e2e.test/records/all >"$run/dump.status"
  if [[ "$(cat "$run/dump.status")" != 200 ]]; then
    python3 -c 'import json,sys; print(json.dumps({"error": open(sys.argv[1], errors="replace").read()[:300], "records": [], "job_runs": []}))' "$run/dump.json" >"$run/dump.err.json"
    mv "$run/dump.err.json" "$run/dump.json"
  fi
}
check() {  # check [check-continuity options]
  python3 "$here/check-continuity.py" --log "$run/requests.jsonl" --dump "$run/dump.json" \
    --journal /var/lib/vps-deploy/journal --clock "$run/clock.jsonl" "$@" | tee "$run/check.txt"
  return "${PIPESTATUS[0]}"
}

case "$scenario" in
  bluegreen|stopfirst|broken)
    strategy=blue-green; [[ "$scenario" == stopfirst ]] && strategy=stop-first
    set_label strategy "$strategy"; set_env FAIL_ROOT 0; set_env NEVER_READY 0
    push "records on $strategy" && say "setting $strategy: $(deploy setup)"
    start_load
    for i in $(seq 1 "$n"); do
      set_image "$(other)"; push "$scenario deploy $i"
      say "deploy $i: $(deploy "deploy-$i")"
    done
    stop_load
    check; rc=$?
    if [[ "$scenario" == broken ]]; then
      [[ $rc -eq 1 ]] && say "broken engine: the check FAILED, as it must" && exit 0
      say "broken engine: the check did not fail (exit $rc); the harness cannot see a missing drain"; exit 1
    fi
    set_label strategy blue-green; push "records back on blue-green"; deploy reset >/dev/null
    say "check: exit $rc"; exit "$rc" ;;

  unhealthy)
    set_env FAIL_ROOT 0; set_env NEVER_READY 0
    start_load
    set_image rbad; set_env NEVER_READY 1; push "a candidate that never becomes ready"
    say "unhealthy deploy: $(deploy unhealthy)"
    stop_load
    check --forbid-release e2e-rbad; rc=$?
    say "live: $(/usr/local/sbin/vps-release current | cut -c1-7), held: $(/usr/local/sbin/vps-release held | cut -c1-7)"
    set_image r1; set_env NEVER_READY 0; push "back to r1"; say "recovery: $(deploy recovery)"
    say "check: exit $rc"; exit "$rc" ;;

  hb031-compatible)
    set_label migration compatible; set_env FAIL_ROOT 0; set_env NEVER_READY 0
    start_load
    set_image r2a; set_env FAIL_ROOT 1; push "an added column, and a root that fails its probe"
    say "deploy r2a: $(deploy r2a)"
    grep -E 'rolling back|rolled back|live again' "$run/r2a.log" | cut -c1-200 | while read -r l; do say "  $l"; done
    sleep 20   # the restored release serves writers and readers for a while
    stop_load
    check --rollback-window; rc=$?
    say "schema seen by the restored release: $(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("schema"))' "$run/dump.json")"
    set_env FAIL_ROOT 0; set_image r1; push "fixed forward on r1"; say "fix forward: $(deploy fix)"
    say "check: exit $rc"; exit "$rc" ;;

  hb031-incompatible|hb031-control)
    declared=incompatible; [[ "$scenario" == hb031-control ]] && declared=compatible
    set_label migration "$declared"; set_env FAIL_ROOT 0; set_env NEVER_READY 0
    start_load
    set_image r2b; set_env FAIL_ROOT 1; push "a renamed column, declared $declared, and a root that fails its probe"
    tip="$(git -C "$W" rev-parse HEAD)"
    say "deploy r2b: $(deploy r2b)"
    grep -E 'incompatible|rolling back|live again|has not been rolled back' "$run/r2b.log" | cut -c1-260 | while read -r l; do say "  $l"; done
    sleep 20
    stop_load
    live="$(/usr/local/sbin/vps-release current)"
    if [[ "$scenario" == hb031-incompatible ]]; then
      ok=1
      [[ "$live" == "$tip" ]] || { say "FAIL: the deploy was rolled back onto data the previous release cannot read"; ok=0; }
      grep -q 'declares an incompatible migration' "$run/r2b.log" || { say "FAIL: the explicit message is missing"; ok=0; }
      [[ "$(/usr/local/sbin/vps-release held)" == "$tip" ]] || { say "FAIL: the commit is not held"; ok=0; }
      check --rollback-window; rc=$?
      say "held live with the explicit message: $ok; check: exit $rc"
      [[ $ok -eq 1 && $rc -eq 0 ]]; exit $?
    fi
    say "control: live $(echo "$live" | cut -c1-7), tip $(echo "$tip" | cut -c1-7)"
    check --rollback-window; rc=$?
    [[ $rc -eq 1 ]] && say "control: the check FAILED, as it must" && exit 0
    say "control: the check did not fail (exit $rc)"; exit 1 ;;

  reset-records)
    /usr/local/sbin/vps-release unhold >/dev/null 2>&1 || true
    docker compose -p deploy rm -sf records >/dev/null 2>&1 || docker rm -f deploy-records-1 >/dev/null 2>&1 || true
    docker volume rm deploy_records_data >/dev/null
    set_image r1; set_label migration compatible; set_label strategy blue-green
    set_env FAIL_ROOT 0; set_env NEVER_READY 0; push "records reset to r1 on an empty volume"
    say "reset: $(deploy reset)"; exit 0 ;;

  *) echo "continuity.sh: unknown scenario $scenario" >&2; exit 2 ;;
esac
