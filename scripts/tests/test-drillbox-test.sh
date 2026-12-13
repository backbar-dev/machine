#!/usr/bin/env bash
# Checks what `drillbox test` will and will not send to a test box
# (scripts/drillbox/test-filter.py) and that its shell passes shellcheck-style
# syntax. No cloud account is needed:
#
#   bash scripts/tests/test-drillbox-test.sh
# shellcheck disable=SC2015
set -euo pipefail
here="$(cd "$(dirname "$0")/../.." && pwd)"
filter="$here/scripts/drillbox/test-filter.py"
failures=0
ok() { echo "ok: $1"; }
bad() { echo "FAIL: $1"; failures=$((failures + 1)); }

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
cd "$work"
mkdir -p app/secrets app/.ssh app/sub app/ok/secrets-notes outside
echo x >app/main.go
echo x >app/.env.example
echo K=1 >app/.env
echo K=1 >app/.env.production
echo x >app/a.env.sops
echo x >app/secrets/x.txt
echo x >app/.ssh/config
echo x >app/sub/id_ed25519
echo x >app/sub/hcloud-token
echo x >app/sub/SHA256SUMS.gpg
echo x >app/ok/secrets-notes/readme.md
printf -- '-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n' >app/sub/deploykey
echo x >outside/secret
ln -s ../outside/secret app/link-out
ln -s main.go app/link-in
printf 'sub/id_ed25519\n.env\n.ssh/config\n' >app/.drillbox-allow

paths=(main.go .env.example .env .env.production a.env.sops secrets/x.txt .ssh/config sub/id_ed25519
  sub/hcloud-token sub/SHA256SUMS.gpg ok/secrets-notes/readme.md sub/deploykey link-out link-in)
sent="$(printf '%s\0' "${paths[@]}" | python3 -I "$filter" app 2>"$work/refused" | tr '\0' '\n')"

for p in main.go .env.example sub/SHA256SUMS.gpg ok/secrets-notes/readme.md link-in sub/id_ed25519; do
  grep -qxF "$p" <<<"$sent" && ok "sends $p" || bad "should send $p"
done
for p in .env .env.production a.env.sops secrets/x.txt .ssh/config sub/hcloud-token sub/deploykey link-out; do
  grep -qxF "$p" <<<"$sent" && bad "must not send $p" || ok "refuses $p"
done
grep -q 'ignored' "$work/refused" && ok "ignores an allow entry for .env and .ssh" || bad "should ignore allow entries for .env and .ssh"

bash -n "$here/scripts/drillbox/test.sh" && ok "test.sh parses" || bad "test.sh does not parse"
exit "$failures"
