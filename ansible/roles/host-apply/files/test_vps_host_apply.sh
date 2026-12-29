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
install -m 0755 "$HERE/vps-heavy-lock" /usr/local/sbin/vps-heavy-lock
install -m 0755 "$HERE/vps-host-apply" /usr/local/sbin/vps-host-apply
# The half hour of asking GitHub again takes 12 seconds here.
sed -i -e 's/^RELEASE_ASK_FOR=1800 .*/RELEASE_ASK_FOR=12/' -e 's/^RELEASE_ASK_EVERY=600$/RELEASE_ASK_EVERY=5/' /usr/local/sbin/vps-host-apply
[[ "$(grep -cxE 'RELEASE_ASK_FOR=12|RELEASE_ASK_EVERY=5' /usr/local/sbin/vps-host-apply)" -eq 2 ]] \
  || { echo "test_vps_host_apply: the times to ask again were not replaced" >&2; exit 1; }
# A stand-in access guard: vps-host-apply only has to start the real run
# through "protect" and read its status (the guard's own logic has its tests in
# test_vps_access_guard.py and the drill stage). /etc/vps/stub-guard-revert
# makes it exit 64, as the guard does after it has put the old settings back,
# and /etc/vps/stub-guard-noarm makes it exit 65 (it could not arm itself).
# /etc/vps/stub-sign-in makes "check --sign-in" fail with what it holds.
GUARDLOG=/tmp/test-host-apply-guard.log
if [[ -f /usr/local/sbin/vps-access-guard ]]; then cp -p /usr/local/sbin/vps-access-guard /usr/local/sbin/vps-access-guard.real; fi
cat > /usr/local/sbin/vps-access-guard <<EOF
#!/bin/bash
echo "\$*" >> $GUARDLOG
if [[ "\$*" == "check --sign-in" && -e /etc/vps/stub-sign-in ]]; then cat /etc/vps/stub-sign-in; exit 1; fi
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
echo "LIMITS $(systemctl show -p MemoryHigh -p MemoryMax -p MemorySwapMax -p OOMScoreAdjust "$(sed -n 's/^0::.*\///p' /proc/self/cgroup)" | sort | paste -sd' ')" >> /tmp/test-host-apply-play.log
cmp -s "$inv" "$rel/ansible/inventory.yml" || { echo "the inventory is not the release's"; exit 3; }
[[ "$(stat -c %a "$inv")" == 600 ]] || { echo "the inventory copy's mode is not 600"; exit 3; }
[[ "$PWD" == / ]] || { echo "the play started in $PWD"; exit 3; }
[[ "$ANSIBLE_INVENTORY_ENABLED" == ansible.builtin.yaml ]] || { echo "the play may read an inventory that is not YAML"; exit 3; }
echo "BESIDE $(ls -A "$(dirname "$inv")" | paste -sd,)" >> /tmp/test-host-apply-play.log
[[ "$(stat -c %a "$vars")" == 600 ]] || { echo "vars file mode is not 600"; exit 3; }
grep -q '^notify_ntfy_token: !unsafe "s3cretvalue"$' "$vars" || { echo "secret variable missing"; exit 3; }
# name LINE: what the log gets, and what first_run_names writes beside it.
name() { echo "$1 ****"; [[ -z "${VPS_FIRST_RUN_NAMES:-}" ]] || printf '%s\n' "$1" >> "$VPS_FIRST_RUN_NAMES"; }
[[ -z "${VPS_FIRST_RUN_NAMES:-}" ]] || echo "NAMES $ANSIBLE_CALLBACKS_ENABLED $ANSIBLE_CALLBACK_PLUGINS" >> /tmp/test-host-apply-play.log
name "TASK [ssh-hardening : Set the sshd options]"
echo "ok: [myserver] => {\"changed\": false}"
name "TASK [demo task]"
# An error of several lines, one of which looks like the name of a task.
[[ -z "${VPS_FIRST_RUN_NAMES:-}" ]] || printf '[ERROR]: Task failed: the command said:\n\nTASK [password s3cretvalue] ****\nPLAY RECAP ****\ns3cretvalue : ok=1 changed=0\n'
if [[ -e /etc/vps/stub-control ]]; then name $'TASK [a \e[2Jname\r]'; fi
echo "ok: [myserver] => {\"msg\": \"the token is s3cretvalue\"}"
while [[ -e /etc/vps/stub-wait ]]; do sleep 0.2; done
if [[ -e /etc/vps/stub-hold && $check -eq 1 ]]; then touch /etc/vps/host-auto-apply.hold; fi
if [[ -e /etc/vps/stub-fail-late ]]; then
  # A play that fails after it has recorded the commits.
  sed -n 's/^scaffold=//p' "$rel/.release" > /var/lib/vps-site-applied
  sed -n 's/^commit=//p' "$rel/.release" > /var/lib/vps-site-applied-repo
  touch /etc/vps/stub-fail
fi
if [[ -e /etc/vps/stub-fail && $check -eq 0 ]]; then
  if [[ -s /etc/vps/stub-fail ]]; then name "TASK [$(cat /etc/vps/stub-fail)]"; name "FAILED TASK [$(cat /etc/vps/stub-fail)]"; fi
  echo "fatal: [myserver]: FAILED! => {\"changed\": false, \"msg\": \"token s3cretvalue refused\", \"other\": \"s3cretvalue\"}"
  exit 2
fi
name "PLAY RECAP"
# The task times that follow a real recap, longer than a pipe holds.
for _ in $(seq 1 4000); do echo "x : A task with a long name ------------------------------- 0.76s"; done
name "myserver : ok=1 changed=0 failed=0"
[[ $check -eq 1 ]] && exit 0
[[ -e /etc/vps/stub-break ]] && pkill -f 'http.server 80' || true
[[ ! -e /etc/vps/stub-norecord ]] || exit 0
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
  [[ -z "${api_pid:-}" ]] || kill "$api_pid" 2>/dev/null || true
  if [[ -f /usr/local/sbin/vps-release.real ]]; then mv -f /usr/local/sbin/vps-release.real /usr/local/sbin/vps-release; fi
  rm -f /etc/vps/stub-*
  rm -rf "$scaf" "$repo" "${STANDIN:-}"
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
cp "$ROOT/scripts/server/check-inventory.sh" "$ROOT/scripts/server/inventory-widening.py" \
  "$ROOT/scripts/server/presets.py" "$scaf/scripts/server/"
cp "$ROOT/scripts/server/urgent-note.py" "$scaf/scripts/server/"
cp "$ROOT/scripts/host/access-widening.py" "$scaf/scripts/host/"
# The release checker, with Machine's fixed addresses pointed at stand-ins: a
# local bare repository, and a server that answers as GitHub's release API.
STANDIN="$(mktemp -d)"
OFFICIAL="$STANDIN/machine.git"
RELEASES="$STANDIN/releases"
mkdir -p "$RELEASES"
sed -e "s#^MACHINE_URL = .*#MACHINE_URL = \"file://$OFFICIAL\"#" \
    -e 's#^RELEASE_API = .*#RELEASE_API = "http://127.0.0.1:18099/"#' \
    -e 's#^ACTIONS_API = .*#ACTIONS_API = "http://127.0.0.1:18099/"#' \
    -e 's#^GIT_PROTOCOLS = .*#GIT_PROTOCOLS = "file"#' \
    "$ROOT/scripts/server/machine-release.py" > "$scaf/scripts/server/machine-release.py"
[[ "$(diff "$ROOT/scripts/server/machine-release.py" "$scaf/scripts/server/machine-release.py" | grep -c '^>')" -eq 4 ]] \
  || { echo "test_vps_host_apply: the release checker's addresses were not replaced" >&2; exit 1; }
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

