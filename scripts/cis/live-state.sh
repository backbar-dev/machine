#!/usr/bin/env bash
# live-state.sh: check what is in force on a server, not just its files.
#
# Runs as root on the server. The post-provision smoke test and `make cis-scan`
# pipe it in; it changes nothing unless --pam-probe is given.
#
#   live-state.sh [--pam-probe] [--auditd-off-by-policy] [--cis-l2-audit-rules on|off]
#                 [--unverified-ok KEY,...] [--only CHECK,...]
#
#   audit     the loaded audit rules (auditctl -l) are the rules on disk,
#             compared rule by rule after normalising, and the set is locked
#             (enabled 2)
#   sysctl    every setting in /etc/sysctl.d and /etc/sysctl.conf is what the
#             running kernel holds
#   sshd      `sshd -T` shows the scaffold's SSH policy in force, both for an
#             unnamed connection and for deploy and admin, so a Match block
#             cannot relax it for them
#   pam       the auth stack has pam_faillock around pam_unix and a correct
#             password reaches pam_permit; cron ran a job in the last two
#             hours, or is running on a server that started less than two
#             hours ago, and logged no credential failure in the last day
#   apparmor  AppArmor is on and every loaded profile is in enforce mode
#   motd      /etc/motd is static and names no OS, and no PAM service or
#             update-motd script shows the dynamic, OS-naming motd
#   firewall  UFW is active with deny in, out and routed, and the loaded rules
#             accept no mDNS or UPnP multicast and none of the ICMPv6 types
#             the firewall role removes, and on a Docker host refuse
#             containers' connections to the host itself and to the cloud
#             metadata address
#
# --pam-probe also signs in as a throwaway user (created and removed here,
# with pamtester installed if missing): a correct password succeeds, enough
# wrong ones lock the account, and the correct one is then refused. It is for
# a test VM; it changes /etc/passwd, which AIDE on a server would report.
#
# Each check prints "PASS name: detail" or "FAIL name: detail". The exit
# status is 1 when any check fails.
#
# The checks fail closed: a check that cannot reach a result (a missing tool,
# a command that fails, output that cannot be parsed, a setting the kernel
# does not show) prints FAIL, never PASS.
#
# What the audit check expects follows the server's own policy, which the
# baseline-hardening role writes to /etc/vps-scaffold/host-policy.env from
# the inventory: VPS_AUDITD (on, or off for os_auditd_enabled: false) and
# VPS_CIS_L2_AUDIT_RULES (on for baseline_cis_l2_audit_rules: true, when the
# full set must be loaded and locked, enabled 2; off when the base set is
# expected and enabled 1 is right). --auditd-off-by-policy and
# --cis-l2-audit-rules override the file. Without the file and without the
# options, auditd and the full locked set are expected. --unverified-ok names
# sysctl keys the expected results mark not applicable on this architecture.
#
# LIVE_STATE_PYTHON, LIVE_STATE_AUDIT_RULES, LIVE_STATE_SYSCTL_DIRS,
# LIVE_STATE_PROC_SYS, LIVE_STATE_SSHD_DROPINS, LIVE_STATE_COMMON_AUTH,
# LIVE_STATE_UPTIME and LIVE_STATE_POLICY replace the Python interpreter,
# /etc/audit/audit.rules, the sysctl directories, /proc/sys,
# /etc/ssh/sshd_config.d, /etc/pam.d/common-auth, /proc/uptime and the host
# policy file, for scripts/cis/test_live_state.sh only.
set -uo pipefail
export LC_ALL=C
PROBE=0 AUDITD_OFF="" L2_AUDIT="" UNVERIFIED_OK="" ONLY="" POLICY_SRC="defaults (no /etc/vps-scaffold/host-policy.env)"
while (( $# )); do
  case $1 in
    --pam-probe) PROBE=1 ;;
    --auditd-off-by-policy) AUDITD_OFF=1 ;;
    --cis-l2-audit-rules) L2_AUDIT=${2:-}; shift ;;
    --unverified-ok) UNVERIFIED_OK=${2:-}; shift ;;
    --only) ONLY=${2:-}; shift ;;
    *) echo "live-state: unknown option $1" >&2; exit 2 ;;
  esac
  shift
