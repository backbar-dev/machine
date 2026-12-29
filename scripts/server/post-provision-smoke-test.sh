#!/usr/bin/env bash
# shellcheck disable=SC2016,SC2029,SC2015  # commands are built here and run on the box over ssh on purpose; the A && B || C lines are deliberate fallbacks
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: bash scripts/post-provision-smoke-test.sh [HOST_ALIAS] [OPTIONS]

Checks a real provisioned VPS over SSH.

Arguments:
  HOST_ALIAS         SSH host alias from ~/.ssh/config (default: myserver)

Options:
  --require-backup   Fail unless every backup service has a recent backup in
                     storage; when one has none, a backup is made and waited for
  --skip-backup      Skip backup-related checks entirely
  --strict           Promote monitoring/recovery WARNs to FAILs
                     (alias: --require-monitoring)
  --access-only      Run only the access-posture checks (restricted mode, release
                     tree, distinct admin key, no stray sudoers file, no deploy
                     lingering) and stop; restore.sh uses it to refuse a weak posture
  --identity FILE    Connect with this private key (restore.sh passes the
                     inventory's key, since a bare IP has no ~/.ssh/config entry)
  --ssh-config FILE  Read this ssh_config instead of ~/.ssh/config (a drill
                     box's own, from scripts/drillbox)
  -h, --help         Show this help
EOF
}

HOST_ALIAS="myserver"
REQUIRE_BACKUP=false
SKIP_BACKUP=false
STRICT=false
ACCESS_ONLY=false
IDENTITY=""
SSH_CONFIG=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --require-backup)
      REQUIRE_BACKUP=true
      shift
      ;;
    --skip-backup)
      SKIP_BACKUP=true
      shift
      ;;
    --strict|--require-monitoring)
      STRICT=true
      shift
      ;;
    --access-only)
      ACCESS_ONLY=true
      STRICT=true
      shift
      ;;
    --identity)
      [[ $# -ge 2 && -f "$2" ]] || { echo "--identity needs an existing private key file" >&2; exit 1; }
      IDENTITY="$2"
      shift 2
      ;;
    --ssh-config)
      [[ $# -ge 2 && -f "$2" ]] || { echo "--ssh-config needs an existing ssh_config file" >&2; exit 1; }
      SSH_CONFIG="$2"
      shift 2
      ;;
    --*)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
    *)
      HOST_ALIAS="$1"
      shift
      ;;
  esac
done

PASS_COUNT=0
FAIL_COUNT=0
WARN_COUNT=0
NOT_TESTED_COUNT=0

header() {
  echo
  echo "== $* =="
}

pass() {
  echo "[PASS] $*"
  PASS_COUNT=$((PASS_COUNT + 1))
}

fail() {
  echo "[FAIL] $*" >&2
  FAIL_COUNT=$((FAIL_COUNT + 1))
}

warn() {
  echo "[WARN] $*"
  WARN_COUNT=$((WARN_COUNT + 1))
}

# For a check that this computer cannot make. It never counts as passed, and it
# does not fail --strict, because it says nothing about the server.
not_tested() {
  echo "[NOT TESTED] $*"
  NOT_TESTED_COUNT=$((NOT_TESTED_COUNT + 1))
}

remote() {
  local cmd="$1"
  ssh "${SSH_OPTS[@]}" "$HOST_ALIAS" "bash -lc $(printf '%q' "$cmd")"
}

check_remote() {
  local label="$1"
  local cmd="$2"
  if remote "$cmd" >/tmp/post-provision-smoke.out 2>/tmp/post-provision-smoke.err; then
    pass "$label"
  else
    fail "$label"
    if [[ -s /tmp/post-provision-smoke.err ]]; then
      sed 's/^/  /' /tmp/post-provision-smoke.err >&2
    elif [[ -s /tmp/post-provision-smoke.out ]]; then
      sed 's/^/  /' /tmp/post-provision-smoke.out >&2
    fi
  fi
}

# Like check_remote, but a failure is a WARN (soft) unless --strict is set, in
# which case it FAILs. For layers a box can run without but shouldn't in prod
# (alerting, off-host logs, a recovery set).
check_soft() {
  local label="$1"
  local cmd="$2"
  if remote "$cmd" >/tmp/post-provision-smoke.out 2>/tmp/post-provision-smoke.err; then
    pass "$label"
  elif "$STRICT"; then
    fail "$label"
    if [[ -s /tmp/post-provision-smoke.err ]]; then
      sed 's/^/  /' /tmp/post-provision-smoke.err >&2
    elif [[ -s /tmp/post-provision-smoke.out ]]; then
      sed 's/^/  /' /tmp/post-provision-smoke.out >&2
    fi
  else
    warn "$label (use --strict to require)"
  fi
}

# Emit a bare WARN, or FAIL under --strict, for a message computed inline
# (used where the check has more than two outcomes).
soft_note() {
  if "$STRICT"; then
    fail "$1"
  else
    warn "$1 (use --strict to require)"
  fi
}

# The suite makes ~25 short ssh calls. Reuse ONE connection (ControlMaster) so
# only the first pays the handshake — otherwise every check pays a full
# round-trip (seconds each over a distant link), the run drags into minutes, and
# each fresh connection is another chance to stall. -n keeps a check's ssh off
# the script's own stdin; BatchMode fails fast instead of blocking on a prompt;
# ConnectTimeout bounds the initial connect. Socket path stays short for the
# macOS 104-char AF_UNIX limit.
SSH_CONTROL="$(mktemp -u /tmp/pps-ssh.XXXXXX)"
SSH_OPTS=(-n -o BatchMode=yes -o ConnectTimeout=15
          -o ControlMaster=auto -o ControlPath="$SSH_CONTROL" -o ControlPersist=30s)
[[ -z "$IDENTITY" ]] || SSH_OPTS+=(-i "$IDENTITY" -o IdentitiesOnly=yes)
[[ -z "$SSH_CONFIG" ]] || SSH_OPTS+=(-F "$SSH_CONFIG")

cleanup() {
  rm -f /tmp/post-provision-smoke.out /tmp/post-provision-smoke.err
  # Close the shared master connection (ControlPersist would otherwise linger).
  [[ -n "${SSH_CONTROL:-}" ]] && ssh ${SSH_CONFIG:+-F "$SSH_CONFIG"} -O exit -o ControlPath="$SSH_CONTROL" "$HOST_ALIAS" 2>/dev/null || true
}

trap cleanup EXIT

header "Connection"

if ssh ${SSH_CONFIG:+-F "$SSH_CONFIG"} -G "$HOST_ALIAS" >/tmp/post-provision-smoke.out 2>/tmp/post-provision-smoke.err; then
  pass "SSH config resolves for $HOST_ALIAS"
else
  fail "SSH config resolves for $HOST_ALIAS"
  sed 's/^/  /' /tmp/post-provision-smoke.err >&2
  exit 1
fi

check_remote "SSH login works" "true"

# Access mode detection (docs/05): connect as deploy in the default model, as
# admin once deploy_restricted_mode is enabled (deploy then has wrapper-only
# sudo and the sudo-based checks below need the admin identity).
REMOTE_USER="$(ssh "${SSH_OPTS[@]}" "$HOST_ALIAS" 'whoami' 2>/dev/null || echo unknown)"
case "$REMOTE_USER" in
  deploy)
    header "Access model: default (unrestricted deploy)"
    check_remote "Passwordless sudo works" "sudo -n true"
    check_remote "deploy has direct docker access" "docker --version >/dev/null"
    ;;
  admin)
    header "Access model: restricted (connected as admin)"
    check_remote "admin passwordless sudo works" "sudo -n true"
    check_remote "deploy sudoers is the wrapper allowlist" "sudo grep -q 'NOPASSWD:/usr/local/sbin/vps-deploy' /etc/sudoers.d/deploy && ! sudo grep -q 'NOPASSWD:ALL' /etc/sudoers.d/deploy"
    check_remote "deploy is not in the docker group" "! id -nG deploy | tr ' ' '\n' | grep -qx docker"
    check_remote "wrapper entrypoints installed" "sudo test -x /usr/local/sbin/vps-deploy && sudo test -x /usr/local/sbin/vps-app-logs"
    # vps-app-manage and its sudoers line exist only while the inventory sets
    # deploy_allowed_app_manage_commands; the allowlist file is there exactly
    # when the wrapper is.
    check_remote "vps-app-manage is granted only with an allowlist" "if sudo test -s /etc/vps-scaffold/app-manage.allow; then sudo test -x /usr/local/sbin/vps-app-manage; else ! sudo test -e /usr/local/sbin/vps-app-manage && ! sudo grep -q vps-app-manage /etc/sudoers.d/deploy; fi"
    check_soft "admin is not in the docker group (it uses sudo docker; docs/05)" "! id -nG admin | tr ' ' '\n' | grep -qx docker"
    check_remote "~deploy/deploy delegates to vps-deploy" "sudo grep -q 'sudo /usr/local/sbin/vps-deploy' /home/deploy/deploy"
    # Restricted mode keeps its promise only with the release tree and the
    # signature gate (docs/05); the play accepts the weaker
    # posture for a transition, so say so here rather than let it go quiet.
    check_soft "restricted mode runs on the release tree (/opt/deploy is a release link; docs/15)" "test -L /opt/deploy"
    check_soft "signed deploys are enforced (root-owned allowed_signers present)" "sudo test -s /etc/ssh/allowed_signers"
    check_soft "deploy may run the wrapper without arguments only" "sudo grep -q 'NOPASSWD:/usr/local/sbin/vps-deploy \"\"' /etc/sudoers.d/deploy"
    ;;
  *)
    fail "Connected user is deploy or admin (got: $REMOTE_USER)"
    ;;
