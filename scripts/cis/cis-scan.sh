#!/usr/bin/env bash
# cis-scan.sh: build a fresh Ubuntu 24.04 VM, apply this scaffold, scan it with
# the pinned CIS content and compare every rule with the expected results.
# Two scorers run: OpenSCAP with ComplianceAsCode (CIS v1.0.0, the score of
# record, compared with ansible/cis/expected-results.tsv) and Ansible
# Lockdown's audit run by syver (CIS v2.0.0, compared with
# ansible/cis/expected-results-v2.tsv).
# `make cis-scan` runs it. docs/06, "Checking a hardening change", says when.
#
#   scripts/cis/cis-scan.sh [--keep] [--update-expected] [--no-v2] [--trim-apply]
#                           [--image-verify] [--build-only]
#
#   --keep             leave the VM running afterwards (it is deleted otherwise)
#   --update-expected  rewrite ansible/cis/expected-results.tsv (and -v2.tsv)
#                      from this scan for this architecture, keeping the notes
#   --no-v2            skip the CIS v2.0.0 scorer
#   --trim-apply       build with trim_apply: true, as provision.sh does
#   --image-verify     run image-verify.yml in full mode on the stock image
#                      before bootstrap, as provision.sh does on a new server
#   --build-only       build and harden the VM, then stop before the scan and
#                      leave it running (scripts/containment/run.sh uses it)
#
# Needs Lima (limactl) and python3. The VM has one vCPU and 2 GiB, like the
# smallest server, and nothing from this machine is mounted into it: the
# working tree is copied in, and the plays run inside the VM with -c local,
# using the same checksum-pinned Ansible and collections as a server's
# host-apply. The deploy and admin keys are generated for this run and thrown
# away. Exit status: 0 when every rule matches, 1 when any differs, 2 when the
# run itself failed.
set -euo pipefail

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
KEEP=0 UPDATE=0 V2=1 TRIM_APPLY=false IMAGE_VERIFY=0 BUILD_ONLY=0
for a in "$@"; do
  case $a in
    --keep) KEEP=1 ;;
    --update-expected) UPDATE=1 ;;
    --no-v2) V2=0 ;;
    --trim-apply) TRIM_APPLY=true ;;
    --image-verify) IMAGE_VERIFY=1 ;;
    --build-only) BUILD_ONLY=1 KEEP=1 ;;
    -h|--help) sed -n '2,29p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "cis-scan: unknown option $a" >&2; exit 2 ;;
  esac
done
for c in limactl python3 ssh-keygen git tar curl; do
  command -v "$c" >/dev/null || { echo "cis-scan: needs $c" >&2; exit 2; }
done

VM=${CIS_SCAN_VM:-cis-scan-$(date +%H%M%S)}
OUT=${CIS_SCAN_OUT:-$REPO/reports/cis-scan-$(date +%Y%m%d-%H%M%S)}
WORK=$(mktemp -d "${TMPDIR:-/tmp}/cis-scan.XXXXXX")
mkdir -p "$OUT"
log() { printf '%s cis-scan: %s\n' "$(date +%H:%M:%S)" "$*" | tee -a "$OUT/cis-scan.log" >&2; }
# shellcheck disable=SC2329  # called by the EXIT trap
cleanup() {
  rc=$?
  rm -rf "$WORK"
  if [[ $KEEP == 0 ]] && limactl list -q 2>/dev/null | grep -qx "$VM"; then
    limactl delete -f "$VM" >/dev/null 2>&1 && log "deleted the VM $VM"
  fi
  exit "$rc"
}
trap cleanup EXIT
guest() { limactl shell --workdir / "$VM" sudo "$@"; }
step() { local name=$1; shift; log "$name"; "$@" >>"$OUT/$name.log" 2>&1 || { log "$name failed: see $OUT/$name.log"; exit 2; }; }

log "creating the VM $VM (results in $OUT)"
step create limactl create --tty=false --name "$VM" "$REPO/scripts/cis/lima.yaml"
step start limactl start "$VM"
ARCH=$(guest uname -m)

