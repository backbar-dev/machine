#!/usr/bin/env bash
# test-delegated-remote-tmp.sh -- two faults the 15 December 2026 provisioning
# trial hit, kept from coming back.
#
# 1. Every task in ansible/ delegated to localhost sets an absolute
#    ansible_remote_tmp. Left as ~/.ansible/tmp, the local connection expands
#    ~ for the user Ansible resolves for the delegated task, which on a Mac
#    was root ("/var/root/.ansible/tmp"), and the task failed with "Failed to
#    create temporary directory".
# 2. The example inventory's deploy_allowed_signers is a list, and an INI line
#    written as the setup script prints it is a list too, not a string.
# Needs python3 with PyYAML and ansible-inventory.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
fails=0
ok_() { printf 'ok: %s\n' "$*"; }
bad() { printf 'FAIL: %s\n' "$*" >&2; fails=$((fails + 1)); }

if python3 - "$here/ansible" <<'PY'
import sys, pathlib, yaml

bad = []

def tasks(node):
    if isinstance(node, list):
        for item in node:
            yield from tasks(item)
    elif isinstance(node, dict):
        if "delegate_to" in node or "local_action" in node:
            yield node
        for key, value in node.items():
            if key in ("block", "rescue", "always", "tasks", "pre_tasks", "post_tasks", "handlers"):
                yield from tasks(value)

for path in sorted(pathlib.Path(sys.argv[1]).rglob("*.yml")):
    if "/molecule/" in str(path) or "/files/" in str(path):
        continue
    try:
        docs = list(yaml.safe_load_all(path.read_text()))
    except yaml.YAMLError:
        continue  # a template or non-Ansible file
    for doc in docs:
        for t in tasks(doc):
            target = str(t.get("delegate_to", "localhost" if "local_action" in t else ""))
            if target not in ("localhost", "127.0.0.1"):
                continue
            if any(k in t for k in ("ansible.builtin.assert", "assert", "ansible.builtin.debug", "debug",
                                    "ansible.builtin.fail", "ansible.builtin.set_fact")):
                continue  # runs on the controller and makes no remote temporary directory
            tmp = str((t.get("vars") or {}).get("ansible_remote_tmp", ""))
            if "expanduser" not in tmp or not tmp.lstrip("{ '\"").startswith("~"):
                bad.append(f"{path}: {t.get('name', '?')}")
for b in bad:
    print(b, file=sys.stderr)
sys.exit(1 if bad else 0)
PY
then ok_ "every task delegated to localhost sets an absolute remote tmp"
else bad "a task delegated to localhost has no absolute ansible_remote_tmp (listed above)"; fi

expect() {  # expect <description> <actual> <wanted glob>
  # shellcheck disable=SC2254
  case "$2" in $3) ok_ "$1" ;; *) bad "$1 (got '$2')" ;; esac
}

inv_json() { ansible-inventory -i "$1" --list 2>/dev/null; }
signers_type() {
  python3 -c '
import json, sys
d = json.load(sys.stdin)
v = d["_meta"]["hostvars"]
for h in v.values():
    s = h.get("deploy_allowed_signers")
    print(type(s).__name__ + ":" + str(len(s) if isinstance(s, list) else "-"))
    break
'
}

got="$(inv_json "$here/ansible/inventory/inventory.example.yml" | signers_type || true)"
expect "the example inventory's deploy_allowed_signers is a list" "$got" "list:1"

# The line setup.sh signing prints, taken from the script itself.
line="$(grep -o 'deploy_allowed_signers=\[.*\]' "$here/scripts/server/setup.sh" | head -1)"
if [[ -z "$line" || "$line" == *"='"* ]]; then
  bad "setup.sh does not print deploy_allowed_signers as a bare list"
else
  # shellcheck disable=SC2016
  rendered="$(printf '%s\n' "$line" | sed 's/\\"/"/g; s/\$([^)]*\$([^)]*)[^)]*)/you@example.org ssh-ed25519 AAAA/; s/\$([^)]*)/you@example.org ssh-ed25519 AAAA/g')"
  printf '[servers]\nbox\n[servers:vars]\n%s\n' "$rendered" > "$work/hosts"
  got="$(inv_json "$work/hosts" | signers_type || true)"
  expect "the INI line setup.sh prints parses as a list" "$got" "list:1"
fi

# The documented INI form parses as a list, and the quoted form does not.
printf '[servers]\nbox\n[servers:vars]\ndeploy_allowed_signers=["a@b ssh-ed25519 AAAA"]\n' > "$work/good"
printf '[servers]\nbox\n[servers:vars]\ndeploy_allowed_signers='"'"'["a@b ssh-ed25519 AAAA"]'"'"'\n' > "$work/quoted"
expect "an INI list without outer quotes is a list" "$(inv_json "$work/good" | signers_type)" "list:1"
expect "an INI list in outer quotes is a string (the assertion refuses it)" "$(inv_json "$work/quoted" | signers_type)" "str:*"

((fails == 0)) || { printf '%d failure(s)\n' "$fails" >&2; exit 1; }
