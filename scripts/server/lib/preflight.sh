#!/usr/bin/env bash
# shellcheck disable=SC2016,SC2029  # the probe is single-quoted and runs on the box over ssh on purpose
# preflight.sh -- the checks provision.sh makes before anything changes.
#
# Sourced by provision.sh after orchestrate.sh. The checks that need the
# network or a child process (Ansible, sops, git, ssh) run side by side as
# background jobs, each writing its findings to a file, so the whole preflight
# takes a few seconds rather than the sum of its checks. Every finding is a
# line of one plain sentence that says what to fix:
#
#   FAIL <sentence>    a gate: the run stops after the preflight lists them all
#   WARN <sentence>    a note: the run goes on
#   OK <sentence>      what was checked and found fine
#
# Every job must end with at least one of those lines: a job that prints none
# (it crashed, or an unexpected error stopped it) is reported as a FAIL, and a
# job that outlives its limit is killed, with everything it started, and
# reported as a FAIL that names what it was waiting for. A check never reads
# from the keyboard: its input is /dev/null and its prompts are switched off,
# so one that would ask fails instead of waiting. A check reads and never
# changes the server or the repository. It prints
# the names of things and never a value, so a secret is on no screen and on
# no command line (the inventory reaches the checks on a pipe, not an
# argument).
#
# What it covers:
#   inventory    scripts/check-inventory.sh on the tracked inventory, and
#                ansible-inventory's own reading of the INI inventory the
#                plays use: the variables the plays need are present, the
#                list variables are lists and not strings, and the true/false
#                settings are true or false
#   tools        the laptop's tools and their versions, and the Ansible
#                collections at the versions requirements.yml pins
#   plays        ansible-playbook --syntax-check on every play the run uses,
#                and the plays' own assert and fail tasks, collected from the
#                plays and their roles and run on this laptop against the
#                inventory (preflight-asserts.py), so that what bootstrap or
#                the site play would refuse is refused here
#   local play   a one-task play delegated to this laptop with the run's
#                configuration, and a temporary folder that can be written
#   signing      the commit-signing key can sign without a prompt
#   github       gh's scopes and a dry push to the intended branch
#   secrets      sops decrypts every file under secrets/ with this laptop's key
#   server       the server's SSH port answers; when a login exists, its
#                system, memory, disk and its route to the Ubuntu archive,
#                GitHub and the image registries (a read-only look)
#
# keep_awake stops a sleeping laptop from ending the run (macOS: caffeinate).

PF_DIR="" PF_ORDER=() PF_PIDS=() PF_LIMITS=() PF_WAITS=() PF_STARTS=() PF_JOBS=() PF_AGAIN=()
# Set by pf_try_root_key, read by stage 1 so a refused root key is tried once.
PF_ROOT_KEY=""

# The least a server needs. The scaffold supports 1 GB of memory, which a
# provider's kernel reports as about 950 MB, so the floor sits below that.
# Disk: a deploy refuses to start below deploy_engine_min_free_mb (1024 MB,
# ansible/roles/deploy-user/defaults/main.yml), so less free space than that
# is a gate. Under 8 GB free is a note only: a first deploy pulls every image
# and the disk watch alerts at 80% used (docs/08, "Disk use"), and 8 GB is a
# rule of thumb for staying under that line, not a measurement.
PF_MIN_MEM_KB=${PF_MIN_MEM_KB:-800000}
PF_MIN_DISK_KB=${PF_MIN_DISK_KB:-1048576}
PF_WARN_DISK_KB=${PF_WARN_DISK_KB:-8000000}
# Hybrid post-quantum age keys (age1pq1...) need age 1.3.0 and sops 3.12.0
# (setup.sh, "age-keys"). A classical owner key works with older tools, so the
# floors apply only where the owner key is hybrid.
PF_MIN_SOPS=3.12 PF_MIN_AGE=1.3
# Each job has its own limit in seconds (preflight_run). PF_JOB_TIMEOUT
# replaces every limit; the tests use it. A check that reaches its limit has
# found nothing yet, because a busy computer is slow too, so it is run once
# more with PF_SLOWER times the limit.
PF_SLOWER=4

# --- keeping the laptop awake -------------------------------------------------
# keep_awake -- a sleeping laptop drops the SSH connection and ends the run
# part-way (the 14 December trial lost an hour to it). On macOS, caffeinate
# holds off display, idle, disk and system sleep, and AC-power sleep, for as
# long as this script's process lives (-w), so it ends with the run however
# the run ends. A dry run changes nothing and takes seconds, so it skips this.
keep_awake() {
  [[ "${DRY_RUN:-0}" == "1" ]] && return 0
  case "${PREFLIGHT_OS:-$(uname -s)}" in
    Darwin)
      if command -v caffeinate >/dev/null 2>&1; then
        caffeinate -dimsw "$$" >/dev/null 2>&1 &
        ok "this computer stays awake until the run ends (caffeinate -dimsw $$)"
      else
        warn "caffeinate was not found, so this computer may sleep during the run and end it; keep the lid open and the power on, or turn off sleep in System Settings."
      fi ;;
    Linux)
      warn "Linux: provision cannot keep this machine awake by itself. A machine that suspends ends the run, so run the same command under systemd-inhibit --what=sleep:idle --why='backbar provision' <the command>, and keep the lid open, because systemd-inhibit does not prevent the suspend that closing the lid causes. If systemd-inhibit reports Access denied, as it does for a user signed in over SSH, prevent the computer from suspending in its power settings, and run the command without systemd-inhibit." ;;
    *)
      warn "provision cannot keep this machine awake by itself. A machine that sleeps ends the run, so turn off sleep before you start." ;;
  esac
}

