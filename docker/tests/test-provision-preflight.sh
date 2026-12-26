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
printf '#!/usr/bin/env bash\nexit 1\n' > "$stubs/ssh-keyscan"
# gh does not run, so the preflight's GitHub check stays off the network.
printf '#!/usr/bin/env bash\nexit 127\n' > "$stubs/gh"
chmod +x "$stubs"/*
# A mktemp that behaves like uutils (the Rust coreutils on the CI runner): a
# template in something that is not a directory fails with its own message,
# which is not the GNU or BSD wording. The temporary-folder cases run with it first in PATH.
real_mktemp="$(command -v mktemp)"
mkdir -p "$work/uu"
cat > "$work/uu/mktemp" <<UUEOF
#!/usr/bin/env bash
t=""; for a in "\$@"; do case "\$a" in -*) ;; *) t="\$a" ;; esac; done
if [[ "\$t" == */* ]]; then base="\${t%/*}"; else base="\${TMPDIR:-/tmp}"; fi
[[ -d "\$base" ]] || { echo "mktemp: Not a directory (os error 20) at path \"\$t\"" >&2; exit 1; }
exec "$real_mktemp" "\$@"
UUEOF
chmod +x "$work/uu/mktemp"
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
[[ "$out" == *"there is no ansible/inventory.yml"* ]] \
  && ok_ "--dry-run says that the first site play needs the tracked inventory" || bad "--dry-run says that the first site play needs the tracked inventory"
[[ "$out" == *"site-first-run.yml -e trim_apply=true"* ]] \
  && ok_ "--dry-run applies the trim on the new server" || bad "--dry-run applies the trim on the new server"

# --- a real run stops at the gates and lists them all
rc=0
out="$(cd "$repo" && bash "$here/scripts/server/provision.sh" clinic 2>&1)" || rc=$?
[[ $rc -eq 1 && "$out" == *"ssh-keyscan got no SSH host key"*"9 gate(s) failed"* && "$out" != *"1/11 Bootstrap"* ]] \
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
# Run the cutover and final checks with a fake host and no cloud access.
cutover_case() {
  {
    cat <<'HOST'
  MODE=$1 data=$2 NEW_IP=192.0.2.20 DRY_RUN=0
  GATE_FAILS=()
  stage() { :; }
  info() { :; }
  print_command() { :; }
  skip() { :; }
  die() { exit 1; }
  ssh_box() { echo example.test; }
  site_hosts() { [[ $2 == deployed ]] && echo example.test; }
  smoke() {
    echo "$*"
    [[ $stale != fail-"${1#--}" ]]
  }
  check_cutover_dns() { if [[ $stale == yes ]]; then GATE_FAILS=(dns); fi; }
  rebuild() { if [[ $1 == status ]]; then echo restored; else echo "$1"; fi; }
  ans() {
    echo "$1"
    [[ $stale != fail-play || $1 != */site-quick.yml ]]
  }
  # With fail-curl, the certificate is not there yet at the first question.
  curl() { [[ $stale != fail-curl ]] || { stale=no; return 60; }; }
  OPEN_RETRY_SEC=0
  ok() { [[ $1 != "The sites are open"* ]] || echo open; }
  warn() { echo "warn $*"; }
  inv_true() { [[ $1 == notify_heartbeat_cloudwatch ]]; }
  aws() { echo '"AccessKeyId":"ASIA"'; }
  run() { echo "$*"; }
  stale=$3
HOST
    sed -n '/^smoke() {$/,/^}$/d; /^# --- 10\/11 DNS cutover/,/^stage "Done"/p' "$here/scripts/server/restore.sh"
  } | bash -eu -s -- "$@"
}
gate_rc=0
gate_out="$(cutover_case real restored yes)" || gate_rc=$?
[[ $gate_rc == 2 && "$gate_out" == --access-only ]] && ok_ "stale DNS stops before cutover" || bad "stale DNS did not stop cutover"
# The sites open after the check of access, and before the long site play. Only
# the play that lets Caddy obtain certificates comes first.
opening=$'--access-only\ncutover\nscaffold/ansible/rebuild-open.yml\nfinish\nopen\n'
rest=$'scaffold/ansible/site-quick.yml\nansible/backup.yml\nsettle\npython3 scripts/heartbeat-setup.py enable\n--require-backup --strict'
[[ $(cutover_case real restored no) == "$opening$rest" ]] \
  && ok_ "a rebuild opens the sites before the site play, then checks the heartbeat" || bad "rebuild order: $(cutover_case real restored no)"
[[ $(cutover_case real activating no) == "$opening$rest" ]] \
  && ok_ "a rebuild that stopped before the sites were open repeats the opening" || bad "rebuild order from activating"
[[ $(cutover_case real open no) == "$rest" ]] \
  && ok_ "a rebuild whose sites are open goes on with the site play" || bad "rebuild order from open: $(cutover_case real open no)"
[[ $(cutover_case real restored fail-curl) == "$opening$rest" ]] \
  && ok_ "a certificate that comes a little later is waited for" || bad "late certificate: $(cutover_case real restored fail-curl)"
for from in restored open; do
  gate_rc=0
  gate_out="$(cutover_case real "$from" fail-play)" || gate_rc=$?
  want=$'scaffold/ansible/site-quick.yml'; [[ $from == open ]] || want="$opening$want"
  [[ $gate_rc == 1 && "$gate_out" == "$want" ]] \
    && ok_ "a site play that fails after the opening is not recorded as complete ($from)" || bad "failed play from $from (rc $gate_rc): $gate_out"
