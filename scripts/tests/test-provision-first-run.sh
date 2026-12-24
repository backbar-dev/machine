#!/usr/bin/env bash
# Checks for provision.sh's stage 6 on a new server (docs/12, "The first site
# play"), run by CI and by hand:
#
#   bash scripts/tests/test-provision-first-run.sh
#
# The helpers in orchestrate.sh run with a stand-in for ssh as the server. The
# server's own word decides how the first site play stands, a connection that
# fails is never taken for a result, a play that failed is not started again,
# and nothing starts while main lacks what this clone holds. pf_tracked_agrees
# names a setting in ansible/hosts that the server would not read. Needs git,
# Ansible and PyYAML. No network.
# ok_ and bad always succeed, so 'test && ok_ || bad' cannot run both. Each
# case runs in its own subshell, on purpose.
# shellcheck disable=SC2015,SC2016,SC2030,SC2031,SC2329
set -euo pipefail

here="$(cd "$(dirname "$0")/../.." && pwd)"
failures=0
ok_() { echo "ok: $1"; }
bad() { echo "FAIL: $1"; failures=$((failures + 1)); }
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/bin"
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_SYSTEM=/dev/null

# The stand-in takes its answers to --first-run-state from $BOX/states, one line
# each, and the last one again after that; "255" is a lost connection.
export BOX="$work/box"
mkdir -p "$BOX"
cat > "$work/bin/ssh" <<'EOS'
#!/usr/bin/env bash
cmd="${*: -1}"
printf '%s\n' "$cmd" >> "$BOX/log"
printf '%s\n' "$*" >> "$BOX/args"
case "$cmd" in
  *first-run-state*)
    s="$(head -n 1 "$BOX/states")"
    [[ "$(wc -l < "$BOX/states")" -lt 2 ]] || { tail -n +2 "$BOX/states" > "$BOX/rest"; mv "$BOX/rest" "$BOX/states"; }
    [[ "$s" != 255 ]] || exit 255
    printf '%s\n' "$s" ;;
  "sudo -n true")
    n="$(head -n 1 "$BOX/logins")"; tail -n +2 "$BOX/logins" > "$BOX/rest"; mv "$BOX/rest" "$BOX/logins"
    exit "${n:-255}" ;;
  *-temporary*) cat "$BOX/ip6" 2>/dev/null; exit 0 ;;
  *vps-access-guard*) cat "$BOX/removed" 2>/dev/null; exit "$(cat "$BOX/removed-rc")" ;;
  *--follow*) cat "$BOX/said"; exit "$(cat "$BOX/follow-rc")" ;;
esac
EOS
chmod +x "$work/bin/ssh"
export PATH="$work/bin:$PATH"
lib() { ( HOST_ALIAS=clinic BOX_IP=192.0.2.10 DRY_RUN=0 FIRST_RUN_WAIT=0 FIRST_RUN_RECONNECTS=3 KEY_LOGIN_WAIT=0 TIMINGS_ON=0; source "$here/scripts/server/lib/orchestrate.sh"; "$@" ) 2>&1; }
box() { : > "$BOX/log"; printf '%s\n' "$1" > "$BOX/follow-rc"; printf '%s\n' "$2" > "$BOX/said"; shift 2; printf '%s\n' "$@" > "$BOX/states"; }

# --- the server's word -------------------------------------------------------
for s in none running failed interrupted finished unknown; do
  box 0 "" "$s"; [[ "$(lib first_run_state)" == "$s" ]] && ok_ "the state $s is read" || bad "the state $s: $(lib first_run_state)"
done
for s in 255 "" "bash: something else"; do
  box 0 "" "$s"; [[ "$(lib first_run_state)" == unreachable ]] && ok_ "'$s' is no answer" || bad "'$s' reads as $(lib first_run_state)"
done