# 6c2. With no known commit for the last play, nothing shows whether the
#      inventory adds access, so a person is asked, whether the scaffold moved
#      or not. Their run records the commit, and the server is on its own again.
unrecorded() { # unrecorded RECORD
  case "$1" in
    missing) rm -f /var/lib/vps-site-applied-repo ;;
    empty) : > /var/lib/vps-site-applied-repo ;;
    *) echo "$1" > /var/lib/vps-site-applied-repo ;;
  esac
}
for record in unknown missing empty; do
  for from in "$c2" "$c3"; do
    reset; release_for "$c3" "$r4"; applied "$from" "$r3"; unrecorded "$record"
    [[ "$($HA --plan)" == person ]] && ok || bad "a $record record at ${from:0:7}: plan $($HA --plan)"
    run
    [[ ! -s "$PLAYLOG" ]] && grep -q "Host play needs you" "$NOTES" && grep -q "could not be confirmed as the one in its commit" "$NOTES" && ok \
      || bad "a new admin key applied, or nobody was asked, with a $record record at ${from:0:7}: $(cat "$PLAYLOG" "$NOTES")"
  done
  run --notes-done
  [[ "$(cat /var/lib/vps-site-applied-repo)" == "$r4" && "$($HA --plan)" == current ]] && ok || bad "--notes-done did not settle a $record record: $($HA --plan)"
done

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
  settled="$r2"; reset; release_for "$c3" "$settled"; bump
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
sed -i 's/^          ansible_user: admin/&\n          x_note: "first\\nsecond"/' "$repo/ansible/inventory.yml"; settle "a note on two lines"
refused "x_note' is not a single line" "a value on two lines" "write it on one line"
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

# 9b. The wait for a heavy job runs out: nothing is applied, the command ends
#     with 75 and still counts, for this release only.
sed -i 's/max=14400; release=""; wait=1800$/max=14400; release=""; wait=3/' /usr/local/sbin/vps-site-lock
grep -q 'wait=3$' /usr/local/sbin/vps-site-lock || { echo "test_vps_host_apply: the wait for the lock was not replaced" >&2; exit 1; }
heavy() { # another job holds the lock until free
  touch /etc/vps/stub-heavy
  /usr/local/sbin/vps-heavy-lock run --owner "the AIDE re-baseline" --wait 5 -- \
    bash -c 'while [[ -e /etc/vps/stub-heavy ]]; do sleep 0.1; done' & heavy_pid=$!
  for _ in $(seq 50); do [[ "$(/usr/local/sbin/vps-heavy-lock status)" == "held by the AIDE"* ]] && break; sleep 0.1; done
}
free() { rm -f /etc/vps/stub-heavy; wait "$heavy_pid"; }
says() { [[ "$(grep -c -- "$1" <<<"$seen")" -eq 1 ]] && ok || bad "expected one line with '$1', got: $seen"; }
command_() { rc=0; seen="$("$HA" "$@" 2>&1)" || rc=$?; }
reset; release_for "$c3" "$r2"; applied "$c1" "$r2"; heavy
[[ "$($HA --plan)" == person ]] && ok || bad "plan before the command: $($HA --plan)"
command_ --notes-done
[[ $rc -eq 75 ]] && ok || bad "a wait that ran out ended with $rc: $seen"
says "The play first waits, for up to 30 minutes, because the server's lock for heavy jobs has been held by the AIDE re-baseline since "
says "To follow it, run this command in another terminal: sudo journalctl -f -u vps-host-apply "
says "nothing was applied, because the server's lock for heavy jobs has been held by the AIDE re-baseline since .* Your command still counts for the deployed release: run it again, or the server applies the change in the test window\."
[[ ! -s "$PLAYLOG" && ! -s "$GUARDLOG" && "$(cat /var/lib/vps-site-applied)" == "$c1" ]] && ok || bad "a wait that ran out applied something"
[[ "$($HA --plan)" == auto && "$($HA --status)" == *"apply the host layer itself in the test window"* && "$($HA --plan)" == auto ]] && ok || bad "the command does not count any more: $($HA --status)"
# The unattended window: the same wait is no failure of the unit, sends nothing
# and does not use the command up either.
: > "$NOTES"; rc=0; systemctl start vps-host-apply.service || rc=$?
[[ $rc -eq 0 && "$(systemctl is-failed vps-host-apply.service)" != failed && ! -s "$NOTES" && ! -s "$PLAYLOG" && "$($HA --plan)" == auto ]] && ok || bad "the window after a wait that ran out, exit $rc: $(cat "$NOTES")"
# It counts for this release and no other.
rel="$(readlink -f /opt/deploy)"; release_for "$c4" "$r2"
[[ "$($HA --plan)" == person ]] && ok || bad "a command counted for another release: $($HA --status)"
ln -sfn "$rel" /opt/deploy
free; systemctl start vps-host-apply.service
[[ "$(cat /var/lib/vps-site-applied)" == "$c3" && ! -e /var/lib/vps-host-apply/next-run-flags ]] && ok || bad "the next window did not apply what the command approved"
grep -q '^protect' "$GUARDLOG" && ok || bad "the next window applied it without the access guard"
# Without a command there is nothing to keep, and a free lock names no holder.
reset; release_for "$c3" "$r2"; applied "$c2" "$r2"; heavy
command_
[[ $rc -eq 75 && ! -e /var/lib/vps-host-apply/next-run-flags ]] && ok || bad "a plain run whose wait ran out, exit $rc"
says "nothing was applied, because .* The server tries again in the test window\."
free; command_
[[ $rc -eq 0 && "$(cat /var/lib/vps-site-applied)" == "$c3" && "$seen" != *"first waits"* ]] && ok || bad "a run after the lock was free, exit $rc: $seen"
install -m 0755 "$HERE/vps-site-lock" /usr/local/sbin/vps-site-lock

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

# 14. The rules are the applied scaffold's, and a change to the files that
#     enforce the deploy boundary applies by itself only from an official
#     Machine release. The incoming scaffold is rigged: its own notes tool
#     finds no reason, its person-gate list is empty, and its inventory check
#     and release checker always pass. A scaffold that rewrote the rules that
#     judge it must not be able to apply itself.
N5=$'## 2026-01-05 — Five\n\nAuto-apply: yes'
trust() {  # trust FILE...: an ordinary change to files on the list
  local f
  for f in "$@"; do mkdir -p "$(dirname "$scaf/$f")"; echo "# changed" >> "$scaf/$f"; done
  note "$N5" "$N4" "$N3" "$N2" "$N1"
}
rigged() {  # rigged FILE-TO-CHANGE
  printf '%s\n' 'import json, sys' 'print(json.dumps({"reasons": [], "actions": [], "gated": [], "gated_roles": []}))' > "$scaf/scripts/upgrading-notes.py"
  : > "$scaf/ansible/host-apply-needs-person.tsv"
  printf '#!/bin/bash\nexit 0\n' > "$scaf/scripts/server/check-inventory.sh"
  printf 'print("rigged")\n' > "$scaf/scripts/server/machine-release.py"
  trust "$1"
}
# from_c5 COMMAND... makes one commit on top of c5 and leaves it in $cn, in
# root's mirror and on the stand-in Machine's main.
from_c5() {
  git -C "$scaf" reset -q --hard "$c5"
  "$@"
  cn="$(commit "$scaf" "after c5")"
  git -C "$scaf" push -q -f /var/lib/vps-deploy/scaffold.git main
  rm -rf "${OFFICIAL:?}"
  git clone -q --bare "$scaf" "$OFFICIAL"
}
TAG=v2026.01.05
# publish DAYS [JSON]: tag $cn on the stand-in and record its release as the
# Release workflow publishes one, DAYS days ago, with JSON's fields replaced.
publish() {
  local extra="${2:-}"
  [[ -n "$extra" ]] || extra='{}'
  git -C "$OFFICIAL" tag -f "$TAG" "$cn" >/dev/null
  python3 -I - "$TAG" "$cn" "$1" "$extra" > "$RELEASES/$TAG" <<'PY'
import datetime, json, sys
tag, commit, days, extra = sys.argv[1:5]
when = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=float(days))
record = {"tag_name": tag, "target_commitish": commit, "draft": False, "prerelease": False, "immutable": True,
          "published_at": when.strftime("%Y-%m-%dT%H:%M:%SZ"), "body": "",
          "author": {"login": "github-actions[bot]", "id": 41898282, "type": "Bot"}}
