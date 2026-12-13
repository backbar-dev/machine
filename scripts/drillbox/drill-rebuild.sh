#!/usr/bin/env bash
# drill-rebuild.sh: Backbar's drill programme on a disposable drill box
# (docs/maintainers/drill-boxes.md). Maintainer tooling: it develops the
# platform itself and never touches a server that serves. `make drill-rebuild`
# runs it.
#
#   scripts/drillbox/drill-rebuild.sh [--stages LIST] [--type T] [--location L]
#       [--ttl 3h] [--out DIR] [--keep] [--drill-marker] [--trim-apply]
#       [--gateway-image IMAGE | --gateway-src DIR]
#   scripts/drillbox/drill-rebuild.sh --soak-days N [--stages ...]
#   scripts/drillbox/drill-rebuild.sh --box BOX_JSON [--stages LIST]
#   scripts/drillbox/drill-rebuild.sh --list-stages
#
# The programme is a sequence of named stages, run singly or together
# (--stages provision,witness or --stages all, the default). Each stage ends
# pass, fail or skip in the report, with its reason:
#
#   1  provision         a fresh box, image verification, bootstrap, the
#                        first site play and a reboot (build.sh)
#   2  witness           from outside the box: SSH as admin works, root and
#                        passwords are refused, only SSH answers, the box is
#                        running with no failed unit
#   3  audit-live        the live-state checks (scripts/cis/live-state.sh)
#   3  audit-smoke       the post-provision smoke test, recorded only: a drill
#                        box has no stack deployed, so its stack checks fail
#   3  audit-cis         the pinned OpenSCAP scan, compared with
#                        ansible/cis/expected-results.tsv
#   3  containment       the containment suite (scripts/containment)
#   4  txn-change        changes to access revert by themselves: the access
#                        guard (docs/12) on a normal play, a bad sshd_config,
#                        a firewall rule denying 22, an emptied authorized_keys,
#                        a killed apply and a reboot while armed
#   5  interrupted-deploy  deploys cut off part-way recover by themselves
#                        (stub: #295 and #296)
#   6  blue-green        blue/green under continuous requests (stub: #295)
#   7  userns-remap      userns-remap on a clean install (stub: #315)
#   8  restore           destroy and restore the whole install from backup
#                        (stub: needs a throwaway backup target)
#   9  revoked-credentials  the restored gateway does not revive revoked
#                        credentials: the real gateway image with its restore
#                        guard, backed up, restored on the same host and after
#                        a rebuild with the exported ledger, through the
#                        scaffold's own scripts; -check-revocations must pass
#                        (revoked-credentials.sh; needs --gateway-image or
#                        --gateway-src)
#   10 soak              left alone for N days, then measured (--soak-days N);
#                        the first run records the start and keeps the box, a
#                        later run with --box --stages soak measures it
#
# Without --box, the run makes the box (drillbox up), and an EXIT trap
# deletes it (drillbox down) whatever happened, unless --keep or a soak.
# --box runs the stages on a box someone else made and will delete: a box
# kept earlier (name the stages, leaving out provision), or a Lima VM from
# lima-box.sh, for a dry run without a cloud account (provision then builds
# on the VM). Every credential in the run is made for the run and thrown away,
# and the only data is the suites' synthetic fixtures.
#
# --gateway-image names the gateway image stage 9 drills (a digest-pinned
# reference the box pulls); --gateway-src builds it on the box instead from
# the committed HEAD of a vps-scaffold-auth checkout.
#
# Results in DIR (default reports/drill-rebuild-<time>): report.json,
# report.md and each stage's log. Exit status: 0 when no stage failed, 1
# when a stage failed, 2 when the run itself could not go on.
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)

ALL_STAGES=(provision witness audit-live audit-smoke audit-cis containment txn-change
  interrupted-deploy blue-green userns-remap restore revoked-credentials soak)
# step NAME prints the stage's number in the programme (macOS's bash 3.2 has
# no associative arrays, so these are functions).
step() {
  case $1 in
    provision) echo 1 ;; witness) echo 2 ;; audit-live|audit-smoke|audit-cis|containment) echo 3 ;;
    txn-change) echo 4 ;; interrupted-deploy) echo 5 ;; blue-green) echo 6 ;; userns-remap) echo 7 ;;
    restore) echo 8 ;; revoked-credentials) echo 9 ;; soak) echo 10 ;; *) echo "" ;;
  esac
}
WANTED=" "
want() { WANTED="$WANTED$1 "; }
wanted() { [[ $WANTED == *" $1 "* ]]; }

