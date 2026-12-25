#!/usr/bin/env bash
# first-run-test.sh: can a new server run its own first site play (docs/12,
# "The first site play")? The First run test workflow runs it on a virtual
# server with 1 GB of memory (.github/workflows/first-run-test.yml).
#
#   scripts/drillbox/first-run-test.sh BOX_JSON COMMIT OUT_DIR
#
# BOX_JSON is a fresh box from qemu-box.sh. COMMIT is the Machine commit to
# test, which must be this checkout and must have been pushed, because the box
# fetches its scaffold from GitHub as a server does. Ansible runs here, as it
# does on an operator's computer, and reaches the box over SSH. The steps:
#   1. bootstrap.yml and prepare-first-run.yml run from here, and the box gets
#      a signed server repo to fetch, which the box itself serves.
#      The first preparation meets a file that it cannot write, after it has
#      closed root's login. Admin must still sign in.
#      The second is killed after it has written sshd's configuration and before
#      sshd has restarted. The server must refuse to start its first play, and
#      the third preparation must leave a running sshd that refuses root.
#   2. The first attempt meets a file that it cannot write. It must be shown
#      as failed, and must not start again without --retry.
#   3. The retry runs the whole play. Whatever follows it is killed part-way
#      and every connection is closed. The play must go on, a second start must
#      join it, and provision.sh's own function must follow it to the end.
#   4. The play must be recorded as finished with both commits, under the
#      access guard, and must not start again. After a restart an administrator
#      can still sign in and the nightly run has nothing to do. The restart
#      removes the probe key that a killed check left.
# memory.tsv has the box's free memory and swap every 5 seconds, and
# summary.txt the times and the peaks. The server repo has no
# secrets/host/vars.env.sops, and GitHub does not serve it, so this does not
# test the deploy key's registration or the decryption of the settings.
#
# Exit status: 0 when it passed, 1 when it did not, 2 when the box could not
# be prepared.
# shellcheck disable=SC2016  # commands in single quotes expand on the box
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
USAGE="usage: first-run-test.sh BOX_JSON COMMIT OUT_DIR"
BOX_JSON=${1:?$USAGE} OUT=${3:?$USAGE}
COMMIT=$(git -C "$REPO" rev-parse --verify "${2:?$USAGE}^{commit}")
mkdir -p "$OUT"
OUT=$(cd "$OUT" && pwd)
WORK=$(mktemp -d "${TMPDIR:-/tmp}/first-run-test.XXXXXX")
log() { printf '%s first run test: %s\n' "$(date +%H:%M:%S)" "$*" | tee -a "$OUT/first-run-test.log" >&2; }
unready() { log "NOT TESTED: $*"; exit 2; }
failed() { log "FAIL: $*"; exit 1; }
measured() { log "$1: $2"; printf '%s\t%s\n' "$1" "$2" >>"$OUT/summary.txt"; }

# shellcheck source=scripts/drillbox/lib.sh
source "$HERE/lib.sh"
# keep copies the box's own logs here, however the test ends.
keep() {
  box_root 'for f in $(ls -tr /var/lib/vps-host-apply/logs/*.log); do echo "== $f"; cat "$f"; done' >"$OUT/plays.log" 2>&1 || true
  box_root 'journalctl --no-pager -u "vps-host-apply*" -u "vps-access-guard*"' >"$OUT/journal.log" 2>&1 || true
  box_root 'cat /var/lib/vps-access-guard/last.json' >"$OUT/guard.json" 2>/dev/null || true
  box_root 'cat /root/memory.tsv' >"$OUT/memory.tsv" 2>/dev/null || true
}
finish() {
  local rc=$?
  [[ $rc == 0 || $BOX_AS != admin ]] || keep
  rm -rf -- "${WORK:?}"
}
BOX_AS=""
trap finish EXIT
box_load "$BOX_JSON" || unready "no box"
BOX_AS="root"
box_wait_ssh 300 || unready "root cannot sign in to the new box"

