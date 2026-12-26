#!/usr/bin/env bash
# shellcheck disable=SC2016,SC2029  # commands are built here and run on the box over ssh on purpose
# orchestrate.sh — shared helpers for the provision.sh / restore.sh orchestrators.
#
# Sourced, not executed. The sourcing script must `set -euo pipefail` and set:
#   HOST_ALIAS   inventory host alias (also the ~/.ssh/config alias)
#   DRY_RUN      "1" to print mutating commands instead of running them (default 0)
# and may set:
#   INVENTORY_FILE  the INI inventory to read (default ansible/hosts); restore.sh
#                   --dry-run points it at a preview built from the tracked one
#
# Design rules:
#   - Read-only guards (ssh_box/remote_test/inv_get) ALWAYS execute, even under
#     --dry-run, so the printed plan reflects the real skip/run decisions.
#   - Mutating actions go through run()/run_box() and honour DRY_RUN.
#   - Prefer real box/inventory state over marker files (see the orchestrators).

# --- output framing --------------------------------------------------------
_C_RESET=$'\033[0m'; _C_BOLD=$'\033[1m'; _C_GREEN=$'\033[32m'
_C_YELLOW=$'\033[33m'; _C_RED=$'\033[31m'; _C_BLUE=$'\033[34m'

# Exported so the sourcing script's EXIT trap can name the failed stage.
export CURRENT_STAGE=""