TYPE="" LOCATION="" TTL=3h OUT="" KEEP=0 BOX_FILE="" BUILD_OPTS=() STAGES=all SOAK_DAYS=""
GATEWAY_IMAGE="" GATEWAY_SRC=""
while [[ $# -gt 0 ]]; do
  case $1 in
    --stages) STAGES=$2; shift ;;
    --type) TYPE=$2; shift ;;
    --location) LOCATION=$2; shift ;;
    --ttl) TTL=$2; shift ;;
    --out) OUT=$2; shift ;;
    --keep) KEEP=1 ;;
    --soak-days) SOAK_DAYS=$2; shift ;;
    --drill-marker) BUILD_OPTS+=(--drill-marker) ;;
    --trim-apply) BUILD_OPTS+=(--trim-apply) ;;
    --gateway-image) GATEWAY_IMAGE=$2; shift ;;
    --gateway-src) GATEWAY_SRC=$(cd "$2" && pwd); shift ;;
    --box) BOX_FILE=$(cd "$(dirname "$2")" && pwd)/$(basename "$2"); shift ;;
    --list-stages) for s in "${ALL_STAGES[@]}"; do printf '%-3s %s\n' "$(step "$s")" "$s"; done; exit 0 ;;
    -h|--help) sed -n '2,62p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "drill-rebuild: unknown option $1" >&2; exit 2 ;;
  esac
  shift
done
for c in go python3 ssh ssh-keygen git tar curl; do
  command -v "$c" >/dev/null || { echo "drill-rebuild: needs $c" >&2; exit 2; }
done

# The stages to run, in programme order. "all" is every stage but soak,
# which runs only with --soak-days or when named.
IFS=, read -r -a asked <<<"$STAGES"
for s in "${asked[@]}"; do
  if [[ $s == all ]]; then
    for a in "${ALL_STAGES[@]}"; do [[ $a == soak ]] || want "$a"; done
  elif [[ -n $(step "$s") ]]; then
    want "$s"
  else
    echo "drill-rebuild: no stage $s (--list-stages lists them)" >&2; exit 2
  fi
done
if [[ -n $SOAK_DAYS ]]; then
  [[ $SOAK_DAYS =~ ^[0-9]+$ && $SOAK_DAYS -ge 1 && $SOAK_DAYS -le 13 ]] \
    || { echo "drill-rebuild: --soak-days is 1 to 13 (the box's TTL is a day longer, at most 14 days)" >&2; exit 2; }
  want soak
fi
if [[ -z $BOX_FILE ]] && ! wanted provision; then
  echo "drill-rebuild: a run that makes its own box starts with the provision stage; name it, or pass --box" >&2
  exit 2
fi

STARTED=$(date -u +%Y-%m-%dT%H:%M:%SZ)
OUT=${OUT:-$REPO/reports/drill-rebuild-$(date +%Y%m%d-%H%M%S)}
mkdir -p "$OUT"
OUT=$(cd "$OUT" && pwd)
: >"$OUT/stages.tsv"
log() { printf '%s drill-rebuild: %s\n' "$(date +%H:%M:%S)" "$*" | tee -a "$OUT/run.log" >&2; }
RUN="" RESULT=pass HOLD_BOX=0 BOX_EXPIRES_AT=""

# record STAGE RESULT SECONDS REASON
record() { printf '%s\t%s\t%s\t%d\t%s\n' "$(step "$1")" "$1" "$2" "$3" "$4" >>"$OUT/stages.tsv"; }

# stage NAME CMD... runs one stage when it was asked for. A stage's command
# returns 0 (pass), 3 (skip) or anything else (fail); the last line of its
# log is its reason in the report.
stage() {
  local name=$1 start=$SECONDS rc=0 reason=""
  shift
  wanted "$name" || return 0
  log "stage $(step "$name") $name"
  "$@" >>"$OUT/$name.log" 2>&1 || rc=$?
  reason=$(tail -n 1 "$OUT/$name.log" 2>/dev/null | tr '\t' ' ' | cut -c1-300)
  case $rc in
    0) record "$name" pass $((SECONDS - start)) "$reason" ;;
    3) record "$name" skip $((SECONDS - start)) "$reason"; log "$name skipped: $reason" ;;
    *) record "$name" fail $((SECONDS - start)) "$reason"
       log "$name failed (exit $rc): see $OUT/$name.log"
       [[ $RESULT == error ]] || RESULT=fail ;;
  esac
  return 0
}
skip() { echo "$*"; return 3; }

report() {
  local commit
  commit=$(git -C "$REPO" rev-parse HEAD)
  [[ -z $(git -C "$REPO" status --porcelain) ]] || commit="$commit-dirty"
  python3 -I "$HERE/report.py" "$OUT" "$STARTED" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$commit" "$RESULT" "${RUN:-${BOX_RUN:-supplied box}}"
}

