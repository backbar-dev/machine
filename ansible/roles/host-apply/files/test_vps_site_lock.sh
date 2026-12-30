#!/usr/bin/env bash
# shellcheck disable=SC2015  # ok() cannot fail, so A && ok || bad is if-then-else here
# Tests for vps-site-lock and vps-heavy-lock against a real systemd: the CI
# runner, as root. Installs both helpers under /usr/local/sbin, so run it only
# on a throwaway machine:  sudo bash ansible/roles/host-apply/files/test_vps_site_lock.sh
# Skips (exit 0) where there is no systemd or no root.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ "$(id -u)" -ne 0 ]]; then
  if command -v sudo >/dev/null && sudo -n true 2>/dev/null; then exec sudo bash "$0" "$@"; fi
  echo "test_vps_site_lock: skipped (needs root)"; exit 0
fi
if [[ ! -d /run/systemd/system ]]; then echo "test_vps_site_lock: skipped (no systemd)"; exit 0; fi

install -m 0755 "$HERE/vps-site-lock" /usr/local/sbin/vps-site-lock
install -m 0755 "$HERE/vps-heavy-lock" /usr/local/sbin/vps-heavy-lock
L=/usr/local/sbin/vps-site-lock
H=/usr/local/sbin/vps-heavy-lock
pass=0; fail=0
ok() { pass=$((pass + 1)); }
bad() { fail=$((fail + 1)); echo "FAIL: $*"; }
trap '$L release --force >/dev/null 2>&1 || true' EXIT
$L release --force >/dev/null

out="$($L acquire --owner "test one")" && [[ "$out" =~ ^acquired\ [0-9a-f]{32}$ ]] && ok || bad "first acquire: $out"
t1="${out#acquired }"

rc=0; out2="$($L acquire --owner "test two" 2>&1)" || rc=$?
[[ $rc -eq 75 && "$out2" == *"test one"* ]] && ok || bad "a second acquire should be refused naming the holder (rc=$rc: $out2)"

out3="$($L acquire --token "$t1")" && [[ "$out3" == "held $t1" ]] && ok || bad "the holder's token should re-enter: $out3"

rc=0; $L acquire --token 00000000000000000000000000000000 >/dev/null 2>&1 || rc=$?
[[ $rc -eq 75 ]] && ok || bad "a wrong token should be refused (rc=$rc)"

rc=0; $L release --token 00000000000000000000000000000000 >/dev/null 2>&1 || rc=$?
[[ $rc -ne 0 ]] && systemctl is-active --quiet vps-site-play-lock.service && ok || bad "a wrong token must not release"

# A process holding the flock without the helper also blocks an acquire.
$L release --token "$t1" >/dev/null && ok || bad "release with the token"
[[ "$($L status)" == free ]] && ok || bad "status after release: $($L status)"
( flock /run/vps-heavy.lock sleep 5 ) &
sleep 0.5
rc=0; $L acquire --wait 1 >/dev/null 2>&1 || rc=$?
[[ $rc -eq 75 ]] && ok || bad "a raw flock holder should block the acquire (rc=$rc)"
wait

# The release a play runs from is reported for vps-release prune.
R=/opt/deploy-releases/0123456789abcdef0123456789abcdef01234567
out="$($L acquire --release "$R")" || bad "acquire with a release"
[[ "$($L release-in-use)" == "$R" ]] && ok || bad "release-in-use: $($L release-in-use)"
$L release --force >/dev/null
[[ -z "$($L release-in-use)" ]] && ok || bad "release-in-use after release"
rc=0; $L acquire --release /etc >/dev/null 2>&1 || rc=$?
[[ $rc -ne 0 ]] && ok || bad "a release outside /opt/deploy-releases should be refused"

# A lock left behind times out by itself.
out="$($L acquire --max-seconds 60)" || bad "acquire with a short limit"
systemctl show vps-site-play-lock.service -p RuntimeMaxUSec --value | grep -q '1min' && ok || bad "RuntimeMaxSec not set"
$L release --force >/dev/null
[[ ! -e /run/vps-site-play.owner ]] && ok || bad "the owner record should go with the lock"

# --- vps-heavy-lock --------------------------------------------------------
trap '$L release --force >/dev/null 2>&1 || true; systemctl stop vps-heavy-test.service >/dev/null 2>&1 || true; rm -f /run/systemd/system/vps-heavy-test.service; systemctl daemon-reload' EXIT
[[ "$($H status)" == free ]] && ok || bad "heavy status when free: $($H status)"

