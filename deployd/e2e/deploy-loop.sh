#!/usr/bin/env bash
# Runs N deploys of the made-up server repo (setup.sh) under continuous
# traffic, each one moving both apps to the other build, and records each
# deploy's result and every unexpected answer the load generator saw.
#
#   sudo bash deploy-loop.sh <loadgen> 100            100 deploys in a row
#   sudo bash deploy-loop.sh <loadgen> 10 --kill      kill each deploy at a random point,
#                                                     then deploy again and show reconcile
#
# Results go to /root/e2e/<run>/: deploys.tsv (one line per deploy),
# load.errors and load.summary (the load generator), and each deploy's log.
set -euo pipefail
loadgen="$1" n="$2" mode="${3:-}"
E=/root/e2e
run="$E/run-$(date -u +%Y%m%dT%H%M%SZ)${mode:+-kill}"
mkdir -p "$run"
W="$E/server"
export GIT_SSH_COMMAND="ssh -i /etc/vps-scaffold/deploy-key -o UserKnownHostsFile=/etc/vps-scaffold/known_hosts"

"$loadgen" -t web.e2e.test/ -t web.e2e.test/healthz -t plain.e2e.test/healthz -w 3 -o "$run/load" &
load_pid=$!
trap 'kill -TERM $load_pid 2>/dev/null || true' EXIT
sleep 5

flip() {  # move both apps to the other build and push a signed commit
  local cur next
  cur="$(sed -n 's/^    image: //p' "$W/apps/web/docker-compose.yml")"
  if [[ "$cur" == "$(cat "$E/image-r1")" ]]; then next="$(cat "$E/image-r2")"; else next="$(cat "$E/image-r1")"; fi
  for a in web plain; do
    sed -i "s|^    image: .*|    image: $next|" "$W/apps/$a/docker-compose.yml"
  done
  git -C "$W" commit -qam "e2e: deploy $1 ($(basename "${next%%@*}"))"
  git -C "$W" push -q origin main
}

printf 'n\tstarted\tseconds\texit\tstate\treconcile\n' >"$run/deploys.tsv"
for i in $(seq 1 "$n"); do
  flip "$i"
  started="$(date -u +%FT%TZ)"; t0=$(date +%s)
  reconcile=""
  if [[ "$mode" == --kill ]]; then
    # Kill the engine with SIGKILL at a random point of its run, then deploy
    # again: the second run must reconcile and finish.
    /usr/local/sbin/vps-deploy >"$run/deploy-$i-killed.log" 2>&1 &
    dpid=$!
    sleep $(( (RANDOM % 100) + 2 ))
    pkill -KILL -f '^/usr/local/sbin/vps-deployd' || true
    # Wait for this deploy only: a bare wait would also wait for the load
    # generator, which runs until the end.
    wait "$dpid" || true
    echo "--- killed at $(date -u +%FT%TZ)" >>"$run/deploy-$i-killed.log"
  fi
  rc=0
  /usr/local/sbin/vps-deploy >"$run/deploy-$i.log" 2>&1 || rc=$?
  if grep -q 'Reconciling before anything else' "$run/deploy-$i.log"; then
    reconcile="$(grep -m1 '^vps-deployd: reconciled\|^vps-deployd: A deploy cannot start' "$run/deploy-$i.log" | cut -c1-300)"
  fi
  state="$(/usr/local/sbin/vps-deployd status | jq -r .state)"
  printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$i" "$started" "$(( $(date +%s) - t0 ))" "$rc" "$state" "$reconcile" >>"$run/deploys.tsv"
  echo "deploy $i: exit $rc, $state, $(( $(date +%s) - t0 )) s ${reconcile:+(reconciled)}"
  # A deploy that failed for a reason the next one cannot fix stops the run.
  if [[ "$rc" -ne 0 && "$mode" != --kill ]]; then
    echo "deploy $i failed; see $run/deploy-$i.log" >&2
    break
  fi
done
sleep 5
kill -TERM "$load_pid"; wait "$load_pid" || true
trap - EXIT

echo
echo "Run: $run"
echo "Deploys: $(($(wc -l <"$run/deploys.tsv") - 1)), by exit code:"
tail -n +2 "$run/deploys.tsv" | cut -f4 | sort | uniq -c
echo "Candidates left: $(docker ps -aq --filter label=vps-scaffold.candidate-of | wc -l)"
jq -r '.targets | to_entries[] | "\(.key): \(.value.requests) requests, \(.value.unexpected) unexpected, releases \(.value.releases)"' "$run/load.summary"