done
for pair in 'drill restored' 'real live'; do
  [[ $(cutover_case "${pair% *}" "${pair#* }" no) == '--require-backup --strict' ]] \
    && ok_ "$pair only checks smoke" || bad "$pair repeated cutover or heartbeat"
done
gate_rc=0
gate_out="$(cutover_case real restored fail-access-only)" || gate_rc=$?
[[ $gate_rc == 1 && "$gate_out" == --access-only ]] \
  && ok_ "failed access check prevents activation" || bad "failed access check allowed cutover"
for pair in 'drill restored' 'real live'; do
  gate_rc=0
  gate_out="$(cutover_case "${pair% *}" "${pair#* }" fail-require-backup)" || gate_rc=$?
  [[ $gate_rc == 1 && "$gate_out" == '--require-backup --strict' ]] \
    && ok_ "$pair fails on a strict smoke error" || bad "$pair ignored a strict smoke error"
done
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
# Preparation installs the restic configuration. Check it before restoring data.
awk '
  /^[[:space:]]+rebuild deploy / { prepare = NR }
  /test -f \/etc\/restic\/config\.env/ { config = NR }
  /^[[:space:]]+rebuild restore / { restore = NR }
  END { exit !(prepare && prepare < config && config < restore) }
' "$here/scripts/server/restore.sh" \
  && ok_ "restore.sh checks the restic configuration between preparation and restore" \
  || bad "restore.sh checks the restic configuration between preparation and restore"
mv "$work/hosts.saved" "$repo/ansible/hosts"
rm -f "$repo/ansible/inventory.yml"

# --- the library checks on their own
# shellcheck source=/dev/null
source "$here/scripts/server/lib/orchestrate.sh"
deadman_is_ip_literal "https://203.0.113.5:8443/api/v1/endpoints/x/external" && ok_ "an IPv4 dead-man URL is recognised" || bad "an IPv4 dead-man URL is recognised"
deadman_is_ip_literal "https://[2001:db8::1]/ping" && ok_ "an IPv6 dead-man URL is recognised" || bad "an IPv6 dead-man URL is recognised"
deadman_is_ip_literal "https://status.example.org/ping/abc" && bad "a hosted dead-man URL is not an IP" || ok_ "a hosted dead-man URL is not an IP"
# The dry-run path that provisioning and restore use.
mkdir "$work/collections"
cat > "$work/collections/ansible-galaxy" <<'STUB'
#!/usr/bin/env bash
[[ "$3" == "$MISSING" ]] || printf '%s 0.0.0\n' "$3"
STUB
chmod +x "$work/collections/ansible-galaxy"
galaxy_plan() (cd "$repo" && PATH="$work/collections:$PATH" DRY_RUN=1 MISSING="$1" ensure_galaxy)
out="$(galaxy_plan '')"
[[ "$out" == *"already installed"* && "$out" != *"collection install"* ]] \
  && ok_ "installed site collections are left alone" || bad "unexpected install: $out"
out="$(galaxy_plan ansible.posix)"
[[ "$out" == *"scaffold/scripts/install-collections.py"* ]] \
  && ok_ "a missing site collection triggers install" || bad "missing install: $out"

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
  out="$(TMPDIR="$work/afile" PATH="$work/uu:$real:$PATH" bash "$here/scripts/server/provision.sh" --dry-run clinic 2>&1)" || rc=$?
  secs=$(($(date +%s) - t0))
  [[ $rc -eq 1 && "$out" == *"cannot make a temporary folder in $work/afile, which tasks run on this computer need"* && "$out" == *"gate(s) would stop a real run"* && "$out" != *"os error"* ]] \
    && ok_ "an unwritable temporary folder is refused with one sentence (trial 5, 43 minutes in)" \
    || bad "an unwritable temporary folder is refused (rc $rc): $out"
  ((secs < 60)) && ok_ "the temporary-folder fault is found in $secs seconds" || bad "the temporary-folder fault took $secs seconds"
  rc=0
  out="$(HOME="$work/afile" SOPS_AGE_KEY_FILE="$work/age-key.txt" PATH="$work/uu:$real:$PATH" bash "$here/scripts/server/provision.sh" --dry-run clinic 2>&1)" || rc=$?
  [[ $rc -eq 1 && "$out" == *"cannot make a temporary folder in $work/afile/.ansible/tmp"* && "$out" == *"a task delegated to this computer could not run"* ]] \
    && ok_ "an unwritable Ansible folder stops the delegated task, and the run says so" \
    || bad "an unwritable Ansible folder is refused (rc $rc): $out"
  sed -i.bak '$d' ansible/hosts && rm -f ansible/hosts.bak
  after="$(git status --porcelain | grep -v 'reports/' | sort)"
  [[ "$before" == "$after" ]] && ok_ "the preflight changes nothing in the repository" || bad "the preflight changed the repository"

  # Every fault in one run, listed together.
  printf '%s\n' "deploy_allowed_signers='[\"x y z\"]'" >> ansible/hosts
  out="$(TMPDIR="$work/afile" PATH="$work/uu:$real:$PATH" bash "$here/scripts/server/provision.sh" --dry-run clinic 2>&1)" || true
  sed -i.bak '$d' ansible/hosts && rm -f ansible/hosts.bak
  [[ "$out" == *"deploy_allowed_signers is a string"* && "$out" == *"cannot make a temporary folder"* && "$out" == *"gate(s) would stop a real run"* ]] \
    && ok_ "the inventory, temporary-folder and other faults are listed together" || bad "the faults are listed together"

  # The server: its port, then its facts once a login exists.
  printf '%s\n' "$good_list" >> ansible/hosts
  out="$(TCP_OPEN_RC=1 PATH="$real:$PATH" bash "$here/scripts/server/provision.sh" --dry-run clinic 2>&1)" || true
  [[ "$out" == *"cannot reach 192.0.2.10 on SSH port 22, in two tries"* ]] \
    && ok_ "a server whose SSH port is closed is reported" || bad "a closed SSH port is reported"
  mkdir -p "$work/bin2"
  cat > "$work/bin2/ssh" <<'SSHEOF'
#!/usr/bin/env bash
if [[ "$1" == -G ]]; then echo "hostname 192.0.2.10"; exit 0; fi
case "$*" in
  *sudo*true*) exit 0 ;;
  *MemTotal*) printf '%s\n' "os=${FAKE_OS:-ubuntu 24.04}" "mem_kb=${FAKE_MEM:-2000000}" "disk_kb=${FAKE_DISK:-20000000}"
              [[ -z "${FAKE_NET_DOWN:-}" ]] || echo "net=$FAKE_NET_DOWN"; exit 0 ;;