# run: the command runs holding the lock, its status comes back, and the
# holder is named while it runs.
out="$($H run --owner "test job" --wait 5 -- sh -c 'vps-heavy-lock status; exit 7')" && rc=0 || rc=$?
[[ $rc -eq 7 ]] && ok || bad "run should pass the command's status back (rc=$rc)"
[[ "$out" == "held by test job since "* ]] && ok || bad "status inside a run: $out"
[[ "$($H status)" == free ]] && ok || bad "the lock should be free after a run: $($H status)"

# A run waits for the holder, then gives up with 75 and names it.
$H run --owner "long job" --wait 5 -- sleep 4 &
sleep 1
rc=0; err="$($H run --owner "second job" --wait 1 -- true 2>&1)" || rc=$?
[[ $rc -eq 75 && "$err" == *"long job"* ]] && ok || bad "a run under a holder should give up with 75 naming it (rc=$rc: $err)"
rc=0; $H run --owner "patient job" --wait 10 -- true || rc=$?
[[ $rc -eq 0 ]] && ok || bad "a run should get the lock once the holder finishes (rc=$rc)"
wait

# A wait says at once who holds the lock and how long it lasts at most, and
# says so again while it goes on. A free lock is taken without a word.
$H run --owner "long job" --wait 5 -- sleep 5 &
sleep 1
err="$(VPS_HEAVY_LOCK_NOTICE_SEC=1 $H run --owner "a deploy" --wait 200 -- true 2>&1)" && rc=0 || rc=$?
[[ $rc -eq 0 && "$(head -1 <<< "$err")" == "vps-heavy-lock: a deploy waits for the server's lock for heavy jobs, which is held by long job since "*" UTC. It waits for up to 3 minutes, and starts by itself once the lock is free." ]] \
  && ok || bad "a wait should say at once who holds the lock and for how long (rc=$rc): $err"
[[ "$(grep -c "a deploy has waited .* which is held by long job since .* It waits for up to 3 minutes more" <<< "$err")" -ge 2 ]] && ok || bad "a wait should be reported again: $err"
wait
out="$($H run --owner quick --wait 5 -- true 2>&1)"
[[ -z "$out" ]] && ok || bad "a run that does not wait should print nothing: $out"
# A command that ends with flock's own status is run once.
rm -f /run/vps-heavy-count
rc=0; $H run --owner odd --wait 5 -- sh -c 'echo x >> /run/vps-heavy-count; exit 111' || rc=$?
[[ $rc -ne 0 && "$(grep -c x /run/vps-heavy-count)" == 1 ]] && ok || bad "a command that exits 111 ran $(grep -c x /run/vps-heavy-count) times (rc=$rc)"
rm -f /run/vps-heavy-count

# A run inside a run, and a run inside a site play holding its token, go
# straight through: a holder never waits for itself.
rc=0; timeout 20 $H run --owner outer --wait 5 -- $H run --owner inner --wait 5 -- true || rc=$?
[[ $rc -eq 0 ]] && ok || bad "a nested run should not wait for its own holder (rc=$rc)"
out="$($L acquire --owner "test play")"; tp="${out#acquired }"
rc=0; $H run --owner "a deploy" --wait 1 -- true 2>/dev/null || rc=$?
[[ $rc -eq 75 ]] && ok || bad "a deploy should wait while a site play holds the lock (rc=$rc)"
rc=0; VPS_HEAVY_LOCK_TOKEN="$tp" timeout 20 $H run --owner "a deploy from the play" --wait 1 -- true || rc=$?
[[ $rc -eq 0 ]] && ok || bad "a deploy carrying the play's token should not wait for the play (rc=$rc)"
VPS_HEAVY_LOCK_TOKEN="$tp" $H held && ok || bad "held with the play's token"
VPS_HEAVY_LOCK_TOKEN="$(printf "%032d" 0)" $H held && bad "held with a wrong token" || ok
[[ "$($H status)" == "held by a site play (test play) since "* ]] && ok || bad "heavy status during a play: $($H status)"
$L release --token "$tp" >/dev/null

# A site play waits for a shorter job, within --wait, and gives up after it.
$H run --owner "a backup" --wait 5 -- sleep 3 &
sleep 0.5
rc=0; out="$($L acquire --owner "waiting play" --wait 1 2>&1)" || rc=$?
[[ $rc -eq 75 && "$out" == *"a backup"* ]] && ok || bad "a site play should give up after --wait, naming the job (rc=$rc: $out)"
rc=0; out="$($L acquire --owner "patient play" --wait 15 2>&1)" || rc=$?
[[ $rc -eq 0 && "$out" == acquired\ * ]] && ok || bad "a site play should get the lock once the job finishes (rc=$rc: $out)"
wait
$L release --force >/dev/null