# --- 1. A bootstrapped and prepared server -------------------------------------
ssh-keygen -q -t ed25519 -N '' -C first-run-test -f "$WORK/signer"
ssh-keygen -q -t ed25519 -N '' -C drill-deploy -f "$WORK/deploy"
SRV="$WORK/server"
git init -q -b main "$SRV"
mkdir "$SRV/ansible"
cat >"$SRV/ansible/inventory.yml" <<YAML
all:
  children:
    servers:
      hosts:
        first-run:
          ansible_host: 127.0.0.1
          ansible_user: admin
          deploy_user_public_key: "$(cat "$WORK/deploy.pub")"
          deploy_admin_public_key: "$(box_admin_public_key)"
          deploy_repo_url: "git@github.com:backbar-dev/drill-box-no-such-repo.git"
          deploy_allowed_signers:
            - "first-run-test@example.org $(cut -d' ' -f1,2 "$WORK/signer.pub")"
          provision_data_class: public
          notify_deadman_accept_none: true
          notify_alerts_accept_none: true
          log_export_accept_none: true
          backup_timers_enabled: false
YAML
# The play from here uses the same settings over the box's forwarded port.
sed 's/ansible_host: .*/ansible_host: '"$BOX_SSH_HOST"'/' "$SRV/ansible/inventory.yml" >"$WORK/hosts.yml"
playbook() {  # playbook NAME: run a playbook from here
  cd "$REPO/ansible" && ANSIBLE_SSH_ARGS="-F $BOX_SSH_CONFIG -C -o ControlMaster=auto -o ControlPersist=120s" \
    exec ansible-playbook -i "$WORK/hosts.yml" "$1.yml"
}
play() {  # play NAME: run a playbook and record how long it took
  local start=$SECONDS rc=0
  (playbook "$1") >>"$OUT/$1.log" 2>&1 || rc=$?
  measured "$1 from here, seconds" $((SECONDS - start))
  return "$rc"
}
play bootstrap || unready "bootstrap failed (see bootstrap.log)"
BOX_AS="admin"
box_wait_ssh 120 || unready "admin cannot sign in after bootstrap"
cat >"$WORK/memory.sh" <<'SH'
#!/bin/bash
while :; do
  awk -v t="$(date +%s)" '/^(MemTotal|MemAvailable|SwapTotal|SwapFree):/ { v[$1] = $2 }
    END { print t, v["MemTotal:"], v["MemAvailable:"], v["SwapTotal:"] - v["SwapFree:"] }' /proc/meminfo >>/root/memory.tsv
  sleep 5