esac
exit 1
SSHEOF
  chmod +x "$work/bin2/ssh"
  srv() { PATH="$work/bin2:$real:$PATH" env "$@" bash "$here/scripts/server/provision.sh" --dry-run clinic 2>&1 || true; }
  out="$(srv "FAKE_OS=ubuntu 22.04")"; [[ "$out" == *"the server runs ubuntu 22.04, and Backbar needs Ubuntu 24.04"* ]] && ok_ "an Ubuntu 22.04 server is refused" || bad "an Ubuntu 22.04 server is refused: $out"
  out="$(srv FAKE_MEM=500000)"; [[ "$out" == *"the server has 488 MB of memory"* ]] && ok_ "a server with too little memory is refused" || bad "too little memory is refused"
  out="$(srv FAKE_DISK=3000000)"; [[ "$out" == *"the server has 2 GB of free disk"* ]] && ok_ "a server with too little disk is refused" || bad "too little disk is refused"
  out="$(srv "FAKE_NET_DOWN=dns mirror.example:80 3")"; [[ "$out" == *"the server's DNS gave no address for mirror.example in 3 tries. Check"* ]] && ok_ "a name without an address is refused as a DNS fault" || bad "a name without an address: $out"
  out="$(srv "FAKE_NET_DOWN=no github.com:443 4 3 6")"; [[ "$out" == *"github.com:443 accepted no connection on any of its 4 address(es), in 3 rounds of up to 6 seconds. Check"* ]] && ok_ "a server that cannot reach GitHub is refused" || bad "an unreachable GitHub is refused"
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

# --- the server's network: one address that answers is enough -------------------
# getent and timeout are stand-ins: an address in 2001:db8:: is silent, one in
# 192.0.2.0/24 answers, and one in 198.51.100.0/24 answers from the second round.
net="$work/net"; mkdir -p "$net/bin" "$net/apt/sources.list.d"
printf 'Types: deb\nURIs: http://some.example/ubuntu/ http://port.example:8080/u\n\nTypes: deb\nEnabled: no\nURIs: http://off.example/u\n' > "$net/apt/sources.list.d/ubuntu.sources"
printf 'deb [arch=amd64] https://late.example/x noble main\n# deb http://comment.example/x noble main\n' > "$net/apt/sources.list"
cat > "$net/bin/getent" <<'STUB'
#!/usr/bin/env bash
a=()
case "$2" in
  some.example) a=(2001:db8::1 2001:db8::2 2001:db8::3 192.0.2.1) ;;
  late.example) a=(198.51.100.1) ;;
  silent.example) a=(2001:db8::4 2001:db8::5) ;;
  none.example) exit 2 ;;
  *) a=(192.0.2.2) ;;
esac
for x in "${a[@]}"; do printf '%s STREAM %s\n%s DGRAM\n' "$x" "$2" "$x"; done
STUB
cat > "$net/bin/timeout" <<STUB
#!/usr/bin/env bash
case "\$*" in
  *2001:db8*) sleep "\$1"; exit 124 ;;
  *198.51.100*) [[ -e "$net/late" ]] || { touch "$net/late"; exit 1; } ;;
esac
STUB
chmod +x "$net/bin/getent" "$net/bin/timeout"
probe_net() {  # probe_net REGISTRY...
  bash -c 'source "$1"; shift; all="$*"; registry_hosts() { tr " " "\n" <<< "$all"; }; PF_NET_SECS=1; _pf_probe_cmd' _ "$here/scripts/server/lib/preflight.sh" "$@" > "$net/probe"
  rm -f "$net/late"
  PF_APT_DIR="$net/apt" PATH="$net/bin:$PATH" bash "$net/probe" 2>/dev/null | grep '^net=' | LC_ALL=C sort
}
[[ "$(probe_net ghcr.io)" == $'net=ok ghcr.io:443\nnet=ok github.com:443\nnet=ok late.example:443\nnet=ok port.example:8080\nnet=ok some.example:80' ]] \
  && ok_ "the mirrors of the server's apt sources are tried, and silent IPv6 addresses beside one that answers are no fault" || bad "the network probe: $(probe_net ghcr.io)"
