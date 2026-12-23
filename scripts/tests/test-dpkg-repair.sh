#!/usr/bin/env bash
# Test of ansible/roles/common/tasks/dpkg-repair.yml, which finishes a package
# step that was cut off before a first site play upgrades the packages. It kills
# a real dpkg while it configures a package of its own, checks that apt then
# refuses to work, and has Ansible run the role's tasks. It needs root, dpkg-deb
# and Ansible, and it removes the package again, so run it only on a throwaway
# machine:
#   bash scripts/tests/test-dpkg-repair.sh
set -euo pipefail
here="$(cd "$(dirname "$0")/../.." && pwd)"
ansible="$(command -v ansible-playbook)" || { echo "test-dpkg-repair: no ansible-playbook" >&2; exit 1; }
if [[ "$(id -u)" -ne 0 ]]; then exec sudo env PATH="$PATH" HOME="$HOME" bash "$0" "$@"; fi
fail() { echo "FAIL: $*" >&2; exit 1; }
work="$(mktemp -d)"
P=backbar-dpkg-test Q=backbar-dpkg-test-two
clean() { rm -f /run/$P.wait; dpkg --purge --force-all "$P" "$Q" >/dev/null 2>&1 || true; rm -rf "$work"; }
trap clean EXIT

package() { # package NAME POSTINST
  mkdir -p "$work/$1/DEBIAN"
  printf 'Package: %s\nVersion: 1\nArchitecture: all\nMaintainer: Test <test@example.org>\nDescription: a test\n' "$1" > "$work/$1/DEBIAN/control"
  printf '#!/bin/sh\n%s\n' "$2" > "$work/$1/DEBIAN/postinst"; chmod 0755 "$work/$1/DEBIAN/postinst"
  dpkg-deb --root-owner-group -b "$work/$1" "$work/$1.deb" >/dev/null
}
package "$P" "touch /run/$P.started; while [ -e /run/$P.wait ]; do sleep 0.2; done"
package "$Q" "exit 0"
playbook() {
  printf -- '- hosts: localhost\n  connection: local\n  gather_facts: false\n  tasks:\n    - ansible.builtin.include_role: { name: common, tasks_from: dpkg-repair.yml }\n' > "$work/play.yml"
  ANSIBLE_ROLES_PATH="$here/ansible/roles" ANSIBLE_NOCOLOR=1 ANSIBLE_HOME="$work/ansible" ANSIBLE_REMOTE_TEMP="$work/ansible/tmp" \
    "$ansible" -i localhost, "$work/play.yml" > "$work/play.log" 2>&1
}
play() { playbook || { cat "$work/play.log"; fail "the repair failed"; }; }
status() { dpkg-query -W -f '${db:Status-Status}' "$1" 2>/dev/null || true; }

play
grep -q 'changed=0 ' "$work/play.log" || { cat "$work/play.log"; fail "it changed a server with nothing to repair"; }
echo "ok: nothing is done where no package step was interrupted"

touch "/run/$P.wait"; rm -f "/run/$P.started"
setsid dpkg -i "$work/$P.deb" >/dev/null 2>&1 &
pid=$!
for _ in $(seq 100); do [[ ! -e /run/$P.started ]] || break; sleep 0.1; done
[[ -e /run/$P.started ]] || fail "the package was not being configured"
kill -KILL -- "-$pid"; wait "$pid" 2>/dev/null || true
rm -f "/run/$P.wait"
[[ "$(status "$P")" == half-configured ]] || fail "dpkg was not interrupted ($(status "$P"))"
! apt-get install -y -qq "$work/$Q.deb" > "$work/apt.log" 2>&1 || fail "apt still worked, so this proves nothing"
grep -q 'dpkg --configure -a' "$work/apt.log" || { cat "$work/apt.log"; fail "apt refused for another reason"; }
echo "ok: apt refuses to work after a dpkg that was killed"
play
[[ "$(status "$P")" == installed ]] || fail "the interrupted package is $(status "$P")"
apt-get install -y -qq "$work/$Q.deb" > "$work/apt.log" 2>&1 || { cat "$work/apt.log"; fail "apt still refuses"; }
[[ "$(status "$Q")" == installed ]] || fail "the next package is $(status "$Q")"
echo "ok: the first site play repairs it, and apt works again"

# A package job that is still running looks interrupted, and has the lock.
dpkg --purge "$P" "$Q" >/dev/null
touch "/run/$P.wait"; rm -f "/run/$P.started"
dpkg -i "$work/$P.deb" >/dev/null 2>&1 &
pid=$!
for _ in $(seq 100); do [[ ! -e /run/$P.started ]] || break; sleep 0.1; done
[[ -n "$(dpkg --audit)" ]] || fail "a running package job does not look interrupted, so this proves nothing"
rc=0; dpkg --configure -a >"$work/busy.log" 2>&1 || rc=$?
if [[ $rc -eq 0 ]] || ! grep -q 'lock was locked by another process' "$work/busy.log"; then cat "$work/busy.log"; fail "dpkg's lock is not held"; fi
( sleep 25; rm -f "/run/$P.wait" ) &
play
wait "$pid" || fail "the running package job failed"
grep -q 'FAILED - RETRYING: .*Configure the packages' "$work/play.log" || { cat "$work/play.log"; fail "the play did not wait for the package job"; }
[[ "$(status "$P")" == installed ]] || fail "the package is $(status "$P") after the wait"
echo "ok: the play waits for a package job that is running"

# A package that cannot be configured is an error at once.
dpkg --purge "$P" >/dev/null
package "$P" "exit 1"
! dpkg -i "$work/$P.deb" >/dev/null 2>&1 || fail "the broken package was installed"
began=$SECONDS
! playbook || fail "a package that cannot be configured passed"
(( SECONDS - began < 60 )) || fail "the play waited $((SECONDS - began)) seconds for a package that cannot be configured"
echo "ok: a package that cannot be configured fails without a wait"

python3 - "$here/ansible/roles/common/tasks/main.yml" <<'PY' || fail "the repair does not come before the upgrade"
import sys, yaml
tasks = yaml.safe_load(open(sys.argv[1]))
at = {t["name"]: i for i, t in enumerate(tasks)}
repair, upgrade = "Finish a package step that was interrupted", "Upgrade all packages to latest safe versions"
sys.exit(not (at[repair] < at[upgrade] and tasks[at[repair]]["when"] == tasks[at[upgrade]]["when"]))
PY
echo "all dpkg repair checks passed"
