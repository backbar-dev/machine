#!/usr/bin/env bash
# Reproducible build of vps-deployd (docs/deploy-engine.md, "Shipping the
# binary"). The toolchain is a pinned Go image, the build has no cgo, no
# paths, no VCS stamp and no build ID, and the module has no dependencies
# outside the standard library, so the same source gives the same bytes on
# any machine. The committed SHA256SUMS is what servers install against.
#
#   bash deployd/build.sh            build into deployd/dist and check SHA256SUMS
#   bash deployd/build.sh --write    build and rewrite SHA256SUMS (after a change)
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Renovate bumps this pin; a new toolchain changes the bytes, so a bump also
# needs --write and a reviewed checksum change.
GO_IMAGE="golang:1.27.4-alpine@sha256:70bd7ddea8b6cbe5d6943cde279d6b67feb10cc924fb9100d1d8757c1575b280"
version="$(tr -d '[:space:]' <"$here/VERSION")"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "build.sh: VERSION is not x.y.z" >&2; exit 1; }
rm -rf "$here/dist" && mkdir -p "$here/dist"
for arch in amd64 arm64; do
  docker run --rm --network none -v "$here":/src:ro -v "$here/dist":/out -w /src \
    -e CGO_ENABLED=0 -e GOOS=linux -e GOARCH="$arch" -e GOTOOLCHAIN=local -e GOFLAGS=-mod=readonly \
    -e GOCACHE=/tmp/gocache -e HOME=/tmp \
    --user "$(id -u):$(id -g)" "$GO_IMAGE" \
    go build -trimpath -buildvcs=false -ldflags "-s -w -buildid= -X main.Version=$version" \
      -o "/out/vps-deployd-linux-$arch" ./cmd/vps-deployd
done
(
  cd "$here/dist"
  if command -v sha256sum >/dev/null; then sum=(sha256sum); else sum=(shasum -a 256); fi
  "${sum[@]}" vps-deployd-linux-amd64 vps-deployd-linux-arm64 >SHA256SUMS.new
)
if [[ "${1:-}" == --write ]]; then
  mv "$here/dist/SHA256SUMS.new" "$here/SHA256SUMS"
  echo "build.sh: SHA256SUMS rewritten for $version:"; cat "$here/SHA256SUMS"
  exit 0
fi
if ! diff -u "$here/SHA256SUMS" "$here/dist/SHA256SUMS.new"; then
  echo "build.sh: the build does not match the committed SHA256SUMS. Rebuild with --write after a source change, and commit the result." >&2
  exit 1
fi
echo "build.sh: vps-deployd $version matches SHA256SUMS."
