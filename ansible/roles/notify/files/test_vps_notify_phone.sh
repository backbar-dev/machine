#!/usr/bin/env bash
# shellcheck disable=SC2015,SC2016  # ok never fails; the stubs expand their own variables
# Tests for NTFY_PHONE_TITLES: vps-notify saves each alert's title for the
# ntfy.sh topic, and vps-notify-retry sends it. Needs GNU coreutils; every
# program that reaches out is a stub.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
fails=0
ok() { echo "ok   $*"; }
bad() { echo "FAIL $*"; fails=$((fails + 1)); }
check() { if [[ "$2" == "$3" ]]; then ok "$1"; else bad "$1: expected '$3', found '$2'"; fi; }

mkdir "$TMP/bin"
cat > "$TMP/bin/curl" <<'STUB'
#!/bin/bash
url="${*: -1}"
body=""; prev=""
for a in "$@"; do
  if [[ "$prev" == --data-binary ]]; then body="$a"; [[ "$a" != @- ]] || body="$(cat)"; fi
  if [[ "$prev" == -H ]]; then printf '%s\n' "$a" >> "$TMP/headers.$$"; fi
  prev="$a"
done
case "$url" in
  *ntfy.sh*)
    where=phone; rc="${PHONE_RC:-0}"; [[ -z "${PHONE_SLOW:-}" ]] || sleep "$PHONE_SLOW"
    # As curl's -w does: the status, or 000 with curl's own exit status.
    if [[ -n "${PHONE_BREAKS:-}" ]]; then printf 200; rc=refused
    elif [[ -n "${BAD_TITLE:-}" ]] && grep -q "^Title:.*$BAD_TITLE" "$TMP/headers.$$"; then printf 500; rc=refused
    elif [[ "$rc" != 0 ]]; then printf 000; elif [[ -n "${PHONE_CODE:-}" ]]; then printf '%s' "$PHONE_CODE"; rc=refused; else printf 200; fi ;;
  *) where=own; rc="${OWN_RC:-0}" ;;
esac
echo "$where" >> "$TMP/tried"
if [[ "$rc" == 0 ]]; then
  mv "$TMP/headers.$$" "$TMP/$where.headers"; printf '%s' "$body" > "$TMP/$where.body"; echo x >> "$TMP/$where.count"
fi
rm -f "$TMP/headers.$$"
[[ -z "${PHONE_BREAKS:-}" || "$where" != phone ]] || exit 18
[[ "$rc" == refused ]] || exit "$rc"
STUB
cat > "$TMP/bin/logger" <<'STUB'
#!/bin/bash
if [[ "$1" == -S ]]; then cat >> "$TMP/journal"; else echo "$*" >> "$TMP/log"; fi
STUB
printf '#!/bin/bash\necho "$*" >> "$TMP/systemctl"\n' > "$TMP/bin/systemctl"
printf '#!/bin/bash\n[[ "${1:-}" == -s ]] && echo clinic || echo clinic.example.org\n' > "$TMP/bin/hostname"
cat > "$TMP/bin/systemd-run" <<'STUB'
#!/bin/bash
echo "$*" >> "$TMP/systemd-run"
[[ -z "${NO_SYSTEMD:-}" ]] || exit 1
while [[ "$1" == --* ]]; do shift; done
exec "$@"
STUB
chmod +x "$TMP/bin/"*
export TMP PATH="$TMP/bin:$PATH" VPS_NOTIFY_CONF="$TMP/conf" VPS_NOTIFY_SPOOL="$TMP/spool" VPS_NOTIFY_RETRY="$HERE/vps-notify-retry"
printf 'NTFY_URL=http://127.0.0.1/alerts\nNTFY_TOKEN=tk_secret\nNTFY_FALLBACK_URL=https://ntfy.sh/topic\nNTFY_PHONE_TITLES=1\n' > "$TMP/conf"