# --- stage timings ----------------------------------------------------------
# provision.sh calls timings_init; restore.sh does not, so only provision
# records. Each stage prints one line when it starts and one when it ends, and
# appends a tab-separated row to reports/provision-timings-<host>-<run id>.tsv
# (the folder the audit playbooks write to, which is gitignored):
#   stage number, name, start, end, seconds, outcome (done, skipped, failed)
# A stage is skipped when skip() was called in it and nothing ran (no ans, run
# or run_box). Measurement only: nothing here changes what a stage does.
TIMINGS_ON=0 TIMINGS_RUN_ID="" TIMINGS_FILE="" TIMINGS_DIR="${TIMINGS_DIR:-reports}"
_T_STAGE="" _T_START_ISO="" _T_START_S=0 _T_SKIPS=0 _T_WORK=0
_utc_now() { date -u +%Y-%m-%dT%H:%M:%SZ; }
timings_init() {
  TIMINGS_ON=1
  TIMINGS_RUN_ID="${TIMINGS_RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)-$$}"
}
# The file name carries the host, which stage 0 only learns part-way, so the
# name is fixed when the first row is written. Every timings write is
# best-effort: a failure here is silent and never changes provision's status.
# The folder and files are private (umask 077): the logs hold play output.
_timings_path() {
  if [[ -z "$TIMINGS_FILE" ]]; then
    ( umask 077; mkdir -p "$TIMINGS_DIR" ) 2>/dev/null || return 1
    TIMINGS_FILE="$TIMINGS_DIR/provision-timings-${HOST_ALIAS:-unknown}-$TIMINGS_RUN_ID.tsv"
  fi
}
# timings_end <rc> — close the open stage; outcome from rc and what ran. The
# stage is cleared first, so the exit trap cannot repeat a failed write.
timings_end() {
  [[ "$TIMINGS_ON" == "1" && -n "$_T_STAGE" ]] || return 0
  local rc="${1:-0}" end_iso end_s num name outcome="done" st="$_T_STAGE"
  _T_STAGE=""
  end_iso="$(_utc_now)"; end_s="$(date +%s)"
  if ((rc != 0)); then outcome=failed
  elif ((_T_SKIPS > 0 && _T_WORK == 0)); then outcome=skipped; end_s="$_T_START_S"
  fi
  num="${st%% *}"; name="${st#* }"
  { _timings_path && ( umask 077; printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$num" "$name" "$_T_START_ISO" "$end_iso" "$((end_s - _T_START_S))" "$outcome" >> "$TIMINGS_FILE" ); } 2>/dev/null || true
  printf '  [timing] %s end   %s (%ss, %s)\n' "$num" "$end_iso" "$((end_s - _T_START_S))" "$outcome" 2>/dev/null || true
  return 0
}

stage() {
  timings_end 0
  CURRENT_STAGE="$*"; printf '\n%s== %s ==%s\n' "$_C_BOLD$_C_BLUE" "$*" "$_C_RESET"
  if [[ "$TIMINGS_ON" == "1" ]]; then
    _T_STAGE="$*" _T_START_ISO="$(_utc_now)" _T_START_S="$(date +%s)" _T_SKIPS=0 _T_WORK=0
    printf '  [timing] %s start %s\n' "${_T_STAGE%% *}" "$_T_START_ISO"
  fi
}
info()  { printf '  %s\n' "$*"; }
ok()    { printf '  %s✓%s %s\n' "$_C_GREEN" "$_C_RESET" "$*"; }
skip()  { _T_SKIPS=$((_T_SKIPS + 1)); printf '  %s-%s %s (skip)\n' "$_C_YELLOW" "$_C_RESET" "$*"; }
warn()  { printf '  %s!%s %s\n' "$_C_YELLOW" "$_C_RESET" "$*" >&2; }
die()   { printf '\n%sERROR:%s %s\n' "$_C_RED" "$_C_RESET" "$*" >&2; exit 1; }

# run <cmd...> — execute, or (under DRY_RUN) print. For simple argv commands only
# (no shell pipes/redirection — handle those inline with a DRY_RUN check).
run() {
  _T_WORK=$((_T_WORK + 1))
  if [[ "${DRY_RUN:-0}" == "1" ]]; then
    printf '  %s[dry-run]%s %s\n' "$_C_YELLOW" "$_C_RESET" "$*"
    return 0
  fi
  "$@"
}

# --- preflight -------------------------------------------------------------
# print_command ARG... — print one command on a line of its own, quoted so
# that it can be pasted. A command with an empty value is never printed.
print_command() {
  local a line=""
  for a in "$@"; do
    [[ -n "$a" ]] || die "this command has an empty value, so it is not printed as one to run: $*"
    line+=" $(printf '%q' "$a")"
  done
  info " $line"
}

require_cmd() {
  local missing=()
  local c
  for c in "$@"; do command -v "$c" >/dev/null 2>&1 || missing+=("$c"); done
  [[ ${#missing[@]} -eq 0 ]] || die "missing required command(s): ${missing[*]}"
}

# A server repo: has the scaffold submodule, scripts/, and the compose stack.
# (ansible/hosts is NOT asserted here — restore.sh materialises it from the
# bundle after this check.)
require_repo_root() {
  [[ -d scaffold && -d scripts && -f docker-compose.yml ]] \
    || die "run from a server-repo root (needs scaffold/, scripts/, docker-compose.yml)."
}

require_inventory() {
  [[ -f "${INVENTORY_FILE:-ansible/hosts}" ]] \
    || die "ansible/hosts not found — cp ansible/hosts.example ansible/hosts and set your host + IP."
}

# Check every site collection.
ensure_galaxy() {
  local req=scaffold/ansible/requirements.yml name absent=""
  while read -r name; do
    ansible-galaxy collection list "$name" 2>/dev/null | grep -q "^${name//./\\.} " \
      || absent+=" $name"
  done < <(sed -n 's/^[[:space:]]*- name:[[:space:]]*\([^[:space:]#]*\).*/\1/p' "$req")
  if [[ -z "$absent" ]]; then
    skip "ansible-galaxy collections already installed"
  else
    info "ansible-galaxy collections missing:$absent"
    run python3 -I scaffold/scripts/install-collections.py
  fi
}

# --- ansible ---------------------------------------------------------------
# ans <play-relpath> [extra ansible-playbook args...]
# Sets the resilient transport config explicitly (ansible.cfg only auto-loads
# from cwd) and limits to HOST_ALIAS.
# A failed play returns 1, never ansible-playbook's own status: its 2 ("a
# host failed") would otherwise reach the orchestrators' exit trap, which
# reads 2 as a checkpoint for a person, and send the operator looking for a
# manual step that does not exist (seen on the drill box, 2026-12-06).
# When SITE_LOCK_HOLDER is set (site_lock_holder_new), each play is told it,
# and a site play adds it to the site-play lock's owner text.
ans() {
  local play="$1" rc=0 logenv=(); shift
  # ansible.cfg turns on the profile_tasks callback, whose per-task times
  # end up in this log as well as on screen (ansible has no file option).
  if [[ "$TIMINGS_ON" == "1" ]] && _timings_path 2>/dev/null; then
    local num="${CURRENT_STAGE%% *}"
    logenv=("ANSIBLE_LOG_PATH=${TIMINGS_FILE%.tsv}-s${num//\//of}-$(basename "$play" .yml).log")
    ( umask 077; : >> "${logenv[0]#ANSIBLE_LOG_PATH=}" ) 2>/dev/null || logenv=()
  fi
  _T_WORK=$((_T_WORK + 1))
  run env ANSIBLE_CONFIG=scaffold/ansible/ansible.cfg ${logenv[@]+"${logenv[@]}"} \
    ansible-playbook -i "${INVENTORY_FILE:-ansible/hosts}" -l "$HOST_ALIAS" "$play" "$@" \
    ${SITE_LOCK_HOLDER:+-e "vps_site_lock_holder=$SITE_LOCK_HOLDER"} || rc=$?
  ((rc == 0)) || { warn "$play failed (ansible-playbook exit $rc); the task that failed is named above."; return 1; }
}

# ans_as_root <play-relpath> [extra ansible-playbook args...]
# ans, connecting to HOST_ALIAS as root: image-verify.yml and bootstrap.yml
# on a new server, before the admin and deploy accounts exist. Root is set
# for HOST_ALIAS alone, in a second inventory whose host_vars outrank the
# inventory's own. -e ansible_user=root, used until 2026-12-14, also reached
# the tasks delegated to localhost; where Python cannot name the local user
# (an assistant's sandbox), the local connection fell back to it, and the
# known_hosts pin tried to make its temporary directory in root's home on
# the laptop and failed.
ans_as_root() {
  local inv rc=0
  inv="$(umask 077 && mktemp -d)"
  mkdir "$inv/host_vars"
  printf '{"all": {"hosts": {"%s": {}}}}\n' "$HOST_ALIAS" > "$inv/hosts.json"
  printf 'ansible_user: root\n' > "$inv/host_vars/$HOST_ALIAS.yml"
  ans "$@" -i "$inv" || rc=$?
  rm -rf "$inv"
  return "$rc"
}

# --- the site-play lock a killed run left behind ------------------------------
# A site play takes the box's site-play lock (vps-site-lock) in its first task
# and gives it back in its last. A run killed part-way (a closed laptop, a
# tool's time limit) never reaches the last task, so the lock stays held until
# its unit times out, four hours later, and every re-run is refused.
#
# site_lock_holder_new gives this run an id, provision-<16 hex>, records it in
# this clone's git directory and sets SITE_LOCK_HOLDER, which ans passes to
# every play; the owner text then ends "(provision-<id>)".
# site_lock_release_stale frees the lock only when all of these hold: the
# owner text names one of this clone's runs; no process on this laptop still
# carries that id (its ansible-playbook would); and no Ansible task is
# running on the box. A lock held by anyone else is reported and left alone.
_site_lock_runs() { git rev-parse --git-path backbar-provision-runs; }

site_lock_holder_new() {
  local id f
  id="$(openssl rand -hex 8)"
  f="$(_site_lock_runs)"
  [[ "${DRY_RUN:-0}" == "1" ]] || { printf '%s\n' "$id" >> "$f" && tail -n 50 "$f" > "$f.tmp" && mv "$f.tmp" "$f"; }
  SITE_LOCK_HOLDER="provision-$id"
  export SITE_LOCK_HOLDER
}

site_lock_release_stale() {
  local status id
  status="$(ssh_box 'sudo -n vps-site-lock status' 2>/dev/null)" || return 0
  [[ "$status" == "held by "* ]] || return 0
  if [[ ! "$status" =~ \(provision-([0-9a-f]{16})\) ]]; then
    warn "the site-play lock is $status; the next play waits for it, and stops if it is still held"
    return 0
  fi
  id="${BASH_REMATCH[1]}"
  if ! grep -qxF "$id" "$(_site_lock_runs)" 2>/dev/null; then
    warn "the site-play lock is $status, a provision run from another copy of this repository; it is left alone"
    return 0
  fi
  if pgrep -f "vps_site_lock_holder=provision-$id" >/dev/null 2>&1; then
    warn "the site-play lock is held by a run of this script that is still going on this computer; it is left alone"
    return 0
  fi
  # The pattern's first letter is bracketed so that it does not match the
  # shell running it.
  # sudo, because the hardened box mounts /proc with hidepid=2: without it
  # pgrep cannot see root's processes and would always find nothing.
  if remote_test "sudo -n pgrep -f '[B]ECOME-SUCCESS|[A]nsiballZ' >/dev/null"; then
    warn "the site-play lock is held by an earlier run of this script, and an Ansible task is still running on the box; it is left alone"
    return 0
  fi
  # Check the holder again and release in one command on the box, so a lock
  # another play took since the status above is never the one released.
  if ! run_box "sudo -n sh -c 'vps-site-lock status | grep -qF \"(provision-$id)\" && vps-site-lock release --force >/dev/null'"; then
    warn "the site-play lock changed hands while this script checked it; it is left alone"
    return 0
  fi
  ok "released the site-play lock an interrupted run of this script left ($status)"
}

# alerts_wired — true when the box's /etc/vps-scaffold/notify.env (notify
# role) carries the inventory's notify_ntfy_token. The two are compared by
# SHA-256, so the token is on no command line and in no output.
alerts_wired() {
  local want have
  want="$(inv_value notify_ntfy_token)"
  [[ -n "$want" ]] || return 1
  want="$(printf '%s\n' "$want" | openssl dgst -sha256 -r | cut -c1-64)"
  have="$(ssh_box "sudo -n sh -c '. /etc/vps-scaffold/notify.env && printf \"%s\\n\" \"\$NTFY_TOKEN\"' | sha256sum | cut -c1-64" 2>/dev/null)" || return 1
  [[ "$have" == "$want" ]]
}

# --- the first site play, on the server itself (docs/12) ----------------------
# play_inputs_differ <commit> — the files a site play reads that differ between
# a commit and this clone as it stands, or nothing.
play_inputs_differ() {
  git diff --name-only --ignore-submodules=dirty "$1" -- ansible/inventory.yml secrets/host scaffold \
    || echo "(git could not compare them)"
  git ls-files --others --exclude-standard -- ansible/inventory.yml secrets/host
}

# first_run_input_problem — why the first site play would not run with this
# clone's settings, or nothing. The server reads them from origin/main.
first_run_input_problem() {
  local names
  git fetch -q origin +refs/heads/main:refs/remotes/origin/main 2>/dev/null || { echo "main could not be fetched from origin"; return; }
  [[ -n "$(git ls-tree origin/main -- ansible/inventory.yml)" ]] || { echo "origin/main has no ansible/inventory.yml"; return; }
  names="$(play_inputs_differ origin/main | sort -u | paste -sd, -)"
  [[ -z "$names" ]] || echo "origin/main does not have this clone's $names. Commit them signed and push them to main"
}

# key_login_works — whether the account the plays connect as can sign in now
# with its key, over a new connection, and use sudo. deploy_reachable keeps its
# first answer for the whole run, so it cannot say this.
key_login_works() {
  ssh "${_SSH_OPTS[@]}" -o ControlMaster=no -o ControlPath=none -o PreferredAuthentications=publickey \
    "$(_target)" 'sudo -n true' >/dev/null 2>&1
}

# KEY_LOGIN_WAIT seconds pass between the three tries of key_login_kept, which
# says that a sign-in is lost only after the last one. Three refused tries stay
# under fail2ban's five.
KEY_LOGIN_WAIT="${KEY_LOGIN_WAIT:-10}"
key_login_kept() {
  key_login_works || { sleep "$KEY_LOGIN_WAIT"; key_login_works; } || { sleep "$KEY_LOGIN_WAIT"; key_login_works; }
}

# first_run_prepare — run prepare-first-run.yml, which hardens SSH and closes
# root's login. Nothing may close it before the account that replaces it has
# just been proved, on a new installation and a resumed one alike.
first_run_prepare() {
  key_login_works || die "$(connect_user) cannot sign in with its key and use sudo, so SSH was not hardened. Check the key and the network, then run the same command again. $FAIL2BAN_NOTE."
  local rc=0
  ans scaffold/ansible/prepare-first-run.yml || rc=$?
  key_login_kept || die "$(connect_user) can no longer sign in with its key and use sudo, and root's SSH login may be closed. Sign in at the provider's console as root, and check with: sshd -t; systemctl status ssh; cat /home/$(connect_user)/.ssh/authorized_keys. $FAIL2BAN_NOTE."
  ((rc == 0)) || die "the server was not prepared for its first site play. $(connect_user) can still sign in. Correct what the failed task above says, then run the same command again: it repeats the preparation from the start, and does not need root's login."
  remove_provider_account
}

# box_ipv6 — the server's lasting public IPv6 address, or nothing.
box_ipv6() {
  ssh_box "ip -6 -o addr show scope global -temporary -deprecated" 2>/dev/null \
    | awk '{print $4}' | cut -d/ -f1 | grep -viE '^f[cd]' | head -1 || true
}

# hold_names — have the server ask no certificate authority for anything until
# each hostname resolves to it (vps-dns-arrival). This comes before the first site
# play, because an automatic deploy may follow that play at once. A server that
# has deployed is never held.
hold_names() {
  local ip6; ip6="$(box_ipv6)"
  run_box "sudo -n /usr/local/sbin/vps-dns-arrival hold $BOX_IP${ip6:+ $ip6}" \
    || die "vps-dns-arrival hold failed on the server, so nothing was deployed. The reason is above. Correct it, then run the same command again."
}

# remove_provider_account — delete the account that the provider set up for
# signing in (--provider-account), its files and its sudo rule. It goes only once the
# access guard has proved, on the running sshd, that admin can sign in, and
# that proof is made again afterwards. A second run finds nothing to do.
PROVIDER_ACCOUNT="${PROVIDER_ACCOUNT:-}"
_REMOVE_ACCOUNT='
name=$1; uid=""
if entry=$(getent passwd "$name"); then uid=$(cut -d: -f3 <<<"$entry"); elif [ $? -ne 2 ]; then echo "getent could not read the users"; exit 1; fi
if [ -n "$uid" ] && { [ "$uid" -lt 1000 ] || [ "$uid" -ge 60000 ]; }; then echo "$name is a system user (UID $uid)"; exit 1; fi
/usr/local/sbin/vps-access-guard check --sign-in >/dev/null || { echo "the sign-in check did not pass, so nothing was removed"; exit 1; }
if grep -qE "^$name[[:space:]]" /etc/sudoers; then echo "/etc/sudoers itself holds a rule for $name, so nothing was removed. Delete that line on the server with: sudo visudo"; exit 1; fi
# On a new instance ID, as after a move or a restored snapshot, cloud-init would
# make the account again. It keeps its other work, which may include the network.
if command -v cloud-init >/dev/null; then python3 -I - <<\PY || { [ $? -eq 3 ] || echo "the cloud-init setting that prevents new users could not be written"; exit 1; }
import json, os
from cloudinit import util
at, keys = "/etc/cloud/cloud.cfg.d/zz-vps-no-accounts.cfg", ("cloud_init_modules", "cloud_config_modules", "cloud_final_modules")
def makes_accounts(m): return (m if isinstance(m, str) else m[0]).replace("-", "_") == "users_groups"
cfg = util.read_conf_with_confd("/etc/cloud/cloud.cfg")
new = {k: [m for m in cfg[k] if not makes_accounts(m)] for k in keys if any(map(makes_accounts, cfg.get(k) or []))}
if new:
    with open(at + ".new", "w") as f:
        f.write("# Written by provision.sh: cloud-init creates no accounts on this server.\n" + json.dumps({"users": [], **new}, indent=1) + "\n")
    os.replace(at + ".new", at)
# A file that is read after this one could bring the module back.
cfg = util.read_conf_with_confd("/etc/cloud/cloud.cfg")
if any(makes_accounts(m) for k in keys for m in cfg.get(k) or []):
    print("a later file in /etc/cloud/cloud.cfg.d still makes cloud-init create users")
    raise SystemExit(3)
PY
fi
# Its rights go first, so that a stop part of the way leaves it without them.
if [ -n "$uid" ] && id -nG "$name" | grep -qw sudo; then gpasswd -d "$name" sudo >/dev/null || { echo "the user could not be removed from the sudo group"; exit 1; }; fi
for f in /etc/sudoers.d/*; do
  if grep -qE "^$name[[:space:]]" "$f"; then sed -i -E "/^$name[[:space:]]/d" "$f"; fi
done
why=$(visudo -c 2>&1) || { echo "visudo -c reports an error: $(grep -v "parsed OK" <<<"$why" | head -n 1)"; exit 1; }
if [ -n "$uid" ]; then
  loginctl terminate-user "$name" 2>/dev/null
  for _ in 1 2 3 4 5 6 7 8 9 10; do pgrep -u "$uid" >/dev/null || break; sleep 1; done
  why=$(userdel -r "$name" 2>&1)
  if getent passwd "$name" >/dev/null; then
    used=$(pgrep -l -u "$uid" | head -n 3 | paste -sd, -)
    if [ -n "$used" ]; then why="these processes still use it: $used"; fi
    echo "userdel failed: $(head -n 1 <<<"$why")"; exit 1
  fi
fi
/usr/local/sbin/vps-access-guard check --sign-in >/dev/null || { echo "the sign-in check did not pass after the removal"; exit 1; }'
remove_provider_account() {
  [[ -n "$PROVIDER_ACCOUNT" ]] || return 0
  if [[ "$DRY_RUN" == 1 ]]; then info "[dry-run] would delete the provider's user $PROVIDER_ACCOUNT and its home directory once admin can sign in"; return 0; fi
  local said
  said="$(ssh_box "sudo -n bash -c $(printf '%q' "$_REMOVE_ACCOUNT") _ $PROVIDER_ACCOUNT")" \
    || die "the provider's user $PROVIDER_ACCOUNT was not removed: ${said:-the server did not say why}. Correct that, then run the same command again."
  key_login_kept || die "$(connect_user) can no longer sign in with its key. Sign in at the provider's console as root. $FAIL2BAN_NOTE."
  ok "the provider's user $PROVIDER_ACCOUNT and its home directory are no longer on the server"
}

# first_run_state — how the first site play stands on the server: none, running,
# failed, interrupted, finished or unknown, in the server's own word
# (vps-host-apply --first-run-state), or unreachable. A server whose
# vps-host-apply is absent, or too old to say, is judged by the commit that a
# finished play records.
first_run_state() {
  local s
  s="$(ssh_box "sudo -n sh -c 'if test -x /usr/local/sbin/vps-host-apply && /usr/local/sbin/vps-host-apply --first-run-state 2>/dev/null; then :
    elif test -s /var/lib/vps-site-applied; then echo finished
    elif test -e /var/lib/vps-host-apply/first-run || test -e /var/lib/vps-site-applied; then echo unknown
    else echo none; fi'" 2>/dev/null)" || s=""
  [[ "$s" =~ ^(none|running|failed|interrupted|finished|unknown)$ ]] || s=unreachable
  printf %s "$s"
}

# first_run_stopped — ends the run with what the server says about a first site
# play that is not running and has not finished.
first_run_stopped() {
  local said
  said="$(ssh_box 'sudo -n /usr/local/sbin/vps-host-apply --follow' 2>/dev/null | tail -n 1)" || true
  die "${said:-The server does not say how its first site play stands.} To have this script prepare the server again and retry, run it again with --retry-first-run."
}

# first_run_follow — show the play's task names until it ends. The play does not
# depend on this connection, so a dropped one is made again, and the server's
# own word, never ssh's exit status, says how the play ended.
FIRST_RUN_RECONNECTS="${FIRST_RUN_RECONNECTS:-40}"
FIRST_RUN_WAIT="${FIRST_RUN_WAIT:-15}"
first_run_follow() {
  local lost=0
  while :; do
    ssh "${_SSH_OPTS[@]}" -o ServerAliveInterval=15 -o ServerAliveCountMax=4 "$(_target)" \
      'sudo -n /usr/local/sbin/vps-host-apply --follow' || true
    case "$(first_run_state)" in
      finished) return 0 ;;
      running) lost=0 ;;
      unreachable)
        lost=$((lost + 1))
        ((lost <= FIRST_RUN_RECONNECTS)) || die "this computer cannot reach the server. The first site play goes on there without it. Run the same command again to follow it."
        ((lost > 1)) || warn "the connection was lost; the first site play goes on, and this script is connecting again" ;;
      *) first_run_stopped ;;
    esac
    sleep "$FIRST_RUN_WAIT"
  done
}

# first_run_stage — stage 6 on a server: whatever its first site play still
# needs, or site-quick.yml where a site play has finished.
first_run_stage() {
  local state applied problem retry
  state="$(first_run_state)"
  case "$state" in
    finished)
      applied="$(ssh_box 'sudo -n cat /var/lib/vps-site-applied-repo' 2>/dev/null | tr -d '[:space:]')" || applied=""
      if [[ -f ansible/inventory.yml && "$applied" =~ ^[0-9a-f]{40}$ ]] && git cat-file -e "$applied^{commit}" 2>/dev/null \
          && [[ -z "$(play_inputs_differ "$applied")" ]]; then
        skip "a site play has already applied this scaffold and these settings"
      else
        info "a site play has run on this server before — applying site-quick.yml"
        ans scaffold/ansible/site-quick.yml -e trim_apply=true
      fi ;;
    none|failed|interrupted)
      [[ "$state" == none || "$RETRY_FIRST_RUN" == 1 ]] || first_run_stopped
      problem="$(first_run_input_problem)"
      [[ -z "$problem" ]] || die "the first site play was not started: $problem, then run the same command again."
      first_run_prepare
      hold_names
      retry=""; [[ "$state" == none ]] || retry=" --retry"
      run_box "sudo -n /usr/local/sbin/vps-host-apply --first-run$retry" \
        || die "the server did not start its first site play, for the reason above."
      if [[ "$DRY_RUN" != 1 ]]; then
        ok "this computer may now sleep or disconnect; run the same command again to continue"
        first_run_follow
      fi ;;
    running)
      info "the server is running its first site play already"
      [[ "$DRY_RUN" == 1 ]] || first_run_follow ;;
    unknown) first_run_stopped ;;
    *) die "the server could not be asked how its first site play stands. Check the connection, then run the same command again." ;;
  esac
}

# --- ssh -------------------------------------------------------------------
# ssh_box <cmd>       run <cmd> on the box, stream output, return its status.
# remote_test <cmd>   run <cmd> quietly, return only the status (for guards).
# run_box <cmd>       DRY_RUN-aware mutating remote command.
# Only first_contact records a server's host key, and it shows the fingerprint.
# No connection here accepts a key that is not recorded.
_SSH_OPTS=(-o StrictHostKeyChecking=yes -o BatchMode=yes -o ConnectTimeout=10)

# first_contact ADDRESS [ALIAS] — record the server's SSH host keys before the first
# connection, print the fingerprint, and stop when a recorded key has changed
# (first-contact.py). ADDRESS is the one that Ansible connects to: Ansible
# refuses a server whose key is not recorded. ALIAS is the name that ssh uses
# for the same server, whose settings can look the key up elsewhere. When no key
# could be recorded, every connection is refused. UNRECORDED=gate_fail then
# makes that a gate, for a caller whose gates are still to be reported.
first_contact() {
  local port said rc=0
  port="$(inv_value ansible_port)"
  said="$(python3 -I "$(dirname "${BASH_SOURCE[0]}")/../first-contact.py" ${port:+--port "$port"} "$@" 2>&1)" || rc=$?
  case "$rc" in
    0) ok "$said" ;;
    1) die "$said" ;;
    *) "${UNRECORDED:-warn}" "${said:-the SSH host key of $1 could not be read.}" ;;
  esac
}

# use_inventory_identity — add the inventory's ansible_ssh_private_key_file to
# every ssh call here, as Ansible uses it. restore.sh connects to a bare IP,
# which no ~/.ssh/config entry names, so without it ssh would offer only the
# default keys and the checks would read a reachable box as unreachable.
# Sets SSH_IDENTITY to the key path (empty when the inventory names none).
# Call it directly, never in $( ), or the options are lost with the subshell.
use_inventory_identity() {
  local k
  k="$(inv_get ansible_ssh_private_key_file)"
  k="${k#\'}"; k="${k%\'}"; k="${k#\"}"; k="${k%\"}"
  [[ -n "$k" ]] || return 0
  [[ "$k" == \~/* ]] && k="$HOME/${k#\~/}"
  if [[ ! -f "$k" ]]; then
    local msg="ansible/hosts names ansible_ssh_private_key_file=$k, which is not on this computer. Put the deploy key there (bootstrap installs its public half for the deploy account) or correct the inventory."
    [[ "${DRY_RUN:-0}" == "1" ]] && { warn "$msg"; return 0; }
    die "$msg"
  fi
  _SSH_OPTS+=(-i "$k" -o IdentitiesOnly=yes)
  SSH_IDENTITY="$k"
}
# shellcheck disable=SC2034  # read by restore.sh
SSH_IDENTITY=""

# The ssh destination. Defaults to HOST_ALIAS (~/.ssh/config). restore.sh sets
# SSH_TARGET to <user>@<new-ip> because a rebuilt box has no matching alias yet.
_target() { printf %s "${SSH_TARGET:-$HOST_ALIAS}"; }

ssh_box() {
  ssh "${_SSH_OPTS[@]}" "$(_target)" "bash -lc $(printf '%q' "$1")"
}

remote_test() {
  ssh "${_SSH_OPTS[@]}" "$(_target)" "bash -lc $(printf '%q' "$1")" \
    >/dev/null 2>&1
}

run_box() {
  _T_WORK=$((_T_WORK + 1))
  if [[ "${DRY_RUN:-0}" == "1" ]]; then
    printf '  %s[dry-run]%s ssh %s %s\n' "$_C_YELLOW" "$_C_RESET" "$(_target)" "$1"
    return 0
  fi
  ssh "${_SSH_OPTS[@]}" "$(_target)" "bash -lc $(printf '%q' "$1")"
}

# deploy_reachable — true once bootstrap ran and the deploy user has sudo. The
# honest "bootstrap already done" signal; also correct after hardening disables
# root login (so we never retry a now-refused root connection).
# A "no" is remembered for the rest of the run (deploy_reachable_reset clears
# it after bootstrap): every failed sign-in counts towards fail2ban's ban,
# and before bootstrap the account does not exist, so asking again only adds
# failures. Drill 2 (2026-12-06) banned the laptop with six of them.
_DEPLOY_REACHABLE=""
deploy_reachable() {
  [[ "$_DEPLOY_REACHABLE" == no ]] && return 1
  [[ "$_DEPLOY_REACHABLE" == yes ]] && return 0
  if ssh -G "$(_target)" >/dev/null 2>&1 && remote_test 'sudo -n true'; then
    _DEPLOY_REACHABLE=yes; return 0
  fi
  _DEPLOY_REACHABLE=no; return 1
}
deploy_reachable_reset() { _DEPLOY_REACHABLE=""; }

# FAIL2BAN_NOTE — what the operator needs to know when a run is refused at
# sign-in. Kept in one place for both orchestrators and the docs.
# shellcheck disable=SC2034  # read by provision.sh and restore.sh
FAIL2BAN_NOTE="fail2ban on the box bans an address for an hour after 5 failed sign-ins within 10 minutes, and once bootstrap starts it, it counts failures from the 10 minutes before. If a run is refused at sign-in after bootstrap, wait an hour, or unban this computer from the provider's console: sudo fail2ban-client unban --all"

# --- inventory (INI) -------------------------------------------------------
# First non-comment host alias (first token of the host line under [servers]).
inv_host_alias() {
  awk '
    /^[[:space:]]*#/ { next }
    /^\[servers\]/   { inhdr=1; next }
    /^\[/            { inhdr=0; next }
    inhdr && NF>0    { print $1; exit }
  ' "${INVENTORY_FILE:-ansible/hosts}"
}

# inv_get <key> [default] — value of a host-line token OR a [servers:vars]
# line. Apply the default only to an absent key, never an empty assignment.
inv_get() {
  local key="$1"
  awk -v k="$key" -v fallback="${2:-}" '
    /^[[:space:]]*#/ { next }
    {
      for (i=1; i<=NF; i++) {
        if (index($i, k"=") == 1) { found=1; print substr($i, length(k)+2); exit }
      }
    }
    END { if (!found && fallback != "") print fallback }
  ' "${INVENTORY_FILE:-ansible/hosts}"
}

# inv_set_hostline <key> <value> — replace-or-append a key=value token on the
# active host line (the first non-comment line carrying ansible_host=).
inv_set_hostline() {
  local key="$1" value="$2" tmp
  tmp="$(mktemp)"
  # The value goes to awk through the environment, never as an argument, so a
  # token is on no command line here (ps shows arguments, not the environment).
  INV_KEY="$key" INV_VALUE="$value" awk '
    BEGIN { done=0; k=ENVIRON["INV_KEY"]; v=ENVIRON["INV_VALUE"] }
    /^\[servers\]/ { inhdr=1; print; next }
    /^\[/          { inhdr=0; print; next }
    inhdr && !done && $0 !~ /^[[:space:]]*#/ && /ansible_host=/ {
      found=0
      for (i=1; i<=NF; i++) if (index($i, k"=")==1) { $i=k"="v; found=1 }
      if (!found) $0 = $0 " " k"="v
      done=1; print; next
    }
    { print }
  ' "${INVENTORY_FILE:-ansible/hosts}" > "$tmp" && mv "$tmp" "${INVENTORY_FILE:-ansible/hosts}"
}

# is_placeholder <value> — true for empty or example/stub values that mean
# "not really set yet".
is_placeholder() {
  local v="$1"
  [[ -z "$v" ]] && return 0
  case "$v" in
    *REPLACE*|*YOUR_*|"<"*) return 0 ;;
    *) return 1 ;;
  esac
}

# --- gates ---------------------------------------------------------------
# A gate that fails is recorded, not fatal on the spot, so one run (and above
# all --dry-run) reports every missing piece at once. gates_report stops the
# run when any gate failed, except under --dry-run, which carries on and
# previews the remaining stages.
GATE_FAILS=()
gate_fail() { GATE_FAILS+=("$*"); printf '  %s✗%s %s\n' "$_C_RED" "$_C_RESET" "$*" >&2; }
gates_report() {
  ((${#GATE_FAILS[@]} == 0)) && return 0
  if [[ "${DRY_RUN:-0}" == "1" ]]; then
    warn "${#GATE_FAILS[@]} gate(s) would stop a real run (listed above); the dry run carries on to preview the stages."
    return 0
  fi
  local g
  printf '\n%sERROR:%s %d gate(s) failed. Fix each, then re-run the same command:\n' "$_C_RED" "$_C_RESET" "${#GATE_FAILS[@]}" >&2
  for g in "${GATE_FAILS[@]}"; do printf '  - %s\n' "$g" >&2; done
  exit 1
}

# The three site-play gates. deadman + log-export must be set (or explicitly
# waived); notify_ntfy_url is a known constant we can auto-seed.
validate_gates() {
  local v
  v="$(inv_get notify_ntfy_url)"
  if is_placeholder "$v"; then
    run inv_set_hostline notify_ntfy_url 'http://127.0.0.1:8080/alerts'
    ok "seeded notify_ntfy_url=http://127.0.0.1:8080/alerts (loopback; token wired post-deploy)"
  fi

  v="$(inv_get notify_deadman_url)"
  if is_placeholder "$v" && [[ "$(inv_get notify_heartbeat_cloudwatch)" != "true" ]] \
     && [[ "$(inv_get notify_deadman_accept_none)" != "true" ]]; then
    info "no dead-man heartbeat is set in ansible/hosts yet: provision.sh makes the CloudWatch heartbeat in stage 3, from the same aws login session. An estate with its own monitor sets notify_deadman_url instead."
  elif deadman_is_ip_literal "$v"; then
    warn "notify_deadman_url points at an IP address ($(url_host "$v")). A receiver on a home or office line pages false outages when that line drops; a hosted receiver is recommended (docs/03-provisioning-a-server.md)."
  fi

  v="$(inv_get log_export_s3_uri)"
  if is_placeholder "$v" && [[ "$(inv_get log_export_accept_none)" != "true" ]]; then
    gate_fail "log_export_s3_uri is unset in ansible/hosts. Pass --aws-logs-bucket/--aws-logs-user to provision.sh (or run scripts/aws-logs-setup.py), or set log_export_accept_none=true to run without off-host logs, which the compliance pack must then record as an accepted gap."
  fi
}

# url_host <url> — the host part of a URL; deadman_is_ip_literal <url>.
url_host() { local h="${1#*://}"; h="${h%%/*}"; h="${h##*@}"; h="${h%%\?*}"; [[ "$h" == \[* ]] && { h="${h#[}"; h="${h%%]*}"; printf %s "$h"; return; }; printf %s "${h%%:*}"; }
deadman_is_ip_literal() {
  local h; h="$(url_host "$1")"
  [[ "$h" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ || "$h" == *:*:* ]]
}

# check_ssh_alias <alias> — ssh -G answers for any name, so compare the
# HostName it resolves to with the alias and with the inventory's address.
check_ssh_alias() {
  local alias="$1" hn want
  hn="$(ssh -G "$alias" 2>/dev/null | awk '$1 == "hostname" { print $2; exit }')"
  want="$(inv_get ansible_host)"
  if [[ -z "$hn" || ( "$hn" == "$alias" && ! "$alias" =~ ^[0-9.]+$ ) ]]; then
    gate_fail "the SSH config (~/.ssh/config) has no entry for '$alias'. Add one: Host $alias / HostName ${want:-<server IP>} / User deploy / IdentityFile <your key> (docs/01-prerequisites.md)."
  elif [[ -n "$want" && "$hn" != "$want" ]] && ! is_placeholder "$want"; then
    gate_fail "the SSH config (~/.ssh/config) sends '$alias' to $hn, but ansible/hosts says ansible_host=$want. Make the two agree."
  fi
}

# check_signing — commits to the server repo must be signed with an SSH key,
# because the server can be told to refuse an unsigned commit. Set up by
# scripts/setup.sh signing.
check_signing() {
  local sign fmt key
  sign="$(git config --get commit.gpgsign || true)"
  fmt="$(git config --get gpg.format || true)"
  key="$(git config --get user.signingkey || true)"
  if [[ "$sign" != "true" || "$fmt" != "ssh" || -z "$key" ]]; then
    gate_fail "commits here are not signed with an SSH key (commit.gpgsign=${sign:-unset}, gpg.format=${fmt:-unset}). Run: bash scripts/setup.sh signing (a person types the key's passphrase)."
    return
  fi
  key="${key/#\~/$HOME}"; key="${key%.pub}"
  if [[ -f "$key" ]] && ssh-keygen -y -P '' -f "$key" >/dev/null 2>&1; then
    warn "the signing key $key has no passphrase; anyone who copies the file can sign as you. Add one with: ssh-keygen -p -f $key"
  fi
}

# check_signer_allowed <inventory file> — with signed deploys on, the box
# deploys only commits signed by a key in deploy_allowed_signers, so the key
# this laptop signs with must be one of them. Checked against the file's
# text: the public key appears there whole.
check_signer_allowed() {
  local inv="$1" key pub
  [[ -f "$inv" ]] || return 0
  ! grep -Eq '^[[:space:]]*deploy_verify_signature:[[:space:]]*(false|no)' "$inv" || return 0
  key="$(git config --get user.signingkey || true)"
  key="${key/#\~/$HOME}"
  case "$key" in
    key::*) pub="${key#key::}" ;;
    *) [[ -f "$key" ]] || return 0; pub="$(cat "${key%.pub}.pub" 2>/dev/null || true)" ;;
  esac
  pub="$(printf '%s' "$pub" | awk '{ print $1" "$2 }')"
  [[ -n "${pub// /}" ]] || return 0
  grep -qF -- "$pub" "$inv" \
    || gate_fail "this computer signs with a key that is not in deploy_allowed_signers in $inv, so the box would refuse the re-key commit at its first deploy. Sign with an allowed key, or add this one to deploy_allowed_signers on main first."
}

# check_registry_access [--no-decrypt] — every image the compose stack names
# can be pulled: a public one anonymously, a private one with the login in
# secrets/registry/<host>.env.sops (docs/13, "Registry logins"). A missing or
# failing login is a gate, so the run stops before bootstrap rather than at
# the first deploy. --no-decrypt (a dry run) checks only that the login file
# exists. Reads manifests only; prints no token.
check_registry_access() {
  local out rc=0 kind image why n=0
  out="$(python3 -I "$(dirname "${BASH_SOURCE[0]}")/../check-registry-access.py" "$@" . 2>&1)" || rc=$?
  if ((rc == 2)); then
    gate_fail "could not list the images in docker-compose.yml: ${out##*$'\t'}"
    return 0
  fi
  while IFS=$'\t' read -r kind image why; do
    case "$kind" in
      OK) n=$((n + 1)) ;;
      WARN) warn "registry: $image $why" ;;
      FAIL) gate_fail "registry: $image $why" ;;
    esac
  done <<< "$out"
  ((rc != 0)) || ok "registry: the server can pull every image the stack names ($n checked)"
}

# --- SOPS ------------------------------------------------------------------
owner_age_key_file() {
  local f
  for f in "${SOPS_AGE_KEY_FILE:-}" "$HOME/.config/sops/age/keys.txt" "$HOME/Library/Application Support/sops/age/keys.txt"; do
    [[ -n "$f" && -f "$f" ]] && { printf %s "$f"; return 0; }
  done
  return 1
}

# check_sops_ready — .sops.yaml carries the owner and recovery keys (the
# server's is added after bootstrap), and this laptop holds a recipient key.
check_sops_ready() {
  if [[ ! -f .sops.yaml ]]; then
    gate_fail "no .sops.yaml: provision.sh provisions servers that keep their secrets in SOPS (docs/13-secrets.md, secrets/README.md)."
    return
  fi
  local holders kf mine
  holders="$(grep -v '^[[:space:]]*#' .sops.yaml | grep -Eo '<(owner|recovery) public key>' | sort -u | tr '\n' ' ' || true)"
  [[ -z "$holders" ]] || gate_fail ".sops.yaml still holds ${holders% }. Put the owner and recovery public keys in place of the placeholders (secrets/README.md, 'Putting the keys in')."
  if ! kf="$(owner_age_key_file)"; then
    gate_fail "no age key on this computer (SOPS_AGE_KEY_FILE or ~/.config/sops/age/keys.txt). Create the owner key, a hybrid post-quantum key: bash scripts/setup.sh age-keys"
    return
  fi
  mine="$(age-keygen -y "$kf" 2>/dev/null | head -1 || true)"
  # A classical owner key still works; the plan for moving to a hybrid key
  # is docs/post-quantum-plan.md (re-key and rotate). A note only, never a gate.
  [[ -z "$mine" || "$mine" == age1pq1* ]] \
    || warn "this computer's owner key is a classical X25519 age key; secrets encrypted to it could be read by a future quantum computer (scaffold/docs/post-quantum-plan.md)"
  if [[ -z "$holders" && -n "$mine" ]] && ! grep -q "$mine" .sops.yaml; then
    gate_fail "this computer's age key ($mine) is not a recipient in .sops.yaml, so nothing here can be re-encrypted. Use the owner key that .sops.yaml names."
  fi
}

sops_root_value() {  # sops_root_value <KEY> — one value from secrets/.env.sops
  [[ -f secrets/.env.sops ]] || return 1
  sops --decrypt --input-type dotenv --output-type dotenv secrets/.env.sops 2>/dev/null \
    | sed -n "s/^$1=//p" | head -1
}

# check_root_settings — the first deploy needs DOMAIN in the root .env.
DOMAIN_VALUE=""
check_root_settings() {
  DOMAIN_VALUE="$(sops_root_value DOMAIN || true)"
  if [[ -z "$DOMAIN_VALUE" || "$DOMAIN_VALUE" == *example.com ]]; then
    DOMAIN_VALUE=""
    gate_fail "secrets/.env.sops has no DOMAIN. Set it: printf '%s' your-domain.example | bash scripts/set-app-secret.sh --root DOMAIN"
  fi
}

# sops_host_value <name> — one site-play variable from secrets/host/vars.env.sops.
sops_host_value() {
  [[ -f secrets/host/vars.env.sops ]] || return 1
  sops --decrypt --input-type dotenv --output-type dotenv secrets/host/vars.env.sops 2>/dev/null \
    | sed -n "s/^$1=//p" | head -1
}

# check_ntfy_admin — the host's alert token is made on this laptop before the
# run (setup.sh ntfy-password) and kept in SOPS twice: as ntfy's declared
# token (NTFY_AUTH_USERS and NTFY_AUTH_TOKENS in secrets/apps/ntfy/.env.sops,
# the user declared because ntfy refuses a token for a CLI-made user) and as the site
# play's notify_ntfy_token (secrets/host/vars.env.sops). Asking for all of them
# before anything is built keeps stage 9 from needing a second site play. A
# server without the ntfy app, or whose token is already in the inventory,
# needs none.
check_ntfy_admin() {
  grep -Eq '^[[:space:]]*-[[:space:]]*apps/ntfy/docker-compose.yml' docker-compose.yml 2>/dev/null || return 0
  [[ -f ansible/hosts ]] && ! is_placeholder "$(inv_get notify_ntfy_token)" && return 0
  local f=secrets/apps/ntfy/.env.sops names="" host=""
  if [[ -f "$f" ]]; then
    names="$(sops_dotenv "$f" 2>/dev/null | sed -n 's/^\([A-Z][A-Z0-9_]*\)=..*$/\1/p')" || {
      gate_fail "$f could not be decrypted on this computer. Check that the owner's age key is in place (secrets/README.md)."
      return 0
    }
  fi
  if [[ -f secrets/host/vars.env.sops ]]; then
    host="$(sops_dotenv secrets/host/vars.env.sops 2>/dev/null | sed -n 's/^\([a-z][a-z0-9_]*\)=..*$/\1/p')" || {
      gate_fail "secrets/host/vars.env.sops could not be decrypted on this computer. Check that the owner's age key is in place (secrets/README.md)."
      return 0
    }
  fi
  grep -qx NTFY_ADMIN_PASSWORD <<< "$names" && grep -qx NTFY_AUTH_USERS <<< "$names" \
    && grep -qx NTFY_AUTH_TOKENS <<< "$names" \
    && grep -qx notify_ntfy_token <<< "$host" && return 0
  gate_fail "ntfy's admin password and alert token are not all in SOPS ($f needs NTFY_ADMIN_PASSWORD, NTFY_AUTH_USERS and NTFY_AUTH_TOKENS, and secrets/host/vars.env.sops needs notify_ntfy_token). Run bash scripts/setup.sh ntfy-password, which generates them without showing them, then commit both files signed and push."
}

# seed_ntfy_token — copy the alert token from secrets/host/vars.env.sops onto
# the inventory's host line, so the first site play (stage 6) writes it into
# the box's notify.env and stage 9 has no second play to run. SOPS is the
# source: a host line that holds another token (a CLI-made one on an existing
# server) is brought into line with it, so the two cannot differ. The value is
# never printed. Nothing is done when SOPS holds no token.
seed_ntfy_token() {
  grep -Eq '^[[:space:]]*-[[:space:]]*apps/ntfy/docker-compose.yml' docker-compose.yml 2>/dev/null || return 0
  local t; t="$(sops_host_value notify_ntfy_token || true)"
  [[ -n "$t" ]] || return 0
  [[ "$(inv_value notify_ntfy_token)" != "$t" ]] || return 0
  if [[ "${DRY_RUN:-0}" == "1" ]]; then
    info "[dry-run] would copy notify_ntfy_token from secrets/host/vars.env.sops into ansible/hosts (not shown)"
  else
    inv_set_hostline notify_ntfy_token "$t"
    ok "copied notify_ntfy_token from secrets/host/vars.env.sops into ansible/hosts (not shown)"
  fi
}

# ntfy_token_accepted — true when the running ntfy accepts the inventory's
# token. The token goes to curl on the box as a config file on stdin, so it is
# on no command line there (the audit log records every command's arguments).
ntfy_token_accepted() {
  local t code; t="$(inv_value notify_ntfy_token)"
  [[ -n "$t" ]] || return 1
  code="$(printf 'header = "Authorization: Bearer %s"\n' "$t" \
    | ssh_box "curl -s -o /dev/null -w '%{http_code}' -K - http://127.0.0.1:8080/v1/account" 2>/dev/null)" || return 1
  [[ "$code" == 200 ]]
}

# check_data_class — what the server will hold decides where it may be
# hosted, so the inventory records it before the first play.
check_data_class() {
  local c; c="$(inv_get provision_data_class)"
  case "$c" in
    public) ok "data class: public (no personal information)" ;;
    personal)
      ok "data class: personal"
      [[ -f compliance/hosting-jurisdiction-record.md ]] || warn "personal information: record where the server is hosted in compliance/hosting-jurisdiction-record.md (from scaffold/docs/templates/)." ;;
    health)
      ok "data class: health"
      [[ -f compliance/hosting-jurisdiction-record.md ]] \
        || gate_fail "provision_data_class=health needs compliance/hosting-jurisdiction-record.md (copy it from scaffold/docs/templates/). A person records there where the VPS is hosted, that the health-record rules allow that place (Australian rules need Australia), and that its disk is encrypted at rest; that choice is made when the VPS is bought and cannot be changed afterwards." ;;
    *)
      gate_fail "ansible/hosts does not set provision_data_class. Add provision_data_class=public, personal or health to the host line. A person decides it before the VPS is bought: identifiable health information needs a place that the health-record rules allow (Australian rules need Australia), a disk encrypted at rest, and two-factor sign-in for administrators (docs/03-provisioning-a-server.md, Step 1)." ;;
  esac
}

# site_hosts <domain> [deployed] — certificates for this checkout when
# provisioning, or the restored server's own routes before DNS cutover.
site_hosts() {
  local domain="$1" source="${2:-checkout}" routes=.generated/caddy/route-access.tsv
  # Sorted after the domain is filled in, in the C locale, so the order does
  # not depend on the machine's locale.
  case "$source" in
    checkout) [[ -f "$routes" ]] || return 0; cat "$routes" ;;
    deployed) ssh_box "sudo -n cat /opt/deploy/$routes" ;;
    *) return 1 ;;
  esac | awk -F'\t' '!/^#/ && NF { n=split($1, a, ","); for (i=1; i<=n; i++) print a[i] }' | while read -r h; do
    h="${h#*://}"; h="${h%%:*}"; h="${h//\{\$DOMAIN\}/$domain}"
    if [[ "$h" == *'{'* || "$h" == *'*'* || -z "$h" ]]; then
      [[ "$source" == checkout ]] || return 1
      continue
    fi
    printf '%s\n' "$h"
  done | LC_ALL=C sort -u
}

# check_dns <domain> <ipv4> [ipv6] — every site host must answer with the
# server's address and nothing else. A proxied record (Cloudflare's orange
# cloud) answers with the proxy's addresses, including AAAA, and the
# certificate requests then fail.
check_dns() {
  local domain="$1" ip4="$2" ip6="${3:-}" h out bad=0
  [[ -n "$domain" ]] || return 0
  local hosts
  hosts="$(site_hosts "$domain")" || { gate_fail "DNS: could not read the site hosts"; return; }
  [[ -n "$hosts" ]] || { warn "no site hosts in .generated/caddy/route-access.tsv; render the routes first"; return 0; }
  while read -r h; do
    out="$(python3 -I - "$h" "$ip4" "$ip6" <<'PY'
import socket, sys
host, ip4, ip6 = sys.argv[1], sys.argv[2], sys.argv[3]
def addrs(fam):
    try:
        return sorted({a[4][0] for a in socket.getaddrinfo(host, None, fam, socket.SOCK_STREAM)})
    except socket.gaierror as exc:
        if exc.errno not in (socket.EAI_NONAME, getattr(socket, "EAI_NODATA", None)):
            sys.exit(f"DNS lookup for {host} failed: {exc}")
        return []
a = addrs(socket.AF_INET)
# macOS answers an AF_INET6 lookup of a name with only an A record with the
# IPv4-mapped form (::ffff:a.b.c.d). That is not an AAAA record, and counting
# it refused every A-only host (backbar.run, 2026-12-07).
aaaa = [x for x in addrs(socket.AF_INET6) if not x.lower().startswith("::ffff:")]
probs = []
if not a:
    probs.append("has no A record")
elif a != [ip4]:
    probs.append("A answers " + ", ".join(a) + " instead of " + ip4)
if aaaa and (not ip6 or aaaa != [ip6]):
    probs.append("AAAA answers " + ", ".join(aaaa) + (" instead of " + ip6 if ip6 else " (remove it, or point it at the server's IPv6 address)"))
print("; ".join(probs))
PY
)" || out="lookup failed"
    if [[ -n "$out" ]]; then
      bad=1
      gate_fail "DNS: $h $out. Point an A record for $h at $ip4, unproxied (no CDN or orange cloud). Caddy requests a certificate for every site when it starts."
    fi
  done <<< "$hosts"
  ((bad)) || ok "DNS: every site host answers with $ip4"
}

# During a real cutover a laptop hosts file is not evidence of public DNS.
# Use the read-only resolver, without the cloud account or a test override.
check_cutover_dns() {
  python3 -I - "$SCRIPT_DIR/dns-route53.py" "$@" <<'PY' || gate_fail "DNS: the deployed sites are not ready for cutover"
import runpy, sys
dns = runpy.run_path(sys.argv[1])
try:
    dns["check_cutover"](*sys.argv[2:])
except (dns["Refused"], ValueError) as exc:
    sys.exit(str(exc))
PY
}

# ---------------------------------------------------------------------------
# SOPS recovery set (docs/13-secrets.md, Decision 2). A server that keeps its
# secrets in SOPS holds the inventory in secrets/recovery.sops (encrypted to
# the owner and recovery keys) and the restic configuration in secrets/backup/.
# These helpers let restore.sh rebuild such a server from the repo and one of
# those keys, with no bundle.
# ---------------------------------------------------------------------------
sops_dotenv() {  # sops_dotenv <file>  — decrypt one dotenv file to stdout
  sops --decrypt --input-type dotenv --output-type dotenv "$1"
}
# signing_key_line: the line for signing-keys.pub, from the seed on stdin. The
# key's name is its RFC 7638 thumbprint, as Interlock's -gen-signing-key writes
# it. The seed goes to openssl on stdin, and nothing is printed for one that
# openssl or this function cannot read.
signing_key_line() {
  python3 -I -c '
import base64, hashlib, re, subprocess, sys
seed = sys.stdin.read().strip()
if not re.fullmatch("[0-9a-fA-F]{64}", seed):
    sys.exit(1)
der = bytes.fromhex("302e020100300506032b657004220420" + seed)
out = subprocess.run(["openssl", "pkey", "-inform", "DER", "-pubout", "-outform", "DER"],
                     input=der, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout
if len(out) != 44:
    sys.exit(1)
b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
x = b64(out[12:])
print(b64(hashlib.sha256(("{\"crv\":\"Ed25519\",\"kty\":\"OKP\",\"x\":\"" + x + "\"}").encode()).digest()), x)
'
}

# sops_file_type <file> — the sops store a secrets file uses (docs/13): an
# env file (*.env.sops) and recovery.sops are dotenv; any other file is a
# whole file, encrypted with sops' binary type. sops cannot tell from the
# .sops extension, so every sops call on these files names the type.
sops_file_type() {
  case "$1" in
    *.env.sops|*/recovery.sops|recovery.sops) printf dotenv ;;
    *) printf binary ;;
  esac
}
# Write ansible/hosts (and, for a repo that still carries the /etc/restic
# tarball of the earlier layout, backup/) from secrets/recovery.sops, then
# render secrets/backup/*.sops into backup/ so ansible/backup.yml can install
# /etc/restic. Nothing else is decrypted on the laptop: the apps' env files are
# rendered on the box by its own key once the secrets are re-keyed to it.
# A repo with a tracked inventory (ansible/inventory.yml) needs no
# ANSIBLE_HOSTS_B64: ansible/hosts is built from the inventory as it stands
# and secrets/host/vars.env.sops (docs/09). Any arguments are passed to
# inventory-to-ini.py (--set NAME=VALUE, for this run's ansible/hosts only).
inventory_from_tracked() {
  local plain_vars="/dev/null" tmp=""
  if [[ -f secrets/host/vars.env.sops ]]; then
    tmp="$(umask 077 && mktemp)"
    (umask 077; sops_dotenv secrets/host/vars.env.sops > "$tmp") \
      || { rm -f "$tmp"; die "could not decrypt secrets/host/vars.env.sops (is the owner or recovery age key in SOPS_AGE_KEY_FILE?)"; }
    plain_vars="$tmp"
  fi
  python3 -I "$(dirname "${BASH_SOURCE[0]}")/../inventory-to-ini.py" ansible/inventory.yml "$plain_vars" ansible/hosts "$@" \
    || { [[ -z "$tmp" ]] || rm -f "$tmp"; die "could not build ansible/hosts from ansible/inventory.yml"; }
  [[ -z "$tmp" ]] || rm -f "$tmp"
  ok "wrote ansible/hosts (0600, gitignored) from ansible/inventory.yml and secrets/host/; delete it once the box serves"
}
recovery_set_from_sops() {  # recovery_set_from_sops [inventory-to-ini.py options]
  local plain="" hosts_b64="" restic_b64=""
  if [[ -f secrets/recovery.sops ]]; then
    plain="$(sops_dotenv secrets/recovery.sops)" || die "could not decrypt secrets/recovery.sops (is the owner or recovery age key in SOPS_AGE_KEY_FILE?)"
    hosts_b64="$(printf '%s\n' "$plain" | sed -n 's/^ANSIBLE_HOSTS_B64=//p' | head -1)"
    restic_b64="$(printf '%s\n' "$plain" | sed -n 's/^RESTIC_ETC_TGZ_B64=//p' | head -1)"
  fi
  if [[ -f ansible/inventory.yml ]]; then
    inventory_from_tracked "$@"
  else
    [[ -f secrets/recovery.sops ]] || die "secrets/recovery.sops not found: this repo does not keep its recovery set in SOPS"
    [[ -n "$hosts_b64" ]] || die "secrets/recovery.sops carries no ANSIBLE_HOSTS_B64"
    (umask 077; printf '%s' "$hosts_b64" | base64 -d > ansible/hosts) || die "could not write ansible/hosts"
    ok "wrote ansible/hosts from secrets/recovery.sops (0600)"
  fi
  if [[ -n "$restic_b64" ]]; then
    mkdir -p backup/services
    (umask 077; printf '%s' "$restic_b64" | base64 -d | tar -xz -C backup --no-same-owner) \
      || die "could not unpack the restic configuration from secrets/recovery.sops"
    ok "unpacked backup/ from the restic tarball in secrets/recovery.sops"
  fi
  local f out n=0
  while IFS= read -r f; do
    out="${f#secrets/}"; out="${out%.sops}"
    mkdir -p "$(dirname "$out")"
    (umask 077; sops_dotenv "$f" > "$out") || die "could not decrypt $f"
    n=$((n+1))
  done < <(find secrets/backup -type f -name '*.sops' 2>/dev/null | sort)
  (( n == 0 )) || ok "rendered $n restic file(s) from secrets/backup/ into backup/ (0600)"
  [[ -f backup/config.env ]] || warn "no backup/config.env: ansible/backup.yml will have nothing to install; the restic repository password must come from somewhere"
}
# Put the server's age key on every secrets rule in .sops.yaml except the
# recovery rule (the general rule and, on newer repos, the secrets/host/ rule)
# and re-encrypt every secrets file to it (updatekeys needs the owner or
# recovery key), then commit. Used by provision.sh for a new server and by
# restore.sh for a rebuilt one. scripts/server/sops-server-key.py edits
# .sops.yaml: a rule may carry a "<server public key>" placeholder, no server
# key yet, or the old server's key (a rebuild), which is the key on a secrets
# rule that the recovery rule does not carry. The commit must reach the
# branch the box deploys before the box can render (secrets_on_branch checks
# that). REKEY_EXTRA_PATHS names further changed files to carry in the same
# commit: restore.sh puts ansible/inventory.yml there, with the new box's
# address and, for a drill, the drill settings (docs/09).
SERVER_AGE_PUB=""
REKEY_EXTRA_PATHS=()
read_server_age_pub() {
  SERVER_AGE_PUB="$(ssh_box 'sudo cat /etc/vps-scaffold/age/key.pub' 2>/dev/null | tr -d '[:space:]')"
  [[ "$SERVER_AGE_PUB" =~ ^age1[0-9a-z]+$ ]]
}
rekey_secrets_to_box() {
  local pub
  read_server_age_pub || die "could not read the server's age key (/etc/vps-scaffold/age/key.pub); bootstrap creates it, so has bootstrap run?"
  pub="$SERVER_AGE_PUB"
  if [[ "${DRY_RUN:-0}" == "1" ]]; then
    if grep -q "$pub" .sops.yaml; then info "[dry-run] .sops.yaml already names the server key $pub"; else info "[dry-run] would put the server key $pub on every secrets rule in .sops.yaml except the recovery rule"; fi
    info "[dry-run] would run 'sops updatekeys' on every secrets file except recovery.sops and commit"
    return 0
  fi
  local result
  result="$(python3 -I "$(dirname "${BASH_SOURCE[0]}")/../sops-server-key.py" .sops.yaml "$pub")"
  case "$result" in
    present) ok ".sops.yaml already names the server key on every secrets rule" ;;
    error:*) die "${result#error: }; add $pub to every secrets rule except the recovery rule by hand, run sops updatekeys on every secrets file except recovery.sops, commit, and re-run" ;;
    *) ok ".sops.yaml: server key $pub on every secrets rule ($result)" ;;
  esac
  local f n=0
  while IFS= read -r f; do
    sops updatekeys -y --input-type "$(sops_file_type "$f")" "$f" >/dev/null 2>&1 \
      || die "sops updatekeys failed on $f (does this computer's age key decrypt it?)"
    n=$((n+1))
  done < <(find secrets -type f -name '*.sops' ! -name recovery.sops 2>/dev/null | sort)
  ok "re-encrypted $n secrets file(s) to the server key"
  if ! git diff --quiet -- .sops.yaml secrets ${REKEY_EXTRA_PATHS[@]+"${REKEY_EXTRA_PATHS[@]}"} || [[ -n "$(git ls-files --others --exclude-standard -- secrets)" ]]; then
    git add .sops.yaml secrets ${REKEY_EXTRA_PATHS[@]+"${REKEY_EXTRA_PATHS[@]}"}
    local msg="secrets: encrypt to the server's age key ($HOST_ALIAS)"
    [[ -z "${REKEY_COMMIT_MESSAGE:-}" ]] || msg="$REKEY_COMMIT_MESSAGE"
    # The re-key changes only recipients, and the run deploys it itself, so
    # CI and the push-to-deploy ping have nothing to do.
    [[ "$msg" == *"[skip ci]"* ]] || msg="$msg [skip ci]"
    git commit -q -m "$msg" \
      || die "git commit failed; is commit signing set up? (bash scripts/setup.sh signing)"
    ok "committed the re-key"
  fi
}

