#!/usr/bin/env bash
# shellcheck disable=SC2015  # ok never fails, so A && ok || bad is if-then-else here
# Tests for vps-panic-guard's state machine across boots, with stub sysctl,
# systemctl and vps-notify. No root and no systemd needed.
#
# The case that matters: in the boot the guard is installed in, its service
# has not run, so its ExecStop cannot record the orderly reboot that ends the
# boot. Before 2026-12-14 the next boot counted that reboot as a crash, and
# the guard disarmed itself and sent a high alert. "adopt", which the play
# runs, starts the service in that boot without judging the boot before.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
fails=0
ok() { echo "ok   $*"; }
bad() { echo "FAIL $*"; fails=$((fails + 1)); }

mkdir -p "$TMP/bin"
# sysctl -qw key=value keeps the value in a file per key.
cat > "$TMP/bin/sysctl" <<EOF
#!/bin/sh
[ "\$1" = -qw ] || exit 1
mkdir -p "$TMP/kernel"
printf '%s\n' "\${2#*=}" > "$TMP/kernel/\${2%%=*}"
EOF
# systemctl: the service's state is a file; start runs arm, as ExecStart does.
cat > "$TMP/bin/systemctl" <<EOF
#!/bin/sh
case "\$*" in
  "is-active --quiet vps-panic-guard.service") [ -e "$TMP/active" ] ;;
  "start vps-panic-guard.service")
    [ -e "$TMP/active" ] && exit 0
    bash "$HERE/vps-panic-guard" arm && : > "$TMP/active" ;;
  *) exit 1 ;;
esac
EOF
cat > "$TMP/bin/vps-notify" <<EOF
#!/bin/sh
printf '%s\n' "\$1" >> "$TMP/sent"
printf '%s\n' "\$2" > "$TMP/text"
EOF
chmod +x "$TMP/bin/"*

export PATH="$TMP/bin:$PATH" VPS_NOTIFY_CONF="$TMP/conf" PANIC_GUARD_STATE_DIR="$TMP/state"
guard() { bash "$HERE/vps-panic-guard" "$@"; }
armed() { [[ "$(cat "$TMP/kernel/kernel.panic" 2>/dev/null)" -gt 0 ]]; }
strikes() { cat "$TMP/state/strikes" 2>/dev/null || echo none; }
# reboot: an orderly reboot. systemd stops the service only if it is active,
# and its ExecStop records the clean stop; the new boot runs arm at sysinit.
reboot() {
  if [[ -e "$TMP/active" ]]; then guard clean-shutdown; fi
  rm -f "$TMP/active" "$TMP/kernel/"*
  guard arm && : > "$TMP/active"
}
fresh() { rm -rf "$TMP/state" "$TMP/kernel" "$TMP/active" "$TMP/sent"; : > "$TMP/conf"; }

# 1. Without adopt: installed mid-boot, the re-arm timer fires, then an
#    orderly reboot. The stop left no record, so it counts as a crash; this
#    is what a real crash looks like, and the guard keeps treating it so.
fresh
guard reapply; guard stable
rm -f "$TMP/active" "$TMP/kernel/"*
guard arm
! armed && [[ "$(strikes)" == 1 ]] && grep -q "Auto-reboot disarmed" "$TMP/sent" \
  && ok "a stop with no record still counts as a crash and disarms the guard" \
  || bad "a stop with no record: strikes $(strikes), armed $(armed && echo yes || echo no)"

# 2. With adopt: the same boot, then an orderly reboot. The stop is recorded,
#    so the new boot is armed with no strike and no alert.
fresh
guard reapply; guard stable
out="$(guard adopt)"
[[ "$out" == *adopted* && -e "$TMP/active" ]] && armed \
  && ok "adopt starts the service in the boot the guard is installed in" \
  || bad "adopt did not start the service: $out"
reboot
armed && [[ "$(strikes)" == 0 && ! -e "$TMP/sent" ]] \
  && ok "after adopt, an orderly reboot is not counted as a crash" \
  || bad "after adopt, the reboot was counted: strikes $(strikes), sent $(cat "$TMP/sent" 2>/dev/null)"

# 3. A boot in which the service already ran is left alone: a strike stays.
fresh
mkdir -p "$TMP/state"; printf '1\n' > "$TMP/state/strikes"
: > "$TMP/active"
rc=0; out="$(guard adopt)" || rc=$?
[[ -z "$out" && $rc == 3 && "$(strikes)" == 1 && ! -e "$TMP/state/clean" ]] \
  && ok "adopt leaves a boot in which the service has run alone" \
  || bad "adopt changed a boot in which the service had run: $out, strikes $(strikes)"

# 4. A guard turned off is not started.
fresh
printf 'PANIC_GUARD_ENABLED=0\n' > "$TMP/conf"
rc=0; out="$(guard adopt)" || rc=$?
[[ -z "$out" && $rc == 3 && ! -e "$TMP/active" && ! -e "$TMP/state/clean" ]] \
  && ok "adopt does nothing when the guard is turned off" \
  || bad "adopt acted on a guard that is turned off: $out"

# 5. A real crash after adopt still disarms: the stop is unrecorded.
fresh
guard adopt >/dev/null
rm -f "$TMP/active" "$TMP/kernel/"*
guard arm
! armed && [[ "$(strikes)" == 1 ]] \
  && ok "a crash after adopt still disarms the guard" \
  || bad "a crash after adopt: strikes $(strikes)"

# 6. The alert begins with the case in which nobody has anything to do, and
#    its count and its minutes are the guard's own.
says() { grep -qF -- "$1" "$TMP/text"; }
[[ "$(head -1 "$TMP/text")" == "If you forced the restart, or the power failed, you need do nothing." ]] \
  && says "stopped once without an orderly shutdown" && says "has run for 30 minutes" && says "If nobody forced a restart" \
  && ok "the alert after one unclean stop begins with a forced restart" \
  || bad "the alert after one unclean stop says: $(cat "$TMP/text")"
echo 'PANIC_GUARD_STABLE_MIN=45' > "$TMP/conf"
rm -f "$TMP/active"; guard arm
[[ "$(strikes)" == 2 && "$(head -1 "$TMP/text")" == "If you forced each restart, or the power failed each time, you need do nothing." ]] \
  && says "stopped 2 times without an orderly shutdown, and has not run for 45 minutes in between" \
  && ok "the alert after two unclean stops speaks of both" \
  || bad "the alert after two unclean stops says: $(cat "$TMP/text")"

echo
if ((fails)); then echo "$fails check(s) failed"; exit 1; fi
echo "all vps-panic-guard checks passed"
