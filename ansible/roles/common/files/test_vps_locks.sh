#!/usr/bin/env bash
# shellcheck disable=SC2015  # ok() cannot fail, so A && ok || bad is if-then-else here
# Tests that lock files belong to root and can be opened only by root, with an
# ordinary account and a real systemd: the CI runner, as root. It installs a
# helper and units, so run it only on a throwaway machine. Skips (exit 0) where
# there is no systemd or no root.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROLES="$(cd "$HERE/../.." && pwd)"
if [[ "$(id -u)" -ne 0 ]]; then
  if command -v sudo >/dev/null && sudo -n true 2>/dev/null; then exec sudo bash "$0" "$@"; fi
  echo "test_vps_locks: skipped (needs root)"; exit 0
fi
if [[ ! -d /run/systemd/system ]]; then echo "test_vps_locks: skipped (no systemd)"; exit 0; fi

CONF=/etc/tmpfiles.d/vps-locks.conf L=/run/vps-heavy.lock H=/usr/local/sbin/vps-heavy-lock UNIT=vps-locks-test.service
pass=0; fail=0
ok() { pass=$((pass + 1)); }
bad() { fail=$((fail + 1)); echo "FAIL: $*"; }
clean() {
  systemctl stop "$UNIT" >/dev/null 2>&1 || true
  systemctl reset-failed "$UNIT" >/dev/null 2>&1 || true
  rm -rf "/run/systemd/system/$UNIT" "$CONF" /run/vps-locks-test /usr/local/bin/vps-locks-test-notify "${locks[@]}"
  systemctl daemon-reload
}
mapfile -t locks < <(awk '$1 == "f" { print $2 }' "$HERE/vps-locks.conf")
[[ ${#locks[@]} -ge 7 ]] && ok || bad "the list names only ${#locks[@]} files"
trap clean EXIT
clean
mkdir -p /etc/tmpfiles.d /run/vps-locks-test
install -m 0755 "$ROLES/host-apply/files/vps-heavy-lock" "$H"
cat > "/run/systemd/system/$UNIT" <<EOF
[Service]
Type=oneshot
ExecCondition=+$H hold-for %n --owner "the test unit" --wait 1 --max-seconds 60 --on-timeout skip
ExecStart=/bin/sh -c 'stat -c "%%a %%U:%%G" $L > /run/vps-locks-test/seen'
EOF
systemctl daemon-reload
ordinary() { setpriv --reuid=65534 --regid=65534 --clear-groups "$@"; }
state() { stat -c '%a %U:%G %i' "$1"; }

# An ordinary account can take a lock file that everyone may read. This shows
# that the test can tell the difference.
(umask 022; : > "$L")
ordinary flock -n "$L" true && ok || bad "the ordinary account could not take a file that everyone may read"
rm -f "$L"
install -m 0644 "$HERE/vps-locks.conf" "$CONF"

# A unit is the first to use the lock.
systemctl start "$UNIT"
[[ "$(cat /run/vps-locks-test/seen)" == "600 root:root" ]] && ok || bad "a unit made the lock file as $(cat /run/vps-locks-test/seen)"

# A file that is there is corrected and not replaced, also while it is held.
chmod 0666 "$L"; chown 65534:65534 "$L"; before="$(stat -c %i "$L")"
flock "$L" sleep 6 & holder=$!
sleep 0.5
systemd-tmpfiles --create "$CONF"
[[ "$(state "$L")" == "600 root:root $before" ]] && ok || bad "the held file is $(state "$L"), and was $before"
rc=0; $H run --owner "test" --wait 1 -- true 2>/dev/null || rc=$?
[[ $rc -eq 75 ]] && ok || bad "a lock that was held during the change is no longer held (rc $rc)"
wait "$holder"
$H run --owner "test" --wait 5 -- true && ok || bad "the lock could not be taken once it was free"

# No ordinary account opens any of them.
systemd-tmpfiles --create "$CONF"
for f in "${locks[@]}"; do
  [[ "$(state "$f")" == "600 root:root "* ]] && ok || bad "$f is $(state "$f")"
  if ordinary flock -n "$f" true 2>/dev/null || ordinary flock -n -s "$f" true 2>/dev/null; then bad "an ordinary account took $f"; else ok; fi
done

# Anything but a regular file is refused, and what a link points to stays as it is.
: > /run/vps-locks-test/other; chmod 0644 /run/vps-locks-test/other
for odd in "ln -s /run/vps-locks-test/other" mkfifo mkdir; do
  rm -rf "$L"; $odd "$L"
  rc=0; $H run --owner "test" --wait 1 -- touch /run/vps-locks-test/ran 2>/dev/null || rc=$?
  [[ $rc -eq 255 && ! -e /run/vps-locks-test/ran ]] && ok || bad "$odd: the command ran, or ended with $rc"
done
[[ "$(stat -c %a /run/vps-locks-test/other)" == 644 ]] && ok || bad "the file behind a link was changed"
# In a unit that is a failure, which alerts, and not a skipped run.
rm -f /run/vps-locks-test/seen
rc=0; systemctl start "$UNIT" 2>/dev/null || rc=$?
[[ $rc -ne 0 && ! -e /run/vps-locks-test/seen && "$(systemctl show -p ActiveState --value "$UNIT")" == failed ]] && ok || bad "a unit with an odd lock file ended with $rc, $(systemctl show -p ActiveState --value "$UNIT")"

# A restore that did not finish still sends its alert when the lock is odd.
rm -rf /run/vps-deploy.lock; mkdir /run/vps-deploy.lock; mkdir /run/vps-locks-test/records; touch /run/vps-locks-test/records/photos
printf '#!/bin/sh\necho sent >>/run/vps-locks-test/sent\n' > /usr/local/bin/vps-locks-test-notify
chmod 0755 /usr/local/bin/vps-locks-test-notify
rc=0; VPS_RESTORE_RECORDS=/run/vps-locks-test/records VPS_RESTORE_GATE_TOLD=/run/vps-locks-test/told VPS_RESTORE_GATE_NOTIFY=/usr/local/bin/vps-locks-test-notify \
  bash "$ROLES/deploy-user/files/vps-restore-gate" --alert 2>/dev/null || rc=$?
[[ $rc -eq 75 && -s /run/vps-locks-test/sent ]] && ok || bad "the gate with an odd lock file ended with $rc and sent no alert"

# Each lock that a role uses is in the list, and whoever opens one prepares it.
while IFS=: read -r file path; do
  printf '%s\n' "${locks[@]}" | grep -qxF "$path" && ok || bad "$path in $file is not in vps-locks.conf"
  grep -qE 'tmpfiles\.d/vps-locks\.conf|O_NOFOLLOW' "$file" && ok || bad "$file uses $path and does not prepare it"
done < <(grep -rnoE '/run/(lock/)?[A-Za-z0-9_-]+\.lock\b' "$ROLES" --include='*' --exclude='test*' --exclude='vps-locks.conf' --exclude='defaults' | sed -E 's/^([^:]+):[0-9]+:/\1:/' | sort -u)

echo "lock file tests: $pass passed, $fail failed"
[[ $fail -eq 0 ]]
