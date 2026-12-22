#!/usr/bin/env bash
# shellcheck disable=SC2015  # ok() cannot fail, so A && ok || bad is if-then-else here
# Tests for vps-host-apply against a real systemd, with a stand-in for
# ansible-playbook. It builds a fake release tree (/opt/deploy ->
# /opt/deploy-releases/<id>), root's scaffold and repo mirrors, a stub
# vps-notify and a stub pinned Ansible, and installs vps-host-apply.service,
# so run it only on a throwaway machine as root:
#   sudo bash ansible/roles/host-apply/files/test_vps_host_apply.sh
# Skips (exit 0) where there is no systemd, root, git, curl or python3 with
# PyYAML.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../../../.." && pwd)"
if [[ "$(id -u)" -ne 0 ]]; then
  if command -v sudo >/dev/null && sudo -n true 2>/dev/null; then exec sudo bash "$0" "$@"; fi
  echo "test_vps_host_apply: skipped (needs root)"; exit 0
fi
for c in git python3 systemd-run curl; do
  command -v "$c" >/dev/null || { echo "test_vps_host_apply: skipped (no $c)"; exit 0; }
done
python3 -c 'import yaml' 2>/dev/null || { echo "test_vps_host_apply: skipped (no PyYAML)"; exit 0; }
[[ -d /run/systemd/system ]] || { echo "test_vps_host_apply: skipped (no systemd)"; exit 0; }
[[ ! -e /opt/deploy || -L /opt/deploy ]] || { echo "test_vps_host_apply: /opt/deploy is a real directory here; refusing"; exit 1; }

pass=0; fail=0
ok() { pass=$((pass + 1)); }
bad() { fail=$((fail + 1)); echo "FAIL: $*"; }

install -m 0755 "$HERE/vps-site-lock" /usr/local/sbin/vps-site-lock
install -m 0755 "$HERE/vps-host-apply" /usr/local/sbin/vps-host-apply
# A stand-in access guard: vps-host-apply only has to start the real run
# through "protect" and read its status (the guard's own logic has its tests in
# test_vps_access_guard.py and the drill stage). /etc/vps/stub-guard-revert
# makes it exit 64, as the guard does after it has put the old settings back,
# and /etc/vps/stub-guard-noarm makes it exit 65 (it could not arm itself).
GUARDLOG=/tmp/test-host-apply-guard.log
if [[ -f /usr/local/sbin/vps-access-guard ]]; then cp -p /usr/local/sbin/vps-access-guard /usr/local/sbin/vps-access-guard.real; fi
cat > /usr/local/sbin/vps-access-guard <<EOF
#!/bin/bash
echo "\$*" >> $GUARDLOG
[[ "\$1" == protect ]] || exit 0
shift; while [[ \$# -gt 0 && "\$1" != -- ]]; do shift; done; shift
[[ -e /etc/vps/stub-guard-noarm ]] && exit 65
"\$@"; rc=\$?
[[ -e /etc/vps/stub-guard-revert ]] && exit 64
exit \$rc
EOF
chmod 0755 /usr/local/sbin/vps-access-guard
install -m 0755 "$ROOT/ansible/roles/notify/files/vps-intervention" /usr/local/sbin/vps-intervention
LEDGER=/var/lib/vps-notify/interventions.jsonl
rm -f "$LEDGER"
NOTES=/tmp/test-host-apply-notify.log
PLAYLOG=/tmp/test-host-apply-play.log
: > "$NOTES"
cat > /usr/local/bin/vps-notify <<EOF
#!/bin/bash
printf '%s\n--\n' "\$*" >> $NOTES
EOF
chmod 0755 /usr/local/bin/vps-notify
mkdir -p /etc/vps-scaffold /etc/vps
cat > /etc/vps-scaffold/host-apply.env <<'EOF'
HOST_APPLY_ENABLED=true
HOST_APPLY_INVENTORY_HOST=myserver
HOST_APPLY_WINDOW=the test window
HOST_APPLY_CHECK_FIRST=true
HOST_APPLY_MEMORY_HIGH=256M
HOST_APPLY_MEMORY_MAX=512M
HOST_APPLY_MEMORY_SWAP_MAX=64M
HOST_APPLY_RUNTIME_MAX_SEC=600
HOST_APPLY_ADMIN_USER=admin
EOF
cat > /etc/systemd/system/vps-host-apply.service <<'EOF'
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/vps-host-apply
Environment=VPS_HOST_APPLY_SERVICE=1
RuntimeDirectory=vps-host-apply
RuntimeDirectoryMode=0700
TimeoutStartSec=1800
EOF
systemctl daemon-reload

# The stand-in Ansible: logs its arguments, checks the secret variables file,
# and on a real run records the commits of the release it was given, as the
# play's post_tasks do. /etc/vps/stub-fail makes the real run fail with a
# secret in its message; /etc/vps/stub-break stops the stand-in web server.
VENV=/usr/local/lib/vps-ansible/abcdef012345
mkdir -p "$VENV/bin"
cat > "$VENV/bin/ansible-playbook" <<'EOF'
#!/bin/bash
echo "ARGS $*" >> /tmp/test-host-apply-play.log
vars=""; play=""; check=0; inv=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    -e) [[ "$2" == @* ]] && vars="${2#@}"; shift 2 ;;
    --check) check=1; shift ;;
    -i) inv="$2"; shift 2 ;;
    -l|-c) shift 2 ;;
    *) play="$1"; shift ;;
  esac
done
# Import a module from the release in each transient unit, as Ansible does
# with a role's filter plugin. The parent's exported environment alone does
# not reach a service started by systemd-run.
rel="$(dirname "$(dirname "$(dirname "$play")")")"
python3 - "$rel/scaffold/ansible/roles/x/filter_plugins" <<'PY' || exit 3
import pathlib
import sys

