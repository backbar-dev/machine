#!/usr/bin/env bash
# shellcheck disable=SC2015  # the counter cannot fail
# Tests for scripts/server/check-inventory.sh. Run: bash scripts/tests/test-check-inventory.sh
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
CHECK="$ROOT/scripts/server/check-inventory.sh"
EXAMPLE="$ROOT/ansible/inventory/inventory.example.yml"
pass=0; fail=0
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT

repo() {
  rm -rf "$tmp/r"; mkdir -p "$tmp/r/ansible" "$tmp/r/secrets/host"
  cp "$EXAMPLE" "$tmp/r/ansible/inventory.yml"
  printf 'notify_ntfy_token=ENC[AES256_GCM,data:x]\nlog_export_aws_access_key_id=ENC[AES256_GCM,data:x]\nlog_export_aws_secret_access_key=ENC[AES256_GCM,data:x]\nsops_mac=ENC[AES256_GCM,data:x]\n' \
    > "$tmp/r/secrets/host/vars.env.sops"
}
add_host_var() { python3 - "$tmp/r/ansible/inventory.yml" "$1" <<'PY'
import sys
p, line = sys.argv[1], sys.argv[2]
s = open(p).read().replace("          log_export_aws_region: ap-southeast-2", "          log_export_aws_region: ap-southeast-2\n          " + line)
open(p, "w").write(s)
PY
}
expect() { # expect <rc> <grep pattern or -> <name>
  local want="$1" pat="$2" name="$3" rc=0 out
  out="$(SERVER_ROOT="$tmp/r" bash "$CHECK" 2>&1)" || rc=$?
  if [[ "$rc" -eq "$want" ]] && { [[ "$pat" == - ]] || grep -q -- "$pat" <<<"$out"; }; then
    pass=$((pass + 1))
  else
    fail=$((fail + 1)); echo "FAIL: $name (rc=$rc)"; printf '    %s\n' "$out"
  fi
}