# secrets_on_branch <pub> [branch] — true when the branch's .sops.yaml on
# origin names the server key and every secrets file on it (except
# recovery.sops) is encrypted to it. The sops metadata records each
# recipient in the clear. The branch defaults to main.
secrets_on_branch() {
  local pub="$1" branch="${2:-main}" f
  git fetch -q origin "+refs/heads/$branch:refs/remotes/origin/$branch" 2>/dev/null || return 1
  git show "origin/$branch:.sops.yaml" 2>/dev/null | grep -q "$pub" || return 1
  while IFS= read -r f; do
    [[ "$f" == secrets/recovery.sops ]] && continue
    git show "origin/$branch:$f" | grep -q "$pub" || return 1
  done < <(git ls-tree -r --name-only "origin/$branch" -- secrets | grep '\.sops$')
  return 0
}
secrets_on_main() { secrets_on_branch "$1" main; }

# --- the re-key on main, pushed by the run ------------------------------------
# push_rekey_commit <owner/repo> puts this run's own commits on origin/main,
# so provision.sh does not stop for a person to push them. It pushes only a
# fast-forward of main, and only when every commit between origin/main and
# the commit it checked is one this run writes: a signed commit with one
# parent, committed by this clone's user, whose subject is the re-key, the
# inventory seal or the heartbeat for this host, and which changes only the
# regular files that kind of commit changes. Where the inventory lists
# deploy_allowed_signers, each signature is verified against that list, as
# the box verifies it; otherwise only its presence is checked, and the box
# verifies it at deploy. Anything else (a stray local commit, a main that has
# moved on) stops the run with nothing pushed. The commit pushed is the one
# checked, by its SHA.
#
# For a protected main the run goes straight to a pull request, even when
# the caller could push directly. It waits for required reviews and merges
# only a pull request into main from this repository at the checked commit,
# by squash, pinned with --match-head-commit, and waits up to REKEY_PR_WAIT
# seconds (ten minutes). After the merge, main's files must equal the checked
# commit's files, or the run stops. On timeout it turns auto-merge off. A
# squash merge is one commit signed by GitHub, which the box trusts (docs/15,
# section 5), so it needs deploy_trust_github_merges, which is on by default.
REKEY_PR_WAIT="${REKEY_PR_WAIT:-600}"
REKEY_PR_POLL="${REKEY_PR_POLL:-15}"

