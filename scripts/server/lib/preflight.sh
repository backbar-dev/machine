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
# A check reads and never changes the server or the repository. It prints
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
#   plays        ansible-playbook --syntax-check on every play the run uses
#   local play   a one-task play delegated to this laptop with the run's
#                configuration, and a temporary folder that can be written
#   signing      the commit-signing key can sign without a prompt
#   github       gh's scopes, and git push --dry-run origin HEAD:main
#   secrets      sops decrypts every file under secrets/ with this laptop's key
#   server       the server's SSH port answers; when a login exists, its
#                system, memory, disk and its route to the Ubuntu archive,
#                GitHub and the image registries (a read-only look)
#
# keep_awake stops a sleeping laptop from ending the run (macOS: caffeinate).

PF_DIR="" PF_ORDER=() PF_PIDS=()
# Set by pf_try_root_key, read by stage 1 so a refused root key is tried once.
PF_ROOT_KEY=""

# The least a server needs. The scaffold supports 1 GB of memory, which a
# provider's kernel reports as about 950 MB, so the floor sits below that.
PF_MIN_MEM_KB=${PF_MIN_MEM_KB:-800000}
PF_MIN_DISK_KB=${PF_MIN_DISK_KB:-8000000}
PF_MIN_SOPS=3.12 PF_MIN_AGE=1.3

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
        ok "this Mac stays awake until the run ends (caffeinate -dimsw $$)"
      else
        warn "caffeinate was not found, so this Mac may sleep during the run and end it; keep the lid open and the power on, or turn off sleep in System Settings."
      fi ;;
    Linux)
      warn "Linux: provision cannot keep this machine awake by itself. A machine that suspends ends the run, so turn off suspend, or run the same command under: systemd-inhibit --what=sleep:idle --why='backbar provision' <the command>" ;;
    *)
      warn "provision cannot keep this machine awake by itself. A machine that sleeps ends the run, so turn off sleep before you start." ;;
  esac
}

# --- the jobs -------------------------------------------------------------------
_pf_start() {  # _pf_start <name> <function> [args...]
  local name="$1"; shift
  PF_ORDER+=("$name")
  ( "$@" > "$PF_DIR/$name" 2>&1 || true ) &
  PF_PIDS+=("$!")
}

_pf_collect() {
  local name line
  for name in "${PF_ORDER[@]}"; do
    [[ -f "$PF_DIR/$name" ]] || continue
    while IFS= read -r line; do
      case "$line" in
        "FAIL "*) gate_fail "${line#FAIL }" ;;
        "WARN "*) warn "${line#WARN }" ;;
        "OK "*) ok "${line#OK }" ;;
      esac
    done < "$PF_DIR/$name"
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

bad = []
for k in ("deploy_allowed_signers", "deploy_access_exceptions"):
    if k in v and not isinstance(v[k], list):
        kind = "a string" if isinstance(v[k], str) else "not a list"
        bad.append("%s is %s in %s, and Ansible needs a list; write it as %s=[\"...\"] with no quotes around the brackets, or as a YAML list." % (k, kind, ini, k))
signed = on(v.get("deploy_verify_signature"), True)
tree = on(v.get("deploy_release_tree"), True)
if signed and tree and not bad:
    s = v.get("deploy_allowed_signers")
    if s is None or s == []:
        bad.append("deploy_allowed_signers is not set in %s, and the server deploys only commits signed by a key in it; set it to the allowed-signers lines of your signing key." % ini)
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
for b in bad:
    print("FAIL " + b)
if not bad:
    print("OK the inventory %s has its variables as the plays need them (lists are lists)" % ini)
' "$ini"
}