done
POLICY=${LIVE_STATE_POLICY:-/etc/vps-scaffold/host-policy.env}
if [[ -z $AUDITD_OFF || -z $L2_AUDIT ]] && [[ -r $POLICY ]]; then
  pol_auditd=$(sed -n 's/^VPS_AUDITD=//p' "$POLICY" | tail -1)
  pol_l2=$(sed -n 's/^VPS_CIS_L2_AUDIT_RULES=//p' "$POLICY" | tail -1)
  [[ -z $AUDITD_OFF && $pol_auditd == off ]] && AUDITD_OFF=1
  [[ -z $L2_AUDIT ]] && L2_AUDIT=$pol_l2
  POLICY_SRC=$POLICY
fi
AUDITD_OFF=${AUDITD_OFF:-0}
case ${L2_AUDIT:-on} in on|off) L2_AUDIT=${L2_AUDIT:-on} ;; *) echo "live-state: --cis-l2-audit-rules takes on or off" >&2; exit 2 ;; esac
PY=${LIVE_STATE_PYTHON:-python3}
failed=0
pass() { printf 'PASS %s: %s\n' "$1" "$2"; }
fail() { printf 'FAIL %s: %s\n' "$1" "$2"; failed=1; }
want() { [[ -z $ONLY || ",$ONLY," == *",$1,"* ]]; }

