#!/bin/bash
# Tests for the git network steps of vps-release, auto-deploy and
# vps-deploy-poll, with a stand-in for ssh. Run as root in a throwaway Ubuntu
# container:
#   docker run --rm -v "$PWD/ansible/roles/deploy-user/files":/t:ro \
#     ubuntu:24.04 bash /t/test_vps_release_network.sh
# shellcheck disable=SC2015,SC2016  # fail ends the script, and the stand-ins expand their own variables
set -euo pipefail
if ! command -v git >/dev/null || ! command -v ssh >/dev/null; then
  for mirror in default azure; do
    if [ "$mirror" = azure ]; then
      sed -i -E 's#http://(archive|security)\.ubuntu\.com#http://azure.archive.ubuntu.com#g' /etc/apt/sources.list.d/ubuntu.sources
    fi
    apt-get update -qq >/dev/null && apt-get install -y -qq git openssh-client util-linux >/dev/null && break
  done
fi
fail() { echo "FAIL: $*"; exit 1; }
ok() { echo "ok: $*"; }

install -m 0755 /t/vps-release /t/auto-deploy /t/vps-deploy-poll /usr/local/sbin/
mkdir -p /etc/vps-scaffold /var/lib/vps-deploy /srv
: >/etc/vps-scaffold/deploy-key; : >/etc/vps-scaffold/known_hosts
printf 'REPO_URL=git@github.com:o/clinic.git\nBRANCH=main\nVERIFY_SIGNATURE=0\n' >/etc/vps-scaffold/release.env
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.org GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.org
git init -q -b main /srv/work; git init -q --bare -b main /srv/origin.git
commit() { head -c 300000 /dev/urandom | base64 >/srv/work/f; git -C /srv/work add f; git -C /srv/work commit -q -m "$1"; git -C /srv/work push -q /srv/origin.git main; git -C /srv/work rev-parse HEAD; }
M=/var/lib/vps-deploy/repo.git
ref() { git --git-dir="$M" rev-parse -q --verify refs/remotes/origin/main 2>/dev/null || echo none; }

# The stand-in for ssh. /tmp/ssh has one word for each connection to come;
# with none left it works. ssh-log has the arguments of each connection.
cat >/usr/local/sbin/ssh <<'S'
#!/bin/bash
echo "$*" >>/tmp/ssh-log
mode="$(head -n1 /tmp/ssh 2>/dev/null)"; sed -i 1d /tmp/ssh 2>/dev/null
case "$mode" in
  silent) sleep 987 ;;
  noconnect) echo "ssh: connect to host github.com port 22: Connection timed out" >&2; exit 255 ;;
  half) git upload-pack /srv/origin.git | { head -c 100000; sleep 987; } ;;
  *) exec git upload-pack /srv/origin.git ;;
esac
S
chmod 0755 /usr/local/sbin/ssh
next() { : >/tmp/ssh-log; printf '%s\n' "$@" >/tmp/ssh; }
left() { pgrep -f 'sleep 987|git.*(fetch|ls-remote)' >/dev/null; }
tries() { wc -l </tmp/ssh-log; }
export VPS_RELEASE_NET_LIMIT=2

c1="$(commit one)"
next; [[ "$(vps-release remote-head)" == "$c1" && "$(vps-release fetch)" == "$c1" ]] || fail "a repository that answers was not read"
opts="$(grep -oE -- '-o (ConnectTimeout|ServerAliveInterval|ServerAliveCountMax)=[0-9]+' /tmp/ssh-log | sort | uniq -c | sed 's/^ *//')"
[[ "$opts" == $'2 -o ConnectTimeout=20\n2 -o ServerAliveCountMax=4\n2 -o ServerAliveInterval=15' ]] || fail "ssh options: $opts"
/usr/bin/ssh -G -F /dev/null -o ConnectTimeout=20 -o ServerAliveInterval=15 -o ServerAliveCountMax=4 github.com | grep -qx 'serveraliveinterval 15' || fail "the real ssh does not take the options"
ok "every connection has a limit for connecting and one for silence"

