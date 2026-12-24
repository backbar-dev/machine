#!/usr/bin/env bash
# Tests for vps-app-restore, with stand-ins for the programs that it starts.
# Run as root: sudo bash test_vps_app_restore.sh
set -uo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[[ "$(id -u)" -eq 0 ]] || { echo "run as root" >&2; exit 1; }
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/sbin"
for p in vps-deployd vps-restore-gate vps-intervention; do
  printf '#!/bin/bash\necho "%s $*" >> "%s/calls"\n[[ ! -e "%s/fail-%s-${1:-}" ]] || exit "$(cat "%s/fail-%s-${1:-}")"\n' \
    "$p" "$tmp" "$tmp" "$p" "$tmp" "$p" > "$tmp/sbin/$p"
done
printf '#!/bin/bash\necho "vps-heavy-lock $*" >> "%s/calls"\nwhile [[ "$1" != -- ]]; do shift; done\nshift\nexec "$@"\n' "$tmp" > "$tmp/sbin/vps-heavy-lock"
chmod 755 "$tmp"/sbin/*

passes=0 fails=0
check() { if [[ "$2" == "$3" ]]; then passes=$((passes + 1)); else fails=$((fails + 1)); printf 'FAILED: %s\n  want: %s\n  got:  %s\n' "$1" "$3" "$2"; fi; }
run() {  # run TYPED ARGS...
  local typed="$1"; shift
  : > "$tmp/calls"
  rc=0
  out="$(printf '%s' "$typed" | VPS_APP_RESTORE_SBIN="$tmp/sbin" VPS_APP_RESTORE_OFF="$tmp/off" bash "$here/vps-app-restore" "$@" 2>&1)" || rc=$?
  calls="$(paste -sd '|' "$tmp/calls")"
}

run ""; check "no arguments: exit" "$rc" 0
check "no arguments list the apps" "$calls" "vps-deployd restore-points"
run "" notes; check "an app lists its copies" "$calls" "vps-deployd restore-points notes"
asked="vps-restore-gate |vps-deployd restore-check notes abc"
run $'notes\n' notes abc
check "the name was typed: exit" "$rc" 0
check "the name was typed" "$calls" "$asked|vps-intervention record restore-by-hand vps-app-restore notes abc|vps-heavy-lock run --owner a restore --wait 2700 -- $tmp/sbin/vps-deployd restore notes abc|vps-deployd restore notes abc"
for typed in "" $'\n' $'y\n' $'Notes\n'; do
  run "$typed" notes abc
  check "another answer: exit" "$rc" 1
  check "another answer starts nothing" "$calls" "$asked"
  check "another answer is said" "$(grep -c 'Nothing has changed' <<< "$out")" 1
done
echo 1 > "$tmp/fail-vps-deployd-restore-check"; run $'notes\n' notes abc; rm "$tmp/fail-vps-deployd-restore-check"
check "a refused copy: exit" "$rc" 1; check "a refused copy asks nothing" "$calls" "$asked"
echo 75 > "$tmp/fail-vps-restore-gate-"; run $'notes\n' notes abc; rm "$tmp/fail-vps-restore-gate-"
check "an unfinished restore: exit" "$rc" 75; check "an unfinished restore stops it" "$calls" "vps-restore-gate "
echo 5 > "$tmp/fail-vps-deployd-restore"; run $'notes\n' notes abc; rm "$tmp/fail-vps-deployd-restore"
check "the engine's exit code is passed on" "$rc" 5
touch "$tmp/off"; run $'notes\n' notes abc; rm "$tmp/off"
check "the engine is switched off: exit" "$rc" 1; check "the engine is switched off" "$calls" ""
run "" a b c; check "too many arguments" "$rc" 2
run "" --help; check "an option" "$rc" 2; check "an option starts nothing" "$calls" ""
echo "$passes passed, $fails failed"
[[ "$fails" -eq 0 ]]