plugins = pathlib.Path(sys.argv[1])
sys.path.insert(0, str(plugins))
import host_apply_probe

assert host_apply_probe.VALUE == "host-apply-test", "release module was not imported"
assert sys.dont_write_bytecode, "transient play allows Python bytecode writes"
assert not (plugins / "__pycache__").exists(), "play wrote bytecode into the release"
PY
echo "BYTECODE check=$check disabled" >> /tmp/test-host-apply-play.log
cmp -s "$inv" "$rel/ansible/inventory.yml" || { echo "the inventory is not the release's"; exit 3; }
[[ "$(stat -c %a "$inv")" == 600 ]] || { echo "the inventory copy's mode is not 600"; exit 3; }
[[ "$PWD" == / ]] || { echo "the play started in $PWD"; exit 3; }
[[ "$ANSIBLE_INVENTORY_ENABLED" == ansible.builtin.yaml ]] || { echo "the play may read an inventory that is not YAML"; exit 3; }
echo "BESIDE $(ls -A "$(dirname "$inv")" | paste -sd,)" >> /tmp/test-host-apply-play.log
[[ "$(stat -c %a "$vars")" == 600 ]] || { echo "vars file mode is not 600"; exit 3; }
grep -q '^notify_ntfy_token: !unsafe "s3cretvalue"$' "$vars" || { echo "secret variable missing"; exit 3; }
echo "TASK [ssh-hardening : Set the sshd options] ****"
echo "ok: [myserver] => {\"changed\": false}"
echo "TASK [demo task] ****"
echo "ok: [myserver] => {\"msg\": \"the token is s3cretvalue\"}"
if [[ -e /etc/vps/stub-fail && $check -eq 0 ]]; then
  if [[ -s /etc/vps/stub-fail ]]; then echo "TASK [$(cat /etc/vps/stub-fail)] ****"; fi
  echo "fatal: [myserver]: FAILED! => {\"changed\": false, \"msg\": \"token s3cretvalue refused\", \"other\": \"s3cretvalue\"}"
  exit 2
fi
echo "PLAY RECAP ****"
# The task times that follow a real recap, longer than a pipe holds.
for _ in $(seq 1 4000); do echo "x : A task with a long name ------------------------------- 0.76s"; done
echo "myserver : ok=1 changed=0 failed=0"
[[ $check -eq 1 ]] && exit 0
[[ -e /etc/vps/stub-break ]] && pkill -f 'http.server 80' || true
sed -n 's/^scaffold=//p' "$rel/.release" > /var/lib/vps-site-applied
sed -n 's/^commit=//p' "$rel/.release" > /var/lib/vps-site-applied-repo
EOF
chmod 0755 "$VENV/bin/ansible-playbook"
ln -sfn "$VENV" /usr/local/lib/vps-ansible/current

# A stand-in renderer that writes what vps-secrets-render --host-vars would.
if [[ -f /usr/local/sbin/vps-secrets-render ]]; then
  cp -p /usr/local/sbin/vps-secrets-render /usr/local/sbin/vps-secrets-render.real
fi
cat > /usr/local/sbin/vps-secrets-render <<'EOF'
#!/usr/bin/python3 -I
import os, sys
out = sys.argv[sys.argv.index("--host-vars") + 1]
fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
os.write(fd, b'notify_ntfy_token: !unsafe "s3cretvalue"\n')
if os.path.exists("/etc/vps/stub-unnamed"):
    os.write(fd, b'demo_setting: !unsafe "x"\n')
os.close(fd)
EOF
chmod 0755 /usr/local/sbin/vps-secrets-render

H=$'# U\n\n---\n\n'
scaf="$(mktemp -d)"; repo="$(mktemp -d)"
cleanup() {
  if [[ -f /usr/local/sbin/vps-access-guard.real ]]; then
    mv -f /usr/local/sbin/vps-access-guard.real /usr/local/sbin/vps-access-guard
  else
    rm -f /usr/local/sbin/vps-access-guard
  fi
  if [[ -f /usr/local/sbin/vps-secrets-render.real ]]; then
    mv -f /usr/local/sbin/vps-secrets-render.real /usr/local/sbin/vps-secrets-render
  fi
  rm -rf "$scaf" "$repo"
  pkill -f 'http.server 80' 2>/dev/null || true
  /usr/local/sbin/vps-site-lock release --force >/dev/null 2>&1 || true
}
trap cleanup EXIT

g() { git -C "$1" "${@:2}"; }
for d in "$scaf" "$repo"; do
  g "$d" init -q -b main; g "$d" config user.email t@example.invalid; g "$d" config user.name t
done
commit() { g "$1" add -A; g "$1" commit -qm "$2"; g "$1" rev-parse HEAD; }