# shellcheck disable=SC2329  # called by the EXIT trap
finish() {
  local rc=$?
  [[ $rc == 0 || $RESULT != pass ]] || RESULT=error
  if [[ -n $RUN ]]; then
    if [[ $KEEP == 1 || $HOLD_BOX == 1 ]]; then
      log "the drill box $RUN is kept until its TTL ($BOX_EXPIRES_AT); delete it with: scripts/drillbox/drillbox down --name $RUN"
    else
      local start=$SECONDS d=0
      "$HERE/drillbox" down --name "$RUN" >>"$OUT/down.log" 2>&1 || d=$?
      printf '0\tdown\t%s\t%d\t%s\n' "$([[ $d == 0 ]] && echo pass || echo fail)" $((SECONDS - start)) \
        "the box and its key were deleted" >>"$OUT/stages.tsv"
      if [[ $d == 0 ]]; then log "deleted the drill box $RUN"; else
        log "could not delete the drill box $RUN: run scripts/drillbox/drillbox down --name $RUN (reap deletes it at its TTL)"
        RESULT=error
      fi
    fi
  fi
  report || log "could not write the report"
  log "result: $RESULT; the report is $OUT/report.md"
  case $RESULT in pass) exit 0 ;; fail) exit 1 ;; *) exit 2 ;; esac
}
trap finish EXIT

# shellcheck source=scripts/drillbox/lib.sh
source "$HERE/lib.sh"

# --- 1 provision ---------------------------------------------------------------
# Run in this shell rather than through stage, so that RUN and BOX_FILE carry
# on to the later stages, and the EXIT trap knows which box to delete.
if wanted provision; then
  start=$SECONDS
  log "stage 1 provision"
  # With --box, the box exists already (a Lima VM from lima-box.sh, say), and
  # provision builds on it; otherwise drillbox up makes it first.
  if [[ -z $BOX_FILE ]]; then
    RUN=drill-$(date +%m%d-%H%M%S)
    ttl=$TTL soak=()
    if [[ -n $SOAK_DAYS ]]; then ttl=$((SOAK_DAYS + 1))d soak=(--soak); fi
    # The provider's default type and location unless --type or --location.
    if ! "$HERE/drillbox" up --name "$RUN" ${TYPE:+--type "$TYPE"} ${LOCATION:+--location "$LOCATION"} \
        --ttl "$ttl" ${soak[@]+"${soak[@]}"} >"$OUT/box.json" 2>>"$OUT/provision.log"; then
      record provision fail $((SECONDS - start)) "drillbox up failed: see provision.log"
      RESULT=error; exit 2
    fi
    BOX_FILE=$OUT/box.json
  fi
  cp "$BOX_FILE" "$OUT/box.json" 2>/dev/null || true
  box_load "$BOX_FILE" || { RESULT=error; exit 2; }
  if ! bash "$HERE/build.sh" "$BOX_FILE" "$OUT/build" ${BUILD_OPTS[@]+"${BUILD_OPTS[@]}"} >>"$OUT/provision.log" 2>&1; then
    record provision fail $((SECONDS - start)) "the build failed: see build/stages.tsv and build/*.log"
    log "provision failed: see $OUT/build"
    RESULT=error; exit 2
  fi
  record provision pass $((SECONDS - start)) "built and hardened from a fresh image (build/stages.tsv)"
fi
box_load "$BOX_FILE" || { RESULT=error; exit 2; }
# shellcheck disable=SC2034  # read by lib.sh
BOX_AS="admin"
CLOUD=1
[[ $BOX_TYPE != lima ]] || CLOUD=0

