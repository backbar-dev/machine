#!/usr/bin/env bash
# Checks for scripts/server/set-app-secret.sh with real encryption, run by
# CI's lint job (beside the other secrets checks) and by hand:
#
#   bash docker/tests/test-set-app-secret.sh
#
# Needs sops and age-keygen. Each case works in a throwaway repo with its own
# age key, and the value must never appear in what the helper prints.
# ok and bad always succeed, so 'test && ok || bad' cannot run both.
# shellcheck disable=SC2015
set -euo pipefail

here="$(cd "$(dirname "$0")/../.." && pwd)"
helper="$here/scripts/server/set-app-secret.sh"
failures=0

ok() { echo "ok: $1"; }
bad() { echo "FAIL: $1"; failures=$((failures + 1)); }

repo="$(mktemp -d)"
trap 'rm -rf "$repo"' EXIT
git -C "$repo" init -q
mkdir -p "$repo/apps/submissions"
age-keygen -o "$repo/key.txt" 2>/dev/null
pub="$(sed -n 's/^# public key: //p' "$repo/key.txt")"
printf 'creation_rules:\n  - path_regex: ^secrets/.*\\.sops$\n    age: %s\n' "$pub" > "$repo/.sops.yaml"
export SOPS_AGE_KEY_FILE="$repo/key.txt" SERVER_ROOT="$repo"

run() { # run <stdin> <args...>; prints the helper's combined output
  local input="$1"; shift
  (cd "$repo" && printf '%s' "$input" | bash "$helper" "$@" 2>&1)
}
plain() { (cd "$repo" && sops --decrypt --input-type dotenv --output-type dotenv "$1"); }

secret='tk_firstvalue123'
out="$(run "$secret" submissions NTFY_TOKEN)" || bad "creating a new file exits 0"
[[ "$out" != *"$secret"* ]] && ok "the value is not printed" || bad "the value was printed"
[[ "$(plain secrets/apps/submissions/.env.sops)" == "NTFY_TOKEN=$secret" ]] && ok "a new file holds the setting" || bad "a new file holds the setting"
grep -q "$secret" "$repo/secrets/apps/submissions/.env.sops" && bad "the file on disk is encrypted" || ok "the file on disk is encrypted"

run 'other' submissions PUBLIC_URL >/dev/null
run 'tk_second' submissions NTFY_TOKEN >/dev/null
got="$(plain secrets/apps/submissions/.env.sops)"
[[ "$(grep -c '^NTFY_TOKEN=' <<< "$got")" == 1 && "$got" == *"NTFY_TOKEN=tk_second"* && "$got" == *"PUBLIC_URL=other"* ]] \
  && ok "an existing setting is replaced and the others kept" || bad "an existing setting is replaced and the others kept"

out="$(run 'tk_second' submissions NTFY_TOKEN)" && [[ "$out" == *"nothing changed"* ]] \
  && ok "the same value again changes nothing" || bad "the same value again changes nothing"

# Two at once: each keeps what the other wrote.
for n in 1 2 3 4 5 6; do run "value-$n" submissions "RACE_$n" >/dev/null & done
wait
[[ "$(plain secrets/apps/submissions/.env.sops | grep -c '^RACE_[1-6]=value-')" == 6 ]] \
  && ok "writers at the same time lose nothing" || bad "writers at the same time lose nothing"
! compgen -G "$repo/.git/set-app-secret.*" >/dev/null && ok "no working copy is left" || bad "no working copy is left"

run 'pw' --backup submissions RESTIC_PASSWORD >/dev/null
[[ "$(plain secrets/backup/services/submissions.env.sops)" == "RESTIC_PASSWORD=pw" ]] \
  && ok "--backup writes the backup settings file" || bad "--backup writes the backup settings file"

# The root .env, the shared restic settings and the recovery set.
run 'clinic.example' --root DOMAIN >/dev/null
[[ "$(plain secrets/.env.sops)" == "DOMAIN=clinic.example" ]] \
  && ok "--root writes the root .env" || bad "--root writes the root .env"
run 'AKIAEXAMPLE' --backup-config AWS_ACCESS_KEY_ID >/dev/null
[[ "$(plain secrets/backup/config.env.sops)" == "AWS_ACCESS_KEY_ID=AKIAEXAMPLE" ]] \
  && ok "--backup-config writes the shared restic settings" || bad "--backup-config writes the shared restic settings"
run 'aG9zdHMK' --recovery ANSIBLE_HOSTS_B64 >/dev/null
[[ "$(plain secrets/recovery.sops)" == "ANSIBLE_HOSTS_B64=aG9zdHMK" ]] \
  && ok "--recovery writes the recovery set" || bad "--recovery writes the recovery set"

