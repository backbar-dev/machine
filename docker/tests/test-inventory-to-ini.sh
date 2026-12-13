#!/usr/bin/env bash
# Tests restore.sh's recovery path for a server with a tracked inventory:
# recovery_set_from_sops builds a 0600 ansible/hosts from ansible/inventory.yml
# and secrets/host/vars.env.sops as they stand (the rebuild goes straight
# onto the release tree), keeps every variable on the host line, and reads
# lists back as lists; --set overrides a variable for the run only. Needs sops,
# age-keygen and PyYAML; ansible-inventory is used when present.
# ok/bad report and never fail, so A && ok || bad is intended (SC2015). The
# subshells source orchestrate.sh in the repo folder; nothing they set is
# needed after (SC2031).
# shellcheck disable=SC2015,SC2031
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
scaffold="$(cd "$here/../.." && pwd)"
failures=0
ok() { echo "ok: $1"; }
bad() { echo "FAIL: $1"; failures=$((failures + 1)); }

repo="$(mktemp -d)"
trap 'rm -rf "$repo"' EXIT
mkdir -p "$repo/ansible" "$repo/secrets/host"
age-keygen -o "$repo/key.txt" 2>/dev/null
pub="$(sed -n 's/^# public key: //p' "$repo/key.txt")"
printf 'creation_rules:\n  - path_regex: ^secrets/.*\\.sops$\n    age: %s\n' "$pub" > "$repo/.sops.yaml"
export SOPS_AGE_KEY_FILE="$repo/key.txt"
cp "$scaffold/ansible/inventory/inventory.example.yml" "$repo/ansible/inventory.yml"
printf 'notify_ntfy_token=tk_secret123\nlog_export_aws_secret_access_key=s3cr3t/With+Chars\n' > "$repo/plain"
(cd "$repo" && sops --encrypt --input-type dotenv --output-type dotenv \
  --filename-override secrets/host/vars.env.sops plain > enc && mv enc secrets/host/vars.env.sops && rm plain)

# shellcheck disable=SC1091,SC2119  # no inventory-to-ini.py options here
out="$(cd "$repo" && source "$scaffold/scripts/server/lib/orchestrate.sh" && recovery_set_from_sops 2>&1)" \
  && ok "recovery_set_from_sops succeeds with a tracked inventory and no recovery.sops" \
  || bad "recovery_set_from_sops with a tracked inventory: $out"
hosts="$repo/ansible/hosts"
[[ "$out" != *tk_secret123* && "$out" != *s3cr3t* ]] && ok "no secret is printed" || bad "a secret was printed"
[[ "$(stat -c %a "$hosts" 2>/dev/null || stat -f %Lp "$hosts")" == 600 ]] && ok "ansible/hosts is 0600" || bad "ansible/hosts is not 0600"

inv_get() { (cd "$repo" && source "$scaffold/scripts/server/lib/orchestrate.sh" && inv_get "$1"); }
[[ "$(cd "$repo" && source "$scaffold/scripts/server/lib/orchestrate.sh" && inv_host_alias)" == myserver ]] \
  && ok "the host alias is read" || bad "the host alias is not read"
[[ "$(inv_get ansible_host)" == 203.0.113.10 ]] && ok "ansible_host comes from the inventory" || bad "ansible_host: $(inv_get ansible_host)"
[[ "$(inv_get ansible_user)" == admin ]] && ok "the rebuild connects as the inventory says (admin)" || bad "ansible_user: $(inv_get ansible_user)"
[[ "$(inv_get deploy_restricted_mode)" != false && "$(inv_get deploy_release_tree)" != false && "$(inv_get deploy_verify_signature)" != false ]] \
  && ok "the rebuild keeps restricted mode, the release tree and signed deploys (the defaults)" || bad "the access settings were overridden"
[[ "$(inv_get notify_ntfy_token)" == tk_secret123 ]] && ok "a secret variable reaches the host line" || bad "notify_ntfy_token missing"
grep -q '^\[servers:vars\]' "$hosts" && bad "no group vars section is written" || ok "no group vars section is written"
grep -q 'deploy_admin_public_key:' "$repo/ansible/inventory.yml" && ok "the tracked inventory is unchanged" || bad "the tracked inventory changed"

if command -v ansible-inventory >/dev/null; then
  got="$(ansible-inventory -i "$hosts" --host myserver)"
  python3 -I -c 'import json,sys; v=json.load(sys.stdin)
