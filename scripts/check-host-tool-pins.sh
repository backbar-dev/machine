#!/usr/bin/env bash
# check-host-tool-pins.sh BASE -- judge a pull request's restic, SOPS and age
# pins with the rules and keys of its base commit.
#
# The checker and keys come from BASE, so a pull request cannot move a pin and
# weaken what judges it. The merge gate (renovate-automerge.yml) runs from main
# and refuses a pull request that changes the pins along with anything but an
# upgrade note, because any other file could change how this job runs. To
# change a key, the checker or the form of the pins file, change the checker or
# key in a pull request of its own first, which a person merges, and the pins
# in the next one.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
base="$1"
pins=pins/host-tools.yml
if git diff --quiet "$base" HEAD -- "$pins"; then
  echo "The pins are those of the base."
  exit 0
fi
[[ -f "$pins" ]] || { echo "This change removes $pins, which the roles read." >&2; exit 1; }

if git cat-file -e "$base:scripts/host-tools.py" 2>/dev/null; then
  work="$(mktemp -d)"
  trap 'rm -rf "$work"' EXIT
  git archive "$base" scripts/host-tools.py pins .github/workflows/ci.yml | tar -x -C "$work"
  python3 -I "$work/scripts/host-tools.py" check --pins "$pins"
elif git cat-file -e "$base:$pins" 2>/dev/null; then
  echo "The base has pins and no checker, so nothing can judge this change." >&2
  exit 1
else
  # Only the change that adds the pins file has a base with neither. It may
  # carry the pins over from the roles' defaults and may not alter one.
  old="$(git show "$base:ansible/roles/backup/defaults/main.yml" "$base:ansible/roles/deploy-user/defaults/main.yml")"
  while read -r version sha; do
    if ! grep -qF "\"$version\":" <<<"$old" || ! grep -qF "\"sha256:$sha\"" <<<"$old"; then
      echo "$version with the checksum $sha is not in the roles' defaults at the base." >&2
      exit 1
    fi
  done < <(sed -nE 's/^ .*version: v([0-9.]+), sha256: ([0-9a-f]+)\}.*/\1 \2/p' "$pins")
  python3 -I scripts/host-tools.py check
fi