# --- the jobs -------------------------------------------------------------------
# _pf_start <name> <seconds> <what it may be waiting for> <function> [args...]
# The job's input is /dev/null and its prompts are off. _pf_wait polls the
# jobs. At a job's limit it kills the job and everything it started, and runs
# the job once more.
_pf_start() {
  local name="$1" secs="$2" what="$3"; shift 3
  PF_ORDER+=("$name") PF_LIMITS+=("${PF_JOB_TIMEOUT:-$secs}") PF_WAITS+=("$what")
  PF_JOBS+=("$(printf '%q ' "$@")") PF_AGAIN+=("")
  _pf_run $((${#PF_ORDER[@]} - 1))
}

# _pf_run <index> -- start that job, for the first or the second time.
_pf_run() {
  ( export GIT_TERMINAL_PROMPT=0 SSH_ASKPASS_REQUIRE=never GH_PROMPT_DISABLED=1
    eval "${PF_JOBS[$1]}" > "$PF_DIR/${PF_ORDER[$1]}" 2>&1 < /dev/null ) &
  PF_PIDS[$1]="$!"
  PF_STARTS[$1]="$(date +%s)"
}

# _pf_kill_tree <pid> -- the process and everything it started.
_pf_kill_tree() {
  local pid="$1" child
  for child in $(pgrep -P "$pid" 2>/dev/null || true); do _pf_kill_tree "$child"; done
  kill "$pid" 2>/dev/null || true
}

# preflight_cleanup -- kill every job still running and remove the scratch
# folder. provision.sh calls it from its exit trap, so Ctrl-C and any other
# exit leave nothing behind.
preflight_cleanup() {
  local pid
  for pid in ${PF_PIDS[@]+"${PF_PIDS[@]}"}; do _pf_kill_tree "$pid"; done
  PF_PIDS=()
  [[ -z "$PF_DIR" ]] || rm -rf "$PF_DIR"
  PF_DIR=""
}

_pf_wait() {
  local i now alive
  while :; do
    alive=0; now="$(date +%s)"
    for i in "${!PF_PIDS[@]}"; do
      [[ -n "${PF_PIDS[$i]}" ]] || continue
      if kill -0 "${PF_PIDS[$i]}" 2>/dev/null; then
        if ((now - PF_STARTS[i] >= PF_LIMITS[i])); then
          _pf_kill_tree "${PF_PIDS[$i]}"
          wait "${PF_PIDS[$i]}" 2>/dev/null || true
          if [[ -z "${PF_AGAIN[$i]}" ]]; then
            PF_AGAIN[i]="${PF_LIMITS[$i]}" PF_LIMITS[i]=$((PF_LIMITS[i] * PF_SLOWER)) alive=1
            info "the ${PF_ORDER[$i]} check did not finish in ${PF_AGAIN[$i]} seconds, so it is running once more, for up to ${PF_LIMITS[$i]} seconds"
            _pf_run "$i"
            continue
          fi
          printf 'FAIL the %s check did not finish, first in %s seconds and then in %s, so it has not shown whether anything is wrong. This computer may be too busy, or %s. Close other programs, and run the same command again.\n' \
            "${PF_ORDER[$i]}" "${PF_AGAIN[$i]}" "${PF_LIMITS[$i]}" "${PF_WAITS[$i]}" >> "$PF_DIR/${PF_ORDER[$i]}"
          PF_PIDS[i]=""
        else
          alive=1
        fi
      else
        wait "${PF_PIDS[$i]}" 2>/dev/null || true
        PF_PIDS[i]=""
      fi
    done
    ((alive)) || return 0
    sleep 0.2
  done
}

_pf_collect() {
  local name line seen
  for name in "${PF_ORDER[@]}"; do
    seen=0
    if [[ -f "$PF_DIR/$name" ]]; then
      while IFS= read -r line; do
        case "$line" in
          "FAIL "*) gate_fail "${line#FAIL }"; seen=1 ;;
          "WARN "*) warn "${line#WARN }"; seen=1 ;;
          "OK "*) ok "${line#OK }"; seen=1 ;;
        esac
      done < "$PF_DIR/$name"
    fi
    ((seen)) || gate_fail "the $name check ended without saying whether it passed, which means the check itself failed; run the same command again, and report it if it happens again."
  done
}

# version_ge <have> <want> -- true when dotted version <have> is at least <want>.
version_ge() {
  python3 -I -c '
import re, sys
def v(s): return [int(x) for x in re.findall(r"\d+", s)[:3]] + [0] * 3
a, b = v(sys.argv[1])[:3], v(sys.argv[2])[:3]
sys.exit(0 if a >= b else 1)' "$1" "$2" 2>/dev/null
}