assert isinstance(v["deploy_allowed_signers"], list), v["deploy_allowed_signers"]
assert v["deploy_user_public_key"].startswith("ssh-ed25519 "), v["deploy_user_public_key"]
assert v["log_export_aws_secret_access_key"] == "s3cr3t/With+Chars"
assert v.get("deploy_restricted_mode", True) in (True, "true")' <<< "$got" \
    && ok "Ansible reads lists, keys with spaces and secrets back intact" \
    || bad "Ansible read the generated inventory differently"
else
  echo "skip: ansible-inventory not installed"
fi

# A secret that also sits in the tracked inventory is refused.
printf 'log_export_aws_region=x\n' > "$repo/dup"
python3 -I "$scaffold/scripts/server/inventory-to-ini.py" "$repo/ansible/inventory.yml" "$repo/dup" "$repo/out" >/dev/null 2>&1 \
  && bad "a name in both files is refused" || ok "a name in both files is refused"
printf 'ansible_user=root\n' > "$repo/dup"
python3 -I "$scaffold/scripts/server/inventory-to-ini.py" "$repo/ansible/inventory.yml" "$repo/dup" "$repo/out" >/dev/null 2>&1 \
  && bad "an ansible_* name from the secrets file is refused" || ok "an ansible_* name from the secrets file is refused"

# inventory-set.py edits the tracked inventory in place and keeps its
# comments; a list value is replaced whole, a re-run changes nothing.
cp "$scaffold/ansible/inventory/inventory.example.yml" "$repo/edit.yml"
python3 -I "$scaffold/scripts/server/inventory-set.py" "$repo/edit.yml" ansible_host=192.0.2.9 deploy_allowed_signers=x vps_drill_box=true >/dev/null \
  && python3 -I -c 'import sys, yaml
v = yaml.safe_load(open(sys.argv[1]))["all"]["children"]["servers"]["hosts"]["myserver"]
assert v["ansible_host"] == "192.0.2.9" and v["deploy_allowed_signers"] == "x" and v["vps_drill_box"] is True
assert v["deploy_repo_url"] == "git@github.com:example-org/myserver.git"' "$repo/edit.yml" \
  && grep -q "# What the server holds" "$repo/edit.yml" \
  && ok "inventory-set.py sets scalars, replaces a list whole and keeps the comments" || bad "inventory-set.py edit"
[[ "$(python3 -I "$scaffold/scripts/server/inventory-set.py" "$repo/edit.yml" ansible_host=192.0.2.9)" == *unchanged* ]] \
  && ok "inventory-set.py changes nothing on a re-run" || bad "inventory-set.py re-run"
before="$(cat "$repo/edit.yml")"
python3 -I "$scaffold/scripts/server/inventory-set.py" "$repo/edit.yml" "Bad-Name=1" >/dev/null 2>&1 \
  && bad "inventory-set.py refuses a bad name" || ok "inventory-set.py refuses a bad name"
[[ "$(cat "$repo/edit.yml")" == "$before" ]] && ok "a refused edit leaves the file unchanged" || bad "a refused edit leaves the file unchanged"

# --set overrides one variable in the output only; --rebuild is retired, and
# the connection settings may not be overridden.
python3 -I "$scaffold/scripts/server/inventory-to-ini.py" "$repo/ansible/inventory.yml" /dev/null "$repo/out" --set vps_drill_box=false >/dev/null \
  && grep -q "vps_drill_box=false" "$repo/out" && ok "--set adds a variable to the output" || bad "--set adds a variable to the output"
grep -q vps_drill_box "$repo/ansible/inventory.yml" && bad "--set leaves the tracked inventory unchanged" || ok "--set leaves the tracked inventory unchanged"
python3 -I "$scaffold/scripts/server/inventory-to-ini.py" "$repo/ansible/inventory.yml" /dev/null "$repo/out" --set ansible_user=deploy >/dev/null 2>&1 \
  && bad "--set refuses an ansible_* name" || ok "--set refuses an ansible_* name"
python3 -I "$scaffold/scripts/server/inventory-to-ini.py" "$repo/ansible/inventory.yml" /dev/null "$repo/out" --rebuild >/dev/null 2>&1 \
  && bad "--rebuild is refused" || ok "--rebuild is refused"

if ((failures)); then echo "$failures check(s) failed"; exit 1; fi
echo "all inventory-to-ini checks passed"
