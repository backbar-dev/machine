#!/usr/bin/env bash
# Seeds Interlock's store, with the gateway stopped as -seed requires, then
# starts it. $COMPOSE is the compose command run.sh built.
set -euo pipefail
$COMPOSE up -d mailpit
$COMPOSE run --rm --no-deps -e SEED_ALLOW=lab signin -seed /etc/vps-auth/seed.json
$COMPOSE up -d --wait signin
$COMPOSE --profile store up -d store