# --- following ----------------------------------------------------------------
box 0 "TASK [demo]" finished
rc=0; out="$(lib first_run_follow)" || rc=$?
[[ $rc -eq 0 && "$out" == *"TASK [demo]"* ]] && ok_ "a finished play ends well" || bad "a finished play (rc $rc): $out"
box 255 "TASK [demo]" running 255 255 running finished
rc=0; out="$(lib first_run_follow)" || rc=$?
[[ $rc -eq 0 && "$out" == *"connecting again"* && "$(grep -c -- --follow "$BOX/log")" -eq 5 ]] && ok_ "a dropped connection is made again" || bad "a dropped connection (rc $rc): $out"
box 0 "The first site play failed: x." failed
rc=0; out="$(lib first_run_follow)" || rc=$?
[[ $rc -eq 1 && "$out" == *"The first site play failed: x."*"--retry-first-run"* ]] && ok_ "ssh's own success does not hide a failed play" || bad "a failed play (rc $rc): $out"
box 1 "x" finished
rc=0; lib first_run_follow >/dev/null || rc=$?
[[ $rc -eq 0 ]] && ok_ "ssh's own failure does not fail a finished play" || bad "a finished play after a dropped connection (rc $rc)"
box 255 "" 255
rc=0; out="$(lib first_run_follow)" || rc=$?
[[ $rc -eq 1 && "$out" == *"goes on there without it"* ]] && ok_ "a server that stays out of reach is not called failed" || bad "out of reach (rc $rc): $out"
box 3 "Check these on the server: x." unknown
rc=0; out="$(lib first_run_follow)" || rc=$?
[[ $rc -eq 1 && "$out" == *"Check these on the server"* ]] && ok_ "an unknown state stops with what to check" || bad "an unknown state (rc $rc): $out"

# --- preparing, which closes root's login ----------------------------------------
real_ansible="$(command -v ansible-playbook)"
printf '#!/usr/bin/env bash\necho "play $*" >> "$BOX/log"\nexit "$(cat "$BOX/play-rc")"\n' > "$work/bin/ansible-playbook"
chmod +x "$work/bin/ansible-playbook"
printf '[servers]\nclinic ansible_host=192.0.2.10 ansible_user=admin\n' > "$work/hosts"
prepare() { # prepare PLAY-RC LOGIN...: 0 for each sign-in that works, in order
  : > "$BOX/log"; : > "$BOX/args"; echo "$1" > "$BOX/play-rc"; shift; printf '%s\n' "$@" > "$BOX/logins"
  rc=0; out="$(INVENTORY_FILE="$work/hosts" lib first_run_prepare)" || rc=$?
}
played() { grep -c '^play .*prepare-first-run.yml' "$BOX/log" || true; }
prepare 0 255
[[ $rc -eq 1 && "$(played)" == 0 && "$out" == *"SSH was not hardened"* ]] && ok_ "SSH is not hardened before admin has signed in" || bad "admin cannot sign in (rc $rc): $out"
prepare 0 0 0
[[ $rc -eq 0 && "$(cut -d' ' -f1 "$BOX/log" | paste -sd, -)" == sudo,play,sudo ]] && ok_ "admin signs in just before the preparation and after it" || bad "the order of the preparation (rc $rc): $(cat "$BOX/log")"
# An open connection would answer for a server that refuses a new one.
[[ "$(grep -c 'sudo -n true' "$BOX/args")" == 2 && "$(grep -c 'ControlMaster=no .*ControlPath=none .*PreferredAuthentications=publickey .*sudo -n true' "$BOX/args")" == 2 ]] \
  && ok_ "each proof is a new sign-in with the key" || bad "a proof may reuse a connection: $(cat "$BOX/args")"
prepare 0 0 255 255 0
[[ $rc -eq 0 ]] && ok_ "a sign-in that works at the third try is not lost" || bad "a sign-in at the third try (rc $rc): $out"
prepare 1 0 0
[[ $rc -eq 1 && "$out" == *"can still sign in"*"does not need root's login"* ]] && ok_ "a preparation that fails says how to go on" || bad "a failed preparation (rc $rc): $out"
for play in 0 1; do
  prepare "$play" 0 255 255 255
  [[ $rc -eq 1 && "$out" == *"provider's console"* ]] && ok_ "a lost login after the preparation (exit $play) names the console" || bad "a lost login (rc $rc): $out"
