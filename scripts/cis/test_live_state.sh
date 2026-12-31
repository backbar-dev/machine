#!/usr/bin/env bash
# test_live_state.sh: live-state.sh fails closed. Each case gives a check
# something it cannot evaluate, and the check must print FAIL, not PASS.
# Fakes stand in for auditctl, augenrules, Python and /proc/sys; nothing on
# the machine running the tests is read or changed. CI runs it.
set -uo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
LS="$HERE/live-state.sh"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
bad=0
expect() { # name, wanted prefix ("PASS check" or "FAIL check"), output
  if grep -q "^$2" <<<"$3"; then echo "ok   $1"; else echo "FAIL $1: wanted '$2' in:"; echo "$3"; bad=1; fi
}
mkdir -p "$T/bin" "$T/nobin"
export LIVE_STATE_POLICY="$T/no-policy.env"   # no policy file unless a case writes one
printf 'VPS_AUDITD=on\nVPS_CIS_L2_AUDIT_RULES=off\n' >"$T/policy-base.env"
printf 'VPS_AUDITD=off\nVPS_CIS_L2_AUDIT_RULES=off\n' >"$T/policy-off.env"
# A PATH with the shell tools but no auditctl (it lives in /usr/sbin).
BASEPATH=/usr/bin:/bin
if PATH=$BASEPATH command -v auditctl >/dev/null; then
  echo "skip the missing-auditctl cases: auditctl is in $BASEPATH here"
else
  out=$(PATH="$T/nobin:$BASEPATH" bash "$LS" --only audit 2>&1)
  expect "missing auditctl fails" "FAIL audit: auditctl is not installed" "$out"
  out=$(PATH="$T/nobin:$BASEPATH" bash "$LS" --only audit --auditd-off-by-policy 2>&1)
  expect "missing auditctl passes only when auditd is off by policy" "PASS audit: auditd is off by policy" "$out"
  out=$(LIVE_STATE_POLICY="$T/policy-off.env" PATH="$T/nobin:$BASEPATH" bash "$LS" --only audit 2>&1)
  expect "the host's policy file can say auditd is off" "PASS audit: auditd is off by policy" "$out"
  out=$(LIVE_STATE_POLICY="$T/policy-base.env" PATH="$T/nobin:$BASEPATH" bash "$LS" --only audit 2>&1)
  expect "missing auditctl fails when the policy file says auditd is on" "FAIL audit: auditctl is not installed" "$out"
fi

# A fake auditctl whose loaded rules are written in auditctl's own form.
cat >"$T/rules.disk" <<'R'
-a always,exit -F arch=b64 -S rename -S unlink -F auid>=1000 -F auid!=unset -F key=delete
-a always,exit -F path=/usr/bin/sudo -F perm=x -F auid>=1000 -F auid!=unset -F key=privileged
-a always,exit -F arch=b64 -S execve -C euid!=uid -F auid!=unset -F key=user_emulation
-w /etc/sudoers.d/ -p wa -k scope
-e 2
R
cat >"$T/loaded.ok" <<'R'
-a always,exit -F arch=b64 -S unlink,rename -F auid>=1000 -F auid!=-1 -F key=delete
-a always,exit -S all -F path=/usr/bin/sudo -F perm=x -F auid>=1000 -F auid!=-1 -F key=privileged
-a always,exit -F arch=b64 -S execve -C uid!=euid -F auid!=-1 -F key=user_emulation
-w /etc/sudoers.d -p wa -k scope
R
head -2 "$T/loaded.ok" >"$T/loaded.short"
# shellcheck disable=SC2016  # the fake expands its variables when it runs
printf '#!/bin/sh\ncase "$1" in -s) echo "enabled ${ENABLED:-2}";; -l) cat "$LOADED"; [ "${FAIL_L:-0}" = 1 ] && exit 1;; esac\nexit 0\n' >"$T/bin/auditctl"
printf '#!/bin/sh\necho "No change"\n' >"$T/bin/augenrules"
chmod +x "$T/bin/auditctl" "$T/bin/augenrules"
run_audit() { LOADED=$1 FAIL_L=${2:-0} LIVE_STATE_AUDIT_RULES="$T/rules.disk" PATH="$T/bin:$PATH" bash "$LS" --only audit 2>&1; }
expect "loaded rules equal to the disk rules after normalising pass" "PASS audit: the 4 loaded rules are the 4" "$(run_audit "$T/loaded.ok")"
expect "a rule on disk that is not loaded fails, though counts are not compared" "FAIL audit:.*not loaded" "$(run_audit "$T/loaded.short")"
expect "auditctl -l failing fails" "FAIL audit: auditctl -l failed" "$(run_audit "$T/loaded.ok" 1)"
expect "an unlocked set fails when the CIS L2 rules are expected" "FAIL audit: the CIS L2 audit rules are on" \
  "$(ENABLED=1 run_audit "$T/loaded.ok")"
