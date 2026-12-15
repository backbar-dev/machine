#!/usr/bin/env bash
# Checks for provision.sh's preflight and --dry-run, run by CI's lint job and
# by hand:
#
#   bash docker/tests/test-provision-preflight.sh
#
# A throwaway server repo with stub ssh, ansible and git signing settings: no
# network and no server. --dry-run must report every failed gate at once and
# still preview every stage; the ssh alias check must notice a missing entry;
# the DNS check must refuse a host that answers with another address; a
# dead-man URL on an IP address is recognised; restore.sh reads only the SOPS
# recovery set, refuses a retired bundle, previews a fresh clone from the
# tracked inventory, connects with the inventory's key, and bootstraps with a
# root key when given one. Needs sops, age-keygen and PyYAML.
# ok and bad always succeed, so 'test && ok || bad' cannot run both.
# shellcheck disable=SC2015,SC2016,SC2031
set -euo pipefail

here="$(cd "$(dirname "$0")/../.." && pwd)"
failures=0
# Named apart from the library's ok/warn, which this test sources below.
ok_() { echo "ok: $1"; }
bad() { echo "FAIL: $1"; failures=$((failures + 1)); }

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
repo="$work/server" stubs="$work/bin"
mkdir -p "$repo/scripts" "$repo/ansible" "$repo/.generated/caddy" "$stubs"
ln -s "$here" "$repo/scaffold"
: > "$repo/docker-compose.yml"
printf '[servers]\nclinic ansible_host=192.0.2.10\n\n[servers:vars]\nansible_user=deploy\n' > "$repo/ansible/hosts"
git -C "$repo" init -q
git -C "$repo" config commit.gpgsign false

# ssh: "-G <alias>" prints the config ssh would use; a known alias maps to the
# inventory address, anything else to itself (as real ssh does). Every
# connection fails, as to a box that does not exist yet.
cat > "$stubs/ssh" <<'EOF'
#!/usr/bin/env bash
[[ -z "${SSH_LOG:-}" ]] || printf '%s\n' "$*" >> "$SSH_LOG"
if [[ "$1" == -G ]]; then
  case "$2" in clinic) echo "hostname 192.0.2.10" ;; *) echo "hostname $2" ;; esac
  exit 0
