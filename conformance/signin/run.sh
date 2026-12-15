#!/usr/bin/env bash
# Runs the sign-in conformance suite (A10.7) against one sign-in service.
#
#   bash conformance/signin/run.sh [--service interlock] [--keep] [--only 1,5,20]
#
# The service's own settings come from the environment: for Interlock,
# INTERLOCK_IMAGE names a locally built image. The suite prints one line per
# case and exits 1 when any case fails.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)

service=interlock keep=0 only=""
while [[ $# -gt 0 ]]; do
  case $1 in
    --service) service=$2; shift 2 ;;
    --keep) keep=1; shift ;;
    --only) only=$2; shift 2 ;;
    *) echo "run.sh: unknown argument $1" >&2; exit 2 ;;
  esac
done
[[ -d $here/services/$service ]] || { echo "run.sh: no adapter for the service $service in services/" >&2; exit 2; }
python3 -c 'import playwright' 2>/dev/null || {
  echo "run.sh: Playwright is missing. Install it with:" >&2
  echo "  python3 -m pip install -r $here/requirements.txt && python3 -m playwright install chromium webkit" >&2
  exit 2
}

export CONF_PROJECT=${CONF_PROJECT:-conf5}
export CONF_DOMAIN=${CONF_DOMAIN:-conformance.localhost}
export CONF_PORT=${CONF_PORT:-9655}
export CONF_HITS_PORT=${CONF_HITS_PORT:-9656}
export CONF_MAIL_PORT=${CONF_MAIL_PORT:-9657}
export CONF_NET=${CONF_NET:-10.207.55}
work=${CONF_WORK:-$(mktemp -d "${TMPDIR:-/tmp}/signin-conformance.XXXXXX")}
export CONF_PROXY_DIR=$work/proxy CONF_SERVICE_DIR=$work/service
fixture=$here/fixture/fixture.json

# The proxy. Any renderer that writes a Caddy configuration for the fixture
# into a directory will do; the stand-in is the revision 7 bench renderer.
"${CONF_PROXY_RENDER:-$here/proxy/standin/render.sh}" "$fixture" "$CONF_PROXY_DIR"

COMPOSE="docker compose -p $CONF_PROJECT --project-directory $here -f $here/compose.yml -f $here/services/$service/compose.yml"
export COMPOSE
# shellcheck disable=SC2329 # called by the EXIT trap
down() { $COMPOSE --profile store down -v --remove-orphans >/dev/null 2>&1 || true; }
if [[ $keep == 0 ]]; then trap down EXIT; fi

$COMPOSE up -d caddy echo probe >"$work/up.log" 2>&1 || { tail -30 "$work/up.log" >&2; exit 2; }

# The suite's own address, as the proxy sees it, becomes the network 'here'.
addr=""
for _ in $(seq 1 30); do
  addr=$(curl -sk --resolve "alpha.$CONF_DOMAIN:$CONF_PORT:127.0.0.1" "https://alpha.$CONF_DOMAIN:$CONF_PORT/" \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["headers"]["X-Forwarded-For"][0].split(",")[-1].strip())' 2>/dev/null) && break
  sleep 1
done
[[ -n $addr ]] || { echo "run.sh: the proxy did not answer at port $CONF_PORT" >&2; $COMPOSE logs caddy | tail -20 >&2; exit 2; }
export CONF_CLIENT_ADDR=$addr

python3 -I "$here/services/$service/prepare.py" "$fixture" "$CONF_SERVICE_DIR"
bash "$here/services/$service/start.sh" >"$work/start.log" 2>&1 || { tail -30 "$work/start.log" >&2; exit 2; }

status=0
python3 -I "$here/suite/run.py" --fixture "$fixture" --service "$service" --only "$only" \
  --evidence "${CONF_EVIDENCE:-$work/evidence.txt}" || status=$?
if [[ $keep == 1 ]]; then echo "The stack is still running as Compose project $CONF_PROJECT; work directory $work."; fi
exit $status