# The working tree as git sees it, uncommitted changes included, so a change
# can be scanned before it is committed. Ignored files are left out, and so
# are macOS's AppleDouble (._*) files (COPYFILE_DISABLE). The guest unpacks it
# as root-owned files: kept as this machine's uid, they would be files owned
# by no user on the VM, which the CIS sweep no_files_unowned_by_user reports.
git -C "$REPO" ls-files -z --cached --others --exclude-standard \
  | (cd "$REPO" && COPYFILE_DISABLE=1 tar --null -T - -czf "$WORK/scaffold.tgz")
ssh-keygen -q -t ed25519 -N '' -C cis-scan-deploy -f "$WORK/deploy"
ssh-keygen -q -t ed25519 -N '' -C cis-scan-admin -f "$WORK/admin"
cat >"$WORK/vars.yml" <<EOF
# Throwaway settings for a cis-scan VM; nothing here reaches a server.
deploy_user_public_key: "$(cat "$WORK/deploy.pub")"
deploy_admin_public_key: "$(cat "$WORK/admin.pub")"
# Lima's own user stays able to sign in, as CI's runner user does.
ssh_allow_users: "deploy admin lima"
common_run_safe_upgrade: true
baseline_cis_l2_audit_rules: true
deploy_release_tree: false
deploy_verify_signature: false
deploy_access_exceptions:
  - name: checkout-layout
    reason: "A throwaway scan VM with no server repo to build a release tree from."
  - name: unsigned-deploy
    reason: "A throwaway scan VM with no signed history to verify."
notify_deadman_accept_none: true
notify_alerts_accept_none: true
log_export_accept_none: true
trim_apply: $TRIM_APPLY
EOF
limactl copy "$WORK/scaffold.tgz" "$WORK/vars.yml" "$VM:/tmp/" >/dev/null
guest bash -c 'set -e; rm -rf /root/vps-base-template; mkdir -m 0700 /root/vps-base-template
  tar --warning=no-unknown-keyword --no-same-owner -xzf /tmp/scaffold.tgz -C /root/vps-base-template; install -m 0600 /tmp/vars.yml /root/cis-scan-vars.yml
  rm -f /tmp/scaffold.tgz /tmp/vars.yml'

# Bring the image up to date first, as a provider's image would be, and boot
# the new kernel. Lima's arm64 image keeps zram in linux-modules-extra, which
# it does not install; every kernel on the VM gets its extra modules, before
# each reboot, because the play's own upgrade can bring a newer kernel. With
# --image-verify, the verification does the upgrade, from the stock image,
# as it does on a new server; Lima's own user and guest agent are findings
# by design, and the report is kept with the results.
if [[ $IMAGE_VERIFY == 1 ]]; then
  step toolchain guest bash /root/vps-base-template/scripts/cis/vm-apply.sh toolchain
  step image-verify guest bash /root/vps-base-template/scripts/cis/vm-apply.sh play image-verify \
    -e image_verify_mode=full -e '{"image_verify_expected_users": ["lima"]}' -e image_verify_findings_reviewed=true
  # The server now has new host keys. Lima pins the first key it saw and
  # refuses a changed one, so its pin is cleared and it learns the new key on
  # the restart below; on a real server the play pins the new key itself.
  rm -f "$HOME/.lima/$VM/ssh.known_hosts"
  step reboot-identity limactl restart "$VM"
  guest cat /var/lib/vps-image-verify/report.txt >"$OUT/image-verify-report.txt"
else
  step upgrade guest bash -c 'export DEBIAN_FRONTEND=noninteractive; apt-get update -qq && apt-get full-upgrade -y -qq'