out="$(probe_net silent.example none.example)"
[[ "$out" == *"net=dns none.example:443 3"* && "$out" == *"net=no silent.example:443 2 3 1"* && "$out" == *"net=ok some.example:80"* ]] \
  && ok_ "a name with no address, or with none that answers, is reported with what was tried" || bad "an unreachable registry: $out"
# A finished server has Docker's apt source as well, in the form that the docker role writes.
echo 'deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu noble stable' > "$net/apt/sources.list.d/docker.list"
[[ "$(probe_net ghcr.io)" == $'net=ok download.docker.com:443\nnet=ok ghcr.io:443\nnet=ok github.com:443\nnet=ok late.example:443\nnet=ok port.example:8080\nnet=ok some.example:80' ]] \
  && ok_ "a run on a finished server tries Docker's mirror too, and passes" || bad "a finished server: $(probe_net ghcr.io)"
# A source line is text that somebody wrote. None of it runs, and a login in it is not shown.
mkdir -p "$net/apt/mirrors"
echo 'https://listed.example/ubuntu/ priority:1' > "$net/apt/mirrors/ubuntu.list"
{ echo "deb http://cmd.example:80\$(id>$net/ran)/u noble main"; echo "deb http://\$(id>$net/ran).example/u noble main"
  echo 'deb https://user:s3cret@login.example/u noble main'; echo 'deb http://user:s3cret@login.example:8080/u noble main'
  echo 'deb http://[2001:470::1]/u noble main'; echo 'deb https://[2001:470::1]:8443/u noble main'
  echo "deb mirror+file:$net/apt/mirrors/ubuntu.list noble main"; echo 'deb cdrom:[Ubuntu 24.04 _Noble_]/ noble main'; } > "$net/apt/sources.list"
rm -f "$net/apt/sources.list.d/ubuntu.sources" "$net/apt/sources.list.d/docker.list"
out="$(probe_net ghcr.io registry.example:5000)"
[[ "$(grep -c '^net=skipped$' <<< "$out")" == 2 && "$(grep -v '^net=skipped$' <<< "$out")" == $'net=ok [2001:470::1]:80\nnet=ok [2001:470::1]:8443\nnet=ok ghcr.io:443\nnet=ok github.com:443\nnet=ok listed.example:443\nnet=ok login.example:443\nnet=ok login.example:8080\nnet=ok registry.example:5000' && ! -e "$net/ran" ]] \
  && ok_ "a source line cannot run a command, its login is not shown, and mirror lists, CD-ROM lines and IPv6 addresses are read rightly" || bad "unusual source lines: $out"
server_says() {  # server_says NET-LINES: what the check of the server says about them
  bash -c 'source "$1"; lines="$2"; _SSH_OPTS=(); BOX_IP=192.0.2.10; inv_value() { :; }; tcp_open() { :; }; _pf_probe_cmd() { :; }
    ssh() { printf "os=ubuntu 24.04\nmem_kb=2000000\ndisk_kb=40000000\n%s\n" "$lines"; }; pf_server admin@box' _ "$here/scripts/server/lib/preflight.sh" "$1" 2>&1
}
out="$(server_says $'net=skipped\nnet=ok github.com:443')"
[[ "$out" == *"WARN 1 of the addresses"*"has not checked whether the server reaches them"*"reaches every address that was checked"* && "$out" != *"Ubuntu mirrors"* && "$(server_says 'net=ok github.com:443')" == *"reaches its Ubuntu mirrors, GitHub and the image registries"* ]] \
  && ok_ "an address that was left out gives a warning, and the server is not said to reach every mirror" || bad "a skipped address: $out"
rm -rf "$net/apt/sources.list" "$net/apt/mirrors"
[[ "$(probe_net ghcr.io)" == *"net=ok archive.ubuntu.com:80"* ]] && ok_ "without apt sources to read, the Ubuntu archive is tried" || bad "no apt sources"

if [[ -x "$real/ansible-inventory" && -x "$real/ansible-playbook" && -x "$real/ansible-galaxy" ]]; then
# --- a check that hangs, one that crashes, and Ctrl-C ------------------------------
# A job that outlives its limit is killed and reported with what it was waiting
# for; a job that prints no result is a failure; an exit leaves no child behind.
pf_harness() {  # pf_harness <shell code> -- the library's job runner, with its gate list printed
  bash -c 'source "$1"; source "$2"; PF_DIR="$(mktemp -d)"; GATE_FAILS=(); '"$1"'; _pf_wait; _pf_collect 2>/dev/null; rm -rf "$PF_DIR"; printf "%s\n" "${GATE_FAILS[@]}"' _ \
    "$here/scripts/server/lib/orchestrate.sh" "$here/scripts/server/lib/preflight.sh" "$1" 2>&1 || true
}
out="$(pf_harness 'pf_crash() { echo "Traceback (most recent call last)"; return 3; }; pf_quiet() { :; }; pf_good() { echo "OK fine"; }
  _pf_start crash 5 "x" pf_crash; _pf_start quiet 5 "y" pf_quiet; _pf_start good 5 "z" pf_good')"
[[ "$out" == *"the crash check ended without saying whether it passed"* && "$out" == *"the quiet check ended without saying whether it passed"* && "$out" != *"good check"* && "$out" != *"Traceback"* ]] \
  && ok_ "a check that exits without OK, WARN or FAIL is a failure, and its output is not shown" || bad "a silent crash is a failure: $out"
