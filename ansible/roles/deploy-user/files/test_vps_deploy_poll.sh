#!/usr/bin/env bash
# shellcheck disable=SC2015  # ok never fails, so A && ok || bad is if-then-else here
# Tests for vps-deploy-poll, with stub vps-release, systemctl and vps-notify.
# Needs bash, flock and timeout only: no root, no Docker.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
fails=0
ok() { echo "ok   $*"; }
bad() { echo "FAIL $*"; fails=$((fails + 1)); }

B="$TMP/bin"; mkdir -p "$B" "$TMP/s"
A=$(printf 'a%.0s' {1..40}); Bc=$(printf 'b%.0s' {1..40}); Cc=$(printf 'c%.0s' {1..40})

# vps-release: every answer comes from a file, so a test sets the world.
cat > "$B/vps-release" <<STUB
#!/bin/bash
echo "vps-release \$*" >> "$TMP/calls"
f() { cat "$TMP/\$1" 2>/dev/null || true; }
case "\$1" in
  remote-head) [ -e "$TMP/lock-busy" ] && { echo "vps-release: another release run holds the lock" >&2; exit 75; }
               [ -e "$TMP/net-down" ] && { echo "ssh: connect to host example port 22: Connection timed out" >&2; exit 1; }; f remote ;;
  current) f live ;;
  held) f held ;;
  hold) [ ! -e "$TMP/hold-fails" ] || exit 75; cp "$TMP/s/state" "$TMP/s/at-hold"; echo "\$2" > "$TMP/held" ;;
  no-contact) f offline; [ -n "\$3" ] || f offline-fetch ;;
  fetch) [ -e "$TMP/fetch-down" ] && { echo "vps-release: the server repository could not be read in two tries: no answer within 300 seconds. Nothing has changed." >&2; exit 69; }; f remote ;;
  check-commit) [ -e "$TMP/check-rc" ] && exit "\$(cat "$TMP/check-rc")"
                if [ -e "$TMP/unsigned" ]; then echo "vps-release: \$2 is not a verified signed commit - refusing to deploy." >&2; exit 1; fi ;;