done
# The provider's account goes only after the preparation, and admin's sign-in is
# proved once more afterwards. A failure stops the run before the first play.
echo 0 > "$BOX/removed-rc"
export PROVIDER_ACCOUNT=ubuntu
prepare 0 0 0 0
[[ $rc -eq 0 && "$(tail -n 2 "$BOX/log" | head -n 1)" == *vps-access-guard*ubuntu && "$(tail -n 1 "$BOX/log")" == "sudo -n true" ]] \
  && ok_ "the provider's account is removed between two proofs of admin's sign-in" || bad "the provider's account (rc $rc): $out"
echo 1 > "$BOX/removed-rc"; echo "the sign-in check did not pass, so nothing was removed" > "$BOX/removed"
prepare 0 0 0 0
[[ $rc -eq 1 && "$out" == *"was not removed: the sign-in check did not pass"* ]] && ok_ "an account that cannot be removed stops the run" || bad "a refused removal (rc $rc): $out"
prepare 1 0 0
grep -q 'userdel' "$BOX/log" && bad "the account was removed after a failed preparation" || ok_ "a failed preparation keeps the provider's account"
# The removal itself, with stand-ins for the system's tools, and a stop at each
# one. A second run finishes what a stopped one began.
sys="$work/sys"; mkdir -p "$sys/bin" "$sys/sudoers"
cat > "$sys/bin/tool" <<'EOS'
#!/bin/bash
t=${0##*/}; echo "$t $*" >> "$SYS/log"
[[ "$t" != "$STOP_AT" ]] || kill -9 "$PPID" "$(cat "$SYS/pid")"
case $t in
  getent) [[ -e $SYS/account ]] || exit 2; echo "ubuntu:x:${ACCOUNT_UID:-1000}:1000::/home/ubuntu:/bin/bash" ;;
  id) cat "$SYS/groups" ;;
  gpasswd) echo ubuntu > "$SYS/groups" ;;
  pgrep) [[ -e $SYS/used ]] && echo "4321 backup-agent" ;;
  sleep) ;;
  visudo) [[ ! -e $SYS/bad-rule ]] || { echo "/etc/sudoers: parsed OK"; echo "/etc/sudoers.d/extra:3:9: syntax error"; exit 1; } ;;
  userdel) [[ ! -e $SYS/used ]] || { echo "userdel: user ubuntu is currently used by process 4321" >&2; exit 8; }; rm "$SYS/account" ;;
  vps-access-guard) [[ ! -e $SYS/guard-fails ]] ;;