esac

# The access posture (docs/05, docs/08 "Declared access exceptions"): under
# --strict each check fails unless the server declares the matching exception in
# /etc/vps-scaffold/access-exceptions, which the deploy-user role writes.
posture_check() {
  local label="$1" exception="$2" cmd="$3"
  if "$STRICT" && remote "sudo grep -q '^$exception	' /etc/vps-scaffold/access-exceptions 2>/dev/null" >/dev/null 2>&1; then
    if remote "$cmd" >/dev/null 2>&1; then pass "$label"; else warn "$label: not met, under the declared $exception exception"; fi
  else
    check_soft "$label" "$cmd"
  fi
}
if [[ "$REMOTE_USER" == deploy || "$REMOTE_USER" == admin ]]; then
  header "Access posture"
  posture_check "deploy is restricted: its sudoers is the wrapper allowlist" unrestricted-deploy "! sudo grep -q 'NOPASSWD:ALL' /etc/sudoers.d/deploy && ! id -nG deploy | tr ' ' '\\n' | grep -qx docker"
  posture_check "deploys use the release tree (/opt/deploy is a release link)" checkout-layout "test -L /opt/deploy"
  posture_check "the admin key differs from the deploy key" shared-admin-key "[[ -z \$(comm -12 <(sudo awk '{print \$2}' /home/deploy/.ssh/authorized_keys | sort -u) <(sudo awk '{print \$2}' /home/admin/.ssh/authorized_keys | sort -u)) ]]"
  check_soft "no sudoers file besides deploy, admin, the scaffold's logging file and cloud-init's root rule" "[[ -z \$(sudo ls /etc/sudoers.d | grep -vxE 'README|deploy|admin|01-vps-scaffold-logging|90-cloud-init-users') ]]"
  check_soft "the deploy account has no lingering user manager" "[[ ! -e /var/lib/systemd/linger/deploy ]]"
  if "$ACCESS_ONLY"; then
    header "Summary"
    echo "Pass: $PASS_COUNT"; echo "Warn: $WARN_COUNT"; echo "Fail: $FAIL_COUNT"
    (( FAIL_COUNT == 0 )) || exit 1
    exit 0
  fi
fi

header "Server"
# Checkout layout: a deploy-owned directory. Release tree (docs/15): a link
# to a root-owned release, which no account but root may change.
check_remote "/opt/deploy is the deploy checkout or a release link" "if [[ -L /opt/deploy ]]; then [[ \$(stat -c '%U:%G' /opt/deploy/) == 'root:root' ]]; else [[ -d /opt/deploy ]] && [[ \$(stat -c '%U:%G' /opt/deploy) == 'deploy:deploy' ]]; fi"
check_remote "deploy helper exists and is executable" "sudo test -x /home/deploy/deploy"
check_remote "Docker CLI is installed" "sudo docker --version >/dev/null"
check_remote "Docker Compose plugin is installed" "sudo docker compose version >/dev/null"
check_remote "Docker service is active" "sudo systemctl is-active --quiet docker"
check_remote "Docker service is enabled" "sudo systemctl is-enabled --quiet docker"
check_remote "docker-prune timer is active" "sudo systemctl is-active --quiet docker-prune.timer"
check_remote "docker-prune timer is enabled" "sudo systemctl is-enabled --quiet docker-prune.timer"

