#!/usr/bin/env bash
# build.sh: harden a fresh drill box with this scaffold, as provision.sh's
# host stages do on a new server and as `make cis-scan` does on a Lima VM.
#
#   scripts/drillbox/build.sh BOX_JSON OUT_DIR [--trim-apply] [--drill-marker]
#
# BOX_JSON is what `drillbox up` printed: a fresh Ubuntu 24.04 server that
# root reaches with the run's key. The stages: the working tree (as git sees
# it) and a throwaway inventory go to the box; the pinned Ansible toolchain;
# image verification in full mode (the new host keys are read over the old
# key's session and pinned in the run's known_hosts); bootstrap; the first
# site play (with the one reboot a fresh 24.04 image's SSH socket switch can
# ask for); and a reboot, after which kernel arguments, audit rules and mounts
# are in force. The plays run on the box with -c local, detached from the SSH
# session.
#
# The access settings are the scaffold's defaults: restricted mode, the release
# tree and signed deploys. The inventory sets only the keys and the repo address.
# The throwaway inventory names no production endpoint: no notify, dead-man,
# log export or backup settings, and new deploy and admin keys (admin's is the
# run's key). --drill-marker also sets vps_drill_box, which blocks container
# egress (docs/09); leave it off when the containment suite runs next, whose
# egress probes would otherwise pass for the wrong reason.
#
# Each stage's output is in OUT_DIR/<stage>.log, and OUT_DIR/stages.tsv
# records each stage's name, result and seconds. Exit status: 0 when the box
# is built, 2 when a stage failed.
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
BOX_JSON=${1:?usage: build.sh BOX_JSON OUT_DIR [--trim-apply] [--drill-marker]}
OUT=${2:?usage: build.sh BOX_JSON OUT_DIR [--trim-apply] [--drill-marker]}
shift 2
TRIM_APPLY=false DRILL_MARKER=0
for a in "$@"; do
  case $a in
    --trim-apply) TRIM_APPLY=true ;;
    --drill-marker) DRILL_MARKER=1 ;;
    *) echo "build.sh: unknown option $a" >&2; exit 2 ;;
  esac
done
# shellcheck source=scripts/drillbox/lib.sh
source "$HERE/lib.sh"
BOX_AS="root"
mkdir -p "$OUT"
WORK=$(mktemp -d "${TMPDIR:-/tmp}/drillbox-build.XXXXXX")
trap 'rm -rf "$WORK"' EXIT
log() { printf '%s drillbox build: %s\n' "$(date +%H:%M:%S)" "$*" | tee -a "$OUT/build.log" >&2; }
: >"$OUT/stages.tsv"
# stage NAME CMD... runs one stage, records it, and stops the build on failure.
stage() {
  local name=$1 start=$SECONDS rc=0
  shift
  log "$name"
  "$@" >>"$OUT/$name.log" 2>&1 || rc=$?
  printf '%s\t%s\t%d\n' "$name" "$([[ $rc == 0 ]] && echo pass || echo fail)" $((SECONDS - start)) >>"$OUT/stages.tsv"
  [[ $rc == 0 ]] || { log "$name failed (exit $rc): see $OUT/$name.log"; exit 2; }
}
# Check the run files before packaging the tree or contacting the box.
build_inputs() {
  box_load "$BOX_JSON" || return 1
  ADMIN_PUBLIC_KEY=$(box_admin_public_key)
}
stage inputs build_inputs