fi
modules() {
  [[ $ARCH == aarch64 ]] || return 0
  # shellcheck disable=SC2016  # expands in the guest
  step "modules-$1" guest bash -c 'export DEBIAN_FRONTEND=noninteractive
    for v in /boot/vmlinuz-*; do k=${v#/boot/vmlinuz-}; dpkg -s "linux-modules-extra-$k" >/dev/null 2>&1 || apt-get install -y -qq "linux-modules-extra-$k"; done'
}
step reboot-1 limactl restart "$VM"
modules 1
[[ $IMAGE_VERIFY == 1 ]] || step toolchain guest bash /root/vps-base-template/scripts/cis/vm-apply.sh toolchain
step bootstrap guest bash /root/vps-base-template/scripts/cis/vm-apply.sh play bootstrap
# On a fresh 24.04 image the SSH socket switch can find that systemd has
# dropped the socket-started sshd; the play then stops and asks for a reboot
# (roles/ssh-hardening/tasks/socket-activation.yml). Do what it asks, once.
if ! guest bash /root/vps-base-template/scripts/cis/vm-apply.sh play site-first-run >>"$OUT/site-first-run.log" 2>&1; then
  if grep -q 'SSH-SOCKET-REBOOT-NEEDED' "$OUT/site-first-run.log"; then
    log "site-first-run asked for a reboot after the SSH socket switch; rebooting and running it again"
    modules 2
    step reboot-ssh limactl restart "$VM"
    step site-first-run-2 guest bash /root/vps-base-template/scripts/cis/vm-apply.sh play site-first-run
  else
    log "site-first-run failed: see $OUT/site-first-run.log"; exit 2
  fi
fi
# Kernel arguments, the immutable audit rules and the tmpfs mounts take
# effect only from the next boot, as on a new server.
modules 3
step reboot-2 limactl restart "$VM"
if [[ $BUILD_ONLY == 1 ]]; then
  log "the VM $VM is built and hardened (--build-only): limactl shell $VM; limactl delete -f $VM when done"
  exit 0
fi
step scan guest bash /root/vps-base-template/scripts/cis/vm-apply.sh scan
for f in results.xml report.html openscap-source.json; do limactl copy "$VM:/home/lima/$f" "$OUT/$f" >/dev/null; done

# What is in force, not only what the files say: loaded audit rules, the
# running kernel's sysctls, sshd -T, the PAM stack (with a throwaway user
# that signs in, locks and unlocks) and AppArmor (scripts/cis/live-state.sh).
log "live-state checks"
live=0
guest bash -s -- --pam-probe <"$REPO/scripts/cis/live-state.sh" | tee "$OUT/live-state.txt" || live=1

# Sign in over SSH with the run's own keys, as the servers' two accounts do:
# admin's sudo, and deploy's sudo to the deploy wrapper (a sudo refusal would
# say "sudo:").
# These cover the SSH and sudo PAM stacks after every hardening change.
login_check() {
  local user=$1 cmd=$2 out rc=0
  # A fresh connection every time: Lima's ssh.config multiplexes over one
  # master connection as Lima's own user, which would skip the sign-in.
  out=$(ssh -F "$HOME/.lima/$VM/ssh.config" -o ControlMaster=no -o ControlPath=none -o LogLevel=ERROR \
        -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=30 \
        -i "$WORK/$user" -l "$user" "lima-$VM" "$cmd" 2>&1) || rc=$?
  # The first line is the account the session runs as, so a connection that
  # signed in as anyone else cannot pass.
  if [[ $(head -1 <<<"$out") != "$user" ]]; then
    echo "FAIL ssh-$user: the session did not run as $user (rc=$rc: $(head -c 300 <<<"$out" | tr '\n' ' '))"; live=1
  elif [[ $user == admin && $rc == 0 ]] || [[ $user == deploy && $rc != 255 && $out != *"sudo:"* ]]; then
    echo "PASS ssh-$user: a key login works and sudo runs ($cmd)"
  else
    echo "FAIL ssh-$user: rc=$rc: $(head -c 300 <<<"$out" | tr '\n' ' ')"; live=1
  fi
}
login_check admin 'id -un && sudo -n true' | tee -a "$OUT/live-state.txt"
# The wrapper waits for apt and for a server repo the VM does not have, so it
# is stopped after 20 seconds; reaching it is what the check needs.
login_check deploy 'id -un; timeout 20 sudo -n /usr/local/sbin/vps-deploy' | tee -a "$OUT/live-state.txt"
# A real authentication test, possible only on a throwaway VM: SSH offers no
# password method to admin, and root is refused even with a key that root's
# own authorized_keys accepts (added for the test and removed after it).
auth_check() {
  local out rc=0
  out=$(ssh -F "$HOME/.lima/$VM/ssh.config" -o ControlMaster=no -o ControlPath=none -o LogLevel=ERROR \
        -o IdentitiesOnly=yes -o PubkeyAuthentication=no \
        -o PreferredAuthentications=password,keyboard-interactive -o NumberOfPasswordPrompts=0 \
        -o ConnectTimeout=30 -l admin "lima-$VM" true </dev/null 2>&1) || rc=$?
  if [[ $rc != 0 && $out == *"Permission denied (publickey)"* ]]; then
    echo "PASS ssh-password: SSH refuses a password and offers only public keys"
  else
    echo "FAIL ssh-password: rc=$rc: $(head -c 300 <<<"$out" | tr '\n' ' ')"
  fi
  rc=0
  # shellcheck disable=SC2016  # expands in the guest
  guest bash -c 'install -d -m 0700 /root/.ssh; cp -a /root/.ssh/authorized_keys /root/.ssh/authorized_keys.cis-scan 2>/dev/null; cat >>/root/.ssh/authorized_keys' <"$WORK/admin.pub"
  out=$(ssh -F "$HOME/.lima/$VM/ssh.config" -o ControlMaster=no -o ControlPath=none -o LogLevel=ERROR \
        -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=30 -i "$WORK/admin" -l root "lima-$VM" true 2>&1) || rc=$?
  guest bash -c 'if [ -e /root/.ssh/authorized_keys.cis-scan ]; then mv /root/.ssh/authorized_keys.cis-scan /root/.ssh/authorized_keys; else rm -f /root/.ssh/authorized_keys; fi'
  if [[ $rc != 0 && $out == *"Permission denied"* ]]; then
    echo "PASS ssh-root: SSH refuses root, even with a key root's authorized_keys accepts"
  else
    echo "FAIL ssh-root: rc=$rc: $(head -c 300 <<<"$out" | tr '\n' ' ')"
  fi
}
auth_check | tee -a "$OUT/live-state.txt"

# Containers and the host (docs/08, "Host firewall"): from a container on the
# default bridge and one on a compose-style network, the host's SSH is
# refused; a port the host publishes (443, as Caddy does) answers; DNS and
# allowlisted egress work through the gateway, and a port outside the egress
# allowlist does not. Throwaway containers, removed afterwards.
# shellcheck disable=SC2016  # expands in the guest
guest bash -c '
  set -u; img=busybox:1.37.0
  docker pull -q "$img" >/dev/null 2>&1 || { echo "FAIL container-host: could not pull $img"; exit 0; }
  host=$(ip -4 -o route get 1.1.1.1 | sed -n "s/.* src \([0-9.]*\).*/\1/p")
  gw=$(docker network inspect bridge -f "{{(index .IPAM.Config 0).Gateway}}")
  docker network create cis-scan-net >/dev/null
  docker run -d --rm --name cis-scan-pub -p 443:443 "$img" httpd -f -p 443 >/dev/null
  t() { docker run --rm --network "$1" "$img" sh -c "$2" >/dev/null 2>&1 && echo yes || echo no; }
  ssh_gw=$(t bridge "nc -z -w3 $gw 22"); ssh_host=$(t cis-scan-net "nc -z -w3 $host 22")
  pub=$(t cis-scan-net "nc -z -w3 $host 443"); dns=$(t cis-scan-net "nslookup -timeout=3 ubuntu.com")
  egress=$(t bridge "nc -z -w5 github.com 443"); odd=$(t bridge "nc -z -w5 github.com 22")
  docker rm -f cis-scan-pub >/dev/null 2>&1; docker network rm cis-scan-net >/dev/null 2>&1
  d="ssh-via-gateway=$ssh_gw ssh-via-host=$ssh_host published-443=$pub dns=$dns egress-443=$egress egress-ssh=$odd"
  if [ "$ssh_gw/$ssh_host/$pub/$dns/$egress/$odd" = "no/no/yes/yes/yes/no" ]; then
    echo "PASS container-host: containers cannot reach the host'"'"'s SSH; published ports, DNS and allowlisted egress work ($d)"
  else echo "FAIL container-host: $d"; fi' | tee -a "$OUT/live-state.txt"
grep -qE '^FAIL (ssh-|auth|container-host)' "$OUT/live-state.txt" && live=1

log "comparing with ansible/cis/expected-results.tsv ($ARCH)"
python3 -I "$REPO/scripts/cis/cis-results.py" summary "$OUT/results.xml" | tee "$OUT/summary.txt"
if [[ $UPDATE == 1 ]]; then
  python3 -I "$REPO/scripts/cis/cis-results.py" update "$OUT/results.xml" "$REPO/ansible/cis/expected-results.tsv" \
    --arch "$ARCH" --overrides "$REPO/ansible/cis/expected-lima.tsv"
fi
status=$live
python3 -I "$REPO/scripts/cis/cis-results.py" compare "$OUT/results.xml" "$REPO/ansible/cis/expected-results.tsv" \
  --arch "$ARCH" --overrides "$REPO/ansible/cis/expected-lima.tsv" | tee "$OUT/compare.txt" || status=1
# The second scorer: Ansible Lockdown's CIS v2.0.0 audit, run by syver, both
# pinned in ansible/cis/content.yml and fetched and checked on this machine
# (scripts/cis/lockdown-v2.sh); the VM never fetches them. The audit runs as
# root inside the throwaway VM only; it never runs on a production server.
if [[ $V2 == 1 ]]; then
  log "CIS v2.0.0 scan (Lockdown's audit, syver)"
  if bash "$REPO/scripts/cis/lockdown-v2.sh" fetch "$ARCH" "$WORK/v2" >>"$OUT/scan-v2.log" 2>&1 \
     && guest bash -c 'rm -rf /tmp/lockdown-v2 && mkdir -m 0700 /tmp/lockdown-v2' \
     && limactl copy "$WORK/v2/syver" "$WORK/v2/audit.tgz" "$WORK/v2/lockdown-vars.yml" "$VM:/tmp/" >/dev/null \
     && guest bash -c 'mv /tmp/syver /tmp/audit.tgz /tmp/lockdown-vars.yml /tmp/lockdown-v2/' \
     && guest bash -c "$(bash "$REPO/scripts/cis/lockdown-v2.sh" guest-run)" >>"$OUT/scan-v2.log" 2>&1; then
    guest cat /tmp/lockdown-v2/lockdown-v2.json >"$OUT/lockdown-v2.json"
    log "comparing with ansible/cis/expected-results-v2.tsv ($ARCH)"
    python3 -I "$REPO/scripts/cis/cis-results.py" summary "$OUT/lockdown-v2.json" | tee "$OUT/summary-v2.txt"
    if [[ $UPDATE == 1 ]]; then
      python3 -I "$REPO/scripts/cis/cis-results.py" update "$OUT/lockdown-v2.json" "$REPO/ansible/cis/expected-results-v2.tsv" \
        --arch "$ARCH" --overrides "$REPO/ansible/cis/expected-lima-v2.tsv"
    fi
    python3 -I "$REPO/scripts/cis/cis-results.py" compare "$OUT/lockdown-v2.json" "$REPO/ansible/cis/expected-results-v2.tsv" \
      --arch "$ARCH" --overrides "$REPO/ansible/cis/expected-lima-v2.tsv" | tee "$OUT/compare-v2.txt" || status=1
  else
    log "the CIS v2.0.0 scan failed: see $OUT/scan-v2.log"; status=1
  fi
fi
[[ $KEEP == 1 ]] && log "the VM $VM is still running: limactl shell $VM; limactl delete -f $VM when done"
exit "$status"