header "SSH Hardening"
check_remote "sshd disables password auth" "sudo sshd -T | grep -Fx 'passwordauthentication no' >/dev/null"
check_remote "sshd disables root login" "sudo sshd -T | grep -Fx 'permitrootlogin no' >/dev/null"
check_remote "the running sshd admits admin with a key, and refuses root and passwords" "sudo vps-access-guard check --sign-in >/dev/null"
check_remote "sshd restricts login to deploy+admin" "sudo sshd -T | grep -Fx 'allowusers deploy' >/dev/null && sudo sshd -T | grep -Fx 'allowusers admin' >/dev/null"
check_remote "sshd sets ClientAliveCountMax to 3" "sudo sshd -T | grep -Fx 'clientalivecountmax 3' >/dev/null"
check_remote "sshd sets ClientAliveInterval to 300" "sudo sshd -T | grep -Fx 'clientaliveinterval 300' >/dev/null"
check_remote "sshd sets MaxSessions to 2" "sudo sshd -T | grep -Fx 'maxsessions 2' >/dev/null"
check_remote "sshd sets MaxAuthTries to 3" "sudo sshd -T | grep -Fx 'maxauthtries 3' >/dev/null"
check_remote "sshd sets LoginGraceTime to 60" "sudo sshd -T | grep -Fx 'logingracetime 60' >/dev/null"
check_remote "sshd sets LogLevel to INFO" "sudo sshd -T | grep -Fx 'loglevel INFO' >/dev/null"
check_remote "SSH banner points at /etc/issue.net" "sudo sshd -T | grep -Fx 'banner /etc/issue.net' >/dev/null"
check_remote "sshd uses benchmark MACs" "sudo sshd -T | grep -Fx 'macs hmac-sha2-512-etm@openssh.com,hmac-sha2-256-etm@openssh.com' >/dev/null"
check_remote "The never-read SSH drop-in has been removed" "[[ ! -e /etc/ssh/sshd_config.d/00-vps-scaffold-hardening.conf ]]"
check_remote "SSH banner file is present" "[[ -f /etc/issue.net ]]"
check_remote "console banner names no release" "[[ -s /etc/issue ]] && ! grep -qiE 'ubuntu|\\\\[vrms]' /etc/issue"
check_remote "Root password is locked" "sudo passwd -S root | awk '{print \$2}' | grep -qx 'L'"
check_remote "fail2ban is active" "sudo systemctl is-active --quiet fail2ban"
check_remote "fail2ban is enabled" "sudo systemctl is-enabled --quiet fail2ban"
check_remote "auditd is installed" "dpkg -s auditd >/dev/null 2>&1"
check_remote "auditd is active" "sudo systemctl is-active --quiet auditd"

header "Firewall"
check_remote "UFW is active" "sudo ufw status | grep -F 'Status: active' >/dev/null"
check_remote "UFW allows SSH/HTTP/HTTPS" "status=\$(sudo ufw status); [[ \$status == *'22/tcp'* && \$status == *'80/tcp'* && \$status == *'443/tcp'* && \$status == *'443/udp'* ]]"

header "Baseline Hardening"
check_remote "pwquality is installed" "dpkg -s libpam-pwquality >/dev/null 2>&1"
check_remote "apparmor-utils is installed" "dpkg -s apparmor-utils >/dev/null 2>&1"
check_remote "faillock config is present" "[[ -f /etc/security/faillock.conf ]]"
check_remote "faillock config uses expected values" "grep -F 'deny = 4' /etc/security/faillock.conf >/dev/null && grep -F 'fail_interval = 900' /etc/security/faillock.conf >/dev/null && grep -F 'unlock_time = 900' /etc/security/faillock.conf >/dev/null"
check_remote "faillock config is silent and audited" "grep -qx silent /etc/security/faillock.conf && grep -qx audit /etc/security/faillock.conf"
check_remote "pam_faillock runs once around pam_unix, in the CIS form, without inline parameters" "[[ \$(grep -cE '^auth\\s+requisite\\s+pam_faillock\\.so\\s+preauth\\s*\$' /etc/pam.d/common-auth) == 1 && \$(grep -cE '^auth\\s+\\[default=die\\]\\s+pam_faillock\\.so\\s+authfail\\s*\$' /etc/pam.d/common-auth) == 1 && \$(grep -cE '^auth\\s.*pam_faillock\\.so' /etc/pam.d/common-auth) == 2 && \$(grep -cE '^account\\s+required\\s+pam_faillock\\.so\\s*\$' /etc/pam.d/common-account) == 1 ]]"
check_remote "a correct password in common-auth reaches pam_permit" "awk '\$1 == \"auth\" { n++; line[n] = \$0; if (\$0 ~ /pam_unix\\.so/) unix = n } END { if (!unix) exit 1; jump = 0; if (match(line[unix], /success=[0-9]+/)) jump = substr(line[unix], RSTART + 8, RLENGTH - 8) + 0; exit !(line[unix + jump + 1] ~ /pam_permit\\.so/) }' /etc/pam.d/common-auth"
check_remote "TMOUT and umask are configured" "grep -F 'umask 027' /etc/profile.d/99-vps-scaffold-session.sh >/dev/null && grep -F 'TMOUT=900' /etc/profile.d/tmout.sh >/dev/null && grep -F 'readonly TMOUT' /etc/profile.d/tmout.sh >/dev/null && grep -F 'export TMOUT' /etc/profile.d/tmout.sh >/dev/null"
check_remote "/etc/profile includes umask" "grep -F 'umask 027' /etc/profile >/dev/null"
check_remote "/etc/bash.bashrc includes umask" "grep -F 'umask 027' /etc/bash.bashrc >/dev/null"
check_remote "Inactive password lock default is configured" "grep -Fx 'INACTIVE=30' /etc/default/useradd >/dev/null"
check_remote "cron.allow exists" "[[ -f /etc/cron.allow ]]"
check_remote "cron.allow uses crontab group" "[[ \$(stat -c '%G' /etc/cron.allow) == 'crontab' ]]"
check_remote "at.allow exists" "[[ -f /etc/at.allow ]]"
check_remote "sudo logging is configured" "sudo grep -F 'Defaults logfile=\"/var/log/sudo.log\"' /etc/sudoers.d/01-vps-scaffold-logging >/dev/null && sudo grep -F 'Defaults use_pty' /etc/sudoers.d/01-vps-scaffold-logging >/dev/null && sudo grep -F 'Defaults timestamp_timeout=0' /etc/sudoers.d/01-vps-scaffold-logging >/dev/null"
check_remote "timesyncd config is present" "[[ -f /etc/systemd/timesyncd.conf ]]"
check_remote "timesyncd config includes expected NTP servers" "grep -F 'NTP=0.ubuntu.pool.ntp.org 1.ubuntu.pool.ntp.org 2.ubuntu.pool.ntp.org 3.ubuntu.pool.ntp.org' /etc/systemd/timesyncd.conf >/dev/null && grep -F 'FallbackNTP=ntp.ubuntu.com' /etc/systemd/timesyncd.conf >/dev/null"