# --- audit ---------------------------------------------------------------------
# The loaded rules and /etc/audit/audit.rules are compared rule by rule.
# auditctl -l prints a rule in its own form (syscalls joined by commas, -k as
# -F key=, unset as -1, -S all on path rules), so both sides are normalised
# first. A rule on disk that is not loaded, or loaded and not on disk, fails.
audit_check() {
  if ! command -v auditctl >/dev/null; then
    if [[ $AUDITD_OFF == 1 ]]; then pass audit "auditd is off by policy (os_auditd_enabled: false, from $POLICY_SRC)"
    else fail audit "auditctl is not installed, and auditd is not switched off by policy ($POLICY_SRC)"; fi
    return
  fi
  local enabled loaded cmp tmp
  enabled=$(auditctl -s 2>/dev/null | awk '$1 == "enabled" {print $2}')
  if ! loaded=$(auditctl -l 2>&1); then fail audit "auditctl -l failed: ${loaded:0:200}"; return; fi
  local rulesfile=${LIVE_STATE_AUDIT_RULES:-/etc/audit/audit.rules}
  [[ -r $rulesfile ]] || { fail audit "$rulesfile is missing or unreadable"; return; }
  tmp=$(mktemp); printf '%s\n' "$loaded" >"$tmp"
  if ! cmp=$("$PY" -I - "$tmp" "$rulesfile" 2>&1 <<'PY'
import shlex, sys
UNSET = {"unset", "-1", "4294967295"}
OPS = ("!=", ">=", "<=", "&=", "=", ">", "<", "&")

def canon(line):
    t = shlex.split(line, comments=True)
    if not t or t[0] not in ("-a", "-A", "-w"):
        return None
    if t[0] == "-w":
        perms, keys = "rwxa", []
        for i in range(2, len(t) - 1):
            if t[i] == "-p":
                perms = "".join(sorted(t[i + 1]))
            elif t[i] == "-k":
                keys.append(t[i + 1])
        return ("watch", t[1].rstrip("/") or "/", perms, tuple(sorted(keys)))
    calls, fields, comps, keys = set(), [], [], []
    for i in range(2, len(t) - 1, 2):
        opt, val = t[i], t[i + 1]
        if opt == "-S":
            calls.update(c for c in val.split(",") if c and c != "all")
        elif opt == "-k":
            keys.append(val)
        elif opt == "-C":
            for op in ("!=", "="):
                if op in val:
                    a, b = val.split(op, 1)
                    val = op.join(sorted((a, b)))
                    break
            comps.append(val)
        elif opt == "-F":
            if val.startswith("key="):
                keys.append(val[4:])
                continue
            for op in OPS:
                if op in val:
                    name, value = val.split(op, 1)
                    fields.append((name, op, "unset" if value in UNSET else value))
                    break
            else:
                raise ValueError(f"cannot read -F {val!r}")
    return ("rule", ",".join(sorted(t[1].split(","))), tuple(sorted(calls)),
            tuple(sorted(fields)), tuple(sorted(comps)), tuple(sorted(keys)))

def rules(path):
    out = {}
    for line in open(path, errors="replace"):
        c = canon(line.strip())
        if c:
            out[c] = line.strip()
    return out

loaded, disk = rules(sys.argv[1]), rules(sys.argv[2])
if not disk:
    sys.exit("no rules in /etc/audit/audit.rules")
missing = [disk[c] for c in disk if c not in loaded]
extra = [loaded[c] for c in loaded if c not in disk]
print(len(loaded), len(disk))
for r in missing[:3]:
    print("not loaded: " + r)
for r in extra[:3]:
    print("loaded, not on disk: " + r)
PY
  ); then
    rm -f "$tmp"; fail audit "could not compare the rules: ${cmp:0:200}"; return
  fi
  rm -f "$tmp"
  local counts diffs
  counts=$(head -1 <<<"$cmp"); diffs=$(tail -n +2 <<<"$cmp")
  if [[ ! $counts =~ ^[0-9]+\ [0-9]+$ ]]; then fail audit "could not compare the rules: ${cmp:0:200}"
  elif [[ -n $diffs ]]; then
    fail audit "enabled=${enabled:-?}; ${counts% *} loaded, ${counts#* } on disk; $(paste -sd';' - <<<"$diffs")"
  elif [[ $L2_AUDIT == on && $enabled == 2 ]]; then
    pass audit "the ${counts% *} loaded rules are the ${counts#* } in $rulesfile, rule by rule, locked (enabled 2): the full CIS L2 set"
  elif [[ $L2_AUDIT == on ]]; then
    fail audit "the CIS L2 audit rules are on ($POLICY_SRC), but the set is not locked (enabled=${enabled:-?}); reboot to load it"
  elif [[ $enabled == 1 || $enabled == 2 ]]; then
    pass audit "the base set (the CIS L2 audit rules are off, $POLICY_SRC): the ${counts% *} loaded rules are the ${counts#* } on disk, enabled $enabled"
  else
    fail audit "auditing is not enabled (enabled=${enabled:-?})"
  fi
  if augenrules --check 2>&1 | grep -q 'No change'; then
    pass audit-merge "/etc/audit/audit.rules matches rules.d"
  else
    fail audit-merge "/etc/audit/audit.rules differs from rules.d (augenrules --check)"
  fi
}
want audit && audit_check

