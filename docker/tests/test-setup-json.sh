#!/usr/bin/env bash
# Checks for 'setup.sh --json', run by CI's lint job and by hand:
#
#   bash docker/tests/test-setup-json.sh
#
# A throwaway server repo with a stub ssh: no network and no server. The JSON
# output must be one valid object on stdout, name every step with a known
# state, separate the steps an assistant can do from the ones that wait for a
# person (with the reason), give the exact command where a step has one, keep
# the exit status of the prose checklist, and leave the prose unchanged.
# Needs python3, sops and age-keygen, which the tools step looks for.
# ok and bad always succeed, so 'test && ok || bad' cannot run both.
# shellcheck disable=SC2015
set -euo pipefail

here="$(cd "$(dirname "$0")/../.." && pwd)"
failures=0
ok() { echo "ok: $1"; }
bad() { echo "FAIL: $1"; failures=$((failures + 1)); }

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
repo="$work/server" stubs="$work/bin"
mkdir -p "$repo/scripts" "$repo/ansible" "$repo/.generated/caddy" "$stubs"
ln -s "$here" "$repo/scaffold"
: > "$repo/docker-compose.yml"
git -C "$repo" init -q
git -C "$repo" config commit.gpgsign false
cat > "$stubs/ssh" <<'STUB'
#!/usr/bin/env bash
if [[ "$1" == -G ]]; then
  case "$2" in clinic) echo "hostname 192.0.2.10" ;; *) echo "hostname $2" ;; esac
  exit 0