header "Kernel and memory"
# Each check here guards a setting that once failed silently on a live box
# while every unit reported healthy, so only the running kernel's value is
# evidence. Docker routes published ports into its bridge networks, and the
# CIS sysctl default of 0 dropped every inbound request.
check_remote "IPv4 forwarding is on, so Docker can route published ports (net.ipv4.ip_forward=1; if not, re-run site-quick.yml, whose os-hardening role pins it)" \
  "[[ \$(sysctl -n net.ipv4.ip_forward) == 1 ]]"
# Every host sysctl the os-hardening role writes must be live: a value in the
# file that the kernel does not hold (vm.swappiness sat at 60 for months)
# means sysctl --system failed or never ran.
check_remote "Every setting in /etc/sysctl.d/99-vps-scaffold.conf is live (if not, run 'sudo sysctl --system' on the box and read its errors)" \
  "f=/etc/sysctl.d/99-vps-scaffold.conf; [[ -f \$f ]] || exit 0; bad=0; while IFS='=' read -r k v; do k=\$(echo \"\$k\" | tr -d '[:space:]'); v=\$(echo \"\$v\" | tr -s '[:space:]' ' ' | sed 's/^ //; s/ \$//'); [[ -z \$k || \$k == '#'* || \$k == ';'* ]] && continue; live=\$(sysctl -n \"\$k\" 2>/dev/null | tr -s '[:space:]' ' ' | sed 's/^ //; s/ \$//'); [[ \$live == \"\$v\" ]] || { echo \"\$k is \$live, file says \$v\"; bad=1; }; done < \$f; exit \$bad"
# The encrypted swapfile once never came up at boot (the fstab cryptswap
# device timed out), leaving the box with no swap until it wedged. zram alone
# is not the swapfile; a host with host_swapfile_enabled=false has only zram.
check_remote "Swap is active (if not, read 'systemctl status vps-cryptswap-swapon.service' on the box)" \
  "swapon --noheadings --show=NAME | grep -q ."
check_soft "The encrypted swapfile is active beside zram (if host_swapfile_enabled is true, read 'systemctl status vps-cryptswap-swapon.service' on the box)" \
  "swapon --noheadings --show=NAME | grep -qv '^/dev/zram'"
# hidepid hides every other process from earlyoom's DynamicUser unless it
# holds CAP_SYS_PTRACE; without it earlyoom logs "Could not find a process to
# kill" and the box thrashes into a wedge. Bit 19 of CapEff is
# CAP_SYS_PTRACE. A host with host_earlyoom_enabled=false has no unit.
check_remote "earlyoom can see other processes under hidepid (CAP_SYS_PTRACE in its effective set; if not, re-run site-quick.yml, whose common role installs earlyoom.service.d/10-hidepid.conf)" \
  "systemctl cat earlyoom.service >/dev/null 2>&1 || exit 0; pid=\$(systemctl show -p MainPID --value earlyoom); [[ \$pid =~ ^[1-9][0-9]*\$ ]] || { echo 'earlyoom is not running'; exit 1; }; cap=\$(sudo awk '/^CapEff:/ {print \$2}' /proc/\$pid/status); [[ \$cap =~ ^[0-9a-f]+\$ ]] && (( (16#\$cap >> 19) & 1 ))"
check_soft "earlyoom has not failed to find a process to kill since boot (if it has, check CAP_SYS_PTRACE above)" \
  "! sudo journalctl -b -u earlyoom --no-pager -q 2>/dev/null | grep -q 'Could not find a process to kill'"
# The panic guard (vps-panic-guard) arms kernel.panic and hung_task_panic so a
# crash or a storage hang reboots once instead of waiting for the provider
# panel. After an unclean stop it stays disarmed until
# vps-panic-guard-stable.timer re-arms it, PANIC_GUARD_STABLE_MIN minutes after
# boot (a crash loop must not re-arm itself). A disarmed guard inside that
# window is a WARN that gives the re-arm time; one past it is a FAIL. The
# remote check prints "armed", "off", "waiting <HH:MM>" or "disarmed".
panic_label="The panic guard is armed (kernel.panic > 0 and kernel.hung_task_panic = 1)"
panic_state="$(remote "c=/etc/vps-scaffold/notify.env
sudo grep -qE '^PANIC_GUARD_ENABLED=\"?0' \$c 2>/dev/null && { echo off; exit 0; }
if [[ \$(sysctl -n kernel.panic) -gt 0 ]] && { sudo grep -qE '^PANIC_GUARD_ON_HUNG_TASK=\"?0' \$c 2>/dev/null || [[ \$(sysctl -n kernel.hung_task_panic) == 1 ]]; }; then echo armed; exit 0; fi
min=\$(sudo sed -nE 's/^PANIC_GUARD_STABLE_MIN=\"?([0-9]+).*/\\1/p' \$c 2>/dev/null | tail -1)
left=\$(( \${min:-30} * 60 + 60 - \$(cut -d. -f1 /proc/uptime) ))
if (( left > 0 )) && systemctl is-active --quiet vps-panic-guard-stable.timer; then
  echo \"waiting \$(date -u -d \"+\$left seconds\" +%H:%M)\"
else
  echo disarmed
fi" 2>/dev/null || true)"
case "$panic_state" in
  armed|off) pass "$panic_label" ;;
  "waiting "*)
    warn "The panic guard is disarmed because the previous boot ended in an unclean stop. vps-panic-guard-stable.timer re-arms it at ${panic_state#waiting } UTC, once the server has run for PANIC_GUARD_STABLE_MIN minutes." ;;
  "") fail "$panic_label: the guard's state could not be read over ssh" ;;
  *)
    fail "$panic_label: the guard is still disarmed after its re-arm time. Read 'systemctl status vps-panic-guard-stable.timer vps-panic-guard.service', /var/lib/vps-notify/panic-guard/strikes and the PANIC_GUARD_* settings in /etc/vps-scaffold/notify.env." ;;
esac