expect "an unlocked base set passes, and says so, when the policy turns the CIS L2 rules off" "PASS audit: the base set" \
  "$(ENABLED=1 LIVE_STATE_POLICY="$T/policy-base.env" run_audit "$T/loaded.ok")"
expect "auditing switched off fails even for the base set" "FAIL audit: auditing is not enabled" \
  "$(ENABLED=0 LIVE_STATE_POLICY="$T/policy-base.env" run_audit "$T/loaded.ok")"
out=$(LOADED="$T/loaded.ok" LIVE_STATE_PYTHON=false LIVE_STATE_AUDIT_RULES="$T/rules.disk" PATH="$T/bin:$PATH" bash "$LS" --only audit 2>&1)
expect "a broken Python fails the audit comparison" "FAIL audit: could not compare" "$out"

# Sysctl: a key the kernel does not show is unverified, and fails.
mkdir -p "$T/sysctl.d" "$T/proc/kernel"
printf 'kernel.present = 1\nkernel.absent = 1\n' >"$T/sysctl.d/90-test.conf"
echo 1 >"$T/proc/kernel/present"
run_sysctl() { LIVE_STATE_SYSCTL_DIRS="$T/sysctl.d" LIVE_STATE_PROC_SYS="$T/proc" bash "$LS" --only sysctl "$@" 2>&1; }
expect "a sysctl the kernel does not show fails as unverified" "FAIL sysctl: unverified: kernel.absent" "$(run_sysctl)"
expect "an unverified sysctl named by --unverified-ok passes" "PASS sysctl: 1 settings match" "$(run_sysctl --unverified-ok kernel.absent)"
if [[ $(id -u) != 0 ]]; then
  printf 'kernel.present = 1\n' >"$T/sysctl.d/90-test.conf"; chmod 000 "$T/proc/kernel/present"
  expect "an unreadable sysctl fails as unverified" "FAIL sysctl: unverified: kernel.present" "$(run_sysctl)"
  chmod 644 "$T/proc/kernel/present"
fi
expect "a broken Python fails the sysctl check" "FAIL sysctl: could not evaluate" \
  "$(LIVE_STATE_PYTHON=false LIVE_STATE_SYSCTL_DIRS="$T/sysctl.d" LIVE_STATE_PROC_SYS="$T/proc" bash "$LS" --only sysctl 2>&1)"
printf '#!/bin/sh\necho garbage\n' >"$T/bin/py-garbage"; chmod +x "$T/bin/py-garbage"
expect "unparseable output from the sysctl check fails" "FAIL sysctl: could not evaluate" \
  "$(LIVE_STATE_PYTHON="$T/bin/py-garbage" LIVE_STATE_SYSCTL_DIRS="$T/sysctl.d" LIVE_STATE_PROC_SYS="$T/proc" bash "$LS" --only sysctl 2>&1)"
expect "no sysctl files at all fails" "FAIL sysctl: could not evaluate" \
  "$(LIVE_STATE_SYSCTL_DIRS="$T/empty" LIVE_STATE_PROC_SYS="$T/proc" bash "$LS" --only sysctl 2>&1)"

# sshd: a failing sshd -T, and a Match block that relaxes the policy for deploy.
cat >"$T/bin/sshd" <<'S'
#!/bin/sh
[ "${SSHD_FAIL:-0}" = 1 ] && { echo "sshd: bad config" >&2; exit 255; }
pw=no; case "$*" in *user=deploy*) pw=$DEPLOY_PW;; esac
cat <<C
permitrootlogin no
passwordauthentication $pw
permitemptypasswords no
kbdinteractiveauthentication no
hostbasedauthentication no
ignorerhosts yes
x11forwarding no
disableforwarding yes
gssapiauthentication no
kerberosauthentication no
usepam yes
pubkeyauthentication yes
maxauthtries 3
maxsessions 2
logingracetime 30
clientaliveinterval 300
clientalivecountmax 3
loglevel VERBOSE
allowusers deploy admin
banner /etc/issue.net
ciphers aes256-gcm@openssh.com
macs hmac-sha2-512-etm@openssh.com
kexalgorithms ${KEX-sntrup761x25519-sha512@openssh.com,curve25519-sha256@libssh.org}
C
S
chmod +x "$T/bin/sshd"
mkdir -p "$T/sshd_config.d"; export LIVE_STATE_SSHD_DROPINS="$T/sshd_config.d"
expect "the scaffold's policy in every context passes" "PASS sshd" "$(DEPLOY_PW=no PATH="$T/bin:$PATH" bash "$LS" --only sshd 2>&1)"
printf 'PermitRootLogin yes\nPasswordAuthentication yes\n' >"$T/sshd_config.d/99-ctrl.conf"
expect "an inert drop-in that would allow root logins fails" "FAIL sshd: drop-ins that would allow root or password logins" \
  "$(DEPLOY_PW=no PATH="$T/bin:$PATH" bash "$LS" --only sshd 2>&1)"