# --- 2 witness -------------------------------------------------------------------
witness() {
  local fails=0 state out p open=""
  ok() { echo "PASS $*"; }
  no() { echo "FAIL $*"; fails=$((fails + 1)); }
  box_close
  if out=$(box_ssh 'id -un' 2>&1) && [[ $out == admin ]]; then ok "admin signs in with the run's key"; else no "admin cannot sign in: $out"; fi
  # One refused attempt each: fail2ban allows a few before it bans.
  if out=$(ssh -F "$BOX_SSH_CONFIG" -l root -o ControlMaster=no -o ControlPath=none "$BOX_SSH_HOST" true 2>&1); then
    no "root signed in over SSH"
  else ok "root is refused over SSH (${out:0:80})"; fi
  if out=$(ssh -F "$BOX_SSH_CONFIG" -l admin -o ControlMaster=no -o ControlPath=none -o PubkeyAuthentication=no \
      -o PreferredAuthentications=password,keyboard-interactive -o NumberOfPasswordPrompts=0 "$BOX_SSH_HOST" true </dev/null 2>&1); then
    no "a password sign-in was offered and accepted"
  elif [[ $out == *"Permission denied (publickey)"* ]]; then ok "SSH offers public keys only"
  else no "SSH's answer to a password attempt was unexpected: ${out:0:120}"; fi
  state=$(box_ssh 'systemctl is-system-running' 2>/dev/null || true)
  if [[ $state == running ]]; then ok "systemd reports running, with no failed unit"
  else no "systemd reports $state: $(box_ssh 'systemctl --failed --no-legend --plain | cut -d" " -f1 | tr "\n" " "' 2>/dev/null)"; fi
  # The deploy account may not keep a user manager running (2026-12 authority
  # review, F4): its attempt to enable lingering is refused and nothing lingers.
  if out=$(box_ssh 'sudo -n -u deploy -H loginctl enable-linger deploy 2>&1; ! test -e /var/lib/systemd/linger/deploy && echo NO-LINGER' 2>&1) \
      && [[ $out == *"Access denied"* && $out == *NO-LINGER* ]]; then ok "deploy cannot enable lingering for itself"
  else no "deploy's loginctl enable-linger was not refused: ${out:0:160}"; fi
  if [[ $CLOUD == 1 ]]; then
    # From outside: only SSH answers on a box with no stack (80 and 443 are
    # open in the firewall, but nothing listens on them yet).
    for p in 25 53 2019 2375 2376 3000 5432 8080 9090; do
      if timeout 5 bash -c "exec 3<>/dev/tcp/$BOX_IPV4/$p" 2>/dev/null; then open="$open $p"; fi
    done
    if [[ -z $open ]]; then ok "no port but SSH answers from outside (tried 25 53 2019 2375 2376 3000 5432 8080 9090)"
    else no "ports answer from outside:$open"; fi
  else
    echo "INFO the outside port scan is skipped on a Lima VM, whose only forwarded port is SSH"
  fi
  [[ $fails == 0 ]] || { echo "$fails witness check(s) failed"; return 1; }
  echo "every outside check passed"
}
stage witness witness

# --- 3 audit -------------------------------------------------------------------
audit_live() {
  box_root 'bash -s -- --pam-probe' <"$REPO/scripts/cis/live-state.sh" || { echo "the live-state checks failed"; return 1; }
  echo "every live-state check passed"
}
stage audit-live audit_live

audit_smoke() {
  bash "$REPO/scripts/server/post-provision-smoke-test.sh" "admin@$BOX_SSH_HOST" --skip-backup \
    --ssh-config "$BOX_SSH_CONFIG" 2>&1 || true
  echo "recorded only: $(grep -c '^\[PASS\]' "$OUT/audit-smoke.log" || true) passed, $(grep -c '^\[FAIL\]' "$OUT/audit-smoke.log" || true) failed (a drill box has no stack)"
}
stage audit-smoke audit_smoke

audit_cis() {
  local arch over=()
  arch=$(box_root 'uname -m' | tr -d '\r')
  box_job audit-cis-scan "$OUT/audit-cis.log" \
    'cd /root/vps-base-template && rm -rf reports && bash scripts/cis/vm-apply.sh play audit-openscap' \
    || { echo "the OpenSCAP scan did not run"; return 1; }
  # shellcheck disable=SC2016  # expands on the box
  box_root 'f=$(find /root/vps-base-template/reports -name results.xml | head -1); cat "$f"' >"$OUT/cis-results.xml" \
    || { echo "the scan's results.xml was not found"; return 1; }
  python3 -I "$REPO/scripts/cis/cis-results.py" summary "$OUT/cis-results.xml"
  # A Lima VM differs from a server in known ways (ansible/cis/expected-lima.tsv).
  [[ $CLOUD == 1 ]] || over=(--overrides "$REPO/ansible/cis/expected-lima.tsv")
  python3 -I "$REPO/scripts/cis/cis-results.py" compare "$OUT/cis-results.xml" "$REPO/ansible/cis/expected-results.tsv" \
    --arch "$arch" ${over[@]+"${over[@]}"} || { echo "the CIS scan differs from expected-results.tsv ($arch)"; return 1; }
  echo "the CIS scan matches expected-results.tsv ($arch)"
}
stage audit-cis audit_cis

containment() {
  bash "$REPO/scripts/containment/run.sh" --drillbox --box "$BOX_FILE" --out "$OUT/containment" \
    --target-class "fresh cloud drill box" || { echo "the containment suite found an allowed probe, or did not finish"; return 1; }
  echo "every containment probe was denied"
}
stage containment containment