# --- sysctl --------------------------------------------------------------------
# systemd-sysctl's order: files by name across the directories, the first
# directory winning a name clash; within that order, the last setting wins.
# A key the kernel does not show, or that cannot be read, is unverified, and
# an unverified key fails the check unless the caller names it in
# --unverified-ok (a key the expected results mark not applicable here).
sysctl_check() {
  local out rc=0 n bad
  out=$(LIVE_STATE_UNVERIFIED_OK=$UNVERIFIED_OK "$PY" -I - 2>&1 <<'PY'
import glob, os
dirs = os.environ.get("LIVE_STATE_SYSCTL_DIRS",
                      "/etc/sysctl.d:/run/sysctl.d:/usr/local/lib/sysctl.d:/usr/lib/sysctl.d:/lib/sysctl.d").split(":")
proc = os.environ.get("LIVE_STATE_PROC_SYS", "/proc/sys")
ok_unverified = {k for k in os.environ.get("LIVE_STATE_UNVERIFIED_OK", "").split(",") if k}
files = {}
for d in dirs:
    for f in glob.glob(d + "/*.conf"):
        files.setdefault(os.path.basename(f), f)
want = {}
for name in sorted(files):
    for line in open(files[name], errors="replace"):
        line = line.strip()
        if not line or line[0] in "#;" or "=" not in line:
            continue
        k, v = (x.strip() for x in line.split("=", 1))
        k = k.lstrip("-").replace("/", ".")
        if "*" in k or "?" in k:
            continue
        want[k] = " ".join(v.split())
if not want:
    raise SystemExit("no sysctl settings found in " + ", ".join(dirs))
bad, unverified, n = [], [], 0
for k, v in sorted(want.items()):
    path = os.path.join(proc, k.replace(".", "/"))
    try:
        got = " ".join(open(path).read().split())
    except OSError as e:
        if k not in ok_unverified:
            unverified.append(f"{k} ({e.strerror or e})")
        continue
    n += 1
    if got != v:
        bad.append(f"{k}={got} (want {v})")
print(f"{n} {len(want)}")
for b in bad:
    print("differs: " + b)
for u in unverified:
    print("unverified: " + u)
PY
  ) || rc=$?
  n=$(head -1 <<<"$out")
  if [[ $rc != 0 || ! $n =~ ^[0-9]+\ [0-9]+$ ]]; then
    fail sysctl "could not evaluate the sysctl settings (exit $rc): ${out:0:200}"; return
  fi
  bad=$(tail -n +2 <<<"$out")
  if [[ -z $bad ]]; then pass sysctl "${n% *} settings match the running kernel"
  else fail sysctl "$(head -c 600 <<<"$bad" | paste -sd';' -)"; fi
}
want sysctl && sysctl_check

