#!/usr/bin/env bash
# test-image-verify-pin.sh -- image verification pins a new server's host
# keys (trusting them before the server switches to them, then dropping the
# image's), and refuses to carry on when a key is not pinned.
#
# Runs ansible/tasks/image-verify-pin-host-keys.yml (and the check it
# includes) against throwaway keys and a throwaway known_hosts, for an
# inventory host that does not set ansible_connection. Nothing connects to
# the host: every task is delegated to localhost. Before 2026-12-07 the pin's
# condition read ansible_connection under delegation, saw "local" and skipped
# every key, which on a new address meant trust on first use.
# Cases 6 to 8 leave image_verify_known_hosts unset, as provision.sh does, and
# check that the pin goes to the file the laptop's SSH settings name: on
# 15 December 2026 a trial's ssh_config named its own UserKnownHostsFile, the
# pin went to ~/.ssh/known_hosts, and the play lost the server when it
# switched keys. Those cases run with HOME in the scratch directory, so no
# run can touch the real ~/.ssh/known_hosts.
# Needs ansible-playbook, ssh and ssh-keygen.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
fails=0
ok_()  { printf 'ok: %s\n' "$*"; }
bad()  { printf 'FAIL: %s\n' "$*" >&2; fails=$((fails + 1)); }

for t in ed25519 ecdsa; do ssh-keygen -q -t "$t" -N '' -C '' -f "$work/new_$t"; done
for k in old other; do ssh-keygen -q -t ed25519 -N '' -C '' -f "$work/${k}_ed25519"; done
key() { awk '{ print $1" "$2 }' "$work/$1.pub"; }

mkdir -p "$work/home/.ssh" "$work/bin"
cat > "$work/ssh_config" <<CFG
Host 192.0.2.12 192.0.2.13
  UserKnownHostsFile $work/configured_known_hosts $work/second_known_hosts
Host 192.0.2.14
  UserKnownHostsFile /dev/null
Host 192.0.2.15
  UserKnownHostsFile $work/wrong_known_hosts
Host 192.0.2.17 192.0.2.18
  UserKnownHostsFile "$work/with space/known_hosts"
Host 192.0.2.19
  UserKnownHostsFile $work/address_known_hosts
Host ownfile ownname
  HostName 192.0.2.19
Host elsewhere
  HostName 192.0.2.20
Host otherport
  HostName 192.0.2.19
  Port 2222
Host ownfile elsewhere otherport
  UserKnownHostsFile $work/alias_known_hosts
Host ownname
  UserKnownHostsFile $work/address_known_hosts
  HostKeyAlias its-own-name
CFG
# The trial's form: an ssh on PATH that adds -F.
printf '#!/bin/sh\nexec %s -F %s "$@"\n' "$(command -v ssh)" "$work/ssh_config" > "$work/bin/ssh"
chmod +x "$work/bin/ssh"

cat > "$work/inv" <<INV
fresh ansible_host=192.0.2.10
onbox ansible_host=192.0.2.11 ansible_connection=local
viaargs ansible_host=192.0.2.12 ansible_ssh_common_args='-F $work/ssh_config'
viapath ansible_host=192.0.2.13
nofile ansible_host=192.0.2.14 ansible_ssh_common_args='-F $work/ssh_config'
wrongfile ansible_host=192.0.2.15 ansible_ssh_common_args='-F $work/ssh_config'
onetoken ansible_host=192.0.2.16 ansible_ssh_common_args='-oUserKnownHostsFile=$work/onetoken_known_hosts'
spaced ansible_host=192.0.2.17 ansible_ssh_common_args='-F $work/ssh_config'
ownfile ansible_host=192.0.2.19
ownname ansible_host=192.0.2.19
elsewhere ansible_host=192.0.2.19
otherport ansible_host=192.0.2.19
offport ansible_host=192.0.2.18 ansible_port=2222 ansible_ssh_common_args='-F $work/ssh_config'
INV