c2="$(commit two)"
for mode in silent noconnect half; do
  for cmd in remote-head fetch prepare; do
    next "$mode" "$mode"; rc=0; t0=$(date +%s)
    vps-release "$cmd" >/tmp/out 2>/tmp/err || rc=$?
    [[ $rc == 69 && ! -s /tmp/out && "$(tries)" == 2 ]] || fail "$mode, $cmd: status $rc, $(tries) tries, printed '$(cat /tmp/out)': $(cat /tmp/err)"
    (( $(date +%s) - t0 <= 20 )) || fail "$mode, $cmd: took too long"
    grep -q 'trying once more' /tmp/err && grep -q 'could not be read in two tries' /tmp/err || fail "$mode, $cmd: no line for the journal: $(cat /tmp/err)"
    if left; then fail "$mode, $cmd: a git or ssh is still running"; fi
    [[ "$(ref)" == "$c1" ]] || fail "$mode, $cmd: the mirror moved to $(ref)"
  done
done
[[ ! -d /opt/deploy-releases ]] || [[ -z "$(ls -A /opt/deploy-releases)" ]] || fail "a release was made from a repository that was not read"
ok "a silent, an absent and an interrupted connection each end the run with 69 after two tries, and the mirror stays"
vps-release status >/tmp/out; grep -q '^server repository: not read since .*, last tried .*: ' /tmp/out || fail "status does not show the outage: $(cat /tmp/out)"
[[ "$(vps-release no-contact 0 prepare)" == "the server repository could not be read: "* && -z "$(vps-release no-contact 0 switch)" \
   && -z "$(vps-release no-contact $(( $(date +%s) + 60 )))" ]] || fail "no-contact"
ok "status shows the outage and its reason"

for mode in silent noconnect half; do
  next "$mode"; git --git-dir="$M" update-ref refs/remotes/origin/main "$c1"
  [[ "$(vps-release fetch 2>/dev/null)" == "$c2" && "$(tries)" == 2 ]] || fail "$mode: the second try did not work"
done
[[ "$(vps-release status)" == *"server repository: last answered "* ]] || fail "status still shows the outage: $(vps-release status)"
ok "a second try that works is a normal run"

# Killed in the middle: with SIGTERM nothing goes on; after SIGKILL (a power
# cut leaves the same) the lock files and the partial pack stop no later run.
c3="$(commit three)"
export VPS_RELEASE_NET_LIMIT=60
next silent; setsid vps-release fetch >/dev/null 2>&1 & sleep 1.5; group="$(pgrep -o -f 'vps-release fetch')"
kill -TERM -- "-$group"; wait || true; sleep 1
if left; then fail "a git or ssh outlived a run ended by SIGTERM"; fi
next half; setsid vps-release fetch >/dev/null 2>&1 & sleep 1.5
for p in $(pgrep -f 'vps-release fetch|sleep 987|git.*(fetch|index-pack|upload-pack)'); do kill -KILL "$p" 2>/dev/null || true; done
wait || true
touch "$M/refs/remotes/origin/main.lock" "$M/packed-refs.lock" "$M/HEAD.lock" "$M/objects/pack/tmp_pack_left"
[[ "$(ref)" == "$c2" ]] || fail "a killed fetch moved the mirror"
next; [[ "$(vps-release fetch)" == "$c3" ]] || fail "the run after a kill did not work"
[[ -z "$(find "$M" -name '*.lock' -o -name 'tmp_pack_*')" ]] || fail "leftovers of the killed run are still there"
fsck="$(git --git-dir="$M" fsck --no-dangling 2>&1 | grep -v 'HEAD points to something strange' || true)"
[[ -z "$fsck" ]] || fail "the mirror is damaged: $fsck"
ok "a run killed in the middle stops nothing afterwards"