# --- sshd ----------------------------------------------------------------------
# The policy is checked for a connection with no Match context and again for
# deploy and admin from a public address, so that a Match block in the
# configuration cannot relax it for the accounts that can sign in.
sshd_policy() {
  local T=$1 probs=() kv v
  get() { awk -v k="$1" '$1 == k { $1 = ""; sub(/^ /, ""); print; exit }' <<<"$T"; }
  num() { local x; x=$(get "$1"); [[ $x =~ ^[0-9]+$ ]] && printf '%s' "$x"; }
  for kv in permitrootlogin=no passwordauthentication=no permitemptypasswords=no \
            kbdinteractiveauthentication=no hostbasedauthentication=no ignorerhosts=yes \
            x11forwarding=no disableforwarding=yes gssapiauthentication=no \
            kerberosauthentication=no usepam=yes pubkeyauthentication=yes; do
    v=$(get "${kv%%=*}"); [[ $v == "${kv#*=}" ]] || probs+=("${kv%%=*}=${v:-unset}")
  done
  v=$(num maxauthtries); [[ -n $v ]] && (( v <= 4 )) || probs+=("maxauthtries=$(get maxauthtries)")
  v=$(num maxsessions); [[ -n $v ]] && (( v <= 10 )) || probs+=("maxsessions=$(get maxsessions)")
  v=$(num logingracetime); [[ -n $v ]] && (( v <= 60 )) || probs+=("logingracetime=$(get logingracetime)")
  [[ -n $(num clientaliveinterval) && -n $(num clientalivecountmax) ]] \
    && (( $(num clientaliveinterval) > 0 && $(num clientalivecountmax) > 0 )) \
    || probs+=("clientalive=$(get clientaliveinterval)/$(get clientalivecountmax)")
  [[ $(get loglevel) =~ ^(INFO|VERBOSE)$ ]] || probs+=("loglevel=$(get loglevel)")
  [[ -n $(get allowusers) || -n $(get allowgroups) ]] || probs+=("no allowusers or allowgroups")
  [[ -n $(get banner) && $(get banner) != none ]] || probs+=("banner=none")
  [[ -n $(get ciphers) ]] || probs+=("no ciphers listed")
  get ciphers | grep -qE 'cbc|3des|arcfour|rc4' && probs+=("ciphers include a weak one: $(get ciphers)")
  get macs | grep -qE 'md5|(^|,)hmac-sha1|umac-64[^-]|-96' && probs+=("macs include a weak one: $(get macs)")
  get kexalgorithms | grep -qE 'group1-|group14-sha1|group-exchange-sha1' && probs+=("kex includes a weak one")
  # A post-quantum hybrid must come first, so that every client that has one
  # uses it (docs/23; ssh_kex in ansible/group_vars/all.yml).
  v=$(get kexalgorithms); v=${v%%,*}
  case $v in
    mlkem768x25519-sha256|sntrup761x25519-sha512@openssh.com|sntrup761x25519-sha512) ;;
    *) probs+=("kexalgorithms does not start with a post-quantum hybrid (first: ${v:-none}); re-apply ssh_kex from group_vars/all.yml") ;;
  esac
  (IFS=';'; echo "${probs[*]}")
}
sshd_check() {
  local T out ctx all=()
  if ! T=$(sshd -T 2>&1); then fail sshd "sshd -T failed: ${T:0:200}"; return; fi
  out=$(sshd_policy "$T"); [[ -n $out ]] && all+=("no Match context: $out")
  # A drop-in that would open root or password logins is reported even though
  # sshd_config has no Include today: it would take effect the moment one
  # returned (the provider's installer and cloud-init both write one).
  local dropins=${LIVE_STATE_SSHD_DROPINS:-/etc/ssh/sshd_config.d} weak
  weak=$(grep -lisE '^[[:space:]]*(PermitRootLogin[[:space:]]+(yes|without-password|prohibit-password|forced-commands-only)|PasswordAuthentication[[:space:]]+yes|KbdInteractiveAuthentication[[:space:]]+yes|ChallengeResponseAuthentication[[:space:]]+yes|PermitEmptyPasswords[[:space:]]+yes)' \
    "$dropins"/*.conf 2>/dev/null | paste -sd, -)
  [[ -n $weak ]] && all+=("drop-ins that would allow root or password logins: $weak")
  for ctx in deploy admin; do
    if ! T=$(sshd -T -C "user=$ctx,host=client.example,addr=192.0.2.10" 2>&1); then
      all+=("sshd -T -C user=$ctx failed: ${T:0:120}"); continue
    fi
    out=$(sshd_policy "$T"); [[ -n $out ]] && all+=("as $ctx: $out")
  done
  if (( ${#all[@]} == 0 )); then pass sshd "the running configuration has the scaffold's policy, also for deploy and admin"
  else fail sshd "$(printf '%s | ' "${all[@]}" | sed 's/ | $//')"; fi
}
want sshd && sshd_check

# --- pam -----------------------------------------------------------------------
pam_check() {
  local shape pam=${LIVE_STATE_COMMON_AUTH:-/etc/pam.d/common-auth}
  [[ -r $pam ]] || { fail pam-stack "$pam is missing or unreadable"; return; }
  shape=$(awk '
    $1 == "auth" { n++; if ($0 ~ /pam_unix\.so/) { u++; unix = n }
                   if (NF == 4 && $2 == "requisite" && $3 == "pam_faillock.so" && $4 == "preauth") pre = n
                   if (NF == 4 && $2 == "[default=die]" && $3 == "pam_faillock.so" && $4 == "authfail") fail = n
                   line[n] = $0 }
    END { jump = 0; if (match(line[unix], /success=[0-9]+/)) jump = substr(line[unix], RSTART + 8, RLENGTH - 8) + 0
          ok = u == 1 && pre && fail && pre < unix && unix < fail && line[unix + jump + 1] ~ /pam_permit\.so/
          print ok ? "ok" : "bad" }' "$pam")
  if [[ $shape == ok ]]; then pass pam-stack "pam_faillock sits around pam_unix and a correct password reaches pam_permit"
  else fail pam-stack "common-auth: $(grep -E '^auth' "$pam" | awk '{print $2, $3, $4}' | paste -sd'|' -)"; fi
  local setcred ran up
  if ! command -v journalctl >/dev/null; then fail pam-cron "journalctl is not available, so cron's runs cannot be read"
  else
  setcred=$(journalctl --since -24h -q --no-pager -g 'Failure setting user credentials' 2>/dev/null | grep -c '')
  # By the program's name: a job can end before journald has read which unit it
  # belongs to, and -u cron then leaves it out.
  ran=$(journalctl --since -2h -q --no-pager -t CRON -g ' CMD ' 2>/dev/null | grep -c '')
  up=$(cut -d. -f1 "${LIVE_STATE_UPTIME:-/proc/uptime}" 2>/dev/null)
  if [[ $setcred == 0 && $ran == 0 && $up =~ ^[0-9]+$ && $up -lt 7200 ]] && systemctl is-active --quiet cron 2>/dev/null; then
    pass pam-cron "cron is running and has started no job yet: the server started $(( up / 60 )) minute(s) ago, and there was no credential failure in a day"
  elif [[ $setcred == 0 && $ran -gt 0 ]]; then pass pam-cron "cron started $ran job(s) in the last two hours, with no credential failure in a day"
  else fail pam-cron "cron started $ran job(s) in the last two hours, with $setcred credential failure(s) in a day"; fi
  fi

  if [[ $PROBE == 1 ]]; then
    command -v pamtester >/dev/null || DEBIAN_FRONTEND=noninteractive apt-get install -y -qq pamtester >/dev/null 2>&1
    u=cisprobe pw='Probe-horse-9-staple'
    deny=$(awk -F' *= *' '$1 == "deny" {print $2}' /etc/security/faillock.conf)
    userdel -r "$u" >/dev/null 2>&1
    useradd -m -s /usr/sbin/nologin "$u" && usermod -p "$(openssl passwd -6 "$pw")" "$u"
    try() { echo "$1" | pamtester login "$u" authenticate >/dev/null 2>&1; }
    r1=no r2=no r3=no
    try "$pw" && r1=yes
    for _ in $(seq 1 "${deny:-4}"); do try wrong-password; done
    try "$pw" || r2=yes
    faillock --user "$u" --reset; try "$pw" && r3=yes
    # A console login session opens and closes (pam_motd and the rest of the
    # session stack), and su asks for and accepts the user's password.
    r4=no r5=no
    echo "$pw" | pamtester login "$u" authenticate open_session close_session >/dev/null 2>&1 && r4=yes
    echo "$pw" | pamtester su "$u" authenticate acct_mgmt >/dev/null 2>&1 && r5=yes
    userdel -r "$u" >/dev/null 2>&1; rm -f "/run/faillock/$u"
    if [[ $r1/$r2/$r3 == yes/yes/yes ]]; then pass pam-probe "a correct password succeeds, $deny wrong ones lock the account, a reset unlocks it"
    else fail pam-probe "correct=$r1 locked-after-$deny=$r2 after-reset=$r3"; fi
    if [[ $r4/$r5 == yes/yes ]]; then pass pam-session "a console login session opens and closes, and su accepts the password"
    else fail pam-session "login-session=$r4 su=$r5"; fi
  fi
}
want pam && pam_check

# --- motd ----------------------------------------------------------------------
motd_check() {
  local os_id probs=()
  # CIS v2.0.0 1.6.1, 1.6.4, 1.6.9: the motd names no OS, pam_motd shows only a
  # static file, and no update-motd script names the OS.
  # shellcheck disable=SC1091  # the host's own file
  os_id=$(. /etc/os-release && printf '%s' "$ID")
  [[ -n $os_id ]] || { fail motd "/etc/os-release names no ID, so the OS name cannot be checked"; return; }
  [[ $(stat -c '%U:%G %a' /etc/motd 2>/dev/null) == "root:root 644" ]] || probs+=("/etc/motd is missing or not root 0644")
  grep -qiP "(\\\\v|\\\\r|\\\\m|\\\\s|\\b${os_id}\\b)" /etc/motd 2>/dev/null && probs+=("/etc/motd names the OS")
  grep -lsP '^\s*session\s+\S+\s+pam_motd\.so\b.*(motd=/run/motd\.dynamic|pam_motd\.so\s+noupdate)' \
    /etc/pam.d/sshd /etc/pam.d/login /etc/pam.d/su >/dev/null && probs+=("a PAM service still shows the dynamic motd")
  grep -lsiP "(\\\\v|\\\\r|\\\\m|\\\\s|\\b${os_id}\\b)" /etc/update-motd.d/* >/dev/null && probs+=("an update-motd script names the OS")
  if (( ${#probs[@]} == 0 )); then pass motd "a static /etc/motd that names no OS, and pam_motd shows only that"
  else fail motd "$(IFS=';'; echo "${probs[*]}")"; fi
}
want motd && motd_check

# --- firewall ------------------------------------------------------------------
firewall_check() {
  local st rules probs=()
  if ! command -v ufw >/dev/null; then
    fail firewall "ufw is not installed"
  else
    st=$(ufw status verbose 2>&1) || { fail firewall "ufw status failed: ${st:0:200}"; return; }
    rules=$( { iptables -S 2>/dev/null; ip6tables -S 2>/dev/null; } | grep -E '^-A ufw6?-before-(input|output) ')
    grep -q '^Status: active' <<<"$st" || probs+=("ufw is not active")
    grep -q '^Default: deny (incoming), deny (outgoing), deny (routed)' <<<"$st" \
      || probs+=("defaults: $(grep '^Default:' <<<"$st")")
    grep -qE -- '--dport (5353|1900) ' <<<"$rules" && probs+=("mDNS or UPnP multicast is accepted")
    # Containers may not open connections to the host (docs/08, "Host
    # firewall"): a REJECT for TCP from each Docker bridge, ahead of the user
    # rules. Checked only where Docker runs.
    if command -v docker >/dev/null && ip link show docker0 >/dev/null 2>&1; then
      for chain in "iptables -S ufw-before-input" "ip6tables -S ufw6-before-input"; do
        $chain 2>/dev/null | grep -qE -- '^-A ufw6?-before-input -i docker0 -p tcp .*-j REJECT' \
          || probs+=("${chain%% *}: containers can open connections to the host (no REJECT from docker0)")
        $chain 2>/dev/null | grep -qE -- '^-A ufw6?-before-input -i br\+ -p tcp .*-j REJECT' \
          || probs+=("${chain%% *}: containers on compose networks can open connections to the host (no REJECT from br+)")
      done
      # And none may reach the cloud metadata address (docs/08, "Host
      # firewall"), ahead of the outbound port allowlist.
      # iptables -S prints the destination before the interface
      # ("-d 169.254.0.0/16 -i br+"); either order is accepted.
      iptables -S VPS-SCAFFOLD-DOCKER-USER 2>/dev/null \
        | grep -qE -- '^-A VPS-SCAFFOLD-DOCKER-USER (-i br\+ -d 169\.254\.0\.0/16|-d 169\.254\.0\.0/16 -i br\+) -j DROP' \
        || probs+=("containers can reach the cloud metadata address (no DROP for 169.254.0.0/16 from br+)")
    fi
    grep -qE -- '-A ufw6-before-input .*--icmpv6-type (133|router-solicitation|131|132|141|142|143|144|145|146|147|148|149|151|152|153) ' \
      <<<"$rules" && probs+=("an ICMPv6 type the firewall role removes is accepted inbound")
    if (( ${#probs[@]} == 0 )); then pass firewall "ufw active, deny in/out/routed, no multicast discovery or surplus ICMPv6 accepted"
    else fail firewall "$(IFS=';'; echo "${probs[*]}")"; fi
  fi
}
want firewall && firewall_check

# --- apparmor ------------------------------------------------------------------
apparmor_check() {
  local aa counts
  if ! aa=$(aa-status --json 2>/dev/null); then fail apparmor "aa-status failed (AppArmor off?)"; return; fi
  counts=$("$PY" -I -c 'import json, sys
m = {}
for v in json.load(sys.stdin).get("profiles", {}).values():
    m[v] = m.get(v, 0) + 1
print(" ".join(f"{k}={v}" for k, v in sorted(m.items())))' <<<"$aa" 2>&1)
  if [[ $counts =~ ^enforce=[0-9]+$ ]]; then pass apparmor "every loaded profile is in enforce mode ($counts)"
  else fail apparmor "profile modes: ${counts:-none loaded}"; fi
}
want apparmor && apparmor_check

exit "$failed"