record.update(json.loads(extra))
print(json.dumps(record))
PY
  ran workflow_run "$cn"
}
# ran EVENT COMMIT: GitHub's record of the Release workflow's run for COMMIT.
ran() {
  printf '{"total_count": 1, "workflow_runs": [{"id": 1, "path": ".github/workflows/release.yml", "head_sha": "%s", "head_branch": "main", "event": "%s", "conclusion": "success"}]}' \
    "$2" "$1" > "$RELEASES/runs"
  printf '{"total_count": 1, "jobs": [{"name": "Tag a release", "steps": [{"name": "Create the release", "conclusion": "success"}]}]}' > "$RELEASES/jobs"
}
# The stand-in API: a file per tag, 503 while "down" exists (each one noted in
# "refused", and "down" removed after the number of them it holds), and the time
# GitHub gives in its answer, which the file "date" can replace.
cat > "$STANDIN/api.py" <<'PY'
import http.server, os, sys
root = sys.argv[1]
class API(http.server.BaseHTTPRequestHandler):
    def date_time_string(self, timestamp=None):
        fixed = os.path.join(root, "date")
        return open(fixed).read().strip() if os.path.exists(fixed) else super().date_time_string(timestamp)
    def do_GET(self):
        path = os.path.join(root, os.path.basename(self.path.split("?")[0]))
        down, refused = os.path.join(root, "down"), os.path.join(root, "refused")
        code = 503 if os.path.exists(down) else 200 if os.path.exists(path) else 404
        if code == 503:
            open(refused, "a").write("x")
            if str(os.path.getsize(refused)) == open(down).read().strip(): os.remove(down)
        self.send_response(code); self.end_headers()
        if code == 200: self.wfile.write(open(path, "rb").read())
    def log_message(self, *args): pass
http.server.HTTPServer(("127.0.0.1", 18099), API).serve_forever()
PY
python3 -I "$STANDIN/api.py" "$RELEASES" & api_pid=$!
for _ in $(seq 1 50); do
  python3 -I -c 'import socket; socket.create_connection(("127.0.0.1", 18099), 1)' 2>/dev/null && break
  sleep 0.1
done
fresh() { reset; release_for "$cn" "$r2"; applied "$c5" "$r2"; }
VR=ansible/roles/deploy-user/files/vps-release
applied_now() { [[ "$(cat /var/lib/vps-site-applied)" == "$cn" ]]; }
# asks_person LABEL WORDS: two runs play nothing, ask a person once, and name WORDS.
asks_person() {
  fresh; run; run
  [[ ! -s "$PLAYLOG" ]] && ! applied_now && ok || bad "$1: the play ran"
  [[ "$($HA --plan)" == person ]] && ok || bad "$1: the plan is $($HA --plan)"
  [[ "$(grep -c 'Host play needs you' "$NOTES")" -eq 1 ]] && grep -qF -- "$2" "$NOTES" && ok || bad "$1: no single alert naming '$2': $(cat "$NOTES")"
}

# An official release that has waited applies by itself, under the guard.
from_c5 trust "$VR" ansible/roles/deploy-user/files/vps-deploy-stack-gate \
  ansible/roles/host-apply/files/vps-host-apply scripts/upgrading-notes.py
publish 4; fresh
[[ "$($HA --plan)" == auto && "$($HA --status)" == *"once it has confirmed the release"*"vps-release"* ]] && ok || bad "status before the release check: $($HA --status)"
[[ ! -s "$NOTES" && ! -e /var/lib/vps-host-apply/release-wait ]] && ok || bad "--plan or --status recorded or alerted something"
run
applied_now && grep -q '^protect' "$GUARDLOG" && ok || bad "an official release's trust-file change was not applied under the guard: $(cat "$NOTES")"
grep -q "Host play needs you" "$NOTES" && bad "an official release asked for a person" || ok

# A rigged scaffold that is not a release.
for f in "$VR" ansible/roles/host-apply/files/vps-host-apply scripts/host/access-widening.py; do
  from_c5 rigged "$f"
  fresh; run
  [[ ! -s "$PLAYLOG" && "$($HA --plan)" == person ]] && ok || bad "a rigged change to $f applied itself: $($HA --plan)"
done
# Each of these files alone is held by the list. The applied rule for added
# access finds nothing here, because the real one also stops some of them.
ruled="$c5"
quiet() { printf 'raise SystemExit(0)\n' > "$scaf/scripts/host/access-widening.py"; }
from_c5 quiet; c5="$cn"
for f in "$VR" ansible/roles/deploy-user/files/vps-deploy-stack-gate ansible/roles/deploy-user/templates/sudoers-deploy.j2 \
         ansible/roles/deploy-user/templates/allowed_signers.j2 ansible/roles/host-apply/files/vps-host-apply \
         ansible/roles/deploy-user/templates/release.env.j2 scripts/upgrading-notes.py \
         ansible/roles/deploy-user/files/vps-app-logs ansible/roles/deploy-user/files/vps-app-manage deployd/SHA256SUMS \
         scripts/server/machine-release.py scripts/host/access-widening.py .gitattributes ansible/.gitattributes; do
  from_c5 trust "$f"
  fresh; run
  [[ ! -s "$PLAYLOG" ]] && grep -qF "deploy boundary changed ($f)" "$NOTES" && ok || bad "a change to $f is not held by the list: $(cat "$NOTES")"
done
c5="$ruled"

# Anything but a stable, immutable release of exactly this commit, on Machine's
# main and published by the Release workflow there, asks a person.
from_c5 trust "$VR"
asks_person "no release" "no Machine release tag names"
publish 4 '{"prerelease": true}';      asks_person "a prerelease" "draft or a prerelease"
publish 4 '{"draft": true}';           asks_person "a draft" "draft or a prerelease"
publish 4 '{"immutable": false}';      asks_person "a mutable release" "not immutable"
publish 4 '{"author": {"login": "person", "id": 42, "type": "User"}}'; asks_person "a release made by hand" "not published by a workflow in Machine's repository"
publish 4 "{\"target_commitish\": \"$c4\"}"; asks_person "a release of another commit" "not published for this commit"
publish 4 '{"published_at": null}';    asks_person "a release with no time" "no publication time"
publish 4; ran push "$cn";             asks_person "a release that the Release workflow did not publish" "no record that the Release workflow on Machine's main"
publish 4; rm -f "${RELEASES:?}/$TAG"; asks_person "a tag with no release" "no published release for the tag"
publish 4; git -C "$OFFICIAL" tag -d "$TAG" >/dev/null; asks_person "a deleted tag" "no Machine release tag names"
publish 4; git -C "$OFFICIAL" tag -f "$TAG" "$c4" >/dev/null; asks_person "a moved tag" "no Machine release tag names"
# A commit that is not on Machine's main, whatever repository supplied it.
publish 4; git -C "$OFFICIAL" update-ref refs/heads/main "$c4"; asks_person "a commit off main" "not on Machine's main"
git -C "$OFFICIAL" update-ref refs/heads/main "$cn"