esac
STUB
# systemctl: is-enabled and show answer from files; start records, may sleep, may fail,
# and moves the live release when it succeeds and is told to.
cat > "$B/systemctl" <<STUB
#!/bin/bash
case "\$1" in
  is-enabled) [ ! -e "$TMP/timer-off" ] ;;
  show) case "\$*" in
          *ExecMainStatus*) cat "$TMP/status" 2>/dev/null || echo 0; exit 0 ;;
          *ExecMainExitTimestamp*) cat "$TMP/told-at" 2>/dev/null; exit 0 ;;
          *Result*notify@*) echo success; exit 0 ;;
          *Result*) cat "$TMP/result" 2>/dev/null || echo success; exit 0 ;;
        esac
        cat "$TMP/active" 2>/dev/null || echo inactive ;;
  start)
    echo "systemctl \$*" >> "$TMP/calls"
    cp "$TMP/s/state" "$TMP/s/at-start" 2>/dev/null
    [ -e "$TMP/start-sleep" ] && sleep "\$(cat "$TMP/start-sleep")"
    [ -e "$TMP/start-finishes" ] && rm -f "$TMP"/j/*
    if [ -e "$TMP/start-cut" ]; then echo inactive > "$TMP/active"; echo signal > "$TMP/result"; exit 1; fi
    if [ -e "$TMP/start-fails" ]; then
      echo failed > "$TMP/active"; echo exit-code > "$TMP/result"
      [ -e "$TMP/no-notice" ] || date +@%s > "$TMP/told-at"
      exit 1
    fi
    [ -e "$TMP/start-moves" ] && cp "$TMP/remote" "$TMP/live"
    exit 0 ;;
esac
STUB
cat > "$B/vps-notify" <<STUB
#!/bin/sh
[ ! -e "$TMP/notify-dies" ] || exit 143
printf 'ALERT %s\n%s\n' "\$1" "\$2" >> "$TMP/sent"
STUB
chmod +x "$B"/*
touch "$TMP/release.env"

reset() { rm -f "$TMP"/{remote,live,held,offline,offline-fetch,fetch-down,net-down,lock-busy,check-rc,unsigned,timer-off,active,start-sleep,start-fails,start-cut,hold-fails,no-notice,notify-dies,result,told-at,last,start-moves,start-finishes,status,calls,sent,s/*,j/*,deploy.lock,engine-off}; mkdir -p "$TMP/j"; echo DEPLOY_ENGINE=deployd > "$TMP/release.env"; : > "$TMP/calls"; : > "$TMP/sent"; }
poll() {
  env PATH="$B:$PATH" VPS_DEPLOY_POLL_RELEASE="$B/vps-release" VPS_DEPLOY_POLL_NOTIFY="$B/vps-notify" \
    VPS_DEPLOY_POLL_STATE="$TMP/s/state" VPS_DEPLOY_POLL_RUN_STATE="$TMP/s/run-state" VPS_DEPLOY_POLL_FAILS="$TMP/s/fails" VPS_DEPLOY_POLL_LOCK="$TMP/lock" VPS_DEPLOY_POLL_CONF="$TMP/release.env" \
    VPS_DEPLOY_POLL_JOURNAL="$TMP/j" VPS_DEPLOY_POLL_DEPLOY_LOCK="$TMP/deploy.lock" VPS_DEPLOY_POLL_ENGINE_OFF="$TMP/engine-off" \
    VPS_DEPLOY_POLL_RESUME_STATE="$TMP/s/resume" VPS_DEPLOY_POLL_RESUME_RUN_STATE="$TMP/s/run-resume" \
    VPS_DEPLOY_POLL_LAST_DEPLOYED="$TMP/last" VPS_DEPLOY_POLL_TOLD_WAIT=0 \
    VPS_DRILL_MARKER="$TMP/drill" "$@" bash "$HERE/vps-deploy-poll" > "$TMP/out" 2>&1 || bad "the poll exited non-zero: $(cat "$TMP/out")"
}
starts() { grep -c '^systemctl start auto-deploy.service' "$TMP/calls" || true; }
resumes() { grep -c '^systemctl start vps-deploy-resume.service' "$TMP/calls" || true; }
alerts() { grep -c '^ALERT ' "$TMP/sent" || true; }

# 1. Nothing to do when the branch is where the server is.
reset; echo "$A" > "$TMP/remote"; echo "$A" > "$TMP/live"
poll
[ "$(starts)" -eq 0 ] && ! grep -q 'fetch' "$TMP/calls" && ok "an unmoved branch costs one ls-remote and starts nothing" || bad "acted on an unmoved branch: $(cat "$TMP/calls")"

# 2. A moved branch with a good commit starts auto-deploy once and clears its record.
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; : > "$TMP/start-moves"
poll
[ "$(starts)" -eq 1 ] && ok "a moved branch starts auto-deploy" || bad "starts: $(starts)"
grep -q 'check-commit' "$TMP/calls" && ok "the signature gate ran before the start" || bad "no check-commit"
[ ! -e "$TMP/s/state" ] && ok "a commit that went live leaves no record" || bad "record left: $(cat "$TMP/s/state")"
poll
[ "$(starts)" -eq 1 ] && ok "once live, the next poll starts nothing" || bad "started again after the deploy"

# 3. An unsigned commit: one alert, no start, and never again for that commit.
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; : > "$TMP/unsigned"
poll
[ "$(starts)" -eq 0 ] && [ "$(alerts)" -eq 1 ] && ok "a refused commit alerts once and starts nothing" || bad "starts $(starts), alerts $(alerts)"
grep -q 'ALERT Commit bbbbbbb was not deployed' "$TMP/sent" && grep -q 'not a verified signed commit' "$TMP/sent" && ok "the alert names the commit and the reason" || bad "alert text: $(cat "$TMP/sent")"
: > "$TMP/calls"
for _ in 1 2 3 4 5; do poll; done
[ "$(alerts)" -eq 1 ] && [ "$(starts)" -eq 0 ] && ok "five more polls: no second alert, no start" || bad "repeat: alerts $(alerts) starts $(starts)"
! grep -q 'fetch\|check-commit' "$TMP/calls" && ok "a refused commit is not fetched or checked again" || bad "re-checked a refused commit"
# a new commit on the branch is judged afresh
echo "$Cc" > "$TMP/remote"; rm -f "$TMP/unsigned"; : > "$TMP/start-moves"
poll
[ "$(starts)" -eq 1 ] && ok "a new, signed commit after a refusal is deployed" || bad "the new commit was not started"

# 4. A deploy that fails: started once, never again for that commit, no second alert from the poll.
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; : > "$TMP/start-fails"
poll
for _ in 1 2 3 4 5 6; do poll; done
[ "$(starts)" -eq 1 ] && ok "a failed deploy is started once, not every five minutes" || bad "starts after failure: $(starts)"
[ "$(alerts)" -eq 0 ] && ok "the poll adds no alert of its own to the unit's failure notice" || bad "poll alerted: $(cat "$TMP/sent")"
echo "$Cc" > "$TMP/remote"; rm -f "$TMP/start-fails"; : > "$TMP/start-moves"
poll
[ "$(starts)" -eq 2 ] && ok "a new commit after a failed one is started" || bad "new commit not started: $(starts)"

# 5. A deploy already running: left alone.
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; echo activating > "$TMP/active"
poll
[ "$(starts)" -eq 0 ] && ok "a running auto-deploy is not started a second time" || bad "started during a deploy"

# 6. A held commit (after a rollback) is skipped.
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; echo "$Bc" > "$TMP/held"
poll
[ "$(starts)" -eq 0 ] && ok "a held commit is skipped" || bad "started a held commit"

# 7. Upstream unreachable: quiet exit, no record, no alert.
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; : > "$TMP/net-down"
poll
[ "$(starts)" -eq 0 ] && [ "$(alerts)" -eq 0 ] && [ ! -e "$TMP/s/state" ] && ok "an unreachable upstream ends the poll quietly" || bad "net down: starts $(starts) alerts $(alerts)"

# 8. A deploy that ends without moving the release: one more try, after the wait.
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"
poll
[ "$(starts)" -eq 1 ] && grep -q "unmoved" "$TMP/s/state" && ok "a unit that succeeds but leaves the release alone is recorded" || bad "no unmoved record"
poll
[ "$(starts)" -eq 1 ] && ok "no retry inside the wait" || bad "retried too soon"
poll VPS_DEPLOY_POLL_RETRY_AFTER=0
[ "$(starts)" -eq 2 ] && ok "one retry after the wait" || bad "no retry: $(starts)"
poll VPS_DEPLOY_POLL_RETRY_AFTER=0
[ "$(starts)" -eq 2 ] && ok "and no third try" || bad "third try: $(starts)"

# 8a. The deploy that the poll started could not read a repository: no attempt
# is spent and nothing is alerted, so the next poll starts it again.
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; echo "the server repository could not be read: no answer" > "$TMP/offline"
poll; poll; poll
[ "$(starts)" -eq 3 ] && [ "$(alerts)" -eq 0 ] && ok "a deploy without contact is started again at each poll, quietly" || bad "offline: starts $(starts), alerts $(alerts)"
rm -f "$TMP/offline"; : > "$TMP/start-moves"
poll
[ "$(starts)" -eq 4 ] && [ ! -e "$TMP/s/fails" ] && [ ! -e "$TMP/s/state" ] && ok "with contact again, the commit goes live and the outage is over" || bad "after the outage: starts $(starts)"
# 8b. The upstream answers the question but not the fetch: this counts as an outage too.
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; : > "$TMP/fetch-down"
for _ in 1 2 3 4 5; do poll; done
[ "$(alerts)" -eq 0 ] && [ "$(starts)" -eq 0 ] && ok "five fetches without an answer send nothing" || bad "fetch down: alerts $(alerts) starts $(starts)"
poll; poll
[ "$(alerts)" -eq 1 ] && grep -q 'no answer within 300 seconds' "$TMP/sent" && ok "the sixth sends one alert with the reason" || bad "fetch down: $(cat "$TMP/sent")"

# 8c. A run that ended by a signal is no verdict: the next poll starts the
# commit again. The third such run counts as failed, with one alert.
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; : > "$TMP/start-cut"
poll
grep -q "interrupted" "$TMP/s/state" && [ "$(alerts)" -eq 0 ] && ok "an interrupted run is recorded as that, quietly" || bad "state: $(cat "$TMP/s/state")"
poll
[ "$(starts)" -eq 2 ] && [ "$(alerts)" -eq 0 ] && ok "the next poll starts the commit again" || bad "starts $(starts), alerts $(alerts)"
: > "$TMP/hold-fails"; poll
[ "$(starts)" -eq 3 ] && [ "$(alerts)" -eq 0 ] && [ ! -s "$TMP/held" ] && ok "a commit that could not be held is not called final" || bad "alerts $(alerts)"
rm "$TMP/hold-fails"; poll; poll
[ "$(cat "$TMP/held")" = "$Bc" ] && ok "the third interruption holds the commit, so the daily deploy skips it too" || bad "held: $(cat "$TMP/held")"
[ "$(starts)" -eq 3 ] && [ "$(alerts)" -eq 1 ] && grep -q 'was interrupted 3 times' "$TMP/sent" && ok "after the third the commit counts as failed, with one alert" || bad "starts $(starts): $(cat "$TMP/sent")"
rm -f "$TMP/start-cut"; echo "$Cc" > "$TMP/remote"; : > "$TMP/start-moves"; poll
[ "$(starts)" -eq 4 ] && ok "a new commit after that is started" || bad "a new commit was not started"
# The poll ends right after the hold: the alert still goes out, once.
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; : > "$TMP/start-cut"; poll; poll
: > "$TMP/notify-dies"; poll
[ "$(cat "$TMP/held")" = "$Bc" ] && [ "$(alerts)" -eq 0 ] || bad "the third interruption did not hold the commit first"
rm "$TMP/notify-dies"; poll; poll
[ "$(alerts)" -eq 1 ] && ok "a poll that ends after the hold leaves the alert to the next one" || bad "alerts $(alerts)"
# At the moment of the hold the record is there already.
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; : > "$TMP/start-cut"; poll; poll; poll
grep -q 'cut-untold' "$TMP/s/at-hold" && ok "the record comes before the hold" || bad "at the hold: $(cat "$TMP/s/at-hold")"
# A hold that is late: the branch has moved on, or the commit is live by now.
for late in moved live; do
  reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; : > "$TMP/start-cut"; poll; poll; : > "$TMP/hold-fails"; poll
  grep -q 'cut-untold' "$TMP/s/state" || bad "$late: no record of the hold that failed: $(cat "$TMP/s/state")"
  rm "$TMP/hold-fails" "$TMP/start-cut"
  if [ "$late" = moved ]; then echo "$Cc" > "$TMP/remote"; echo "$Cc" > "$TMP/held"; else echo "$Bc" > "$TMP/live"; echo "$Bc" > "$TMP/last"; echo "$A" > "$TMP/held"; fi
  was="$(cat "$TMP/held")"; poll; poll
  [ "$(cat "$TMP/held")" = "$was" ] && [ "$(alerts)" -eq 0 ] && ! grep -qs 'cut-untold' "$TMP/s/state" "$TMP/s/run-state" && ok "a late hold is dropped ($late)" || bad "$late: held $(cat "$TMP/held"), alerts $(alerts)"
done
# 8d. The poll was ended with the run, by a restart or a power cut: its record says started.
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"
printf '%s\tstarted\t1\t%s\n' "$Bc" "$(date +%s)" > "$TMP/s/state"
: > "$TMP/net-down"; poll; poll; rm "$TMP/net-down"; : > "$TMP/start-moves"
poll
[ "$(starts)" -eq 1 ] && [ "$(alerts)" -eq 0 ] && ok "a commit whose run left no result is started again" || bad "starts $(starts), $(cat "$TMP/out")"
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"
for _ in 1 2 3 4; do
  rm -f "$TMP/s/at-start"; poll
  # What the record says when the power goes while the deploy runs.
  if [ -e "$TMP/s/at-start" ]; then cp "$TMP/s/at-start" "$TMP/s/state"; rm -f "$TMP/s/run-state"; fi
done
[ "$(starts)" -eq 3 ] && [ "$(alerts)" -eq 1 ] && ok "a commit whose runs stop the server is given up after three" || bad "starts $(starts), alerts $(alerts)"
# The run had switched the release and not finished: it is finished.
reset; echo "$Bc" > "$TMP/remote"; echo "$Bc" > "$TMP/live"; echo "$A" > "$TMP/last"
poll; [ "$(starts)" -eq 0 ] || bad "a live commit was started without an interrupted run"
printf '%s\tstarted\t1\t%s\n' "$Bc" "$(date +%s)" > "$TMP/s/state"
poll; [ "$(starts)" -eq 1 ] && ok "a commit that is live but was not brought up is finished" || bad "not finished: $(cat "$TMP/out")"
# 8e. A failure is final only once an alert was handed over.
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; : > "$TMP/start-fails"; : > "$TMP/no-notice"; : > "$TMP/notify-dies"
poll; poll
[ "$(starts)" -eq 1 ] && [ "$(alerts)" -eq 0 ] && grep -q 'failed-untold' "$TMP/s/state" && ok "a failure that nobody was told of is recorded as that" || bad "state: $(cat "$TMP/s/state")"
rm -f "$TMP/notify-dies"; echo "$Bc" > "$TMP/live"; : > "$TMP/net-down"; poll; poll
[ "$(starts)" -eq 1 ] && [ "$(alerts)" -eq 1 ] && grep -q 'Auto-deploy failed for commit bbbbbbb' "$TMP/sent" && ok "the next poll sends the alert, once" || bad "alerts $(alerts): $(cat "$TMP/sent")"
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; : > "$TMP/unsigned"; : > "$TMP/notify-dies"; poll
rm -f "$TMP/notify-dies"; poll; poll
[ "$(alerts)" -eq 1 ] && ok "a refusal whose alert was cut off is alerted at the next poll, once" || bad "alerts $(alerts)"

# 9. Switched off, or a drill box.
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; : > "$TMP/timer-off"
poll
[ "$(starts)" -eq 0 ] && ok "no poll when automatic deploys are switched off" || bad "polled with the timer off"
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; : > "$TMP/drill"
poll
[ "$(starts)" -eq 0 ] && ok "no poll on a drill box" || bad "polled on a drill box"
rm -f "$TMP/drill"

# 10. Two polls at once start auto-deploy once.
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; echo 2 > "$TMP/start-sleep"; : > "$TMP/start-moves"
poll & first=$!
sleep 0.5
poll
wait "$first"
[ "$(starts)" -eq 1 ] && ok "two polls at once start one deploy" || bad "concurrent polls started $(starts)"

# 11. A tampered record is ignored, not trusted.
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; : > "$TMP/start-moves"
printf 'garbage\tfailed\tx\ty\n' > "$TMP/s/state"
poll
[ "$(starts)" -eq 1 ] && ok "a record for another or malformed commit does not stop a deploy" || bad "malformed record blocked the deploy"
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; : > "$TMP/start-moves"
ln -s /etc/passwd "$TMP/s/state"
poll
[ "$(starts)" -eq 1 ] && [ -f /etc/passwd ] && ok "a symlink in place of the record is not followed" || bad "symlink record"


# 11. A check that did not finish (a timeout, a busy lock, status 2 for a commit not yet in
# the mirror, a fault) is not a refusal:
# no record of refusal, no alert, and the next poll asks again.
for rc in 124 75 2 137; do
  reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; echo "$rc" > "$TMP/check-rc"
  for _ in 1 2 3; do poll; done
  [ "$(alerts)" -eq 0 ] && [ "$(starts)" -eq 0 ] && ! grep -q refused "$TMP/s/state" 2>/dev/null \
    && ok "check-commit status $rc is retried, never recorded as a refusal" || bad "status $rc: alerts $(alerts) starts $(starts) state $(cat "$TMP/s/state" 2>/dev/null)"
  [ "$(grep -c '^vps-release check-commit' "$TMP/calls")" -eq 3 ] && ok "status $rc: the check is asked again at each poll" || bad "status $rc: $(grep -c '^vps-release check-commit' "$TMP/calls") checks"
  rm -f "$TMP/check-rc"; : > "$TMP/start-moves"; poll
  [ "$(starts)" -eq 1 ] && ok "status $rc: the commit deploys once the check passes" || bad "status $rc: not started afterwards"
done

# 12. Neither state file can be written: nothing is started and nothing is alerted.
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"
for _ in 1 2 3; do poll VPS_DEPLOY_POLL_STATE="$TMP/nodir/x/state" VPS_DEPLOY_POLL_RUN_STATE="$TMP/nodir/y/state"; done
[ "$(starts)" -eq 0 ] && ok "a commit is not started when its record cannot be written" || bad "started with no record: $(starts)"
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; : > "$TMP/unsigned"
for _ in 1 2 3; do poll VPS_DEPLOY_POLL_STATE="$TMP/nodir/x/state" VPS_DEPLOY_POLL_RUN_STATE="$TMP/nodir/y/state"; done
[ "$(alerts)" -eq 0 ] && ok "a refusal is not alerted when its record cannot be written" || bad "alerted $(alerts) times with no record"

# 13. The disk copy is lost but /run holds the record: still one alert, not one per poll.
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; : > "$TMP/unsigned"
for _ in 1 2 3 4 5 6; do poll VPS_DEPLOY_POLL_STATE="$TMP/nodir/x/state"; done
[ "$(alerts)" -eq 1 ] && ok "with the disk record unwritable, /run keeps a refusal to one alert" || bad "alerts: $(alerts)"
# ... and the other way round: the /run copy missing, the disk copy used.
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; : > "$TMP/unsigned"
for _ in 1 2 3 4; do poll VPS_DEPLOY_POLL_RUN_STATE="$TMP/nodir/y/state"; done
[ "$(alerts)" -eq 1 ] && ok "with /run unwritable, the disk record keeps a refusal to one alert" || bad "alerts: $(alerts)"

# 14. An upstream that stays silent: one alert after six polls in a row, one per outage.
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; : > "$TMP/net-down"
for _ in 1 2 3 4 5; do poll; done
[ "$(alerts)" -eq 0 ] && ok "five silent polls send no alert" || bad "alerted early: $(cat "$TMP/sent")"
poll
[ "$(alerts)" -eq 1 ] && grep -q 'cannot reach its repository' "$TMP/sent" && grep -q 'Connection timed out' "$TMP/sent" && ok "the sixth silent poll alerts once, with the reason" || bad "sixth poll: $(cat "$TMP/sent")"
for _ in 1 2 3 4 5 6 7 8; do poll; done
[ "$(alerts)" -eq 1 ] && ok "a long outage sends one alert, not one per poll" || bad "outage alerts: $(alerts)"
rm -f "$TMP/net-down"; poll
for _ in 1 2 3 4 5 6; do : > "$TMP/net-down"; poll; done
[ "$(alerts)" -eq 2 ] && ok "a new outage after an answer alerts again" || bad "second outage alerts: $(alerts)"
# A busy release lock is a deploy at work, not an outage.
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; : > "$TMP/lock-busy"
for _ in 1 2 3 4 5 6 7 8; do poll; done
[ "$(alerts)" -eq 0 ] && ok "a busy release lock never counts as an outage" || bad "alerted on a busy lock"
# An answer in between resets the count.
reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"
for _ in 1 2 3 4 5; do : > "$TMP/net-down"; poll; done
rm -f "$TMP/net-down"; echo "$A" > "$TMP/remote"; poll
for _ in 1 2 3 4 5; do : > "$TMP/net-down"; poll; done
[ "$(alerts)" -eq 0 ] && ok "five silent polls, an answer, then five more send no alert" || bad "count not reset: $(alerts)"

# 15. A deploy that was not finished, while the branch is at the live release:
# the unit that finishes one is started, also when the repository does not answer.
cut_off() { reset; echo "$A" > "$TMP/remote"; echo "$A" > "$TMP/live"; echo "$1" > "$TMP/j/$2"; }
for f in current converge; do
  cut_off 20261224T000000Z-0123abcd "$f"; : > "$TMP/start-finishes"; : > "$TMP/net-down"; : > "$TMP/deploy.lock"
  poll
  [ "$(resumes)" -eq 1 ] && [ "$(starts)" -eq 0 ] && ok "journal/$f starts the finish of the deploy" || bad "journal/$f: $(cat "$TMP/calls" "$TMP/out")"
  rm -f "$TMP/net-down"; poll
  [ "$(resumes)" -eq 1 ] && [ ! -e "$TMP/s/resume" ] && [ ! -e "$TMP/s/run-resume" ] && ok "journal/$f: once finished, nothing is started and no record is left" || bad "journal/$f: started again or left a record"
done
# A deploy that is at work holds the lock, and is left alone.
cut_off 20261224T000000Z-0123abcd current
( flock 9; : > "$TMP/s/locked"; sleep 2 ) 9>"$TMP/deploy.lock" & holder=$!
while [ ! -e "$TMP/s/locked" ]; do sleep 0.1; done
poll
[ "$(resumes)" -eq 0 ] && ok "a deploy that holds the lock is left alone" || bad "started beside a running deploy"
wait "$holder"; poll
[ "$(resumes)" -eq 1 ] && ok "and is finished once the lock is free" || bad "not started after the lock was free: $(cat "$TMP/out")"
# One that stays unfinished is started twice, not at every poll, and the
# branch is still looked at.
cut_off 20261224T000000Z-0123abcd current; : > "$TMP/start-fails"
poll; poll
[ "$(resumes)" -eq 1 ] && ok "no second start inside the wait" || bad "starts: $(resumes)"
for _ in 1 2 3; do poll VPS_DEPLOY_POLL_RETRY_AFTER=0; done
[ "$(resumes)" -eq 2 ] && ok "one more start after the wait, and no third" || bad "starts: $(resumes)"
echo 20261224T000100Z-0123abcd > "$TMP/j/current"; poll VPS_DEPLOY_POLL_RETRY_AFTER=0
[ "$(resumes)" -eq 2 ] && ok "a new name within the day is not counted afresh" || bad "starts: $(resumes)"
printf '%s\tstarted\t2\t%s\n' 20261223T000000Z-0123abcd "$(($(date +%s) - 90000))" | tee "$TMP/s/resume" > "$TMP/s/run-resume"; poll
[ "$(resumes)" -eq 3 ] && ok "another unfinished deploy later is counted afresh" || bad "starts: $(resumes)"
rm -f "$TMP/start-fails"; echo "$Bc" > "$TMP/remote"; : > "$TMP/start-moves"; poll
[ "$(starts)" -eq 1 ] && ok "a new commit is still deployed while one is unfinished" || bad "a new commit was not started: $(cat "$TMP/out")"
# A start that waited for a busy lock is no try.
cut_off 20261224T000000Z-0123abcd current; echo 75 > "$TMP/status"
for _ in 1 2 3; do poll VPS_DEPLOY_POLL_RETRY_AFTER=0; done
[ "$(resumes)" -eq 3 ] && ok "a start that waited for a busy lock does not count" || bad "starts: $(resumes)"
rm "$TMP/status"; for _ in 1 2 3; do poll VPS_DEPLOY_POLL_RETRY_AFTER=0; done
[ "$(resumes)" -eq 5 ] && ok "and two that did run do" || bad "starts: $(resumes)"
# A start that could not read a repository is no try either. The next start
# waits until the repository answers, and the outage is alerted once.
cut_off 20261224T000000Z-0123abcd current; echo 69 > "$TMP/status"; : > "$TMP/net-down"
echo "the server repository could not be read: no answer" > "$TMP/offline"
for _ in 1 2 3 4 5 6 7 8; do poll VPS_DEPLOY_POLL_RETRY_AFTER=0; done
[ "$(resumes)" -eq 1 ] && [ "$(alerts)" -eq 1 ] && ok "without contact the unit is started once, and one alert is sent" || bad "starts: $(resumes), alerts: $(alerts)"
rm "$TMP/net-down"; echo 1 > "$TMP/status"; poll
[ "$(resumes)" -eq 2 ] && ok "it is started again as soon as the repository answers" || bad "starts: $(resumes)"
for _ in 1 2 3; do poll VPS_DEPLOY_POLL_RETRY_AFTER=0; done
[ "$(resumes)" -eq 3 ] && ok "and the start without contact was not counted" || bad "starts: $(resumes)"
grep -q 'is not finished, so an app may be closed or stopped' "$TMP/sent" && ! grep -q 'apps keep running' "$TMP/sent" \
  && ok "the alert says that an app may be closed or stopped" || bad "the alert: $(cat "$TMP/sent")"
# 69 without a reason from vps-release is the status of an earlier run.
cut_off 20261224T000000Z-0123abcd current; echo 69 > "$TMP/status"
for _ in 1 2 3 4 5 6 7 8; do poll VPS_DEPLOY_POLL_RETRY_AFTER=0; done
[ "$(resumes)" -eq 2 ] && [ "$(alerts)" -eq 0 ] && ok "a stale 69 counts as a start, and alerts nobody" || bad "starts: $(resumes), alerts: $(alerts)"
# The server repository answers with a new commit and the scaffold's does not,
# and the live release does not come up: the bring-up is not repeated at each poll.
for wait in 900 0; do
  cut_off 20261224T000000Z-0123abcd converge; echo "$Bc" > "$TMP/remote"; echo 8 > "$TMP/status"
  echo "the scaffold repository could not be read: no answer" > "$TMP/offline"
  for _ in $(seq 20); do poll VPS_DEPLOY_POLL_RETRY_AFTER="$wait"; done
  if [ "$wait" -eq 900 ]; then
    [ "$(($(resumes) + $(starts)))" -le 2 ] && ok "a bring-up that fails without contact is started twice at most in 20 polls" || bad "starts: $(resumes) and $(starts)"
  else
    [ "$(resumes)" -eq 2 ] && [ "$(starts)" -eq 2 ] && ok "and each unit twice at most after the wait" || bad "starts: $(resumes) and $(starts)"
  fi
  [ "$(alerts)" -eq 1 ] && ok "one alert is sent for the outage, though the starts are used up" || bad "alerts: $(alerts)"
done
grep -q 'tries again at the next daily automatic deploy' "$TMP/sent" && ok "and it says when the server tries again" || bad "the alert: $(cat "$TMP/sent")"
# Once the live release has come up, the waiting commit is started again.
rm "$TMP/j/converge"; poll
[ "$(starts)" -eq 3 ] && ok "a bring-up that succeeded gives the waiting commit its starts back" || bad "starts: $(starts)"
rm "$TMP/offline"; : > "$TMP/start-moves"; poll
[ "$(starts)" -eq 4 ] && [ "$(cat "$TMP/live")" = "$Bc" ] && ok "and it is deployed as soon as the repository answers" || bad "starts: $(starts), live: $(cat "$TMP/live")"
# The start itself may bring the live release up without contact.
cut_off 20261224T000000Z-0123abcd converge; echo "$Bc" > "$TMP/remote"
printf '%s\tunfinished\t1\t%s\n' "$Bc" "$(($(date +%s) - 1000))" | tee "$TMP/s/state" > "$TMP/s/run-state"
printf '%s\tstarted\t2\t%s\n' 20261224T000000Z-0123abcd "$(date +%s)" | tee "$TMP/s/resume" > "$TMP/s/run-resume"
echo "the scaffold repository could not be read: no answer" > "$TMP/offline"; : > "$TMP/start-finishes"; poll
[ "$(starts)" -eq 1 ] && [ "$(cut -f2,3 "$TMP/s/state")" = "$(printf 'offline\t0')" ] && ok "a start that brings the live release up leaves no attempt counted" || bad "the record: $(cat "$TMP/s/state")"
# auto-deploy that ended at its own fetch has tried nothing.
cut_off 20261224T000000Z-0123abcd converge; echo "$Bc" > "$TMP/remote"
printf '%s\tstarted\t2\t%s\n' 20261224T000000Z-0123abcd "$(date +%s)" | tee "$TMP/s/resume" > "$TMP/s/run-resume"
echo "the server repository could not be read: no answer" > "$TMP/offline-fetch"
for _ in 1 2 3; do poll; done
[ "$(starts)" -eq 3 ] && [ "$(cut -f2,3 "$TMP/s/state")" = "$(printf 'offline\t0')" ] && ok "a deploy that ended at its fetch does not count as a start" || bad "starts: $(starts), record: $(cat "$TMP/s/state")"
# The shell path cannot finish one, and an unwritable record starts nothing.
cut_off 20261224T000000Z-0123abcd current; : > "$TMP/engine-off"; poll
[ "$(resumes)" -eq 0 ] && ok "nothing is started with the engine switched off" || bad "started with the engine off"
cut_off 20261224T000000Z-0123abcd current; echo DEPLOY_ENGINE=shell > "$TMP/release.env"; poll
[ "$(resumes)" -eq 0 ] && ok "nothing is started when the shell deploys" || bad "started with the shell path"
cut_off 20261224T000000Z-0123abcd current
poll VPS_DEPLOY_POLL_RESUME_STATE="$TMP/no/x" VPS_DEPLOY_POLL_RESUME_RUN_STATE="$TMP/no/y"
[ "$(resumes)" -eq 0 ] && ok "nothing is started when its record cannot be written" || bad "started with no record"
reset

# A new server whose first site play has not finished: nothing is asked,
# recorded or started, and the commit is taken up once it has.
printf '#!/bin/sh\ncat "%s/first-state"\n' "$TMP" > "$B/vps-host-apply"; chmod +x "$B/vps-host-apply"
cp "$HERE/vps-first-play-gate" "$B/gate"; chmod +x "$B/gate"
gated() { poll VPS_DEPLOY_POLL_GATE="$B/gate" VPS_FIRST_PLAY_RECORD="$TMP/first" VPS_FIRST_PLAY_APPLIED="$TMP/applied" VPS_FIRST_PLAY_HOST_APPLY="$B/vps-host-apply" VPS_FIRST_PLAY_NOTIFY="$B/vps-notify" VPS_FIRST_PLAY_TOLD="$TMP/s/told"; }
first_poll() { : > "$TMP/first"; gated; }
for state in running failed interrupted unknown ""; do
  reset; echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; echo "$state" > "$TMP/first-state"
  first_poll
  [ ! -s "$TMP/calls" ] && [ ! -e "$TMP/s/state" ] && ok "a first play that is '$state' holds the poll" || bad "polled during a first play ('$state'): $(cat "$TMP/calls")"
done
echo finished > "$TMP/first-state"; first_poll
[ "$(starts)" -eq 1 ] && ok "a finished first play lets the poll go on" || bad "the poll is held after a finished first play"

# When the question fails the poll waits, and one alert says so until there is an answer.
question() { echo "$Bc" > "$TMP/remote"; echo "$A" > "$TMP/live"; }
reset; question; : > "$TMP/first-state"
for _ in 1 2 3; do first_poll; done
[ "$(starts)" -eq 0 ] && [ "$(alerts)" -eq 1 ] && ok "a question that fails sends one alert" || bad "a question that fails three times: $(starts) deploys, $(alerts) alerts"
echo unknown > "$TMP/first-state"; first_poll
[ "$(alerts)" -eq 1 ] && ok "and none again while it lasts" || bad "the alert was repeated"
echo failed > "$TMP/first-state"; first_poll; echo unknown > "$TMP/first-state"; first_poll
[ "$(alerts)" -eq 2 ] && ok "an answer in between lets the next one through" || bad "$(alerts) alerts after an answer"
rm "$B/vps-host-apply"; reset; question; first_poll
[ "$(starts)" -eq 0 ] && [ "$(alerts)" -eq 1 ] && ok "a missing vps-host-apply sends the alert too" || bad "a missing vps-host-apply: $(starts) deploys, $(alerts) alerts"
# A record that says "succeeded" needs no answer.
reset; question; echo "2 succeeded $Bc $Cc - " > "$TMP/first"; gated
[ "$(starts)" -eq 1 ] && [ "$(alerts)" -eq 0 ] && ok "a first play that succeeded never holds a deploy" || bad "held after a first play that succeeded: $(cat "$TMP/out")"

# With no record, a site play must have recorded what it applied. Nobody is
# told of a wait until it has lasted two hours, and then once.
unrecorded() { reset; question; rm -f "$TMP/first"; }
unrecorded; rm -f "$TMP/applied"; touch "$B/gate"; gated
: > "$TMP/applied"; gated
[ ! -s "$TMP/calls" ] && [ "$(alerts)" -eq 0 ] && ok "a server that no site play has finished on waits, and says nothing at first" || bad "before any site play: $(cat "$TMP/calls"), $(alerts) alerts"
touch -t "$(date -d '3 hours ago' +%Y%m%d%H%M 2>/dev/null || date -v-3H +%Y%m%d%H%M)" "$B/gate"
mv "$B/vps-notify" "$B/held"; gated; mv "$B/held" "$B/vps-notify"
[ "$(starts)" -eq 0 ] && [ "$(alerts)" -eq 0 ] || bad "a server with no vps-notify: $(starts) deploys, $(alerts) alerts"
gated; gated
[ "$(starts)" -eq 0 ] && [ "$(alerts)" -eq 1 ] && grep -q 'provision.sh or restore.sh' "$TMP/sent" && ok "one alert after two hours says how to finish the setup" || bad "a long wait: $(starts) deploys, $(cat "$TMP/sent")"
echo "$A" > "$TMP/applied"; gated
[ "$(starts)" -eq 1 ] && [ "$(alerts)" -eq 1 ] && [ ! -e "$TMP/s/told" ] && ok "a server where a site play has finished deploys with no record of a first one" || bad "a finished server is held: $(cat "$TMP/out")"

# A restore that did not finish: the poll starts nothing, and sends one alert
# a day until its record is gone.
mkdir -p "$TMP/records"; cp "$HERE/vps-restore-gate" "$B/restore-gate"; chmod +x "$B/restore-gate"
held() { poll VPS_DEPLOY_POLL_RESTORE_GATE="$B/restore-gate" VPS_RESTORE_RECORDS="$TMP/records" VPS_RESTORE_GATE_LOCK="$TMP/deploy.lock" VPS_RESTORE_GATE_NOTIFY="$B/vps-notify" VPS_RESTORE_GATE_TOLD="$TMP/s/restore-told"; }
day_later() { touch -t "$(date -d '1 day ago' +%Y%m%d%H%M 2>/dev/null || date -v-1d +%Y%m%d%H%M)" "$TMP/s/restore-told"; }
reset; question; : > "$TMP/records/photos"
held; held
[ "$(starts)" -eq 0 ] && [ "$(alerts)" -eq 1 ] && grep -q -- '--service photos --give-up' "$TMP/sent" && ok "a restore that did not finish holds the poll, and one alert says what to do" || bad "after a restore that did not finish: $(starts) deploys, $(alerts) alerts"
day_later; held
[ "$(starts)" -eq 0 ] && [ "$(alerts)" -eq 2 ] && ok "a day later the alert is sent again" || bad "a day later: $(alerts) alerts"
rm "$TMP/records/photos"; held
[ "$(starts)" -eq 1 ] && [ "$(alerts)" -eq 2 ] && [ ! -e "$TMP/s/restore-told" ] && ok "once the record is gone the poll deploys" || bad "after the record: $(starts) deploys, $(alerts) alerts"
if command -v flock >/dev/null && flock --version 2>/dev/null | grep -q util-linux; then
  reset; question; : > "$TMP/records/photos"
  exec 8>"$TMP/deploy.lock"; flock 8; held; exec 8>&-
  [ "$(starts)" -eq 0 ] && [ "$(alerts)" -eq 0 ] && ok "while a restore runs the poll waits, and sends no alert" || bad "during a restore: $(starts) deploys, $(alerts) alerts"
fi

# While a lock file cannot be used, every poll fails, and one alert a day names
# the file. The stand-in for systemd-tmpfiles refuses the files named in "odd".
cat > "$B/systemd-tmpfiles" <<STUB
#!/bin/sh
for a in "\$@"; do case "\$a" in --prefix=*) ! grep -qxF "\${a#--prefix=}" "$TMP/odd" || exit 73 ;; esac; done
STUB
chmod +x "$B/systemd-tmpfiles"; : > "$TMP/locks.conf"
locked() {  # locked [VAR=VALUE...]: one poll, and its status in rc
  rc=0; env PATH="$B:$PATH" VPS_DEPLOY_POLL_RELEASE="$B/vps-release" VPS_DEPLOY_POLL_NOTIFY="$B/vps-notify" VPS_DEPLOY_POLL_CONF="$TMP/release.env" VPS_DRILL_MARKER="$TMP/drill" \
    VPS_DEPLOY_POLL_STATE="$TMP/s/state" VPS_DEPLOY_POLL_RUN_STATE="$TMP/s/run-state" VPS_DEPLOY_POLL_FAILS="$TMP/s/fails" VPS_DEPLOY_POLL_LOCK="$TMP/lock" \
    VPS_DEPLOY_POLL_LOCKS_CONF="$TMP/locks.conf" VPS_DEPLOY_POLL_LOCK_TOLD="$TMP/s/lock-told" VPS_DEPLOY_POLL_LOCK_TOLD_DISK="$TMP/s/lock-told-disk" \
    "$@" bash "$HERE/vps-deploy-poll" > "$TMP/out" 2>&1 || rc=$?
}
yesterday="$(date -d '1 day ago' +%Y%m%d%H%M 2>/dev/null || date -v-1d +%Y%m%d%H%M)"
reset; echo "$A" > "$TMP/remote"; echo "$A" > "$TMP/live"; echo "$TMP/lock" > "$TMP/odd"
locked; one=$rc; locked; two=$rc; locked
[ "$one $two $rc $(starts) $(alerts)" = "1 1 1 0 1" ] && ok "while the poll's lock cannot be used every poll fails, and one alert goes out" || bad "an unusable poll lock: $one $two $rc, $(starts) deploys, $(alerts) alerts"
grep -qF "$TMP/lock cannot be used" "$TMP/sent" && grep -q 'daily automatic deploy still runs' "$TMP/sent" && ok "the alert names the lock and says that the daily deploy still runs" || bad "the alert says: $(cat "$TMP/sent")"
touch -t "$yesterday" "$TMP/s/lock-told"; locked; locked
[ "$rc $(alerts)" = "1 2" ] && ok "a day later the alert is sent again, once" || bad "a day later: $rc, $(alerts) alerts"
: > "$TMP/odd"; locked
[ "$rc" -eq 0 ] && [ ! -e "$TMP/s/lock-told" ] && ok "once the lock can be used the poll succeeds and the mark is gone" || bad "after the lock: $rc"
reset; echo /run/vps-release.lock > "$TMP/odd"; locked; locked
[ "$rc $(alerts)" = "1 1" ] && grep -q 'No deploy can run either' "$TMP/sent" && ok "for the release lock the alert says that no deploy can run" || bad "an unusable release lock: $rc, $(cat "$TMP/sent")"
reset; locked VPS_DEPLOY_POLL_LOCK_TOLD="$TMP/none/told"; locked VPS_DEPLOY_POLL_LOCK_TOLD="$TMP/none/told"
[ "$rc $(alerts)" = "1 1" ] && ok "with no room for the mark in /run it goes on the disk, and one alert goes out" || bad "no mark in /run: $rc, $(alerts) alerts"
: > "$TMP/odd"; reset; echo "$A" > "$TMP/live"; : > "$TMP/net-down"; locked; one=$rc; locked
[ "$one $rc $(alerts)" = "0 0 0" ] && ok "a short network fault neither fails the poll nor sends an alert" || bad "a network fault: $one $rc, $(cat "$TMP/sent")"
rm "$B/systemd-tmpfiles"

[ "$fails" -eq 0 ] && echo "all vps-deploy-poll tests passed" || { echo "$fails failed"; exit 1; }