repo; expect 0 OK "the example inventory passes"
rm -rf "$tmp/r"; mkdir -p "$tmp/r"; expect 0 "no ansible/inventory.yml" "a repo without an inventory passes with a note"
repo; add_host_var 'notify_deadman_token: abc'; expect 1 "looks like a secret" "a secret-shaped name is refused"
fake_key="AKIA""ABCDEFGHIJKLMNOP"  # built here, so no key-shaped literal sits in the repo
repo; add_host_var "x: \"$fake_key\""; expect 1 "AWS access key" "a secret-shaped value is refused"
fake_pq="AGE-SECRET-KEY-""PQ-1QQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQ"
repo; add_host_var "y: \"$fake_pq\""; expect 1 "an age secret key" "a hybrid post-quantum age identity is refused"
repo; add_host_var "x: \"{{ lookup('pipe', 'id') }}\""; expect 3 "template or lookup" "a lookup is refused"
repo; add_host_var "x: \"#jinja2:variable_start_string:'[%'\""; expect 3 "template or lookup" "a template header is refused"
repo; add_host_var 'y: !unsafe "x"'; expect 3 "not readable YAML" "a YAML tag is refused"
repo; sed -i.bak '/notify_deadman_url/d' "$tmp/r/ansible/inventory.yml"; expect 1 "notify_deadman_url" "a missing required variable is refused"
repo; sed -i.bak '/notify_deadman_url/d' "$tmp/r/ansible/inventory.yml"; add_host_var 'notify_deadman_accept_none: true'; expect 0 OK "an explicit opt-out passes"
repo; sed -i.bak '/notify_deadman_url/d' "$tmp/r/ansible/inventory.yml"; add_host_var 'notify_heartbeat_cloudwatch: true'; expect 1 "notify_heartbeat_aws_secret_access_key" "the CloudWatch heartbeat needs its key"
repo; sed -i.bak '/notify_deadman_url/d' "$tmp/r/ansible/inventory.yml"; add_host_var 'notify_heartbeat_cloudwatch: true'
printf 'notify_heartbeat_aws_access_key_id=ENC[x]\nnotify_heartbeat_aws_secret_access_key=ENC[x]\n' >> "$tmp/r/secrets/host/vars.env.sops"; expect 0 OK "the CloudWatch heartbeat satisfies the dead-man requirement"
repo; sed -i.bak 's/^\(          deploy_user_public_key:\).*/\1 ""/' "$tmp/r/ansible/inventory.yml"; expect 1 "deploy_user_public_key" "the deploy key must be literal"
repo; sed -i.bak '/deploy_repo_url/d' "$tmp/r/ansible/inventory.yml"; expect 1 "deploy_repo_url" "restricted mode on the release tree needs the repo URL"
repo; sed -i.bak '/deploy_admin_public_key/d' "$tmp/r/ansible/inventory.yml"; expect 1 "deploy_admin_public_key" "an unset admin key is refused"
repo; python3 - "$tmp/r/ansible/inventory.yml" <<'PY'
import re, sys
p = sys.argv[1]; s = open(p).read()
k = re.search(r'deploy_user_public_key: "([^"]+)"', s).group(1)
open(p, "w").write(re.sub(r'(deploy_admin_public_key: )"[^"]+"', lambda m: m.group(1) + '"' + k + '"', s))
PY
expect 1 "shared-admin-key" "a shared admin and deploy key is refused"
add_host_var 'deploy_access_exceptions: [{name: shared-admin-key, reason: "Drill box with one key, deleted after the run."}]'; expect 0 OK "a declared shared-key exception passes"
repo; add_host_var 'deploy_restricted_mode: false'; expect 1 "unrestricted-deploy" "unrestricted deploy needs an exception"
repo; add_host_var 'deploy_restricted_mode: false'; add_host_var 'deploy_access_exceptions: [{name: unrestricted-deploy}]'; expect 1 "needs a reason" "an exception without a reason is refused"
repo; add_host_var 'deploy_restricted_mode: false'; add_host_var 'deploy_access_exceptions: [{name: unrestricted-deploy, reason: "Single-operator staging box, access reviewed monthly."}]'; expect 0 OK "unrestricted deploy with a declared exception passes"
repo; add_host_var 'deploy_admin_key_allow_shared: true'; expect 1 "no longer has any effect" "the retired shared-key switch is refused"
repo; add_host_var 'deploy_restricted_mode: false'; add_host_var 'vps_drill_box: true'; expect 1 "unrestricted-deploy" "the drill marker grants no exemption"
repo; add_host_var 'vps_drill_box: true'; expect 1 "main branch" "a drill box on main is refused"
repo; printf 'molecule_test=ENC[x]\n' >> "$tmp/r/secrets/host/vars.env.sops"; expect 1 "molecule_test" "the secret file may not set molecule_test"
repo; printf 'deploy_restricted_mode=ENC[x]\n' >> "$tmp/r/secrets/host/vars.env.sops"; expect 1 "sets deploy_restricted_mode, which" "the secret file may not set access settings"
repo; add_host_var 'deploy_verify_signature: false'; expect 1 "unsigned-deploy" "unsigned deploys need an exception"
repo; add_host_var 'deploy_release_tree: false'; expect 1 "checkout-layout" "the checkout layout needs an exception"
repo; add_host_var 'deploy_access_exceptions: [{name: made-up, reason: "A reason that is long enough."}]'; expect 1 "made-up" "an unknown exception name is refused"
repo; sed -i.bak 's/ansible_user: admin/ansible_user: deploy/' "$tmp/r/ansible/inventory.yml"; expect 1 "ansible_user: admin" "restricted plays must connect as admin"
repo; printf 'log_export_aws_access_key_id=ENC[x]\nsops_mac=ENC[x]\n' > "$tmp/r/secrets/host/vars.env.sops"; expect 1 "log_export_aws_secret_access_key" "the log export credentials are required"
repo; printf 'ansible_become=ENC[x]\n' >> "$tmp/r/secrets/host/vars.env.sops"; expect 1 "sets ansible_become, which" "the secret file may not set ansible_*"
repo; add_host_var 'notify_ntfy_token: x'; expect 1 "set both" "a variable in both places is refused"
repo; sed -i.bak '/provision_data_class/d' "$tmp/r/ansible/inventory.yml"; expect 1 "provision_data_class" "the data class is required"
repo; printf 'plugin: script\n' >> "$tmp/r/ansible/inventory.yml"; expect 3 "inventory plugin" "an inventory plugin is refused"