# hold-for: a unit holds the lock for its whole run through ExecCondition=+,
# and gives it back when it stops. With a site play holding the lock, skip
# skips the run without failing it, and fail fails it.
unit_with() {  # unit_with ON_TIMEOUT
  cat > /run/systemd/system/vps-heavy-test.service <<UNIT
[Service]
Type=oneshot
ExecCondition=+$H hold-for %n --owner "the test unit" --wait 2 --max-seconds 60 --on-timeout $1
ExecStart=/bin/sh -c '$H status > /run/vps-heavy-test.out; sleep 1'
ExecStopPost=/bin/sh -c 'echo \$\$SERVICE_RESULT > /run/vps-heavy-test.result'
UNIT
  systemctl daemon-reload
  rm -f /run/vps-heavy-test.out
}
unit_with fail
systemctl start vps-heavy-test.service && ok || bad "the test unit failed with the lock free"
[[ "$(cat /run/vps-heavy-test.out 2>/dev/null)" == "held by the test unit since "* ]] && ok || bad "the unit did not hold the lock while it ran: $(cat /run/vps-heavy-test.out 2>/dev/null)"
for _ in $(seq 1 20); do [[ "$($H status)" == free ]] && break; sleep 0.2; done
[[ "$($H status)" == free ]] && ok || bad "the lock was not given back when the unit stopped: $($H status)"
out="$($L acquire --owner "test play")"; tp="${out#acquired }"
rm -f /run/vps-heavy-test.out
rc=0; systemctl start vps-heavy-test.service 2>/dev/null || rc=$?
[[ $rc -ne 0 && ! -e /run/vps-heavy-test.out ]] && ok || bad "on-timeout fail should fail the run while a play holds the lock (rc=$rc)"
systemctl reset-failed vps-heavy-test.service 2>/dev/null || true
unit_with skip
# systemd forgets how a unit ended that nothing refers to. A job's timer refers to it.
printf '[Timer]\nOnCalendar=2100-01-01\n' > /run/systemd/system/vps-heavy-test.timer
systemctl daemon-reload; systemctl start vps-heavy-test.timer
rc=0; systemctl start vps-heavy-test.service || rc=$?
[[ $rc -eq 0 && ! -e /run/vps-heavy-test.out ]] && ok || bad "on-timeout skip should skip the run without failing it (rc=$rc)"
[[ "$(systemctl show -p ExecMainStatus --value vps-heavy-test.service)" == 0 ]] && ok || bad "a skipped run should not record a failure"
# vps-conformance reads the first of these words, and vps-job-result the second.
words="$(systemctl show -p Result --value vps-heavy-test.service) $(cat /run/vps-heavy-test.result)"
[[ "$words" == "exec-condition exec-condition" ]] && ok || bad "a skipped run should end with exec-condition for systemctl and for ExecStopPost: $words"
systemctl stop vps-heavy-test.timer; rm -f /run/systemd/system/vps-heavy-test.timer
VPS_HEAVY_LOCK_TOKEN="$tp" $H held && ok || bad "the play should still hold the lock after the units gave up"
$L release --token "$tp" >/dev/null

# The interventions ledger.
if [[ -x /usr/local/sbin/vps-intervention ]]; then :; else
  install -m 0755 "$(cd "$(dirname "${BASH_SOURCE[0]}")/../../notify/files" && pwd)/vps-intervention" /usr/local/sbin/vps-intervention
fi
LEDGER=/var/lib/vps-notify/interventions.jsonl
rm -f "$LEDGER"
t="$("$L" acquire --owner "vps-host-apply")"; "$L" release --token "${t#acquired }" >/dev/null
[[ ! -s "$LEDGER" ]] && ok || bad "vps-host-apply's own acquire was recorded as a person's"
t="$("$L" acquire --owner "site-quick as eamonn")"
grep '"kind": "site-play"' "$LEDGER" | grep -q 'site-quick as eamonn' && ok || bad "a person's site play was not recorded: $(cat "$LEDGER" 2>/dev/null)"
"$L" release --force >/dev/null
grep -q '"kind": "site-lock-force"' "$LEDGER" && ok || bad "a forced release was not recorded"

echo "vps-site-lock and vps-heavy-lock tests: $pass passed, $fail failed"
[[ $fail -eq 0 ]]
