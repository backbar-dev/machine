#!/usr/bin/env bash
# Tests for scripts/server/check-image-pins.sh against a throwaway server repo.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
fails=0
ok() { echo "ok   $*"; }
bad() { echo "FAIL $*"; fails=$((fails + 1)); }
run() { out="$(SERVER_ROOT="$TMP" bash "$REPO/scripts/server/check-image-pins.sh" 2>&1)"; }

mkdir -p "$TMP/apps/a"
printf 'include:\n  - apps/a/docker-compose.yml\n' > "$TMP/docker-compose.yml"
printf 'services:\n  a:\n    image: example/a:1@sha256:%064d\n' 0 > "$TMP/apps/a/docker-compose.yml"
printf '#!/bin/sh\n# docker run --rm alpine true is how this was once done\n' > "$TMP/apps/a/deploy.sh"
if run; then ok "a docker run in a hook comment is not flagged"; else bad "a docker run in a hook comment is not flagged"; echo "$out"; fi

echo 'docker run --rm alpine true' >> "$TMP/apps/a/deploy.sh"
if run; then bad "an unpinned docker run in a hook fails"
elif [[ "$(tail -n1 <<<"$out")" == "Image pin checks FAILED"* ]]; then ok "an unpinned docker run fails, with the verdict as the last line"
else bad "the verdict is the last line"; echo "$out"; fi

printf 'services:\n  a:\n    image: example/a:1  # @sha256:not-really\n' > "$TMP/apps/a/docker-compose.yml"
printf '#!/bin/sh\n' > "$TMP/apps/a/deploy.sh"
if run; then bad "a digest in a trailing comment does not count"; else ok "a digest in a trailing comment does not count"; fi

# The gateway's digest beside the one Machine was tested with: a warning only.
pin="$(sed -n 's/.*"image_digest": "\(.*\)".*/\1/p' "$REPO/pins/interlock.json")"
mkdir -p "$TMP/apps/auth"; printf 'include:\n  - apps/auth/docker-compose.yml\n' > "$TMP/docker-compose.yml"
printf 'services:\n  a:\n    image: example/a:1@sha256:%064d\n' 0 > "$TMP/apps/a/docker-compose.yml"
gateway() { printf 'services:\n  cache:\n    image: example/cache:1@sha256:%064d\n  auth:\n    image: ghcr.io/backbar-dev/interlock:latest@%s\n' 0 "$1" > "$TMP/apps/auth/docker-compose.yml"; }
gateway "$pin"
if run && [[ "$out" != *::warning* ]]; then ok "the tested gateway gives no warning"; else bad "the tested gateway: $out"; fi
gateway "sha256:$(printf '%064d' 7)"
if run && [[ "$(grep -c '^::warning file=apps/auth/docker-compose.yml::' <<<"$out")" == 1 && "$out" == *"$pin"* && "$(tail -n1 <<<"$out")" == "Image pin checks passed"* ]]; then ok "another gateway gives one warning, and the check passes"; else bad "another gateway: $out"; fi
printf 'include:\n  - apps/a/docker-compose.yml\n  # - apps/auth/docker-compose.yml\n' > "$TMP/docker-compose.yml"
if run && [[ "$out" != *::warning* ]]; then ok "a gateway that is switched off gives no warning"; else bad "a gateway that is switched off: $out"; fi

(( fails == 0 )) || { echo "$fails failure(s)"; exit 1; }
echo "all image pin tests passed"