# github_repo_slug <url> — owner/repo from a GitHub SSH or HTTPS URL.
github_repo_slug() {
  local r="$1"
  r="${r#ssh://git@github.com/}"; r="${r#git@github.com:}"
  r="${r#https://github.com/}"; r="${r%.git}"
  printf %s "$r"
}

# gh_works — true when the GitHub CLI is installed and runs.
gh_works() { gh --version >/dev/null 2>&1; }

# allowed_signers_from_inventory — prints deploy_allowed_signers from the
# tracked inventory and the INI one, one "principal key-type key" a line, as
# the deploy-user role writes /etc/ssh/allowed_signers on the box.
allowed_signers_from_inventory() {
  local f files=()
  for f in ansible/inventory.yml "${INVENTORY_FILE:-ansible/hosts}"; do [[ -f "$f" ]] && files+=("$f"); done
  ((${#files[@]})) || return 0
  python3 -I - "${files[@]}" <<'PY'
import re, sys
pat = re.compile(r'([^\s"\'\[\],]+) ((?:sk-)?(?:ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp\d+)(?:@openssh\.com)?) ([A-Za-z0-9+/]+={0,2})(?![A-Za-z0-9+/=.])')
seen = set()
for path in sys.argv[1:]:
    lines = open(path).read().splitlines()
    for i, line in enumerate(lines):
        if re.match(r'^\s*#', line):
            continue
        m = re.search(r'deploy_allowed_signers\s*[:=]\s*(.*)$', line)
        if not m:
            continue
        chunk = [m.group(1)]
        if not m.group(1).strip():
            j = i + 1
            while j < len(lines) and re.match(r'^\s*-\s', lines[j]):
                chunk.append(lines[j]); j += 1
        for c in chunk:
            for p in pat.finditer(c):
                s = " ".join(p.groups())
                if s not in seen:
                    seen.add(s); print(s)
PY
}

# The files scripts/server/new-server writes, and the only files its commit
# ("new-server: settings for <alias>") may change.
NEW_SERVER_FILES=(.sops.yaml ansible/inventory.yml secrets/.env.sops secrets/host/vars.env.sops
  secrets/apps/ntfy/.env.sops secrets/apps/auth/.env.sops secrets/backup/config.env.sops
  secrets/backup/services/ntfy.env.sops secrets/backup/services/auth.env.sops
  secrets/recovery.sops commissioning/evidence/heartbeat.json
  apps/auth/docker-compose.yml apps/auth/signing-keys.pub
  .generated/caddy/egress.yml .generated/caddy/egress/auth.conf
  .generated/caddy/egress-subnets.tsv)

# _only_egress_marker <sha> <path>: true when the file is there before and
# after with the same mode, and differs only in its scaffold-egress lines.
_only_egress_marker() {
  local before after
  before="$(git ls-tree "$1^" -- "$2")"; after="$(git ls-tree "$1" -- "$2")"
  [[ -n "$before" && "${before%% *}" == "${after%% *}" ]] || return 1
  cmp -s <(git show "$1^:$2" | grep -vE '^# scaffold-egress: [A-Za-z0-9.: -]+$') \
    <(git show "$1:$2" | grep -vE '^# scaffold-egress: [A-Za-z0-9.: -]+$')
}

# _only_own_signing_key <sha> <path>: true when the only key that the commit adds
# to the file is the public line of its own AUTH_SIGNING_KEY, and none is gone.
_only_own_signing_key() {
  local line
  line="$(git show "$1:secrets/apps/auth/.env.sops" 2>/dev/null \
    | sops --decrypt --input-type dotenv --output-type dotenv /dev/stdin 2>/dev/null \
    | sed -n 's/^AUTH_SIGNING_KEY=//p' | signing_key_line)" || return 1
  cmp -s <(git show "$1^:$2" 2>/dev/null | grep -vE '^[[:space:]]*(#|$)'; printf '%s\n' "$line") \
    <(git show "$1:$2" 2>/dev/null | grep -vE '^[[:space:]]*(#|$)')
}

# _egress_hosts <sha> <path>: each host its scaffold-egress markers name.
_egress_hosts() {
  git show "$1:$2" | sed -nE 's/^# scaffold-egress: (.*) -- .*$/\1/p' | tr -s ' ' '\n' | sed '/^$/d' | LC_ALL=C sort -u
}

# _relay_problem <sha>: why the outbound hosts in new-server's commit are not
# the mail server that the commit's own settings name, or nothing. Every host
# that is not a mail server stays as it was, and the rendered rules are the
# ones that this scaffold renders from the commit.
_relay_problem() {
  local c="$1" f=apps/auth/docker-compose.yml before after relay tmp problem=""
  before="$(_egress_hosts "$c^" "$f")"; after="$(_egress_hosts "$c" "$f")"
  if [[ "$(grep -vE ':(587|465)$' <<<"$before" || true)" != "$(grep -vE ':(587|465)$' <<<"$after" || true)" ]]; then
    echo "changes which hosts other than the mail server $f names"; return
  fi
  relay="$(git show "$c:secrets/apps/auth/.env.sops" 2>/dev/null \
    | sops --decrypt --input-type dotenv --output-type dotenv --extract '["SMTP_HOST"]' /dev/stdin 2>/dev/null || true)"
  if [[ -z "$relay" || "$(grep -E ':(587|465)$' <<<"$after" || true)" != "$relay:587" ]]; then
    echo "names a mail server in $f that is not the SMTP_HOST in secrets/apps/auth/.env.sops"; return
  fi
  tmp="$(mktemp -d)" || { echo "could not be checked, because no temporary folder could be made"; return; }
  if ! git archive "$c" | tar -x -C "$tmp"; then
    problem="could not be read"
  else
    rm -rf "$tmp/scaffold"; ln -s "$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)" "$tmp/scaffold"
    cp -R "$tmp/.generated" "$tmp/committed"
    if ! bash "$tmp/scaffold/docker/render-caddy-routes.sh" "$tmp" >/dev/null 2>&1; then
      problem="cannot be rendered"
    elif ! diff -r "$tmp/committed" "$tmp/.generated" >/dev/null; then
      problem="holds outbound rules in .generated that its apps do not render"
    fi
  fi
  rm -rf "$tmp"
  printf '%s' "$problem"
}

# _run_commit_problem <sha> [allowed-signers file] — why the commit is not one
# this run writes, or nothing when it is.
_run_commit_problem() {
  local c="$1" signers="${2:-}" subj f me prefixes=() ok_path p mode
  if [[ "$(git rev-list --parents -n 1 "$c" | wc -w | tr -d ' ')" != 2 ]]; then
    echo "is a merge commit"; return
  fi
  git cat-file commit "$c" | sed '/^$/q' | grep -q '^gpgsig' || { echo "is not signed"; return; }
  if [[ -n "$signers" ]]; then
    git -c gpg.format=ssh -c "gpg.ssh.allowedSignersFile=$signers" verify-commit "$c" >/dev/null 2>&1 \
      || { echo "has a signature that does not verify against deploy_allowed_signers in the inventory"; return; }
  fi
  me="$(git config --get user.email || true)"
  [[ -n "$me" && "$(git log -1 --format=%ce "$c")" == "$me" ]] \
    || { echo "was committed by $(git log -1 --format=%ce "$c"), not by this clone's user (${me:-unset})"; return; }
  subj="$(git log -1 --format=%s "$c")"
  local rekey="secrets: encrypt to the server's age key ($HOST_ALIAS)"
  [[ -z "${REKEY_COMMIT_MESSAGE:-}" ]] || rekey="$REKEY_COMMIT_MESSAGE"
  rekey="${rekey% \[skip ci\]}"
  # The pull-request path drops [skip ci] so that required checks run.
  if [[ "$subj" == "$rekey [skip ci]" || "$subj" == "$rekey" ]]; then
    prefixes=(.sops.yaml secrets/ ${REKEY_EXTRA_PATHS[@]+"${REKEY_EXTRA_PATHS[@]}"})
  elif [[ "$subj" == "secrets: seal the inventory into the recovery set ($HOST_ALIAS)" ]]; then
    prefixes=(secrets/recovery.sops)
  elif [[ "$subj" == "heartbeat: CloudWatch dead-man for $HOST_ALIAS" ]]; then
    prefixes=(ansible/inventory.yml secrets/host/vars.env.sops secrets/recovery.sops commissioning/evidence/heartbeat.json)
  elif [[ "$subj" == "new-server: settings for $HOST_ALIAS" ]]; then
    # scripts/server/new-server's own commit: exactly the files it writes
    # (NS_FILES there; test-new-server.sh checks the two lists agree).
    prefixes=("${NEW_SERVER_FILES[@]}")
  else
    echo "has the subject '$subj', which is not one this run writes"; return
  fi
  # Each line: ":<old mode> <new mode> <old sha> <new sha> <status>\t<path>".
  while IFS=$'\t' read -r mode f; do
    mode="${mode#:}"; mode="${mode#* }"; mode="${mode%% *}"
    ok_path=0
    for p in "${prefixes[@]}"; do
      if [[ "$p" == */ ]]; then [[ "$f" == "$p"* ]] && ok_path=1; else [[ "$f" == "$p" ]] && ok_path=1; fi
    done
    ((ok_path)) || { echo "changes $f, which that kind of commit does not change"; return; }
    # This file decides what runs on the server, so only the comment that
    # names the mail relay may change in it.
    if [[ "$f" == apps/auth/docker-compose.yml ]] && ! _only_egress_marker "$c" "$f"; then
      echo "changes more of $f than its scaffold-egress marker"; return
    fi
    if [[ "$f" == apps/auth/signing-keys.pub ]] && ! _only_own_signing_key "$c" "$f"; then
      echo "changes $f in another way than adding the public line of its own AUTH_SIGNING_KEY"; return
    fi
    # A gitlink is allowed only where the re-key names one (restore's scaffold).
    case "$mode" in
      100644|100755|000000) ;;
      160000) [[ " ${REKEY_EXTRA_PATHS[*]:-} " == *" $f "* ]] || { echo "makes $f a gitlink"; return; } ;;
      *) echo "makes $f a symlink or another special file (mode $mode)"; return ;;
    esac
  done < <(git diff-tree --no-commit-id --no-renames -r "$c")
  if [[ "$subj" == "new-server: settings for $HOST_ALIAS" ]] \
      && ! git diff --quiet "$c^" "$c" -- apps/auth/docker-compose.yml .generated; then
    _relay_problem "$c"
  fi
}