esac
EOS
chmod +x "$sys/bin/tool"
for t in getent id gpasswd pgrep sleep userdel loginctl visudo vps-access-guard; do ln -s tool "$sys/bin/$t"; done
removal="$(HOST_ALIAS=x; source "$here/scripts/server/lib/orchestrate.sh" >/dev/null 2>&1; printf '%s' "$_REMOVE_ACCOUNT")"
removal="${removal//\/etc\/sudoers.d/$sys/sudoers}"; removal="${removal//\/usr\/local\/sbin\//}"
removal="${removal//\/etc\/sudoers/$sys/main-sudoers}"; removal="${removal//\/etc\/cloud\//$sys/cloud/}"
# This computer may have cloud-init itself, as GitHub's runners do.
removal="${removal//command -v cloud-init/command -v test-cloud-init}"
removal="${removal//python3 -I -/PYTHONPATH="$sys/py" python3 -}"
echo "root ALL=(ALL:ALL) ALL" > "$sys/main-sudoers"
# BSD sed takes the suffix of -i as its own argument.
sed --version >/dev/null 2>&1 || removal="${removal//sed -i /sed -i \'\' }"
remove() { : > "$sys/log"; rc=0; out="$(SYS="$sys" STOP_AT="${1:-}" ACCOUNT_UID="${2:-1000}" PATH="$sys/bin:$PATH" bash -c 'echo $$ > "$SYS/pid"; '"$removal" _ ubuntu 2>&1)" || rc=$?; }
fresh() { touch "$sys/account"; echo "ubuntu adm sudo" > "$sys/groups"; echo "ubuntu ALL=(ALL) NOPASSWD:ALL" > "$sys/sudoers/cloud"; }
fresh; touch "$sys/guard-fails"; remove; rm "$sys/guard-fails"
[[ $rc -ne 0 && -e $sys/account ]] && ! grep -q 'gpasswd\|userdel' "$sys/log" && ok_ "nothing is removed before the sign-in is proved" || bad "the removal without a proof (rc $rc): $out"
fresh; remove "" 107
[[ $rc -ne 0 && -e $sys/account ]] && ok_ "a system account is never removed" || bad "a system account (rc $rc): $out"
# Each stop that a person has to deal with names its cause.
fresh; touch "$sys/bad-rule"; remove; rm "$sys/bad-rule"
[[ $rc -ne 0 && "$out" == *"visudo -c reports an error: /etc/sudoers.d/extra:3:9: syntax error" ]] && ok_ "a sudo rule that visudo refuses is named" || bad "visudo's own line (rc $rc): $out"
fresh; touch "$sys/used"; remove; rm "$sys/used"
[[ $rc -ne 0 && -e $sys/account && "$out" == *"these processes still use it: 4321 backup-agent"* ]] && ok_ "a process that keeps the account in use is named" || bad "an account in use (rc $rc): $out"
fresh; echo "ubuntu ALL=(ALL) NOPASSWD:ALL" >> "$sys/main-sudoers"; remove; sed '$d' "$sys/main-sudoers" > "$sys/m"; mv "$sys/m" "$sys/main-sudoers"
[[ $rc -ne 0 && -e $sys/account && -s "$sys/sudoers/cloud" && "$out" == *"holds a rule for ubuntu"*"sudo visudo"* ]] && ok_ "a rule in the main sudoers file is left for a person" || bad "the main sudoers file (rc $rc): $out"
for at in gpasswd visudo loginctl userdel; do
  fresh; remove "$at"
  stopped=$rc
  [[ "$at" != userdel ]] || { ! grep -qw sudo "$sys/groups" && [[ ! -s "$sys/sudoers/cloud" ]]; } || bad "the account kept its rights until userdel"
  remove
  [[ $stopped -ne 0 && $rc -eq 0 && ! -e "$sys/account" && ! -s "$sys/sudoers/cloud" ]] && ok_ "a removal stopped at $at is finished by the next run" || bad "stopped at $at ($stopped, then $rc): $out"
done
# cloud-init is told to create no accounts, and a later file that brings them
# back stops the removal. Without cloud-init its leftover settings do not matter.
mkdir -p "$sys/cloud/cloud.cfg.d" "$sys/py/cloudinit"; touch "$sys/py/cloudinit/__init__.py"
cat > "$sys/py/cloudinit/util.py" <<'EOS'
import glob, yaml
def read_conf_with_confd(path):  # cloud-init's own order: the file, then its folder by name
    cfg = {}
    for f in [path, *sorted(glob.glob(path + ".d/*.cfg"))]:
        cfg.update(yaml.safe_load(open(f)) or {})
    return cfg
EOS
echo "cloud_init_modules: [bootcmd, users-groups, [ssh, always]]" > "$sys/cloud/cloud.cfg"
fresh; remove
[[ $rc -eq 0 && ! -e "$sys/cloud/cloud.cfg.d/zz-vps-no-accounts.cfg" ]] && ok_ "without cloud-init its settings are left alone" || bad "a server without cloud-init (rc $rc): $out"
ln -s tool "$sys/bin/test-cloud-init"
fresh; remove
[[ $rc -eq 0 && ! -e "$sys/account" ]] && grep -q bootcmd "$sys/cloud/cloud.cfg.d/zz-vps-no-accounts.cfg" && ! grep -q users-groups "$sys/cloud/cloud.cfg.d/zz-vps-no-accounts.cfg" \
  && ok_ "cloud-init is told to create no accounts" || bad "cloud-init's setting (rc $rc): $out"