t0="$(date +%s)"
out="$(pf_harness 'pf_hang() { sleep 3018; }; _pf_start hang 1 "the signing key may be waiting for a touch or a passphrase" pf_hang')"
secs=$(($(date +%s) - t0))
[[ "$out" == *"the hang check did not finish in 1 seconds, so it is running once more"*"the hang check did not finish, first in 1 seconds and then in 4, so it has not shown whether anything is wrong."*"the signing key may be waiting for a touch or a passphrase"* ]] && ((secs < 15)) \
  && ok_ "a check that outlives its limit is stopped and named, in $secs seconds" || bad "a hung check is stopped and named ($secs s): $out"
# A slow computer: the first run reaches its limit with a fault half written, the second one finishes.
out="$(pf_harness 'pf_slow() { [[ -e "$PF_DIR/again" ]] || { touch "$PF_DIR/again"; echo "FAIL half"; sleep 3018; }; echo "OK $1"; }; _pf_start slow 1 "x" pf_slow "two words"')"
[[ "$out" == *"the slow check did not finish in 1 seconds, so it is running once more"* && "$out" != *"half"* && "$out" != *"has not shown"* && "$out" != *"ended without"* ]] \
  && ok_ "a check that finishes in its second, longer run reports only what that run found" || bad "a slow check: $out"
sleep 0.5; pgrep -f "sleep 3018" >/dev/null && bad "a timed-out check leaves its child running" || ok_ "a timed-out check leaves no child running"

# Through provision.sh: a signing command that sleeps, a limit of 3 seconds, then Ctrl-C (a termination) in the middle.
mkdir -p "$work/hang"
real_keygen="$(command -v ssh-keygen)"
printf '#!/usr/bin/env bash\ncase "$*" in *-Y*) exec sleep 3017 ;; esac\nexec "%s" "$@"\n' "$real_keygen" > "$work/hang/ssh-keygen"
chmod +x "$work/hang/ssh-keygen"
cd "$repo"
printf '[servers]\nclinic ansible_host=192.0.2.10 ansible_user=admin provision_data_class=public\n\n[servers:vars]\ndeploy_repo_url=git@github.com:test-org/clinic.git\n%s\n' "$good_list" > ansible/hosts
ssh-keygen -q -t ed25519 -N '' -f "$work/sign-open2" >/dev/null
git config commit.gpgsign true; git config gpg.format ssh; git config user.signingkey "$work/sign-open2.pub"
t0="$(date +%s)"
out="$(PF_JOB_TIMEOUT=3 PATH="$work/hang:$real:$PATH" bash "$here/scripts/server/provision.sh" --dry-run clinic 2>&1)" || true
secs=$(($(date +%s) - t0))
[[ "$out" == *"the signing key may be waiting for a touch or a passphrase"* ]] && ((secs < 60)) \
  && ok_ "a signing command that sleeps is reported as waiting for a touch or a passphrase ($secs seconds)" || bad "a hung signing command is reported ($secs s): $out"
sleep 0.5; pgrep -f "sleep 3017" >/dev/null && bad "the hung signing command was left running" || ok_ "the hung signing command was killed"
PATH="$work/hang:$real:$PATH" bash "$here/scripts/server/provision.sh" --dry-run clinic >/dev/null 2>&1 &
runpid=$!
for _i in $(seq 1 100); do pgrep -f "sleep 3017" >/dev/null && break; sleep 0.3; done
pgrep -f "sleep 3017" >/dev/null && ok_ "the preflight is waiting on the hung check" || bad "the hung check never started"
kill -TERM "$runpid" 2>/dev/null || true
wait "$runpid" 2>/dev/null || true
for _i in $(seq 1 20); do pgrep -f "sleep 3017" >/dev/null || break; sleep 0.3; done
pgrep -f "sleep 3017" >/dev/null && { bad "Ctrl-C or a termination leaves the checks running"; pkill -f "sleep 3017" || true; } || ok_ "Ctrl-C or a termination kills every check and its children"
git config --unset commit.gpgsign; git config --unset gpg.format; git config --unset user.signingkey

# An empty deploy_allowed_signers is a note, not a gate (orchestrate.sh accepts it).
printf '[servers]\nclinic ansible_host=192.0.2.10 ansible_user=admin provision_data_class=public\n\n[servers:vars]\ndeploy_repo_url=git@github.com:test-org/clinic.git\n' > ansible/hosts
out="$(PATH="$real:$PATH" bash "$here/scripts/server/provision.sh" --dry-run clinic 2>&1)" || true
line="$(grep 'deploy_allowed_signers is empty' <<< "$out" | head -1)"
[[ "$line" == *"only if GitHub signed it"* && "$line" != *"✗"* && "$out" != *"- deploy_allowed_signers is empty"* ]] \
  && ok_ "an empty deploy_allowed_signers is a note that says GitHub-signed pushes only, not a gate" || bad "an empty deploy_allowed_signers is a note: $out"

# The owner key's kind decides whether the sops and age floors apply.
mkdir -p "$work/oldsops"
printf '#!/usr/bin/env bash\ncase "$1" in --version) echo "sops 3.8.0" ;; *) exec "%s" "$@" ;; esac\n' "$(command -v sops)" > "$work/oldsops/sops"
chmod +x "$work/oldsops/sops"
tools_out() { PATH="$work/oldsops:$real:$PATH" SOPS_AGE_KEY_FILE="$work/age-own.txt" bash -c 'source "$1"; source "$2"; pf_tools' _ \
    "$here/scripts/server/lib/orchestrate.sh" "$here/scripts/server/lib/preflight.sh" 2>&1 || true; }