reset() { rm -rf "$TMP/spool" "$TMP"/{own,phone}.* "$TMP"/{tried,journal,log,systemctl,systemd-run}; : > "$TMP/tried"; : > "$TMP/log"; }
send() { bash "$HERE/vps-notify" "$@"; }
retry() { bash "$HERE/vps-notify-retry"; }
count() { if [[ -f "$TMP/$1.count" ]]; then wc -l < "$TMP/$1.count" | tr -d ' '; else echo 0; fi; }
saved() { find "$TMP/spool/phone" -type f | wc -l | tr -d ' '; }

reset; send "Backup FAILED" "secret detail"
check "the caller speaks only to the server's own ntfy" "$(cat "$TMP/tried")" own
check "the job that sends the title starts without waiting" "$(cat "$TMP/systemctl")" "start --no-block vps-notify-retry.service"
check "the journal holds the full alert" "$(cat "$TMP/journal")" $'Backup FAILED\nsecret detail'
retry; retry
check "the phone gets one message" "$(count phone)" 1
check "its title is the hostname and the title" "$(grep Title: "$TMP/phone.headers")" "Title: [clinic.example.org] Backup FAILED"
check "its text is the command that shows the alert" "$(cat "$TMP/phone.body")" \
  "The full alert is on the server. To read it, run: ssh clinic sudo journalctl -t vps-notify -n 50"
if grep -Eq 'secret|127\.0\.0\.1|Authorization' "$TMP/phone.headers" "$TMP/phone.body"; then bad "the phone got more than the title"; else ok "no detail, token or address reaches the phone"; fi

reset; OWN_RC=7 send "Disk full" "secret detail"
OWN_RC=7 retry; OWN_RC=7 retry; retry; retry
check "with the server's own ntfy down, the phone still gets one message" "$(count phone)" 1
check "the full alert goes to the server's own ntfy later" "$(cat "$TMP/own.body")" "secret detail"
check "and only once" "$(count own)" 1

