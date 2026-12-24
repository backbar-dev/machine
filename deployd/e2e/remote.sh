#!/usr/bin/env bash
# remote.sh: the whole end-to-end run on the drill box, as root, detached
# from the ssh session that starts it (run.sh starts it with systemd-run, so a
# dropped connection does not stop it). It writes /root/e2e/run.log and, at
# the end, /root/e2e/status (PASS or FAIL).
#   remote.sh <scaffold-commit> <blue/green deploys> <stop-first deploys> [SCENARIO ...]
# With scenarios named, only those run (after setup), in the order given.
set -uo pipefail
commit="$1" bg="$2" sf="$3"; shift 3
only=("$@")
E=/root/e2e here=/root/scaffold/deployd/e2e
exec >>"$E/run.log" 2>&1
rm -f "$E/status"
echo "== setup"
if ! bash "$here/setup.sh" "$commit" /root/scaffold "$E/vps-deployd-e2e"; then
  echo FAIL >"$E/status"; exit 1
fi
status=PASS
step() {
  echo "== $*"
  bash "$here/continuity.sh" "$E/loadgen" "$@" || status=FAIL
}
if [[ ${#only[@]} -gt 0 ]]; then
  for sc in "${only[@]}"; do
    case "$sc" in
      bluegreen) step bluegreen "$bg" ;;
      stopfirst) step stopfirst "$sf" ;;
      broken) install -m 0750 "$E/vps-deployd-e2e-broken" /usr/local/sbin/vps-deployd; step broken 5
              install -m 0750 "$E/vps-deployd-e2e" /usr/local/sbin/vps-deployd ;;
      *) step "$sc" ;;
    esac
  done
  echo "== $status"; echo "$status" >"$E/status"; exit 0
fi
step bluegreen "$bg"
step stopfirst "$sf"
step unhealthy
step rollback
# The negative control for the drain: the broken engine must be noticed.
install -m 0750 "$E/vps-deployd-e2e-broken" /usr/local/sbin/vps-deployd
step broken 5
install -m 0750 "$E/vps-deployd-e2e" /usr/local/sbin/vps-deployd
step reset-records
step hb031-added
step reset-records
step hb031-renamed
step reset-records
step hb031-control
echo "== $status"
echo "$status" >"$E/status"