rm "$T/sshd_config.d/99-ctrl.conf"
expect "a Match block allowing passwords for deploy fails" "FAIL sshd: as deploy: passwordauthentication=yes" \
  "$(DEPLOY_PW=yes PATH="$T/bin:$PATH" bash "$LS" --only sshd 2>&1)"
expect "an ML-KEM hybrid first passes" "PASS sshd" \
  "$(KEX=mlkem768x25519-sha256,sntrup761x25519-sha512@openssh.com DEPLOY_PW=no PATH="$T/bin:$PATH" bash "$LS" --only sshd 2>&1)"
expect "a classical key exchange first fails" "FAIL sshd: no Match context: kexalgorithms does not start with a post-quantum hybrid (first: curve25519-sha256)" \
  "$(KEX=curve25519-sha256,sntrup761x25519-sha512@openssh.com DEPLOY_PW=no PATH="$T/bin:$PATH" bash "$LS" --only sshd 2>&1)"
expect "no key exchange list at all fails" "FAIL sshd: no Match context: kexalgorithms does not start with a post-quantum hybrid (first: none)" \
  "$(KEX='' DEPLOY_PW=no PATH="$T/bin:$PATH" bash "$LS" --only sshd 2>&1)"
expect "a failing sshd -T fails" "FAIL sshd: sshd -T failed" "$(SSHD_FAIL=1 PATH="$T/bin:$PATH" bash "$LS" --only sshd 2>&1)"

# cron's jobs. The fake journal holds one job that journald could not assign
# to a unit, so a search by unit (-u) does not find it.
cat >"$T/common-auth" <<'P'
auth requisite pam_faillock.so preauth
auth [success=1 default=ignore] pam_unix.so
auth [default=die] pam_faillock.so authfail
auth required pam_permit.so
P
cat >"$T/bin/journalctl" <<'J'
#!/bin/sh
case "$*" in
  *"Failure setting"*) [ -z "${SETCRED:-}" ] || echo "CRON[7]: pam_unix(cron:session): Failure setting user credentials" ;;
  *" -u "*) ;;
  *"-t CRON"*) [ -z "${JOB:-}" ] || echo "CRON[7]: (root) CMD (true)" ;;
esac
J
printf '#!/bin/sh\n[ -z "${CRON_DOWN:-}" ]\n' >"$T/bin/systemctl"
chmod +x "$T/bin/journalctl" "$T/bin/systemctl"
run_pam() { # seconds since the start
  echo "$1.52 99.10" >"$T/uptime"
  LIVE_STATE_COMMON_AUTH="$T/common-auth" LIVE_STATE_UPTIME="$T/uptime" PATH="$T/bin:$PATH" bash "$LS" --only pam 2>&1
}
expect "a job without a unit in the journal counts" "PASS pam-cron: cron started 1 job" "$(JOB=1 run_pam 90000)"
expect "no job soon after a start passes" "PASS pam-cron: cron is running and has started no job yet: the server started 4 minute" "$(run_pam 240)"
expect "no job on a server that has run for hours fails" "FAIL pam-cron: cron started 0 job" "$(run_pam 7200)"
expect "no job soon after a start fails when cron is not running" "FAIL pam-cron: cron started 0 job" "$(CRON_DOWN=1 run_pam 240)"
expect "a credential failure soon after a start fails" "FAIL pam-cron" "$(SETCRED=1 run_pam 240)"
expect "a credential failure fails although a job ran" "FAIL pam-cron" "$(SETCRED=1 JOB=1 run_pam 90000)"
echo unreadable >"$T/uptime.bad"
expect "no job and an unreadable time since the start fails" "FAIL pam-cron" \
  "$(LIVE_STATE_COMMON_AUTH="$T/common-auth" LIVE_STATE_UPTIME="$T/uptime.bad" PATH="$T/bin:$PATH" bash "$LS" --only pam 2>&1)"
exit "$bad"
