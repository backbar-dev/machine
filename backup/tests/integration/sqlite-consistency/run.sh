#!/usr/bin/env bash
# run.sh: the handbook's HB-021 (concurrent SQLite checkpoints) and HB-022
# (live database backup consistency) against the backup's own snapshot
# step, sqlite-snapshot.py, on synthetic data in Docker.
#
# A writer on the kit's SQLite engine (modernc.org/sqlite) commits numbered
# rows in WAL mode and checkpoints as it goes. While it writes, the host's
# Python (Ubuntu 24.04's, the servers' own) takes ROUNDS snapshots with
# sqlite-snapshot.py, and verify.py checks each copy: it opens, its
# integrity and foreign keys are clean, its rows are a gap-free prefix, and
# it holds every commit acknowledged before the copy began. A failed copy
# must leave no promoted file.
#
#   run.sh [--naive] [ROUNDS]
#
# --naive is the negative control: the database file is copied with cp,
# as a backup that ignored the -wal file would, and verify.py must fail.
#
# Needs Docker, the Go image the security lab pins, and an image with
# Ubuntu 24.04's python3 (UBUNTU_PY_IMAGE).
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$HERE/../../../.." && pwd)
GO_IMAGE=${GO_IMAGE:-golang:1.27.4-bookworm@sha256:ce59b41415e2524ae99926fe1f37ce48ba8c194dcbd2a56a65436cdcefa2bd34}
UBUNTU_PY_IMAGE=${UBUNTU_PY_IMAGE:?name an image with Ubuntu 24.04 and python3}
naive=0
if [[ ${1:-} == --naive ]]; then naive=1; shift; fi
ROUNDS=${1:-30}
work=$(mktemp -d)
vol=hb021-$$
writer=hb021-writer-$$
# shellcheck disable=SC2329  # run by the EXIT trap
cleanup() {
  docker rm -f "$writer" >/dev/null 2>&1 || true
  docker volume rm -f "$vol" >/dev/null 2>&1 || true
  # The writer's container fills the module cache as root, which a Linux
  # host's user cannot delete, so the container's image deletes it.
  docker run --rm -v "$work:/w" "$GO_IMAGE" rm -rf /w/gomod >/dev/null 2>&1 || true
  rm -rf "$work" || true
}
trap cleanup EXIT
docker volume create "$vol" >/dev/null
mkdir -p "$work/gomod"
[[ -d ${GOMODCACHE_HOST:-} ]] && cp -R "$GOMODCACHE_HOST/." "$work/gomod/" 2>/dev/null || true
echo "building and starting the writer"
docker run -d --name "$writer" -v "$vol:/data" -v "$HERE/writer:/src:ro" -v "$work/gomod:/gomod" \
  -e GOMODCACHE=/gomod -e GOFLAGS=-mod=mod -e GOTOOLCHAIN=local -e CGO_ENABLED=0 -w /tmp "$GO_IMAGE" \
  bash -c 'cp -R /src /tmp/w && cd /tmp/w && go mod tidy >/dev/null 2>&1 && go build -o /tmp/writer . && exec /tmp/writer /data' >/dev/null
for _ in $(seq 1 120); do
  docker exec "$writer" sh -c 'test -s /data/ack.log' 2>/dev/null && break
  sleep 1
done
docker exec "$writer" sh -c 'test -s /data/ack.log' || { docker logs "$writer" | tail -20; echo "the writer did not start"; exit 2; }
failed=0 errors=0
test -f "$REPO/ansible/roles/backup/files/sqlite-snapshot.py" || { echo "error: sqlite-snapshot.py not found under $REPO"; exit 2; }
for r in $(seq 1 "$ROUNDS"); do
  out=$(docker run --rm -v "$vol:/data" -v "$REPO/ansible/roles/backup/files:/b:ro" -v "$HERE:/t:ro" -e NAIVE="$naive" -e R="$r" "$UBUNTU_PY_IMAGE" bash -c '
    set -e
    acked=$(wc -l < /data/ack.log)
    mkdir -p /stage
    if [ "$NAIVE" = 1 ]; then
      mkdir -p /stage/data && cp /data/app.db /stage/data/app.db
    else
      python3 /b/sqlite-snapshot.py /stage /data/app.db >/dev/null
    fi
    test ! -e /stage/data/app.db.partial || { echo "FAIL  a partial copy was left behind"; exit 1; }
    python3 /t/verify.py /stage/data/app.db "$acked"
  ' 2>&1) || true
  case $out in
    ok*) ;;
    FAIL*) failed=$((failed + 1)) ;;
    *) errors=$((errors + 1)) ;;
  esac
  echo "  round $r: $out"
done
rows=$(docker exec "$writer" sh -c 'wc -l < /data/ack.log')
echo "the writer committed $rows numbered rows during the run; $failed of $ROUNDS copies failed; $errors could not be checked"
sqlite=$(docker run --rm "$UBUNTU_PY_IMAGE" python3 -c 'import sqlite3;print(sqlite3.sqlite_version)')
echo "versions: snapshot and oracle SQLite $sqlite (python3 in $UBUNTU_PY_IMAGE); writer modernc.org/sqlite v1.63.0"
(( errors > 0 )) && exit 2
exit $(( failed > 0 ? 1 : 0 ))