# The scaffold: the real notes parser, inventory check and needs-person list.
mkdir -p "$scaf/scripts/server" "$scaf/ansible/roles/x/tasks" "$scaf/ansible/roles/ssh-hardening/tasks"
cp "$ROOT/scripts/upgrading-notes.py" "$scaf/scripts/"
mkdir -p "$scaf/scripts/host"; cp "$ROOT/scripts/host/gated-changes.py" "$scaf/scripts/host/"
cp "$ROOT/scripts/server/check-inventory.sh" "$ROOT/scripts/server/inventory-widening.py" "$scaf/scripts/server/"
cp "$ROOT/ansible/host-apply-needs-person.tsv" "$scaf/ansible/"
echo "# stub" > "$scaf/ansible/site-quick.yml"
echo "---" > "$scaf/ansible/roles/x/tasks/main.yml"
mkdir -p "$scaf/ansible/roles/x/filter_plugins"
echo 'VALUE = "host-apply-test"' > "$scaf/ansible/roles/x/filter_plugins/host_apply_probe.py"
echo "---" > "$scaf/ansible/roles/ssh-hardening/tasks/main.yml"
# The upgrade notes: note_old writes the single UPGRADING.md the scaffold had
# until December 2026; note writes one file per note in upgrading.d/.
note_old() { printf '%s' "$H" > "$scaf/UPGRADING.md"; for e in "$@"; do printf '%s\n\n' "$e" >> "$scaf/UPGRADING.md"; done; }
note() {
  printf '# U\n\nThe notes are in upgrading.d/.\n' > "$scaf/UPGRADING.md"
  rm -rf "$scaf/upgrading.d"; mkdir -p "$scaf/upgrading.d"
  for e in "$@"; do printf '%s\n' "$e" > "$scaf/upgrading.d/${e:3:10}-note.md"; done
}
N1=$'## 2026-01-01 — One\n\nAuto-apply: yes'
N2=$'## 2026-01-02 — Two\n\nAuto-apply: yes'
N3=$'## 2026-01-03 — Three\n\nAuto-apply: no — rotate the widget key'
N4=$'## 2026-01-04 — Four\n\nAuto-apply: yes'
# c1 and c2 are in the old layout; a server that applied c2 has done N3.
note_old "$N1"; c1="$(commit "$scaf" c1)"
echo "# c2" >> "$scaf/ansible/roles/x/tasks/main.yml"; note_old "$N3" "$N1"; c2="$(commit "$scaf" c2)"
echo "# c3" >> "$scaf/ansible/roles/x/tasks/main.yml"; note "$N3" "$N2" "$N1"; c3="$(commit "$scaf" c3)"
echo "# silent" >> "$scaf/ansible/roles/x/tasks/main.yml"; c4="$(commit "$scaf" c4)"
echo "# ssh" >> "$scaf/ansible/roles/ssh-hardening/tasks/main.yml"; note "$N4" "$N3" "$N2" "$N1"; c5="$(commit "$scaf" c5)"
rm -rf /var/lib/vps-deploy/scaffold.git /var/lib/vps-deploy/repo.git; mkdir -p /var/lib/vps-deploy
git clone -q --bare "$scaf" /var/lib/vps-deploy/scaffold.git

# The server repo: the example inventory, then a change to it.
mkdir -p "$repo/ansible" "$repo/secrets/host"
cp "$ROOT/ansible/inventory/inventory.example.yml" "$repo/ansible/inventory.yml"
printf 'notify_ntfy_token=ENC[x]\nlog_export_aws_access_key_id=ENC[x]\nlog_export_aws_secret_access_key=ENC[x]\nsops_mac=ENC[x]\n' > "$repo/secrets/host/vars.env.sops"
echo "# docs" > "$repo/README.md"; r1="$(commit "$repo" r1)"
echo "# docs 2" >> "$repo/README.md"; r2="$(commit "$repo" r2)"
sed -i 's/provision_data_class: personal/provision_data_class: health/' "$repo/ansible/inventory.yml"; r3="$(commit "$repo" r3)"
sed -i 's/AAAA...admin admin@laptop/AAAA...admin2 admin@laptop/' "$repo/ansible/inventory.yml"; r4="$(commit "$repo" r4)"
git clone -q --bare "$repo" /var/lib/vps-deploy/repo.git

# A release of scaffold $1 and repo commit $2.
release_for() {
  local sc="$1" rc="$2" id rel
  id="$(printf '%s %s' "$sc" "$rc" | sha1sum | cut -c1-40)"
  rel="/opt/deploy-releases/$id"
  rm -rf "$rel"; mkdir -p "$rel/scaffold"
  git -C "$repo" archive "$rc" | tar -x -C "$rel"
  git -C "$scaf" archive "$sc" | tar -x -C "$rel/scaffold"
  printf 'commit=%s\nscaffold=%s\n' "$rc" "$sc" > "$rel/.release"
  ln -sfn "$rel" /opt/deploy
}
applied() { echo "$1" > /var/lib/vps-site-applied; echo "$2" > /var/lib/vps-site-applied-repo; }
HA=/usr/local/sbin/vps-host-apply
run() { systemctl reset-failed vps-host-apply.service >/dev/null 2>&1 || true; "$HA" "$@" >/dev/null 2>&1 || true; }
plays() { grep -c '^ARGS' "$PLAYLOG" 2>/dev/null || true; }
reset() { : > "$NOTES"; : > "$PLAYLOG"; : > "$GUARDLOG"; rm -rf /var/lib/vps-host-apply /etc/vps/stub-fail /etc/vps/stub-break /etc/vps/stub-unnamed /etc/vps/stub-guard-revert /etc/vps/stub-guard-noarm /etc/vps/host-auto-apply.hold; }
# grep reads the whole journal (no -q): an early exit would end journalctl with
# SIGPIPE, which pipefail reports as a failure once the journal is long.
journal_has() { journalctl -u vps-host-apply.service --no-pager -o cat | grep -- "$1" >/dev/null; }