# --- inventory ---------------------------------------------------------------------
# The tracked inventory, then the INI inventory the plays read. The trial's
# quoted list passed the tracked inventory and became a string in the INI.
pf_inventory() {
  local out line n=0 json rc=0 ini="${INVENTORY_FILE:-ansible/hosts}"
  if [[ -f ansible/inventory.yml ]]; then
    out="$(SERVER_ROOT="$PWD" bash "$PF_SCRIPT_DIR/check-inventory.sh" 2>&1 >/dev/null)" || rc=$?
    if ((rc != 0)); then
      while IFS= read -r line; do
        [[ -n "$line" ]] || continue
        n=$((n + 1)); ((n <= 8)) || break
        printf 'FAIL ansible/inventory.yml: %s\n' "${line#check-inventory: }"
      done <<< "$out"
    else
      echo "OK ansible/inventory.yml passes scripts/check-inventory.sh"
    fi
  fi
  command -v ansible-inventory >/dev/null 2>&1 || { echo "FAIL ansible-inventory is not installed, so the inventory cannot be checked; install Ansible (pip3 install --user ansible)."; return 0; }
  rc=0
  json="$(ANSIBLE_CONFIG=scaffold/ansible/ansible.cfg ansible-inventory -i "$ini" --host "$HOST_ALIAS" 2>/dev/null)" || rc=$?
  if ((rc != 0)) || [[ -z "$json" ]]; then
    printf 'FAIL Ansible cannot read %s for %s; run ansible-inventory -i %s --host %s to see which line it refuses.\n' "$ini" "$HOST_ALIAS" "$ini" "$HOST_ALIAS"
    return 0
  fi
  [[ ! -f ansible/inventory.yml ]] || pf_tracked_agrees <<< "$json"
  printf '%s' "$json" | python3 -I -c '
import json, sys
ini = sys.argv[1]
try:
    v = json.load(sys.stdin)
except ValueError:
    print("FAIL Ansible gave no readable answer for the inventory %s; run ansible-inventory on it to see why." % ini)
    sys.exit(0)

def on(x, default):
    if x is None or x == "":
        return default
    if isinstance(x, bool):
        return x
    return str(x).strip().lower() in ("true", "yes", "1", "on")

bad, warns = [], []
for k in ("deploy_allowed_signers", "deploy_access_exceptions"):
    if k in v and not isinstance(v[k], list):
        kind = "a string" if isinstance(v[k], str) else "not a list"
        bad.append("%s is %s in %s, and Ansible needs a list; write it as %s=[\"...\"] with no quotes around the brackets, or as a YAML list." % (k, kind, ini, k))
signed = on(v.get("deploy_verify_signature"), True)
tree = on(v.get("deploy_release_tree"), True)
if signed and tree and not bad:
    s = v.get("deploy_allowed_signers")
    if s is None or s == []:
        # orchestrate.sh accepts an empty list (provision then checks only that
        # each commit is signed), so this is a note, not a gate.
        warns.append("deploy_allowed_signers is empty in %s, so the server will accept a push to main only if GitHub signed it; to accept your own signed commits, set it to the allowed-signers lines of your signing key." % ini)
    elif any(not isinstance(x, str) or len(x.split()) < 3 for x in s):
        bad.append("an entry of deploy_allowed_signers in %s is not a line of the form: principal key-type key; correct it." % ini)
for k in ("deploy_restricted_mode", "deploy_release_tree", "deploy_verify_signature", "notify_deadman_accept_none",
          "log_export_accept_none", "notify_heartbeat_cloudwatch", "vps_drill_box"):
    x = v.get(k)
    if x is not None and not isinstance(x, bool) and str(x).strip().lower() not in ("true", "false", "yes", "no", "1", "0", "on", "off"):
        bad.append("%s is set to a value that is neither true nor false in %s; set it to true or false." % (k, ini))
host = v.get("ansible_host")
if not isinstance(host, str) or not host.strip():
    bad.append("ansible_host is not set in %s; set it to the server'"'"'s IPv4 address." % ini)
for w in warns:
    print("WARN " + w)
for b in bad:
    print("FAIL " + b)
if not bad:
    print("OK the inventory %s has its variables as the plays need them (lists are lists)" % ini)
' "$ini"
}

# pf_tracked_agrees -- reads Ansible's JSON for ansible/hosts, and names each
# variable whose value there is not the one the server will read, which comes
# from ansible/inventory.yml and secrets/host/vars.env.sops. The connection's
# settings belong to this laptop, and provision.sh copies the alert token
# itself (seed_ntfy_token), so neither is compared.
pf_tracked_agrees() {
  local d have tracked
  have="$(cat)"
  d="$(umask 077 && mktemp -d)" || return 0
  # What stops either of these is reported by the checks above and by pf_sops.
  if { [[ ! -f secrets/host/vars.env.sops ]] || sops_dotenv secrets/host/vars.env.sops; } 2>/dev/null \
      | python3 -I "$PF_SCRIPT_DIR/inventory-to-ini.py" ansible/inventory.yml /dev/stdin "$d/hosts" >/dev/null 2>&1; then
    tracked="$(ansible-inventory -i "$d/hosts" --host "$HOST_ALIAS" 2>/dev/null)" || tracked=""
  fi
  rm -rf "$d"
  [[ -n "${tracked:-}" ]] || return 0
  printf '%s\0%s' "$have" "$tracked" | python3 -I -c '
import json, sys
try:
    have, tracked = (json.loads(x) for x in sys.stdin.read().split("\0"))
except ValueError:
    sys.exit(0)
def plain(x):
    return str(x).strip().lower() if isinstance(x, (bool, str, int, float)) else x
names = sorted(k for k in set(have) | set(tracked)
               if not k.startswith("ansible_") and k != "notify_ntfy_token" and plain(have.get(k)) != plain(tracked.get(k)))
if names:
    print("FAIL ansible/hosts differs from the settings the server will read (ansible/inventory.yml and secrets/host/vars.env.sops) in: %s. Correct whichever is wrong, commit any change, and run the same command again." % ", ".join(names))
'
}

# --- the plays' own assertions -----------------------------------------------------------
# Bootstrap and the site play refuse an inventory at the task that checks it,
# which trial 6 reached nine minutes into image verification (a missing
# deploy_admin_public_key). preflight-asserts.py reads the plays, collects
# every assert and fail task in them and their roles, and runs those on this
# laptop against the inventory, so no list of variables is kept by hand.
pf_asserts() {
  local play args=() any=0
  for play in scaffold/ansible/image-verify.yml scaffold/ansible/bootstrap.yml scaffold/ansible/prepare-first-run.yml scaffold/ansible/site-first-run.yml scaffold/ansible/site-quick.yml; do
    [[ -f "$play" ]] && any=1
  done
  ((any)) || { echo "OK there are no plays here whose assertions could be read"; return 0; }
  command -v ansible-playbook >/dev/null 2>&1 || { echo "FAIL ansible-playbook is not installed, so the plays' assertions cannot be checked; install Ansible (pip3 install --user ansible)."; return 0; }
  # Each stage is checked with the extra variables its own ansible-playbook
  # call passes (provision.sh stages 1 and 6).
  args+=(--run "image_verify_mode=full image_verify_findings_reviewed=${IMAGE_REVIEWED:-false}:scaffold/ansible/image-verify.yml,scaffold/ansible/bootstrap.yml")
  args+=(--run "trim_apply=true:scaffold/ansible/prepare-first-run.yml,scaffold/ansible/site-first-run.yml,scaffold/ansible/site-quick.yml")
  python3 -I "$PF_SCRIPT_DIR/preflight-asserts.py" --inventory "${INVENTORY_FILE:-ansible/hosts}" --host "$HOST_ALIAS" \
    --config scaffold/ansible/ansible.cfg --timeout 600 "${args[@]}"
}

# --- tools and collections ---------------------------------------------------------------
pf_tools() {
  local out
  out="$(_pf_tools_checks)"
  [[ -z "$out" ]] || printf '%s\n' "$out"
  [[ "$out" == *"FAIL "* ]] || echo "OK this computer's tools, their versions and the Ansible collections are in order"
}

# pf_owner_key_is_hybrid -- true when this laptop's owner key, or a recipient
# in .sops.yaml, is a hybrid post-quantum age key (age1pq1...).
pf_owner_key_is_hybrid() {
  local kf pub
  if kf="$(owner_age_key_file)"; then
    pub="$(age-keygen -y "$kf" 2>/dev/null | head -1 || true)"
    [[ "$pub" == age1pq1* ]] && return 0
  fi
  [[ -f .sops.yaml ]] && grep -v '^[[:space:]]*#' .sops.yaml | grep -q 'age1pq1'
}

_pf_tools_checks() {
  local c missing=() v
  for c in ansible-playbook ansible-inventory ansible-galaxy sops age-keygen ssh ssh-keygen git python3 openssl; do
    command -v "$c" >/dev/null 2>&1 || missing+=("$c")
  done
  if ((${#missing[@]})); then
    echo "FAIL these tools are not installed on this computer: ${missing[*]}; install them (docs/01-prerequisites.md) and run the same command again."
    return 0
  fi
  python3 -I -c 'import yaml' 2>/dev/null || echo "FAIL python3 cannot import yaml, which the inventory checks need; install PyYAML (pip3 install --user pyyaml)."
  if pf_owner_key_is_hybrid; then
    v="$(sops --version --disable-version-check 2>/dev/null | sed -n 's/^sops \([0-9][0-9.]*\).*/\1/p' | head -1)"
    if [[ -z "$v" ]]; then v="$(sops --version 2>/dev/null | sed -n 's/^sops \([0-9][0-9.]*\).*/\1/p' | head -1)"; fi
    if [[ -n "$v" ]] && ! version_ge "$v" "$PF_MIN_SOPS"; then
      echo "FAIL sops $v is older than $PF_MIN_SOPS, which the hybrid post-quantum owner key needs; upgrade it (macOS: brew upgrade sops)."
    fi
    v="$(age-keygen --version 2>/dev/null | sed -n 's/^v\{0,1\}\([0-9][0-9.]*\).*/\1/p' | head -1)"
    if [[ -n "$v" ]] && ! version_ge "$v" "$PF_MIN_AGE"; then
      echo "FAIL age-keygen $v is older than $PF_MIN_AGE, which the hybrid post-quantum owner key needs; upgrade it (macOS: brew upgrade age)."
    fi
  fi
  pf_collections
}

# pf_collections -- each collection requirements.yml pins is installed at that
# version, and the installed ansible-core is new enough for it (the
# collection's meta/runtime.yml names the oldest it supports).
pf_collections() {
  local req=scaffold/ansible/requirements.yml core list
  [[ -f "$req" ]] || return 0
  core="$(ansible-playbook --version 2>/dev/null | sed -n '1s/.*\[core \([0-9][0-9.]*\)\].*/\1/p')"
  list="$(ANSIBLE_CONFIG=scaffold/ansible/ansible.cfg ansible-galaxy collection list --format json 2>/dev/null || true)"
  [[ -n "$list" ]] || return 0
  printf '%s' "$list" | python3 -I -c '
import json, os, re, sys
req, core = sys.argv[1], sys.argv[2]
def num(s): return [int(x) for x in re.findall(r"\d+", s)[:3]] + [0] * 3
try:
    listed = json.load(sys.stdin)
except ValueError:
    sys.exit(0)
have = {}
for path, cols in listed.items():
    for name, meta in cols.items():
        have.setdefault(name, (meta.get("version", ""), os.path.join(path, *name.split("."))))
pins, name = {}, None
for line in open(req):
    m = re.match(r"\s*- name:\s*(\S+)", line)
    if m:
        name = m.group(1)
    m = re.match(r"\s*version:\s*\"?([^\"\s#]+)\"?", line)
    if m and name:
        pins[name] = m.group(1)
bad = []
for name, want in pins.items():
    if not re.fullmatch(r"\d+(\.\d+)*", want) or name not in have:
        continue
    got, where = have[name]
    if got != want:
        bad.append("the Ansible collection %s is at %s, and requirements.yml pins %s; run: python3 scaffold/scripts/install-collections.py" % (name, got, want))
        continue
    try:
        text = open(os.path.join(where, "meta", "runtime.yml")).read()
        m = re.search(r"requires_ansible:\s*[\"\x27]?>=\s*([0-9.]+)", text)
        if m and core and num(core) < num(m.group(1)):
            bad.append("ansible-core %s is older than the %s that %s %s needs; upgrade it (pip3 install --user --upgrade ansible-core)." % (core, m.group(1), name, got))
    except OSError:
        pass
for b in bad:
    print("FAIL " + b)
' "$req" "$core"
}

# --- plays: syntax --------------------------------------------------------------------------
pf_play_syntax() {  # pf_play_syntax <play>
  local play="$1" rc=0
  ANSIBLE_CONFIG=scaffold/ansible/ansible.cfg ansible-playbook --syntax-check \
    -i "${INVENTORY_FILE:-ansible/hosts}" -l "$HOST_ALIAS" "$play" >/dev/null 2>&1 || rc=$?
  if ((rc == 0)); then
    printf 'OK %s passes ansible-playbook --syntax-check\n' "$play"
  else
    printf 'FAIL %s does not pass ansible-playbook --syntax-check, which usually means a collection is missing; run: python3 scaffold/scripts/install-collections.py\n' "$play"
  fi
}

# --- a task delegated to this laptop -----------------------------------------------------------
# The 14 December trial lost 43 minutes to a task delegated to the laptop that
# could not make its temporary folder. First the folders themselves, then one
# real delegated task with the run's configuration and inventory.
# pf_dir_writable <dir> -- true when <dir> is a directory this account can make
# a temporary folder in. It tests the folder itself and then tries mktemp, so
# it does not depend on any mktemp's wording or exit path (the GNU, BSD and
# uutils ones differ on a path that is not a directory).
pf_dir_writable() {
  local d="$1" t
  [[ -d "$d" ]] || mkdir -p "$d" 2>/dev/null || true
  [[ -d "$d" && -w "$d" ]] || return 1
  t="$(mktemp -d "$d/pf.XXXXXX" 2>/dev/null)" || return 1
  [[ -d "$t" ]] || return 1
  rmdir "$t" 2>/dev/null || true
}

pf_local() {
  local d="${HOME:-/nonexistent}/.ansible/tmp" rc=0 play="scaffold/ansible/preflight-local.yml"
  # TMPDIR itself is checked by preflight_run before the jobs start.
  pf_dir_writable "$d" || printf 'FAIL this computer cannot make a temporary folder in %s, which tasks run on this computer need; make that folder writable by your account.\n' "$d"
  if [[ ! -f "$play" ]]; then echo "OK the temporary folders on this computer are writable"; return 0; fi
  ANSIBLE_CONFIG=scaffold/ansible/ansible.cfg ansible-playbook -i "${INVENTORY_FILE:-ansible/hosts}" -l "$HOST_ALIAS" "$play" >/dev/null 2>&1 || rc=$?
  if ((rc != 0)); then
    echo "FAIL a task delegated to this computer could not run (Ansible could not make its temporary folder, or the inventory does not resolve); run: ANSIBLE_CONFIG=scaffold/ansible/ansible.cfg ansible-playbook -i ${INVENTORY_FILE:-ansible/hosts} -l $HOST_ALIAS $play"
  else
    echo "OK a task delegated to this computer runs, so the backup role's local tasks can make their temporary folder"
  fi
}

# --- signing ------------------------------------------------------------------------------------------
# The re-key commit and the deploy commits are signed, and a signing key that
# needs a passphrase would stop the run at a prompt. The check signs a scratch
# file and may not ask: with a passphrase on the key, the key has to be in
# ssh-agent already (-U makes ssh-keygen use the agent alone).
pf_signing() {
  local key pub d out rc=0
  if [[ "$(git config --get commit.gpgsign || true)" != true || "$(git config --get gpg.format || true)" != ssh ]]; then
    echo "WARN commits here are not set up to be signed with an SSH key, so the signing key was not tested; the signing gate above says what to do."
    return 0
  fi
  key="$(git config --get user.signingkey || true)"
  [[ -n "$key" ]] || { echo "WARN git has no user.signingkey, so the signing key was not tested; the signing gate above says what to do."; return 0; }
  key="${key/#\~/$HOME}"
  d="$(umask 077; mktemp -d 2>/dev/null)" || { echo "FAIL this computer cannot make a temporary folder to test the signing key in; make ${TMPDIR:-/tmp} writable."; return 0; }
  printf 'backbar preflight\n' > "$d/scratch"
  case "$key" in
    key::*) printf '%s\n' "${key#key::}" > "$d/key.pub"; pub="$d/key.pub" ;;
    *) pub="${key%.pub}.pub"; [[ -f "$pub" ]] || pub="$key" ;;
  esac
  if [[ ! -f "$pub" ]]; then
    printf 'FAIL the signing key %s is not on this computer; run: bash scripts/setup.sh signing\n' "$key"
    rm -rf "$d"; return 0
  fi
  # A key with no passphrase signs from its file; one with a passphrase must be in the agent.
  if [[ -f "${pub%.pub}" ]] && ssh-keygen -y -P '' -f "${pub%.pub}" >/dev/null 2>&1; then
    ssh-keygen -Y sign -n git -f "${pub%.pub}" "$d/scratch" >/dev/null 2>&1 </dev/null || rc=$?
  else
    ssh-keygen -Y sign -n git -U -f "$pub" "$d/scratch" >/dev/null 2>&1 </dev/null || rc=$?
  fi
  out="${pub%.pub}"
  rm -rf "$d"
  if ((rc != 0)); then
    printf 'FAIL the signing key %s cannot sign without a prompt, so the re-key commit would stop the run; load it into the agent first: ssh-add %s\n' "$pub" "$out"
  else
    echo "OK the commit-signing key signs without a prompt"
  fi
}

# --- GitHub ------------------------------------------------------------------------------------------------
# gh's scopes come from a header of its own API's answer; the token itself is
# never read or printed. A fine-grained token sends no scope header, and then
# the check says nothing.
pf_github() {
  local scopes slug target
  if gh_works; then
    scopes="$(gh api -i user 2>/dev/null | sed -n 's/^[Xx]-[Oo][Aa]uth-[Ss]copes: *//p' | tr -d '\r' | head -1 || true)"
    if [[ -z "$scopes" ]]; then
      echo "OK gh gives no list of scopes (a fine-grained token, or it is not signed in); the deploy key check above says which"
    elif [[ ",$scopes," != *"repo"* ]]; then
      echo "WARN gh is signed in without the repo scope (it has: ${scopes:-none}), so it cannot register the deploy key or open a pull request; run: gh auth refresh -s repo"
    else
      echo "OK gh is signed in with the repo scope"
    fi
  else
    echo "WARN the GitHub CLI (gh) is not installed, so its scopes were not checked; the deploy key check above says what that means."
  fi
  git remote get-url origin >/dev/null 2>&1 || { echo "WARN this repository has no origin remote, so the push check was skipped; the remote gate above says what to do."; return 0; }
  slug="$(github_repo_slug "${DEPLOY_URL:-$(git remote get-url origin)}")"
  if ! target="$(rekey_target "$slug")"; then
    printf 'FAIL could not read the branch protection of main in %s. Check your GitHub sign-in (gh auth status), then re-run the same command.\n' "$slug"
    return 0
  fi
  if GIT_TERMINAL_PROMPT=0 GIT_SSH_COMMAND="${GIT_SSH_COMMAND:-ssh} -o BatchMode=yes -o ConnectTimeout=10" \
      git push --dry-run --no-verify origin "HEAD:refs/heads/$target" >/dev/null 2>&1; then
    echo "OK git can push to origin $target from here (a dry run, nothing sent)"
  else
    printf 'FAIL git push --dry-run origin HEAD:refs/heads/%s failed for %s, so the run could not push the re-key commit. Check the remote, your GitHub access, and that this branch is not behind origin/main (git pull --ff-only).\n' "$target" "$slug"
  fi
}

# --- SOPS ----------------------------------------------------------------------------------------------------
# Decrypt every file under secrets/ to nowhere: output goes to /dev/null, so
# no value is shown, and stderr is dropped because sops may quote a path.
pf_sops() {
  local f kf bad=() n=0 t
  [[ -d secrets ]] || { echo "OK there are no files under secrets/ to decrypt yet"; return 0; }
  if [[ -z "${SOPS_AGE_KEY_FILE:-}" ]] && kf="$(owner_age_key_file)"; then export SOPS_AGE_KEY_FILE="$kf"; fi
  while IFS= read -r f; do
    t="$(sops_file_type "$f")"
    n=$((n + 1))
    sops --decrypt --input-type "$t" --output-type "$t" "$f" >/dev/null 2>&1 || bad+=("$f")
  done < <(find secrets -type f -name '*.sops' | sort)
  if ((${#bad[@]})); then
    printf 'FAIL sops cannot decrypt %d file(s) under secrets/ with this computer'"'"'s age key (first: %s); check SOPS_AGE_KEY_FILE names the owner key that .sops.yaml lists.\n' "${#bad[@]}" "${bad[0]}"
  elif ((n > 0)); then
    printf 'OK sops decrypts all %d files under secrets/ with this computer'"'"'s key\n' "$n"
  else
    echo "OK there are no files under secrets/ to decrypt yet"
  fi
}

# --- the server ----------------------------------------------------------------------------------------------------
# registry_hosts -- the registries the compose stack pulls from, one a line.
registry_hosts() {
  local f
  for f in docker-compose.yml apps/*/docker-compose.yml; do [[ -f "$f" ]] && cat "$f"; done 2>/dev/null \
    | sed -n 's/^[[:space:]]*image:[[:space:]]*["'"'"']\{0,1\}\([^"'"'"'[:space:]@]*\).*/\1/p' \
    | grep -v '\$' \
    | awk '{ n = split($0, p, "/"); h = (n > 1 && (p[1] ~ /[.:]/ || p[1] == "localhost")) ? p[1] : "registry-1.docker.io"; if (h == "docker.io") h = "registry-1.docker.io"; if (!(h in s)) { s[h] = 1; print h } }'
}

# tcp_open <host> <port> <seconds> -- an open TCP connection from this laptop.
# (nc's -w is not a connect timeout on macOS, so Python makes the connection.)
# PF_TCP_OPEN names a replacement command, which the tests use.
tcp_open() {
  if [[ -n "${PF_TCP_OPEN:-}" ]]; then "$PF_TCP_OPEN" "$1" "$2" "$3"; return; fi
  python3 -I -c 'import socket, sys; socket.create_connection((sys.argv[1], int(sys.argv[2])), int(sys.argv[3])).close()' "$1" "$2" "$3" >/dev/null 2>&1
}

# The read-only look at the server, as one command. It runs as whichever
# account the run can sign in with, and needs no sudo.
#
# The network part asks what the setup needs: the mirrors in the server's own
# apt sources, GitHub and the image registries. A name can have addresses that
# do not answer beside others that do, and apt, Docker and git all go on to the
# next address. So every address is tried at the same time, in up to three
# rounds, and one that answers is enough.
_pf_probe_cmd() {
  printf 'hosts=%q; tries=%q; wait_secs=%q\n' "github.com:443 $(registry_hosts | sed '/:[0-9]*$/!s/$/:443/' | tr '\n' ' ')" \
    "${PF_NET_TRIES:-3}" "${PF_NET_SECS:-6}"
  cat <<'PROBE'
. /etc/os-release 2>/dev/null
printf 'os=%s %s\n' "${ID:-unknown}" "${VERSION_ID:-unknown}"
awk '/^MemTotal:/ { print "mem_kb=" $2 }' /proc/meminfo
df -Pk / | awk 'NR == 2 { print "disk_kb=" $4 }'
apt="${PF_APT_DIR:-/etc/apt}"
mirrors="$({ cat "$apt/sources.list" "$apt"/sources.list.d/*.list "$apt"/mirrors/*
  for f in "$apt"/sources.list.d/*.sources; do awk 'BEGIN { RS = "" } !/(^|\n)Enabled:[ \t]*no/' "$f"; done; } 2>/dev/null \
  | sed 's/#.*//' | grep -oE 'https?://[^/[:space:]]+' | sed -E 's#//.*@#//#; s#^http://([^]:]*|\[.*\])$#&:80#; s#^https://([^]:]*|\[.*\])$#&:443#; s#^https?://##' | sort -u)"
reach() {  # reach HOST:PORT: prints net=ok, net=dns, net=no or net=skipped
  # The text comes from files: anything that is not a name and a number is
  # left out and not repeated, because it can hold a login.
  [[ "$1" =~ ^([A-Za-z0-9][A-Za-z0-9.-]*|\[[0-9A-Fa-f:.]+\]):([0-9]+)$ ]] || { echo "net=skipped"; return 0; }
  local host="${BASH_REMATCH[1]}" port="${BASH_REMATCH[2]}" addrs addr round pids pid n
  host="${host#[}"; host="${host%]}"
  for ((round = 1; round <= tries; round++)); do
    ((round == 1)) || sleep 2
    addrs="$(getent ahosts "$host" 2>/dev/null | awk '$2 == "STREAM" { print $1 }' | sort -u)"
    pids=()
    for addr in $addrs; do
      timeout "$wait_secs" bash -c 'exec 3<>"/dev/tcp/$1/$2"' _ "$addr" "$port" 2>/dev/null & pids+=("$!")
    done
    for pid in ${pids[@]+"${pids[@]}"}; do
      if wait "$pid"; then echo "net=ok $1"; return; fi
    done
  done
  n="$(printf '%s' "$addrs" | grep -c .)"
  if ((n)); then echo "net=no $1 $n $tries $wait_secs"; else echo "net=dns $1 $tries"; fi
}
set -f
for hp in ${mirrors:-archive.ubuntu.com:80} $hosts; do reach "$hp" & done
wait
PROBE
}

# pf_server <ssh target or ''> -- the port, then the facts.
pf_server() {
  local target="$1" out line os="" mem="" disk="" down=() skipped=0 reaches="its Ubuntu mirrors, GitHub and the image registries" port host n tries secs
  port="$(inv_value ansible_port)"; port="${port:-22}"
  if ! tcp_open "$BOX_IP" "$port" 6 && ! tcp_open "$BOX_IP" "$port" 15; then
    printf 'FAIL this computer cannot reach %s on SSH port %s, in two tries of up to 6 and 15 seconds; check the address in ansible/hosts, that the server is running, and the provider'"'"'s firewall.\n' "$BOX_IP" "$port"
    return 0
  fi
  echo "OK the server answers on SSH port $port"
  if [[ -z "$target" ]]; then
    echo "WARN the server's system, memory, disk and network are not checked yet, because no login to it exists before bootstrap; the image verification stage checks the image."
    return 0
  fi
  # Root's key is tried as stage 1 tries it, with no inventory key.
  local opts=("${_SSH_OPTS[@]}")
  [[ "$target" == root@* ]] && opts=(-o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=8)
  if ! out="$(ssh "${opts[@]}" "$target" "bash -c $(printf '%q' "$(_pf_probe_cmd)")" 2>/dev/null)"; then
    printf 'FAIL this computer could not run the read-only server check over SSH as %s; run: ssh %s true\n' "$target" "$target"
    return 0
  fi
  while IFS= read -r line; do
    case "$line" in
      os=*) os="${line#os=}" ;;
      mem_kb=*) mem="${line#mem_kb=}" ;;
      disk_kb=*) disk="${line#disk_kb=}" ;;
      net=skipped) skipped=$((skipped + 1)) ;;
      net=no\ *)
        read -r host n tries secs <<< "${line#net=no }"
        down+=("$host accepted no connection on any of its $n address(es), in $tries rounds of up to $secs seconds") ;;
      net=dns\ *)
        read -r host tries <<< "${line#net=dns }"
        down+=("the server's DNS gave no address for ${host%:*} in $tries tries") ;;
    esac
  done <<< "$out"
  [[ "$os" == "ubuntu 24.04" ]] || printf 'FAIL the server runs %s, and Backbar needs Ubuntu 24.04; rebuild it from the provider'"'"'s Ubuntu 24.04 LTS image.\n' "${os:-an unknown system}"
  if [[ "$mem" =~ ^[0-9]+$ ]] && ((mem < PF_MIN_MEM_KB)); then
    printf 'FAIL the server has %d MB of memory, and Backbar needs at least 1 GB; choose a larger plan at the provider.\n' "$((mem / 1024))"
  fi
  if [[ "$disk" =~ ^[0-9]+$ ]]; then
    if ((disk < PF_MIN_DISK_KB)); then
      printf 'FAIL the server has %d MB of free disk, and a deploy needs at least %d MB free; choose a larger plan at the provider.\n' "$((disk / 1024))" "$((PF_MIN_DISK_KB / 1024))"
    elif ((disk < PF_WARN_DISK_KB)); then
      printf 'WARN the server has %d GB of free disk; less than %d GB may fill once the images, releases and logs arrive, so a larger plan is safer.\n' "$((disk / 1048576))" "$((PF_WARN_DISK_KB / 1000000))"
    fi
  fi
  if ((skipped)); then
    echo "WARN $skipped of the addresses in the server's apt sources or the compose files could not be read as a host name with an optional port, so the setup has not checked whether the server reaches them."
    reaches="every address that was checked"
  fi
  if ((${#down[@]})); then
    out="$(printf '%s; ' "${down[@]}")"
    printf 'FAIL the server cannot reach everything that the setup needs: %s. Check the provider'"'"'s firewall and the server'"'"'s DNS.\n' "${out%; }"
  elif [[ -n "$os" ]]; then
    echo "OK the server is $os with $((mem / 1024)) MB of memory and $((disk / 1048576)) GB free, and reaches $reaches"
  fi
}

# bootstrap_recorded / bootstrap_record -- this clone remembers (in its git
# directory) which servers it has bootstrapped, so root's key is never tried
# on one again: a bootstrapped server refuses root, and each refused sign-in
# counts towards fail2ban's ban.
_bootstrap_file() { git rev-parse --git-path backbar-provision-bootstrapped; }
bootstrap_recorded() { grep -qxF "$BOX_IP" "$(_bootstrap_file)" 2>/dev/null; }
bootstrap_record() {
  [[ "${DRY_RUN:-0}" == "1" ]] || bootstrap_recorded || printf '%s\n' "$BOX_IP" >> "$(_bootstrap_file)" 2>/dev/null || true
}

# refuse_second_bootstrap -- stage 1 comes here when the account that the plays
# connect as cannot sign in. On a server that this clone has bootstrapped, that
# account is the only way in, so the run stops.
refuse_second_bootstrap() {
  [[ "${DRY_RUN:-0}" == "1" ]] || ! bootstrap_recorded || \
    die "this clone bootstrapped $BOX_IP earlier, and root's SSH login may be closed there, but $(connect_user) cannot sign in with sudo now. $FAIL2BAN_NOTE. If the server has been reinstalled since, delete the line $BOX_IP from $(_bootstrap_file) and run the same command again."
}

# check_ssh_settings -- ssh reads every line of its settings for every host, so
# one line that it does not know ends each connection of the run, and would look
# like a refused key. An option can be known for the alias and not for the
# address, so both are asked. Nothing else can work then, so the run stops.
check_ssh_settings() {
  local h said
  for h in "$HOST_ALIAS" "$(inv_value ansible_host)"; do
    [[ -n "$h" ]] || continue
    said="$(ssh -G "$h" 2>&1 >/dev/null)" \
      || die "ssh cannot read its settings on this computer. ssh reported: $(tr '\n' ' ' <<< "$said")"
  done
}

# root_key_works -- one try at root's key, offered as the plays offer it. What
# ssh said is kept in ROOT_KEY_SAID.
ROOT_KEY_SAID=""
root_key_works() {
  ROOT_KEY_SAID="$(ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=8 \
    ${SSH_IDENTITY:+-i "$SSH_IDENTITY" -o IdentitiesOnly=yes} "root@$BOX_IP" true 2>&1 >/dev/null)"
}

# root_key_problem -- why that try failed, with ssh's own last line. Only
# "Permission denied" is the server's refusal of a key.
root_key_problem() {
  local said; said="$(grep -v '^[[:space:]]*$' <<< "$ROOT_KEY_SAID" | tail -1 | tr -d '\r')"
  [[ -z "$said" || "$said" == *. ]] || said="$said."
  if [[ "$said" == *"Permission denied"* ]]; then
    printf 'The server at %s refused the SSH sign-in as root with the key: %s' "$BOX_IP" "$said"
  else
    printf 'ssh could not connect to root@%s: %s' "$BOX_IP" "${said:-ssh gave no reason.}"
  fi
}

# pf_try_root_key -- on a real run, one try at root's key, the same try stage 1
# would make, so that stage 1 does not spend a second failed sign-in on it
# (fail2ban counts them). It is made only when the deploy login failed, the
# server has not been bootstrapped by this clone (bootstrap_recorded), the
# run was not asked for a root password, and no gate has failed yet (a run
# that is going to stop anyway tries nothing). The result is kept in
# PF_ROOT_KEY, yes or no, so a run tries at most once.
pf_try_root_key() {
  [[ "${DRY_RUN:-0}" == "1" || "${FORCE_ASK_PASS:-0}" == "1" ]] && return 0
  ((${#GATE_FAILS[@]} == 0)) || return 0
  if bootstrap_recorded; then
    info "this clone bootstrapped $BOX_IP before, so root's key is not tried; if the deploy login fails, check the key and the network, and the fail2ban note in docs/03"
    return 0
  fi
  if root_key_works; then
    PF_ROOT_KEY=yes
  else
    PF_ROOT_KEY=no
  fi
}

# --- the whole preflight ------------------------------------------------------------------------------------------------
# preflight_run -- called from provision.sh's stage 0 after the earlier gates,
# which need HOST_ALIAS, BOX_IP and SSH_TARGET. Findings go through gate_fail,
# so the run stops after stage 0 with every one of them listed.
preflight_run() {
  local t0 t1 play target=""
  t0="$(date +%s)"
  PF_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
  # The scratch folder, and the temporary folder every later step uses: when
  # TMPDIR is unusable the gate says so, and the rest of the run (a dry run
  # carries on past gates) uses a folder inside this repository's git
  # directory instead of stopping at mktemp's own message.
  if ! pf_dir_writable "${TMPDIR:-/tmp}"; then
    gate_fail "this computer cannot make a temporary folder in ${TMPDIR:-/tmp}, which tasks run on this computer need; make that folder writable by your account (or set TMPDIR to one that is)."
    TMPDIR="$(git rev-parse --git-dir 2>/dev/null || echo .)/backbar-tmp"
    if ! { mkdir -p "$TMPDIR" && chmod 700 "$TMPDIR"; }; then die "this computer has nowhere to make a temporary folder; make $TMPDIR writable."; fi
    export TMPDIR
  fi
  PF_DIR="$(umask 077 && mktemp -d)"
  PF_ORDER=() PF_PIDS=() PF_LIMITS=() PF_WAITS=() PF_STARTS=() PF_JOBS=() PF_AGAIN=()
  # Ctrl-C and a termination end the run through provision.sh's exit trap,
  # which calls preflight_cleanup.
  trap 'exit 130' INT
  trap 'exit 143' TERM
  info "preflight: checking the inventory, tools, plays, signing, GitHub, secrets and the server together"

  if deploy_reachable; then
    target="$(_target)"
    bootstrap_record
  else
    pf_try_root_key
    [[ "$PF_ROOT_KEY" == yes ]] && target="root@$BOX_IP"
  fi

  _pf_start inventory 45 "Ansible may be unable to read the inventory" pf_inventory
  _pf_start asserts 45 "Ansible may be held up in the plays' own assertions" pf_asserts
  _pf_start tools 45 "a tool may not be answering when it is asked for its version" pf_tools
  for play in scaffold/ansible/image-verify.yml scaffold/ansible/bootstrap.yml scaffold/ansible/prepare-first-run.yml scaffold/ansible/site-first-run.yml \
              scaffold/ansible/site-quick.yml ansible/backup.yml; do
    [[ -f "$play" ]] || continue
    _pf_start "syntax-$(basename "$play" .yml)" 45 "ansible-playbook may be held up in the syntax check of $play" pf_play_syntax "$play"
  done
  _pf_start local 45 "Ansible may be held up in the task that runs on this computer" pf_local
  _pf_start signing 20 "the signing key may be waiting for a touch or a passphrase" pf_signing
  _pf_start github 30 "GitHub may not be answering (gh or git push --dry-run)" pf_github
  _pf_start sops 45 "sops may be waiting for a passphrase or a hardware key" pf_sops
  _pf_start server 40 "the server may not be answering over SSH" pf_server "$target"

  _pf_wait
  _pf_collect
  preflight_cleanup
  trap - INT TERM
  t1="$(date +%s)"
  info "preflight: finished in $((t1 - t0)) seconds"
}