APPLY=/root/vps-base-template/scripts/cis/vm-apply.sh
# play NAME ARGS... runs ansible/NAME.yml on the box; each argument is quoted
# for the box's shell, so JSON extra-vars arrive whole.
play() {
  local name=$1
  shift
  local args=""
  # printf with no arguments would still print one empty, quoted argument.
  [[ $# == 0 ]] || args=$(printf '%q ' "$@")
  box_job "$name" "$OUT/$name.log" "bash $APPLY play $name $args"
}

# The working tree as git sees it, as cis-scan.sh copies it.
git -C "$REPO" ls-files -z --cached --others --exclude-standard \
  | (cd "$REPO" && COPYFILE_DISABLE=1 tar --null -T - -czf "$WORK/scaffold.tgz")
ssh-keygen -q -t ed25519 -N '' -C "drill-$BOX_RUN-deploy" -f "$WORK/deploy"
{
  echo "# Throwaway settings for the drill box $BOX_RUN; nothing here reaches a server that serves."
  echo "deploy_user_public_key: \"$(cat "$WORK/deploy.pub")\""
  echo "deploy_admin_public_key: \"$ADMIN_PUBLIC_KEY\""
  # The release tree is the default and needs the server repo's address. A
  # drill box has no server repo, so this one names none that exists; nothing
  # fetches it, because no deploy runs on the box.
  echo "deploy_repo_url: \"git@github.com:backbar-dev/drill-box-no-such-repo.git\""
  # A Lima VM standing in for a drill box keeps Lima's own user (box.json's
  # extra_users), as make cis-scan does.
  echo "ssh_allow_users: \"deploy admin${BOX_EXTRA_USERS:+ $BOX_EXTRA_USERS}\""
  cat <<'EOF'
common_run_safe_upgrade: true
baseline_cis_l2_audit_rules: true
notify_deadman_accept_none: true
notify_alerts_accept_none: true
log_export_accept_none: true
backup_timers_enabled: false
EOF
  echo "trim_apply: $TRIM_APPLY"
  if [[ $DRILL_MARKER == 1 ]]; then echo "vps_drill_box: true"; echo "deploy_branch: drill/$BOX_RUN"; fi
} >"$WORK/vars.yml"

copy_in() {
  # Called from stage, where set -e does not apply, so each step says so.
  box_wait_ssh 300 || return 1
  box_put "$WORK/scaffold.tgz" /root/scaffold.tgz || return 1
  box_put "$WORK/vars.yml" /root/cis-scan-vars.yml || return 1
  # The box says what it is, for anyone who signs in to it.
  box_root "set -e; rm -rf /root/vps-base-template; install -d -m 0700 /root/vps-base-template
    tar --warning=no-unknown-keyword --no-same-owner -xzf /root/scaffold.tgz -C /root/vps-base-template; rm -f /root/scaffold.tgz
    printf 'Backbar drill box %s: disposable, deleted by drillbox down or reap by %s.\n' $(printf '%q' "$BOX_RUN") $(printf '%q' "$BOX_EXPIRES_AT") >/etc/backbar-drillbox"
}
stage copy-in copy_in
stage toolchain box_job toolchain "$OUT/toolchain.log" "bash $APPLY toolchain"

# Image verification upgrades every package, reinstalls them from the archive
# and makes new host keys. A finding is recorded, not a stop: a drill box's
# image is the provider's, and the report goes with the drill's results.
verify_image() {
  local users=[]
  [[ -z $BOX_EXTRA_USERS ]] || users=$(python3 -I -c 'import json,sys;print(json.dumps(sys.argv[1].split(),separators=(",",":")))' "$BOX_EXTRA_USERS")
  play image-verify -e image_verify_mode=full -e image_verify_findings_reviewed=true \
    -e "$(printf '{"image_verify_expected_users": %s}' "$users")" || return $?
  box_root 'cat /var/lib/vps-image-verify/report.txt' >"$OUT/image-verify-report.txt" || true
  box_pin_new_host_keys /var/lib/vps-image-verify/new-host-keys.pub
}
# A Lima VM standing in for a drill box may skip it (box.json's
# skip_image_verify): on 2026-12-07 the full reinstall left a Lima VM's
# root file system answering every exec with an I/O error, under memory
# pressure on the laptop. The box is then upgraded instead, as make
# cis-scan does without --image-verify. A cloud box always runs it.
if [[ ${BOX_SKIP_IMAGE_VERIFY:-} == True || ${BOX_SKIP_IMAGE_VERIFY:-} == true ]]; then
  log "image verification skipped (box.json: skip_image_verify); upgrading instead"
  printf 'image-verify\tskip\t0\n' >>"$OUT/stages.tsv"
  stage upgrade box_job upgrade "$OUT/upgrade.log" 'export DEBIAN_FRONTEND=noninteractive; apt-get update -qq && apt-get full-upgrade -y -qq'
else
  stage image-verify verify_image
fi
# On arm64 (cax11), zram lives in linux-modules-extra, which a cloud image may
# not install; every kernel gets its extra modules before each reboot.
modules() {
  # shellcheck disable=SC2016  # expands on the box
  box_root '[ "$(uname -m)" = aarch64 ] || exit 0; export DEBIAN_FRONTEND=noninteractive
    for v in /boot/vmlinuz-*; do k=${v#/boot/vmlinuz-}; dpkg -s "linux-modules-extra-$k" >/dev/null 2>&1 || apt-get install -y -qq "linux-modules-extra-$k"; done'
}
stage modules-1 modules
stage reboot-identity box_reboot
stage bootstrap play bootstrap
# The release tree copies the read-only deploy key the way provision.sh makes
# it after bootstrap. This one is a throwaway that GitHub has never seen.
make_release_key() {
  box_root 'set -e; install -d -m 0700 -o deploy -g deploy /home/deploy/.ssh
    [ -f /home/deploy/.ssh/github-deploy ] || ssh-keygen -q -t ed25519 -N "" -C drill-box -f /home/deploy/.ssh/github-deploy
    chown deploy:deploy /home/deploy/.ssh/github-deploy /home/deploy/.ssh/github-deploy.pub'
}
stage release-key make_release_key
# Bootstrap has made admin with the run's key; from here the box is reached
# as admin, with sudo, as the servers are.
# shellcheck disable=SC2034  # read by lib.sh
BOX_AS="admin"
stage admin-login box_wait_ssh 120
first_run() {
  if play site-first-run; then return 0; fi
  if grep -q 'SSH-SOCKET-REBOOT-NEEDED' "$OUT/site-first-run.log"; then
    log "site-first-run asked for a reboot after the SSH socket switch; rebooting and running it again"
    modules && box_reboot && play site-first-run
  else
    return 1
  fi
}
stage site-first-run first_run
stage modules-2 modules
stage reboot-final box_reboot
# shellcheck disable=SC2016  # expands on the box
box_root 'uname -r; uname -m; . /etc/os-release; echo "$PRETTY_NAME"' >"$OUT/box-facts.txt" 2>/dev/null || true
log "the drill box $BOX_RUN is built and hardened; reach it with: ssh -F $BOX_SSH_CONFIG -l admin $BOX_SSH_HOST"