reset; PHONE_RC=28 send "Unit failed" "detail" && ok "a dead ntfy.sh does not fail the caller"
PHONE_RC=28 retry
check "a title that ntfy.sh did not take is kept" "$(saved)" 1
grep -q 'HTTP status 000.*Unit failed' "$TMP/log" && ok "the journal says that ntfy.sh did not take it" || bad "no log line: $(cat "$TMP/log")"
touch -d '1 hour ago' "$TMP"/spool/phone/*; retry
[[ "$(cat "$TMP/phone.body")" == "The server made this alert at "*" UTC. The full alert"* ]] && ok "a late title says when the alert was made" || bad "a late title: $(cat "$TMP/phone.body")"
send "Old" "detail"; touch -d '25 hours ago' "$TMP"/spool/phone/*; retry
check "after a day the title is given up" "$(saved) $(count phone)" "0 1"
grep -q 'within a day: \[clinic.example.org\] Old' "$TMP/log" && ok "with a log line" || bad "no log line for a title given up"

reset; send $'One\r\nX-Injected: yes\nzwei \xc3\xa9' "detail"; retry
check "a line break or non-ASCII character in a title stays in one ASCII header" "$(cat "$TMP/phone.headers")" \
  $'Title: [clinic.example.org] One X-Injected: yes zwei ??\nPriority: high\nTags: warning'
if grep -q '^X-Injected' "$TMP/own.headers"; then bad "a title added a header"; else ok "the server's own ntfy gets no added header"; fi

# vps-access-guard writes to the spool itself, before the network is up.
reset; mkdir "$TMP/spool"; printf 'title=[clinic] Host apply reverted\npriority=urgent\ntags=x\n\nsecret detail' > "$TMP/spool/20260101T000000Z.abc"
OWN_RC=7 retry; retry; retry
check "an alert that waited in the spool reaches the phone once and the server's own ntfy once" "$(count phone) $(count own)" "1 1"
check "with its title" "$(grep Title: "$TMP/phone.headers")" "Title: [clinic] Host apply reverted"
check "and is in the journal" "$(cat "$TMP/journal")" $'[clinic] Host apply reverted\nsecret detail'

reset; send "One" "detail"; send "Two" "detail"; : > "$TMP/tried"; PHONE_CODE=429 retry
check "a 429 ends the run, and both titles stay" "$(grep -c phone "$TMP/tried") $(saved)" "1 2"
: > "$TMP/tried"; PHONE_CODE=400 retry
check "another refusal does not hold up the next title" "$(grep -c phone "$TMP/tried")" 4

: > "$TMP/tried"; PHONE_CODE=503 retry
check "after an error of ntfy.sh one more title is tried" "$(grep -c phone "$TMP/tried") $(saved)" "2 2"
send "Three" "detail"; BAD_TITLE=One retry
check "one title that ntfy.sh cannot take does not hold up the others" "$(count phone) $(saved)" "2 1"
reset; send "Broken off" "detail"; PHONE_BREAKS=1 retry; : > "$TMP/tried"; retry
check "a title that ntfy.sh has taken is not sent again when curl then fails" "$(saved) $(grep -c phone "$TMP/tried" || true)" "0 0"

# A folder that cannot be written, then a full disk (root may write anywhere, so
# the test needs file systems of its own).
wait_phone() { for _ in $(seq 50); do [[ "$(count phone)" == 0 ]] || return 0; sleep 0.1; done; }
for no in "" 1; do
  reset; : > "$TMP/spool"; NO_SYSTEMD="$no" send "Disk full" "secret detail" && ok "a spool that cannot be written does not fail the caller"
  wait_phone
  check "the title goes out once, although the server's own ntfy has the alert" "$(count phone) $(count own)" "1 1"
  check "with the hostname and no detail" "$(grep Title: "$TMP/phone.headers") $(grep -c secret "$TMP/phone.body")" "Title: [clinic.example.org] Disk full 0"
done
grep -q 'could not be saved for the phone' "$TMP/log" && ok "and leaves a log line" || bad "no log line for a title that was not saved"
reset; : > "$TMP/spool"; start=$SECONDS; PHONE_RC=28 send "Disk full" "detail"
[[ $((SECONDS - start)) -lt 5 ]] && ok "the caller does not wait for it" || bad "the caller waited"
reset; : > "$TMP/spool"; start=$SECONDS; said="$(NO_SYSTEMD=1 PHONE_SLOW=8 send "Disk full" "detail")"
[[ -z "$said" && $((SECONDS - start)) -lt 5 ]] && ok "nor does a program that reads its output" || bad "the caller's output stayed open: $said"
if [[ $EUID -eq 0 ]]; then
  reset; mkdir "$TMP/spool"
  if mount -t tmpfs -o size=64k tmpfs "$TMP/spool" 2>/dev/null; then
    trap 'umount "$TMP/spool" 2>/dev/null || true; rm -rf "$TMP"' EXIT
    mkdir "$TMP/spool/phone"
    printf 'title=[clinic] Waiting\npriority=high\ntags=x\n\ndetail' > "$TMP/spool/20260101T000000Z.abc"
    dd if=/dev/zero of="$TMP/spool/.fill" bs=4k 2>/dev/null || true
    send "Disk full" "detail"; wait_phone
    check "with a full disk the title goes out once" "$(count phone)" 1
    OWN_RC=7 retry 2>/dev/null
    check "a step that fails on a full disk leaves no file behind" "$(cd "$TMP/spool" && find . -type f | sort | tr '\n' ' ')" "./.fill ./20260101T000000Z.abc "
    rm "$TMP/spool/.fill"; send "Kept" "detail"; mount -o remount,ro "$TMP/spool"; : > "$TMP/tried"
    OWN_RC=7 retry 2>/dev/null
    check "a title on a disk that has turned read-only is not sent again and again" "$(grep -c phone "$TMP/tried" || true)" 0
    umount "$TMP/spool"
  else echo "skip: this system does not allow a mount"; fi
else echo "skip: the tests with a full and a read-only disk need root"; fi

[[ $fails -eq 0 ]] || { echo "$fails failure(s)"; exit 1; }
echo "vps-notify-phone: all passed"