header "Containers"
# A file a deploy hook created as root, bind-mounted into a container that
# runs as uid 1000, could not be read, and sign-in went down on every site
# (2026-09). For each running container with a numeric user, every bind
# source must be readable by that uid and gid (and a directory searchable),
# with the container's extra groups. A container whose user is a name, or
# root, is not checked.
bind_check='
command -v setpriv >/dev/null || { echo "setpriv is missing (util-linux)"; exit 1; }
bad=0
for id in $(sudo docker ps -q); do
  info="$(sudo docker inspect --format "{{.Name}}|{{.Config.User}}|{{join .HostConfig.GroupAdd \",\"}}|{{range .Mounts}}{{if eq .Type \"bind\"}}{{.Source}} {{end}}{{end}}" "$id")"
  IFS="|" read -r name user groups sources <<<"$info"
  [[ "$user" =~ ^[0-9]+(:[0-9]+)?$ ]] || continue
  uid="${user%%:*}"; gid="${user#*:}"; [[ "$user" == *:* ]] || gid="$uid"
  [[ "$uid" == 0 ]] && continue
  grp=(--clear-groups); [[ "$groups" =~ ^[0-9,]+$ ]] && grp=(--groups "$groups")
  for src in $sources; do
    sudo test -e "$src" || continue
    if sudo test -d "$src"; then t=(test -r "$src" -a -x "$src"); else t=(test -r "$src"); fi
    if ! sudo setpriv --reuid="$uid" --regid="$gid" "${grp[@]}" "${t[@]}" 2>/dev/null; then
      echo "${name#/} (uid $uid) cannot read $src ($(sudo stat -c "%U:%G %a" "$src"))"; bad=1
    fi
  done
done
exit $bad'
check_soft "Each container can read its bind mounts as its own user (if not, give the source the container's uid or gid, or make it group- or world-readable, in the app's deploy.sh or the repo)" "$bind_check"

header "Auth"
# The sign-in gateway (apps/auth, docs/07) protects administrators with a
# second step at the admin door: an authenticator code, or an admin passkey
# added while that step was on. The gateway turns the step on from
# TOTP_ENABLED in its environment, and a value in the repo's .env.example or
# in a SOPS file proves nothing about the box, so read the setting from the
# RUNNING container through docker inspect. Only the one variable is tested,
# with grep -q, so no other value from the container's environment is ever
# printed. sudo docker works in both access modes (docs/05): the deploy
# account holds full sudo in the default mode and the admin account in
# restricted mode.
# A server may run a second gateway, apps/auth-<name> (docs/07); each one
# included is checked the same way.
# The demonstration gateway (docs/07, "The reset") has no administrator to
# protect and no data to back up, provided that the reset covers it: the live
# release declares it, its one container has the label that the reset goes by,
# and the reset is installed, with its timer enabled and running. A label alone
# counts for nothing.
demo_gateway="$(remote "sudo test -x /usr/local/sbin/vps-demo-reset && systemctl is-enabled --quiet vps-demo-reset.timer && systemctl is-active --quiet vps-demo-reset.timer && cd /opt/deploy && sudo /usr/bin/python3 -I -B -c 'import sys; sys.path.insert(0, \"scaffold/scripts/server\"); import demogateway; print(demogateway.Split(\".\").name or \"\")'" 2>/dev/null || true)"
if [[ ! "$demo_gateway" =~ ^auth-[a-z0-9][a-z0-9-]*$ ]] || [[ "$(remote "sudo docker ps -a --filter label=com.docker.compose.service=$demo_gateway --filter label=com.docker.compose.oneoff=False --format 'side={{.Label \"vps-scaffold.side\"}}'" 2>/dev/null || true)" != side=demonstration ]]; then
  demo_gateway=""
fi
gateways="$(remote "grep -oE '^[[:space:]]*-[[:space:]]*apps/auth(-[a-z0-9][a-z0-9-]*)?/docker-compose\\.ya?ml[[:space:]]*\$' /opt/deploy/docker-compose.yml | sed -E 's|.*apps/([^/]+)/.*|\\1|'" 2>/dev/null || true)"
if [[ -n "$gateways" ]]; then
  while IFS= read -r gw; do
    [[ "$gw" =~ ^auth(-[a-z0-9][a-z0-9-]*)?$ ]] || continue
    pass "Sign-in gateway (apps/$gw) is included in docker-compose.yml"
    auth_container="$(remote "sudo docker ps --filter label=com.docker.compose.service=$gw --filter status=running -q | head -n1" 2>/dev/null || true)"
    if [[ "$auth_container" =~ ^[0-9a-f]{12,64}$ ]]; then
      pass "Gateway container $gw is running"
      if [[ "$gw" == "$demo_gateway" ]]; then
        pass "apps/$gw is the demonstration gateway, whose fictional data the server resets"
        continue
      fi
      check_remote "Administrators take a second step at the admin door (TOTP_ENABLED=true in the running gateway $gw)" \
        "sudo docker inspect --format '{{range .Config.Env}}{{println .}}{{end}}' $auth_container | grep -qiE '^TOTP_ENABLED=(true|t|1)\$'"
    else
      fail "Gateway container $gw is running (no running container carries the compose service label $gw)"
    fi
  done <<<"$gateways"
else
  warn "Sign-in gateway (apps/auth) is not included in docker-compose.yml; the admin second-step check does not apply"
fi

# The one command that sets backups up, for whoever reads a failure below.
BACKUP_FIX="To set backups up, run this command in the server's repository, with your AWS CLI profile in place of NAME: scripts/new-server run --aws-profile NAME"
backup_missing() {
  if "$REQUIRE_BACKUP"; then fail "$1 $BACKUP_FIX"; else warn "$1 $BACKUP_FIX"; fi
}

# When each backup service last reached storage. backup.sh writes a service's
# stamp only after restic has saved its snapshot; a dry run contacts nothing
# and proves nothing. Prints "<recent|late|empty> <service>" for each service.
# Only a service's name, interval and OPTIONAL are read from its file.
# shellcheck disable=SC2016  # expanded on the server
backup_ages='
now=$(date -u +%s)
sudo find /etc/restic/services -maxdepth 1 -type f -name "*.env" | sort | while IFS= read -r f; do
  setting() { sudo sed -nE "s/^[[:space:]]*(export[[:space:]]+)?$1=[^A-Za-z0-9]?([A-Za-z0-9._-]+).*/\\2/p" "$f" | tail -n1; }
  name=$(setting SERVICE_NAME); hours=$(setting BACKUP_INTERVAL_HOURS)
  [ -n "$name" ] || name=$(basename "$f" .env)
  case "$hours" in ""|*[!0-9]*|0) hours=1 ;; esac
  last=$(sudo cat "/var/lib/vps-backup/success/$name" 2>/dev/null | head -c 12)
  case "$last" in ""|*[!0-9]*) last=0 ;; esac
  age=$((now - last))
  if [ "$age" -ge -300 ] && [ "$age" -le $((hours * 3600 + 7200)) ]; then echo "recent $name"
  elif [ "$last" = 0 ] && [ "$(setting OPTIONAL)" = true ]; then echo "empty $name"
  else echo "late $name"; fi
