#!/usr/bin/env bash
# Tests for vps-app-restore, with stand-ins for the programs that it starts.
# Run as root: sudo bash test_vps_app_restore.sh
# shellcheck disable=SC2016  # The stand-ins expand these, and not this script.
set -uo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[[ "$(id -u)" -eq 0 ]] || { echo "run as root" >&2; exit 1; }
command -v perl > /dev/null || { echo "perl is not installed" >&2; exit 1; }
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/sbin" "$tmp/run" "$tmp/journals"
# systemd-inhibit says what it was asked to do, and runs the command.
cat > "$tmp/sbin/systemd-inhibit" <<EOF
#!/bin/bash
echo "\$*" >> "$tmp/inhibit"
[[ ! -e "$tmp/no-logind" ]] || exit 1
while [[ "\$1" == --* ]]; do shift; done
exec "\$@"
EOF
for p in vps-deployd vps-restore-gate vps-intervention; do
  printf '#!/bin/bash\necho "%s $*" >> "%s/calls"; [[ "$1" != restore ]] || echo "$$" > "%s/engine"\n[[ ! -e "%s/fail-%s-${1:-}" ]] || exit "$(cat "%s/fail-%s-${1:-}")"\n' \
    "$p" "$tmp" "$tmp" "$tmp" "$p" "$tmp" "$p" > "$tmp/sbin/$p"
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
[[ ! -e "$tmp/says" ]] || cat "$tmp/says" >> "$tmp/journal"
[[ ! -e "$tmp/killed" ]] || rm -f "$tmp"/run/*/result
[[ ! -e "$tmp/changed" ]] || { sleep 0.1; cp "$tmp/changed" "$tmp/journals/20261224T000000Z-0123abcd.json"; }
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
  out="$(printf '%s' "$typed" | VPS_APP_RESTORE_SBIN="$tmp/sbin" VPS_APP_RESTORE_OFF="$tmp/off" VPS_APP_RESTORE_RUN="$tmp/run" VPS_APP_RESTORE_JOURNAL="$tmp/journals" bash "$tmp/vps-app-restore" "$@" 2>&1)" || rc=$?
  calls="$(paste -sd '|' "$tmp/calls")"
}

run ""; check "no arguments: exit" "$rc" 0
check "no arguments list the apps" "$calls" "vps-deployd restore-points"
run "" notes; check "an app lists its copies" "$calls" "vps-deployd restore-points notes"
asked="vps-restore-gate |vps-deployd restore-check notes abc"
run $'notes\n' notes abc
check "the name was typed: exit" "$rc" 0
check "the name was typed" "$calls" "$asked|vps-intervention record restore-by-hand vps-app-restore notes abc|systemd-run|vps-deployd restore-stage notes abc|vps-heavy-lock run --owner a restore --wait 2700 -- $tmp/sbin/vps-app-restore --with-lock notes abc|vps-deployd restore notes abc"
# The delay of a restart belongs to a process beside the engine, which is given the engine's process ID and ends with it.
engine="$(cat "$tmp/engine")"
delay="--what=shutdown --mode=delay --who=vps-app-restore --why=a restore is running"
for _ in $(seq 50); do [[ "$(wc -l < "$tmp/inhibit")" -lt 2 ]] || break; sleep 0.1; done
check "a restart waits for the restore" "$(cat "$tmp/inhibit")" "$delay true"$'\n'"$delay tail --pid=$engine -f /dev/null"
sleep 2; check "the delay ends with the restore" "$(pgrep -f "tail --pid=$engine " || true)" ""
touch "$tmp/no-logind"; run $'notes\n' notes abc; rm "$tmp/no-logind"
check "a server that cannot delay a restart restores too" "$rc $(grep -c 'vps-deployd restore notes abc$' "$tmp/calls")" "0 1"
run $'notes\n' notes abc
check "the unit" "$(sed "s|$tmp/run/vps-app-restore\.[^ ]*|OWN|" "$tmp/unit")" "--quiet --collect --unit=vps-app-restore.service --service-type=exec --description=Restore the data of notes --property=KillMode=control-group --property=OnFailure=vps-deploy-resume.service --property=SuccessExitStatus=1 5 8 75 -- $tmp/sbin/vps-app-restore --in-unit notes abc OWN"
check "nothing is left of the run" "$(ls "$tmp/run")" ""
printf '#!/bin/bash\n[[ "$*" != *PreparingForShutdown ]] || cat "%s/restarting" 2>/dev/null\n' "$tmp" > "$tmp/sbin/busctl"; chmod 755 "$tmp/sbin/busctl"
echo "b true" > "$tmp/restarting"; run $'notes\n' notes abc
check "a restart is waiting: exit" "$rc" 75; check "a restart is waiting: nothing is asked or started" "$calls" "vps-restore-gate "
: > "$tmp/calls"; VPS_APP_RESTORE_SBIN="$tmp/sbin" bash "$tmp/vps-app-restore" --with-lock notes abc > /dev/null 2>&1
check "a restart that came while the restore waited for the lock" "$? $(cat "$tmp/calls")" "75 "
echo "b false" > "$tmp/restarting"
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
touch "$tmp/killed"; run $'notes\n' notes abc
check "a restore that was killed: exit" "$rc" 1
check "killed before a change" "$(grep -c 'stopped before it had changed anything' <<< "$out")" 1
printf '{\n  "action": "deploy",\n  "safe": {\n' > "$tmp/changed"; run $'notes\n' notes abc
check "a deploy's record is not the restore's" "$(grep -c 'stopped before it had changed anything' <<< "$out")" 1
printf '{\n  "action": "restore",\n  "safe": {\n' > "$tmp/changed"; run $'notes\n' notes abc; rm "$tmp/changed"
check "killed after a change: exit" "$rc" 1
check "killed after a change" "$(grep -c 'stopped without finishing. The server puts notes in order' <<< "$out")" 1
run $'notes\n' notes abc; rm "$tmp/killed"
check "an earlier restore's record is not this one's" "$(grep -c 'stopped before it had changed anything' <<< "$out")" 1

# A signal that systemd would take for a clean end. The engine goes on when only
# the unit's main process gets it, and its result counts. Before the engine has
# begun, the restore ends there, and not as a clean end.
cp "$tmp/sbin/vps-deployd" "$tmp/deployd.saved"
signal() {  # signal SIGNAL STEP: send it while the engine is at STEP
  local pid
  rm -f "$tmp/begun" "$tmp/run/result"; : > "$tmp/calls"
  printf '#!/bin/bash\necho "$1" >> "%s/calls"\n[[ "$1" != %s ]] || { touch "%s/begun"; sleep 1; }\n' "$tmp" "$2" "$tmp" > "$tmp/sbin/vps-deployd"
  # A program in the background of a script ignores SIGINT, and Bash cannot trap it.
  VPS_APP_RESTORE_SBIN="$tmp/sbin" perl -e '$SIG{INT} = "DEFAULT"; exec @ARGV' bash "$tmp/vps-app-restore" --in-unit notes abc "$tmp/run" > /dev/null 2>&1 &
  pid=$!
  for _ in {1..100}; do [[ ! -e "$tmp/begun" ]] || break; sleep 0.1; done
  check "$1 at $2: the step has begun" "$(ls "$tmp/begun" 2> /dev/null)" "$tmp/begun"
  kill -s "$1" "$pid"; rc=0; wait "$pid" 2> /dev/null || rc=$?
}
for sig in TERM INT HUP; do
  signal "$sig" restore
  check "$sig to the main process alone: exit and result" "$rc $(cat "$tmp/run/result")" "0 0"
  signal "$sig" restore-stage
  check "$sig while the backup is read: exit and result" "$rc $(cat "$tmp/run/result")" "143 143"
  check "$sig while the backup is read: nothing is restored" "$(cat "$tmp/calls")" "restore-stage"
done
rm "$tmp/run/result"; cp "$tmp/deployd.saved" "$tmp/sbin/vps-deployd"

# An app chooses the names of its files, and a terminal acts on some characters.
printf 'a\tb\033]0;T\007\033[31mc\xc2\x9b1md\xc2\xc2\x9b\x9b2me \xc3\xa9\rf\n' > "$tmp/says"
run $'notes\n' notes abc; rm "$tmp/says"
check "control characters are left out" "${out##*app: }" $'a\tb]0;T[31mc1md2me \xc3\xa9f'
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