fi
exit 255
STUB
for c in ansible-playbook ansible-galaxy; do printf '#!/usr/bin/env bash\nexit 0\n' > "$stubs/$c"; done
chmod +x "$stubs"/*
export PATH="$stubs:$PATH" SERVER_ROOT="$repo"

setup() { (cd "$repo" && bash "$here/scripts/server/setup.sh" "$@" </dev/null); }
# field <json> <python expression over d>: print the expression's value.
field() { python3 -c 'import json,sys; d=json.loads(sys.argv[1]); print(eval(sys.argv[2]))' "$1" "$2"; }

# --- nothing set up: one JSON object, every step pending or done -------------
rc=0
out="$(setup --json 2>"$work/err")" || rc=$?
[[ $rc -eq 3 ]] && ok "--json exits 3 while a step is pending" || bad "--json exits 3 while a step is pending (got $rc)"
python3 -c 'import json,sys; json.loads(sys.stdin.read())' <<< "$out" \
  && ok "--json prints one valid JSON object on stdout" || bad "--json prints one valid JSON object on stdout: $out"
[[ "$(field "$out" 'd["schema"], d["complete"], d["next"]')" == "(1, False, 'signing')" ]] \
  && ok "the object names its schema, that setup is incomplete, and the next step" \
  || bad "the object names its schema, that setup is incomplete, and the next step: $(field "$out" 'd["schema"], d["complete"], d["next"]')"
ids="$(field "$out" '" ".join(s["id"] for s in d["steps"])')"
[[ "$ids" == "tools signing codeowners encryption-keys recovery-key-offline inventory domain ntfy-password outside-services email gateway-keys dns" ]] \
  && ok "every step is listed once, in order, by id" || bad "every step is listed once, in order, by id: $ids"
[[ "$(field "$out" 'all(set(s) == {"id","title","state","human","why","missing","remediation"} and s["state"] in ("done","todo","blocked-on-human") and set(s["remediation"]) == {"command","doc"} for s in d["steps"])')" == True ]] \
  && ok "each step carries the same fields and a known state" || bad "each step carries the same fields and a known state"
[[ "$(field "$out" 'all((s["state"] == "done") == (s["missing"] == []) and (s["state"] == "blocked-on-human") == s["human"] and (s["why"] is not None) == s["human"] for s in d["steps"])')" == True ]] \
  && ok "state, missing, human and why agree on every step" || bad "state, missing, human and why agree on every step"
[[ "$(field "$out" 'next(s for s in d["steps"] if s["id"] == "signing")["state"]')" == blocked-on-human ]] \
  && ok "signing waits for a person" || bad "signing waits for a person"
[[ "$(field "$out" 'next(s for s in d["steps"] if s["id"] == "signing")["remediation"]["command"]')" == "bash scripts/setup.sh signing" ]] \
  && ok "signing gives the exact command" || bad "signing gives the exact command"
[[ "$(field "$out" 'next(s for s in d["steps"] if s["id"] == "codeowners")["state"]')" == "done" ]] \
  && ok "a step with nothing missing is done" || bad "a step with nothing missing is done"
[[ "$(field "$out" 'next(s for s in d["steps"] if s["id"] == "domain")["state"]')" == todo ]] \
  && ok "a step the assistant can do is todo, not blocked" || bad "a step the assistant can do is todo, not blocked"
[[ "$(field "$out" 'next(s for s in d["steps"] if s["id"] == "inventory")["state"]')" == blocked-on-human ]] \
  && ok "with no inventory, the VPS purchase waits for a person" || bad "with no inventory, the VPS purchase waits for a person"
tools_doc="$(field "$out" 'next(s for s in d["steps"] if s["id"] == "tools")["remediation"]["doc"]')"
inventory_doc="$(field "$out" 'next(s for s in d["steps"] if s["id"] == "inventory")["remediation"]["doc"]')"
[[ -f "$repo/$tools_doc" && -f "$repo/$inventory_doc" ]] \
  && ok "the tools and inventory guides open from the server repo" || bad "missing setup guides: $tools_doc, $inventory_doc"
[[ "$(field "$out" 'next(s for s in d["steps"] if s["id"] == "inventory")["missing"]')" == *"at least 1 GB of memory"* ]] \
  && ok "the checklist gives the supported 1 GB minimum" || bad "the checklist omits the 1 GB minimum"
[[ "$out" != *$'\033'* ]] && ok "the JSON carries no terminal colours" || bad "the JSON carries no terminal colours"

# Check owner fields only. Neither comments nor teams name an individual.
mkdir -p "$repo/.github"
git -C "$repo" remote add origin git@github.com:example/clinic.git
check_owner_step() {
  local state
  state="$(field "$(setup --json 2>/dev/null || true)" 'next(s for s in d["steps"] if s["id"] == "codeowners")["state"]')"
  [[ "$state" == "$1" ]] && ok "$2" || bad "$2 (got $state)"
}
printf 'apps/*/deploy.sh @ops @your-github-handle\r\n' > "$repo/.github/CODEOWNERS"
check_owner_step todo "Theatre's current CODEOWNERS placeholder is reported"
printf '* @uppertoe\n' > "$repo/.github/CODEOWNERS"
check_owner_step todo "the earlier template owner is reported on other repositories"
git -C "$repo" remote set-url origin ssh://git@github.com/UpperToe/clinic.git
check_owner_step "done" "the owner of their own repository is allowed"
git -C "$repo" remote set-url origin git@github.com:example/clinic.git
printf '# @your-github-handle\n* @uppertoe/review @uppertoe-helper # @uppertoe\n' > "$repo/.github/CODEOWNERS"
check_owner_step "done" "comments, teams and similar login names are left alone"

# A fresh clone keeps the tracked inventory. The local hosts file stays on the setup laptop.
printf 'all:\n  children:\n    servers:\n      hosts:\n        clinic:\n          ansible_host: 192.0.2.10\n' > "$repo/ansible/inventory.yml"
rc=0
out="$(setup --json 2>/dev/null)" || rc=$?
inv="$(field "$out" 'next(s for s in d["steps"] if s["id"] == "inventory")')"
[[ $rc -eq 3 && "$inv" == *"blocked-on-human"* && ! -e "$repo/ansible/hosts" && "$inv" != *"purchase"* && "$inv" != *"hosts.example"* ]] \
  && ok "a tracked inventory needs neither a new purchase nor a second inventory" || bad "tracked inventory advice: $inv"
inventory_doc="$(field "$out" 'next(s for s in d["steps"] if s["id"] == "inventory")["remediation"]["doc"]')"
[[ "$inv" == *"ansible/inventory.yml"* && "$inv" == *"scripts/new-server"*"original checkout"* && "$inventory_doc" == scaffold/docs/12-applying-scaffold-updates.md && -f "$repo/$inventory_doc" ]] \
  && ok "a fresh clone points to setup and existing server instructions" || bad "missing tracked inventory instructions: $inv"
