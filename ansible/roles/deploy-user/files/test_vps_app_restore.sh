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
# The script sets its own PATH, so the copy under test finds the stand-ins first.
sed "s|^export PATH=|&$tmp/sbin:|" "$here/vps-app-restore" > "$tmp/vps-app-restore"
cp "$tmp/vps-app-restore" "$tmp/sbin/vps-app-restore"
# systemd-run runs the command at once, and journalctl has its output once.
cat > "$tmp/sbin/systemd-run" <<EOF
#!/bin/bash
echo "systemd-run" >> "$tmp/calls"; echo "\$*" > "$tmp/unit"
[[ ! -e "$tmp/no-unit" ]] || exit 1
while [[ "\$1" != -- ]]; do shift; done; shift
"\$@" > "$tmp/journal" 2>&1
[[ ! -e "$tmp/killed" ]] || rm -f "$tmp/result"
exit 0
EOF
printf '#!/bin/bash\n[[ "$*" != *--unit=* ]] || { cat "%s/journal" 2>/dev/null; rm -f "%s/journal"; }\n' "$tmp" "$tmp" > "$tmp/sbin/journalctl"
printf '#!/bin/bash\ncat "%s/active" 2>/dev/null || echo inactive\n' "$tmp" > "$tmp/sbin/systemctl"
chmod 755 "$tmp"/sbin/*

passes=0 fails=0
check() { if [[ "$2" == "$3" ]]; then passes=$((passes + 1)); else fails=$((fails + 1)); printf 'FAILED: %s\n  want: %s\n  got:  %s\n' "$1" "$3" "$2"; fi; }
run() {  # run TYPED ARGS...
  local typed="$1"; shift
  : > "$tmp/calls"
  rc=0
  out="$(printf '%s' "$typed" | VPS_APP_RESTORE_SBIN="$tmp/sbin" VPS_APP_RESTORE_OFF="$tmp/off" VPS_APP_RESTORE_RESULT="$tmp/result" bash "$tmp/vps-app-restore" "$@" 2>&1)" || rc=$?
  calls="$(paste -sd '|' "$tmp/calls")"
}

run ""; check "no arguments: exit" "$rc" 0
check "no arguments list the apps" "$calls" "vps-deployd restore-points"
run "" notes; check "an app lists its copies" "$calls" "vps-deployd restore-points notes"
asked="vps-restore-gate |vps-deployd restore-check notes abc"
run $'notes\n' notes abc
check "the name was typed: exit" "$rc" 0
check "the name was typed" "$calls" "$asked|vps-intervention record restore-by-hand vps-app-restore notes abc|systemd-run|vps-deployd restore-stage notes abc|vps-heavy-lock run --owner a restore --wait 2700 -- $tmp/sbin/vps-deployd restore notes abc|vps-deployd restore notes abc"
check "the unit" "$(cat "$tmp/unit")" "--quiet --collect --unit=vps-app-restore.service --service-type=exec --description=Restore the data of notes --property=KillMode=control-group --property=OnFailure=vps-deploy-resume.service --property=SuccessExitStatus=1 5 8 75 -- $tmp/sbin/vps-app-restore --in-unit notes abc"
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
echo 1 > "$tmp/fail-vps-deployd-restore-stage"; run $'notes\n' notes abc; rm "$tmp/fail-vps-deployd-restore-stage"
check "a backup that cannot be read: exit" "$rc" 1
check "a backup that cannot be read asks for no lock" "$(grep -c heavy-lock <<< "$calls")" 0
touch "$tmp/killed"; run $'notes\n' notes abc; rm "$tmp/killed"
check "a restore that was killed: exit" "$rc" 1
check "a restore that was killed is said" "$(grep -c 'stopped without finishing' <<< "$out")" 1
touch "$tmp/no-unit"; run $'notes\n' notes abc; rm "$tmp/no-unit"
check "no unit: exit" "$rc" 1; check "no unit is said" "$(grep -c 'could not be started. Nothing has changed' <<< "$out")" 1
echo active > "$tmp/active"; run $'notes\n' notes abc; rm "$tmp/active"
check "another restore: exit" "$rc" 75; check "another restore starts nothing" "$(grep -c systemd-run <<< "$calls")" 0
touch "$tmp/off"; run $'notes\n' notes abc; rm "$tmp/off"
check "the engine is switched off: exit" "$rc" 1; check "the engine is switched off" "$calls" ""
run "" a b c; check "too many arguments" "$rc" 2
run "" --help; check "an option" "$rc" 2; check "an option starts nothing" "$calls" ""
echo "$passes passed, $fails failed"
[[ "$fails" -eq 0 ]]