for v in deploy_user_public_key deploy_allowed_signers deploy_stack_exceptions deploy_allow_direct_docker_for_admin deploy_allowed_app_manage_commands \
         audit_compose_exceptions deploy_user deploy_admin_user deploy_repo_url deploy_branch deploy_two_signature ssh_permit_root_login \
         ssh_password_authentication lock_root_password firewall_allowed_tcp_ports host_apply_galaxy_artifacts host_apply_ansible_core_wheel_sha256 \
         vps_drill_box notify_job_result_units xnotify_ntfy_token notify_ntfy_token_x; do
  repo; printf '%s=ENC[x]\n' "$v" >> "$tmp/r/secrets/host/vars.env.sops"; expect 1 "sets $v, which" "the secret file may not set $v"
done
# Every credential and private address the setup tools, the docs and the roles
# put in the secret file is accepted there.
for v in notify_ntfy_url notify_fallback_url notify_gateway_ntfy_url notify_deadman_token notify_heartbeat_aws_access_key_id \
         notify_heartbeat_aws_secret_access_key availability_fetch_url availability_fetch_evidence_url deploy_push_trigger_token \
         deploy_push_trigger_url log_export_s3_uri; do
  repo; sed -i.bak "/^          $v:/d" "$tmp/r/ansible/inventory.yml"; printf '%s=ENC[x]\n' "$v" >> "$tmp/r/secrets/host/vars.env.sops"
  expect 0 OK "the secret file may set $v"
done

# Of the ansible_* settings only the connection ones a server needs pass, at
# whatever level they are written.
repo; add_host_var 'ansible_port: 2222'; expect 0 OK "the connection settings pass"
for v in ansible_connection ansible_become ansible_remote_tmp ansible_shell_type ansible_ssh_common_args Ansible_Port ansible_host_x; do
  repo; add_host_var "$v: x"; expect 3 "sets '$v'. Of the ansible_" "$v is refused on a host"
done
repo; printf '  vars:\n    ansible_connection: local\n' >> "$tmp/r/ansible/inventory.yml"; expect 3 "ansible_connection" "the names are checked on all"
repo; printf '    others:\n      vars:\n        ansible_connection: local\n' >> "$tmp/r/ansible/inventory.yml"; expect 3 "ansible_connection" "the names are checked on a group"
repo; add_host_var 'vars: {deeper: [{ansible_connection: local}]}'; expect 3 "ansible_connection" "the names are checked inside a value"
repo; add_host_var 'ansible_connection: local'; sed -i.bak '/provision_data_class/d' "$tmp/r/ansible/inventory.yml"; expect 3 "ansible_connection" "another fault does not lower the status"
repo; sed -i.bak 's#ansible_python_interpreter: .*#ansible_python_interpreter: /usr/bin/python3.12#' "$tmp/r/ansible/inventory.yml"; expect 3 "other than /usr/bin/python3" "only the system Python is accepted"
repo; sed -i.bak '/ansible_python_interpreter/d' "$tmp/r/ansible/inventory.yml"; expect 0 OK "the interpreter may be left out"
repo; add_host_var '_ansible_connection: x'; expect 3 "sets '_ansible_connection'. Of the ansible_" "a leading underscore does not change the rule"

