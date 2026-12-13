#!/usr/bin/env bash
# handbook-fixtures.sh: the owner's reviewer handbook cases that need Docker
# but not the security lab, each run with its negative control, so that a
# broken harness cannot pass unnoticed.
#
#   handbook-fixtures.sh [hugo|sqlite]...   (default: both)
#
# hugo    HB-024 and HB-025, hugo-sandbox/run.sh. The check must pass on
#         HUGO_IMAGE; --open (every policy opened) must fail it; and Hugo
#         0.168.0 must fail it, on the javascript: link alone
#         (GHSA-3gh5-7438-xc5j, register CRM-013), the one check that --open
#         does not reach.
# sqlite  HB-021 and HB-022, backup/tests/integration/sqlite-consistency.
#         The snapshot check must pass; --naive (the database copied with cp,
#         ignoring its -wal file) must fail it.
#
# A check exits 0 when it holds, 1 when it fails and 2 when its harness
# could not run. A control that exits 2, or 0, is not a detection. This
# script exits 0 when every check passes and every control fails as it
# should, and 1 otherwise.
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
UBUNTU_PY_IMAGE=${UBUNTU_PY_IMAGE:-geerlingguy/docker-ubuntu2404-ansible:latest@sha256:8de35547f579463b406ebd4bbac9e06d30d6fe5adb44c529582a71f854d639a1}
HUGO_IMAGE=${HUGO_IMAGE:-ghcr.io/gohugoio/hugo:v0.171.1@sha256:1c89f0304273b880e31c912a3bdadd2654d9cd2bbcb1de1b9c53381bb1c8034a}
HUGO_OLD_IMAGE=ghcr.io/gohugoio/hugo:v0.168.0@sha256:1fb8fe7f417abd5802d86747d297728aa48078d763159e7dff6559fe3f8bb8e7
export UBUNTU_PY_IMAGE WITNESS_IMAGE=$UBUNTU_PY_IMAGE
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
bad=0

# run NAME WANT CMD... runs a check or a control and compares its exit
# status with WANT (0 for a check, 1 for a control).
run() {
  local name=$1 want=$2 rc=0
  shift 2
  echo "--- $name"
  "$@" >"$out/log" 2>&1 || rc=$?
  grep -E '^ *(ok|FAIL|round [0-9]+: FAIL)|copies failed|^error' "$out/log" | tail -12 || true
  if [[ $rc == "$want" ]]; then
    echo "    as expected (exit $rc)"
  else
    echo "    NOT as expected: exit $rc, wanted $want"
    tail -20 "$out/log"
    bad=1
  fi
  cp "$out/log" "$out/last.log"
}

hugo() {
  local s=$HERE/hugo-sandbox/run.sh
  run "HB-024/025 on $HUGO_IMAGE" 0 env HUGO_IMAGE="$HUGO_IMAGE" bash "$s"
  run "HB-024/025 negative control: every policy opened" 1 env HUGO_IMAGE="$HUGO_IMAGE" bash "$s" --open
  run "HB-024/025 negative control: Hugo 0.168.0" 1 env HUGO_IMAGE="$HUGO_OLD_IMAGE" bash "$s"
  # 0.168.0 must fail on the javascript: link and on nothing else.
  local fails
  fails=$(grep -c '^  FAIL' "$out/last.log" || true)
  if [[ $fails != 1 ]] || ! grep -q '^  FAIL  content cannot put a javascript: URL' "$out/last.log"; then
    echo "    NOT as expected: Hugo 0.168.0 should fail the javascript: link check alone ($fails failed)"
    bad=1
  fi
}

sqlite() {
  local s=$REPO/backup/tests/integration/sqlite-consistency/run.sh
  run "HB-021/022: live snapshots under concurrent writes and checkpoints" 0 bash "$s" 20
  run "HB-021/022 negative control: the database copied with cp" 1 bash "$s" --naive 12
}

cases=("$@")
[[ ${#cases[@]} -gt 0 ]] || cases=(hugo sqlite)
for c in "${cases[@]}"; do
  case $c in
    hugo) hugo ;;
    sqlite) sqlite ;;
    *) echo "unknown case $c (hugo or sqlite)"; exit 2 ;;
  esac
done
if [[ $bad != 0 ]]; then
  echo "handbook-fixtures: a check failed, or a negative control did not make its check fail"
  exit 1
fi
echo "handbook-fixtures: every check passed and every negative control was detected"
