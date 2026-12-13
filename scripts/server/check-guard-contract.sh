#!/usr/bin/env bash
#
# check-guard-contract.sh: check this server's guard catalogue,
# apps/auth/auth.caddy, against the guard contract its first line declares,
# with the gateway image the server pins.
#
# The gateway's catalogue starts with "# guard-contract: N", and the gateway
# embeds the exact text of version N of its guard snippets. The renderer
# copies N into the app-roles manifest as "@contract N", which the gateway's
# -check-config compares; that sees only the number. This check compares the
# snippets themselves: `<image> -check-guards FILE` prints each difference
# and exits 1 on any (the gateway's README, "The guard contract").
#
# Dormant until the server adopts the contract: a catalogue whose first line
# carries no marker is reported and passes, and Docker is not needed. A
# server adopts it by pinning a gateway release with -check-guards and copying
# that release's deploy/auth.caddy, in one pull request; a catalogue with the
# marker under an older pin fails here, because that gateway does not know
# the flag.
#
#   bash scaffold/scripts/server/check-guard-contract.sh
#
# It runs the image with no network and only the catalogue mounted, read-only.

set -euo pipefail

ROOT_DIR="${SERVER_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)}"
cd "$ROOT_DIR"

fail() { echo "check-guard-contract: $*" >&2; exit 1; }

CATALOGUE="apps/auth/auth.caddy"
COMPOSE="apps/auth/docker-compose.yml"
if [[ ! -f "$CATALOGUE" ]]; then
  echo "check-guard-contract: no $CATALOGUE; nothing to check"
  exit 0
fi
IFS= read -r first < "$CATALOGUE" || true
first="${first%$'\r'}"
if [[ ! "$first" =~ ^#[[:space:]]*guard-contract ]]; then
  echo "check-guard-contract: dormant: $CATALOGUE declares no guard contract on its first line, so there is nothing to compare yet"
  exit 0
fi
[[ "$first" =~ ^#\ guard-contract:\ [1-9][0-9]*[[:space:]]*$ ]] \
  || fail "$CATALOGUE:1 must read \"# guard-contract: N\", as the gateway's deploy/auth.caddy writes it; got: $first"
[[ -f "$COMPOSE" ]] || fail "$CATALOGUE declares a guard contract, but there is no $COMPOSE to name the gateway image"
IMAGE="$(grep -oE '^[[:space:]]*image:[[:space:]]*[^[:space:]#]+@sha256:[0-9a-f]{64}' "$COMPOSE" | head -1 | sed -E 's/^[[:space:]]*image:[[:space:]]*//')"
[[ -n "$IMAGE" ]] || fail "no digest-pinned image in $COMPOSE"
command -v docker >/dev/null 2>&1 || fail "Docker is needed to run the gateway image for this check"

rc=0
out="$(docker run --rm --network none --read-only --user 65532:65532 \
  -v "$ROOT_DIR/$CATALOGUE:/check/auth.caddy:ro" "$IMAGE" -check-guards /check/auth.caddy 2>&1)" || rc=$?
printf '%s\n' "$out"
if [[ $rc -ne 0 ]]; then
  if grep -q 'flag provided but not defined' <<<"$out"; then
    fail "the pinned gateway ($IMAGE) predates the guard contract, so it cannot check $CATALOGUE. Pin a gateway release with -check-guards in the same change that copies its deploy/auth.caddy."
  fi
  fail "$CATALOGUE does not keep the guard contract it declares (exit $rc). Copy deploy/auth.caddy from the pinned gateway release, keeping this server's own snippets under their own names."
fi
echo "check-guard-contract: OK"