echo "cloud_init_modules: [users_groups]" > "$sys/cloud/cloud.cfg.d/zzz.cfg"
fresh; remove
[[ $rc -ne 0 && -e "$sys/account" && "$out" == *"a later file in $sys/cloud/cloud.cfg.d still makes cloud-init create users"* && "$out" != *"could not be written"* ]] && ok_ "a later file that makes accounts stops the removal" || bad "a later cloud-init file (rc $rc): $out"
rm "$sys/bin/test-cloud-init"; rm -r "$sys/cloud"
unset PROVIDER_ACCOUNT
# Stage 1: new-server passes --no-ask-pass unless a person has compared the
# server's fingerprint, and a refused key then stops the run before the plays.
stage1="$(sed -n '/^stage "1\/11/,/^# --- 2\/11/p' "$here/scripts/server/provision.sh")"
first_stage() { # first_stage PF_ROOT_KEY NO_ASK_PASS
  rc=0
  out="$(
    # shellcheck disable=SC2034  # the stage reads these
    PF_ROOT_KEY=$1 NO_ASK_PASS=$2 FORCE_ASK_PASS=0 DRY_RUN=0 IMAGE_REVIEWED=false SSH_IDENTITY="" BOX_IP=192.0.2.10
    die() { echo "ERROR: $*"; exit 1; }
    for f in stage info refuse_second_bootstrap deploy_reachable_reset bootstrap_record ssh; do eval "$f() { return 0; }"; done
    eval "$(sed -n '/^root_key_works() {/,/^}/p; /^root_key_problem() {/,/^}/p' "$here/scripts/server/lib/preflight.sh")"
    ROOT_KEY_SAID="root@192.0.2.10: Permission denied (publickey)."  # as the preflight left it
    [[ "$1" != "" ]] || ssh() { echo "$ROOT_KEY_SAID" >&2; return 255; }
    deploy_reachable() { return 1; }
    ans_as_root() { echo "plays $*"; }
    eval "$stage1")" || rc=$?
}
for key in no ""; do
  first_stage "$key" 1; [[ $rc -eq 1 && "$out" == *"refused the SSH sign-in as root"*"Permission denied"* && "$out" != *plays* ]] && ok_ "a refused key asks for no password with --no-ask-pass" || bad "--no-ask-pass (rc $rc): $out"
  first_stage "$key" 0; [[ $rc -eq 0 && "$out" == *"plays "*--ask-pass* ]] && ok_ "a refused key asks for the password otherwise" || bad "the fallback (rc $rc): $out"
done
first_stage yes 1; [[ $rc -eq 0 && "$out" == *"plays "* && "$out" != *--ask-pass* ]] && ok_ "a key that works needs no password" || bad "a working key (rc $rc): $out"
# Every run reaches the preparation through that proof, a resumed one too, and
# a run without admin's login stops at stage 1 once bootstrap is recorded.
p="$here/scripts/server/provision.sh"
[[ "$(grep -v '^ *#' "$p" | grep -v 'dry-run' | grep -c 'prepare-first-run.yml\|first_run_prepare')" == 0 && "$(grep -c '^ *first_run_stage$' "$p")" == 1 ]] \
  && ok_ "provision.sh prepares a server only through that proof" || bad "provision.sh runs prepare-first-run.yml by another way"