_fetch_main() {
  git fetch -q origin "+refs/heads/main:refs/remotes/origin/main" 2>/dev/null \
    || die "could not fetch main from origin. Check this computer's network and its access to the repository, then re-run the same command."
}

_not_fast_forward() {
  die "origin/main has commits that this clone does not have, so provision has not pushed. Bring this clone up to date with 'git pull --rebase origin main', then re-run the same command."
}

# Check each commit made by the run since main, or since the parent
# of an already completed squash. Sets _RUN_COMMITS to their number.
_RUN_COMMITS=0
_check_run_commits() {
  local sha="$1" base="${2:-origin/main}" c problem signers
  git merge-base --is-ancestor "$base" "$sha" || _not_fast_forward
  signers="$(umask 077 && mktemp)"
  allowed_signers_from_inventory > "$signers" || : > "$signers"
  if [[ ! -s "$signers" ]]; then
    info "the inventory lists no deploy_allowed_signers here, so provision checks only that each commit is signed; the box verifies the signatures at deploy"
    rm -f "$signers"; signers=""
  fi
  _RUN_COMMITS=0
  while IFS= read -r c; do
    problem="$(_run_commit_problem "$c" "$signers")"
    if [[ -n "$problem" ]]; then
      [[ -z "$signers" ]] || rm -f "$signers"
      die "commit $(git rev-parse --short "$c") ($(git log -1 --format=%s "$c")) $problem. Provision pushes only the commits it made itself, so it has not pushed. Push or remove that commit yourself, then re-run the same command."
    fi
    _RUN_COMMITS=$((_RUN_COMMITS + 1))
  done < <(git rev-list --reverse "$base..$sha")
  [[ -z "$signers" ]] || rm -f "$signers"
}

