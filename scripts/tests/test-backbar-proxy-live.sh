#!/usr/bin/env bash
# Run the live proxy tests (scripts/tests/test_backbar_proxy_live.py): the
# pinned Caddy with a rendered bundle, and stand-in app and sign-in services,
# on a throwaway Docker network. Pulls only the two pinned images.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
caddy="$(sed -n 's/^ *image: \(caddy:[^ ]*@sha256:[0-9a-f]*\)$/\1/p' "$root/docker/caddy.base.yml" | head -n1)"
python_image="${BACKBAR_LIVE_PYTHON_IMAGE:-python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3}"

docker image inspect "$caddy" >/dev/null 2>&1 || docker pull --quiet "$caddy" >/dev/null
docker image inspect "$python_image" >/dev/null 2>&1 || docker pull --quiet "$python_image" >/dev/null

BACKBAR_LIVE_REQUIRE=1 exec python3 "$root/scripts/tests/test_backbar_proxy_live.py" "$@"