line() { grep -n "$1" "$p" | head -n 1 | cut -d: -f1; }
[[ "$(line '^stage "2/11')" -lt "$(line '^ *first_run_stage$')" && "$(line '^  refuse_second_bootstrap$')" -lt "$(line '^  askpass=()')" ]] \
  && ok_ "stage 2 comes first, and a recorded bootstrap is never repeated as root" || bad "the order of provision.sh's stages"
( cd "$work" && git init -q -b main recorded && cd recorded
  source "$here/scripts/server/lib/orchestrate.sh"; source "$here/scripts/server/lib/preflight.sh"
  export INVENTORY_FILE="$work/hosts"; DRY_RUN=0 BOX_IP=192.0.2.10
  (refuse_second_bootstrap) || exit 1        # not bootstrapped by this clone
  bootstrap_record
  ! (refuse_second_bootstrap) 2>/dev/null || exit 2
  [[ "$( (refuse_second_bootstrap) 2>&1 )" == *"cannot sign in with sudo now"* ]] || exit 3
) && ok_ "stage 1 stops on a server this clone bootstrapped that admin cannot reach" || bad "stage 1 went on to root's login ($?)"
python3 - "$here/ansible/prepare-first-run.yml" "$here/ansible/site-common.yml" <<'PY' && ok_ "the preparation hardens SSH last, restarts sshd on every run, and then asks the running service" || bad "the end of the preparation"
import sys, yaml
prep, site = (yaml.safe_load(open(f))[0] for f in sys.argv[1:])
assert [r["role"] for r in prep["roles"]] == ["deploy-user", "host-apply", "ssh-hardening"], "roles"
assert prep["force_handlers"] is True and site["force_handlers"] is True, "a failed play drops its restarts"
test, restart, proof, unlock = prep["post_tasks"]
assert test["ansible.builtin.command"] == "/usr/sbin/sshd -t", "sshd -t comes first"
assert restart["vars"] == {"systemd_unit_name": "ssh", "systemd_unit_state": "restarted"}, "the restart"
assert proof["ansible.builtin.command"] == "/usr/local/sbin/vps-access-guard check --sign-in", "the proof"
for t in (test, restart, proof):
    assert not {"when", "ignore_errors", "failed_when"} & set(t), f"{t['name']} can be skipped"
assert "site-lock-release" in unlock["ansible.builtin.import_tasks"], "the lock"
PY
grep -q '^check_remote .*vps-access-guard check --sign-in' "$here/scripts/server/post-provision-smoke-test.sh" \
  && ok_ "the smoke test asks the running sshd" || bad "the smoke test reads only sshd's file"

# --- stage 6, by the server's word -------------------------------------------------
stage6() { # stage6 STATE RETRY: which parts of the stage ran
  box 0 "The first site play failed: x." "$1"
  rc=0; out="$(RETRY_FIRST_RUN="$2" lib stage6_stubbed)" || rc=$?
}
stage6_stubbed() {
  first_run_input_problem() { :; }
  first_run_prepare() { echo "RAN prepare"; }
  run_box() { echo "RAN $1"; }
  first_run_follow() { echo "RAN follow"; }
  ans() { echo "RAN $1"; }
  first_run_stage
}
ran() { sed -n 's/^RAN //p' <<<"$out" | paste -sd, -; }
start="sudo -n /usr/local/sbin/vps-host-apply --first-run"
hold="sudo -n /usr/local/sbin/vps-dns-arrival hold 192.0.2.10"
printf '2: eth0    inet6 fd00::7/64 scope global\n2: eth0    inet6 2001:db8::10/64 scope global\n' > "$BOX/ip6"
stage6 none 0; [[ "$(ran)" == "prepare,$hold 2001:db8::10,"* ]] && ok_ "the hold names the server's public IPv6 address" || bad "the hold with IPv6: $out"
rm "$BOX/ip6"
stage6 none 0; [[ $rc -eq 0 && "$(ran)" == "prepare,$hold,$start,follow" ]] && ok_ "a new server is prepared, holds its names, and is started and followed" || bad "none (rc $rc): $out"
for s in failed interrupted; do
  stage6 "$s" 0; [[ $rc -eq 1 && -z "$(ran)" && "$out" == *--retry-first-run* ]] && ok_ "a play that $s is not started again unasked" || bad "$s (rc $rc): $out"
  stage6 "$s" 1; [[ $rc -eq 0 && "$(ran)" == "prepare,$hold,$start --retry,follow" ]] && ok_ "--retry-first-run starts a play that $s again" || bad "$s, retried (rc $rc): $out"
done
stage6 running 1; [[ $rc -eq 0 && "$(ran)" == follow ]] && ok_ "a running play is only followed" || bad "running (rc $rc): $out"
for s in unknown 255; do stage6 "$s" 1; [[ $rc -eq 1 && -z "$(ran)" ]] && ok_ "nothing starts from the state $s" || bad "$s (rc $rc): $out"; done
stage6 finished 1; [[ $rc -eq 0 && "$(ran)" == scaffold/ansible/site-quick.yml ]] && ok_ "a finished server gets an ordinary play" || bad "finished (rc $rc): $out"

# --- the names that Ansible writes for a follower ------------------------------------
cat > "$work/names.yml" <<'EOS'
- hosts: localhost
  connection: local
  gather_facts: false
  tasks:
    - name: A first task
      ansible.builtin.debug: { msg: s3cret }
    - name: One that is allowed to fail
      ansible.builtin.command: "false"
      ignore_errors: true
    - name: An error of several lines
      ansible.builtin.fail:
        msg: "said:\n\nTASK [s3cret] ****\nPLAY RECAP ****\ns3cret : ok=1 changed=0"
EOS
rc=0
( cd "$work" && env -u ANSIBLE_CONFIG ANSIBLE_LOCALHOST_WARNING=0 VPS_FIRST_RUN_NAMES="$work/names" ANSIBLE_CALLBACKS_ENABLED=first_run_names \
  ANSIBLE_CALLBACK_PLUGINS="$here/ansible/roles/host-apply/callback_plugins" "$real_ansible" -i localhost, names.yml ) > "$work/names.log" 2>&1 || rc=$?
printf '%s\n' "TASK [A first task]" "TASK [One that is allowed to fail]" "TASK [An error of several lines]" \
  "FAILED TASK [An error of several lines]" "PLAY RECAP" \
  "localhost : ok=2 changed=1 unreachable=0 failed=1 skipped=0 rescued=0 ignored=1" > "$work/names.want"
[[ $rc -eq 2 ]] && diff "$work/names.want" "$work/names" && ok_ "Ansible writes names and counts, and nothing from an error" || bad "the names (rc $rc): $(tail -n 5 "$work/names.log")"

# --- which plays may say what is applied, and settle an attempt that did not finish ----
# settle LOCK-ANSWER RECORD [ANSIBLE-OPTION...]: run the real tasks with their
# paths under $work, as a play that got this answer from the lock. It prints
# whether the commits were written and whether the record is still there.
mkdir -p "$work/rel/scaffold/ansible" "$work/state/vps-host-apply"
printf 'scaffold=%040d\ncommit=%040d\n' 1 2 > "$work/rel/.release"
settle() {
  local lock="$1" record="$2" said=""; shift 2
  echo old > "$work/state/vps-site-applied"; echo old > "$work/state/vps-site-applied-repo"; rm -f "$work/state/vps-host-apply/first-run"
  [[ "$record" == none ]] || echo "$record" > "$work/state/vps-host-apply/first-run"
  python3 - "$here/ansible/tasks/site-record-applied.yml" "$work/state" "$lock" > "$work/rel/scaffold/ansible/settle.yml" <<'PY'
import json, sys, yaml
tasks = yaml.safe_load(open(sys.argv[1]).read().replace("/var/lib/", sys.argv[2] + "/"))
for t in tasks:
    for args in t.values():
        if isinstance(args, dict):
            args.pop("owner", None), args.pop("group", None)
print(json.dumps([{"hosts": "localhost", "connection": "local", "gather_facts": False,
                   "vars": {"site_lock": json.loads(sys.argv[3])}, "tasks": tasks}]))
PY
  ANSIBLE_LOCALHOST_WARNING=0 "$real_ansible" -i localhost, "$@" "$work/rel/scaffold/ansible/settle.yml" > "$work/settle.log" 2>&1 || { tail -n 5 "$work/settle.log"; return; }
  case "$(cat "$work/state/vps-site-applied" "$work/state/vps-site-applied-repo" | tr '\n' ' ')" in
    "old old ") said="kept" ;;
    "$(printf '%040d %040d ' 1 2)") said="written" ;;
    *) said="half written" ;;
  esac
  if [[ -e "$work/state/vps-host-apply/first-run" ]]; then said+=", record"; fi
  echo "$said"
}
settles() { # settles WHAT WANT SETTLE-ARGUMENTS...
  local got; got="$(settle "${@:3}")"
  [[ "$got" == "$2" ]] && ok_ "$1: $2" || bad "$1: $got, not $2"
}
took='{"stdout": "acquired 0123"}' held='{"stdout": "held 0123"}' without='{"skipped": true}' failed_play="1 failed - - - x"
settles "a person's full play after a failed first play" "written" "$took" "$failed_play"
settles "vps-host-apply's own play" "written, record" "$held" "1 running - - - "
settles "a play limited with --tags" "kept, record" "$took" "$failed_play" --tags nothing-at-all
settles "a play limited with --skip-tags" "kept, record" "$took" "$failed_play" --skip-tags docker
settles "a play that did not take the lock, as with --start-at-task" "kept, record" "$without" "$failed_play"
settles "a play limited with --tags where no first play is recorded" "written" "$took" none --tags nothing-at-all
settles "a first play from a computer, before there is a lock" "written" "$without" none

