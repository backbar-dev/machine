#!/usr/bin/env bash
# test-restic-update.sh -- a backup made by the restic pinned before the
# current one still restores with the current one.
#
#   bash backup/tests/integration/test-restic-update.sh
#
# The older restic makes a repository and backs up a small tree twice. The
# pinned restic then reads every byte of that repository, restores both
# snapshots and compares them with the originals, adds a snapshot of its own,
# prunes, and restores again. Renovate's restic updates merge by themselves
# when this passes, minor versions included, although restic is still at 0.x
# (design-docs/decisions/unattended-component-updates.md).
#
# Linux, with git history (the older version comes from the history of
# pins/host-tools.yml) and the network.
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
work="$(mktemp -d)"
trap 'chmod -R u+rwX "$work"; rm -rf "$work"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { echo "ok: $*"; }

python3 "$REPO_ROOT/scripts/host-tools.py" install --previous "$work/old" restic
python3 "$REPO_ROOT/scripts/host-tools.py" install "$work/new" restic
[[ "$("$work/old/restic" version)" != "$("$work/new/restic" version)" ]] || fail "the two versions are the same"

export RESTIC_PASSWORD=not-a-secret RESTIC_REPOSITORY="$work/repo" RESTIC_CACHE_DIR="$work/cache"
old() { "$work/old/restic" --quiet "$@"; }
new() { "$work/new/restic" --quiet "$@"; }

# What a server backs up: dumps, small files, a link, a private file, an
# empty folder and a name with spaces.
src="$work/data"
mkdir -p "$src/empty" "$src/a folder"
head -c 6000000 /dev/urandom > "$src/dump.sql.gz"
printf 'one\n' > "$src/a folder/note with spaces.txt"
printf 'private\n' > "$src/private"; chmod 0600 "$src/private"
ln -s private "$src/link"
touch -d '2026-01-02T03:04:05Z' "$src/private"
cp -a "$src" "$work/first"

old init
( cd "$src" && old backup . --tag first )
printf 'two\n' >> "$src/a folder/note with spaces.txt"
head -c 2000000 /dev/urandom > "$src/second.bin"
( cd "$src" && old backup . --tag second )

# Names, types, modes, times, link targets and contents.
manifest() {
  ( cd "$1" && find . -printf '%P|%y|%m|%T@|%l\n' | grep -v '^|' | sort && find . -type f -print0 | sort -z | xargs -0 sha256sum )
}
same() {  # same TAG ORIGINAL
  rm -rf "$work/out"
  new restore latest --tag "$1" --target "$work/out"
  diff <(manifest "$2") <(manifest "$work/out") || fail "the restored $1 snapshot differs from what was backed up"
}
new check --read-data
same first "$work/first"
same second "$src"
ok "the new restic reads and restores a repository made by the old one"

printf 'three\n' > "$src/third"
( cd "$src" && new backup . --tag third )
new forget --tag second --keep-last 1 --prune
new check --read-data
same first "$work/first"
same third "$src"
ok "the new restic adds to the old repository and prunes it, and the old snapshot still restores"

# The check above can fail: one byte of the old repository's data, with its
# bits flipped. A fixed value would leave the file as it was once in 256 runs,
# when the encrypted byte already had that value. restic names a pack by its
# SHA-256, which shows that the pack was whole before and is not afterwards.
pack="$(find "$work/repo/data" -type f -size +100k | head -1)"
whole() { [[ "$(sha256sum < "$pack")" == "$(basename "$pack")  -" ]]; }
whole || fail "the pack to damage is not whole"
chmod u+w "$pack"
python3 - "$pack" <<'PY'
import sys
with open(sys.argv[1], "r+b") as f:
    f.seek(50000)
    byte = f.read(1)[0]
    f.seek(50000)
    f.write(bytes([byte ^ 0xFF]))
PY
if whole; then fail "the pack was not damaged"; fi
if new check --read-data >/dev/null 2>&1; then fail "a damaged repository passed the check"; fi
ok "a damaged repository is reported"