rm -f .sops.yaml
out="$(tools_out)"
[[ "$out" != *"sops 3.8.0 is older"* && "$out" == *"OK this computer's tools"* ]] \
  && ok_ "an old sops is accepted with a classical owner key" || bad "an old sops is accepted with a classical owner key: $out"
printf 'creation_rules:\n  - age: age1pq1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq\n' > .sops.yaml
out="$(tools_out)"
[[ "$out" == *"sops 3.8.0 is older than 3.12, which the hybrid post-quantum owner key needs"* ]] \
  && ok_ "an old sops is refused when .sops.yaml names a hybrid key" || bad "an old sops is refused with a hybrid key: $out"
rm -f .sops.yaml

# --- the plays' own assertions: trial 6's missing deploy_admin_public_key ----------
# Bootstrap refused an inventory with no deploy_admin_public_key nine minutes
# into image verification. The preflight now runs the plays' assert and fail
# tasks on the laptop, collected from the plays and roles themselves.
key_u='deploy_user_public_key="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIuser deploy"'
key_a='deploy_admin_public_key="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIadmin admin"'
hosts_with() {
  printf '[servers]\nclinic ansible_host=192.0.2.10 ansible_user=admin provision_data_class=public\n\n[servers:vars]\ndeploy_repo_url=git@github.com:test-org/clinic.git\n%s\n' "$good_list" > ansible/hosts
  local l; for l in "$@"; do printf '%s\n' "$l" >> ansible/hosts; done
}
hosts_with "$key_u"
t0="$(date +%s)"
out="$(PATH="$real:$PATH" bash "$here/scripts/server/provision.sh" --dry-run clinic 2>&1)" || true
secs=$(($(date +%s) - t0))
[[ "$out" == *"deploy_admin_public_key is not set. Set it in the inventory to a dedicated admin public key"* ]] && ((secs < 60)) \
  && ok_ "an inventory with no deploy_admin_public_key is refused in $secs seconds (trial 6)" || bad "a missing deploy_admin_public_key is refused ($secs s): $out"
hosts_with "$key_u" 'deploy_admin_public_key="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIuser deploy"'
out="$(PATH="$real:$PATH" bash "$here/scripts/server/provision.sh" --dry-run clinic 2>&1)" || true
[[ "$out" == *"deploy_admin_public_key is identical to deploy_user_public_key"* ]] \
  && ok_ "an admin key equal to the deploy key is refused" || bad "an admin key equal to the deploy key is refused: $out"
hosts_with "$key_u" "$key_a"
out="$(PATH="$real:$PATH" bash "$here/scripts/server/provision.sh" --dry-run clinic 2>&1)" || true
[[ "$out" != *"deploy_admin_public_key is not set"* && "$out" != *"identical to deploy_user_public_key"* && "$out" == *"the assertions in the plays pass for this inventory"* ]] \
  && ok_ "two different keys pass the plays' assertions" || bad "two different keys pass: $out"
[[ "$out" != *"$key_a"* && "$out" != *"AAAAC3NzaC1lZDI1NTE5AAAAIadmin"* ]] && ok_ "no key is printed" || bad "a key was printed"
[[ "$(python3 "$here/scripts/server/preflight-asserts.py" --list "$here/ansible/bootstrap.yml" "$here/ansible/site-first-run.yml")" == *"Refuse an empty admin key"* ]] \
  && ok_ "the assertions are collected from the plays and their roles, not from a list" || bad "the assertions are collected from the plays"

# A new assertion in a new role is picked up with no change to the preflight.
fx="$work/fx"; mkdir -p "$fx/ansible/roles/newrole/tasks" "$fx/ansible/roles/newrole/defaults"
printf '[defaults]\nroles_path = roles\n' > "$fx/ansible/ansible.cfg"
printf -- '---\n- hosts: all\n  roles:\n    - role: newrole\n' > "$fx/ansible/play.yml"
printf -- '---\n- name: Require the brand new setting\n  ansible.builtin.assert:\n    that:\n      - brand_new_setting is defined\n    fail_msg: brand_new_setting is not set; set it in the inventory.\n' > "$fx/ansible/roles/newrole/tasks/main.yml"
printf '[servers]\nbox ansible_host=192.0.2.9\n' > "$fx/hosts"
out="$(cd "$fx" && PATH="$real:$PATH" python3 "$here/scripts/server/preflight-asserts.py" --inventory hosts --host box --config ansible/ansible.cfg ansible/play.yml 2>&1)"
[[ "$out" == *"brand_new_setting is not set; set it in the inventory."* ]] \
  && ok_ "a new assert in a new role is checked without editing the preflight" || bad "a new assert is picked up: $out"
printf '[servers]\nbox ansible_host=192.0.2.9 brand_new_setting=1\n' > "$fx/hosts"
out="$(cd "$fx" && PATH="$real:$PATH" python3 "$here/scripts/server/preflight-asserts.py" --inventory hosts --host box --config ansible/ansible.cfg ansible/play.yml 2>&1)"
[[ "$out" == OK* ]] && ok_ "the same role passes once the setting is set" || bad "the same role passes once set: $out"