# --- what the server would read from main ------------------------------------------
g() { git -C "$work/clone" -c user.name=t -c user.email=t@example.org -c commit.gpgsign=false "$@"; }
git init -q --bare -b main "$work/origin"
git init -q -b main "$work/clone"
g remote add origin "$work/origin"
mkdir -p "$work/clone/ansible" "$work/clone/secrets/host"
echo "a: 1" > "$work/clone/README"
g add -A; g commit -q -m one; g push -q origin main
problem() { ( cd "$work/clone" && lib first_run_input_problem ); }
[[ "$(problem)" == *"no ansible/inventory.yml"* ]] && ok_ "main without an inventory is refused" || bad "no inventory: $(problem)"
echo "a: 1" > "$work/clone/ansible/inventory.yml"; echo x > "$work/clone/secrets/host/vars.env.sops"
g add -A; g commit -q -m two; g push -q origin main
[[ -z "$(problem)" ]] && ok_ "a clone that matches main is accepted" || bad "a clone that matches main: $(problem)"
echo "a: 2" > "$work/clone/ansible/inventory.yml"
[[ "$(problem)" == *"does not have this clone's ansible/inventory.yml"* ]] && ok_ "an uncommitted inventory is refused" || bad "uncommitted: $(problem)"
g commit -q -am three
[[ "$(problem)" == *"ansible/inventory.yml"* ]] && ok_ "an inventory that is not pushed is refused" || bad "not pushed: $(problem)"
g push -q origin main; echo y > "$work/clone/secrets/host/new.sops"
[[ "$(problem)" == *"secrets/host/new.sops"* ]] && ok_ "an untracked secret file is refused" || bad "untracked: $(problem)"
rm "$work/clone/secrets/host/new.sops"
mkdir "$work/clone/scaffold"; g update-index --add --cacheinfo "160000,$(g rev-parse HEAD),scaffold"; g commit -q -m four
[[ "$(problem)" == *scaffold* ]] && ok_ "a scaffold pin that is not pushed is refused" || bad "a scaffold pin: $(problem)"
g push -q origin main; mv "$work/origin" "$work/gone"
[[ "$(problem)" == *"could not be fetched"* ]] && ok_ "a main that cannot be fetched is refused" || bad "no fetch: $(problem)"

