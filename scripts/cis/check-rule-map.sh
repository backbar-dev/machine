#!/usr/bin/env bash
# check-rule-map.sh: CI's check of the CIS rule map (scripts/cis/rule-map.py).
#
# Downloads the ComplianceAsCode release that ansible/cis/content.yml pins,
# refuses it unless its SHA-256 matches the pin, and runs the map check with
# its Ubuntu 24.04 datastream, so the committed profile list cannot drift from
# the release the servers are scanned with.
set -euo pipefail
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
read -r version sha < <(python3 -I - "$REPO/ansible/cis/content.yml" <<'PY'
import sys, yaml
v = yaml.safe_load(open(sys.argv[1]))
print(v["openscap_ssg_version"], v["openscap_ssg_archive_sha256"])
PY
)
zip="scap-security-guide-$version.zip"
curl -fsSL --proto '=https' --retry 3 -o "$WORK/$zip" \
  "https://github.com/ComplianceAsCode/content/releases/download/v$version/$zip"
echo "$sha  $WORK/$zip" | sha256sum -c --quiet -
unzip -p "$WORK/$zip" "scap-security-guide-$version/ssg-ubuntu2404-ds.xml" > "$WORK/ds.xml"
python3 -I "$REPO/scripts/cis/rule-map.py" check --datastream "$WORK/ds.xml"