# The poll with the real auto-deploy. The deploy itself is a stand-in that
# prepares the release, as both deploy paths do.
export VPS_RELEASE_NET_LIMIT=2
printf '#!/bin/bash\nprintf "%%s\\n" "$1" "$2" >>/tmp/sent\n' >/usr/local/bin/vps-notify
printf '#!/bin/bash\nset -e\nd="$(vps-release prepare)"\nln -sfn "$d" /opt/deploy\nsed -n "s/^commit=//p" "$d/.release" >/var/lib/vps-deploy/last-deployed\n' >/usr/local/sbin/vps-deploy
printf '#!/bin/bash\ncase "$1" in show) echo inactive ;; start) shift; exec /usr/local/sbin/auto-deploy >>/tmp/unit 2>&1 ;; esac\n' >/usr/local/sbin/systemctl
chmod 0755 /usr/local/bin/vps-notify /usr/local/sbin/vps-deploy /usr/local/sbin/systemctl
: >/tmp/sent
next; vps-deploy-poll >/tmp/out 2>&1; [[ "$(vps-release current)" == "$c3" ]] || fail "the poll did not deploy: $(cat /tmp/out /tmp/unit)"
c4="$(commit four)"; : >/tmp/sent
# The connections of one poll: the question, the poll's fetch, auto-deploy's fetch, the deploy's.
for steps in "silent silent" "ok silent silent" "ok ok silent silent" "ok ok ok silent silent"; do
  # shellcheck disable=SC2086
  next $steps; : >/tmp/unit
  vps-deploy-poll >/tmp/out 2>&1 || fail "$steps: the poll failed"
  [[ "$(vps-release current)" == "$c3" && ! -s /tmp/sent ]] || fail "$steps: something was deployed or alerted: $(cat /tmp/sent)"
  grep -q 'could not be read' /tmp/out || fail "$steps: no line for the journal: $(cat /tmp/out /tmp/unit)"
done
[[ "$(cut -d' ' -f1 /run/vps-deploy-poll.fails)" == 4 ]] || fail "polls without contact counted: $(cat /run/vps-deploy-poll.fails)"
ok "a poll that loses contact at any of its steps alerts nobody and is counted"
next; vps-deploy-poll >/tmp/out 2>&1
[[ "$(vps-release current)" == "$c4" && ! -e /run/vps-deploy-poll.fails ]] || fail "the next poll did not deploy: $(cat /tmp/out /tmp/unit)"
{ grep -q "Auto-deploy: the server now runs ${c4:0:7}" /tmp/sent && grep -q "Commits since ${c3:0:7}\. A later one can replace an earlier one:" /tmp/sent; } || fail "the deploy was not announced: $(cat /tmp/sent)"
ok "the next poll with contact deploys the commit"

# --- A run that is ended in the middle, then a boot and a poll ----------------------
# The deploy stands still at the step /tmp/hold names. Its record in the
# engine's journal is there from the switch until the end. The unit that
# finishes a deploy rolls back to the earlier release and holds the commit.
cat >/usr/local/sbin/vps-deploy <<'D'
#!/bin/bash
set -e
J=/var/lib/vps-deploy/journal; mkdir -p "$J"
hold() { [[ "$(cat /tmp/hold 2>/dev/null)" != "$1" ]] || sleep 987; }
if [[ -e "$J/current" ]]; then
  echo resumed >>/tmp/steps
  ln -sfn "$(cat "$J/current")" /opt/deploy
  vps-release hold "$(cat "$J/tip")"; rm -f "$J/current"; exit 7