_rekey_branch() {
  printf 'provision/rekey-%s\n' "$HOST_ALIAS"
}

# The branch endpoint covers both rulesets and classic protection.
# A push dry run alone cannot tell whether an admin may bypass review.
rekey_target() {
  local protected
  # Without gh, the only available destination is the review branch.
  if ! gh_works; then
    _rekey_branch
    return
  fi
  protected="$(gh api "repos/$1/branches/main" --jq 'if (.protected | type) == "boolean" then .protected else error("protected") end')" || return 1
  case "$protected" in
    true) _rekey_branch ;;
    false) echo main ;;
    *) return 1 ;;
  esac
}

# A person may have merged the pull request while provision was stopped.
# Adopt only that exact squash. A matching tree alone is not a receipt.
rekey_adopt_squash() {
  local repo="$1" head="$2" tip branch merged
  [[ "$(git symbolic-ref -q --short HEAD)" == main ]] || return 1
  tip="$(git rev-parse origin/main)" || return 1
  [[ "$head" != "$tip" && "$(git rev-parse "$head^{tree}")" == "$(git rev-parse "$tip^{tree}")" ]] || return 1
  git diff --quiet "$head" -- && git diff --cached --quiet "$head" -- || return 1
  branch="$(_rekey_branch)"
  gh_works || _rekey_checkpoint "Without the GitHub CLI, verify that $head was squash-merged at $tip. Keep the current branch under a new name and check out main from origin/main before you re-run the same command. See the provisioning guide."
  merged="$(gh pr list --repo "$repo" --base main --head "$branch" --state merged \
    --json isCrossRepository,baseRefName,headRefName,headRefOid,mergeCommit \
    --jq '.[] | select(.isCrossRepository == false and .baseRefName == "main") |
           [.headRefName, .headRefOid, .mergeCommit.oid] | join(" ")')" || return 1
  grep -Fxq -- "$branch $head $tip" <<< "$merged" || return 1
  [[ "$(git rev-list -1 --parents "$tip")" == "$tip $(git rev-parse "$tip^")" ]] || return 1
  _check_run_commits "$head" "$tip^"
  (( _RUN_COMMITS > 0 )) || return 1
  # Only the history changes. Preserve the index and any other local work.
  git update-ref refs/heads/main "$tip" "$head"
}