# The inventory holds only plain YAML values, in the layout the check reads.
for v in '!!binary eA==' '!!omap [a: b]' '!!pairs [a: b]' '!!set {a}'; do
  t="${v%% *}"; repo; add_host_var "x: [{y: $v}]"; expect 3 "YAML tag $t is not allowed" "only plain values are accepted ($t)"
done
repo; add_host_var 'x: [1, 1.5, true, null, 2026-12-22, 2026-12-22 10:00:00, {a: [b]}]'; expect 0 OK "every plain value passes"
repo; add_host_var 'x: [&a [b], *a]'; expect 0 OK "a value may be used twice"
sed '/^for _t in/,/^    Loader/d' "$CHECK" > "$tmp/check.sh"
repo; add_host_var 'x: !!set {a}'; CHECK="$tmp/check.sh" expect 3 "a kind the check does not read (set)" "a kind of value the check does not know is refused"
# Names and values are single lines, wherever they are.
for v in 'x: "first\nsecond"' 'x: "first\rsecond"' 'x: "first\tsecond"' 'x: "first\u0085second"' 'x: "first\u2028second"' 'x: "one\n\n"' \
         'x: ["one", "first\nsecond"]' 'x: {y: [{z: "first\nsecond"}]}' 'x: {"first\nsecond": 1}' 'x: {"one\n": 1}'; do
  repo; add_host_var "$v"; expect 3 "is not a single line" "$v is refused"
done
repo; add_host_var $'x: |\n            first\n            second'; expect 3 "myserver.x' is not a single line" "a block of two lines is refused by name"
# A value may not end in a backslash, wherever it is.
for v in "x: one\\" "x: 'one\\  '" 'x: "one\\\n"' 'x: ["one\\", two]' 'x: {y: [{z: "one\\"}]}' 'x: {"one\\": 1}'; do
  repo; add_host_var "$v"; expect 3 "may not end in a backslash" "$v is refused"
done
repo; add_host_var $'x: |\n            one\\'; expect 3 "the value of 'all.*myserver.x' may not end in a backslash" "a block that ends in a backslash is refused by name"
repo; add_host_var 'x: "one\\two"'; expect 0 OK "a backslash inside a value passes"
repo; add_host_var 'x: "second\\"'; expect 3 - "a value that ends in a backslash is refused"
shows_no_value() {
  local said; said="$(SERVER_ROOT="$tmp/r" bash "$CHECK" 2>&1 || true)"
  if [[ "$said" == *second* ]]; then fail=$((fail + 1)); echo "FAIL: the refusal shows the value: $said"; else pass=$((pass + 1)); fi
}
shows_no_value
repo; add_host_var $'x: |\n            first\n            second'
shows_no_value
repo; add_host_var $'x: first\n            second'; expect 0 OK "a plain value folded over two lines passes"
repo; add_host_var $'x: |\n            one'; expect 0 OK "a block of one line passes"
repo; add_host_var $'x: >\n            first\n            second'; expect 0 OK "a folded text of one line passes"
repo; add_host_var 'x: &a [*a]'; expect 3 "a value that contains itself" "a value that contains itself is refused"
for k in children hosts; do
  repo; printf '    others:\n      %s: [a]\n' "$k" >> "$tmp/r/ansible/inventory.yml"; expect 3 "group others: $k is not a mapping" "$k must be a mapping"
done
repo; python3 -c 'print("  vars: {x: " + "[" * 3000 + "]" * 3000 + "}")' >> "$tmp/r/ansible/inventory.yml"; expect 3 "the check could not finish" "a check that cannot finish refuses"

