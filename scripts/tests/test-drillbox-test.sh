#!/usr/bin/env bash
# Checks what `drillbox test` will and will not send to a test box
# (scripts/drillbox/test-filter.py) and checks trial inputs before a rental.
# No cloud account is needed:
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

# Use only local build inputs. Neither the provider nor SSH runs.
# shellcheck source=scripts/drillbox/lib.sh
source "$here/scripts/drillbox/lib.sh"
cat >box.json <<'EOF'
{"ssh_config":"fixture config","key_path":"fixture key"}
EOF
box_load box.json
printf '%s\n' 'Host trial.invalid' >'fixture config'
printf '%s\n' 'ssh-ed25519 synthetic fixture' >'fixture key.pub'
[[ $(box_admin_public_key) == 'ssh-ed25519 synthetic fixture' ]] &&
  ok "the input check reads the public key named by box.json" || bad "wrong public key"

refuses_input() {
  if box_admin_public_key >key-output 2>reason || [[ -s key-output ]] || ! grep -qF "$1" reason; then
    bad "the input check should refuse $2"
  else
    ok "the input check refuses $2"
  fi
}
mv 'fixture key.pub' saved-pub
refuses_input 'fixture key.pub' 'a missing public key'
printf '  \n' >'fixture key.pub'
refuses_input 'fixture key.pub' 'a blank public key'
mv saved-pub 'fixture key.pub'
: >'fixture config'
refuses_input 'fixture config' 'an empty SSH configuration'
mv 'fixture config' saved-config
refuses_input 'fixture config' 'a missing SSH configuration'

# Exercise a copy with a file-only provider. It cannot create a server or
# run the setup script. The recorded calls include the automatic sweep.
mkdir bin trial
cp "$here"/scripts/drillbox/{test.sh,test-filter.py} bin/
export PATH="$work/bin:$PATH" calls="$work/calls"
cat >bin/drillbox <<'EOF'
#!/usr/bin/env bash
echo "$*" >>"$calls"
case $1 in
  list) echo '[{"run":"t-old","expired":true},{"run":"t-current","expired":false},{"run":"other","expired":true}]' ;;
  up) [[ -f provider-ready ]] || exit 1; echo '{"ssh_config":"fixture config"}' ;;
  spend) echo '{}' ;;
  down) exit 0 ;;
  *) exit 2 ;;
esac
EOF
for tool in ssh rsync; do
  cat >"bin/$tool" <<'EOF'
#!/usr/bin/env bash
echo unexpected >>"$calls"
exit 1
EOF
done
chmod +x bin/{drillbox,ssh,rsync}
git -C trial init -q
echo 'module trial' >trial/go.mod
# Index a long list without writing thousands of files into the fixture.
echo 'assets export-ignore' >trial/.gitattributes
git -C trial add go.mod .gitattributes
blob=$(git -C trial hash-object go.mod)
awk -v blob="$blob" 'BEGIN {for (i=1; i<=5000; i++) printf "100644 %s\tassets/%d\n", blob, i}' |
  git -C trial update-index --index-info
git -C trial -c user.name=trial -c user.email=trial@localhost -c commit.gpgSign=false commit -qm trial
git -C trial rm -q go.mod
echo '[project]' >trial/pyproject.toml
git -C trial add pyproject.toml

check_trial() {
  local expected=$1 actual=0
  shift
  : >"$calls"
  bash bin/test.sh "$@" >output 2>&1 || actual=$?
  if [[ $actual != "$expected" ]]; then bad "exit $actual for $* (expected $expected)"; fi
}

for option in --dryrun --unknown; do
  check_trial 2 sweep "$option"
  [[ ! -s $calls ]] && ok "rejects sweep $option before listing" || bad "provider called for sweep $option"
done
check_trial 2 sweep --dry-run extra
[[ ! -s $calls ]] && ok "rejects extra sweep arguments" || bad "provider called on extra arguments"
check_trial 0 sweep --dry-run
[[ $(cat "$calls") == 'list --json' ]] && grep -q 'would delete t-old' output &&
  ok "dry run only lists" || bad "dry run changed boxes"
check_trial 0 sweep
[[ $(cat "$calls") == $'list --json\ndown --name t-old' ]] &&
  ok "sweeps only expired test boxes" || bad "wrong boxes selected"

check_trial 2 test trial --ref missing --results out -- true
[[ ! -s $calls ]] && grep -q 'no such ref missing' output &&
  ok "rejects a missing commit before listing or renting" || bad "missing commit reached the provider"
check_trial 1 test trial --ref HEAD --results out -- true
grep -q 'installing: go$' output && grep -q '^up --name t-' "$calls" &&
  ok "selects tools from the requested commit" || bad "missed go.mod after 5,000 paths in the commit"
check_trial 1 test trial --results out -- true
grep -q 'installing: python$' output && grep -q '^up --name t-' "$calls" &&
  ok "selects tools from the working tree" || bad "missed pyproject.toml after 5,000 paths in the working tree"

check_trial 2 test trial --results trial/pyproject.toml -- true
[[ ! -s $calls ]] && ok "checks the results directory before renting" || bad "rented with unusable results"

# A partial file list cannot be used after the filter fails.
touch provider-ready
echo 'raise SystemExit("fixture selection failed")' >bin/test-filter.py
check_trial 2 test trial --ref HEAD --results out -- true
grep -q 'fixture selection failed' output &&
  grep -q '^down --name t-[0-9]' "$calls" && ! grep -q unexpected "$calls" &&
  ok "reports the filter failure and removes the box without sending" || bad "filter failure handling"
exit "$failures"
