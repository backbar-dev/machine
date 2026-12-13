#!/usr/bin/env bash
# test-image-verify-pin.sh -- image verification pins a new server's host
# keys, and refuses to carry on when a key is not pinned.
#
# Runs ansible/tasks/image-verify-pin-host-keys.yml (and the check it
# includes) against throwaway keys and a throwaway known_hosts, for an
# inventory host that does not set ansible_connection. Nothing connects to
# the host: every task is delegated to localhost. Before 2026-12-07 the pin's
# condition read ansible_connection under delegation, saw "local" and skipped
# every key, which on a new address meant trust on first use.
# Needs ansible-playbook and ssh-keygen.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
fails=0
ok_()  { printf 'ok: %s\n' "$*"; }
bad()  { printf 'FAIL: %s\n' "$*" >&2; fails=$((fails + 1)); }

for t in ed25519 ecdsa; do ssh-keygen -q -t "$t" -N '' -C '' -f "$work/new_$t"; done
ssh-keygen -q -t ed25519 -N '' -C '' -f "$work/old_ed25519"
key() { awk '{ print $1" "$2 }' "$work/$1.pub"; }

cat > "$work/inv" <<INV
fresh ansible_host=192.0.2.10
onbox ansible_host=192.0.2.11 ansible_connection=local
INV

# play <host> <tasks file> <known_hosts>: run one task file for one host.
play() {
  cat > "$work/play.yml" <<PLAY
- hosts: $1
  gather_facts: false
  vars:
    image_verify_known_hosts: $3
    image_verify_pin_keys:
      - "$(key new_ed25519)"
      - "$(key new_ecdsa)"
  tasks:
    - ansible.builtin.include_tasks: $here/ansible/tasks/$2
PLAY
  ANSIBLE_LOCALHOST_WARNING=false ANSIBLE_INVENTORY_UNPARSED_WARNING=false \
    ansible-playbook -i "$work/inv" "$work/play.yml" > "$work/out" 2>&1
}
pinned() {  # pinned <known_hosts> <name> <key name>
  ssh-keygen -F "$2" -f "$1" 2>/dev/null | grep -q " $(key "$3" | cut -d' ' -f2)\$"
}

# 1. No ansible_connection: both keys are pinned under the address and the
#    inventory name, and the image's old key of the same type is replaced.
kh="$work/kh1"
printf '192.0.2.10 %s\n' "$(key old_ed25519)" > "$kh"
if play fresh image-verify-pin-host-keys.yml "$kh"; then
  all=1
  for n in 192.0.2.10 fresh; do for k in new_ed25519 new_ecdsa; do pinned "$kh" "$n" "$k" || all=0; done; done
  if ((all)); then
    ok_ "keys are pinned when the inventory does not set ansible_connection"
  else
    bad "keys are pinned when the inventory does not set ansible_connection"; cat "$work/out" >&2
  fi
  if pinned "$kh" 192.0.2.10 old_ed25519; then
    bad "the image's old key of the same type is replaced"
  else
    ok_ "the image's old key of the same type is replaced"
  fi
else
  bad "the pin play runs"; cat "$work/out" >&2
fi

# 2. Run twice: nothing changes the second time.
if play fresh image-verify-pin-host-keys.yml "$kh" && grep -q 'changed=0' "$work/out"; then
  ok_ "a second run changes nothing"
else
  bad "a second run changes nothing"; cat "$work/out" >&2
fi

# 3. A key that is not pinned stops the play, whatever the reason.
kh="$work/kh3"
printf '192.0.2.10 %s\nfresh %s\n' "$(key new_ed25519)" "$(key new_ed25519)" > "$kh"
if play fresh image-verify-check-host-keys.yml "$kh"; then
  bad "a missing pin fails the play"; cat "$work/out" >&2
elif grep -q 'host key is not pinned' "$work/out"; then
  ok_ "a missing pin fails the play, naming the key"
else
  bad "a missing pin fails the play, naming the key"; cat "$work/out" >&2
fi

# 4. A play run on the box itself (-c local) pins nothing and checks nothing.
kh="$work/kh4"
: > "$kh"
if play onbox image-verify-pin-host-keys.yml "$kh" && [[ ! -s "$kh" ]]; then
  ok_ "an on-box play leaves known_hosts alone"
else
  bad "an on-box play leaves known_hosts alone"; cat "$work/out" >&2
fi

# 5. image-verify.yml uses this file, so the play cannot drift from the test.
if grep -q 'include_tasks: tasks/image-verify-pin-host-keys.yml' "$here/ansible/image-verify.yml"; then
  ok_ "image-verify.yml pins through the tested task file"
else
  bad "image-verify.yml pins through the tested task file"
fi
if grep -nE '^[[:space:]]*-?[[:space:]]*ansible_connection[[:space:]]*\|' "$here/ansible/image-verify.yml" "$here"/ansible/tasks/image-verify-*.yml; then
  bad "no condition reads a bare ansible_connection under delegation"
else
  ok_ "no condition reads a bare ansible_connection under delegation"
fi

if ((fails == 0)); then
  echo "all image verification pin checks passed"
else
  echo "$fails check(s) failed" >&2
  exit 1
fi
