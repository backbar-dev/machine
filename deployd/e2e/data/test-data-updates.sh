#!/usr/bin/env bash
# Runs drill.py (updates that change data) with the real engine, inside a
# privileged Docker-in-Docker container of its own. It touches no other
# container, and removes the machine and its volume at the end.
#
#   bash deployd/e2e/data/test-data-updates.sh [SCENARIO]...
#
# Needs Docker, and vps-deployd built into deployd/dist (deployd/build.sh),
# or VPS_DEPLOYD naming another Linux build.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
arch="$(docker version --format '{{.Server.Arch}}')"
engine="${VPS_DEPLOYD:-$here/../../dist/vps-deployd-linux-$arch}"
[[ -f "$engine" ]] || { echo "Build the engine first: bash deployd/build.sh" >&2; exit 1; }
name="backbar-data-e2e-$$"
# shellcheck disable=SC2329  # called by the trap
cleanup() { docker rm -f -v "$name" > /dev/null 2>&1 || true; docker image rm "$name" > /dev/null 2>&1 || true; }
trap cleanup EXIT
docker build -q -t "$name" "$here" > /dev/null
docker run -d --privileged --cpus "${E2E_CPUS:-2}" --name "$name" -e DOCKER_TLS_CERTDIR= "$name" \
  ${DOCKER_HUB_MIRROR:+--registry-mirror="$DOCKER_HUB_MIRROR"} > /dev/null
docker cp -q "$here/../../../pins/interlock.json" "$name:/e2e/interlock.json"
docker cp -q "$here/../../../docker/caddy.base.yml" "$name:/e2e/caddy.base.yml"
docker cp -q "$here/../../../docker/run-caddy.sh" "$name:/e2e/run-caddy.sh"
docker cp -q "$engine" "$name:/usr/local/sbin/vps-deployd"
docker exec "$name" sh -euc '
  mkdir -p /usr/local/lib/vps-scaffold /etc/vps-scaffold /opt/deploy-releases /var/lib/vps-deploy
  install -m 755 /e2e/vps-release /usr/local/sbin/vps-release
  printf "#!/bin/sh\ncd \"\$1\"; shift; exec env COMPOSE_PROJECT_NAME=deploy \"\$@\"\n" > /usr/local/lib/vps-scaffold/vps-compose-project
  printf "#!/bin/sh\nprintf \"%%s\\\\n%%s\\\\n\" \"\$1\" \"\$2\" >> /tmp/alerts; echo sent\n" > /usr/local/bin/vps-notify
  printf "#!/bin/sh\nexit 0\n" > /usr/local/sbin/vps-deploy-stack-gate
  printf "#!/bin/sh\n[ -e /tmp/fail-probes ] || exit 0\necho notes.e2e.test > \"\$VPS_DEPLOY_PROBES_FAILED_FILE\"\nexit 1\n" > /usr/local/sbin/vps-deploy-probes
  chmod 755 /usr/local/lib/vps-scaffold/vps-compose-project /usr/local/bin/vps-notify /usr/local/sbin/*
  echo DEPLOY_PRIVATE_CHECK_SEC=60 > /etc/vps-scaffold/release.env
  n=0; until docker info > /dev/null 2>&1; do n=$((n + 1)); [ "$n" -lt 90 ]; sleep 1; done'
docker exec "$name" python3 -u /e2e/drill.py "$@"