# A name with no app folder renders nowhere, so it is refused, and "root"
# points at --root.
out="$(run 'x' root DOMAIN)" && bad "an app with no folder is refused" || ok "an app with no folder is refused"
[[ "$out" == *"--root DOMAIN"* ]] && ok "the refusal of 'root' names --root" || bad "the refusal of 'root' names --root"
[[ ! -e "$repo/secrets/apps/root" ]] && ok "a refused app name writes nothing" || bad "a refused app name writes nothing"
run 'pw' --backup orphan RESTIC_PASSWORD >/dev/null && bad "a new backup service with no app needs --create" || ok "a new backup service with no app needs --create"
run 'pw' --backup --create orphan RESTIC_PASSWORD >/dev/null && ok "--create allows a new backup service" || bad "--create allows a new backup service"
run 'x' --root submissions DOMAIN >/dev/null && bad "--root takes one name only" || ok "--root takes one name only"

# A site-play variable for the host secrets file; connection and lock names
# are refused.
run 'tk_test' --host notify_ntfy_token >/dev/null
[[ "$(plain secrets/host/vars.env.sops)" == "notify_ntfy_token=tk_test" ]] \
  && ok "--host writes secrets/host/vars.env.sops" || bad "--host writes secrets/host/vars.env.sops"
out="$(run 'x' --host ansible_user || true)"
[[ "$out" == *"ansible_* and vps_* are refused"* ]] \
  && ok "--host refuses an ansible_* name" || bad "--host refuses an ansible_* name: $out"
out="$(run 'x' --host LOUD_NAME || true)"
[[ "$out" == *"not a site-play variable name"* ]] \
  && ok "--host refuses an upper-case name" || bad "--host refuses an upper-case name: $out"

# A registry login: one file per registry host, USERNAME and TOKEN only.
out="$(run 'github_pat_secretvalue' --registry ghcr.io TOKEN)" || bad "--registry writes a token"
[[ "$out" != *github_pat_secretvalue* ]] && ok "--registry does not print the token" || bad "--registry printed the token"
run 'example-bot' --registry ghcr.io USERNAME >/dev/null
got="$(plain secrets/registry/ghcr.io.env.sops)"
[[ "$got" == *"TOKEN=github_pat_secretvalue"* && "$got" == *"USERNAME=example-bot"* ]] \
  && ok "--registry writes secrets/registry/<host>.env.sops" || bad "--registry writes secrets/registry/<host>.env.sops: $got"
run 'x' --registry ghcr.io PASSWORD >/dev/null && bad "--registry refuses a name other than USERNAME and TOKEN" || ok "--registry refuses a name other than USERNAME and TOKEN"
run 'x' --registry ../etc TOKEN >/dev/null && bad "--registry refuses a host with a path" || ok "--registry refuses a host with a path"
run 'x' --registry ghcr TOKEN >/dev/null && bad "--registry refuses a host without a dot" || ok "--registry refuses a host without a dot"
run 'a:b' --registry ghcr.io USERNAME >/dev/null && bad "--registry refuses a user name with a colon" || ok "--registry refuses a user name with a colon"
run 'has space' --registry ghcr.io TOKEN >/dev/null && bad "--registry refuses a token with a space" || ok "--registry refuses a token with a space"
[[ "$(plain secrets/registry/ghcr.io.env.sops)" == "$got" ]] && ok "a refused registry value leaves the file alone" || bad "a refused registry value leaves the file alone"

# A placeholder recipient is refused with a message that names it.
cp "$repo/.sops.yaml" "$repo/.sops.yaml.real"
printf 'creation_rules:\n  - path_regex: ^secrets/.*\\.sops$\n    age: <owner public key>,%s\n' "$pub" > "$repo/.sops.yaml"
out="$(run 'x' submissions OTHER)" && bad "a placeholder recipient is refused" || ok "a placeholder recipient is refused"
[[ "$out" == *"<owner public key>"* ]] && ok "the refusal names the placeholder" || bad "the refusal names the placeholder"
mv "$repo/.sops.yaml.real" "$repo/.sops.yaml"

run 'x' submissions lower_case >/dev/null && bad "a lower-case name is refused" || ok "a lower-case name is refused"
run 'x' ../etc KEY >/dev/null && bad "an app name with a path is refused" || ok "an app name with a path is refused"
run '' submissions EMPTY >/dev/null && bad "an empty value is refused" || ok "an empty value is refused"
run $'two\nlines' submissions MULTI >/dev/null && bad "a value over two lines is refused" || ok "a value over two lines is refused"
[[ "$(plain secrets/apps/submissions/.env.sops)" != *MULTI* ]] && ok "a refused value leaves the file alone" || bad "a refused value leaves the file alone"

if ((failures)); then
  echo "$failures check(s) failed"
  exit 1
fi
echo "all set-app-secret checks passed"