fi
exit 255
EOF
for c in ansible-playbook ansible-galaxy scp; do printf '#!/usr/bin/env bash\nexit 0\n' > "$stubs/$c"; done
# gh does not run, so the preflight's GitHub check stays off the network.
printf '#!/usr/bin/env bash\nexit 127\n' > "$stubs/gh"
chmod +x "$stubs"/*
# The real Ansible tools, for the fault cases at the end (the stubs above stand in for them elsewhere).
real="$work/real"; mkdir -p "$real"
for c in ansible-inventory ansible-playbook ansible-galaxy; do
  [[ -x "$(command -v "$c" 2>/dev/null || true)" ]] && ln -s "$(command -v "$c")" "$real/$c"
done
# caffeinate records its arguments, so a real run never holds this machine awake.
printf '#!/usr/bin/env bash\necho "$*" >> "${CAFF_LOG:-/dev/null}"\n' > "$stubs/caffeinate"
chmod +x "$stubs/caffeinate"
# The server's SSH port answers (the preflight's connect check), unless a case says otherwise.
printf '#!/usr/bin/env bash\n[[ "${TCP_OPEN_RC:-0}" == 0 ]]\n' > "$stubs/tcp-open"
chmod +x "$stubs/tcp-open"
export PATH="$stubs:$PATH" SERVER_ROOT="$repo" PF_TCP_OPEN="$stubs/tcp-open"

# --- --dry-run with nothing set up: every gate listed, every stage previewed
rc=0
out="$(cd "$repo" && bash "$here/scripts/server/provision.sh" --dry-run clinic 2>&1)" || rc=$?
[[ $rc -eq 1 ]] && ok_ "--dry-run with failed gates exits 1" || bad "--dry-run with failed gates exits 1 (got $rc)"
for gate in "no git 'origin' remote" "not signed with an SSH key" "no .sops.yaml" "secrets/.env.sops has no DOMAIN" \
            "provision_data_class" "log_export_s3_uri is unset" \
            "deploy_repo_url in the inventory"; do
  [[ "$out" == *"$gate"* ]] && ok_ "--dry-run reports: $gate" || bad "--dry-run reports: $gate"
done
# The dead-man heartbeat is made by the run itself, in the AWS stage, so a
# missing one is not a gate any more.
[[ "$out" != *"notify_deadman_url is unset"* && "$out" == *"python3 scripts/heartbeat-setup.py enable --server clinic"* ]] \
  && ok_ "--dry-run commissions the CloudWatch heartbeat in the AWS stage, not as a gate" \
  || bad "--dry-run commissions the CloudWatch heartbeat in the AWS stage, not as a gate"
[[ "$out" == *"11/11 Verify"* && "$out" == *"would run: scripts/post-provision-smoke-test.sh"* ]] \
  && ok_ "--dry-run previews every stage past the gates" || bad "--dry-run previews every stage past the gates"
[[ "$out" == *"Dry run:"*"gate(s) would stop a real run"* ]] && ok_ "--dry-run ends with the list of gates" || bad "--dry-run ends with the list of gates"
[[ "$out" == *"image-verify.yml scaffold/ansible/bootstrap.yml -e image_verify_mode=full"*" -i "* ]] \
  && ok_ "--dry-run verifies the image in the same call as bootstrap" || bad "--dry-run verifies the image in the same call as bootstrap"
# Stage timings: every stage prints a start and an end line and appends a
# row (number, name, start, end, seconds, outcome) to reports/ in the repo.
tsv="$(find "$repo/reports" -name "provision-timings-clinic-*.tsv" 2>/dev/null | head -1)"
[[ -n "$tsv" ]] && ok_ "provision writes reports/provision-timings-<host>-<run id>.tsv" || bad "provision writes reports/provision-timings-<host>-<run id>.tsv"
[[ -n "$tsv" ]] && awk -F'\t' 'NF == 6 && $5 ~ /^[0-9]+$/ && $3 ~ /^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]+Z$/ && $4 ~ /Z$/ { n++ } END { exit !(n >= 12) }' "$tsv" \
  && ok_ "timings file has one six-column row per stage" || bad "timings file has one six-column row per stage"
[[ -n "$tsv" ]] && awk -F'\t' '$1 == "3/11" && $6 == "done" { f = 1 } END { exit !f }' "$tsv" \
  && ok_ "a stage that ran is recorded as done" || bad "a stage that ran is recorded as done"
[[ "$out" == *"[timing] 3/11 start "* && "$out" == *"[timing] 3/11 end "* ]] \
  && ok_ "each stage prints a start and an end timestamp line" || bad "each stage prints a start and an end timestamp line"
# A stage whose work is already done is a skipped row of 0 seconds: waive the
# heartbeat and stage 3 (no --aws-* flags) has nothing left to do.
rm -rf "$repo/reports"
printf 'notify_deadman_accept_none=true\n' >> "$repo/ansible/hosts"
(cd "$repo" && bash "$here/scripts/server/provision.sh" --dry-run clinic >/dev/null 2>&1) || true
tsv="$(find "$repo/reports" -name "provision-timings-clinic-*.tsv" 2>/dev/null | head -1)"
[[ -n "$tsv" ]] && awk -F'\t' '$1 == "3/11" && $5 == "0" && $6 == "skipped" { f = 1 } END { exit !f }' "$tsv" \
  && ok_ "a skipped stage is recorded with 0 seconds and outcome skipped" || bad "a skipped stage is recorded with 0 seconds and outcome skipped"
sed -i.bak '$d' "$repo/ansible/hosts" && rm -f "$repo/ansible/hosts.bak"
rm -rf "$repo/reports"
# Timings are best-effort: an unwritable TIMINGS_DIR (a file where the folder
# should be) leaves provision's exit status as it was, rc 1 at the gates.
: > "$work/notadir"
rc=0
(cd "$repo" && TIMINGS_DIR="$work/notadir/x" bash "$here/scripts/server/provision.sh" --dry-run clinic >/dev/null 2>&1) || rc=$?
[[ $rc -eq 1 ]] && ok_ "an unwritable timings folder leaves the dry-run status at 1" || bad "an unwritable timings folder leaves the dry-run status at 1 (got $rc)"
# rc 2 (a checkpoint) must survive too: drive the exit trap directly.
rc=0
(cd "$repo" && TIMINGS_DIR="$work/notadir/x" HOST_ALIAS=clinic bash -c '
  set -euo pipefail; source "$1/scripts/server/lib/orchestrate.sh"
  timings_init; trap '"'"'timings_end "$?"'"'"' EXIT
  stage "4/11 x"; exit 2' _ "$here" >/dev/null 2>&1) || rc=$?
[[ $rc -eq 2 ]] && ok_ "an unwritable timings folder leaves a checkpoint status at 2" || bad "an unwritable timings folder leaves a checkpoint status at 2 (got $rc)"
rc=0
(cd "$repo" && TIMINGS_DIR="$work/notadir/x" HOST_ALIAS=clinic bash -c '
  set -euo pipefail; source "$1/scripts/server/lib/orchestrate.sh"
  timings_init; stage "6/11 x"; stage "7/11 y"; ans nothing.yml' _ "$here" >/dev/null 2>&1) || rc=$?
[[ $rc -eq 0 ]] && ok_ "an unwritable timings folder does not stop a stage change or a play" || bad "an unwritable timings folder does not stop a stage change or a play (got $rc)"
# Root is the server's user alone, set in a second inventory: an extra var
# also reached the tasks delegated to localhost (the trial of 2026-12-14).
[[ "$out" != *"ansible_user=root"* ]] \
  && ok_ "--dry-run passes no -e ansible_user=root" || bad "--dry-run passes no -e ansible_user=root"
rc=0
got="$(cd "$repo" && mkdir -p "$work/asroot" && cat > "$work/asroot/ansible-playbook" <<'STUB'
#!/usr/bin/env bash
while (($#)); do
  if [[ "$1" == -i && -d "$2" ]]; then cat "$2"/hosts.json "$2"/host_vars/*.yml; ls "$2/host_vars"; fi
  shift
done
STUB
chmod +x "$work/asroot/ansible-playbook"
PATH="$work/asroot:$PATH" HOST_ALIAS=clinic DRY_RUN=0 bash -c 'set -euo pipefail; source "$1/scripts/server/lib/orchestrate.sh"; ans_as_root play.yml -e x=1' _ "$here" 2>&1)" || rc=$?
[[ $rc -eq 0 && "$got" == *'"clinic": {}'* && "$got" == *"ansible_user: root"* && "$got" == *"clinic.yml"* ]] \
  && ok_ "ans_as_root sets root for the server alone, in its host_vars" || bad "ans_as_root sets root for the server alone (rc $rc): $got"
[[ "$out" == *"site-first-run.yml -e trim_apply=true"* ]] \
  && ok_ "--dry-run applies the trim on the new server" || bad "--dry-run applies the trim on the new server"

# --- a real run stops at the gates and lists them all
rc=0
out="$(cd "$repo" && bash "$here/scripts/server/provision.sh" clinic 2>&1)" || rc=$?
[[ $rc -eq 1 && "$out" == *"8 gate(s) failed"* && "$out" != *"1/11 Bootstrap"* ]] \
  && ok_ "a real run stops before bootstrap and counts every failed gate" || bad "a real run stops before bootstrap and counts every failed gate (rc $rc)"

# --- the ssh alias check: ssh -G answers for any name
rc=0
out="$(cd "$repo" && bash "$here/scripts/server/provision.sh" --dry-run nosuchalias 2>&1)" || rc=$?
[[ "$out" == *"has no entry for 'nosuchalias'"* ]] && ok_ "a missing ~/.ssh/config entry is reported" || bad "a missing ~/.ssh/config entry is reported"
[[ "$out" != *"has no entry for 'clinic'"* ]] || bad "a configured alias is not reported missing"

# --- setup.sh: the same checks as a checklist, and the signing helper
rc=0
out="$(cd "$repo" && bash "$here/scripts/server/setup.sh" 2>&1 </dev/null)" || rc=$?
[[ $rc -eq 3 && "$out" == *"step(s) pending. Next:"* ]] && ok_ "setup.sh reports pending steps and names the next" || bad "setup.sh reports pending steps and names the next (rc $rc)"
[[ "$out" == *"To do (a person"* ]] && ok_ "setup.sh marks the human checkpoints" || bad "setup.sh marks the human checkpoints"
rc=0
out="$(cd "$repo" && bash "$here/scripts/server/setup.sh" signing 2>&1 </dev/null)" || rc=$?
[[ $rc -ne 0 && "$out" == *"a person at a terminal"* ]] && ok_ "setup.sh signing refuses to run without a person at the terminal" || bad "setup.sh signing refuses to run without a person at the terminal"
[[ "$(git -C "$repo" config --get commit.gpgsign)" == false ]] && ok_ "a refused signing run changes no git settings" || bad "a refused signing run changes no git settings"

# --- restore.sh: the SOPS recovery set is the only source
rc=0
out="$(cd "$repo" && bash "$here/scripts/server/restore.sh" --real --dry-run 192.0.2.20 2>&1)" || rc=$?
[[ $rc -ne 0 && "$out" == *"needs ansible/inventory.yml"* ]] && ok_ "restore.sh refuses a repo with no recovery set" || bad "restore.sh refuses a repo with no recovery set (rc $rc): $out"
rc=0
out="$(cd "$repo" && bash "$here/scripts/server/restore.sh" --dry-run old-bundle.tar.gz.enc 192.0.2.20 2>&1)" || rc=$?
[[ $rc -ne 0 && "$out" == *"recovery bundle"* && "$out" != *"passphrase"* ]] && ok_ "restore.sh refuses a bundle argument and says the bundle is retired" || bad "restore.sh refuses a bundle argument (rc $rc): $out"
rc=0
out="$(cd "$repo" && bash "$here/scripts/server/restore.sh" --list old-bundle.tar.gz.enc 2>&1)" || rc=$?
[[ $rc -ne 0 && "$out" == *"retired"* ]] && ok_ "restore.sh --list says the bundle is retired" || bad "restore.sh --list says the bundle is retired (rc $rc): $out"
cp "$here/ansible/inventory/inventory.example.yml" "$repo/ansible/inventory.yml"
: > "$work/age-key.txt"
for args in "--real --dry-run --from-sops 192.0.2.20" "--real --dry-run 192.0.2.20"; do
  rc=0
  # shellcheck disable=SC2086  # the arguments are split on purpose
  out="$(cd "$repo" && SOPS_AGE_KEY_FILE="$work/age-key.txt" bash "$here/scripts/server/restore.sh" $args 2>&1)" || rc=$?
  [[ "$out" == *"recovery set from SOPS"* && "$out" == *"would build ansible/hosts from ansible/inventory.yml"* && "$out" == *"2/11 Retarget"* ]] \
    && ok_ "restore.sh $args previews the SOPS recovery set" || bad "restore.sh $args previews the SOPS recovery set (rc $rc): $out"
done

# --- a fresh clone: no ansible/hosts, so the dry run previews from the
# tracked inventory, connects with its key, and runs to the last stage
mv "$repo/ansible/hosts" "$work/hosts.saved"
: > "$work/id_deploy"; echo "ssh-ed25519 AAAAtest deploy" > "$work/id_deploy.pub"; : > "$work/id_root"
sed "s|ansible_ssh_private_key_file: .*|ansible_ssh_private_key_file: $work/id_deploy|" \
  "$here/ansible/inventory/inventory.example.yml" > "$repo/ansible/inventory.yml"
rc=0
out="$(cd "$repo" && SSH_LOG="$work/ssh.log" SOPS_AGE_KEY_FILE="$work/age-key.txt" bash "$here/scripts/server/restore.sh" --real --dry-run 192.0.2.20 2>&1)" || rc=$?
[[ $rc -eq 0 && "$out" == *"previewing from ansible/inventory.yml"* && "$out" == *"11/11 Verify"* ]] \
  && ok_ "restore.sh --dry-run on a fresh clone previews every stage" || bad "restore.sh --dry-run on a fresh clone previews every stage (rc $rc): $out"
# restore.sh re-checks the heartbeat on a real rebuild (never on a drill box).
grep -q 'MODE" != drill \]\] && inv_true notify_heartbeat_cloudwatch' "$here/scripts/server/restore.sh" \
  && grep -q 'heartbeat-setup.py enable' "$here/scripts/server/restore.sh" \
  && ok_ "restore.sh re-checks the CloudWatch heartbeat on a rebuild, not on a drill box" \
  || bad "restore.sh re-checks the CloudWatch heartbeat on a rebuild, not on a drill box"
[[ ! -e "$repo/ansible/hosts" ]] && ok_ "the dry run leaves no ansible/hosts behind" || bad "the dry run leaves no ansible/hosts behind"
[[ "$out" == *"would run image-verify.yml (full) and bootstrap.yml --ask-pass"* ]] && ok_ "the dry run bootstraps with the root password by default" || bad "the dry run bootstraps with the root password by default"
[[ "$out" == *"--identity $work/id_deploy"* ]] && ok_ "the smoke test is given the inventory key" || bad "the smoke test is given the inventory key: $out"
# Before bootstrap the deploy account does not exist, so every sign-in would
# be a failure that fail2ban counts once bootstrap starts it (drill 2). A
# dry run before bootstrap signs in to nothing.
if [[ -f "$work/ssh.log" ]] && grep -qv '^-G ' "$work/ssh.log"; then bad "a dry run before bootstrap signs in to nothing: $(cat "$work/ssh.log")"; else ok_ "a dry run before bootstrap signs in to nothing"; fi
[[ "$out" == *"spends none of fail2ban's 5 failed sign-ins"* ]] && ok_ "the dry run says it spent no failed sign-ins" || bad "the dry run says it spent no failed sign-ins"
# Once a box answers, the ssh calls use the inventory's key.
(
  # shellcheck source=/dev/null
  source "$here/scripts/server/lib/orchestrate.sh"
  # shellcheck disable=SC2034  # HOST_ALIAS is read by the library
  INVENTORY_FILE="$work/rt-identity" HOST_ALIAS=clinic
  printf '[servers]\nclinic ansible_host=192.0.2.20 ansible_ssh_private_key_file=%s\n' "$work/id_deploy" > "$INVENTORY_FILE"
  export INVENTORY_FILE
  use_inventory_identity
  SSH_TARGET=deploy@192.0.2.20 SSH_LOG="$work/ssh-id.log" remote_test true || true
)
grep -q -- "-i $work/id_deploy -o IdentitiesOnly=yes" "$work/ssh-id.log" \
  && ok_ "restore.sh's ssh calls use the inventory key" || bad "restore.sh's ssh calls use the inventory key: $(cat "$work/ssh-id.log" 2>/dev/null)"

rc=0
out="$(cd "$repo" && SOPS_AGE_KEY_FILE="$work/age-key.txt" bash "$here/scripts/server/restore.sh" --real --dry-run --root-key "$work/id_root" 192.0.2.20 2>&1)" || rc=$?
[[ $rc -eq 0 && "$out" == *"would run image-verify.yml (full) and bootstrap.yml as root with $work/id_root"*"installing deploy_user_public_key from the inventory for deploy"* ]] \
  && ok_ "--root-key bootstraps with the root key and keeps the inventory's deploy key" || bad "--root-key bootstraps with the root key (rc $rc): $out"
sed -i.bak '/deploy_user_public_key:/d' "$repo/ansible/inventory.yml" && rm -f "$repo/ansible/inventory.yml.bak"
rc=0
out="$(cd "$repo" && SOPS_AGE_KEY_FILE="$work/age-key.txt" bash "$here/scripts/server/restore.sh" --real --dry-run --root-key "$work/id_root" 192.0.2.20 2>&1)" || rc=$?
[[ $rc -eq 0 && "$out" == *"installing $work/id_deploy.pub for deploy"* ]] \
  && ok_ "--root-key with no deploy_user_public_key installs the inventory key's public half" || bad "--root-key installs the inventory key's public half (rc $rc): $out"
rc=0
out="$(cd "$repo" && SOPS_AGE_KEY_FILE="$work/age-key.txt" bash "$here/scripts/server/restore.sh" --real --dry-run --root-key "$work/missing" 192.0.2.20 2>&1)" || rc=$?
[[ $rc -ne 0 && "$out" == *"--root-key: no file"* ]] && ok_ "--root-key refuses a missing file" || bad "--root-key refuses a missing file (rc $rc): $out"
# A SOPS server's /etc/restic comes from the first deploy, so restore.sh
# checks for it only after ./deploy (the drill stopped at stage 6 before).
awk '/run_box .sudo -n vps-deploy./ { d=NR } /test -f \/etc\/restic\/config.env/ { c=NR } END { exit !(d && c && c > d) }' "$here/scripts/server/restore.sh" \
  && ok_ "restore.sh checks /etc/restic only after the first deploy" || bad "restore.sh checks /etc/restic only after the first deploy"
mv "$work/hosts.saved" "$repo/ansible/hosts"
rm -f "$repo/ansible/inventory.yml"

# --- the library checks on their own
# shellcheck source=/dev/null
source "$here/scripts/server/lib/orchestrate.sh"
deadman_is_ip_literal "https://203.0.113.5:8443/api/v1/endpoints/x/external" && ok_ "an IPv4 dead-man URL is recognised" || bad "an IPv4 dead-man URL is recognised"
deadman_is_ip_literal "https://[2001:db8::1]/ping" && ok_ "an IPv6 dead-man URL is recognised" || bad "an IPv6 dead-man URL is recognised"
deadman_is_ip_literal "https://status.example.org/ping/abc" && bad "a hosted dead-man URL is not an IP" || ok_ "a hosted dead-man URL is not an IP"
# A failed play is a failure (1), never ansible-playbook's 2, which the
# orchestrators' exit trap reads as a checkpoint for a person.
printf '#!/usr/bin/env bash\nexit 2\n' > "$stubs/ansible-playbook"
rc=0; (HOST_ALIAS=clinic DRY_RUN=0 ans scaffold/ansible/site-quick.yml >/dev/null 2>&1) || rc=$?
[[ $rc -eq 1 ]] && ok_ "a failed play returns 1, not a checkpoint's 2" || bad "a failed play returned $rc"
printf '#!/usr/bin/env bash\nexit 0\n' > "$stubs/ansible-playbook"
# The deploy key's path follows deploy_release_key_source (one production server's is gh-deploy).
for case in "|/home/deploy/.ssh/github-deploy" \
            "/home/deploy/.ssh/gh-deploy|/home/deploy/.ssh/gh-deploy" \
            "'/home/{{deploy_user}}/.ssh/gh-deploy'|/home/deploy/.ssh/gh-deploy" \
            "/root/.ssh/key|" "/home/deploy/../root/k|" "/home/deploy/.ssh/a;b|"; do
  src="${case%%|*}" want="${case#*|}"
  printf '[servers]\nclinic ansible_host=192.0.2.10\n[servers:vars]\n%s\n' "${src:+deploy_release_key_source=$src}" > "$work/key-inv"
  got="$(INVENTORY_FILE="$work/key-inv" deploy_key_path 2>/dev/null || true)"
  [[ "$got" == "$want" ]] && ok_ "deploy_release_key_source '${src:-unset}' gives '${want:-a refusal}'" || bad "deploy_release_key_source '$src' gave '$got', not '$want'"
done

cd "$repo"
# shellcheck disable=SC2016  # {$DOMAIN} is Caddy's placeholder, written literally
printf '# header\nwww.{$DOMAIN}\tpublic\tx\n{$DOMAIN}\tpublic\tx\n' > .generated/caddy/route-access.tsv
[[ "$(site_hosts localhost | tr '\n' ' ')" == "localhost www.localhost " ]] && ok_ "site hosts come from the route bundle with the domain filled in" || bad "site hosts come from the route bundle with the domain filled in"
# shellcheck disable=SC2016
printf '{$DOMAIN}\tpublic\tx\n' > .generated/caddy/route-access.tsv
GATE_FAILS=()
check_dns localhost 192.0.2.1 "" >/dev/null 2>&1 || true
[[ "${GATE_FAILS[*]:-}" == *"instead of 192.0.2.1"* ]] && ok_ "DNS answering with another address is refused" || bad "DNS answering with another address is refused"

# --- provision.sh on a release-tree inventory: the release-tree order -------
# The re-key and the deploy key come before the first site play, the first
# deploy is sudo vps-deploy, and nothing clones /opt/deploy.
: > "$work/id_admin"
sed "s|ansible_ssh_private_key_file: .*|ansible_ssh_private_key_file: $work/id_admin|; s|myserver:|clinic:|" \
  "$here/ansible/inventory/inventory.example.yml" > "$work/rt.yml"
python3 -I "$here/scripts/server/inventory-to-ini.py" "$work/rt.yml" /dev/null "$repo/ansible/hosts" >/dev/null
out="$(cd "$repo" && bash "$here/scripts/server/provision.sh" --dry-run clinic 2>&1)" || true
[[ "$out" == *"deploy_repo_url in the inventory is still the example"* ]] && ok_ "the example deploy_repo_url is refused" || bad "the example deploy_repo_url is refused"
sed -i.bak 's|example-org/myserver|test-org/clinic|' "$repo/ansible/hosts" && rm -f "$repo/ansible/hosts.bak"
rc=0
out="$(cd "$repo" && SSH_LOG="$work/ssh-rt.log" bash "$here/scripts/server/provision.sh" --dry-run clinic 2>&1)" || rc=$?
[[ "$out" != *"deploy_release_tree=true"* && "$out" != *"deploy_repo_url in the inventory"* ]] && ok_ "a release-tree inventory passes the release-tree gate" || bad "a release-tree inventory passes the release-tree gate"
awk '/4\/11 Encrypt the secrets/ { a=NR } /5\/11 Read-only deploy key/ { b=NR } /6\/11 Site hardening/ { c=NR } /8\/11 First deploy/ { d=NR }
     END { exit !(a && b && c && d && a < b && b < c && c < d) }' <<< "$out" \
  && ok_ "provision.sh re-keys and makes the deploy key before the first site play" || bad "provision.sh stage order: $out"
grep -q "run_box 'sudo -n vps-deploy'" "$here/scripts/server/provision.sh" && ! grep -q 'git clone' "$here/scripts/server/provision.sh" \
  && ok_ "provision.sh deploys with sudo vps-deploy and clones nothing" || bad "provision.sh deploys with sudo vps-deploy and clones nothing"
[[ "$out" == *"would run: scripts/post-provision-smoke-test.sh admin@clinic"*"--identity $work/id_admin"* ]] \
  && ok_ "provision.sh connects as the inventory's account with its key" || bad "provision.sh connects as admin with the inventory key: $out"
if [[ ! -s "$work/ssh-rt.log" ]] || grep -v "^-G " "$work/ssh-rt.log" | grep -v "root@" | grep -qv -- "-i $work/id_admin"; then bad "every ssh call from provision.sh names the inventory key"; else ok_ "every ssh call from provision.sh names the inventory key"; fi

# --- the site-play lock a killed run left behind (orchestrate.sh) ----------
# Each case runs in a subshell with ssh_box, remote_test and run_box replaced:
# LOCK_STATUS is what vps-site-lock status prints, BOX_BUSY says whether an
# Ansible task is running on the box, and a stub pgrep says whether a process
# on this laptop carries the run's id.
cd "$repo"
mkdir -p "$work/pg"
# shellcheck disable=SC2016  # the stub's own variables, written literally
printf '#!/usr/bin/env bash\n[[ -n "${LOCAL_RUN:-}" && "$*" == *"$LOCAL_RUN"* ]]\n' > "$work/pg/pgrep"
chmod +x "$work/pg/pgrep"
lock_case() {  # lock_case <status> <box busy 0|1> <local run id or ''> -> prints released|kept
  # shellcheck disable=SC2030  # PATH is meant to change only in this subshell
  ( PATH="$work/pg:$PATH"; export DRY_RUN=0 LOCAL_RUN="$3"
    # shellcheck disable=SC2329  # called by site_lock_release_stale
    ssh_box() { printf '%s\n' "$LOCK_STATUS"; }
    # shellcheck disable=SC2329
    remote_test() { [[ "$1" == "sudo -n pgrep "* ]] || { echo UNSUDOED; return 1; }; [[ "$BOX_BUSY" == 1 ]]; }
    # The release command checks the holder again on the box: LOCK_NOW is
    # what the lock says at that moment (by default, what status said).
    # shellcheck disable=SC2329
    run_box() {
      [[ "$1" == *"vps-site-lock release --force"* ]] || return 1
      [[ "$1" =~ \(provision-([0-9a-f]{16})\) ]] || return 1
      [[ "${LOCK_NOW-$LOCK_STATUS}" == *"(provision-${BASH_REMATCH[1]})"* ]] && echo RELEASED
      [[ "${LOCK_NOW-$LOCK_STATUS}" == *"${BASH_REMATCH[1]}"* ]] && echo RELEASED
    }
    LOCK_STATUS="$1" BOX_BUSY="$2"
    out="$(site_lock_release_stale 2>&1)"
    [[ "$out" == *RELEASED* ]] && echo released || echo kept )
}
runs="$(git rev-parse --git-path backbar-provision-runs)"
rm -f "$runs"
DRY_RUN=0 site_lock_holder_new
mine="${SITE_LOCK_HOLDER#provision-}"
[[ "$SITE_LOCK_HOLDER" =~ ^provision-[0-9a-f]{16}$ ]] && grep -qxF "$mine" "$runs" \
  && ok_ "a run records its id in the clone's git directory" || bad "a run records its id in the clone's git directory"
held="held by Configure server (first-run mode) as admin (provision-$mine) since 2026-12-14 09:00 UTC"
[[ "$(lock_case "$held" 0 '')" == released ]] && ok_ "a lock this clone's dead run left is released" || bad "a lock this clone's dead run left is released"
[[ "$(LOCK_NOW="held by vps-host-apply since 2026-12-14 13:00 UTC" lock_case "$held" 0 '')" == kept ]] \
  && ok_ "a lock another play took after the status check is kept" || bad "a lock another play took after the status check is kept"
sudo_case() {
  # shellcheck disable=SC2030,SC2031  # PATH is meant to change only in this subshell
  ( PATH="$work/pg:$PATH"
    # shellcheck disable=SC2329  # called by site_lock_release_stale
    ssh_box() { printf '%s\n' "$held"; }
    # shellcheck disable=SC2329
    remote_test() { echo "$1"; return 1; }
    # shellcheck disable=SC2329
    run_box() { :; }
    site_lock_release_stale 2>&1 )
}
[[ "$(sudo_case)" == *"sudo -n pgrep"* ]] \
  && ok_ "the box check runs pgrep under sudo, past hidepid" || bad "the box check runs pgrep under sudo, past hidepid"
[[ "$(lock_case "$held" 0 "$mine")" == kept ]] && ok_ "a lock held by a run still going on this laptop is kept" || bad "a lock held by a run still going on this laptop is kept"
[[ "$(lock_case "$held" 1 '')" == kept ]] && ok_ "a lock is kept while an Ansible task runs on the box" || bad "a lock is kept while an Ansible task runs on the box"
[[ "$(lock_case "held by Configure server (quick mode) as admin (provision-0123456789abcdef) since 2026-12-14 09:00 UTC" 0 '')" == kept ]] \
  && ok_ "a lock held by another clone's run is kept" || bad "a lock held by another clone's run is kept"
[[ "$(lock_case "held by vps-host-apply since 2026-12-14 09:00 UTC" 0 '')" == kept ]] && ok_ "the on-box apply's lock is kept" || bad "the on-box apply's lock is kept"
[[ "$(lock_case "free" 0 '')" == kept ]] && ok_ "a free lock is left alone" || bad "a free lock is left alone"
grep -q 'vps_site_lock_holder' "$here/ansible/tasks/site-lock-acquire.yml" \
  && ok_ "the site play puts the run's id in the lock's owner text" || bad "the site play puts the run's id in the lock's owner text"
rm -f "$runs"; unset SITE_LOCK_HOLDER

# --- the alert stage is done when the box carries the token ----------------
# alerts_wired compares SHA-256 digests; BOX_TOKEN is what notify.env holds.
alert_case() {  # alert_case <inventory token> <box token> -> wired|not
  ( printf '[servers]\nclinic ansible_host=192.0.2.10 notify_ntfy_token=%s\n' "$1" > "$work/alert-inv"
    INVENTORY_FILE="$work/alert-inv" BOX_TOKEN="$2"
    # shellcheck disable=SC2329  # called by alerts_wired
    ssh_box() { printf '%s\n' "$BOX_TOKEN" | openssl dgst -sha256 -r | cut -c1-64; }
    alerts_wired && echo wired || echo not )
}
[[ "$(alert_case tk_abc123 tk_abc123)" == wired ]] && ok_ "the alert stage is done when notify.env carries the inventory's token" || bad "the alert stage is done when notify.env carries the inventory's token"
[[ "$(alert_case tk_abc123 '')" == not ]] && ok_ "a token only in the inventory does not finish the alert stage" || bad "a token only in the inventory does not finish the alert stage"
[[ "$(alert_case tk_abc123 tk_other9)" == not ]] && ok_ "a different token on the box does not finish the alert stage" || bad "a different token on the box does not finish the alert stage"
grep -q 'deploy_reachable && alerts_wired' "$here/scripts/server/provision.sh" \
  && ok_ "provision.sh skips the alert stage only when the box carries the token" || bad "provision.sh skips the alert stage only when the box carries the token"

# --- the preflight: trial 5's faults, found in seconds, all in one run -------
# The 14 December 2026 trial found a quoted inventory list after 14 minutes
# and the laptop's temporary folder after 43. Each case runs provision.sh
# --dry-run in a scratch repo with the real Ansible tools, expects the one
# sentence that says what to fix, the exit status 1 and an unchanged
# repository, and a finish in well under a minute.
if [[ -x "$real/ansible-inventory" && -x "$real/ansible-playbook" && -x "$real/ansible-galaxy" ]]; then
  cd "$repo"
  printf '[servers]\nclinic ansible_host=192.0.2.10 ansible_user=admin provision_data_class=public\n\n[servers:vars]\ndeploy_repo_url=git@github.com:test-org/clinic.git\n' > ansible/hosts
  good_list='deploy_allowed_signers=["a@example.org ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAItest"]'
  : > "$work/afile"
  pf_case() {  # pf_case <inventory line> -- runs the dry run; sets out, rc and secs
    printf '%s\n' "$1" >> ansible/hosts
    rc=0; local t0; t0="$(date +%s)"
    out="$(PATH="$real:$PATH" bash "$here/scripts/server/provision.sh" --dry-run clinic 2>&1)" || rc=$?
    secs=$(($(date +%s) - t0))
    sed -i.bak '$d' ansible/hosts && rm -f ansible/hosts.bak
  }
  before="$(git status --porcelain | grep -v 'reports/' | sort)"

  pf_case "deploy_allowed_signers='[\"a@example.org ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAItest\"]'"
  [[ $rc -eq 1 && "$out" == *"deploy_allowed_signers is a string in ansible/hosts"* && "$out" == *"no quotes around the brackets"* ]] \
    && ok_ "a quoted deploy_allowed_signers list is refused with one sentence (trial 5, 14 minutes in)" \
    || bad "a quoted deploy_allowed_signers list is refused (rc $rc): $out"
  ((secs < 60)) && ok_ "the quoted-list fault is found in $secs seconds" || bad "the quoted-list fault took $secs seconds"
  pf_case "$good_list"
  [[ "$out" != *"deploy_allowed_signers is a string"* && "$out" == *"has its variables as the plays need them"* ]] \
    && ok_ "an unquoted INI list passes the inventory check" || bad "an unquoted INI list passes the inventory check: $out"
  pf_case 'deploy_restricted_mode=maybe'
  [[ "$out" == *"deploy_restricted_mode is set to a value that is neither true nor false"* ]] \
    && ok_ "a true/false setting with another value is refused" || bad "a true/false setting with another value is refused"

  # The laptop's temporary folder: a file where the folder should be, so even root cannot make it.
  printf '%s\n' "$good_list" >> ansible/hosts
  rc=0; t0="$(date +%s)"
  out="$(TMPDIR="$work/afile" PATH="$real:$PATH" bash "$here/scripts/server/provision.sh" --dry-run clinic 2>&1)" || rc=$?
  secs=$(($(date +%s) - t0))
  [[ $rc -eq 1 && "$out" == *"cannot make a temporary folder in $work/afile, which tasks run on the laptop need"* ]] \
    && ok_ "an unwritable temporary folder is refused with one sentence (trial 5, 43 minutes in)" \
    || bad "an unwritable temporary folder is refused (rc $rc): $out"
  ((secs < 60)) && ok_ "the temporary-folder fault is found in $secs seconds" || bad "the temporary-folder fault took $secs seconds"
  rc=0
  out="$(HOME="$work/afile" SOPS_AGE_KEY_FILE="$work/age-key.txt" PATH="$real:$PATH" bash "$here/scripts/server/provision.sh" --dry-run clinic 2>&1)" || rc=$?
  [[ $rc -eq 1 && "$out" == *"cannot make a temporary folder in $work/afile/.ansible/tmp"* && "$out" == *"a task delegated to this laptop could not run"* ]] \
    && ok_ "an unwritable Ansible folder stops the delegated task, and the run says so" \
    || bad "an unwritable Ansible folder is refused (rc $rc): $out"
  sed -i.bak '$d' ansible/hosts && rm -f ansible/hosts.bak
  after="$(git status --porcelain | grep -v 'reports/' | sort)"
  [[ "$before" == "$after" ]] && ok_ "the preflight changes nothing in the repository" || bad "the preflight changed the repository"

  # Every fault in one run, listed together.
  printf '%s\n' "deploy_allowed_signers='[\"x y z\"]'" >> ansible/hosts
  out="$(TMPDIR="$work/afile" PATH="$real:$PATH" bash "$here/scripts/server/provision.sh" --dry-run clinic 2>&1)" || true
  sed -i.bak '$d' ansible/hosts && rm -f ansible/hosts.bak
  [[ "$out" == *"deploy_allowed_signers is a string"* && "$out" == *"cannot make a temporary folder"* && "$out" == *"gate(s) would stop a real run"* ]] \
    && ok_ "the inventory, temporary-folder and other faults are listed together" || bad "the faults are listed together"

  # The server: its port, then its facts once a login exists.
  printf '%s\n' "$good_list" >> ansible/hosts
  out="$(TCP_OPEN_RC=1 PATH="$real:$PATH" bash "$here/scripts/server/provision.sh" --dry-run clinic 2>&1)" || true
  [[ "$out" == *"cannot reach 192.0.2.10 on SSH port 22 within 6 seconds"* ]] \
    && ok_ "a server whose SSH port is closed is reported" || bad "a closed SSH port is reported"
  mkdir -p "$work/bin2"
  cat > "$work/bin2/ssh" <<'SSHEOF'
#!/usr/bin/env bash
if [[ "$1" == -G ]]; then echo "hostname 192.0.2.10"; exit 0; fi
case "$*" in
  *sudo*true*) exit 0 ;;
  *MemTotal*) printf '%s\n' "os=${FAKE_OS:-ubuntu 24.04}" "mem_kb=${FAKE_MEM:-2000000}" "disk_kb=${FAKE_DISK:-20000000}"
              [[ -z "${FAKE_NET_DOWN:-}" ]] || echo "net=no $FAKE_NET_DOWN"; exit 0 ;;
esac
exit 1
SSHEOF
  chmod +x "$work/bin2/ssh"
  srv() { PATH="$work/bin2:$real:$PATH" env "$@" bash "$here/scripts/server/provision.sh" --dry-run clinic 2>&1 || true; }
  out="$(srv "FAKE_OS=ubuntu 22.04")"; [[ "$out" == *"the server runs ubuntu 22.04, and Backbar needs Ubuntu 24.04"* ]] && ok_ "an Ubuntu 22.04 server is refused" || bad "an Ubuntu 22.04 server is refused: $out"
  out="$(srv FAKE_MEM=500000)"; [[ "$out" == *"the server has 488 MB of memory"* ]] && ok_ "a server with too little memory is refused" || bad "too little memory is refused"
  out="$(srv FAKE_DISK=3000000)"; [[ "$out" == *"the server has 2 GB of free disk"* ]] && ok_ "a server with too little disk is refused" || bad "too little disk is refused"
  out="$(srv FAKE_NET_DOWN=github.com)"; [[ "$out" == *"the server cannot reach github.com"* ]] && ok_ "a server that cannot reach GitHub is refused" || bad "an unreachable GitHub is refused"
  out="$(srv)"; [[ "$out" == *"the server is ubuntu 24.04 with 1953 MB of memory"* ]] && ok_ "a suitable server passes the read-only look" || bad "a suitable server passes: $out"

  # sops: one file the laptop's key cannot open, one it can.
  mkdir -p secrets/apps/x
  age-keygen -o "$work/age-own.txt" >/dev/null 2>&1
  pub="$(age-keygen -y "$work/age-own.txt")"
  printf 'A=1\n' > "$work/plain.env"
  sops --encrypt --age "$pub" --input-type dotenv --output-type dotenv "$work/plain.env" > secrets/apps/x/.env.sops 2>/dev/null
  out="$(SOPS_AGE_KEY_FILE="$work/age-own.txt" PATH="$real:$PATH" bash "$here/scripts/server/provision.sh" --dry-run clinic 2>&1)" || true
  [[ "$out" == *"sops decrypts all 1 files under secrets/"* ]] && ok_ "sops decrypts every file under secrets/ with the laptop's key" || bad "sops decrypt check passes: $out"
  age-keygen -o "$work/age-other.txt" >/dev/null 2>&1
  out="$(SOPS_AGE_KEY_FILE="$work/age-other.txt" PATH="$real:$PATH" bash "$here/scripts/server/provision.sh" --dry-run clinic 2>&1)" || true
  [[ "$out" == *"sops cannot decrypt 1 file(s) under secrets/"*"secrets/apps/x/.env.sops"* && "$out" != *"A=1"* ]] \
    && ok_ "a file the laptop's key cannot open is named, and no value is shown" || bad "an undecryptable file is named: $out"
  rm -rf secrets

  # Signing: a key that needs a passphrase must already be in the agent.
  ssh-keygen -q -t ed25519 -N 'x' -f "$work/sign-pass" >/dev/null
  ssh-keygen -q -t ed25519 -N '' -f "$work/sign-open" >/dev/null
  git config commit.gpgsign true; git config gpg.format ssh
  git config user.signingkey "$work/sign-pass.pub"
  out="$(SSH_AUTH_SOCK='' PATH="$real:$PATH" bash "$here/scripts/server/provision.sh" --dry-run clinic 2>&1)" || true
  [[ "$out" == *"cannot sign without a prompt"*"ssh-add $work/sign-pass"* ]] && ok_ "a passphrase key outside the agent is refused" || bad "a passphrase key outside the agent is refused: $out"
  git config user.signingkey "$work/sign-open.pub"
  out="$(SSH_AUTH_SOCK='' PATH="$real:$PATH" bash "$here/scripts/server/provision.sh" --dry-run clinic 2>&1)" || true
  [[ "$out" == *"the commit-signing key signs without a prompt"* ]] && ok_ "a key that signs without a prompt passes" || bad "a key that signs passes: $out"
  git config --unset commit.gpgsign; git config --unset gpg.format; git config --unset user.signingkey
  sed -i.bak '$d' ansible/hosts && rm -f ansible/hosts.bak
else
  echo "skip: the fault cases need ansible-inventory, ansible-playbook and ansible-galaxy on PATH"
fi

# --- collections: a pinned version that is not the installed one ----------------
cd "$repo"
mkdir -p "$repo/scaffold-pf/ansible"
printf 'collections:\n  - name: ansible.posix\n    version: "2.2.2"\n' > "$repo/scaffold-pf/ansible/requirements.yml"
printf '#!/usr/bin/env bash\nprintf %%s\\\\n '"'"'{"%s/cols": {"ansible.posix": {"version": "1.0.0"}}}'"'"'\n' "$work" > "$work/galaxy-stub"
chmod +x "$work/galaxy-stub"
sed 's|scaffold/ansible/requirements.yml|scaffold-pf/ansible/requirements.yml|; s|ansible-galaxy collection list|'"$work"'/galaxy-stub collection list|' \
  "$here/scripts/server/lib/preflight.sh" > "$work/pf-copy.sh"
out="$(bash -c 'source "$1"; pf_collections' _ "$work/pf-copy.sh" 2>&1)" || true
[[ "$out" == *"ansible.posix is at 1.0.0, and requirements.yml pins 2.2.2"* ]] \
  && ok_ "a collection at another version than requirements.yml pins is refused" || bad "a collection at another version is refused: $out"
rm -rf "$repo/scaffold-pf"

# --- keeping the laptop awake ----------------------------------------------------
keep() {  # keep <os> <dry run> -> the function's output; caffeinate's arguments go to $work/caff.log
  CAFF_LOG="$work/caff.log" PREFLIGHT_OS="$1" DRY_RUN="$2" bash -c 'source "$1"; source "$2"; keep_awake; sleep 1.5' _ \
    "$here/scripts/server/lib/orchestrate.sh" "$here/scripts/server/lib/preflight.sh" 2>&1 || true
}
rm -f "$work/caff.log"; out="$(keep Darwin 0)"
grep -Eq '^-dimsw [0-9]+$' "$work/caff.log" 2>/dev/null && ok_ "on macOS a real run holds the Mac awake with caffeinate -dimsw <pid>" || bad "caffeinate -dimsw <pid> is started on macOS: $out"
rm -f "$work/caff.log"; out="$(keep Darwin 1)"
[[ ! -e "$work/caff.log" ]] && ok_ "a dry run does not start caffeinate" || bad "a dry run does not start caffeinate"
out="$(keep Linux 0)"
[[ "$out" == *"Linux: provision cannot keep this machine awake by itself"*"systemd-inhibit"* && ! -e "$work/caff.log" ]] \
  && ok_ "on Linux the run says plainly that it cannot keep the machine awake" || bad "the Linux note: $out"

if ((failures)); then
  echo "$failures check(s) failed"
  exit 1
fi
echo "all provision preflight checks passed"