done'

check_backup_ages() {
  local rows state name
  rows="$(remote "$backup_ages" 2>/dev/null || true)"
  if "$REQUIRE_BACKUP" && grep -q '^late ' <<<"$rows"; then
    echo "The server is making a backup now. This can take several minutes."
    remote "sudo systemctl start backup.service" >/dev/null 2>&1 || true
    rows="$(remote "$backup_ages" 2>/dev/null || true)"
  fi
  if ! grep -qE '^(recent|late|empty) ' <<<"$rows"; then
    fail "The time of the last backup could not be read from the server"
    return
  fi
  while read -r state name; do
    case "$state" in
      recent) pass "A recent backup of $name is in storage" ;;
      empty) warn "$name is an optional backup service, and nothing has been backed up for it" ;;
      late)
        if "$REQUIRE_BACKUP"; then
          fail "The server could not make a backup of $name. To see why, run: ssh $HOST_ALIAS sudo journalctl -u backup.service -n 40 --no-pager"
        else
          warn "The server has no recent backup of $name in storage. The next hourly backup may add one."
        fi ;;
    esac
  done <<<"$rows"
}

# Every sign-in gateway keeps its people, roles and authenticators in the
# volume at /data. One backup service must name that volume or a folder above
# it. Only the paths are read from the service files, never another setting.
check_gateway_backup() {
  local gw="$1" id src path paths
  id="$(remote "sudo docker ps -a --filter label=com.docker.compose.service=$gw -q | head -n1" 2>/dev/null || true)"
  src=""
  [[ "$id" =~ ^[0-9a-f]{12,64}$ ]] && src="$(remote "sudo docker inspect --format '{{range .Mounts}}{{if eq .Destination \"/data\"}}{{.Source}}{{end}}{{end}}' $id" 2>/dev/null || true)"
  if [[ "$src" != /* ]]; then
    fail "The sign-in data of apps/$gw could not be found on the server, so its backup could not be checked"
    return
  fi
  paths="$(remote "sudo find /etc/restic/services -maxdepth 1 -type f -name '*.env' -exec sed -nE 's/^[[:space:]]*(export[[:space:]]+)?BACKUP_PATHS=//p' {} +" 2>/dev/null | tr -d "\"'" | tr ':' '\n')"
  while IFS= read -r path; do
    path="${path%/}"
    if [[ -n "$path" && "$src/" == "$path/"* ]]; then
      pass "The sign-in data of apps/$gw is backed up"
      return
    fi
  done <<<"$paths"
  backup_missing "The sign-in data of apps/$gw is not backed up yet."
}

if ! "$SKIP_BACKUP"; then
  header "Backups"

  if remote "[[ -f /opt/backup/backup.sh || -f /etc/systemd/system/backup.service || -d /etc/restic ]]" >/dev/null 2>/dev/null; then
    pass "Backup system is deployed"
    check_remote "backup.sh is installed" "sudo test -x /opt/backup/backup.sh"
    check_remote "restore.sh is installed" "sudo test -x /opt/backup/restore.sh"
    check_remote "restic is installed" "restic version >/dev/null"
    check_remote "/etc/restic/config.env is present and locked down" "sudo test -f /etc/restic/config.env && [[ \$(sudo stat -c '%U:%G:%a' /etc/restic/config.env) == 'root:root:600' ]]"
    # Backup alerts are ntfy only, and backup.sh ignores
    # ALERT_EMAIL and SMTP_*. Read only the key names, never the values.
    retired_mail_keys="$(remote "sudo grep -oE '^[[:space:]]*(export[[:space:]]+)?(ALERT_EMAIL|SMTP_[A-Za-z0-9_]*)=' /etc/restic/config.env 2>/dev/null | sed -E 's/^[[:space:]]*(export[[:space:]]+)?//; s/=\$//' | sort -u | paste -sd' ' -" 2>/dev/null || true)"
    if [[ -n "$retired_mail_keys" ]]; then
      warn "/etc/restic/config.env still sets $retired_mail_keys, which the backup scripts ignore. Delete those lines from secrets/backup/config.env.sops and push; the next deploy installs the file without them (UPGRADING.md, 2026-12-06)"
    else
      pass "/etc/restic/config.env sets no retired mail settings"
    fi
    # The backup role records when a drill or rebuild keeps both timers off.
    backups_run=true
    if remote "sudo test -f /etc/vps-scaffold/backup-timers-off" >/dev/null 2>&1; then
      backups_run=false
      warn "The backup-timers-off record calls for inactive and disabled timers. In this state, there are no scheduled backups. For production cutover, run a site play with backup_timers_enabled=true and vps_drill_box=false. Keep the timers off on drill boxes (docs/09-recovery.md)."
      for timer in backup.timer backup-verify.timer; do
        check_remote "$timer is installed, inactive and disabled" \
          "sudo test -f /etc/systemd/system/$timer && [[ \$(sudo systemctl is-active $timer) == inactive && \$(sudo systemctl is-enabled $timer) == disabled ]]"
      done
    else
      check_remote "backup.timer is active" "sudo systemctl is-active --quiet backup.timer"
      check_remote "backup.timer is enabled" "[[ \$(sudo systemctl is-enabled backup.timer) == enabled ]]"
      check_remote "backup-verify.timer is active" "sudo systemctl is-active --quiet backup-verify.timer"
      check_remote "backup-verify.timer is enabled" "[[ \$(sudo systemctl is-enabled backup-verify.timer) == enabled ]]"
    fi

    service_count="$(remote "sudo find /etc/restic/services -maxdepth 1 -type f -name '*.env' | wc -l | tr -d ' '" 2>/dev/null || echo 0)"
    if [[ "$service_count" =~ ^[0-9]+$ ]] && (( service_count > 0 )); then
      pass "Backup service configs exist ($service_count)"
      check_remote "backup.sh can read its settings (a dry run, which does not contact the storage)" "sudo /opt/backup/backup.sh --dry-run >/dev/null"
      # While the timers are off on purpose, no backup is made or expected.
      if "$backups_run"; then check_backup_ages; fi
    else
      backup_missing "Nothing on this server is backed up yet, because /etc/restic/services holds no backup settings."
    fi
    if [[ -n "$gateways" ]]; then
      while IFS= read -r gw; do
        [[ "$gw" =~ ^auth(-[a-z0-9][a-z0-9-]*)?$ && "$gw" != "$demo_gateway" ]] && check_gateway_backup "$gw"
      done <<<"$gateways"
    fi
  else
    backup_missing "Nothing on this server is backed up yet, because the server has no backup storage."
  fi
fi

header "Monitoring & Alerting"
# These layers the roles deploy but the box can technically run without; a prod
# host should not. WARN by default, FAIL under --strict.
# A drill box keeps the dead-man heartbeat, log export and the deploy
# trigger off on purpose (the drill-box marker; docs/09), so say so instead
# of failing.
drill_box=false
if remote "sudo test -e /etc/vps-scaffold/drill-box" >/dev/null 2>&1; then
  drill_box=true
  warn "This is a drill box (/etc/vps-scaffold/drill-box): the dead-man heartbeat, off-host log export and the deploy trigger are off on purpose (docs/09-recovery.md)"
  check_remote "Deadman heartbeat timer is off on the drill box" "! sudo systemctl is-active --quiet vps-deadman.timer"
  check_remote "CloudWatch heartbeat timer is off on the drill box" "! sudo systemctl is-active --quiet vps-heartbeat.timer"
  check_remote "Off-host log export timer is off on the drill box" "! sudo systemctl is-active --quiet log-export.timer"
  check_remote "Deploy trigger is not subscribed on the drill box" "! sudo systemctl is-active --quiet deploy-trigger.service"
elif remote "sudo test -e /etc/vps-scaffold/heartbeat.env" >/dev/null 2>&1; then
  # The CloudWatch heartbeat (notify_heartbeat_cloudwatch) is this server's
  # dead-man's switch; the last run's result shows whether AWS accepted it.
  check_soft "CloudWatch heartbeat timer is active" "sudo systemctl is-active --quiet vps-heartbeat.timer"
  check_soft "CloudWatch heartbeat timer is enabled" "sudo systemctl is-enabled --quiet vps-heartbeat.timer"
  check_soft "The last CloudWatch heartbeat was accepted" "[[ \$(sudo systemctl show -p Result --value vps-heartbeat.service) == success ]]"
else
  check_soft "Deadman heartbeat timer is active" "sudo systemctl is-active --quiet vps-deadman.timer"
  check_soft "Deadman heartbeat timer is enabled" "sudo systemctl is-enabled --quiet vps-deadman.timer"
fi
# A receiver on an IP address is usually a monitor on a home or office line,
# which pages a false outage whenever that line drops. Only the host part is
# read back, never the URL (a ping URL can carry its token). notify.env
# shell-quotes the URL when it holds a character the shell would read
# (\x27 is GNU sed's single quote).
deadman_host="$(remote "sudo sed -n 's#^DEADMAN_URL=\x27\\{0,1\\}[a-z]*://\\([^/?\x27]*\\).*#\\1#p' /etc/vps-scaffold/notify.env" 2>/dev/null | head -1 | sed -E 's/.*@//; /^\[/!s/:[0-9]+$//; s/^\[([^]]*)\].*/\1/' || true)"
if [[ "$deadman_host" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ || "$deadman_host" == *:*:* ]]; then
  warn "Dead-man receiver is an IP address ($deadman_host): a monitor on a home or office line pages false outages when that line drops; the CloudWatch heartbeat is recommended instead (docs/03-provisioning-a-server.md, Step 10)"
elif [[ -n "$deadman_host" ]]; then
  pass "Dead-man receiver is a named host ($deadman_host)"
fi
check_soft "Notify config present and locked down (600)" "sudo test -f /etc/vps-scaffold/notify.env && [[ \$(sudo stat -c '%a' /etc/vps-scaffold/notify.env) == '600' ]]"
check_soft "Notify channel is configured (ntfy URL/token set)" "sudo grep -qE '^[[:space:]]*(NTFY_URL|NTFY_TOKEN)=.+' /etc/vps-scaffold/notify.env"
# A dead-man receiver on a home line pages false outages whenever the home
# line drops. A bare IP address in DEADMAN_URL usually means one. Only the
# verdict is printed: the URL itself may carry a check's secret.
check_soft "The dead-man receiver is a named service, not a bare IP address (if it is a home server, move to the CloudWatch heartbeat, notify_heartbeat_cloudwatch, in docs/03 Step 10)" \
  "u=\$(sudo sed -n 's/^DEADMAN_URL=//p' /etc/vps-scaffold/notify.env 2>/dev/null | tr -d '\"'\"'\"); [[ -z \$u ]] && exit 0; h=\${u#*://}; h=\${h%%/*}; h=\${h##*@}; h=\${h%:*}; h=\${h#[}; h=\${h%]}; ! [[ \$h =~ ^[0-9.]+\$ || \$h == *:* ]]"
check_soft "Notify self-test timer is active" "sudo systemctl is-active --quiet vps-notify-selftest.timer"
if ! "$drill_box"; then
  check_soft "Off-host log export timer is active" "sudo systemctl is-active --quiet log-export.timer"
  check_soft "Off-host log export timer is enabled" "sudo systemctl is-enabled --quiet log-export.timer"
fi
check_soft "Vulnerability scan timer is active" "sudo systemctl is-active --quiet vuln-scan.timer"
check_soft "AIDE daily integrity check timer is active" "sudo systemctl is-active --quiet dailyaidecheck.timer"
check_soft "unattended-upgrades is enabled" "systemctl is-enabled --quiet unattended-upgrades"

header "Recovery set"
# A rebuild needs what git does not hold. A server that keeps its secrets in
# SOPS (docs/13-secrets.md) carries the inventory (ansible/inventory.yml with
# secrets/host/, or an older secrets/recovery.sops) and the restic
# configuration (secrets/backup/), so the repo plus the recovery key rebuild
# the box (restore.sh). The renderer installs the backup set into
# /etc/restic at each deploy, so check the two agree.
if remote 'test -f /opt/deploy/secrets/recovery.sops || test -f /opt/deploy/ansible/inventory.yml' >/dev/null 2>&1; then
  pass "Recovery set is held in the repo (SOPS): the repo and the recovery key rebuild the box"
  if remote 'test -f /opt/deploy/secrets/backup/config.env.sops' >/dev/null 2>&1; then
    # The intended set is secrets/backup/ with each declared copy's
    # backup.plan added to its service file, and a held copy's file kept as
    # the last deploy recorded it. The renderer computes it the way the
    # deploy installs it and prints file names only, never a value.
    check_soft "restic configuration on the box matches secrets/backup/ and the declared backup plans (installed at deploy)" \
      'sudo /usr/local/sbin/vps-secrets-render --repo /opt/deploy --restic-compare --restic-dir /etc/restic'
  else
    soft_note "The restic configuration is not in SOPS (no secrets/backup/): /etc/restic is hand-managed and a rebuild needs a copy of it; move it into secrets/backup/ (docs/13-secrets.md)"
  fi
else
  soft_note "No recovery set in the repo (neither ansible/inventory.yml nor secrets/recovery.sops): restore.sh cannot rebuild this box. Move the inventory and secrets into the repo (docs/13-secrets.md, UPGRADING.md 2026-12-05)"
fi

# Each check prints file names and reasons at most, never a value.
if remote "[[ -n \$(sudo find /opt/deploy/secrets -name '*.sops' -print -quit) ]]" >/dev/null 2>&1; then
  check_remote "The server's age key exists, and only root can read it (mode 0400)" \
    "[[ -n \$(sudo find /etc/vps-scaffold/age/key.txt -maxdepth 0 -type f -user root -perm 0400 -size +0) ]]"
  # With --check, --docker-config writes nothing: it adds secrets/registry/.
  check_remote "Every secret that a deploy uses decrypts and is valid (vps-secrets-render --check; secrets/host/ is not covered)" \
    "sudo /usr/local/sbin/vps-secrets-render --repo /opt/deploy --docker-config /root/.docker/config.json --check"
  check_soft "No plaintext copy of a settings file is left on the server (--strict lists each file to delete)" \
    "sudo true || exit 1; left=''; for d in /root /home /opt /etc/restic; do sudo test -d \$d || continue; f=\$(sudo find \$d -xdev -type f \\( -name '*.env.bak*' -o -name '*-env.bak-*' \\)) || exit 1; left+=\"\${f:+\$f\$'\\n'}\"; done; [[ -z \$left ]] || { printf %s \"\$left\"; exit 1; }"
elif [[ -n "$(find "${SERVER_ROOT:-$(dirname "$0")/../../..}/secrets" -name '*.sops' -print -quit 2>/dev/null)" ]]; then
  soft_note "The server's secrets were not checked: this repository has encrypted files in secrets/, and none was found in /opt/deploy/secrets on the server. Deploy the repository, then run this check again"
fi

header "Live state"
# What is in force on the server, not only in its files: loaded audit rules,
# runtime sysctls, sshd -T, the PAM stack and AppArmor (scripts/cis/live-state.sh).
LIVE_STATE="$(dirname "$0")/../cis/live-state.sh"
if [[ -r "$LIVE_STATE" ]]; then
  # SSH_OPTS[0] is -n (stdin from /dev/null); the script arrives on stdin here.
  live_out="$(ssh "${SSH_OPTS[@]:1}" "$HOST_ALIAS" "sudo bash -s" <"$LIVE_STATE" 2>&1 || true)"
  while IFS= read -r line; do
    case "$line" in
      "PASS "*) pass "live state: ${line#PASS }" ;;
      "FAIL "*) fail "live state: ${line#FAIL }" ;;
    esac
  done <<<"$live_out"
  grep -qE "^(PASS|FAIL) " <<<"$live_out" || fail "live state: the checks did not run (${live_out:0:200})"
else
  fail "live state: $LIVE_STATE is missing"
fi

# Until a new server's names lead to it, Caddy has only certificates of its own
# making, and nothing public can be tested. That is a wait, not a fault.
names_state="$(remote "sudo /usr/local/sbin/vps-dns-arrival status 2>/dev/null" 2>/dev/null || true)"
case "$names_state" in
  waiting) echo "[WAIT] waiting for DNS: the site hostnames do not resolve only to this server yet, so nobody can open the sites. Once they do, Caddy requests the TLS certificates, and the server sends an alert." ;;
  failing) echo "[WAIT] the server's check of its hostnames is failing, so Caddy may not have requested their TLS certificates, even if the hostnames resolve to this server. The server checks again every five minutes, and sends an alert after an hour. This command shows the reason on the server: sudo journalctl -u vps-container-watch" ;;
  fault) echo "[WAIT] a site did not pass the deploy's probes. The server's alert names the hostname. The server checks again every five minutes, and sends an alert when every site answers." ;;
  certificates) echo "[WAIT] waiting for certificates: the hostnames resolve to this server, and Caddy is requesting their TLS certificates. The server sends an alert once they are in place." ;;
