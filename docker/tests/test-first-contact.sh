#!/usr/bin/env bash
# The first contact with a server (scripts/server/first-contact.py), with the
# real ssh and a real sshd on this computer:
#
#   bash docker/tests/test-first-contact.sh
#
# Ansible refuses a server whose SSH host key is not in known_hosts. So
# provision.sh and restore.sh record the key once, before anything else
# connects, show its fingerprint, and refuse a changed key. Every connection
# after that is made here as Ansible makes it, with no setting that accepts a
# new key. Needs sshd, ssh, ssh-keyscan and PyYAML. No server and no network.
# ok and bad always succeed, so 'test && ok || bad' cannot run both.
# shellcheck disable=SC2015
set -euo pipefail

here="$(cd "$(dirname "$0")/../.." && pwd)"
failures=0
ok() { echo "ok: $1"; }
bad() { echo "FAIL: $1"; failures=$((failures + 1)); }
sshd="$(PATH="$PATH:/usr/sbin:/sbin" command -v sshd)" || { echo "sshd is not installed" >&2; exit 1; }

work="$(mktemp -d)"
sshd_pid=""
stop_sshd() { [[ -z "$sshd_pid" ]] || { kill "$sshd_pid" && wait "$sshd_pid"; } 2>/dev/null || true; sshd_pid=""; }
trap 'stop_sshd; rm -rf "$work"' EXIT
[[ "$(id -u)" != 0 ]] || install -d -m 0755 /run/sshd
port="$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')"
serve() {  # serve KEYDIR — sshd with that server's host keys
  stop_sshd
  mkdir -p "$work/$1"
  for t in ed25519 ecdsa; do
    [[ -f "$work/$1/$t" ]] || ssh-keygen -q -t "$t" -N '' -C "$1" -f "$work/$1/$t"
  done
  printf 'ListenAddress 127.0.0.1\nPort %s\nHostKey %s\nHostKey %s\nPidFile none\n' \
    "$port" "$work/$1/ed25519" "$work/$1/ecdsa" > "$work/$1/sshd_config"
  # A newer sshd stops answering an address after a few refused sign-ins.
  ! "$sshd" -T -f "$work/$1/sshd_config" -o PerSourcePenalties=no > /dev/null 2>&1 \
    || echo 'PerSourcePenalties no' >> "$work/$1/sshd_config"
  "$sshd" -D -f "$work/$1/sshd_config" 2> "$work/$1/log" &
  sshd_pid=$!
  for _ in {1..50}; do
    ! (exec 3<> "/dev/tcp/127.0.0.1/$port") 2>/dev/null || return 0
    sleep 0.1
  done
  cat "$work/$1/log" >&2; exit 1
}
fp() { ssh-keygen -lf "$work/$1/ed25519.pub" | cut -d' ' -f2; }

# ssh reads the account's own home, not $HOME, so its known_hosts file is named
# in a configuration file. Nothing there accepts a new host key.
known="$work/laptop/known_hosts"
printf 'Host 127.0.0.1\n  Port %s\n  UserKnownHostsFile %s\n' "$port" "$known" > "$work/ssh_config"
mkdir "$work/bin"
printf '#!/bin/sh\nexec %s -F %s "$@"\n' "$(command -v ssh)" "$work/ssh_config" > "$work/bin/ssh"
chmod +x "$work/bin/ssh"
export PATH="$work/bin:$PATH"
contact() { rc=0; out="$(python3 -I "$here/scripts/server/first-contact.py" "$@" 127.0.0.1 2>&1)" || rc=$?; }
# As Ansible connects. sshd refuses the sign-in, which is after the host key.
connects() { [[ "$(ssh -o BatchMode=yes -o ControlPath=none root@127.0.0.1 true 2>&1 || true)" == *"Permission denied"* ]]; }

serve one
if connects; then bad "a server whose key is not recorded is refused"; else ok "a server whose key is not recorded is refused"; fi
contact
[[ $rc == 0 && "$out" == *"on first contact"*"$(fp one)"* ]] && ok "the first contact records the key and shows its fingerprint" || bad "the first contact (rc $rc): $out"
[[ "$(wc -l < "$known")" -eq 2 && -z "$(find "$known" -perm -040)" ]] && ok "every key of the server is recorded, in a file of the person's own" || bad "known_hosts: $(cat "$known")"
connects && ok "a connection that accepts no new key is made after it" || bad "a connection after the first contact"
before="$(cat "$known")"
contact
[[ $rc == 0 && "$out" == *"presents the SSH host key that"*"$(fp one)"* && "$(cat "$known")" == "$before" ]] \
  && ok "a repeat knows the server and changes nothing" || bad "a repeat (rc $rc): $out"

serve two
contact
[[ $rc == 1 && "$out" == *"$(fp one)"*"now presents"*"$(fp two)"*"ssh-keygen -R '[127.0.0.1]:$port' -f $known"* && "$(cat "$known")" == "$before" ]] \
  && ok "a changed key is refused with both fingerprints, and nothing is removed" || bad "a changed key (rc $rc): $out"
ssh-keygen -R "[127.0.0.1]:$port" -f "$known" > /dev/null 2>&1
contact --port "$port"
[[ $rc == 0 && "$out" == *"on first contact"*"$(fp two)"* ]] && connects && ok "once a person removes the old key, the new one is recorded" || bad "after the old key is removed (rc $rc): $out"