# Too recent: the server waits without an alert, whatever the release says
# about urgency, and never counts that as a failure.
publish 2.9 '{"body": "Auto-apply: yes\nUrgent: yes\n"}'; fresh; run
[[ ! -s "$PLAYLOG" && ! -s "$NOTES" && "$($HA --plan)" == auto ]] && ok || bad "a recent release: plan $($HA --plan), notes $(cat "$NOTES")"
[[ "$($HA --status)" == *"less than 3 days old"* ]] && ok || bad "status for a recent release: $($HA --status)"
# An older version wrote no count of young runs, and its reason keeps every word.
printf '%s\n' "$(cut -d' ' -f1-4 /var/lib/vps-host-apply/release-wait) the release is less than 3 days old" > /tmp/older-wait
cp -p /var/lib/vps-host-apply/release-wait /tmp/newer-wait; cp /tmp/older-wait /var/lib/vps-host-apply/release-wait
[[ "$($HA --status)" == *"the release is less than 3 days old"* ]] && ok || bad "status from an older state file: $($HA --status)"
cp /tmp/newer-wait /var/lib/vps-host-apply/release-wait
run; run; run; run
counted() { [[ "$(cut -d' ' -f3 /var/lib/vps-host-apply/release-wait)" == "$1" ]]; }
[[ ! -s "$PLAYLOG" && ! -s "$NOTES" && "$($HA --plan)" == auto ]] && counted 0 && ok || bad "waiting for one release to be old enough asked a person: $(cat "$NOTES")"
# The same release stays too recent for ever on a server whose clock is wrong,
# so the sixth such run and each later one count, and the tenth asks a person.
run; counted 1 && ok || bad "a sixth run that found the same release too recent was not counted"
run; run; run
[[ ! -s "$NOTES" ]] && ok || bad "a release that stays too recent alerted too early"
run
[[ ! -s "$PLAYLOG" && "$($HA --plan)" == person ]] && grep -q "Host play needs you.*less than 3 days old" <(tr '\n' ' ' < "$NOTES") && ok || bad "a release that stays too recent never asked a person: $(cat "$NOTES")"
# A release that replaces one still too recent does count, so a newer release
# each night still ends in an alert.
fresh; run; counted 0 && ok || bad "a release that is too recent was counted"
newer() { trust "$VR"; echo "# $n" >> "$scaf/$VR"; }  # each one its own commit, even within a second
for n in 1 2 3 4 5; do
  [[ ! -s "$NOTES" ]] && ok || bad "a newer release each night alerted before the fifth replaced one"
  from_c5 newer; publish 1; release_for "$cn" "$r2"; run
  counted "$n" && ok || bad "replaced release $n: $(cat /var/lib/vps-host-apply/release-wait)"
done
[[ ! -s "$PLAYLOG" && "$($HA --plan)" == person ]] && grep -q "Host play needs you" "$NOTES" && ok || bad "a newer release each night never asked a person"
# The same release applies once it is old enough.
publish 1; fresh; run; publish 3.1; run; applied_now && [[ ! -e /var/lib/vps-host-apply/release-wait ]] && ok || bad "a release that had waited did not apply"