esac

header "Post-quantum key exchange"
# The public HTTPS endpoint negotiates the X25519MLKEM768 hybrid (docs/23).
# The probe runs here on the laptop, because the box's OpenSSL 3.0 has no
# ML-KEM; DOMAIN is read from the deployed root .env. sshd's hybrid-first key
# exchange is in the live-state checks above.
pq_domain="${PQ_DOMAIN:-$(remote "sudo sed -n 's/^DOMAIN=//p' /opt/deploy/.env 2>/dev/null | head -n1" 2>/dev/null | tr -d '[:space:]\"' || true)}"
if [[ "$names_state" =~ ^(waiting|failing|certificates)$ ]]; then
  echo "[WAIT] the public endpoint is not tested before the DNS records and TLS certificates are in place"
elif [[ "$pq_domain" =~ ^[A-Za-z0-9.-]+$ ]]; then
  pq_rc=0
  pq_args=("$pq_domain")
  # Production DNS still names the old host during a drill. Only a verified
  # drill with its disposable authority can use the local-CA probe mode.
  if [[ -n "${RESTORE_DRILL_IP:-}" ]]; then
    if ! "$drill_box" || [[ ! "$RESTORE_DRILL_IP" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] ||
       ! remote "sudo test -f /etc/vps-scaffold/restore-isolated" >/dev/null 2>&1; then
      fail "could not verify the drill box for the TLS probe"
      exit 1
    fi
    pq_args=(--insecure "$RESTORE_DRILL_IP" "$pq_domain")
  fi
  pq_out="$(bash "$(dirname "$0")/check-tls-pq.sh" "${pq_args[@]}" 2>&1)" || pq_rc=$?
  case "$pq_rc" in
    0) pass "${pq_out#PASS }" ;;
    1) fail "${pq_out#FAIL }" ;;
    2) not_tested "${pq_out#NOT TESTED }" ;;
    *) fail "tls-pq: the test ended with exit status $pq_rc: $pq_out" ;;
  esac
else
  soft_note "tls-pq: DOMAIN could not be read from /opt/deploy/.env, so the public endpoint was not probed; set PQ_DOMAIN to probe it"
fi

header "Summary"
echo "Pass: $PASS_COUNT"
echo "Warn: $WARN_COUNT"
echo "Fail: $FAIL_COUNT"
if (( NOT_TESTED_COUNT > 0 )); then
  echo "Not tested on this computer: $NOT_TESTED_COUNT"
fi

if (( FAIL_COUNT > 0 )); then
  exit 1
fi