done
SH
# The record goes on after a restart, which the preparation makes on a server
# whose sshd does not leave socket activation at once. needrestart leaves the
# name vps-host-apply* alone.
cat >"$WORK/memory.service" <<'UNIT'
[Service]
ExecStart=/bin/bash /root/memory.sh
[Install]
WantedBy=multi-user.target
UNIT
{ box_put "$WORK/memory.sh" /root/memory.sh && box_put "$WORK/memory.service" /etc/systemd/system/vps-host-apply-drill-memory.service \
    && box_root 'echo "Backbar drill box: disposable." >/etc/backbar-drillbox
    systemctl daemon-reload && systemctl enable --now vps-host-apply-drill-memory.service'; } \
  || unready "the memory record did not start"

git -C "$SRV" config user.name first-run-test
git -C "$SRV" config user.email first-run-test@example.org
git -C "$SRV" config gpg.format ssh
git -C "$SRV" config user.signingkey "$WORK/signer"
printf '[submodule "scaffold"]\n\tpath = scaffold\n\turl = https://github.com/backbar-dev/machine\n' >"$SRV/.gitmodules"
git -C "$SRV" add -A
git -C "$SRV" update-index --add --cacheinfo "160000,$COMMIT,scaffold"
git -C "$SRV" commit -q -S -m "A new server"
SERVER_COMMIT=$(git -C "$SRV" rev-parse HEAD)
box_ssh 'git init -q --bare -b main server.git' || unready "the box has no place for the server repo"
GIT_SSH_COMMAND="ssh -F $BOX_SSH_CONFIG -l admin" git -C "$SRV" push -q "$BOX_SSH_HOST:server.git" main || unready "the server repo was not pushed to the box"

# prepare runs the preparation play, then points the box at the repo it serves
# itself. A pull request's commit is not on Machine's main, which only a drill
# box may take.
prepare() {
  # provision.sh releases the lock that its own failed run left.
  box_root '/usr/local/sbin/vps-site-lock release --force' >/dev/null 2>&1 || true
  play prepare-first-run || return 1
  box_root 'set -e
    key="$(ssh-keygen -y -f /etc/vps-scaffold/deploy-key)"
    grep -qF "$key" /home/admin/.ssh/authorized_keys || printf "restrict,from=\"127.0.0.1\",command=\"git-upload-pack /home/admin/server.git\" %s\n" "$key" >>/home/admin/.ssh/authorized_keys
    printf "127.0.0.1 %s\n" "$(cut -d" " -f1,2 /etc/ssh/ssh_host_ed25519_key.pub)" >>/etc/vps-scaffold/known_hosts
    sed -i "s#^REPO_URL=.*#REPO_URL=ssh://admin@127.0.0.1/home/admin/server.git#" /etc/vps-scaffold/release.env
    touch /etc/vps-scaffold/drill-box'
}
# new_login ACCOUNT [OPTION...]: a sign-in that no open connection can answer for.
new_login() { ssh -F "$BOX_SSH_CONFIG" -l "$1" -o ControlMaster=no -o ControlPath=none -o BatchMode=yes "${@:2}" "$BOX_SSH_HOST" true 2>&1; }
closed_in_file() { box_root '/usr/sbin/sshd -T | grep -qx "permitrootlogin no"'; }
box_root 'cp -a /etc/ssh/sshd_config /root/sshd_config.before'
log "a preparation that cannot write /etc/issue"
box_root 'chattr +i /etc/issue'
! play prepare-first-run || failed "a preparation that could not write /etc/issue ended without an error"
box_root 'chattr -i /etc/issue'
box_wait_ssh 60 || failed "admin cannot sign in after the failed preparation"
closed_in_file || failed "root's login is still open, so this proves nothing about a rerun"
! new_login root >/dev/null || failed "root can still sign in"

log "a preparation that is killed before sshd restarts"
box_root 'cp -a /root/sshd_config.before /etc/ssh/sshd_config && systemctl restart ssh'
new_login root >/dev/null || failed "root cannot sign in with the first configuration, so this proves nothing"
box_root '/usr/local/sbin/vps-site-lock release --force' >/dev/null 2>&1 || true
export -f playbook
export REPO BOX_SSH_CONFIG WORK
setsid bash -c 'playbook prepare-first-run' >"$OUT/prepare-killed.log" 2>&1 &
killed=$!
for _ in $(seq 600); do
  ! grep -q '^TASK \[ssh-hardening : Install SSH login banner\]' "$OUT/prepare-killed.log" || break
  kill -0 "$killed" 2>/dev/null || break
  sleep 0.5
done
kill -KILL -- "-$killed" 2>/dev/null || failed "the preparation ended before it could be killed (see prepare-killed.log)"
wait "$killed" 2>/dev/null || true
! grep -q 'RUNNING HANDLER' "$OUT/prepare-killed.log" || failed "sshd may have restarted before the kill (see prepare-killed.log)"
closed_in_file || failed "the killed preparation had not written sshd's configuration"
new_login root >/dev/null || failed "sshd has restarted already, so this proves nothing"
! box_ssh 'sudo -n /usr/local/sbin/vps-host-apply --first-run' >"$OUT/start-refused.log" 2>&1 || failed "the first site play started while root could sign in"
grep -q 'running SSH service' "$OUT/start-refused.log" || failed "the start was refused for another reason (see start-refused.log)"
prepare || failed "the server could not be prepared for its first site play (see prepare-first-run.log)"
! new_login root >/dev/null || failed "root can sign in after a preparation that followed a killed one"
offered=$(new_login admin -o PreferredAuthentications=none || true)
[[ $offered == *"Permission denied (publickey)"* ]] || failed "the running sshd offers more than keys: $offered"

# provision.sh's own functions start, judge and follow the play from here on.
# shellcheck disable=SC2034  # read by orchestrate.sh
HOST_ALIAS="$BOX_SSH_HOST" DRY_RUN=0
# shellcheck source=scripts/server/lib/orchestrate.sh
source "$REPO/scripts/server/lib/orchestrate.sh"
ok() { log "$*"; }
_SSH_OPTS=(-F "$BOX_SSH_CONFIG" -l admin)
start() { run_box "sudo -n /usr/local/sbin/vps-host-apply --first-run${1:+ $1}" >>"$OUT/start.log" 2>&1; }
is() { local s; s=$(first_run_state); [[ $s == "$1" ]] || failed "$2: the server says $s, not $1"; }
is none "before the first start"
rc=0; box_root '/usr/local/sbin/vps-first-play-gate' 2>/dev/null || rc=$?
[[ $rc == 75 ]] || failed "an automatic deploy could run before the first start (exit $rc)"

# --- 2. An attempt that fails -----------------------------------------------------
log "an attempt that cannot write /etc/login.defs"
box_root 'chattr +i /etc/login.defs'
start || failed "the first site play did not start (see start.log)"
rc=0
(first_run_follow) >"$OUT/follow-1.log" 2>&1 || rc=$?
[[ $rc -ne 0 ]] || failed "an attempt that failed was followed as a success"
is failed "after the failure"
grep -q 'failed at TASK \[' "$OUT/follow-1.log" || failed "the failed task is not named (see follow-1.log)"
! start || failed "a failed attempt started again without --retry"
is failed "after a start without --retry"
box_root 'chattr -i /etc/login.defs'
box_wait_ssh 60 || failed "admin cannot sign in after the failed attempt"

# --- 3. The whole play, with its reader killed ----------------------------------------
prepare || failed "the server could not be prepared again (see prepare-first-run.log)"
log "the retry, which runs the whole play"
began=$SECONDS retried=$(box_root 'date +%s')
start --retry || failed "the retry did not start (see start.log)"
first_run_follow >"$OUT/follow-2.log" 2>&1 &
reader=$!
for _ in $(seq 120); do [[ $(grep -c '^TASK' "$OUT/follow-2.log") -lt 25 ]] || break; sleep 5; done
pkill -KILL -P "$reader" || true
kill -KILL "$reader" 2>/dev/null || true
wait "$reader" 2>/dev/null || true
box_close
seen=$(grep -c '^TASK' "$OUT/follow-2.log" || true)
[[ $seen -ge 25 ]] || failed "the reader saw only $seen task names (see follow-2.log)"
log "the reader was killed after $seen task names; nobody is connected for 3 minutes"
sleep 180
is running "3 minutes after the reader was killed"
start || failed "a second start did not join the running play"
grep -q 'already running' "$OUT/start.log" || failed "a second start did not say that the play is already running"
(first_run_follow) >"$OUT/follow-3.log" 2>&1 || failed "the retry failed (see follow-3.log)"
measured "the whole first site play on the server, seconds" $((SECONDS - began))
is finished "after the play"
box_root '/usr/local/sbin/vps-first-play-gate' || failed "automatic deploys still wait after the play"

# --- 4. The server afterwards ------------------------------------------------------------
keep
# The preparation has done the ssh-hardening role's work already.
box_root 'awk "/^(TASK|RUNNING HANDLER) / { t = \$0 } /^changed:/ && t ~ /ssh.hardening|Restart ssh/ { print t }" "$(ls -t /var/lib/vps-host-apply/logs/*-run.log | head -n 1)"' >"$OUT/ssh-changes.txt" || failed "the play's log could not be read"
[[ ! -s $OUT/ssh-changes.txt ]] || failed "the ssh-hardening role changed something in the first run (see ssh-changes.txt)"
box_root '[[ $(($(date +%s) - $(tail -n 1 /root/memory.tsv | cut -d" " -f1))) -lt 60 ]]' || failed "the memory record stopped before the play ended"
awk 'NR == 1 { least = $3 } { total = $2; if ($3 < least) least = $3; if ($4 > swap) swap = $4 }
  END { printf "memory of the box, MB\t%d\nleast memory available, MB\t%d\nmost swap in use, MB\t%d\n", total / 1024, least / 1024, swap / 1024 }' "$OUT/memory.tsv" >>"$OUT/summary.txt"
grep -h 'emory peak' "$OUT/journal.log" | tail -n 3 >>"$OUT/summary.txt" || true
! box_root 'journalctl -k --no-pager | grep -i "out of memory\|oom-kill"' >>"$OUT/summary.txt" || failed "the kernel ran out of memory (see summary.txt)"
# needrestart, or anything else, that ends the lock's unit lets a deploy run.
locks=$(box_root "journalctl --no-pager -o cat --since @$retried -u vps-site-play-lock.service | grep -c '^Started'" || true)
[[ $locks == 1 ]] || failed "the play's lock was taken $locks times, not once"
grep -vE '^(First site play, attempt [0-9]+\.|[0-9]+ tasks have already started\.|(TASK|RUNNING HANDLER) \[.*\]|PLAY RECAP|[A-Za-z0-9._-]+ +: ok=.*|The first site play .*)$' \
  "$OUT/follow-2.log" "$OUT/follow-3.log" && failed "following showed more than names and counts"
[[ $(box_root 'cat /var/lib/vps-site-applied' | tr -d '[:space:]') == "$COMMIT" ]] || failed "the server did not record the scaffold it applied"
[[ $(box_root 'cat /var/lib/vps-site-applied-repo' | tr -d '[:space:]') == "$SERVER_COMMIT" ]] || failed "the server did not record the server commit it applied"
[[ -s $OUT/guard.json ]] || failed "the access guard kept no record"
python3 -I -c 'import json, sys
sys.exit(json.load(open(sys.argv[1]))["outcome"] != "ok")' "$OUT/guard.json" || failed "the access guard did not prove access (see guard.json)"
for again in "" --retry; do ! start "$again" || failed "a finished first site play started again"; done
is finished "after it was refused"

log "a sign-in check that is killed"
box_root 'cd / && setsid /usr/local/sbin/vps-access-guard check --sign-in >/dev/null 2>&1 &
  for _ in $(seq 400); do [ ! -e /etc/ssh/vps-guard-probe/admin ] || break; sleep 0.01; done
  pkill -KILL -f "^/usr/bin/python3 -I /usr/local/sbin/vps-access-guard"; ls /etc/ssh/vps-guard-probe' >"$OUT/probe-left.txt" || failed "the check could not be killed"
[[ $(cat "$OUT/probe-left.txt") == admin ]] || failed "the killed check left '$(cat "$OUT/probe-left.txt")', not admin's key file"

log "restarting the server"
box_reboot || failed "admin could not sign in after a restart"
[[ -z $(box_root 'ls /etc/ssh/vps-guard-probe') ]] || failed "the restart left the probe key authorised"
is finished "after a restart"
box_root '/usr/local/sbin/vps-access-guard check --json' >"$OUT/access.json" || true
# Nothing has been deployed, so there is no Caddy to answer yet.
python3 -I -c 'import json, sys
checks = json.load(open(sys.argv[1]))
sys.exit(not checks or {k for k, v in checks.items() if not v["ok"]} != {"caddy"})' "$OUT/access.json" || failed "an access check fails after a restart (see access.json)"
box_root 'ufw status | grep -q "^Status: active"' || failed "the firewall is off after a restart"
log "PASS: the server ran its own first site play while nobody was connected, after a failed attempt, and kept its access after a restart"