advice="$(field "$out" 'next(s for s in d["steps"] if s["id"] == "inventory")["missing"][0]')"
rc=0
prose="$(setup 2>&1)" || rc=$?
[[ $rc -eq 3 && "$prose" == *"$advice"* && "$prose" == *"Running the play by hand"* && "$prose" != *"buys a VPS"* && "$prose" != *"hosts.example"* ]] \
  && ok "the printed checklist gives the same tracked inventory advice" || bad "printed tracked inventory advice: $prose"

# --- a step a person starts and the assistant finishes -----------------------
printf '[servers]\nclinic ansible_host=YOUR_SERVER_IP provision_data_class=public\n' > "$repo/ansible/hosts"
out="$(setup --json 2>/dev/null)" || true
inv="$(field "$out" 'next(s for s in d["steps"] if s["id"] == "inventory")')"
[[ "$(field "$out" 'next(s for s in d["steps"] if s["id"] == "inventory")["state"]')" == todo && "$inv" == *"set ansible_host"* ]] \
  && ok "once the VPS is bought, setting its address is the assistant's to do" || bad "once the VPS is bought, setting its address is the assistant's to do: $inv"

# --- ntfy's admin password is asked for before the run -----------------------
# Without NTFY_ADMIN_PASSWORD no ntfy admin user exists, and provision.sh
# cannot make the alert token at stage 9 (the trial of 2026-12-14).
ntfy_state() { field "$(setup --json 2>/dev/null || true)" 'next(s for s in d["steps"] if s["id"] == "ntfy-password")["state"]'; }
[[ "$(ntfy_state)" == "done" ]] && ok "a server without the ntfy app needs no ntfy password" || bad "a server without the ntfy app needs no ntfy password"
mkdir -p "$repo/apps/ntfy"
printf 'include:\n  - apps/ntfy/docker-compose.yml\n' > "$repo/docker-compose.yml"
out="$(setup --json 2>/dev/null)" || true
step="$(field "$out" 'next(s for s in d["steps"] if s["id"] == "ntfy-password")')"
[[ "$(ntfy_state)" == todo && "$step" == *"NTFY_ADMIN_PASSWORD"* && "$step" == *"bash scripts/setup.sh ntfy-password"* ]] \
  && ok "with the ntfy app and no password, the step is the assistant's to do, with the command" || bad "ntfy-password step: $step"
printf '[servers]\nclinic ansible_host=YOUR_SERVER_IP provision_data_class=public notify_ntfy_token=tk_test\n' > "$repo/ansible/hosts"
[[ "$(ntfy_state)" == "done" ]] && ok "a server whose alert token is already made needs no ntfy password" || bad "a server whose alert token is already made needs no ntfy password"
printf '[servers]\nclinic ansible_host=YOUR_SERVER_IP provision_data_class=public\n' > "$repo/ansible/hosts"
: > "$repo/docker-compose.yml"
rmdir "$repo/apps/ntfy" "$repo/apps"

# --- the prose checklist is unchanged ----------------------------------------
rc=0
prose="$(setup 2>&1)" || rc=$?
[[ $rc -eq 3 && "$prose" == *"step(s) pending. Next: 2. Signed commits"* && "$prose" == *"To do (a person: bash scripts/setup.sh signing)"* && "$prose" != *'"schema"'* ]] \
  && ok "without --json the checklist prints as before" || bad "without --json the checklist prints as before (rc $rc)"
rc=0
setup --help | grep -q -- '--json' && ok "--help documents --json" || bad "--help documents --json"

# Email setup needs the site's domain and alert address.
printf 'include:\n  - apps/auth/docker-compose.yml\n' > "$repo/docker-compose.yml"
out="$(setup --json 2>/dev/null)" || true
email='next(s for s in d["steps"] if s["id"] == "email")'
[[ "$(field "$out" "$email"'["state"]')" == blocked-on-human \
   && "$(field "$out" "$email"'["remediation"]["command"] is None')" == True \
   && "$(field "$out" "$email"'["remediation"]["doc"]')" == scaffold/docs/03-provisioning-a-server.md ]] \
  && ok "email setup keeps the human step and points to the guide for the full command" \
  || bad "email setup needs the human step and the guide in place of an incomplete command"

echo
if ((failures)); then echo "$failures check(s) failed"; exit 1; fi
echo "all setup.sh --json checks passed"
