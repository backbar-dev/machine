#!/usr/bin/env bash
# site-play.sh -- run a site play from a laptop with the repo's own inventory.
#
#   bash scripts/site-play.sh scaffold/ansible/site-quick.yml [ansible-playbook args...]
#
# Runs ansible-playbook with -i ansible/inventory.yml (tracked) and the play's
# secret variables from secrets/host/vars.env.sops, decrypted with your own
# key into a private temporary file that is removed when the play ends. The
# values never appear on a command line. The same inventory and secrets are
# what the box's own vps-host-apply uses (docs/12), so a play run this way and
# the nightly apply cannot disagree about the variables.
#
# The play takes the site-play lock on the box, so it refuses to start while
# another play (including the nightly apply) is running.
set -euo pipefail

ROOT_DIR="${SERVER_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)}"
cd "$ROOT_DIR"
[[ $# -ge 1 ]] || { echo "usage: bash scripts/site-play.sh <playbook> [ansible-playbook args...]" >&2; exit 2; }
play="$1"; shift
[[ -f ansible/inventory.yml ]] || { echo "site-play: no ansible/inventory.yml in this repo (docs/05 \"Where the inventory lives\")" >&2; exit 2; }
command -v ansible-playbook >/dev/null || { echo "site-play: ansible-playbook is not installed" >&2; exit 2; }

bash scaffold/scripts/server/check-inventory.sh

umask 077
tmp="$(mktemp -d)"
trap 'rm -rf -- "$tmp"' EXIT

if [[ -f secrets/host/vars.env.sops ]]; then
  command -v sops >/dev/null || { echo "site-play: sops is not installed" >&2; exit 2; }
  # sops writes to a file in the private directory, never to a pipe a
  # process listing could name; its own messages are withheld because for a
  # malformed file they quote the line.
  if ! sops --decrypt --input-type dotenv --output-type dotenv \
       --output "$tmp/vars.env" secrets/host/vars.env.sops 2>/dev/null; then
    echo "site-play: could not decrypt secrets/host/vars.env.sops with your key" >&2
    exit 1
  fi
fi
# The same YAML vps-secrets-render --host-vars writes on the box: each value
# tagged !unsafe, so Ansible never evaluates Jinja in a secret.
python3 - "$tmp/vars.env" "$tmp/vars.yml" <<'PY'
import json, os, re, sys
src, dst = sys.argv[1], sys.argv[2]
out = {}
if os.path.exists(src):
    for n, line in enumerate(open(src, encoding="utf-8").read().split("\n"), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        name, sep, value = line.partition("=")
        if not sep or not re.fullmatch(r"[a-z][a-z0-9_]*", name) or re.match(r"(ansible|vps)_", name):
            sys.exit(f"site-play: secrets/host/vars.env.sops line {n} is not 'name=value' with an allowed variable name")
        if any(not (" " <= ch <= "~") for ch in value):
            sys.exit(f"site-play: secrets/host/vars.env.sops line {n}: the value holds a character other than printable ASCII")
        out[name] = value
fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w", encoding="ascii") as f:
    for k in sorted(out):
        f.write(f"{k}: !unsafe {json.dumps(out[k])}\n")
    if not out:
        f.write("{}\n")  # an empty file is not a mapping, and Ansible refuses it
PY
rm -f "$tmp/vars.env"
# check-inventory.sh judged the names in the encrypted file, so the decrypted
# one may hold no other.
while IFS= read -r n; do
  grep -q "^$n=" secrets/host/vars.env.sops \
    || { echo "site-play: secrets/host/vars.env.sops holds $n without naming it; write the file again with scripts/set-app-secret.sh" >&2; exit 1; }
done < <(sed -nE 's/^([a-z][a-z0-9_]*): .*/\1/p' "$tmp/vars.yml")

ansible-playbook -i ansible/inventory.yml -e "@$tmp/vars.yml" "$play" "$@"