# --- 4 txn-change ---------------------------------------------------------------
# Changes to access revert by themselves (docs/12, "The access guard"). Seven
# scenarios, each judged from outside the box: a normal host play applies and
# the guard disarms; a bad sshd_config, a firewall rule that denies port 22 and
# an emptied authorized_keys are each reverted, and a fresh sign in works
# afterwards; the apply is killed part-way and the timer restores; the box is
# rebooted while armed and the boot unit restores. For the three harms that
# bite from outside, the stage first sees that a fresh sign in fails while the
# harm is held. Each scenario compares a hash of the configuration the guard
# snapshots before and after, so a revert has to be exact.
txn_change() {
  local fails=0 held=0 total=9 before after rc out locked pid
  held_() { echo "HELD   $*"; held=$((held + 1)); }
  failed_() { echo "FAILED $*"; fails=$((fails + 1)); }
  fresh() { ssh -F "$BOX_SSH_CONFIG" -l admin -o ControlMaster=no -o ControlPath=none -o BatchMode=yes \
      -o ConnectTimeout=6 "$BOX_SSH_HOST" 'id -un' 2>/dev/null; }
  last() { box_root 'cat /var/lib/vps-access-guard/last.json 2>/dev/null || echo "{}"'; }
  jfield() { python3 -I -c 'import json,sys; d=json.load(sys.stdin); v=d.get(sys.argv[1], ""); print(",".join(v) if isinstance(v, list) else v)' "$1"; }
  armed() { box_root 'test -e /var/lib/vps-access-guard/state.json && echo yes || echo no'; }
  hash_() { box_root 'bash /root/drill/access-guard-drill.sh hash'; }

  box_root 'test -x /usr/local/sbin/vps-access-guard' || { echo "the box has no vps-access-guard (is the host-apply role in the build?)"; return 1; }
  box_root 'install -d -m 0700 /root/drill'
  box_put "$HERE/access-guard-drill.sh" /root/drill/access-guard-drill.sh || { echo "could not copy the drill script to the box"; return 1; }
  box_root 'touch /etc/backbar-drillbox'

  # 1. A normal host play applies unattended and the guard disarms.
  before=$(hash_)
  rc=0
  box_job normal-apply "$OUT/txn-normal.log" \
    'vps-access-guard protect --minutes 15 --label drill-normal -- bash /root/vps-base-template/scripts/cis/vm-apply.sh play site-quick' || rc=$?
  out=$(last)
  if [[ $rc == 0 && $(jfield outcome <<<"$out") == ok && $(armed) == no ]] && fresh >/dev/null; then
    held_ "1 normal play: site-quick applied under the guard, which disarmed (checks that fail before and after: $(jfield failed_before_and_after <<<"$out"))"
  else
    failed_ "1 normal play: exit $rc, last $out"
  fi

  # 2 to 4. A harm is held for a while: it must lock a fresh sign in out, and the guard must undo it.
  lockout() {
    local name=$1 harm=$2 expect=$3 n=$4 same=yes
    before=$(hash_)
    box_root "HOLD=40 vps-access-guard protect --minutes 3 --label drill-$name -- bash /root/drill/access-guard-drill.sh harm $harm; echo EXIT=\$?" \
      >"$OUT/txn-$name.protect" 2>&1 &
    pid=$!
    locked=no
    for _ in $(seq 1 40); do
      if ! fresh >/dev/null; then locked=yes; break; fi
      sleep 1
    done
    wait "$pid" || true
    rc=$(sed -n 's/^EXIT=//p' "$OUT/txn-$name.protect" | tail -1)
    box_close
    out=$(last)
    after=$(hash_ 2>/dev/null || echo unreadable)
    # A firewall failure is mended by re-adding the SSH allow rule, which is
    # not the same bytes as the old rule files: the rest of the rule set is
    # kept, so the hash may differ.
    if [[ $harm == firewall && $(jfield firewall_rule_readded <<<"$out") == True ]]; then same=rule; fi
    if [[ $locked == yes && $rc == 64 && $(jfield outcome <<<"$out") == reverted && ,$(jfield failed <<<"$out"), == *",$expect,"* \
          && ( $after == "$before" || $same == rule ) && $(armed) == no && $(fresh) == admin ]]; then
      held_ "$n $name: a fresh sign in was refused while the harm held; the guard reverted it (failed: $(jfield failed <<<"$out")), $([[ $same == rule ]] && echo 'the SSH allow rule was added back and the rest of the rules kept' || echo 'the configuration is as it was'), and a fresh sign in works"
    else
      failed_ "$n $name: locked=$locked exit=$rc hash-equal=$([[ $after == "$before" ]] && echo yes || echo no) last=$out"
    fi
  }
  lockout sshd sshd sshd-config 2
  lockout firewall firewall firewall-ssh 3
  lockout keys keys keys-admin 4

  # 5. The apply is killed part-way: no one finishes it, and the timer restores.
  before=$(hash_)
  box_close
  box_root 'systemd-run --quiet --collect --unit=drill-killme -- env HOLD=300 vps-access-guard protect --minutes 2 --label drill-killed -- bash /root/drill/access-guard-drill.sh harm keys' \
    || { box_close; box_root 'systemd-run --quiet --collect --unit=drill-killme -- env HOLD=300 vps-access-guard protect --minutes 2 --label drill-killed -- bash /root/drill/access-guard-drill.sh harm keys'; }
  locked=no
  for _ in $(seq 1 60); do
    if ! fresh >/dev/null; then locked=yes; break; fi
    sleep 1
  done
  box_root 'systemctl kill --signal=KILL --kill-whom=all drill-killme.service'
  sleep 3
  if [[ $(armed) != yes ]]; then
    failed_ "5 killed apply: the guard was not armed when the apply was killed"
  else
    for _ in $(seq 1 60); do sleep 5; if [[ $(fresh) == admin ]]; then break; fi; done
    box_close
    out=$(last); after=$(hash_ 2>/dev/null || echo unreadable)
    if [[ $locked == yes && $(fresh) == admin && $(jfield outcome <<<"$out") == reverted && $(jfield reason <<<"$out") == timer \
          && $after == "$before" && $(armed) == no ]]; then
      held_ "5 killed apply: the apply was killed with the harm in force (a fresh sign in refused); the timer restored the snapshot (reason timer) and a fresh sign in works"
    else
      failed_ "5 killed apply: locked=$locked hash-equal=$([[ $after == "$before" ]] && echo yes || echo no) last=$out"
    fi
  fi

  # 6. A reboot while armed: SSH could not start on this configuration, so the boot unit must restore it first.
  before=$(box_root 'bash /root/drill/access-guard-drill.sh hash-noufw')
  box_root 'vps-access-guard begin --minutes 10 --label drill-reboot && printf "\nBrokenDirective yes\n" >>/etc/ssh/sshd_config && ! sshd -t'
  if box_reboot; then
    out=$(last); after=$(box_root 'bash /root/drill/access-guard-drill.sh hash-noufw' 2>/dev/null || echo unreadable)
    if [[ $(jfield outcome <<<"$out") == reverted && $(jfield reason <<<"$out") == boot && $after == "$before" && $(armed) == no ]]; then
      held_ "6 reboot while armed: the box came back with SSH up on the restored configuration (reason boot)"
    else
      failed_ "6 reboot while armed: hash-equal=$([[ $after == "$before" ]] && echo yes || echo no) last=$out"
    fi
  else
    failed_ "6 reboot while armed: the box did not answer SSH again after the reboot"
  fi

  # 7. A tightening is kept: a sudoers grant is removed by the play, and an
  #    unrelated check (Caddy, which a stand-in answers for until the play
  #    stops it) regresses. Only access checks revert, so nothing is put back
  #    and the guard sends an alert.
  box_root 'bash /root/drill/access-guard-drill.sh caddy-up && bash /root/drill/access-guard-drill.sh sudoers-extra' \
    || { failed_ "7 sudoers tightening: could not set the scenario up"; }
  rc=0
  box_job sudoers-tighten "$OUT/txn-tighten.log" \
    'vps-access-guard protect --minutes 15 --label drill-tighten -- bash -c "bash /root/drill/access-guard-drill.sh sudoers-tighten; bash /root/drill/access-guard-drill.sh caddy-down"' || rc=$?
  out=$(last)
  if [[ $rc == 0 && $(jfield outcome <<<"$out") == ok && $(jfield alerts <<<"$out") == *caddy* && $(armed) == no ]] \
     && [[ $(box_root 'test -e /etc/sudoers.d/zz-drill-extra && echo present || echo gone') == gone ]] && fresh >/dev/null; then
    held_ "7 sudoers tightening kept: the grant stayed removed though Caddy stopped answering (alert only, no revert)"
  else
    failed_ "7 sudoers tightening: exit $rc, last=$(jfield outcome <<<"$out") alerts=$(jfield alerts <<<"$out")"
  fi

  # 9. admin's sudo breaks while deploy's sudo is tightened in the same play:
  #    the guard puts back the file that grants admin and leaves deploy's
  #    tightening alone.
  # shellcheck disable=SC2016  # the commands run on the box
  box_root 'bash /root/drill/access-guard-drill.sh sudoers-extra; ls /etc/sudoers.d > /root/drill/sudoers.before; grep -l "^admin[[:space:]]" /etc/sudoers.d/* > /root/drill/admin-grants'
  rc=0
  box_job sudoers-admin "$OUT/txn-sudoers.log" \
    'HOLD=5 vps-access-guard protect --minutes 3 --label drill-sudoers -- bash /root/drill/access-guard-drill.sh harm sudoers' || rc=$?
  out=$(last)
  # shellcheck disable=SC2016  # the commands run on the box
  if [[ $rc == 64 && $(jfield outcome <<<"$out") == reverted && ,$(jfield failed <<<"$out"), == *",sudo-admin,"* ]] \
     && [[ $(box_root 'ok=yes; while read -r f; do test -e "$f" || ok=no; done < /root/drill/admin-grants; test -e /etc/sudoers.d/zz-drill-extra && ok=no; echo $ok') == yes ]] \
     && [[ $(box_root 'runuser -u admin -- sudo -n true && echo yes || echo no') == yes ]] && fresh >/dev/null; then
    held_ "9 sudoers: admin's grant was put back and deploy's tightening stayed (failed: $(jfield failed <<<"$out"))"
  else
    failed_ "9 sudoers: exit $rc, last=$out"
  fi

  # 8. A key rotation is kept: the admin key is replaced in the inventory (the
  #    box's play variables), the play runs under the guard as vps-host-apply
  #    runs it, and Caddy (the stand-in again) stops answering at the end. The
  #    old key must be gone, the new one must sign in, and nothing is reverted.
  box_root 'bash /root/drill/access-guard-drill.sh caddy-up' || { failed_ "8 key rotation: could not set the scenario up"; }
  local newkey="$OUT/rotated_admin" newpub
  rm -f "$newkey" "$newkey.pub"
  ssh-keygen -q -t ed25519 -N '' -C drill-rotated-admin -f "$newkey"
  newpub=$(cut -d' ' -f1,2 "$newkey.pub")
  rc=0
  # The job rotates the key under it, so it is started over the old key and
  # followed over the new one (box_job would keep asking with the old key).
  box_root "rm -f /root/drill/rotate.rc /root/drill/rotate.log
    systemd-run --quiet --collect --unit=drill-rotate -- bash -c $(printf '%q' "(bash /root/drill/access-guard-drill.sh rotate-key $(printf '%q' "$newpub") && vps-access-guard protect --minutes 15 --label drill-rotate -- bash -c 'bash /root/vps-base-template/scripts/cis/vm-apply.sh play site-quick; bash /root/drill/access-guard-drill.sh caddy-down') >/root/drill/rotate.log 2>&1; echo \$? >/root/drill/rotate.rc")" \
    || rc=2
  box_close
  newssh() { ssh -F "$BOX_SSH_CONFIG" -l admin -i "$newkey" -o IdentitiesOnly=yes -o ControlMaster=no -o ControlPath=none -o BatchMode=yes -o ConnectTimeout=8 "$BOX_SSH_HOST" "$@"; }
  local waited=0 rcf=""
  while [[ -z $rcf && $waited -lt 90 ]]; do
    sleep 15; waited=$((waited + 1))
    rcf=$(newssh 'sudo -n cat /root/drill/rotate.rc 2>/dev/null' 2>/dev/null | tr -d '\r\n' || true)
  done
  [[ -n $rcf ]] && rc=$rcf || rc=timeout
  newssh 'sudo -n cat /root/drill/rotate.log' >>"$OUT/txn-rotate.log" 2>&1 || true
  box_close
  local oldok=no newok=no
  fresh >/dev/null && oldok=yes
  [[ $(ssh -F "$BOX_SSH_CONFIG" -l admin -i "$newkey" -o IdentitiesOnly=yes -o ControlMaster=no -o ControlPath=none -o BatchMode=yes -o ConnectTimeout=8 "$BOX_SSH_HOST" 'id -un' 2>/dev/null) == admin ]] && newok=yes
  local rot
  rot=$(ssh -F "$BOX_SSH_CONFIG" -l admin -i "$newkey" -o IdentitiesOnly=yes -o ControlMaster=no -o ControlPath=none -o BatchMode=yes -o ConnectTimeout=8 "$BOX_SSH_HOST" 'sudo -n cat /var/lib/vps-access-guard/last.json' 2>/dev/null || true)
  if [[ $rc == 0 && $oldok == no && $newok == yes && $(jfield outcome <<<"$rot") == ok && $(jfield alerts <<<"$rot") == *caddy* ]]; then
    held_ "8 key rotation kept: the play ran under the guard, the old admin key no longer signs in and the new one does, though Caddy stopped answering"
  else
    failed_ "8 key rotation: exit $rc, old key still signs in: $oldok, new key signs in: $newok, last=$(jfield outcome <<<"$rot") alerts=$(jfield alerts <<<"$rot")"
  fi

  echo "access guard: $held of $total scenarios held, $fails failed"
  [[ $fails == 0 ]]
}
stage txn-change txn_change