push_rekey_commit() {
  local repo="$1" sha err rc=0 target=""
  _fetch_main
  sha="$(git rev-parse HEAD)"
  if ! git merge-base --is-ancestor origin/main "$sha"; then
    rekey_adopt_squash "$repo" "$sha" || _not_fast_forward
    return 0
  fi
  _check_run_commits "$sha"
  ((_RUN_COMMITS > 0)) || return 0
  # Protection may have changed after preflight.
  target="$(rekey_target "$repo")" || die "could not read the branch protection of main in $repo. Check gh's sign-in (gh auth status), then re-run the same command."
  if [[ "$target" != main ]]; then
    _rekey_pull_request "$repo" "$sha"
    return
  fi
  err="$(git push -q origin "$sha:refs/heads/main" 2>&1)" || rc=$?
  if ((rc == 0)); then
    ok "pushed this run's $_RUN_COMMITS commit(s) to main"
    return 0
  fi
  _fetch_main
  git merge-base --is-ancestor origin/main "$sha" || _not_fast_forward
  # The server may have changed its rules after the preflight. A refusal
  # ends the run. A new run will check the current rules before writing.
  die "GitHub refused the push of the re-key commit to main: $(printf '%s\n' "$err" | grep -v '^[[:space:]]*$' | tail -1). Once the push works, re-run the same command."
}

_rekey_checkpoint() {
  printf '\n%sCHECKPOINT (a person):%s %s\n' "$_C_YELLOW" "$_C_RESET" "$1"
  exit 2
}