fi
d="$(vps-release prepare)"; tip="${d##*/}"
[[ "$(vps-release held)" != "$tip" ]] || exit 3
hold checks
readlink -f /opt/deploy >"$J/current"; echo "$tip" >"$J/tip"
ln -sfn "$d" /opt/deploy
hold containers
echo "$tip" >/var/lib/vps-deploy/last-deployed; rm -f "$J/current"; echo "deployed $tip" >>/tmp/steps
D
cat >/usr/local/sbin/systemctl <<'S'
#!/bin/bash
unit="${*: -1}"; [[ "$unit" == auto-deploy.service ]] && U=/run/u-auto || U=/run/u-other
case "$*" in
  is-enabled*) exit 0 ;;
  *ActiveState*) cat "$U.state" 2>/dev/null || echo inactive ;;
  *ExecMainStatus*) cat "$U.status" 2>/dev/null || echo 0 ;;
  *Result*) cat "$U.result" 2>/dev/null || echo success ;;
  *"start vps-deploy-resume.service") vps-deploy --auto >>/tmp/unit 2>&1; exit 0 ;;
  *"start auto-deploy.service")
    /usr/local/sbin/auto-deploy >>/tmp/unit 2>&1; rc=$?
    echo "$rc" >"$U.status"
    if ((rc == 0)); then echo inactive >"$U.state"; echo success >"$U.result"; exit 0; fi
    echo failed >"$U.state"; if ((rc > 128)); then echo signal; else echo exit-code; fi >"$U.result"; exit 1 ;;
esac
S
printf 'DEPLOY_ENGINE=deployd\n' >>/etc/vps-scaffold/release.env
export VPS_RELEASE_NET_LIMIT=60 VPS_DEPLOY_POLL_TOLD_WAIT=0
boot() { rm -f /run/u-* /run/vps-*; rm -f /tmp/hold /tmp/ssh; }
at_rest() { [[ -z "$(pgrep -f 'vps-deploy-poll|auto-deploy|vps-release|sleep 987')" ]]; }
for signal in TERM KILL TERM-unit; do
  for step in fetch checks containers; do
    was="$(vps-release current)"; tip="$(commit "$signal $step")"; : >/tmp/sent; : >/tmp/steps; : >/tmp/unit
    rm -f /tmp/hold; next
    if [[ $step == fetch ]]; then next ok ok silent; else echo "$step" >/tmp/hold; fi
    vps-deploy-poll >/tmp/out 2>&1 & 
    for _ in $(seq 60); do pgrep -f 'sleep 987' >/dev/null && break; sleep 0.2; done
    pgrep -f 'sleep 987' >/dev/null || fail "$signal, $step: the run did not reach the step: $(cat /tmp/out /tmp/unit)"
    case "$signal" in
      # A shutdown ends the unit first here, so the poll sees it end.
      TERM-unit) for p in $(pgrep -f '/auto-deploy|/vps-deploy --auto|/vps-release|sleep 987|git'); do [[ "$p" == "$$" ]] || kill -TERM "$p" 2>/dev/null || true; done ;;
      *) for p in $(pgrep -f 'vps-deploy-poll|auto-deploy|vps-deploy|vps-release|sleep 987|git'); do [[ "$p" == "$$" ]] || kill "-$signal" "$p" 2>/dev/null || true; done ;;
    esac
    wait || true; sleep 0.5; at_rest || fail "$signal, $step: something is still running"
    [[ ! -s /tmp/sent ]] || fail "$signal, $step: the interrupted run sent an alert: $(cat /tmp/sent)"
    boot; : >/tmp/unit
    vps-deploy-poll >/tmp/out 2>&1 || fail "$signal, $step: the poll after the boot failed"
    if [[ $step == containers ]]; then
      # The unfinished deploy is finished first, and its rollback stays.
      vps-deploy-poll >/tmp/out 2>&1
      [[ "$(cat /tmp/steps)" == resumed && "$(vps-release current)" == "$was" && "$(vps-release held)" == "$tip" ]] \
        || fail "$signal, $step: the rollback was lost: $(cat /tmp/steps /tmp/out /tmp/unit)"
      vps-release unhold; rm -f /var/lib/vps-deploy/poll-state /run/vps-deploy-poll.state
      vps-deploy-poll >/tmp/out 2>&1
    fi
    [[ "$(vps-release current)" == "$tip" ]] || fail "$signal, $step: the next poll did not deploy the commit: $(cat /tmp/out /tmp/unit /tmp/steps)"
  done
  ok "SIG$signal during the fetch, the checks and the change of containers: the next poll takes the commit again, after an unfinished deploy is finished"
done
echo "all network tests passed"