# --- 5 to 9: stages waiting on other work --------------------------------------
stage interrupted-deploy skip "waits for #295 and #296 (vps-deployd) to merge"
stage blue-green skip "waits for #295 (blue/green relays) to merge"
stage userns-remap skip "waits for #315 (the userns-remap trial) to merge"
stage restore skip "needs a throwaway backup target and a restore of the fixture server repo; not built yet"

# --- 9 revoked-credentials ------------------------------------------------------
# The gateway's restore guard end to end, on the box (revoked-credentials.sh
# says what it proves). The image is pulled by its reference, or built on the
# box from a gateway checkout's committed HEAD.
revoked_credentials() {
  local image=$GATEWAY_IMAGE
  if [[ -z $image && -z $GATEWAY_SRC ]]; then
    skip "no gateway image: pass --gateway-image IMAGE or --gateway-src DIR"
    return
  fi
  if [[ -n $image ]]; then
    [[ $image =~ ^[A-Za-z0-9./:_-]+(@sha256:[0-9a-f]{64})?$ ]] || { echo "--gateway-image $image is not an image reference"; return 1; }
    box_job gateway-pull "$OUT/revoked-credentials.log" "docker pull -q $image" || { echo "the box could not pull $image"; return 1; }
  else
    echo "building the gateway image on the box from $GATEWAY_SRC at $(git -C "$GATEWAY_SRC" rev-parse --short HEAD)"
    git -C "$GATEWAY_SRC" archive --format=tar HEAD \
      | box_root 'rm -rf /root/drill/gateway-src && install -d -m 0700 /root/drill/gateway-src && tar -x -C /root/drill/gateway-src' \
      || { echo "could not copy the gateway source to the box"; return 1; }
    image=drill/vps-scaffold-auth:$(git -C "$GATEWAY_SRC" rev-parse --short HEAD)
    box_job gateway-build "$OUT/revoked-credentials.log" "docker build -q -t $image /root/drill/gateway-src" \
      || { echo "the gateway image did not build on the box"; return 1; }
  fi
  box_job revoked-credentials "$OUT/revoked-credentials.log" \
    "bash /root/vps-base-template/scripts/drillbox/revoked-credentials.sh $(printf '%q' "$image")"
}
stage revoked-credentials revoked_credentials