# A play that runs one file of a role (tasks_from) is not held to the role's main file.
printf '[servers]\nbox ansible_host=192.0.2.9\n' > "$fx/hosts"
printf -- '---\n- name: Require the part setting\n  ansible.builtin.assert:\n    that:\n      - part_setting is defined\n    fail_msg: part_setting is not set.\n' > "$fx/ansible/roles/newrole/tasks/part.yml"
printf -- '---\n- hosts: all\n  tasks:\n    - ansible.builtin.import_role:\n        name: newrole\n        tasks_from: part.yml\n' > "$fx/ansible/play.yml"
out="$(cd "$fx" && PATH="$real:$PATH" python3 "$here/scripts/server/preflight-asserts.py" --inventory hosts --host box --config ansible/ansible.cfg ansible/play.yml 2>&1)"
[[ "$out" == *"part_setting is not set."* && "$out" != *brand_new_setting* ]] && ok_ "only the file that the play runs is read" || bad "tasks_from: $out"

# The generated play sees what the real play sees: group_vars beside the plays, and each stage's extra variables.
mkfx() {  # mkfx <dir> -- a play with one role; the caller writes the role's tasks and defaults
  rm -rf "$1"; mkdir -p "$1/ansible/roles/r/tasks" "$1/ansible/roles/r/defaults" "$1/ansible/group_vars"
  printf '[defaults]\nroles_path = roles\n' > "$1/ansible/ansible.cfg"
  printf -- '---\n- hosts: all\n  gather_facts: false\n  roles:\n    - role: r\n' > "$1/ansible/play.yml"
  printf '[servers]\nbox ansible_host=192.0.2.9\n' > "$1/hosts"
}
pfa() {  # pfa <fixture dir> [extra args...] -- the preflight's check of the fixture play
  local d="$1"; shift
  (cd "$d" && PATH="$real:$PATH" python3 "$here/scripts/server/preflight-asserts.py" --inventory hosts --host box --config ansible/ansible.cfg "$@" 2>&1)
}
realplay() {  # realplay <fixture dir> -- the real play's own status
  (cd "$1/ansible" && PATH="$real:$PATH" ansible-playbook -i ../hosts -c local play.yml >/dev/null 2>&1 && echo pass || echo fail)
}
fx2="$work/fx2"
mkfx "$fx2"
printf 'my_setting: good\n' > "$fx2/ansible/roles/r/defaults/main.yml"
printf -- '---\n- name: Require the setting\n  ansible.builtin.assert:\n    that:\n      - my_setting == "good"\n    fail_msg: my_setting is not good; fix it in group_vars.\n' > "$fx2/ansible/roles/r/tasks/main.yml"
printf 'my_setting: bad\n' > "$fx2/ansible/group_vars/all.yml"
out="$(pfa "$fx2" ansible/play.yml)"
[[ "$(realplay "$fx2")" == fail && "$out" == *"FAIL"*"my_setting is not good"* ]] \
  && ok_ "a group_vars value that makes the real play fail makes the preflight fail too" || bad "group_vars failure is seen by the preflight: $out"
printf 'my_setting: good\n' > "$fx2/ansible/group_vars/all.yml"; printf 'my_setting: bad\n' > "$fx2/ansible/roles/r/defaults/main.yml"
out="$(pfa "$fx2" ansible/play.yml)"
[[ "$(realplay "$fx2")" == pass && "$out" == OK* ]] \
  && ok_ "a group_vars value that overrides a failing default gives no false failure" || bad "group_vars override of a default: $out"
# Each stage's extra variables.
printf 'fixture_mode: verify\n' > "$fx2/ansible/roles/r/defaults/main.yml"; : > "$fx2/ansible/group_vars/all.yml"
printf -- '---\n- name: Full mode needs a reviewed report\n  ansible.builtin.assert:\n    that:\n      - fixture_mode == "full"\n    fail_msg: fixture_mode is not full.\n' > "$fx2/ansible/roles/r/tasks/main.yml"
out="$(pfa "$fx2" ansible/play.yml)"
[[ "$out" == *"fixture_mode is not full"* ]] && ok_ "a play checked with no extras sees its default" || bad "no extras: $out"
out="$(pfa "$fx2" --run "fixture_mode=full:ansible/play.yml")"
[[ "$out" == OK* ]] && ok_ "a stage's extra variables are passed to its play" || bad "extras: $out"

# A task that would run a command is not evaluated: the marker file is never made.
fx3="$work/fx3"; mkfx "$fx3"; rm -f "$work/pf-marker" "$work/pf-marker2" "$work/pf-marker3"
printf 'x: 1\n' > "$fx3/ansible/roles/r/defaults/main.yml"
cat > "$fx3/ansible/roles/r/tasks/main.yml" <<TASKS
---
- name: A condition that runs a command
  ansible.builtin.assert:
    that:
      - lookup('ansible.builtin.pipe', 'touch $work/pf-marker; echo 1') == '1'
- name: A variable that runs a command
  ansible.builtin.assert:
    that:
      - probe == '1'
  vars:
    probe: "{{ lookup('pipe', 'touch $work/pf-marker2; echo 1') }}"
- name: A loop that runs a command
  ansible.builtin.assert:
    that:
      - item == '1'
  loop: "{{ query('pipe', 'touch $work/pf-marker3; echo 1') }}"
TASKS
out="$(pfa "$fx3" ansible/play.yml)"
[[ ! -e "$work/pf-marker" && ! -e "$work/pf-marker2" && ! -e "$work/pf-marker3" && "$out" == OK*"not checked in preflight"* ]] \
  && ok_ "a pipe lookup in a condition, a variable or a loop creates no marker file, and the task is reported as not checked" \
  || bad "a lookup ran or was not reported: $out"