# --- ansible/hosts against the tracked inventory --------------------------------------
cat > "$work/clone/ansible/inventory.yml" <<'EOS'
all:
  children:
    servers:
      hosts:
        clinic:
          ansible_host: 192.0.2.10
          ansible_user: admin
          deploy_release_tree: true
          ssh_port: 22
EOS
rm -rf "$work/clone/secrets"
agrees() { ( cd "$work/clone" && lib bash_agrees "$1" ); }
bash_agrees() { source "$here/scripts/server/lib/preflight.sh"; PF_SCRIPT_DIR="$here/scripts/server"; pf_tracked_agrees <<< "$1"; }
out="$(agrees '{"ansible_host": "198.51.100.1", "deploy_release_tree": "True", "ssh_port": "22", "notify_ntfy_token": "tk_s3cret"}')"
[[ -z "$out" ]] && ok_ "the same settings agree" || bad "the same settings: $out"
out="$(agrees '{"deploy_release_tree": true, "ssh_port": 2222, "my_token": "tk_s3cret"}')"
[[ "$out" == FAIL*"my_token, ssh_port."* && "$out" != *s3cret* && "$out" != *2222* ]] && ok_ "a setting that differs is named without its value" || bad "a setting that differs: $out"

if ((failures > 0)); then echo "$failures check(s) failed"; exit 1; fi
echo "all provision first-run checks passed"