# 1. A classified-yes change: check run, real run, records both commits. The
#    applied scaffold is in the old layout and has done N3, so N3 is not
#    asked again.
reset; release_for "$c3" "$r2"; applied "$c2" "$r1"
[[ "$($HA --status)" == *"apply the host layer itself in the test window"* ]] && ok || bad "status before an automatic apply: $($HA --status)"
[[ "$($HA --plan)" == auto ]] && ok || bad "plan before an automatic apply: $($HA --plan)"
run
[[ "$(cat /var/lib/vps-site-applied)" == "$c3" && "$(cat /var/lib/vps-site-applied-repo)" == "$r2" ]] && ok || bad "the applied commits were not recorded"
[[ "$(plays)" -eq 2 ]] && grep -q -- '--check' "$PLAYLOG" && ok || bad "expected a check run and a real run"
grep -qx 'BYTECODE check=1 disabled' "$PLAYLOG" && grep -qx 'BYTECODE check=0 disabled' "$PLAYLOG" && ok || bad "both transient plays must import release code without writing bytecode"
grep -q -- '-c local' "$PLAYLOG" && grep -q -- '-l myserver' "$PLAYLOG" && ok || bad "the play was not run locally for the inventory host"
grep -q "Host layer applied" "$NOTES" && ok || bad "no 'applied' notice"
# Only the real run goes through the access guard, once, with the scaffold named.
[[ "$(grep -c '^protect' "$GUARDLOG")" -eq 1 ]] && grep -q "^protect --label scaffold ${c3:0:7} --" "$GUARDLOG" && ok || bad "the real run was not started under the access guard: $(cat "$GUARDLOG")"
[[ ! -e /run/vps-host-apply ]] && ok || bad "the runtime directory outlived the service"
[[ "$(/usr/local/sbin/vps-site-lock status)" == free ]] && ok || bad "the lock was not released"
journal_has s3cretvalue && bad "a secret reached the journal" || ok
journal_has 'PLAY RECAP' && ok || bad "the recap is not in the journal"
ls /var/lib/vps-host-apply/logs/*-run.log >/dev/null 2>&1 && [[ "$(stat -c %a /var/lib/vps-host-apply/logs)" == 700 ]] && ok || bad "no root-only play log"

# 2. Nothing to do: quiet.
reset; run
[[ ! -s "$NOTES" && ! -s "$PLAYLOG" ]] && ok || bad "a current host should be quiet"
[[ "$($HA --plan)" == current ]] && ok || bad "plan on a current host: $($HA --plan)"

# 3. An Auto-apply: no note: one alert naming the action, no play, no repeat.
#    The applied scaffold is in the old layout and lacks N3.
reset; release_for "$c3" "$r2"; applied "$c1" "$r2"
run; run
grep -q "Host play needs you" "$NOTES" && grep -q "rotate the widget key" "$NOTES" && ok || bad "no 'needs you' alert naming the action"
[[ "$(grep -c 'Host play needs you' "$NOTES")" -eq 1 ]] && ok || bad "the 'needs you' alert was repeated for the same scaffold"
[[ ! -s "$PLAYLOG" ]] && ok || bad "the play ran despite a flagged entry"
# --notes-done is the break-glass override, and runs under the guard like any apply.
run --notes-done
[[ "$(cat /var/lib/vps-site-applied)" == "$c3" ]] && ok || bad "--notes-done did not apply"
grep -q '^protect' "$GUARDLOG" && ok || bad "--notes-done ran without the access guard"

# 4. A host-layer change with no new note needs a person.
reset; release_for "$c4" "$r2"; applied "$c3" "$r2"
[[ "$($HA --status)" == *"no new upgrade note"* ]] && ok || bad "a silent host change should need a person: $($HA --status)"
[[ "$($HA --plan)" == person ]] && ok || bad "plan for a silent host change: $($HA --plan)"

# 5. A change to SSH is applied like any other, under the access guard: the
#    person gate and the check-run gate are gone.
reset; release_for "$c5" "$r2"; applied "$c4" "$r2"
[[ "$($HA --plan)" == auto ]] && ok || bad "plan for an SSH change: $($HA --plan)"
[[ "$($HA --status)" == *"under the access guard"* ]] && ok || bad "status for an SSH change: $($HA --status)"
run
[[ "$(cat /var/lib/vps-site-applied)" == "$c5" ]] && ok || bad "an SSH change was not applied by itself"
grep -q '^protect' "$GUARDLOG" && ok || bad "the SSH change was applied without the access guard"
grep -q "Host play needs you" "$NOTES" && bad "an SSH change asked for a person" || ok
grep -q -- '--check -v' "$PLAYLOG" && bad "a gate's verbose check run was made" || ok
[[ "$(grep -c '^protect' "$GUARDLOG")" -eq 1 ]] && ok || bad "the check run was started under the guard"

# 5b. The guard puts the old settings back: the night counts as a failure, one
#     alert only (the guard's), and the apply tries again.
reset; release_for "$c5" "$r2"; applied "$c4" "$r2"; touch /etc/vps/stub-guard-revert
run
[[ "$(cut -d' ' -f2 /var/lib/vps-host-apply/last-failed)" -eq 1 ]] && ok || bad "a revert was not counted as a failed night"
grep -q "Host play failed" "$NOTES" && bad "a revert sent a second alert" || ok
journal_has 'access guard reverted' && ok || bad "the revert is not in the journal"
rm -f /etc/vps/stub-guard-revert; run --retry
[[ "$(cat /var/lib/vps-site-applied)" == "$c5" ]] && ok || bad "the apply did not try again after a revert"
# 5c. A guard that cannot arm itself stops the run with an alert.
reset; release_for "$c5" "$r2"; applied "$c4" "$r2"; touch /etc/vps/stub-guard-noarm
run
[[ "$(cat /var/lib/vps-site-applied)" == "$c4" ]] && ok || bad "the apply went ahead without an armed guard"
grep -q "Host play failed" "$NOTES" && grep -q "access guard" "$NOTES" && ok || bad "no alert when the guard could not arm: $(cat "$NOTES")"
# 5d. No guard on the box: no apply.
reset; release_for "$c5" "$r2"; applied "$c4" "$r2"; mv /usr/local/sbin/vps-access-guard /usr/local/sbin/vps-access-guard.hide
run
[[ "$(cat /var/lib/vps-site-applied)" == "$c4" && ! -s "$PLAYLOG" ]] && ok || bad "the apply ran without the access guard installed"
mv /usr/local/sbin/vps-access-guard.hide /usr/local/sbin/vps-access-guard

# 6. A changed inventory is applied unattended too.
reset; release_for "$c3" "$r3"; applied "$c2" "$r2"
[[ "$($HA --plan)" == auto ]] && ok || bad "plan for an inventory change: $($HA --plan)"
run
[[ "$(cat /var/lib/vps-site-applied-repo)" == "$r3" ]] && ok || bad "an inventory change was not applied by itself"

# 6b. The scaffold is already applied, and only the inventory changed in the
#     server repo (a new admin key, say): that still plans a play, applied
#     under the guard; --notes-done applies it at once; a change to anything
#     else in the server repo does not.
reset; release_for "$c3" "$r3"; applied "$c3" "$r2"
[[ "$($HA --plan)" == auto ]] && ok || bad "plan for an inventory-only change: $($HA --plan)"
[[ "$($HA --status)" == *"changed inventory or host secrets (ansible/inventory.yml)"* ]] && ok || bad "status for an inventory-only change: $($HA --status)"
run
[[ "$(cat /var/lib/vps-site-applied-repo)" == "$r3" ]] && ok || bad "an inventory-only change was not applied"
grep -q '^protect' "$GUARDLOG" && ok || bad "the inventory-only change was applied without the access guard"
[[ "$($HA --plan)" == current ]] && ok || bad "plan after the inventory-only apply: $($HA --plan)"
reset; release_for "$c3" "$r3"; applied "$c3" "$r2"
run --notes-done
[[ "$(cat /var/lib/vps-site-applied-repo)" == "$r3" && "$(plays)" -eq 2 ]] && ok || bad "--notes-done did not apply an inventory-only change"
reset; release_for "$c3" "$r2"; applied "$c3" "$r1"
[[ "$($HA --plan)" == current ]] && ok || bad "a README-only server repo change planned a play: $($HA --plan)"

# 6c. An inventory change that adds access (a new admin key) is a decision:
#     the box does not apply it by itself, and --notes-done does.
reset; release_for "$c3" "$r4"; applied "$c3" "$r3"
[[ "$($HA --plan)" == person ]] && ok || bad "plan for a new admin key: $($HA --plan)"
[[ "$($HA --status)" == *"adds access"* && "$($HA --status)" == *deploy_admin_public_key* ]] && ok || bad "status for a new admin key: $($HA --status)"
run
[[ ! -s "$PLAYLOG" ]] && ok || bad "a new admin key was applied unattended"
run --notes-done
[[ "$(cat /var/lib/vps-site-applied-repo)" == "$r4" ]] && grep -q '^protect' "$GUARDLOG" && ok || bad "--notes-done did not apply a new admin key under the guard"

# 6d. The server repo holds something under ansible/ that Ansible could load
#     and nothing has judged. The scaffold bump is an ordinary one that would
#     apply by itself. The box applies nothing, names the path and the remedy
#     in one alert, and --notes-done does not waive it.
bump() { applied "$c2" "$r2"; }
settle() { # settle MESSAGE: commit the server repo's change and refresh root's mirror
  settled="$(commit "$repo" "$1")"; g "$repo" push -q -f /var/lib/vps-deploy/repo.git HEAD:main
}
refused() { # refused PATH-IN-ALERT NAME [REMEDY]
  reset; release_for "$c3" "$settled"; bump
  [[ "$($HA --plan)" == person ]] && ok || bad "$2: plan is $($HA --plan)"
  [[ "$($HA --status)" == *"$1"* && "$($HA --status)" == *"${3:-Move each setting into ansible/inventory.yml}"* ]] && ok || bad "$2: status: $($HA --status)"
  run; run
  [[ ! -s "$PLAYLOG" && "$(cat /var/lib/vps-site-applied)" == "$c2" ]] && ok || bad "$2: a play ran"
  [[ "$(grep -c 'Host play needs you' "$NOTES")" -eq 1 ]] && grep -qF -- "$1" "$NOTES" && ok || bad "$2: no single alert naming the path: $(cat "$NOTES")"
  run --notes-done
  [[ ! -s "$PLAYLOG" ]] && ok || bad "$2: --notes-done ran the play"
}
g "$repo" checkout -q -B settings "$r2"
for f in host_vars/myserver.yml host_vars/myserver.json host_vars/myserver host_vars/myserver/deep/x group_vars/all.yml group_vars/all/x.yaml \
         Group_Vars/all.yml ansible.cfg vars_plugins/v.py lookup_plugins/l.py library/command.py filter_plugins/f.py roles/x/tasks/main.yml \
         collections/ansible_collections/a/b/plugins/vars/v.py other-inventory.ini; do
  mkdir -p "$(dirname "$repo/ansible/$f")"; echo 'deploy_restricted_mode: false' > "$repo/ansible/$f"
  settle "add $f"; refused "ansible/$f" "ansible/$f"
  g "$repo" reset -q --hard "$r2"
done
mkdir -p "$repo/docs/v"; echo 'deploy_restricted_mode: false' > "$repo/docs/v/all.yml"
ln -s ../docs/v "$repo/ansible/group_vars"; settle "linked folder"; refused "ansible/group_vars" "a linked group_vars"
g "$repo" reset -q --hard "$r2"
mv "$repo/ansible" "$repo/real"; ln -s real "$repo/ansible"; settle "linked ansible"; refused "holds ansible, which" "a linked ansible/"
g "$repo" reset -q --hard "$r2"
# A file that landed before the last play is refused at the next apply.
mkdir "$repo/ansible/host_vars"; echo 'x: 1' > "$repo/ansible/host_vars/myserver.yml"; settle "landed earlier"; early="$settled"
echo "# docs 3" >> "$repo/README.md"; settle "later"
reset; release_for "$c3" "$settled"; applied "$c2" "$early"
[[ "$($HA --plan)" == person ]] && ok || bad "a file that landed earlier was not refused: $($HA --plan)"
# It is named even when a person has already been asked about this scaffold.
reset; release_for "$c3" "$r2"; applied "$c1" "$r2"; run; release_for "$c3" "$settled"; run; run
[[ "$(grep -c 'Host play needs you' "$NOTES")" -eq 2 ]] && grep -q 'ansible/host_vars/myserver.yml' "$NOTES" && ok || bad "an earlier alert hid the file: $(cat "$NOTES")"
# Once it is gone, the server applies by itself. The files the server template
# puts in ansible/ never stop it.
g "$repo" rm -rqf ansible/host_vars
for f in audit-exceptions.yml backup.yml hosts.example README.md; do echo '# x' > "$repo/ansible/$f"; done
settle "ordinary server"; reset; release_for "$c3" "$settled"; bump
[[ "$($HA --plan)" == auto ]] && ok || bad "an ordinary server needs a person: $($HA --status)"
run
[[ "$(cat /var/lib/vps-site-applied)" == "$c3" ]] && ok || bad "an ordinary server did not apply by itself"
# Its play read a copy of the inventory with none of those files beside it.
[[ "$(grep -c '^BESIDE inventory.yml$' "$PLAYLOG")" -eq 2 ]] && ok || bad "the play's inventory had something beside it: $(cat "$PLAYLOG")"

# 6e. The inventory that is judged is the one that is applied: a release whose
#     inventory or secret file is not the committed one, byte for byte, is
#     refused, even when neither file has changed in the repository.
for f in ansible/inventory.yml secrets/host/vars.env.sops; do
  g "$repo" reset -q --hard "$r2"
  settle "same"; reset; release_for "$c3" "$settled"; bump
  echo '# added' >> "$(readlink -f /opt/deploy)/$f"
  [[ "$($HA --plan)" == person && "$($HA --status)" == *"$f in the deployed release is not the file in its commit"* ]] && ok || bad "a release whose $f differs: $($HA --status)"
  run; run --notes-done
  [[ ! -s "$PLAYLOG" ]] && ok || bad "a play ran with a $f that differs from its commit"
done
# shellcheck disable=SC2016  # not a shell expansion
printf '# $Format:%%H$\n' >> "$repo/ansible/inventory.yml"; settle "a comment"; before="$settled"
echo 'ansible/inventory.yml export-subst' > "$repo/.gitattributes"; settle "attributes"
refused "ansible/inventory.yml in the deployed release" "an exported inventory that differs" "Remove any .gitattributes rule"
# The same holds for the inventory the last play read: a person compares.
after="$settled"; g "$repo" rm -q .gitattributes; settle "attributes removed"
reset; release_for "$c3" "$settled"; applied "$c2" "$after"
[[ "$($HA --plan)" == person && "$($HA --status)" == *"the last play read could not be confirmed"* ]] && ok || bad "an earlier export that differs: $($HA --status)"
reset; release_for "$c3" "$settled"; applied "$c2" "$before"
[[ "$($HA --plan)" == auto ]] && ok || bad "an ordinary comment needs a person: $($HA --status)"
g "$repo" reset -q --hard "$r2"

# 6f. Only the connection settings a server needs are accepted, and the
#     inventory is a plain file. --notes-done waives neither.
sed -i 's/^          ansible_user: admin/&\n          ansible_remote_tmp: x/' "$repo/ansible/inventory.yml"; settle "another setting"
refused "ansible_remote_tmp" "a setting a server does not need" "remove the others"
g "$repo" reset -q --hard "$r2"
chmod +x "$repo/ansible/inventory.yml"; settle "executable"
refused "must be a plain YAML file" "an executable inventory" "Remove its executable bit"
g "$repo" reset -q --hard "$r2"

# 6g. A failed inventory check is told along with any other reason, and a run
#     made on a person's word says what it went ahead with.
sed -i '/provision_data_class/d' "$repo/ansible/inventory.yml"; settle "class removed"
reset; release_for "$c3" "$settled"; applied "$c1" "$r2"
[[ "$($HA --status)" == *"rotate the widget key"* && "$($HA --status)" == *"provision_data_class"* ]] && ok || bad "a second reason was not told: $($HA --status)"
run --notes-done
[[ "$(cat /var/lib/vps-site-applied)" == "$c3" ]] && journal_has "on a person's word (--notes-done), although .*provision_data_class" && ok || bad "--notes-done did not say what it waived"
g "$repo" reset -q --hard "$r2"

# 6h. The decrypted secret file holds only the names that were judged.
reset; release_for "$c3" "$r2"; bump; touch /etc/vps/stub-unnamed; run --notes-done
[[ ! -s "$PLAYLOG" ]] && grep -q "it does not name demo_setting" "$NOTES" && ok || bad "an unnamed variable reached the play: $(cat "$NOTES")"
g "$repo" checkout -q main

# 7. A hold stops even a --notes-done run.
reset; release_for "$c3" "$r2"; applied "$c2" "$r2"; touch /etc/vps/host-auto-apply.hold
[[ "$($HA --plan)" == held ]] && ok || bad "plan while held: $($HA --plan)"
run --notes-done
[[ ! -s "$PLAYLOG" ]] && ok || bad "the play ran despite the hold"

# 8. A failure: one alert with the task and message, never the secret; two
#    more nights, then quiet until --retry.
reset; release_for "$c3" "$r2"; applied "$c2" "$r2"; touch /etc/vps/stub-fail
run
grep -q "Host play failed" "$NOTES" && grep -q "demo task: token <secret> refused" "$NOTES" && ok || bad "the failure alert lacks the task and its message"
grep -q "s3cretvalue" "$NOTES" && bad "the failure alert carried the secret value" || ok
journal_has s3cretvalue && bad "a failure put a secret in the journal" || ok
run; run
# The same failure on the second and third nights: no repeat of "Host play
# failed", and one "still failing" escalation when the nightly retries run out.
[[ "$(grep -c 'Host play failed' "$NOTES")" -eq 1 ]] && ok || bad "the same failure was alerted again: $(grep -c 'Host play failed' "$NOTES")"
[[ "$(grep -c 'Host play still failing' "$NOTES")" -eq 1 ]] && ok || bad "no single escalation after three nights"
grep -q "s3cretvalue" "$NOTES" && bad "the escalation carried the secret value" || ok
: > "$PLAYLOG"; run
[[ ! -s "$PLAYLOG" ]] && ok || bad "the apply tried again within the week after three failed nights"
[[ "$($HA --status)" == *"tries again weekly"* ]] && ok || bad "status after the nightly retries: $($HA --status)"
[[ "$($HA --plan)" == failed ]] && ok || bad "plan within the week: $($HA --plan)"
# A week after the last failure it tries again by itself, and never gives up.
touch -d '8 days ago' /var/lib/vps-host-apply/last-failed
[[ "$($HA --plan)" == auto ]] && ok || bad "plan a week after the last failure: $($HA --plan)"
: > "$NOTES"; run
[[ "$(plays)" -ge 1 ]] && ok || bad "the weekly retry did not run the play"
[[ ! -s "$NOTES" ]] && ok || bad "a weekly retry that failed in the same way alerted again: $(cat "$NOTES")"
[[ "$(cut -d' ' -f2 /var/lib/vps-host-apply/last-failed)" -eq 4 ]] && ok || bad "the weekly failure was not counted"
# A new kind of failure (a different task) is alerted, even after the escalation.
touch -d '8 days ago' /var/lib/vps-host-apply/last-failed
echo "other task" > /etc/vps/stub-fail
run
grep -q "Host play failed" "$NOTES" && grep -q "other task" "$NOTES" && ok || bad "a new kind of failure was not alerted: $(cat "$NOTES")"
: > "$NOTES"; touch -d '8 days ago' /var/lib/vps-host-apply/last-failed; run
[[ ! -s "$NOTES" ]] && ok || bad "the new kind was alerted twice"
# Two different tasks in one role are two kinds: a task header is
# "role : task", so the kind must not be cut at the role.
echo "myrole : first task" > /etc/vps/stub-fail
: > "$NOTES"; touch -d '8 days ago' /var/lib/vps-host-apply/last-failed; run
grep -q "myrole : first task" "$NOTES" && ok || bad "the first task in a role was not alerted: $(cat "$NOTES")"
echo "myrole : second task" > /etc/vps/stub-fail
: > "$NOTES"; touch -d '8 days ago' /var/lib/vps-host-apply/last-failed; run
grep -q "Host play failed" "$NOTES" && grep -q "myrole : second task" "$NOTES" && ok || bad "a second failing task in the same role was not alerted: $(cat "$NOTES")"
rm -f /etc/vps/stub-fail
run --retry
[[ "$(cat /var/lib/vps-site-applied)" == "$c3" ]] && ok || bad "--retry did not apply"
[[ ! -e /var/lib/vps-host-apply/failure-classes ]] && ok || bad "a success left the failure kinds behind"

# 9. Another play holds the lock: the apply waits for the next window.
reset; release_for "$c3" "$r2"; applied "$c2" "$r2"
tok="$(/usr/local/sbin/vps-site-lock acquire --owner "a laptop play")"
run
[[ ! -s "$PLAYLOG" ]] && ok || bad "the apply did not yield to a held lock"
/usr/local/sbin/vps-site-lock release --token "${tok#acquired }" >/dev/null

# 10. Something that answered before the play and not after: an urgent alert.
reset; release_for "$c3" "$r2"; applied "$c2" "$r2"; touch /etc/vps/stub-break
(cd /tmp && exec python3 -m http.server 80 --bind 127.0.0.1 >/dev/null 2>&1) &
for _ in $(seq 1 50); do curl -s -o /dev/null http://127.0.0.1/ && break; sleep 0.1; done
run
grep -q "may have cut off access" "$NOTES" && grep -q "caddy" "$NOTES" && ok || bad "no alert when a check failed after the play"

# 11. A rollback and a checkout server need a person.
reset; release_for "$c1" "$r2"; applied "$c2" "$r2"
[[ "$($HA --plan)" == person ]] && ok || bad "an unproved rollback should need a person"
run --notes-done
[[ ! -s "$PLAYLOG" ]] && ok || bad "an unproved rollback ran despite the handover proof refusal"
rm -f /opt/deploy; mkdir -p /opt/deploy
[[ "$($HA --status)" == *"checkout"* ]] && ok || bad "a checkout server should need a person"
[[ "$($HA --plan)" == person ]] && ok || bad "plan on a checkout server: $($HA --plan)"
# 12. A hold is checked before anything that needs a person: a held checkout
#     server, and a held server whose notes ask for a person, say "held" and
#     send no "needs you" alert, night after night.
# Start with fresh observations: the refused rollback above sent an alert.
reset
touch /etc/vps/host-auto-apply.hold
[[ "$($HA --plan)" == held ]] && ok || bad "plan on a held checkout server: $($HA --plan)"
run; run
grep -q "Host play needs you" "$NOTES" && bad "a held checkout server asked for a person" || ok
rmdir /opt/deploy
reset; release_for "$c3" "$r2"; applied "$c1" "$r2"; touch /etc/vps/host-auto-apply.hold
[[ "$($HA --plan)" == held ]] && ok || bad "plan while held with a 'no' note: $($HA --plan)"
[[ "$($HA --status)" == *"on hold"* ]] && ok || bad "status while held with a 'no' note: $($HA --status)"
run; run; run
grep -q "Host play needs you" "$NOTES" && bad "a hold did not stop the 'needs you' alert" || ok
[[ ! -s "$PLAYLOG" ]] && ok || bad "the play ran while held"
# Once the hold is lifted, the person is asked once.
rm -f /etc/vps/host-auto-apply.hold; run
[[ "$(grep -c 'Host play needs you' "$NOTES")" -eq 1 ]] && ok || bad "after the hold, the 'needs you' alert was not sent once"

# 13. The interventions ledger: --notes-done and --retry run by a person are
#     recorded; the timer's runs are not; a hold is recorded once.
grep -q '"kind": "host-apply-notes-done"' "$LEDGER" && ok || bad "--notes-done was not recorded in the ledger"
grep -q '"kind": "host-apply-retry"' "$LEDGER" && ok || bad "--retry was not recorded in the ledger"
n="$(wc -l < "$LEDGER")"
reset; release_for "$c2" "$r2"; applied "$c1" "$r2"
systemctl start vps-host-apply.service || true
[[ "$(wc -l < "$LEDGER")" -eq "$n" ]] && ok || bad "the timer's own run was recorded as a person's"
holds="$(grep -c '"kind": "host-apply-hold"' "$LEDGER" || true)"
reset; release_for "$c2" "$r2"; applied "$c1" "$r2"; touch /etc/vps/host-auto-apply.hold
run; run; run
[[ "$(grep -c '"kind": "host-apply-hold"' "$LEDGER")" -eq $((holds + 1)) ]] && ok || bad "a hold was not recorded exactly once"
[[ "$(stat -c %a "$LEDGER")" == 640 ]] && ok || bad "the ledger is not 0640"
rm -f /etc/vps/host-auto-apply.hold

# 14. The rules are the applied scaffold's, and the files that enforce the
#     deploy boundary always need a person. The incoming scaffold's own notes
#     tool is rigged to find no reason, its person-gate list is emptied and
#     its inventory check always passes: a scaffold that rewrote the rules
#     that judge it must not be able to apply itself.
N5=$'## 2026-01-05 — Five\n\nAuto-apply: yes'
rigged() {  # rigged FILE-TO-CHANGE
  cp "$scaf/scripts/upgrading-notes.py" /tmp/real-notes.py
  printf '%s\n' 'import json, sys' 'print(json.dumps({"reasons": [], "actions": [], "gated": [], "gated_roles": []}))' > "$scaf/scripts/upgrading-notes.py"
  : > "$scaf/ansible/host-apply-needs-person.tsv"
  printf '#!/bin/bash\nexit 0\n' > "$scaf/scripts/server/check-inventory.sh"
  mkdir -p "$(dirname "$scaf/$1")"; echo "# changed" >> "$scaf/$1"
  note "$N5" "$N4" "$N3" "$N2" "$N1"
}
unrig() {
  cp /tmp/real-notes.py "$scaf/scripts/upgrading-notes.py"
  cp "$ROOT/ansible/host-apply-needs-person.tsv" "$scaf/ansible/"
  cp "$ROOT/scripts/server/check-inventory.sh" "$scaf/scripts/server/"
}
rigged ansible/roles/deploy-user/files/vps-release; c6="$(commit "$scaf" c6)"; unrig
git -C "$scaf" push -q /var/lib/vps-deploy/scaffold.git main
reset; release_for "$c6" "$r2"; applied "$c5" "$r2"
[[ "$($HA --plan)" == person ]] && ok || bad "a change to vps-release with a rigged notes tool did not need a person: $($HA --plan)"
[[ "$($HA --status)" == *"vps-release"* && "$($HA --status)" == *"always needs a person"* ]] && ok || bad "the reason does not name the trust file: $($HA --status)"
run
[[ ! -s "$PLAYLOG" ]] && ok || bad "the play ran for a change to vps-release"
# Each file on the list does the same; --notes-done is how a person applies it.
for f in ansible/roles/deploy-user/files/vps-deploy-stack-gate ansible/roles/deploy-user/templates/sudoers-deploy.j2 \
         ansible/roles/deploy-user/templates/allowed_signers.j2 ansible/roles/host-apply/files/vps-host-apply \
         ansible/roles/deploy-user/templates/release.env.j2 scripts/upgrading-notes.py; do
  git -C "$scaf" reset -q --hard "$c5"
  rigged "$f"; cn="$(commit "$scaf" "trust $f")"; unrig; git -C "$scaf" push -q -f /var/lib/vps-deploy/scaffold.git main
  reset; release_for "$cn" "$r2"; applied "$c5" "$r2"
  [[ "$($HA --plan)" == person ]] && ok || bad "a change to $f did not need a person: $($HA --plan)"
done
# Rigging the decision tools is itself a change to trust files, so it always
# asks a person, as above. An ordinary change with a classified note still
# applies by itself, and a silent host change is still caught.
git -C "$scaf" reset -q --hard "$c5"
echo "# ordinary" >> "$scaf/ansible/roles/x/tasks/main.yml"; note "$N5" "$N4" "$N3" "$N2" "$N1"
cn="$(commit "$scaf" ordinary)"; git -C "$scaf" push -q -f /var/lib/vps-deploy/scaffold.git main
reset; release_for "$cn" "$r2"; applied "$c5" "$r2"
[[ "$($HA --plan)" == auto ]] && ok || bad "an ordinary change with a classified note should apply by itself: $($HA --plan)"
git -C "$scaf" reset -q --hard "$c5"
echo "# silent" >> "$scaf/ansible/roles/x/tasks/main.yml"
cn="$(commit "$scaf" silent)"; git -C "$scaf" push -q -f /var/lib/vps-deploy/scaffold.git main
reset; release_for "$cn" "$r2"; applied "$c5" "$r2"
[[ "$($HA --plan)" == person ]] && ok || bad "a silent host change applied itself: $($HA --plan)"

echo "vps-host-apply tests: $pass passed, $fail failed"
[[ $fail -eq 0 ]]