# play <host> <tasks file> <known_hosts> [phase] [ansible-playbook args...]:
# run one task file for one host. A known_hosts of "-" leaves
# image_verify_known_hosts unset.
play() {
  local host="$1" file="$2" kh="$3" phase="${4:-retire}" khvar=""
  shift 3; (($#)) && shift
  [[ "$kh" == - ]] || khvar="image_verify_known_hosts: $kh"
  cat > "$work/play.yml" <<PLAY
- hosts: $host
  gather_facts: false
  vars:
    $khvar
    image_verify_pin_phase: $phase
    image_verify_pin_keys:
      - "$(key new_ed25519)"
      - "$(key new_ecdsa)"
  tasks:
    - ansible.builtin.include_tasks: $here/ansible/tasks/$file
PLAY
  ANSIBLE_LOCALHOST_WARNING=false ANSIBLE_INVENTORY_UNPARSED_WARNING=false \
    ansible-playbook -i "$work/inv" "$work/play.yml" "$@" > "$work/out" 2>&1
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

# 2a. Before the switch (trust), the new keys are added and the image's key
#     is kept, so the server is trusted whichever set it presents; a second
#     trust changes nothing, and retire then drops the image's key.
kh="$work/kh2a"
printf '192.0.2.10 %s\n' "$(key old_ed25519)" > "$kh"
if play fresh image-verify-pin-host-keys.yml "$kh" trust \
   && pinned "$kh" 192.0.2.10 old_ed25519 && pinned "$kh" 192.0.2.10 new_ed25519 && pinned "$kh" fresh new_ecdsa; then
  ok_ "trust keeps the image's key and adds the new ones"
else
  bad "trust keeps the image's key and adds the new ones"; cat "$work/out" >&2
fi
if ssh-keygen -F 192.0.2.10 -f "$kh" >/dev/null && play fresh image-verify-pin-host-keys.yml "$kh" trust && grep -q 'changed=0' "$work/out"; then
  ok_ "a second trust changes nothing"
else
  bad "a second trust changes nothing"; cat "$work/out" >&2
fi
if play fresh image-verify-pin-host-keys.yml "$kh" retire \
   && ! pinned "$kh" 192.0.2.10 old_ed25519 && pinned "$kh" 192.0.2.10 new_ed25519; then
  ok_ "retire then drops the image's key"
else
  bad "retire then drops the image's key"; cat "$work/out" >&2
fi

# 2b. retire drops the image's key in a hashed entry too, and a line that
#     also names another host keeps the key for that host.
kh="$work/kh2b"
printf '192.0.2.10,other.example %s\n' "$(key old_ed25519)" > "$kh"
ssh-keygen -q -H -f "$kh" 2>/dev/null; rm -f "$kh.old"
printf 'fresh %s\nkeep.example,fresh %s\n' "$(key old_ed25519)" "$(key old_ed25519)" >> "$kh"
if play fresh image-verify-pin-host-keys.yml "$kh" retire \
   && ! pinned "$kh" 192.0.2.10 old_ed25519 && ! pinned "$kh" fresh old_ed25519 \
   && pinned "$kh" other.example old_ed25519 && pinned "$kh" keep.example old_ed25519; then
  ok_ "retire drops hashed entries and keeps the key for other hosts"
else
  bad "retire drops hashed entries and keeps the key for other hosts"; cat "$work/out" "$kh" >&2
fi

# 2c. The trial of 2026-12-14: root reached the task delegated to this
#     laptop, and where Python could not name the local user the local
#     connection made its temporary directory in root's home. The tasks set
#     an absolute temporary directory, so root, as a play variable or an
#     extra variable, cannot move it.
mkdir -p "$work/nouser"
printf 'import getpass\ndef _no_user():\n    raise OSError("no user")\ngetpass.getuser = _no_user\n' > "$work/nouser/sitecustomize.py"
kh="$work/kh2c"
: > "$kh"
if PYTHONPATH="$work/nouser" play fresh image-verify-pin-host-keys.yml "$kh" trust -e ansible_user=root \
   && pinned "$kh" fresh new_ed25519; then
  ok_ "the pin runs when root reaches the laptop's tasks and Python cannot name the user"
else
  bad "the pin runs when root reaches the laptop's tasks and Python cannot name the user"; cat "$work/out" >&2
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

# 6. With image_verify_known_hosts unset, the keys go to the first file of
#    the UserKnownHostsFile that SSH reads for the server, here through an
#    ssh_config given in ansible_ssh_common_args, and the default
#    ~/.ssh/known_hosts is left alone. The play's first connection recorded
#    the image's key in that file, so each case starts with it there.
printf '192.0.2.12 %s\n' "$(key old_ed25519)" > "$work/configured_known_hosts"
if HOME="$work/home" play viaargs image-verify-pin-host-keys.yml - trust \
   && pinned "$work/configured_known_hosts" 192.0.2.12 new_ed25519 \
   && pinned "$work/configured_known_hosts" viaargs new_ecdsa \
   && [[ ! -e "$work/second_known_hosts" && ! -e "$work/home/.ssh/known_hosts" ]]; then
  ok_ "the pin goes to the known_hosts named by the ssh_config in the SSH options"
else
  bad "the pin goes to the known_hosts named by the ssh_config in the SSH options"; cat "$work/out" >&2
fi

# 7. The same through an ssh on PATH that adds -F, as in the trial.
printf '192.0.2.13 %s\n' "$(key old_ed25519)" > "$work/configured_known_hosts"
if PATH="$work/bin:$PATH" HOME="$work/home" play viapath image-verify-pin-host-keys.yml - trust \
   && pinned "$work/configured_known_hosts" 192.0.2.13 new_ed25519 \
   && [[ ! -e "$work/home/.ssh/known_hosts" ]]; then
  ok_ "the pin goes to the known_hosts named by an ssh wrapper's -F"
else
  bad "the pin goes to the known_hosts named by an ssh wrapper's -F"; cat "$work/out" >&2
fi

# 8. SSH that reads no known_hosts for the server stops the play, and
#    nothing is pinned anywhere.
if HOME="$work/home" play nofile image-verify-pin-host-keys.yml - trust; then
  bad "a connection that reads no known_hosts stops the pin"; cat "$work/out" >&2
elif grep -q 'could not say which known_hosts file' "$work/out" && [[ ! -e "$work/home/.ssh/known_hosts" ]]; then
  ok_ "a connection that reads no known_hosts stops the pin"
else
  bad "a connection that reads no known_hosts stops the pin"; cat "$work/out" >&2
fi

# 9. A resolved file that holds no key for the server is the wrong file
#    (the play's own connection would have recorded the image's key in the
#    right one), so the play stops before trust: nothing is pinned, the file
#    is left as it was, and the message names the file and the host.
printf 'other.example %s\n' "$(key old_ed25519)" > "$work/wrong_known_hosts"
cp "$work/wrong_known_hosts" "$work/wrong_before"
if HOME="$work/home" play wrongfile image-verify-pin-host-keys.yml - trust; then
  bad "a resolved file without the server's key is refused before the switch"; cat "$work/out" >&2
elif grep -q "wrong_known_hosts as the known_hosts file for 192.0.2.15, but that file holds no key for 192.0.2.15" "$work/out" \
     && ! grep -q 'TASK \[Pin the new host keys in' "$work/out" \
     && cmp -s "$work/wrong_known_hosts" "$work/wrong_before" && [[ ! -e "$work/home/.ssh/known_hosts" ]]; then
  ok_ "a resolved file without the server's key is refused before the switch"
else
  bad "a resolved file without the server's key is refused before the switch"; cat "$work/out" >&2
fi

# 10. An SSH option given as one token that starts with "-" is passed on as
#     a value, not refused as an option.
printf '192.0.2.16 %s\n' "$(key old_ed25519)" > "$work/onetoken_known_hosts"
if HOME="$work/home" play onetoken image-verify-pin-host-keys.yml - trust \
   && pinned "$work/onetoken_known_hosts" 192.0.2.16 new_ed25519; then
  ok_ "a single-token -o option reaches SSH"
else
  bad "a single-token -o option reaches SSH"; cat "$work/out" >&2
fi

# 11. A known_hosts path with a space in it, which ssh -G prints unquoted,
#     is found whole.
mkdir -p "$work/with space"
printf '192.0.2.17 %s\n' "$(key old_ed25519)" > "$work/with space/known_hosts"
if HOME="$work/home" play spaced image-verify-pin-host-keys.yml - trust \
   && pinned "$work/with space/known_hosts" 192.0.2.17 new_ed25519 && [[ ! -e "$work/with" ]]; then
  ok_ "a known_hosts path with a space is found whole"
else
  bad "a known_hosts path with a space is found whole"; cat "$work/out" >&2
fi

# 12. Off port 22, SSH looks the server up as [address]:port, and the keys
#     are pinned under that name too.
printf '[192.0.2.18]:2222 %s\n' "$(key old_ed25519)" > "$work/with space/known_hosts"
if HOME="$work/home" play offport image-verify-pin-host-keys.yml - retire \
   && pinned "$work/with space/known_hosts" '[192.0.2.18]:2222' new_ed25519 \
   && ! pinned "$work/with space/known_hosts" '[192.0.2.18]:2222' old_ed25519; then
  ok_ "off port 22 the keys are pinned under [address]:port"
else
  bad "off port 22 the keys are pinned under [address]:port"; cat "$work/out" >&2
fi

# 13. The inventory name is the server's alias in the ssh_config. When SSH
#     reads another file or lookup name for the alias, and holds the image's
#     key there, the keys are pinned there too.
address="$work/address_known_hosts" alias="$work/alias_known_hosts"
alias_play() {  # alias_play <host> <phase>
  PATH="$work/bin:$PATH" HOME="$work/home" play "$1" image-verify-pin-host-keys.yml - "$2"
}
for host in ownfile ownname; do
  printf '192.0.2.19 %s\nits-own-name %s\n' "$(key old_ed25519)" "$(key old_ed25519)" > "$address"
  # A comment that is not UTF-8.
  printf '# caf\351\n192.0.2.19 %s\n' "$(key old_ed25519)" > "$alias"
  if [[ "$host" == ownfile ]]; then file="$alias" name=192.0.2.19; else file="$address" name=its-own-name; fi
  # Another server has the same lookup name.
  printf '%s %s\n' "$name" "$(key other_ed25519)" >> "$file"
  if alias_play "$host" trust && pinned "$file" "$name" old_ed25519 && pinned "$file" "$name" new_ed25519 \
     && alias_play "$host" retire && ! pinned "$file" "$name" old_ed25519 && pinned "$file" "$name" new_ecdsa \
     && pinned "$file" "$name" other_ed25519 && LC_ALL=C grep -q $'caf\351' "$alias" \
     && pinned "$address" 192.0.2.19 new_ed25519 && ! pinned "$address" 192.0.2.19 old_ed25519; then
    ok_ "$host: the keys are pinned where SSH looks for the alias too"
  else
    bad "$host: the keys are pinned where SSH looks for the alias too"; cat "$work/out" "$address" "$alias" >&2
  fi
done
# An alias of another address or port, with no key recorded, or with only the
# keys of another server (behind a jump host, say), is left alone.
for host in elsewhere otherport ownfile jump; do
  printf '192.0.2.19 %s\n' "$(key old_ed25519)" > "$address"
  printf '192.0.2.20,[192.0.2.19]:2222 %s\n' "$(key old_ed25519)" > "$alias"
  if [[ "$host" == jump ]]; then host=ownfile; printf '192.0.2.19 %s\n' "$(key other_ed25519)" > "$alias"; fi
  cp "$alias" "$work/alias_before"
  if alias_play "$host" retire && pinned "$address" 192.0.2.19 new_ed25519 && cmp -s "$alias" "$work/alias_before"; then
    ok_ "$host: an alias of another server, or without a key, is left alone"
  else
    bad "$host: an alias of another server, or without a key, is left alone"; cat "$work/out" "$alias" >&2
  fi
done

# 5. image-verify.yml uses this file, so the play cannot drift from the test.
if grep -q 'include_tasks: tasks/image-verify-pin-host-keys.yml' "$here/ansible/image-verify.yml"; then
  ok_ "image-verify.yml pins through the tested task file"
else
  bad "image-verify.yml pins through the tested task file"
fi
# The trust phase comes before the server switches keys, the retire after it.
if awk '/image_verify_pin_phase: trust/ {t=NR} /vps-image-verify", identity/ {i=NR} /image_verify_pin_phase: retire/ {r=NR}
        END { exit !(t && i && r && t < i && i < r) }' "$here/ansible/image-verify.yml"; then
  ok_ "image-verify.yml trusts the new keys before the switch and retires the old ones after it"
else
  bad "image-verify.yml trusts the new keys before the switch and retires the old ones after it"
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