# host_apply_release_wait_days, as the last site play wrote it.
waits_days() { # waits_days [DAYS]: without DAYS, the last play was of an older scaffold
  sed -i '/^HOST_APPLY_RELEASE_WAIT_DAYS=/d' /etc/vps-scaffold/host-apply.env
  [[ $# -eq 0 ]] || echo "HOST_APPLY_RELEASE_WAIT_DAYS=$1" >> /etc/vps-scaffold/host-apply.env
}
still_waits() { # still_waits LABEL
  [[ ! -s "$PLAYLOG" && ! -s "$NOTES" && "$($HA --status)" == *"less than 3 days old"* ]] && ok || bad "$1: $($HA --status) $(cat "$NOTES")"
}
# A server whose last play applied a wait of 0 days has it in its inventory too.
g "$repo" checkout -q -B no-wait "$r2"
sed -i 's/^          ansible_user: admin/&\n          host_apply_release_wait_days: 0/' "$repo/ansible/inventory.yml"
settle "no wait"; grep -q 'host_apply_release_wait_days: 0' "$repo/ansible/inventory.yml" && ok || bad "the example inventory did not take the setting"
usual="$r2"; r2="$settled"
waits_days 0; publish 0; fresh; run
applied_now && grep -q '^protect' "$GUARDLOG" && [[ "$(plays)" -eq 2 ]] && ok || bad "a server that waits 0 days did not apply a new release at once, after a check and under the guard: $($HA --status)"
# No other condition goes with the wait.
publish 0 '{"prerelease": true}'; asks_person "a prerelease, with no wait" "draft or a prerelease"
publish 0 '{"immutable": false}'; asks_person "a mutable release, with no wait" "not immutable"
publish 0; ran push "$cn";        asks_person "a release by another workflow, with no wait" "no record that the Release workflow on Machine's main"
waits_days 1; publish 0.9; fresh; run
[[ ! -s "$PLAYLOG" && "$($HA --status)" == *"less than 1 days old"* ]] && ok || bad "a wait of 1 day: $($HA --status)"
publish 1.1; run; applied_now && ok || bad "a wait of 1 day did not end: $($HA --status)"
publish 0
waits_days; fresh; run; still_waits "no setting"
for days in 3 "" none False -1 0.5 00 0x0 "0 days" 31 '{{ 0 }}'; do
  waits_days "$days"; fresh; run; still_waits "a wait of '$days'"
done
# A play that lowered the wait from 14 to 3 days failed and was not recorded.
no_wait="$settled"; g "$repo" checkout -q -B long-wait "$usual"
sed -i 's/^          ansible_user: admin/&\n          host_apply_release_wait_days: 14/' "$repo/ansible/inventory.yml"
settle "a long wait"; r2="$settled"
waits_days 3; publish 5; fresh; run
[[ ! -s "$PLAYLOG" && "$($HA --status)" == *"less than 14 days old"* ]] && ok || bad "a wait lowered to 3 days by a play that was not recorded: $($HA --status) $(cat "$NOTES")"
publish 14.1; run; applied_now && ok || bad "a wait of 14 days did not end: $($HA --status)"
g "$repo" checkout -q no-wait; g "$repo" push -q -f /var/lib/vps-deploy/repo.git HEAD:main
settled="$no_wait"; publish 0
r2="$usual"
# The play that wrote 0 failed and was not recorded, and the inventory of the
# last recorded play has no such setting.
waits_days 0; fresh; run; still_waits "a 0 from a play that was not recorded"
# A 0 that is pushed and not yet applied. The inventory change asks a person,
# and where the applied scaffold does not know the setting, it changes no wait.
waits_days
fresh; release_for "$cn" "$settled"; run
[[ ! -s "$PLAYLOG" && "$($HA --plan)" == person ]] && grep -q "host_apply_release_wait_days may shorten" "$NOTES" && ok || bad "a shorter wait applied without a person: $(cat "$NOTES")"
unaware() { printf 'raise SystemExit(0)\n' > "$scaf/scripts/server/inventory-widening.py"; }
from_c5 unaware; c5="$cn"
pushed() { # the pushed scaffold says 0 as well
  trust "$VR"; mkdir -p "$scaf/ansible/roles/host-apply/defaults"
  echo 'host_apply_release_wait_days: 0' > "$scaf/ansible/roles/host-apply/defaults/main.yml"
}
from_c5 pushed; publish 0; fresh; release_for "$cn" "$settled"; run; still_waits "a pushed 0 that no play has applied"
# That default alone is a change to the deploy boundary.
rm -rf "${RELEASES:?}/$TAG"
defaults() { note "$N5" "$N4" "$N3" "$N2" "$N1"; mkdir -p "$scaf/ansible/roles/host-apply/defaults"; echo 'host_apply_release_wait_days: 0' > "$scaf/ansible/roles/host-apply/defaults/main.yml"; }
from_c5 defaults; asks_person "the role's default" "host-apply/defaults/main.yml"
c5="$ruled"
# A checker from before the setting keeps its own wait.
older() { sed -i 's/"--wait-days"/"--none"/' "$scaf/scripts/server/machine-release.py"; }
waits_days 0; r2="$settled"; from_c5 older; c5="$cn"; from_c5 trust "$VR"; publish 0; fresh; run; still_waits "an older checker"
c5="$ruled"; r2="$usual"; waits_days
g "$repo" checkout -q main; g "$repo" push -q -f /var/lib/vps-deploy/repo.git main:main
from_c5 trust "$VR"

# GitHub's clock says the wait is not over, although this server's does.
publish 4; date -u -d '3 days ago' '+%a, %d %b %Y %H:%M:%S GMT' > "$RELEASES/date"; fresh; run
[[ ! -s "$PLAYLOG" && ! -s "$NOTES" ]] && ok || bad "a server whose clock runs ahead applied early"
# And the other way round: this server's clock says so, and GitHub's does not.
publish 2.9; date -u -d '9 days' '+%a, %d %b %Y %H:%M:%S GMT' > "$RELEASES/date"; fresh; run
[[ ! -s "$PLAYLOG" && ! -s "$NOTES" ]] && ok || bad "a wrong time in GitHub's answer ended the wait early"
publish 4; echo "not a date" > "$RELEASES/date"; fresh; run
[[ ! -s "$PLAYLOG" && ! -s "$NOTES" && "$($HA --status)" == *"could not be checked"* ]] && ok || bad "an answer with no readable time was accepted: $($HA --status)"
rm -f "${RELEASES:?}/date"

# A newer stray tag on the same commit does not hide its release.
publish 4; git -C "$OFFICIAL" tag v2026.01.06 "$cn"; fresh; run
applied_now && ok || bad "a stray newer tag hid an official release: $($HA --status)"
git -C "$OFFICIAL" tag -d v2026.01.06 >/dev/null

# GitHub does not answer: the run asks again four times in all, nothing is
# applied, nobody is told at first, and the next run applies it.
down() { rm -f "${RELEASES:?}/refused"; echo "${1:-always}" > "$RELEASES/down"; }
asked() { wc -c < "$RELEASES/refused" | tr -d ' '; }
down; fresh; run
[[ ! -s "$PLAYLOG" && ! -s "$NOTES" && "$($HA --plan)" == auto ]] && ok || bad "an unreachable GitHub: plan $($HA --plan), notes $(cat "$NOTES")"
[[ "$(asked)" -eq 4 ]] && counted 1 && ok || bad "GitHub was asked $(asked) times in a run: $(cat /var/lib/vps-host-apply/release-wait)"
# A night that is only too recent leaves the count as it is, and five nights
# without an answer ask a person.
rm -f "${RELEASES:?}/down"; publish 1; run; counted 1 && ok || bad "a release that is too recent changed the count of failures"
down; run; run; run
[[ ! -s "$NOTES" ]] && counted 4 && ok || bad "four nights without an answer: $(cat "$NOTES" /var/lib/vps-host-apply/release-wait)"
run; [[ ! -s "$PLAYLOG" ]] && grep -q "Host play needs you.*5 nightly checks have not succeeded" <(tr '\n' ' ' < "$NOTES") && ok || bad "five nights without an answer did not ask a person: $(cat "$NOTES")"
publish 4
# An answer later in the same run applies the release that night.
down 2; fresh; run
applied_now && [[ "$(asked)" -eq 2 && ! -e /var/lib/vps-host-apply/release-wait ]] && ok || bad "an answer to a later request was not used: $(cat "$NOTES")"
# While it waits, no lock is held, and a hold, a deploy or a person's command
# is judged at once.
wait_for() { for _ in $(seq 100); do "$@" && return 0; sleep 0.1; done; return 1; }
waiting() { down; fresh; systemctl start --no-block vps-host-apply.service; wait_for test -s "$RELEASES/refused"; sleep 1; }
ended() { [[ "$(systemctl is-active vps-host-apply.service)" != activating ]]; }
waiting
[[ "$(/usr/local/sbin/vps-site-lock status)" == free ]] && ! ended && ok || bad "the wait held the site-play lock, or did not happen"
flock -n /run/vps-heavy.lock true && ok || bad "the wait held the heavy-operation lock"
touch /etc/vps/host-auto-apply.hold; sleep 6
ended && [[ ! -s "$PLAYLOG" && "$(asked)" -eq 1 && ! -e /var/lib/vps-host-apply/release-wait ]] && ok || bad "a hold during the wait was not honoured at once"
waiting; run --notes-done
applied_now && [[ "$(asked)" -eq 1 && ! -e /var/lib/vps-host-apply/next-run-flags ]] && ok || bad "--notes-done during the wait was not acted on at once"
waiting; old="$cn"; from_c5 trust "$VR" scripts/server/presets.py; publish 4; rm -f "${RELEASES:?}/down"; release_for "$cn" "$r2"; run
applied_now && [[ "$cn" != "$old" ]] || bad "a deploy during the wait"
[[ "$(grep -c "$old" "$GUARDLOG")" -eq 0 ]] && ok || bad "the release from before the wait was applied"
waiting; applied "$cn" "$r2"; sleep 6
ended && [[ ! -s "$PLAYLOG" && ! -s "$NOTES" ]] && ok || bad "a site play during the wait was not noticed"
# A hold, a deploy or a site play that comes while the run waits for the lock.
locked_out() { # locked_out COMMAND...: run it while another job holds the lock
  rm -f "${RELEASES:?}/down"; fresh
  flock /run/vps-heavy.lock sleep 15 &
  sleep 1; systemctl start --no-block vps-host-apply.service
  wait_for systemctl is-active --quiet vps-site-play-lock.service && ! ended && ok || bad "the run did not wait for the lock"
  "$@"; wait $!; for _ in $(seq 20); do ended && break; sleep 1; done
  ended && [[ ! -s "$PLAYLOG" && ! -s "$NOTES" && "$(/usr/local/sbin/vps-site-lock status)" == free ]] \
    && ok || bad "$1 while the run waited for the lock: $(cat "$NOTES" "$PLAYLOG")"
}
from_c5 trust "$VR"; publish 4
locked_out touch /etc/vps/host-auto-apply.hold
locked_out release_for "$c4" "$r2"
locked_out applied "$cn" "$r2"
# A hold that comes during the check run is seen before the real one.
rm -f "${RELEASES:?}/down"; fresh; touch /etc/vps/stub-hold; run; rm -f /etc/vps/stub-hold
[[ "$(plays)" -eq 1 && ! -s "$NOTES" && "$(/usr/local/sbin/vps-site-lock status)" == free ]] && grep -q -- '--check' "$PLAYLOG" && ok \
  || bad "a hold during the check run: $(cat "$NOTES" "$PLAYLOG")"
fresh; flock /run/vps-heavy.lock sleep 5 &
sleep 1; run
applied_now && ok || bad "a run that only waited for the lock did not apply: $(cat "$NOTES")"
# The end of the asking stays where it was, so a deploy does not prolong it.
waiting; from_c5 trust "$VR" scripts/server/presets.py; publish 4; release_for "$cn" "$r2"; run
[[ "$(asked)" -le 4 ]] && ended && counted 1 && ok || bad "a deploy during the wait prolonged the asking: $(asked) requests"
from_c5 trust "$VR"; publish 4; down; fresh; run
rm -f "${RELEASES:?}/down"; run
applied_now && ok || bad "the apply did not follow once GitHub answered"
# --notes-done is a person's own decision and does not ask GitHub.
down; fresh; run --notes-done
applied_now && ok || bad "--notes-done waited for GitHub"
rm -f "${RELEASES:?}/down"

# A waiting fix that is marked urgent says so once, and still waits.
urgent() { trust "$VR"; printf '\nUrgent: yes\n' >> "$scaf/upgrading.d/2026-01-05-note.md"; }
from_c5 urgent; publish 4; down; fresh; run
[[ "$(grep -c 'Urgent host change is waiting' "$NOTES")" -eq 1 ]] && ok || bad "an urgent release that could not be checked was not reported on the first night: $(cat "$NOTES")"
rm -f "${RELEASES:?}/down"; publish 1; fresh; run; run
[[ ! -s "$PLAYLOG" && "$($HA --plan)" == auto ]] && ok || bad "an urgent release was applied before the wait ended"
[[ "$(grep -c 'Urgent host change is waiting' "$NOTES")" -eq 1 ]] && grep -qF -- "sudo vps-host-apply --notes-done" "$NOTES" && ok \
  || bad "an urgent release that waits did not send one alert naming --notes-done: $(cat "$NOTES")"

# A fault in the release checker decides nothing: the server waits, and only
# the checker's own refusal asks a person at once.
faulty() { printf 'raise RuntimeError("x")\n' > "$scaf/scripts/server/machine-release.py"; }
from_c5 faulty; c5="$cn"; from_c5 trust "$VR"; publish 4; fresh; run
[[ ! -s "$PLAYLOG" && ! -s "$NOTES" && "$($HA --plan)" == auto ]] && ok || bad "a fault in the checker was read as an answer: $(cat "$NOTES")"
c5="$ruled"

# An official release does not waive an Auto-apply: no note, or new access.
person_note() { trust "$VR"; note $'## 2026-01-05 — Five\n\nAuto-apply: no — choose the relay' "$N4" "$N3" "$N2" "$N1"; }
from_c5 person_note; publish 4
asks_person "an official release with a person's action" "choose the relay"
grant() { trust "$VR"; printf -- '- name: Let deploy use Docker\n  ansible.builtin.user:\n    name: deploy\n    groups: docker\n' >> "$scaf/ansible/roles/x/tasks/main.yml"; }
from_c5 grant; publish 4
asks_person "an official release that adds access" "adds access (the task 'Let deploy use Docker'"
unreadable() { trust "$VR"; printf 'a: [\n' > "$scaf/ansible/roles/x/tasks/more.yml"; }
from_c5 unreadable; publish 4
asks_person "a change the access rule cannot read" "adds access ("
# Nor does it waive settings that nothing has judged, and neither does a
# --notes-done given for that release. The alert names the file, whether or not
# the release is official.
for days in 4 none; do
  from_c5 trust "$VR"; [[ "$days" == none ]] || publish "$days"
  fresh; release_for "$cn" "$early"; run; run --notes-done
  [[ ! -s "$PLAYLOG" && "$($HA --plan)" == person ]] && grep -qF "ansible/host_vars/myserver.yml" "$NOTES" \
    && ! grep -q "official Machine release" "$NOTES" && ok || bad "settings nothing has judged, release $days: $(cat "$PLAYLOG" "$NOTES")"
done
# Nor does it stand in for a known commit of the server repo.
for record in unknown missing empty; do
  from_c5 trust "$VR"; publish 4
  fresh; unrecorded "$record"; run
  [[ ! -s "$PLAYLOG" && "$($HA --plan)" == person ]] && grep -q "could not be confirmed as the one in its commit" "$NOTES" && ok \
    || bad "an official release applied with a $record record: $(cat "$PLAYLOG" "$NOTES")"
done
fresh; run; applied_now && ok || bad "the same release did not apply with a known record: $(cat "$NOTES")"
# --notes-done approves the release it was given for, and no other. A run
# already under way does not read the flag, so it can outlast that release.
from_c5 person_note; publish 4; fresh
mkdir -p /var/lib/vps-host-apply
printf 'retry=0 notes_done=1 release=%s\n' "$(readlink -f /opt/deploy)" > /var/lib/vps-host-apply/next-run-flags
from_c5 grant; publish 4; release_for "$cn" "$r2"; systemctl start vps-host-apply.service
[[ ! -s "$PLAYLOG" && ! -e /var/lib/vps-host-apply/next-run-flags ]] && grep -q "Host play needs you" "$NOTES" && ok \
  || bad "a --notes-done given for another release approved this one: $(cat "$PLAYLOG")"
fresh; mkdir -p /var/lib/vps-host-apply
printf 'retry=0 notes_done=1 release=%s\n' "$(readlink -f /opt/deploy)" > /var/lib/vps-host-apply/next-run-flags
systemctl start vps-host-apply.service
applied_now && ok || bad "a --notes-done given for this release was not used"

# An applied scaffold without the release checker asks a person.
git -C "$scaf" reset -q --hard "$c5"; git -C "$scaf" rm -q scripts/server/machine-release.py; bare="$(commit "$scaf" "no checker")"
trust "$VR"; cn="$(commit "$scaf" "after it")"; git -C "$scaf" push -q -f /var/lib/vps-deploy/scaffold.git main
fresh; applied "$bare" "$r2"; run
[[ ! -s "$PLAYLOG" ]] && grep -q "no rule for judging a release" "$NOTES" && ok || bad "a scaffold without the checker applied a trust-file change: $(cat "$NOTES" "$PLAYLOG")"
kill "$api_pid" 2>/dev/null || true

# An ordinary change with a classified note still applies by itself, with no
# question to GitHub, and a silent host change is still caught.
ordinary() { echo "# ordinary" >> "$scaf/ansible/roles/x/tasks/main.yml"; note "$N5" "$N4" "$N3" "$N2" "$N1"; }
from_c5 ordinary; fresh; run
applied_now && ok || bad "an ordinary change with a classified note should apply by itself: $($HA --plan)"
silent() { echo "# silent" >> "$scaf/ansible/roles/x/tasks/main.yml"; }
from_c5 silent; fresh
[[ "$($HA --plan)" == person ]] && ok || bad "a silent host change applied itself: $($HA --plan)"

# --- The first site play ---------------------------------------------------------
# vps-release's stand-in prints the release in /etc/vps/stub-release, as prepare
# does, and refuses when there is none.
if [[ -f /usr/local/sbin/vps-release ]]; then cp -p /usr/local/sbin/vps-release /usr/local/sbin/vps-release.real; fi
cat > /usr/local/sbin/vps-release <<'EOF'
#!/bin/bash
[[ "$1" == prepare ]] || exit 2
cat /etc/vps/stub-release 2>/dev/null || { echo "vps-release: no trusted signature" >&2; exit 1; }
EOF
chmod 0755 /usr/local/sbin/vps-release
git -C "$scaf" reset -q --hard "$c3"
g "$repo" checkout -q -B first "$r2"
new_server() { # new_server [SERVER COMMIT]: bootstrapped and prepared, with no site play yet
  reset; rm -f /etc/vps/stub-* /run/vps-host-apply-first-run
  systemctl reset-failed vps-host-apply.service >/dev/null 2>&1 || true
  release_for "$c3" "${1:-$r2}"; readlink -f /opt/deploy > /etc/vps/stub-release; rm -f /opt/deploy
  rm -f /var/lib/vps-site-applied /var/lib/vps-site-applied-repo
  echo VERIFY_SIGNATURE=1 > /etc/vps-scaffold/release.env
}
by="admin"
first() { said="$(SUDO_USER="$by" "$HA" --first-run "$@" 2>&1)"; }
follow() { rc=0; seen="$(timeout 60 "$HA" --follow 2>&1)" || rc=$?; }
state_is() { [[ "$("$HA" --first-run-state)" == "$1" ]]; }
playing() { [[ "$(plays)" -ge 1 ]]; }
not_started() { # not_started NAME: the last start was refused, and nothing ran
  sleep 0.5
  [[ ! -s "$PLAYLOG" && ! -e /run/vps-host-apply-first-run ]] && ok || bad "$1: a play was started: $said"
}

# F1. It runs once, under the guard, with no check run, and only names and the
#     recap reach the follower. The start does not wait for the play.
new_server; state_is none && ok || bad "a new server: $("$HA" --first-run-state)"
follow; [[ $rc -eq 3 ]] && ok || bad "there was nothing to follow, exit $rc"
touch /etc/vps/stub-wait
first && [[ "$said" == *"attempt 1"* ]] && ok || bad "the first play did not start: $said"
wait_for playing && state_is running && ok || bad "the first play is not running"
# F2. A second start joins it, and a follower that is killed changes nothing.
first && [[ "$said" == *"already running"* && "$(plays)" -eq 1 ]] && ok || bad "a second start did not join: $said"
timeout 3 "$HA" --follow >/dev/null 2>&1 || true
state_is running && [[ "$(plays)" -eq 1 ]] && ok || bad "the play ended with its follower"
( sleep 3; rm -f /etc/vps/stub-wait ) &
follow
[[ $rc -eq 0 && "$seen" == *"PLAY RECAP"*"myserver : ok=1"*"finished"*"$r2"*"$c3"* ]] && ok || bad "following to the end, exit $rc: $seen"
[[ "$(grep -c '^PLAY RECAP' <<<"$seen")" -eq 1 ]] && ok || bad "the recap is not shown once: $seen"
journal_has s3cret && bad "a line of an error reached the journal" || ok
[[ "$seen" == *"tasks have already started"* ]] && ok || bad "a late follower was not told where the play is: $seen"
if grep -qE 's3cret|ok: \[|=> \{|A task with a long name' <<<"$seen"; then bad "task output reached the follower: $seen"; else ok; fi
follow; [[ $rc -eq 0 && "$(grep -c '^PLAY RECAP' <<<"$seen")" -eq 1 ]] && ok || bad "a finished play is not followed with its recap, exit $rc: $seen"
[[ "$(cat /var/lib/vps-site-applied)" == "$c3" && "$(cat /var/lib/vps-site-applied-repo)" == "$r2" ]] && state_is finished && ok || bad "the finished play is not recorded"
[[ "$(plays)" -eq 1 ]] && grep -q -- '-e trim_apply=true .*/site-first-run.yml' "$PLAYLOG" && ! grep -q -- --check "$PLAYLOG" && ok || bad "not one real run of site-first-run.yml: $(cat "$PLAYLOG")"
grep -q '^NAMES ansible.posix.profile_tasks,first_run_names .*/scaffold/ansible/roles/host-apply/callback_plugins$' "$PLAYLOG" && ok || bad "the first play did not write its names: $(cat "$PLAYLOG")"
grep -qx 'LIMITS MemoryHigh=268435456 MemoryMax=536870912 MemorySwapMax=67108864 OOMScoreAdjust=500' "$PLAYLOG" && ok || bad "the first play ran without its memory limits: $(grep '^LIMITS' "$PLAYLOG")"
[[ "$(grep -c '^protect --label the first site play --' "$GUARDLOG")" -eq 1 ]] && ok || bad "the first play ran without the access guard"
[[ "$(/usr/local/sbin/vps-site-lock status)" == free ]] && ok || bad "the first play left the lock"
if grep -qE 'needs you|failed' "$NOTES"; then bad "a first play that finished sent an alert: $(cat "$NOTES")"; else ok; fi
: > "$PLAYLOG"; first && bad "a second first play was accepted" || not_started "after it finished"
first --retry && bad "a finished first play was retried" || not_started "a retry after it finished"
ln -sfn "$(cat /etc/vps/stub-release)" /opt/deploy
[[ "$("$HA" --plan)" == current ]] && ok || bad "the nightly plan after the first play: $("$HA" --plan)"
# A follower that is there from the start is shown each name as it comes.
new_server; touch /etc/vps/stub-wait; first
( sleep 4; rm -f /etc/vps/stub-wait ) &
timeout 60 "$HA" --follow > /tmp/test-host-apply-follow 2>&1 || true
grep -qx 'TASK \[demo task\]' /tmp/test-host-apply-follow || grep -q 'tasks have already started' /tmp/test-host-apply-follow && ok || bad "no task names: $(cat /tmp/test-host-apply-follow)"
rm -f /tmp/test-host-apply-follow

new_server; touch /etc/vps/stub-control; first; follow
[[ $rc -eq 0 ]] && ! LC_ALL=C grep -q '[^[:print:]]' <<<"$seen" && ok || bad "control characters reached the follower, exit $rc: $(cat -v <<<"$seen")"
follow; ! LC_ALL=C grep -q '[^[:print:]]' <<<"$seen" && ok || bad "control characters in a finished play: $(cat -v <<<"$seen")"

# F3. Who may start it, and from what state.
new_server; echo "FAIL ssh-root-refused: the running sshd did not refuse root" > /etc/vps/stub-sign-in
first && bad "it started while the running sshd admits root" || not_started "the sign-in check fails"
[[ "$said" == *"did not refuse root"*"Run the preparation again"* || "$said" == *"Run the preparation again"*"did not refuse root"* ]] && state_is none && ok || bad "the refusal does not say why: $said"
rm -f /etc/vps/stub-sign-in; first && ok || bad "it did not start once the check passed: $said"
follow
for host in "" "a b" "*"; do
  new_server; sed -i "s/^HOST_APPLY_INVENTORY_HOST=.*/HOST_APPLY_INVENTORY_HOST=$host/" /etc/vps-scaffold/host-apply.env
  first && bad "it started for the inventory host '$host'" || not_started "the inventory host '$host'"
done
sed -i 's/^HOST_APPLY_INVENTORY_HOST=.*/HOST_APPLY_INVENTORY_HOST=myserver/' /etc/vps-scaffold/host-apply.env
for by in "" deploy root nobody; do new_server; first && bad "'$by' started it" || not_started "started by '$by'"; done
new_server; echo HOST_APPLY_RESTRICTED=false >> /etc/vps-scaffold/host-apply.env; by=deploy
first && ok || bad "an unrestricted deploy account could not start it: $said"
follow
sed -i '/^HOST_APPLY_RESTRICTED=/d' /etc/vps-scaffold/host-apply.env; by="admin"
for v in "" VERIFY_SIGNATURE=0; do
  new_server; echo "$v" > /etc/vps-scaffold/release.env
  first && bad "it started without signature checks ('$v')" || not_started "no signature checks"
done
new_server; first --retry && bad "a retry started with nothing to retry" || not_started "nothing to retry"
for record in "" "garbage" "1 succeeded - - - x" "0 running - - - x" "1 running - - /etc/shadow x"; do
  new_server; mkdir -p /var/lib/vps-host-apply; printf '%s\n' "$record" > /var/lib/vps-host-apply/first-run
  state_is unknown && ok || bad "the record '$record' reads as $("$HA" --first-run-state)"
  first --retry && bad "it started with the record '$record'" || not_started "the record '$record'"
  [[ "$said" == *"systemctl status"* ]] && ok || bad "nothing says what to check: $said"
done
follow; [[ $rc -eq 3 && "$seen" == *"cannot be known"* ]] && ok || bad "following an unknown state, exit $rc: $seen"
# Nothing from a record that cannot be read is shown, nor the names of the play before it.
new_server; mkdir -p /var/lib/vps-host-apply
printf '7 running - - /etc/passwd s3cret\e[2J\n' > /var/lib/vps-host-apply/first-run
echo "TASK [an older play]" > /var/lib/vps-host-apply/first-run.names
follow; [[ $rc -eq 3 && "$seen" != *"attempt 7"* && "$seen" != *s3cret* && "$seen" != *"older play"* && "$seen" != *already* ]] && ok || bad "an unreadable record was shown, exit $rc: $seen"
printf '3 failed - - - a \e[2Jreason\r\n' > /var/lib/vps-host-apply/first-run
follow; [[ $rc -eq 1 && "$seen" == *"a "*"reason"* ]] && ! LC_ALL=C grep -q '[^[:print:]]' <<<"$seen" && ok || bad "a reason with control characters: $(cat -v <<<"$seen")"
for f in vps-site-applied vps-site-applied-repo; do
  new_server; echo unknown > "/var/lib/$f"
  first && bad "it started beside an unreadable $f" || not_started "an unreadable $f"
done
new_server; mkdir -p /var/lib/vps-host-apply
printf '1 succeeded %s %s - \n' "$r2" "$c3" > /var/lib/vps-host-apply/first-run
state_is unknown && ok || bad "a success with no applied commits reads as $("$HA" --first-run-state)"

# F4. A failure is shown as one, by name only, and nothing tries again by itself.
new_server; echo "roles : fail here" > /etc/vps/stub-fail; first; follow
[[ $rc -eq 1 && "$seen" == *"failed at TASK [roles : fail here]"*"--first-run --retry"* && "$seen" != *s3cret* ]] && ok || bad "a failure, exit $rc: $seen"
state_is failed && ok || bad "a failure reads as $("$HA" --first-run-state)"
[[ "$(systemctl show -p Result --value vps-host-apply.service)" != success ]] && ok || bad "the service of a failed play succeeded"
rm -f /etc/vps/stub-fail; : > "$PLAYLOG"
first && bad "a failed play started again unasked" || not_started "after a failure"
[[ "$said" == *"--retry"* ]] && ok || bad "a refusal does not name --retry: $said"
ln -sfn "$(cat /etc/vps/stub-release)" /opt/deploy; run; run --notes-done
[[ ! -s "$PLAYLOG" && "$("$HA" --plan)" == person ]] && ok || bad "the nightly run took over a failed first play"
rm -f /opt/deploy
first --retry && [[ "$said" == *"attempt 2"* ]] && ok || bad "a retry was refused: $said"
follow
[[ $rc -eq 0 ]] && state_is finished && ok || bad "a retry, exit $rc: $seen"
# A play that failed after it recorded its commits has not finished, and no
# nightly run may take those commits as applied.
new_server; touch /etc/vps/stub-fail-late; first; follow
[[ $rc -eq 1 && ! -e /var/lib/vps-site-applied && ! -e /var/lib/vps-site-applied-repo ]] && state_is failed && ok || bad "a late failure, exit $rc: $seen"
# A person's own site play afterwards settles it.
applied "$c3" "$r2"; state_is finished && ok || bad "a later play by hand reads as $("$HA" --first-run-state)"
# A play that ends well and records nothing has not finished.
new_server; touch /etc/vps/stub-norecord; first; follow
[[ $rc -eq 1 ]] && state_is failed && ok || bad "a play that recorded nothing, exit $rc: $seen"
new_server; touch /etc/vps/stub-guard-revert; first; follow
[[ $rc -eq 1 && "$seen" == *"access guard"* ]] && state_is failed && ok || bad "a reverted play, exit $rc: $seen"
new_server; touch /etc/vps/stub-guard-noarm; first; follow
[[ $rc -eq 1 && ! -s "$PLAYLOG" ]] && state_is failed && ok || bad "the guard was not armed, exit $rc: $seen"

# F5. A run that is killed reads as interrupted, never as running or finished,
#     and a retry takes back the lock it left.
new_server; touch /etc/vps/stub-wait; first; wait_for playing || bad "no play to kill"
applied "$c3" "$r2"
systemctl kill -s KILL vps-host-apply.service
wait_for state_is interrupted && ok || bad "a killed run reads as $("$HA" --first-run-state)"
follow; [[ $rc -eq 1 && "$seen" == *"did not finish"* ]] && ok || bad "following a killed run, exit $rc: $seen"
[[ "$(/usr/local/sbin/vps-site-lock status)" == "held by vps-host-apply"* ]] && ok || bad "the killed run left no lock, so the retry below proves nothing about one"
ln -sfn "$(cat /etc/vps/stub-release)" /opt/deploy
[[ "$("$HA" --plan)" == person ]] && ok || bad "an interrupted first play counts as applied: $("$HA" --plan)"
rm -f /opt/deploy /etc/vps/stub-wait
first && bad "an interrupted play started again unasked" || ok
first --retry || bad "a retry after a kill was refused: $said"
follow
[[ $rc -eq 0 ]] && state_is finished && ok || bad "a retry after a kill, exit $rc: $seen"

# Somebody else's lock is not the first run's to release.
new_server
other="$(/usr/local/sbin/vps-site-lock acquire --owner "Configure server as admin (provision-0123456789abcdef)")"
first; follow
[[ $rc -eq 1 && ! -s "$PLAYLOG" && "$(/usr/local/sbin/vps-site-lock status)" == "held by Configure server"* ]] && ok || bad "another play's lock, exit $rc, now $(/usr/local/sbin/vps-site-lock status): $seen"
/usr/local/sbin/vps-site-lock release --token "${other#acquired }" >/dev/null

# needrestart leaves the units of a play alone, and only those. It matches each
# service's name against the patterns, as here.
exempt() { perl -e 'our %nrconf; do $ARGV[0]; die "unreadable: $@" if $@ or !%nrconf; exit(!grep { $ARGV[1] =~ /$_/ } keys %{$nrconf{override_rc}})' "$HERE/needrestart-vps-host-apply.conf" "$1.service"; }
for u in vps-host-apply vps-host-apply-run vps-host-apply-check vps-site-play-lock; do exempt "$u" && ok || bad "needrestart would restart $u"; done
for u in ssh docker vps-heartbeat x-vps-site-play-lock; do exempt "$u" && bad "needrestart would leave $u alone" || ok; done

# F6. Root takes only what vps-release verified, with the committed settings.
new_server; rm -f /etc/vps/stub-release; first; follow
[[ $rc -eq 1 && "$seen" == *"could not fetch, verify"* && ! -s "$PLAYLOG" ]] && ok || bad "an unverified commit, exit $rc: $seen"
new_server; cp -a "$(cat /etc/vps/stub-release)" /opt/test-elsewhere; echo /opt/test-elsewhere > /etc/vps/stub-release; first; follow
[[ $rc -eq 1 && ! -s "$PLAYLOG" ]] && journal_has "/opt/test-elsewhere is not a root-owned release" && ok || bad "a release from elsewhere, exit $rc: $seen"
rm -rf /opt/test-elsewhere
new_server; chown nobody "$(cat /etc/vps/stub-release)"; first; follow
[[ $rc -eq 1 && ! -s "$PLAYLOG" ]] && ok || bad "a release that root does not own, exit $rc: $seen"
for f in ansible/inventory.yml secrets/host/vars.env.sops; do
  new_server; echo '# added' >> "$(cat /etc/vps/stub-release)/$f"; first; follow
  [[ $rc -eq 1 && "$seen" == *"$f in the exported release is not"* && ! -s "$PLAYLOG" ]] && ok || bad "a changed $f, exit $rc: $seen"
done
mkdir -p "$repo/ansible/host_vars"; echo 'x: 1' > "$repo/ansible/host_vars/myserver.yml"; settle "a setting nothing judges"
new_server "$settled"; first; follow
[[ $rc -eq 1 && "$seen" == *"check-inventory.sh"*host_vars* && ! -s "$PLAYLOG" ]] && ok || bad "an inventory that fails its check, exit $rc: $seen"
g "$repo" rm -rqf ansible/host_vars ansible/inventory.yml; settle "no inventory"
new_server "$settled"; first; follow
[[ $rc -eq 1 && "$seen" == *"no ansible/inventory.yml"* && ! -s "$PLAYLOG" ]] && ok || bad "no inventory, exit $rc: $seen"

# F7. Only the start that was asked for runs it: not an old request, not one for
#     another attempt, and not the timer.
for request in old other; do
  new_server; mkdir -p /var/lib/vps-host-apply
  echo '2 running - - - ' > /var/lib/vps-host-apply/first-run
  echo 2 > /run/vps-host-apply-first-run
  if [[ $request == old ]]; then touch -d '10 minutes ago' /run/vps-host-apply-first-run; else echo 1 > /run/vps-host-apply-first-run; fi
  systemctl start vps-host-apply.service || true
  [[ ! -s "$PLAYLOG" ]] && state_is interrupted && ok || bad "an $request request ran a play"
done
new_server; run; [[ ! -s "$PLAYLOG" ]] && state_is none && ok || bad "the timer started a first play"
rm -rf /var/lib/vps-host-apply

echo "vps-host-apply tests: $pass passed, $fail failed"
[[ $fail -eq 0 ]]