# GitHub can return the same account with different capitalisation.
_rekey_same_owner() {
  [[ -n "$1" && "$(printf '%s' "$1" | LC_ALL=C tr '[:upper:]' '[:lower:]')" == "$(printf '%s' "${2%%/*}" | LC_ALL=C tr '[:upper:]' '[:lower:]')" ]]
}

# Read review state with the head it applies to. GitHub reports no review
# requirement as null (some gh versions return the empty string).
_rekey_pr_head() {
  gh pr view "$1" --repo "$2" --json headRefOid,isCrossRepository,headRepositoryOwner,baseRefName,reviewDecision \
    --jq '[.headRefOid, (.isCrossRepository | tostring), .headRepositoryOwner.login, .baseRefName,
           (if has("reviewDecision") and (.reviewDecision == null or .reviewDecision == "") then "NONE"
            elif .reviewDecision == "APPROVED" then "APPROVED" else "WAIT" end)] | join(" ")' 2>/dev/null
}

# _rekey_pr_pinned <url> <repo> <sha> — stop unless the pull request comes from
# this repository and its head is the checked commit. GitHub may take a few
# seconds to show a branch push on the pull request.
_rekey_pr_pinned() {
  local url="$1" repo="$2" sha="$3" head cross owner base decision _try line
  for _try in 1 2 3 4; do
    line="$(_rekey_pr_head "$url" "$repo")" || line=""
    read -r head cross owner base decision <<< "$line"
    [[ -n "$head" ]] || die "could not read the pull request $url from GitHub, so provision has not merged it. Check gh's sign-in (gh auth status), then re-run the same command."
    if [[ "$cross" != false ]] || ! _rekey_same_owner "$owner" "$repo"; then
      die "the pull request $url comes from ${owner:-another repository}, not from $repo, so provision will not merge it. Close it if you do not know it, then re-run the same command."
    fi
    [[ "$base" == main ]] || die "the pull request $url does not target main, so provision will not merge it."
    if [[ "$head" == "$sha" ]]; then
      [[ "$decision" == NONE || "$decision" == APPROVED ]] \
        || _rekey_checkpoint "the pull request $url needs review. Once it is approved, re-run the same command."
      return 0
    fi
    sleep "$REKEY_PR_POLL"
  done
  die "the pull request $url has the head ${head:-unknown}, not the commit provision checked ($sha), so provision will not merge it. Someone may have pushed to its branch; review it, then re-run the same command."
}

rekey_review_problem() {
  # Use the deploy role's true values. An absent setting defaults to on.
  case "$(inv_value deploy_trust_github_merges true | tr '[:upper:]' '[:lower:]')" in
    true|yes|1|on) return 0 ;;
    *) echo "main is protected, and this server does not trust GitHub's merges (deploy_trust_github_merges is false), so a pull request would not deploy." ;;
  esac
}

_rekey_pull_request() {
  local repo="$1" sha="$2" br url="" line u state="" waited=0 err subj problem
  br="$(_rekey_branch)"
  problem="$(rekey_review_problem)"
  [[ -z "$problem" ]] || _rekey_checkpoint "$problem Check the repository and the server’s signing policy before you re-run the same command."
  # GitHub runs no checks on a pull request whose head commit says [skip ci],
  # so required checks would never pass. Reword the run's own head commit
  # (signed again, as every commit is), then check it again.
  subj="$(git log -1 --format=%s "$sha")"
  if [[ "$subj" == *" [skip ci]" && "$sha" == "$(git rev-parse HEAD)" ]]; then
    git commit -q --amend --only -m "${subj% \[skip ci\]}" || die "git could not reword the re-key commit; is commit signing set up?"
    sha="$(git rev-parse HEAD)"
    _check_run_commits "$sha"
  fi
  err="$(git push -q origin "$sha:refs/heads/$br" 2>&1)" \
    || die "main is protected, and GitHub also refused the branch $br: $(printf '%s\n' "$err" | tail -1). If someone else has pushed to $br, review it; otherwise delete the branch, then re-run the same command."
  gh_works \
    || _rekey_checkpoint "main is protected and the GitHub CLI is not available, so provision has pushed the re-key to the branch $br. Open a pull request from $br into main. After review, squash-merge $sha, delete $br only if it still points to that commit, and update your local main as shown in the provisioning guide before you re-run the same command."
  # --head matches the branch name in any repository, a fork's included, so
  # only a pull request from this repository is taken.
  while IFS=$'\t' read -r u line; do
    if [[ "$line" == "false "* ]] && _rekey_same_owner "${line#false }" "$repo"; then url="$u"; break; fi
    [[ -z "$u" ]] || warn "ignored the pull request $u, which has the branch name $br but comes from another repository"
  done < <(gh pr list --repo "$repo" --head "$br" --state open --json url,isCrossRepository,headRepositoryOwner \
             --jq '.[] | [.url, ((.isCrossRepository | tostring) + " " + .headRepositoryOwner.login)] | @tsv' 2>/dev/null || true)
  if [[ -z "$url" ]]; then
    url="$(gh pr create --repo "$repo" --base main --head "$br" \
      --title "$(git log -1 --format=%s "$sha")" \
      --body "provision.sh opened this pull request because main is protected. It carries only the commits the run made: the secrets re-encrypted to the new server's age key. Squash-merge it; the server deploys only commits signed by an allowed key or by GitHub." 2>&1 | grep -Eo 'https://[^[:space:]]+/pull/[0-9]+' | tail -1)" || true
    [[ -n "$url" ]] || _rekey_checkpoint "main is protected and provision could not open a pull request. Open one from $br into main, squash-merge it, then re-run the same command."
  fi
  _rekey_pr_pinned "$url" "$repo" "$sha"
  info "main is protected, so provision opened $url and asked GitHub to squash-merge it at $sha"
  gh pr merge "$url" --repo "$repo" --auto --squash --match-head-commit "$sha" --delete-branch >/dev/null 2>&1 \
    || _rekey_checkpoint "GitHub refused to merge the pull request $url. Check its status, then re-run the same command."
  while :; do
    state="$(gh pr view "$url" --repo "$repo" --json state --jq .state 2>/dev/null || true)"
    case "$state" in
      MERGED) break ;;
      CLOSED) die "the pull request $url was closed without being merged. Re-run the same command to open another." ;;
    esac
    if ((waited >= REKEY_PR_WAIT)); then
      gh pr merge "$url" --repo "$repo" --disable-auto >/dev/null 2>&1 || true
      _rekey_checkpoint "GitHub has not merged the pull request $url within $((REKEY_PR_WAIT / 60)) minutes, so provision has turned its auto-merge off. Once it is squash-merged into main, check that $br still points to $sha before deleting that review branch if it remains. Then re-run the same command."
    fi
    sleep "$REKEY_PR_POLL"; waited=$((waited + REKEY_PR_POLL))
  done
  _fetch_main
  if ! git diff --quiet "$sha" origin/main --; then
    die "MAIN DOES NOT MATCH THE CHECKED COMMIT. GitHub merged $url, but main's files now differ from the commit provision checked ($sha). The server deploys main by itself, so review main at once: git diff $sha origin/main. Do not re-run provision until main is what you expect."
  fi
  # The squash merge holds the same files as the checked commit. Move this
  # clone's main onto it, so later commits are a fast-forward of main too.
  if [[ "$(git symbolic-ref -q --short HEAD || true)" == main && "$(git rev-parse HEAD)" == "$sha" ]]; then
    git reset -q --keep origin/main
  fi
  ok "GitHub merged $url, so main carries the re-key"
}

# seal_inventory — keep secrets/recovery.sops's copy of ansible/hosts current
# (ANSIBLE_HOSTS_B64), without printing either. Commits when it changed.
seal_inventory() {
  local want have
  want="$(base64 < ansible/hosts | tr -d '\n')"
  have=""
  [[ -f secrets/recovery.sops ]] && have="$(sops_dotenv secrets/recovery.sops 2>/dev/null | sed -n 's/^ANSIBLE_HOSTS_B64=//p' | head -1)"
  if [[ "$want" == "$have" ]]; then
    ok "secrets/recovery.sops holds the current inventory"
    return 0
  fi
  if [[ "${DRY_RUN:-0}" == "1" ]]; then
    info "[dry-run] would seal ansible/hosts into secrets/recovery.sops and commit it"
    return 0
  fi
  printf '%s' "$want" | SERVER_ROOT="$PWD" bash "$(dirname "${BASH_SOURCE[0]}")/../set-app-secret.sh" --recovery ANSIBLE_HOSTS_B64 >/dev/null \
    || die "could not seal the inventory into secrets/recovery.sops"
  git add secrets/recovery.sops
  git commit -q -m "secrets: seal the inventory into the recovery set ($HOST_ALIAS)" || die "git commit failed; is commit signing set up?"
  ok "sealed the inventory into secrets/recovery.sops and committed it; push it with your next change"
}

# github_ssh_url <url> — the SSH form of a GitHub remote, so a read-only
# deploy key can read a private repository.
github_ssh_url() {
  local u="$1"
  case "$u" in
    https://github.com/*) u="${u#https://github.com/}"; u="${u%.git}"; printf 'git@github.com:%s.git' "$u" ;;
    *) printf %s "$u" ;;
  esac
}

# --- the release tree (docs/15) ---------------------------------------------
# provision.sh and restore.sh build every server straight onto the release
# tree: root fetches, verifies and exports each signed commit itself, and the
# box never holds a checkout. These helpers read the inventory for it.

# inv_value <key> — inv_get without the quotes inventory-to-ini.py or a
# hand-written inventory may put around a value.
inv_value() {
  local v; v="$(inv_get "$@")"
  v="${v#\'}"; v="${v%\'}"; v="${v#\"}"; v="${v%\"}"
  printf %s "$v"
}
inv_true() { case "$(inv_value "$1" | tr '[:upper:]' '[:lower:]')" in true|yes|1) return 0 ;; *) return 1 ;; esac; }
# inv_on_by_default <key> — true unless the inventory sets the key to false.
# The access settings (restricted mode, the release tree, signed deploys) are
# on when the inventory is silent, so only an explicit false turns them off.
inv_on_by_default() { case "$(inv_value "$1" | tr '[:upper:]' '[:lower:]')" in false|no|0) return 1 ;; *) return 0 ;; esac; }

# release_tree_problem — prints why the inventory cannot be built onto the
# release tree, or nothing when it can.
release_tree_problem() {
  local url
  if ! inv_on_by_default deploy_release_tree; then
    echo "ansible/hosts turns the release tree off (deploy_release_tree=false). provision.sh and restore.sh build every server onto the release tree (docs/15-release-tree.md): remove that setting, and set deploy_repo_url in the inventory, with deploy_allowed_signers for signed deploys."
    return
  fi
  url="$(inv_value deploy_repo_url)"
  if [[ ! "$url" =~ ^git@github\.com:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
    echo "deploy_repo_url in the inventory is '${url}'. The box fetches the private server repo with its read-only deploy key, so set the SSH form, git@github.com:<owner>/<repo>.git."
  elif [[ "$url" == *:yourorg/* || "$url" == *:example-org/* ]]; then
    echo "deploy_repo_url in the inventory is still the example ('${url}'). Set it to this server repo's SSH URL, git@github.com:<owner>/<repo>.git."
  fi
}

# connect_user — the account the plays and the ssh checks connect as.
connect_user() {
  local u; u="$(inv_value ansible_user)"
  # Restricted mode is the default, and its plays connect as admin.
  if [[ -z "$u" ]]; then if inv_on_by_default deploy_restricted_mode; then u="admin"; else u="deploy"; fi; fi
  printf %s "$u"
}

# deploy_cmd <cmd> — <cmd> to run as the deploy account. In restricted mode
# the plays connect as admin, which becomes deploy through sudo.
deploy_cmd() {
  if [[ "$(connect_user)" == deploy ]]; then printf %s "$1"; else printf 'sudo -n -u deploy -H bash -c %q' "$1"; fi
}

# deploy_key_path — the deploy key's path on the box: the inventory's
# deploy_release_key_source (the deploy-user role copies the key from there),
# or the role's default. It must be a file in the deploy account's home,
# because the key is made as that account. Fails for anything else.
deploy_key_path() {
  local k
  k="$(inv_value deploy_release_key_source)"
  k="${k//\{\{ deploy_user \}\}/deploy}"; k="${k//\{\{deploy_user\}\}/deploy}"
  [[ -n "$k" ]] || k=/home/deploy/.ssh/github-deploy
  [[ "$k" =~ ^/home/deploy/[A-Za-z0-9._/-]+$ && "$k" != *..* && "$k" != */ ]] || return 1
  printf %s "$k"
}

# register_deploy_key <owner/repo> <public key> <title> — register the key on
# GitHub as a read-only deploy key with the operator's gh sign-in, or find it
# there already, then read it back from GitHub's API. A key that GitHub
# reports with write access (read_only false) is removed and the run stops:
# the box must never hold a key that can push. Any other answer, an API error
# included, stops the run and deletes nothing. Needs gh signed in as a
# repository administrator.
register_deploy_key() {
  local repo="$1" pub="$2" title="$3" id="" ro="" line
  pub="$(printf '%s' "$pub" | awk '{ print $1" "$2 }')"
  while IFS= read -r line; do
    [[ "$(printf '%s' "$line" | cut -f3 | awk '{ print $1" "$2 }')" == "$pub" ]] || continue
    id="$(printf '%s' "$line" | cut -f1)"
  done < <(gh api --paginate "repos/$repo/keys" --jq '.[] | [(.id | tostring), (.read_only | tostring), .key] | @tsv' 2>/dev/null)
  if [[ -z "$id" ]]; then
    id="$(gh api -X POST "repos/$repo/keys" -f "title=$title" -f "key=$pub" -F read_only=true --jq '.id | tostring' 2>/dev/null)" || id=""
    if [[ ! "$id" =~ ^[0-9]+$ ]]; then
      printf '\n%sCHECKPOINT (a person):%s GitHub refused the server'"'"'s deploy key for %s, although gh is signed in as an administrator.\n' "$_C_YELLOW" "$_C_RESET" "$repo"
      info "The token may lack the scope to add keys, or the key may already be in use elsewhere on GitHub. Register it by hand under the repository's Settings, Deploy keys, with 'Allow write access' unticked. The key:"
      info "  $pub"
      info "Or: gh repo deploy-key add - --repo $repo --title '$title' <<< '$pub'"
      info "Then re-run the same command."
      exit 2
    fi
    info "registered the server's deploy key on $repo"
  fi
  ro="$(gh api "repos/$repo/keys/$id" --jq '.read_only | tostring' 2>/dev/null || true)"
  if [[ "$ro" != true && "$ro" != false ]]; then
    die "could not read the server's deploy key on $repo (key $id) back from GitHub (the answer was '${ro:-empty}'), so provision cannot confirm that it is read-only. It has deleted nothing. Check gh's sign-in and GitHub's status, then re-run the same command."
  fi
  if [[ "$ro" == false ]]; then
    if gh api -X DELETE "repos/$repo/keys/$id" >/dev/null 2>&1; then
      die "GitHub reports the server's deploy key on $repo (key $id) as able to write (read_only is '${ro:-unknown}'), so provision has removed it from the repository. The release tree needs a read-only key. Re-run the same command to register it again."
    fi
    die "GitHub reports the server's deploy key on $repo (key $id) as able to write (read_only is '${ro:-unknown}'), and provision could not remove it. Delete it under the repository's Settings, Deploy keys, then re-run the same command."
  fi
  ok "GitHub confirms that the server's deploy key on $repo is read-only"
}

# gh_is_repo_admin <owner/repo> — true when gh is signed in as an
# administrator of the repository, which registering a deploy key needs.
gh_is_repo_admin() {
  gh_works || return 1
  [[ "$(gh api "repos/$1" --jq '.permissions.admin | tostring' 2>/dev/null || true)" == true ]]
}

# check_github_cli <ssh-url> — a preflight note: without gh signed in as a
# repository administrator, the run stops at the deploy key for a person.
check_github_cli() {
  local repo; repo="$(github_repo_slug "$1")"
  if ! gh_works; then
    warn "the GitHub CLI (gh) is not installed, so the run will stop at the deploy key for a person to register it. To avoid the stop, install gh and run: gh auth login"
  elif ! gh_is_repo_admin "$repo"; then
    warn "gh is not signed in as an administrator of $repo, so the run will stop at the deploy key for a person to register it. To avoid the stop, run: gh auth login (with an account that administers $repo)"
  else
    ok "gh is signed in as an administrator of $repo"
  fi
}

# ensure_deploy_key <ssh-url> — the release tree fetches the server repo with
# a read-only deploy key. Bootstrap makes the key in the deploy account's
# home, at deploy_release_key_source (default ~deploy/.ssh/github-deploy; a
# server may use its own name), and the first site play copies it to
# /etc/vps-scaffold/deploy-key for root, which uses that copy from then on. A
# box bootstrapped before bootstrap made the key gets it here. Either way the
# box pins GitHub's host key for the deploy account. With gh signed in as a
# repository administrator, the key is registered read-only and confirmed
# through GitHub's API (register_deploy_key). Then the box tests access with the key
# itself. Without gh, a key that already works is accepted as before, and a
# key that does not stops the run with the command that registers it.
ensure_deploy_key() {
  local url="$1" kh key qk repo test_cmd pub_cmd pubkey _try
  [[ "$url" == git@github.com:* ]] || die "the repo URL '$url' is not a GitHub SSH URL; the release tree needs git@github.com:<owner>/<repo>.git"
  key="$(deploy_key_path)" || die "deploy_release_key_source in the inventory is '$(inv_value deploy_release_key_source)'. It must be a file in the deploy account's home, such as /home/deploy/.ssh/github-deploy."
  qk="$(printf %q "$key")"
  repo="$(github_repo_slug "$url")"
  local deploy_test="GIT_SSH_COMMAND='ssh -i $qk -o IdentitiesOnly=yes -o ConnectTimeout=20 -o ServerAliveInterval=15 -o ServerAliveCountMax=4' timeout -k 5 60 git ls-remote $url HEAD"
  # As vps-release fetches: root's copy of the key and the pinned known_hosts.
  local root_test="sudo -n env GIT_SSH_COMMAND='ssh -F /dev/null -i /etc/vps-scaffold/deploy-key -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=/etc/vps-scaffold/known_hosts -o GlobalKnownHostsFile=/dev/null -o ConnectTimeout=20 -o ServerAliveInterval=15 -o ServerAliveCountMax=4' timeout -k 5 60 git ls-remote $url HEAD"
  if [[ "${DRY_RUN:-0}" == "1" ]]; then
    if remote_test "$root_test" || remote_test "$(deploy_cmd "$deploy_test")"; then ok "the box can read $url with its deploy key"; fi
    if gh_is_repo_admin "$repo"; then
      info "[dry-run] would register the box's deploy key on $repo with gh, and confirm through GitHub's API that it is read-only"
    else
      info "[dry-run] gh cannot register deploy keys on $repo, so a key GitHub does not yet accept would stop the run for a person to register it"
    fi
    return 0
  fi
  if remote_test 'sudo -n test -f /etc/vps-scaffold/deploy-key'; then
    test_cmd="$root_test"
    pub_cmd='sudo -n ssh-keygen -y -f /etc/vps-scaffold/deploy-key'
  else
    kh="$(dirname "${BASH_SOURCE[0]}")/../../../ansible/roles/deploy-user/files/github_known_hosts"
    [[ -f "$kh" ]] || die "GitHub's pinned host key is missing ($kh)"
    ssh "${_SSH_OPTS[@]}" "$(_target)" "$(deploy_cmd 'umask 077; mkdir -p ~/.ssh; touch ~/.ssh/known_hosts; while IFS= read -r l; do case "$l" in github.com\ *) grep -qxF "$l" ~/.ssh/known_hosts || printf "%s\n" "$l" >> ~/.ssh/known_hosts;; esac; done')" < "$kh"
    ssh_box "$(deploy_cmd "umask 077; mkdir -p \"\$(dirname $qk)\"; test -f $qk || ssh-keygen -q -t ed25519 -N '' -C \"deploy@\$(hostname) read-only\" -f $qk; grep -q '^Host github.com' ~/.ssh/config 2>/dev/null || printf 'Host github.com\n  IdentityFile %s\n  IdentitiesOnly yes\n' $qk >> ~/.ssh/config")" >/dev/null
    test_cmd="$(deploy_cmd "$deploy_test")"
    pub_cmd="$(deploy_cmd "cat $qk.pub")"
  fi
  pubkey="$(ssh_box "$pub_cmd" 2>/dev/null | awk 'NF >= 2 { print $1" "$2; exit }')"
  [[ "$pubkey" =~ ^ssh-[a-z0-9-]+\ [A-Za-z0-9+/=]+$ ]] || die "could not read the deploy key's public half from the box ($key)"
  if gh_is_repo_admin "$repo"; then
    register_deploy_key "$repo" "$pubkey" "$HOST_ALIAS read-only"
    # GitHub can take a few seconds to accept a new key.
    for _try in 1 2 3 4 5 6; do
      remote_test "$test_cmd" && { ok "the box can read $url with its deploy key ($key)"; return 0; }
      sleep "${DEPLOY_KEY_RETRY_SECONDS:-5}"
    done
    die "GitHub has the server's read-only deploy key on $repo, but the box still cannot read $url with it. Check the box's network access to github.com, then re-run the same command."
  fi
  if remote_test "$test_cmd"; then
    ok "the box can read $url with its deploy key ($key)"
    warn "gh cannot read $repo's deploy keys, so provision has not confirmed that this key is read-only. Check it under the repository's Settings, Deploy keys."
    return 0
  fi
  printf '\n%sCHECKPOINT (a person):%s register the server'"'"'s deploy key on GitHub, read-only.\n' "$_C_YELLOW" "$_C_RESET"
  info "Repository $repo, Settings, Deploy keys, Add deploy key; leave 'Allow write access' unticked. The key ($key):"
  info "  $pubkey"
  info "Or, with the GitHub CLI signed in as a repository admin:"
  info "  gh repo deploy-key add - --repo $repo --title '$HOST_ALIAS read-only' <<< '$pubkey'"
  info "Then re-run the same command; the stages so far skip."
  exit 2
}