# The inventory is a plain file.
repo; chmod +x "$tmp/r/ansible/inventory.yml"; expect 3 "must be a plain YAML file" "an executable inventory is refused"
repo; { echo '#!/usr/bin/env x'; cat "$tmp/r/ansible/inventory.yml"; } > "$tmp/i"; cp "$tmp/i" "$tmp/r/ansible/inventory.yml"; expect 3 "must be a plain YAML file" "an inventory with an interpreter line is refused"
# Python takes no module from the directory the check is run in.
repo; for n in yaml site re stat; do echo 'raise SystemExit(9)' > "$tmp/r/$n.py"; done
(cd "$tmp/r" && SERVER_ROOT="$tmp/r" bash "$CHECK" >/dev/null 2>&1) && pass=$((pass + 1)) || { fail=$((fail + 1)); echo "FAIL: a module in the current directory was used"; }

# ansible/ holds only files the check knows; anything else exits 3 with the
# path and the remedy. What Ansible loads from these places is shown with the
# real Ansible in test_unjudged_host_settings.py.
put() { mkdir -p "$(dirname "$tmp/r/ansible/$1")"; echo 'deploy_restricted_mode: false' > "$tmp/r/ansible/$1"; }
for f in host_vars/myserver.yml host_vars/myserver host_vars/myserver/deep/b.json group_vars/all.yml group_vars/all Host_Vars/myserver.yml \
         ansible.cfg library/command.py filter_plugins/f.py vars_plugins/v.py lookup_plugins/l.py roles/x/tasks/main.yml \
         collections/ansible_collections/a/b/plugins/vars/v.py inventory.ini inventory.yaml hosts.ini backup.yml.d/x inventory.yml.old INVENTORY.yml.d/x extra.yml .hidden/x; do
  repo; put "$f"; expect 3 "holds ansible/$f, which" "ansible/$f is refused by name"
done
repo; put host_vars/myserver.yml; expect 3 "Move each setting into ansible/inventory.yml, where it is judged" "the refusal gives the remedy"
repo; put host_vars/myserver.yml; echo 'a: !x b' >> "$tmp/r/ansible/inventory.yml"; expect 3 "host_vars" "an inventory that fails too does not hide the refusal"
repo; for n in 1 2 3 4 5; do put "host_vars/h$n.yml"; done; expect 3 "h3.yml and 2 more," "a long list is cut short"
repo; put $'host_vars/a\nb\e.yml'; expect 3 "host_vars/a?b?.yml" "control characters in a name are not printed"
repo; mkdir -p "$tmp/r/docs/v"; ln -s ../docs/v "$tmp/r/ansible/host_vars"; expect 3 "holds ansible/host_vars, which" "a linked folder is refused"
repo; mkdir "$tmp/r/ansible/group_vars"; ln -s ../../README.md "$tmp/r/ansible/group_vars/all.yml"; expect 3 "group_vars/all.yml" "a linked file is refused"
repo; echo x > "$tmp/r/README.md"; ln -s ../README.md "$tmp/r/ansible/backup.yml"; expect 3 "holds ansible/backup.yml, which" "a link in place of a known file is refused"
repo; mkdir "$tmp/r/ansible/hosts"; echo x > "$tmp/r/ansible/hosts/x"; expect 3 "ansible/hosts/x" "a folder in place of a known file is refused"
repo; mv "$tmp/r/ansible" "$tmp/r/real"; ln -s real "$tmp/r/ansible"; expect 3 "holds ansible, which" "a linked ansible/ is refused"
repo; for f in audit-exceptions.yml backup.yml hosts hosts.example README.md .gitkeep inventory.yml.bak; do echo x > "$tmp/r/ansible/$f"; done
expect 0 OK "every file the server template and the docs put in ansible/ passes"
rm -rf "$tmp/r"; mkdir -p "$tmp/r/ansible/host_vars"; expect 0 "no ansible/inventory.yml" "a repo whose inventory is kept elsewhere is left alone"

echo "check-inventory tests: $pass passed, $fail failed"
[[ "$fail" -eq 0 ]]
