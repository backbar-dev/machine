#!/usr/bin/env bash
# =============================================================================
# install-pinned-restic.sh — Install the restic the backup role pins.
# =============================================================================
#
# Reads backup_restic_version and its checksum for this machine's architecture
# from ansible/roles/backup/defaults/main.yml, downloads that release from
# GitHub, checks the checksum, and installs it as DEST/restic. CI runs the
# integration tests with it, so they test the restic the servers run rather
# than the distribution's.
#
# USAGE
#   bash backup/tests/integration/install-pinned-restic.sh DEST
# =============================================================================

set -euo pipefail

DEST="${1:?usage: install-pinned-restic.sh DEST}"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
DEFAULTS="$REPO_ROOT/ansible/roles/backup/defaults/main.yml"

case "$(uname -m)" in
  x86_64|amd64) arch=amd64 ;;
  aarch64|arm64) arch=arm64 ;;
  *) echo "install-pinned-restic: no pinned build for $(uname -m)" >&2; exit 1 ;;
esac

read -r version sum < <(python3 - "$DEFAULTS" "$arch" <<'PY'
import re, sys
text = open(sys.argv[1]).read()
arch = sys.argv[2]
version = re.search(r'^backup_restic_version: "([^"]+)"$', text, re.M).group(1)
block = re.search(r'^  "' + re.escape(version) + r'":\n((?:    .*\n)+)', text, re.M).group(1)
sha = re.search(r'^    ' + arch + r': "sha256:([0-9a-f]{64})"$', block, re.M).group(1)
print(version, sha)
PY
)

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
curl -fsSL --retry 5 --retry-delay 5 -o "$work/restic.bz2" \
  "https://github.com/restic/restic/releases/download/v${version}/restic_${version}_linux_${arch}.bz2"
echo "${sum}  $work/restic.bz2" | sha256sum -c - >/dev/null
bunzip2 -c "$work/restic.bz2" > "$work/restic"
mkdir -p "$DEST"
install -m 0755 "$work/restic" "$DEST/restic"
"$DEST/restic" version