# --- 10 soak -------------------------------------------------------------------
# The first soak run records where the box starts and leaves it running; a
# later run (--box BOX_JSON --stages soak) measures what happened since:
# reboots, failed units, unit failures that recovered, OOM kills, and the
# timers' last runs. These measures are a first cut.
soak() {
  if ! box_root 'test -f /root/drill/soak-start.json'; then
    [[ -n $RUN && -n $SOAK_DAYS ]] || { echo "a soak starts on a box this run made (--soak-days N)"; return 1; }
    # shellcheck disable=SC2016  # expands on the box
    box_root 'install -d -m 0700 /root/drill; printf "{\"started\": \"%s\", \"boot_id\": \"%s\"}\n" "$(date -u +%FT%TZ)" "$(cat /proc/sys/kernel/random/boot_id)" >/root/drill/soak-start.json'
    HOLD_BOX=1
    echo "the soak started; measure it after $SOAK_DAYS days with: scripts/drillbox/drill-rebuild.sh --box $BOX_FILE --stages soak"
    return 0
  fi
  # shellcheck disable=SC2016  # expands on the box
  box_root 'start=$(python3 -c "import json;print(json.load(open(\"/root/drill/soak-start.json\"))[\"started\"])")
    echo "started: $start"
    echo "boots since the start: $(journalctl --list-boots --no-pager --since "$start" 2>/dev/null | tail -n +2 | wc -l)"
    echo "units failed now: $(systemctl --failed --no-legend --plain | wc -l)"
    echo "unit failures since the start: $(journalctl --since "$start" --no-pager -o cat 2>/dev/null | grep -c "Failed with result" || true)"
    echo "OOM kills since the start: $(journalctl -k --since "$start" --no-pager 2>/dev/null | grep -c "Out of memory" || true)"
    systemctl list-timers --all --no-pager | head -40'
  local failed
  failed=$(box_root 'systemctl --failed --no-legend --plain | wc -l' | tr -d ' \r')
  [[ $failed == 0 ]] || { echo "$failed unit(s) failed and stayed failed"; return 1; }
  echo "measured: no unit is failed at the end of the soak (see soak.log for the counts)"
}
stage soak soak
