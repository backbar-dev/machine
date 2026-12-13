#!/usr/bin/env bash
# The vps-deployd end-to-end run (docs/deploy-engine.md, "Testing") on a
# Hetzner drill box (scripts/drillbox, docs/maintainers/drill-boxes.md): the
# rig (setup.sh), then the continuity scenarios (continuity.sh: CRM-008,
# HB-008 and HB-031), then the two negative controls, then the box is deleted.
# Heavy runs no longer go on a laptop VM.
#
#   bash deployd/e2e/run.sh <scaffold-commit> [--box NAME] [--quick] [--keep] [--only SCENARIO]...
#
# --quick runs 5 blue/green and 2 stop-first deploys instead of 50 and 10.
# --keep leaves the box up (scripts/drillbox/drillbox down --name NAME).
# The scaffold commit must be on a branch of backbar-dev/machine on
# GitHub, since the rig's server repo takes it as a submodule. The engine,
# its deliberately broken twin (-tags e2e_broken) and the load generator are
# built from this working tree. Results are copied to deployd/e2e/results/
# (gitignored); each scenario's summary.txt and check.txt say what happened.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
base="$(cd "$here/../.." && pwd)"
commit="${1:?give the scaffold commit}"; shift
box="deployd-e2e" bg=50 sf=10 keep=0 only=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --box) box="$2"; shift 2 ;;
    --quick) bg=5 sf=2; shift ;;
    --keep) keep=1; shift ;;
    --only) only="$only $2"; shift 2 ;;
    *) echo "run.sh: unknown option $1" >&2; exit 2 ;;
  esac
done
GO_IMAGE="$(sed -n 's/^GO_IMAGE="\(.*\)"$/\1/p' "$base/deployd/build.sh")"
drillbox="$base/scripts/drillbox/drillbox"

mkdir -p "$base/deployd/dist" "$here/results"
docker run --rm -v "$base/deployd":/src -w /src -e CGO_ENABLED=0 -e GOOS=linux -e GOARCH=amd64 "$GO_IMAGE" sh -c '
  go build -trimpath -o dist/vps-deployd-e2e ./cmd/vps-deployd &&
  go build -trimpath -tags e2e_broken -o dist/vps-deployd-e2e-broken ./cmd/vps-deployd &&
  go build -trimpath -o dist/loadgen ./e2e/loadgen'

"$drillbox" up --name "$box" --ttl 4h >"$here/results/box-$box.json"
cfg="$HOME/.local/state/backbar/drillbox/$box/ssh_config"
on() { ssh -F "$cfg" "drill-$box" "$@"; }
if [[ $keep -eq 0 ]]; then
  trap '"$drillbox" down --name "$box" >/dev/null 2>&1 || true' EXIT
fi

# The tree the rig reads (setup.sh, recordsapp, the templates), without .git
# and without macOS metadata files.
on 'rm -rf /root/scaffold && mkdir -p /root/scaffold /root/e2e'
COPYFILE_DISABLE=1 tar --no-xattrs -C "$base" --exclude .git --exclude deployd/dist --exclude deployd/e2e/results -czf - . \
  | on 'tar -xzf - -C /root/scaffold'
for b in vps-deployd-e2e vps-deployd-e2e-broken loadgen; do
  on "cat >/root/e2e/$b && chmod 0755 /root/e2e/$b" <"$base/deployd/dist/$b"
done

# The run itself is detached on the box, so a dropped connection does not
# stop it; this side waits for it, retrying ssh, then fetches the results.
on "systemd-run --unit=deployd-e2e --collect bash /root/scaffold/deployd/e2e/remote.sh $commit $bg $sf$only"
while :; do
  sleep 60
  st="$(on 'cat /root/e2e/status 2>/dev/null; systemctl is-active deployd-e2e 2>/dev/null' 2>/dev/null || echo unreachable)"
  case "$st" in
    PASS*|FAIL*) break ;;
    *inactive*|*failed*) echo "run.sh: the run stopped without a status"; break ;;
  esac
  on 'grep "^== " /root/e2e/run.log | tail -1' 2>/dev/null || true
done
on 'cat /root/e2e/run.log' >"$here/results/run-$box.log" 2>/dev/null || true
grep -E '^== |RESULT|^(PASS|FAIL|N/A|NOTE) [0-9]|must|did not fail|FAIL:' "$here/results/run-$box.log" || true
status=1; [[ "$st" == PASS* ]] && status=0
on 'tar -C /root/e2e -czf - --exclude tpl --exclude server --exclude "vps-deployd-*" --exclude loadgen .' \
  >"$here/results/e2e-$(date -u +%Y%m%dT%H%M%SZ).tar.gz"
echo "run.sh: results in $here/results; overall: $([[ $status -eq 0 ]] && echo PASS || echo FAIL)"
exit "$status"