# A disk below the deploy engine's own floor is a gate; a small one is a note.
printf '[servers]\nclinic ansible_host=192.0.2.10 ansible_user=admin provision_data_class=public\n\n[servers:vars]\ndeploy_repo_url=git@github.com:test-org/clinic.git\n%s\n' "$good_list" > ansible/hosts
out="$(srv FAKE_DISK=500000)"; [[ "$out" == *"the server has 488 MB of free disk, and a deploy needs at least 1024 MB free"* ]] && ok_ "a disk below the deploy engine's floor is refused" || bad "a disk below the floor is refused: $out"
out="$(srv FAKE_DISK=3000000)"; line="$(grep 'free disk' <<< "$out" | head -1)"
[[ "$line" == *"2 GB of free disk; less than 8 GB"* && "$line" != *"✗"* ]] && ok_ "a small disk is a note, not a gate" || bad "a small disk is a note: $out"

# Root's key: tried at most once, never on a server this clone bootstrapped, never once a gate has failed.
root_try() {  # root_try <recorded 0|1> <gate failed 0|1> -> the ssh calls made
  : > "$work/ssh-root.log"; rm -f "$(git rev-parse --git-path backbar-provision-bootstrapped)"
  [[ "$1" == 0 ]] || printf '192.0.2.10\n' > "$(git rev-parse --git-path backbar-provision-bootstrapped)"
  SSH_LOG="$work/ssh-root.log" DRY_RUN=0 BOX_IP=192.0.2.10 bash -c 'source "$1"; source "$2"; GATE_FAILS=(); [[ "$3" == 0 ]] || GATE_FAILS=(x); pf_try_root_key; pf_try_root_key' _ \
    "$here/scripts/server/lib/orchestrate.sh" "$here/scripts/server/lib/preflight.sh" "$2" >/dev/null 2>&1 || true
  grep -c 'root@' "$work/ssh-root.log" || true
}
[[ "$(root_try 0 0)" == 2 ]] && ok_ "root's key is tried on a server not yet bootstrapped" || bad "root's key is tried on a new server"
[[ "$(root_try 1 0)" == 0 ]] && ok_ "root's key is never tried once bootstrap is recorded" || bad "root's key is tried after bootstrap"
[[ "$(root_try 0 1)" == 0 ]] && ok_ "root's key is not tried once a gate has failed" || bad "root's key is tried after a gate failed"
rm -f "$(git rev-parse --git-path backbar-provision-bootstrapped)"
grep -q 'bootstrap_record' "$here/scripts/server/provision.sh" && ok_ "provision.sh records a bootstrap when stage 1 finishes" || bad "provision.sh records a bootstrap"

# The dry push does not run the repository's hooks.
pushrepo="$work/pushrepo"; git init -q "$pushrepo"; git init -q --bare "$work/origin.git"
(cd "$pushrepo" && git config user.email t@example.org && git config user.name t && git config commit.gpgsign false \
  && git commit -q --allow-empty -m one && git remote add origin "$work/origin.git" \
  && printf '#!/bin/sh\ntouch "%s/hook-ran"\n' "$work" > .git/hooks/pre-push && chmod +x .git/hooks/pre-push)
dry_push() {
  (cd "$pushrepo" && PATH="$stubs:$PATH" HOST_ALIAS=clinic DEPLOY_URL=git@github.com:test-org/clinic.git \
    bash -c 'source "$1"; source "$2"; pf_github' _ "$here/scripts/server/lib/orchestrate.sh" "$here/scripts/server/lib/preflight.sh" 2>&1)
}
out="$(dry_push)" || true
[[ "$out" == *"git can push to origin provision/rekey-clinic"* && ! -e "$work/hook-ran" ]] \
  && ok_ "without gh the dry push checks the review branch and runs no hooks" || bad "dry push without gh: $out"
# Use the local bare origin and check which ref the dry run actually tried.
cp "$stubs/gh" "$work/no-gh"
cat > "$stubs/gh" <<'EOF'
#!/usr/bin/env bash
case "$*" in
  --version|"api -i user") exit 0 ;;
  "api repos/test-org/clinic/branches/main "*) echo "$FAKE_PROTECTION" ;;
  *) exit 1 ;;
esac
EOF
for choice in true false unknown; do
  trace="$work/dry-$choice.log"
  out="$(GIT_TRACE="$trace" FAKE_PROTECTION="$choice" dry_push)" || true
  case "$choice" in
    true) dest=provision/rekey-clinic ;;
    false) dest=main ;;
    unknown)
      if [[ "$out" == *FAIL* ]] && ! grep -q 'git push --dry-run' "$trace"; then
        ok_ "unknown protection stops the dry push"
      else
        bad "unknown branch protection: $out"
      fi
      continue ;;
  esac
  [[ "$out" == *"git can push to origin $dest"* && ! -e "$work/hook-ran" ]] \
    && grep -q "git push --dry-run --no-verify origin HEAD:refs/heads/$dest" "$trace" \
    && ok_ "provision checks the $dest destination" || bad "dry push to $dest: $out"
done
cp "$work/no-gh" "$stubs/gh"

fi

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
[[ "$out" == *"Linux: provision cannot keep this machine awake by itself"*"systemd-inhibit"*"keep the lid open"*"Access denied"* && ! -e "$work/caff.log" ]] \
  && ok_ "on Linux the run says plainly that it cannot keep the machine awake" || bad "the Linux note: $out"

if ((failures)); then
  echo "$failures check(s) failed"
  exit 1
fi
echo "all provision preflight checks passed"