# A key that a person accepted by hand counts, and so does a HostKeyAlias.
printf '  HostKeyAlias clinic\n' >> "$work/ssh_config"
printf 'clinic %s' "$(cut -d' ' -f1,2 "$work/two/ed25519.pub")" > "$known"   # no newline at the end
contact
[[ $rc == 0 && "$out" == *"presents the SSH host key that"* ]] && connects && ok "a key recorded by hand, under the name that ssh uses, is kept" || bad "a key recorded by hand (rc $rc): $out"
printf 'other.example %s' "$(cut -d' ' -f1,2 "$work/one/ed25519.pub")" > "$known"
contact
[[ $rc == 0 && "$(wc -l < "$known")" -eq 3 ]] && connects && ok "a new key goes on a line of its own" || bad "a file without a last newline (rc $rc): $(cat "$known")"
# Any bytes in the file are kept, and a file that cannot be used is named.
printf 'caf\351.example %s\n' "$(cut -d' ' -f1,2 "$work/one/ed25519.pub")" > "$known"
contact
[[ $rc == 0 && "$(LC_ALL=C grep -c "$(printf 'caf\351')" "$known")" -eq 1 ]] && connects && ok "a known_hosts file that is not UTF-8 is read, and kept" || bad "a file that is not UTF-8 (rc $rc): $out"
if [[ "$(id -u)" != 0 ]]; then
  : > "$known"; chmod 0400 "$known"; contact
  [[ $rc == 2 && "$out" == *"cannot be recorded in $known (Permission denied)"* ]] && ok "a read-only file is named" || bad "a read-only file (rc $rc): $out"
  chmod 0000 "$known"; contact
  [[ $rc == 2 && "$out" == *"$known cannot be read (Permission denied)"* ]] && ok "an unreadable file is named" || bad "an unreadable file (rc $rc): $out"
  chmod 0600 "$known"
fi
# A path with a space, before the file is there, and an alias that has a name
# of its own in the same file.
cp "$work/ssh_config" "$work/ssh_config.first"
printf 'Host 127.0.0.1\n  Port %s\n  UserKnownHostsFile "%s"\nHost clinic\n  HostName 127.0.0.1\n  Port %s\n  HostKeyAlias clinic\n  UserKnownHostsFile "%s"\n' \
  "$port" "$work/lap top/known_hosts" "$port" "$work/lap top/known_hosts" > "$work/ssh_config"
rc=0; out="$(python3 -I "$here/scripts/server/first-contact.py" 127.0.0.1 clinic 2>&1)" || rc=$?
[[ $rc == 0 && ! -e "$work/lap" && "$(cut -d' ' -f1 "$work/lap top/known_hosts" | sort -u | tr '\n' ' ')" == "[127.0.0.1]:$port clinic " ]] \
  && connects && ok "a path with a space is used whole, and an alias gets its own entry" || bad "a path with a space (rc $rc): $out"
cp "$work/ssh_config.first" "$work/ssh_config"

# ssh reaches a server through another host, which ssh-keyscan cannot do: it is
# not asked, because another server could answer, no key is recorded, and a
# person is told how. Once the key is recorded, the run goes on.
cat > "$work/proxy.py" <<PY
import os, socket, threading
s = socket.create_connection(("127.0.0.1", $port))
def up():
    while (d := os.read(0, 65536)):
        s.sendall(d)
threading.Thread(target=up, daemon=True).start()
while (d := s.recv(65536)):
    os.write(1, d)
PY
printf '  ProxyCommand python3 %s\n' "$work/proxy.py" >> "$work/ssh_config"
: > "$known"
contact
[[ $rc == 2 && "$out" == *"through another host (ProxyJump or ProxyCommand)"*"run ssh -p $port root@127.0.0.1"* && ! -s "$known" ]] && ! connects \
  && ok "behind a proxy nothing is recorded unseen, and a person is told what to do" || bad "a proxy (rc $rc): $out"
printf 'clinic %s\n' "$(cut -d' ' -f1,2 "$work/two/ed25519.pub")" > "$known"
contact
[[ $rc == 0 && "$out" == *"$(fp two)"*"ssh compares the two when it connects"* ]] && connects && ok "a key that the person accepted is enough" || bad "a proxy, a recorded key (rc $rc): $out"
cp "$work/ssh_config.first" "$work/ssh_config"
: > "$known"
stop_sshd
contact
[[ $rc == 2 && "$out" == *"got no SSH host key from 127.0.0.1"* ]] && ok "a server that does not answer is named" || bad "no answer (rc $rc): $out"

# restore.sh and provision.sh make the first contact before the first play and
# before every other connection. No script removes a recorded key by itself, and
# the test boxes do not accept a new key without a word, which hid this once.
for s in restore provision; do
  awk '/^ *#/ { next } /first_contact "/ { seen = NR } /deploy_reachable|ans_as_root|preflight_run|remote_test|smoke --/ { if (!seen) exit 1 } END { exit !seen }' \
    "$here/scripts/server/$s.sh" && ok "$s.sh makes the first contact before it connects" || bad "$s.sh connects before the first contact"
done
! grep -nE '^[^#]*ssh-keygen -R' "$here"/scripts/server/*.sh "$here"/scripts/server/lib/*.sh && ok "no script removes a recorded key" || bad "a script removes a recorded key"
! grep -rnE '^[^#]*accept-new' "$here/scripts/server" && ok "no connection accepts a key that the first contact did not record" || bad "a script accepts a new key"
! grep -rnE '^ *StrictHostKeyChecking (accept-new|no)' "$here/scripts/drillbox" && ok "no test box's ssh_config accepts a new key" || bad "a test box's ssh_config accepts a new key"

((failures == 0)) || { echo "$failures check(s) failed"; exit 1; }
echo "All first contact checks passed."