# --- tools and collections ---------------------------------------------------------------
pf_tools() {
  local c missing=() v
  for c in ansible-playbook ansible-inventory ansible-galaxy sops age-keygen ssh ssh-keygen git python3 openssl; do
    command -v "$c" >/dev/null 2>&1 || missing+=("$c")
  done
  if ((${#missing[@]})); then
    echo "FAIL these tools are not installed on this laptop: ${missing[*]}; install them (docs/01-prerequisites.md) and run the same command again."
    return 0
  fi
  python3 -I -c 'import yaml' 2>/dev/null || echo "FAIL python3 cannot import yaml, which the inventory checks need; install PyYAML (pip3 install --user pyyaml)."
  v="$(sops --version --disable-version-check 2>/dev/null | sed -n 's/^sops \([0-9][0-9.]*\).*/\1/p' | head -1)"
  if [[ -z "$v" ]]; then v="$(sops --version 2>/dev/null | sed -n 's/^sops \([0-9][0-9.]*\).*/\1/p' | head -1)"; fi
  if [[ -n "$v" ]] && ! version_ge "$v" "$PF_MIN_SOPS"; then
    echo "FAIL sops $v is older than $PF_MIN_SOPS, which the hybrid post-quantum age keys need; upgrade it (macOS: brew upgrade sops)."
  fi
  v="$(age-keygen --version 2>/dev/null | sed -n 's/^v\{0,1\}\([0-9][0-9.]*\).*/\1/p' | head -1)"
  if [[ -n "$v" ]] && ! version_ge "$v" "$PF_MIN_AGE"; then
    echo "FAIL age-keygen $v is older than $PF_MIN_AGE, which the hybrid post-quantum age keys need; upgrade it (macOS: brew upgrade age)."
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
        bad.append("the Ansible collection %s is at %s, and requirements.yml pins %s; run: ansible-galaxy collection install --force -r %s" % (name, got, want, req))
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
  ((rc == 0)) || printf 'FAIL %s does not pass ansible-playbook --syntax-check, which usually means a collection is missing; run: ansible-galaxy collection install -r scaffold/ansible/requirements.yml\n' "$play"
}

# --- a task delegated to this laptop -----------------------------------------------------------
# The 14 December trial lost 43 minutes to a task delegated to the laptop that
# could not make its temporary folder. First the folders themselves, then one
# real delegated task with the run's configuration and inventory.
pf_local() {
  local d t rc=0 play="scaffold/ansible/preflight-local.yml"
  for d in "${TMPDIR:-/tmp}" "${HOME:-/nonexistent}/.ansible/tmp"; do
    mkdir -p "$d" 2>/dev/null || true
    if ! t="$(mktemp -d "$d/pf.XXXXXX" 2>/dev/null)"; then
      printf 'FAIL this laptop cannot make a temporary folder in %s, which tasks run on the laptop need; make that folder writable by your account (or set TMPDIR to one that is).\n' "$d"
      continue
    fi
    rmdir "$t" 2>/dev/null || true
  done
  [[ -f "$play" ]] || return 0
  ANSIBLE_CONFIG=scaffold/ansible/ansible.cfg ansible-playbook -i "${INVENTORY_FILE:-ansible/hosts}" -l "$HOST_ALIAS" "$play" >/dev/null 2>&1 || rc=$?
  if ((rc != 0)); then
    echo "FAIL a task delegated to this laptop could not run (Ansible could not make its temporary folder, or the inventory does not resolve); run: ANSIBLE_CONFIG=scaffold/ansible/ansible.cfg ansible-playbook -i ${INVENTORY_FILE:-ansible/hosts} -l $HOST_ALIAS $play"
  else
    echo "OK a task delegated to this laptop runs, so the backup role's local tasks can make their temporary folder"
  fi
}

# --- signing ------------------------------------------------------------------------------------------
# The re-key commit and the deploy commits are signed, and a signing key that
# needs a passphrase would stop the run at a prompt. The check signs a scratch
# file and may not ask: with a passphrase on the key, the key has to be in
# ssh-agent already (-U makes ssh-keygen use the agent alone).
pf_signing() {
  local key pub d out rc=0
  [[ "$(git config --get commit.gpgsign || true)" == true && "$(git config --get gpg.format || true)" == ssh ]] || return 0
  key="$(git config --get user.signingkey || true)"
  [[ -n "$key" ]] || return 0
  key="${key/#\~/$HOME}"
  d="$(umask 077; mktemp -d 2>/dev/null)" || { echo "FAIL this laptop cannot make a temporary folder to test the signing key in; make ${TMPDIR:-/tmp} writable."; return 0; }
  printf 'backbar preflight\n' > "$d/scratch"
  case "$key" in
    key::*) printf '%s\n' "${key#key::}" > "$d/key.pub"; pub="$d/key.pub" ;;
    *) pub="${key%.pub}.pub"; [[ -f "$pub" ]] || pub="$key" ;;
  esac
  if [[ ! -f "$pub" ]]; then
    printf 'FAIL the signing key %s is not on this laptop; run: bash scripts/setup.sh signing\n' "$key"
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
  local scopes slug
  if gh_works; then
    scopes="$(gh api -i user 2>/dev/null | sed -n 's/^[Xx]-[Oo][Aa]uth-[Ss]copes: *//p' | tr -d '\r' | head -1 || true)"
    if [[ -n "$scopes" && ",$scopes," != *"repo"* ]]; then
      echo "WARN gh is signed in without the repo scope (it has: ${scopes:-none}), so it cannot register the deploy key or open a pull request; run: gh auth refresh -s repo"
    fi
  fi
  git remote get-url origin >/dev/null 2>&1 || return 0
  slug="$(git remote get-url origin 2>/dev/null || true)"
  if GIT_TERMINAL_PROMPT=0 GIT_SSH_COMMAND="${GIT_SSH_COMMAND:-ssh} -o BatchMode=yes -o ConnectTimeout=10" \
      timeout_run 20 git push --dry-run origin HEAD:main >/dev/null 2>&1; then
    echo "OK git can push to origin main from here (a dry run, nothing sent)"
  else
    printf 'FAIL git push --dry-run origin HEAD:main failed for %s, so the run could not push the re-key commit; check the remote, your GitHub access, and that this branch is not behind origin/main (git pull --ff-only).\n' "$slug"
  fi
}

# timeout_run <seconds> <cmd...> -- macOS has no timeout(1).
timeout_run() {
  local secs="$1" pid rc=0 i; shift
  "$@" & pid=$!
  for ((i = 0; i < secs * 5; i++)); do
    kill -0 "$pid" 2>/dev/null || { wait "$pid" || rc=$?; return "$rc"; }
    sleep 0.2
  done
  kill "$pid" 2>/dev/null || true
  wait "$pid" 2>/dev/null || true
  return 124
}

# --- SOPS ----------------------------------------------------------------------------------------------------
# Decrypt every file under secrets/ to nowhere: output goes to /dev/null, so
# no value is shown, and stderr is dropped because sops may quote a path.
pf_sops() {
  local f kf bad=() n=0 t
  [[ -d secrets ]] || return 0
  if [[ -z "${SOPS_AGE_KEY_FILE:-}" ]] && kf="$(owner_age_key_file)"; then export SOPS_AGE_KEY_FILE="$kf"; fi
  while IFS= read -r f; do
    t="$(sops_file_type "$f")"
    n=$((n + 1))
    sops --decrypt --input-type "$t" --output-type "$t" "$f" >/dev/null 2>&1 || bad+=("$f")
  done < <(find secrets -type f -name '*.sops' | sort)
  if ((${#bad[@]})); then
    printf 'FAIL sops cannot decrypt %d file(s) under secrets/ with this laptop'"'"'s age key (first: %s); check SOPS_AGE_KEY_FILE names the owner key that .sops.yaml lists.\n' "${#bad[@]}" "${bad[0]}"
  elif ((n > 0)); then
    printf 'OK sops decrypts all %d files under secrets/ with this laptop'"'"'s key\n' "$n"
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

# tcp_open <host> <port> -- an open TCP connection from this laptop, in 6 s.
# (nc's -w is not a connect timeout on macOS, so Python makes the connection.)
# PF_TCP_OPEN names a replacement command, which the tests use.
tcp_open() {
  if [[ -n "${PF_TCP_OPEN:-}" ]]; then "$PF_TCP_OPEN" "$1" "$2"; return; fi
  python3 -I -c 'import socket, sys; socket.create_connection((sys.argv[1], int(sys.argv[2])), 6).close()' "$1" "$2" >/dev/null 2>&1
}

# The read-only look at the server, as one command. It runs as whichever
# account the run can sign in with, and needs no sudo.
_pf_probe_cmd() {
  local hosts="" h
  for h in archive.ubuntu.com:80 github.com:443 $(registry_hosts | sed 's/$/:443/'); do hosts+=" $h"; done
  printf '%s' ". /etc/os-release 2>/dev/null; printf 'os=%%s %%s\n' \"\${ID:-unknown}\" \"\${VERSION_ID:-unknown}\"; awk '/^MemTotal:/ { print \"mem_kb=\" \$2 }' /proc/meminfo; df -Pk / | awk 'NR == 2 { print \"disk_kb=\" \$4 }'; for hp in$hosts; do ( if timeout 6 bash -c \"exec 3<>/dev/tcp/\${hp%:*}/\${hp#*:}\" 2>/dev/null; then echo \"net=ok \${hp%:*}\"; else echo \"net=no \${hp%:*}\"; fi ) & done; wait"
}

# pf_server <ssh target or ''> -- the port, then the facts.
pf_server() {
  local target="$1" out line os="" mem="" disk="" down=() port
  port="$(inv_value ansible_port)"; port="${port:-22}"
  if ! tcp_open "$BOX_IP" "$port"; then
    printf 'FAIL this laptop cannot reach %s on SSH port %s within 6 seconds; check the address in ansible/hosts, that the server is running, and the provider'"'"'s firewall.\n' "$BOX_IP" "$port"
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
    printf 'FAIL this laptop could not run the read-only server check over SSH as %s; run: ssh %s true\n' "$target" "$target"
    return 0
  fi
  while IFS= read -r line; do
    case "$line" in
      os=*) os="${line#os=}" ;;
      mem_kb=*) mem="${line#mem_kb=}" ;;
      disk_kb=*) disk="${line#disk_kb=}" ;;
      net=no\ *) down+=("${line#net=no }") ;;
    esac
  done <<< "$out"
  [[ "$os" == "ubuntu 24.04" ]] || printf 'FAIL the server runs %s, and Backbar needs Ubuntu 24.04; rebuild it from the provider'"'"'s Ubuntu 24.04 LTS image.\n' "${os:-an unknown system}"
  if [[ "$mem" =~ ^[0-9]+$ ]] && ((mem < PF_MIN_MEM_KB)); then
    printf 'FAIL the server has %d MB of memory, and Backbar needs at least 1 GB; choose a larger plan at the provider.\n' "$((mem / 1024))"
  fi
  if [[ "$disk" =~ ^[0-9]+$ ]] && ((disk < PF_MIN_DISK_KB)); then
    printf 'FAIL the server has %d GB of free disk, and Backbar needs at least %d GB; choose a larger plan at the provider.\n' "$((disk / 1048576))" "$((PF_MIN_DISK_KB / 1000000))"
  fi
  if ((${#down[@]})); then
    printf 'FAIL the server cannot reach %s, which the install needs; check the provider'"'"'s firewall and the server'"'"'s DNS.\n' "${down[*]}"
  elif [[ -n "$os" ]]; then
    echo "OK the server is $os with $((mem / 1024)) MB of memory and $((disk / 1048576)) GB free, and reaches the Ubuntu archive, GitHub and the image registries"
  fi
}

# pf_try_root_key -- on a real run, before the server is bootstrapped, one try
# at root's key, the same try stage 1 would make. The result is kept in
# PF_ROOT_KEY so stage 1 does not spend a second failed sign-in on it
# (fail2ban counts them). Sets PF_ROOT_KEY to yes or no, or leaves it empty.
pf_try_root_key() {
  [[ "${DRY_RUN:-0}" == "1" || "${FORCE_ASK_PASS:-0}" == "1" ]] && return 0
  if ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=8 "root@$BOX_IP" true 2>/dev/null; then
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
  local t0 t1 play pid target=""
  t0="$(date +%s)"
  PF_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
  PF_DIR="$(umask 077 && mktemp -d)"
  PF_ORDER=() PF_PIDS=()
  info "preflight: checking the inventory, tools, plays, signing, GitHub, secrets and the server together"

  if deploy_reachable; then
    target="$(_target)"
  else
    pf_try_root_key
    [[ "$PF_ROOT_KEY" == yes ]] && target="root@$BOX_IP"
  fi

  _pf_start inventory pf_inventory
  _pf_start tools pf_tools
  for play in scaffold/ansible/image-verify.yml scaffold/ansible/bootstrap.yml scaffold/ansible/site-first-run.yml \
              scaffold/ansible/site-quick.yml ansible/backup.yml; do
    [[ -f "$play" ]] || continue
    _pf_start "syntax-$(basename "$play" .yml)" pf_play_syntax "$play"
  done
  _pf_start local pf_local
  _pf_start signing pf_signing
  _pf_start github pf_github
  _pf_start sops pf_sops
  _pf_start server pf_server "$target"

  for pid in "${PF_PIDS[@]}"; do wait "$pid" 2>/dev/null || true; done
  _pf_collect
  rm -rf "$PF_DIR"
  t1="$(date +%s)"
  info "preflight: finished in $((t1 - t0)) seconds"
}
