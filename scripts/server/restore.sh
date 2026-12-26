#!/usr/bin/env bash
# restore.sh — one-shot rebuild of a lost box from the recovery set + offsite
# restic backups, or a rebuild drill on a spare box. Automates docs/09 end to
# end, straight onto the release tree (docs/15): the box never holds a
# checkout.
#
# Run from a FRESH clone of this server repo (git clone --recurse-submodules).
# Resumable: re-run the same command after a mid-way failure or a checkpoint;
# completed stages skip.
#
# One of --drill or --real is required, and the run refuses to start without:
#   --drill  a rebuild drill while production still serves. The re-key and the
#            drill settings (vps_drill_box=true, which keeps the backup timers,
#            the deploy trigger, log export and the dead-man ping off and blocks
#            container egress; the dead-man URL and log bucket blanked;
#            deploy_push_trigger=false; and deploy_branch) go in one
#            signed commit on a new branch, drill/<date>, which this run
#            pushes and the box deploys. main is never touched, so production
#            keeps decrypting its own secrets.
#   --real   the production rebuild: the old box is gone. The re-key and the
#            new address are committed for main, and vps_drill_box=false is
#            set explicitly. The run stops until that commit is on main.
#
# The recovery set is in the repo, in SOPS (docs/09, docs/13): the tracked
# ansible/inventory.yml with secrets/host/ (or, on an older repo,
# secrets/recovery.sops) and secrets/backup/ (restic). Needs sops and the
# owner or recovery age key in SOPS_AGE_KEY_FILE, and commit signing
# (bash scripts/setup.sh signing). A drill needs the tracked inventory.
#
# The order (docs/15 §9): bootstrap as root; re-key, commit, and the commit
# on the deployed branch; the read-only deploy key made on the box and
# registered (a person, the second checkpoint); site-first-run.yml; prepare
# the release; the data restore; first deploy (sudo vps-deploy); the smoke test.
#
# Prompt: the root password (bootstrap; --ask-pass), unless the provider gave
# a root key and --root-key names it.
#
# Manual bookend: for --real, cut DNS over to the new IP (stage 10 says so).
#
# Usage:
#   scripts/restore.sh (--drill | --real) [--dry-run] [--force-data] [--root-key FILE]
#                      [--scaffold COMMIT] [--stop-before-deploy]
#                      [--gateway-ledger FILE | --no-gateway-ledger]
#                      [--image-findings-reviewed] <new-ip>
#     --dry-run        print what would run; mutate nothing. Works on a fresh
#                      clone: the preview reads ansible/inventory.yml without
#                      decrypting anything
#     --force-data     repeat the restore while isolated, before DNS cutover
#     --root-key FILE  bootstrap as root with this private key instead of
#                      asking for the root password (a provider that gives a
#                      root key)
#     --image-findings-reviewed
#                      carry on after reading the image verification report's
#                      findings (stage 3 stops on them)
#     --from-sops      accepted for older instructions; SOPS is the only source
#     --scaffold COMMIT  (--drill only) drill this scaffold commit instead of
#                      the one main pins, such as an unmerged pull request's.
#                      The commit must be on a branch of the scaffold's
#                      origin, because the box fetches it from there. The
#                      submodule pointer goes into the drill commit; main is
#                      not touched
#     --gateway-ledger FILE  the newest log archive holding the sign-in
#                      gateway's record of removals (fetch-gateway-ledger.py
#                      fetches it), or a revocations.jsonl taken from one
#                      ([VOLUME=]FILE, VOLUME defaulting to deploy_auth_guard).
#                      The data restore puts it back before the gateway starts
#                      on the restored database, so the removals made since
#                      the backup are made again
#                      (docs/gateway-restores.md).
#                      A real rebuild of a server whose gateway has a
#                      restore guard stops before bootstrap without this or
#                      --no-gateway-ledger, and prints the command that
#                      fetches the record
#     --no-gateway-ledger  restore without the record: the gateway asks the
#                      administrators to repeat every removal since the backup
#     --stop-before-deploy  stop after the site play and the backup units,
#                      before the first deploy starts any app, and report the
#                      drill box's isolation (re-run without it to carry on)
#
# Every ssh call, and Ansible, uses the inventory's ansible_ssh_private_key_file.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091  # lives beside this file in scaffold/scripts/server/lib
# shellcheck source=lib/orchestrate.sh
source "$SCRIPT_DIR/lib/orchestrate.sh"
cd "${SERVER_ROOT:-$SCRIPT_DIR/../../..}"

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//; $d'; }

ORIG_ARGS=("$@")
DRY_RUN=0 FORCE_DATA=0 STOP_BEFORE_DEPLOY=0 IMAGE_REVIEWED=false
NEW_IP="" ROOT_KEY="" MODE="" SCAFFOLD_COMMIT="" GATEWAY_LEDGER="" NO_GATEWAY_LEDGER=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --drill|--real)
      [[ -z "$MODE" || "$MODE" == "${1#--}" ]] || die "pass only one of --drill and --real"
      MODE="${1#--}" ;;
    --dry-run) DRY_RUN=1 ;;
    --force-data) FORCE_DATA=1 ;;
    --image-findings-reviewed) IMAGE_REVIEWED=true ;;
    --stop-before-deploy) STOP_BEFORE_DEPLOY=1 ;;
    --scaffold) [[ $# -ge 2 ]] || die "--scaffold needs a scaffold commit"; SCAFFOLD_COMMIT="$2"; shift ;;
    --gateway-ledger) [[ $# -ge 2 ]] || die "--gateway-ledger needs a log archive or a revocations.jsonl"; GATEWAY_LEDGER="$2"; shift ;;
    --no-gateway-ledger) NO_GATEWAY_LEDGER=1 ;;
    --from-sops) ;;
    --root-key) [[ $# -ge 2 ]] || die "--root-key needs the path of the root private key"; ROOT_KEY="$2"; shift ;;
    --list) die "--list read a recovery bundle, which is retired; the recovery set is in secrets/ (scaffold/docs/09-recovery.md)" ;;
    --*) die "unknown option: $1 (see --help)" ;;
    *) if [[ -z "$NEW_IP" ]]; then NEW_IP="$1"; else die "unexpected arg: $1 (restore.sh takes only the new box IP; the recovery bundle is retired, see scaffold/docs/09-recovery.md)"; fi ;;
  esac
  shift
done
export DRY_RUN

# A drill and a real rebuild differ in what they may change, so the operator
# names one before anything runs.
[[ -n "$MODE" ]] || die "restore.sh needs --drill or --real. Pass --drill to rebuild on a spare box while production still serves (main is not touched), or --real when the production server is gone and this box replaces it (scaffold/docs/09-recovery.md)."
[[ -z "$SCAFFOLD_COMMIT" || "$MODE" == drill ]] || die "--scaffold is for a drill only. A real rebuild deploys main, with the scaffold main pins; merge the scaffold change and bump the pointer first."
[[ -z "$SCAFFOLD_COMMIT" || "$SCAFFOLD_COMMIT" =~ ^[0-9a-f]{7,40}$ ]] || die "--scaffold takes a commit id (hex), got '$SCAFFOLD_COMMIT'"
[[ -z "$GATEWAY_LEDGER" || "$NO_GATEWAY_LEDGER" == 0 ]] || die "pass only one of --gateway-ledger and --no-gateway-ledger"
[[ "$NEW_IP" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "the argument must be the new box IP (got: '${NEW_IP:-}'); a recovery bundle is no longer read (scaffold/docs/09-recovery.md)"
[[ -f secrets/recovery.sops || -f ansible/inventory.yml ]] || die "restore.sh needs ansible/inventory.yml (with secrets/host/) or secrets/recovery.sops in this repo"

# The marker records the mode and the drill branch, so a re-run carries on
# with the same ones and cannot switch between a drill and a real rebuild.
MARKER=.restore-decrypted
DRILL_BRANCH=""
if [[ -f "$MARKER" ]]; then
  prev_mode="$(sed -n 's/^mode=//p' "$MARKER" | head -1)"
  [[ -z "$prev_mode" || "$prev_mode" == "$MODE" ]] \
    || die "this clone is part way through a --$prev_mode run ($MARKER). Finish it with --$prev_mode, or start again from a fresh clone."
  DRILL_BRANCH="$(sed -n 's/^branch=//p' "$MARKER" | head -1)"
fi
if [[ "$MODE" == drill && -z "$DRILL_BRANCH" ]]; then
  DRILL_BRANCH="drill/$(date -u +%F)"
fi
if [[ -f "$MARKER" ]]; then
  prev_scaffold="$(sed -n 's/^scaffold=//p' "$MARKER" | head -1)"
  [[ -z "$prev_scaffold" || -z "$SCAFFOLD_COMMIT" || "$prev_scaffold" == "$SCAFFOLD_COMMIT"* ]] \
    || die "this drill began with --scaffold $prev_scaffold; carry on with the same one, or start again from a fresh clone"
  [[ -n "$SCAFFOLD_COMMIT" || -z "$prev_scaffold" ]] || SCAFFOLD_COMMIT="$prev_scaffold"
fi

# --scaffold: the commit must be on a branch of the scaffold's origin, because
# the box fetches the scaffold from there (vps-release). When the submodule is
# not at it yet, check it out and run that commit's own restore.sh from the
# start. The switch and the exec are one function, which bash has read in
# full before it runs, so nothing is read from this file after the submodule
# changes under it.
scaffold_commit_on_origin() {  # prints the full id, or stops the run
  local full
  git -C scaffold fetch -q origin '+refs/heads/*:refs/remotes/origin/*' || die "could not fetch the scaffold's branches from its origin"
  full="$(git -C scaffold rev-parse -q --verify "$1^{commit}")" || die "--scaffold $1 is not a commit in the scaffold's origin"
  [[ -n "$(git -C scaffold branch -r --contains "$full" 2>/dev/null)" ]] \
    || die "--scaffold $full is on no branch of the scaffold's origin, and the box fetches the scaffold from there. Push it to a branch first."
  printf %s "$full"
}
switch_scaffold_and_rerun() {
  git -C scaffold -c advice.detachedHead=false checkout -q "$1" || die "could not check out the scaffold at $1"
  info "the scaffold is now at $1; running that commit's restore.sh"
  exec bash "$PWD/scaffold/scripts/server/restore.sh" "${ORIG_ARGS[@]}"
}
if [[ -n "$SCAFFOLD_COMMIT" && "$DRY_RUN" != "1" ]]; then
  SCAFFOLD_COMMIT="$(scaffold_commit_on_origin "$SCAFFOLD_COMMIT")"
  [[ "$(git -C scaffold rev-parse HEAD 2>/dev/null || true)" == "$SCAFFOLD_COMMIT" ]] || switch_scaffold_and_rerun "$SCAFFOLD_COMMIT"
fi
[[ -z "$DRILL_BRANCH" || "$DRILL_BRANCH" =~ ^drill/[A-Za-z0-9._-]+$ ]] || die "unexpected drill branch '$DRILL_BRANCH' in $MARKER"

# Both kinds of rebuild start isolated. Only a drill changes the trusted
# branch and writes the isolation settings to its tracked inventory.
ISOLATION_SETTINGS=(
  deploy_auto_update=false
  deploy_engine_verify_external=false
  host_auto_apply=false
  backup_timers_enabled=false
  docker_firewall_block_egress=true
  notify_deadman_url=
  notify_deadman_accept_none=true
  notify_heartbeat_cloudwatch=false
  deploy_push_trigger=false
  log_export_s3_uri=
  log_export_accept_none=true
)
DRILL_SETTINGS=("deploy_branch=$DRILL_BRANCH" vps_drill_box=true "${ISOLATION_SETTINGS[@]}")

PREVIEW_INVENTORY="" LEDGER_STAGE=""
read_restore_state() {
  # Only a complete reply can guide a retry after a lost connection.
  local phase
  data=uncertain
  phase="$(rebuild status)" || return
  case "$phase" in
    pending|loaded|restored|activating|open|live|replacing) data="$phase" ;;
    *) return 1 ;;
  esac
}

on_exit() {
  local rc=$?
  local retry="re-run the same command"
  case "${data:-}" in
    replacing) retry="check the data before repeating --force-data" ;;
    loaded|restored|pending)
      # Keep the requested replacement through deployment and the
      # ledger checkpoint, until we call the data restore.
      ((FORCE_DATA)) || retry="re-run without --force-data" ;;
    activating|open|live) retry="re-run without --force-data" ;;
    uncertain) retry="check the restore state before trying again" ;;
  esac
  [[ $rc -ne 99 || "${data:-}" =~ ^(activating|open|live)$ ]] || retry="re-run the same command"
  [[ -z "$PREVIEW_INVENTORY" ]] || rm -f "$PREVIEW_INVENTORY"
  [[ -z "$LEDGER_STAGE" ]] || rm -rf "$LEDGER_STAGE"
  if [[ $rc -eq 2 ]]; then
    printf '\n%sStopped at a checkpoint:%s %s. Do the step above, then %s.\n' \
      "$_C_YELLOW" "$_C_RESET" "${CURRENT_STAGE:-preflight}" "$retry" >&2
  elif [[ $rc -ne 0 && -z "${by_hand:-}" ]]; then
    printf '\n%sInterrupted at:%s %s. Fix the problem, then %s.\n' \
      "$_C_YELLOW" "$_C_RESET" "${CURRENT_STAGE:-preflight}" "$retry" >&2
  fi
  return 0
}
trap on_exit EXIT

# --- 0/11 preflight ---------------------------------------------------------
stage "0/11 Preflight ($MODE)"
require_repo_root
require_cmd ansible-playbook ansible-galaxy ssh scp git python3 tar sops base64
[[ -f "${SOPS_AGE_KEY_FILE:-$HOME/.config/sops/age/keys.txt}" ]] \
  || die "no age key at ${SOPS_AGE_KEY_FILE:-$HOME/.config/sops/age/keys.txt}; put the owner or recovery key there (or set SOPS_AGE_KEY_FILE)"
if [[ -n "$ROOT_KEY" ]]; then
  ROOT_KEY="${ROOT_KEY/#\~/$HOME}"
  [[ -f "$ROOT_KEY" ]] || die "--root-key: no file at $ROOT_KEY"
fi
if [[ "$MODE" == drill ]]; then
  # The drill box reads its settings from the tracked inventory in its own
  # release every night (vps-host-apply), so the drill needs one.
  git ls-files --error-unmatch ansible/inventory.yml >/dev/null 2>&1 \
    || die "a drill needs the tracked inventory, ansible/inventory.yml (docs/05, 'Where the inventory lives'), because the drill box reads its drill settings from it"
  # Without the drill-box marker in the scaffold, vps_drill_box would do
  # nothing and the drill box would back up to, and prune, production's
  # restic repository.
  grep -q 'vps_drill_box' "$SCRIPT_DIR/../../ansible/roles/common/tasks/main.yml" \
    || die "this scaffold does not know vps_drill_box, so a drill box would run production's backup timers. Bump the scaffold to a commit with the drill-box marker (UPGRADING.md, 2026-12-06) first."
  # A host variable in secrets/host/ outranks the inventory on the box, so a
  # drill setting there would undo the drill. sops leaves the names of a
  # dotenv file in the clear, so nothing is decrypted to check.
  if [[ -f secrets/host/vars.env.sops ]]; then
    for s in "${DRILL_SETTINGS[@]}"; do
      ! grep -q "^${s%%=*}=" secrets/host/vars.env.sops \
        || die "secrets/host/vars.env.sops sets ${s%%=*}, which a drill must override. Move it to ansible/inventory.yml (it is not a secret), commit that on main, and start again."
    done
  fi
fi
ensure_galaxy
git remote get-url origin >/dev/null 2>&1 || gate_fail "this repo has no git 'origin' remote; the re-key commit is pushed to it"
# A private image needs a login in secrets/registry/, or the first deploy
# (stage 8) fails long after bootstrap and the site play (drill 2, 2026-12-06).
if [[ "$DRY_RUN" == "1" ]]; then check_registry_access --no-decrypt; else check_registry_access; fi
check_signing
check_signer_allowed ansible/inventory.yml
gates_report

# The sign-in gateway's record of removals (docs/gateway-restores.md).
# The copy is checked and unpacked here, on the laptop, into
# <guard volume>/revocations.jsonl, so a wrong file stops the run before the
# box is touched. Only the ledger members are read from a log archive.
GATEWAY_GUARDED=0
if grep -lsqE '^[[:space:]]*-?[[:space:]]*"?RESTORE_GUARD_DIR[=:]' apps/*/docker-compose.yml; then GATEWAY_GUARDED=1; fi
# The guard volumes this server declares, by their Docker names (the project
# is "deploy"; check-restore-guard.py refuses any other naming).
GUARD_VOLS=()
while IFS= read -r v; do if [[ -n "$v" ]]; then GUARD_VOLS+=("deploy_$v"); fi; done < <(
  grep -ohE '^[[:space:]]*-[[:space:]]*"?[A-Za-z0-9][A-Za-z0-9_.-]*_guard:/' apps/*/docker-compose.yml 2>/dev/null \
    | sed -E 's/^[[:space:]]*-[[:space:]]*"?//; s/:\/$//' | sort -u)
ledger_newest_local() {  # the newest clear time ("t") in a ledger copy
  python3 -I -c '
import datetime, json, sys
t = 0
for line in open(sys.argv[1], encoding="utf-8", errors="replace"):
    try:
        t = max(t, int(json.loads(line).get("t") or 0))
    except (ValueError, AttributeError, TypeError):
        pass
if t > 10**11:
    t //= 1000
print(datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if t else "an unknown time")
' "$1" 2>/dev/null || echo "an unknown time"
}
if [[ -n "$GATEWAY_LEDGER" ]]; then
  LEDGER_STAGE="$(umask 077 && mktemp -d)"
  ledger_vol="" ledger_file="$GATEWAY_LEDGER"
  if [[ "$GATEWAY_LEDGER" =~ ^([A-Za-z0-9][A-Za-z0-9_.-]*_guard)=(.+)$ ]]; then
    ledger_vol="${BASH_REMATCH[1]}" ledger_file="${BASH_REMATCH[2]}"
  fi
  [[ -f "$ledger_file" && ! -L "$ledger_file" ]] || die "--gateway-ledger: no regular file at $ledger_file"
  case "$ledger_file" in
    *.tar.zst|*.tar)
      # Only regular-file members are taken (review L3): a link stored in the
      # archive would otherwise be followed here on the laptop.
      tar -tf "$ledger_file" >/dev/null 2>&1 || die "--gateway-ledger: tar on this computer cannot read $ledger_file. If it is a log archive (.tar.zst), install the package zstd, or pass the plain tar that fetch-gateway-ledger.py writes, which needs no zstd here."
      members="$(tar -tvf "$ledger_file" 2>/dev/null \
        | awk '$1 ~ /^-/ { print $NF }' \
        | grep -E '^(\./)?files/var/lib/docker/volumes/[^/]+_guard/_data/ledger/revocations\.jsonl$' || true)"
      [[ -n "$members" ]] || die "--gateway-ledger: $ledger_file holds no gateway ledger as a regular file (files/var/lib/docker/volumes/*_guard/_data/ledger/revocations.jsonl). fetch-gateway-ledger.py finds the newest copy for each guard."
      while IFS= read -r m; do
        v="$(sed -E 's#.*/volumes/([^/]+)/_data/.*#\1#' <<<"$m")"
        [[ "$v" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*_guard$ ]] || die "--gateway-ledger: $ledger_file names an unexpected volume, $v"
        rm -rf "$LEDGER_STAGE/x"; mkdir -p "$LEDGER_STAGE/x" "$LEDGER_STAGE/$v"
        tar -xf "$ledger_file" -C "$LEDGER_STAGE/x" "$m" || die "--gateway-ledger: could not extract $m from $ledger_file"
        [[ -f "$LEDGER_STAGE/x/${m#./}" && ! -L "$LEDGER_STAGE/x/${m#./}" ]] || die "--gateway-ledger: $m is not a regular file"
        mv "$LEDGER_STAGE/x/${m#./}" "$LEDGER_STAGE/$v/revocations.jsonl"
        rm -rf "$LEDGER_STAGE/x"
      done <<<"$members" ;;
    *)
      if [[ -z "$ledger_vol" ]]; then
        ((${#GUARD_VOLS[@]} <= 1)) || die "--gateway-ledger: this server has more than one restore guard (${GUARD_VOLS[*]-}), so a bare revocations.jsonl is ambiguous. Pass VOLUME=FILE, or the log archive from fetch-gateway-ledger.py."
        ledger_vol="${GUARD_VOLS[0]:-deploy_auth_guard}"
      fi
      mkdir -p "$LEDGER_STAGE/$ledger_vol"; cp "$ledger_file" "$LEDGER_STAGE/$ledger_vol/revocations.jsonl" ;;
  esac
  for f in "$LEDGER_STAGE"/*/revocations.jsonl; do
    python3 -I -c '
import json, sys
n = 0
for line in open(sys.argv[1], encoding="utf-8"):
    if line.strip():
        json.loads(line); n += 1
if n == 0:
    sys.exit("empty")
' "$f" 2>/dev/null || die "--gateway-ledger: $f is not a gateway ledger (one JSON object per line expected)"
    ok "gateway ledger for $(basename "$(dirname "$f")"): $(grep -c . "$f") lines, the newest from $(ledger_newest_local "$f"); put back before the gateway starts (stage 9)"
  done
  # Every guard the server declares needs its copy (review M3).
  for v in ${GUARD_VOLS[@]+"${GUARD_VOLS[@]}"}; do
    [[ -f "$LEDGER_STAGE/$v/revocations.jsonl" ]] \
      || die "--gateway-ledger: there is no copy for the guard $v. fetch-gateway-ledger.py --volume $v fetches it; pass the copies together, or use --no-gateway-ledger."
  done
elif ((NO_GATEWAY_LEDGER)); then
  ((GATEWAY_GUARDED == 0)) || warn "--no-gateway-ledger: the gateway will ask its administrators to repeat every removal made since the backup"
elif ((GATEWAY_GUARDED)) && [[ "$MODE" == drill ]]; then
  info "no --gateway-ledger: the drill restores the gateway without its record of removals, as a rebuild without one would"
fi

if [[ "$MODE" == drill ]]; then
  ok "drill: recovery set from SOPS (secrets/)  ->  drill box $NEW_IP, deploying $DRILL_BRANCH"
else
  ok "real rebuild: recovery set from SOPS (secrets/)  ->  new box $NEW_IP, deploying main"
fi

# --- 1/11 the recovery set ----------------------------------------------------
stage "1/11 Recover the inventory and restic configuration"
if [[ -f "$MARKER" ]]; then
  skip "recovery set already placed this rebuild ($MARKER)"
  if [[ "$MODE" == drill && "$DRY_RUN" != "1" && "$(git rev-parse --abbrev-ref HEAD)" != "$DRILL_BRANCH" ]]; then
    git switch -q "$DRILL_BRANCH" || die "could not switch back to $DRILL_BRANCH"
  fi
elif [[ "$DRY_RUN" == "1" ]]; then
  if [[ "$MODE" == drill ]]; then
    info "[dry-run] would create the branch $DRILL_BRANCH from origin/main and write into ansible/inventory.yml: ansible_host=$NEW_IP ${DRILL_SETTINGS[*]}"
    [[ -z "$SCAFFOLD_COMMIT" ]] || info "[dry-run] would check out the scaffold at $SCAFFOLD_COMMIT, run that commit's restore.sh, and carry the submodule pointer in the drill commit"
  elif [[ -f ansible/inventory.yml ]]; then
    info "[dry-run] would write ansible_host=$NEW_IP into ansible/inventory.yml"
  fi
  if [[ -f ansible/inventory.yml ]]; then
    info "[dry-run] would build ansible/hosts from ansible/inventory.yml and secrets/host/vars.env.sops, and decrypt secrets/backup/*.sops into backup/"
  else
    info "[dry-run] would decrypt secrets/recovery.sops into ansible/hosts and secrets/backup/*.sops into backup/"
  fi
else
  if [[ "$MODE" == drill ]]; then
    # With --scaffold, the scaffold submodule has been moved on purpose.
    clean_paths=(.); [[ -z "$SCAFFOLD_COMMIT" ]] || clean_paths=(. ':!scaffold')
    { git diff --quiet -- "${clean_paths[@]}" && git diff --cached --quiet -- "${clean_paths[@]}"; } || die "this clone has uncommitted changes; a drill starts from a clean clone of main"
    git fetch -q origin main || die "could not fetch main from origin"
    if git rev-parse --verify --quiet "refs/heads/$DRILL_BRANCH" >/dev/null \
       || git ls-remote --exit-code origin "refs/heads/$DRILL_BRANCH" >/dev/null 2>&1; then
      die "the branch $DRILL_BRANCH already exists here or on origin. Delete it if it is left from an earlier drill (git push origin --delete $DRILL_BRANCH; git branch -D $DRILL_BRANCH), then start again."
    fi
    git switch -q -c "$DRILL_BRANCH" origin/main || die "could not create $DRILL_BRANCH"
    python3 -I "$SCRIPT_DIR/inventory-set.py" ansible/inventory.yml "ansible_host=$NEW_IP" "${DRILL_SETTINGS[@]}" \
      || die "could not write the drill settings into ansible/inventory.yml"
    recovery_set_from_sops
  else
    if [[ -f ansible/inventory.yml ]]; then
      python3 -I "$SCRIPT_DIR/inventory-set.py" ansible/inventory.yml "ansible_host=$NEW_IP" \
        || die "could not write the new address into ansible/inventory.yml"
    fi
    recovery_set_from_sops --set vps_drill_box=false
  fi
  printf 'mode=%s\nbranch=%s\nscaffold=%s\n' "$MODE" "$DRILL_BRANCH" "$SCAFFOLD_COMMIT" > "$MARKER"
fi

# --- 2/11 point inventory at the new IP --------------------------------------
stage "2/11 Retarget inventory + record the host key"
# A dry run on a fresh clone has no ansible/hosts yet (stage 1 only says what
# it would do), so it previews from the tracked inventory with this run's
# settings and no secrets. The preview file is removed on exit.
if [[ "$DRY_RUN" == "1" && ! -f ansible/hosts ]]; then
  if [[ -f ansible/inventory.yml ]]; then
    PREVIEW_INVENTORY="$(umask 077 && mktemp)"
    preview_set=(--set vps_drill_box=false)
    if [[ "$MODE" == drill ]]; then
      preview_set=(); for s in "${DRILL_SETTINGS[@]}"; do preview_set+=(--set "$s"); done
    fi
    python3 -I "$SCRIPT_DIR/inventory-to-ini.py" ansible/inventory.yml /dev/null "$PREVIEW_INVENTORY" "${preview_set[@]}" >/dev/null \
      || die "could not read ansible/inventory.yml for the preview"
    export INVENTORY_FILE="$PREVIEW_INVENTORY"
    info "[dry-run] previewing from ansible/inventory.yml (the secret variables in secrets/host/ are not decrypted)"
  else
    info "[dry-run] ansible/hosts would come from secrets/recovery.sops, which a dry run does not decrypt; the preview stops here"
    exit 0
  fi
fi
require_inventory
HOST_ALIAS="$(inv_host_alias)"
[[ -n "$HOST_ALIAS" ]] || die "no host in the decrypted ansible/hosts"
use_inventory_identity
run inv_set_hostline ansible_host "$NEW_IP"
# Nothing has connected to the new server yet. Its host key is recorded here,
# because the first play refuses a server whose key this computer does not know.
if [[ "$DRY_RUN" == "1" ]]; then
  info "[dry-run] would record the SSH host key of $NEW_IP in this computer's known_hosts, show its fingerprint, and stop if another key is recorded for the address"
else
  first_contact "$NEW_IP"
fi
problem="$(release_tree_problem)"
if [[ -n "$problem" ]]; then
  [[ "$DRY_RUN" == "1" ]] || die "$problem Correct ansible/hosts (and the tracked inventory) and re-run."
  warn "$problem A real run stops here."
fi
if [[ "$MODE" == drill && "$DRY_RUN" != "1" ]]; then
  { [[ "$(inv_value deploy_branch)" == "$DRILL_BRANCH" ]] && inv_true vps_drill_box; } \
    || die "ansible/hosts does not carry the drill settings (deploy_branch=$DRILL_BRANCH, vps_drill_box=true); start again from a fresh clone"
fi
rebuild_branch=main
if [[ "$MODE" == drill ]]; then
  [[ -n "$DRILL_BRANCH" ]] || die "missing drill branch"
  rebuild_branch=$DRILL_BRANCH
elif [[ -n "$DRILL_BRANCH" ]] || inv_true vps_drill_box || [[ ! "$(inv_value deploy_branch || true)" =~ ^(main)?$ ]]; then
  die "a real rebuild must deploy main"
fi
SSH_TARGET="$(connect_user)@$NEW_IP"
export SSH_TARGET
DEPLOY_URL="$(inv_value deploy_repo_url)"
ok "host $HOST_ALIAS -> $NEW_IP (ssh as $SSH_TARGET${SSH_IDENTITY:+ with $SSH_IDENTITY}), deploying $DEPLOY_URL"

# A real rebuild needs the gateway's record of removals, or the decision to go
# on without it, before the data restore. It is asked for before the long
# stages: here when this server has never been bootstrapped, so its data cannot
# be restored yet, and after stage 4 when only the server can say that.
gateway_record_missing() {
  [[ "$MODE" == real && "$GATEWAY_GUARDED" == 1 && -z "$GATEWAY_LEDGER" && "$NO_GATEWAY_LEDGER" == 0 && "$DRY_RUN" != 1 ]]
}
ask_for_gateway_record() {  # ask_for_gateway_record [server]: the new server has zstd
  local host uri v cmd
  printf '\n%sCHECKPOINT (a person):%s fetch the sign-in gateway'\''s record of removals.\n' "$_C_YELLOW" "$_C_RESET"
  info "The gateway repeats the removals made since the backup only from the newest copy of its ledger in the log bucket."
  # The archives are filed under the old server's host name, which bootstrap
  # takes from vps_hostname, or else from the inventory name, in lower case.
  host="$(inv_value vps_hostname)"
  host="$(printf '%s' "${host:-$HOST_ALIAS}" | tr '[:upper:]' '[:lower:]')"
  uri="$(inv_value log_export_s3_uri)"
  if [[ "$uri" == s3://* && -n "$host" ]]; then
    cmd=(python3 scaffold/scripts/server/fetch-gateway-ledger.py --s3-uri "$uri" --host "$host")
    for v in ${GUARD_VOLS[@]+"${GUARD_VOLS[@]}"}; do cmd+=(--volume "$v"); done
    if [[ "${1:-}" == server ]]; then
      cmd+=(--unpack-on "$SSH_TARGET")
      [[ -z "${SSH_IDENTITY:-}" ]] || cmd+=(--identity "$SSH_IDENTITY")
    elif ! command -v zstd >/dev/null 2>&1; then
      info "The command below needs the program zstd, which this computer does not have. Install the package zstd first (brew install zstd, or sudo apt-get install zstd)."
    fi
    python3 -c 'import boto3' >/dev/null 2>&1 \
      || info "The command below needs the Python module boto3, which this computer's python3 does not have. Install it first with: python3 -m pip install boto3"
    info "This command fetches the record, with AWS credentials that can read the log bucket (the box's own can only write):"
    print_command "${cmd[@]}" --out ledger.tar
    info "Then re-run the same command with the record:"
    print_command scripts/restore.sh "${ORIG_ARGS[@]}" --gateway-ledger ledger.tar
    info "To go on without the record:"
  else
    info "The inventory names no log bucket (log_export_s3_uri), so there is none to fetch the record from. If you have a copy, re-run the same command with --gateway-ledger and the file. To go on without the record:"
  fi
  print_command scripts/restore.sh "${ORIG_ARGS[@]}" --no-gateway-ledger
  exit 2
}
if ((STOP_BEFORE_DEPLOY == 0)) && gateway_record_missing && ! grep -qxF "bootstrapped=$NEW_IP" "$MARKER" 2>/dev/null; then
  ask_for_gateway_record
fi

# --- 3/11 bootstrap (the prompt) ---------------------------------------------
# The box is not asked whether the deploy account exists until this rebuild
# has bootstrapped it (the marker records that): before bootstrap the account
# does not exist, each attempt is a failed sign-in, and fail2ban, which
# bootstrap installs, counts the ones from the 10 minutes before it started
# (drill 2: a dry run and a real run made six, and the laptop was banned).
# The fresh box's image is verified first (image-verify.yml, full mode), in
# the same ansible-playbook call as bootstrap, so the root password is asked
# for once; provision.sh stage 1 says what it does. A finding stops the run
# before bootstrap until --image-findings-reviewed. ans_as_root connects as
# root (orchestrate.sh says why not -e ansible_user=root). The playbooks come first:
# ansible-playbook takes its positional arguments together, before the
# options.
IMAGE_VERIFY_ARGS=(scaffold/ansible/image-verify.yml scaffold/ansible/bootstrap.yml -e image_verify_mode=full
  -e "image_verify_findings_reviewed=$IMAGE_REVIEWED" -e "${ISOLATION_SETTINGS[*]}")
stage "3/11 Verify the image, then bootstrap the fresh box"
BOOTSTRAPPED=0
grep -qxF "bootstrapped=$NEW_IP" "$MARKER" 2>/dev/null && BOOTSTRAPPED=1
if ((BOOTSTRAPPED)); then
  deploy_reachable || die "this rebuild bootstrapped $NEW_IP earlier, but $(connect_user) cannot sign in with sudo now. $FAIL2BAN_NOTE. If the box has been reinstalled since, delete the line bootstrapped=$NEW_IP from $MARKER and re-run."
  skip "$(connect_user) reachable with sudo — bootstrap already done"
elif [[ -n "$ROOT_KEY" ]]; then
  # The root key replaces the inventory's key for this play only. The deploy
  # account must still get the deploy key: the inventory's
  # deploy_user_public_key when it sets one, or else the public half of the
  # inventory's key, which the deploy-user role would otherwise look up
  # beside the root key.
  deploy_pub=""
  if [[ -z "$(inv_get deploy_user_public_key)" ]]; then
    deploy_pub="${SSH_IDENTITY:-$HOME/.ssh/id_ed25519}.pub"
    [[ -f "$deploy_pub" ]] || die "no $deploy_pub: bootstrap installs it for the deploy account"
  fi
  if [[ "$DRY_RUN" == "1" ]]; then
    what="$deploy_pub"; [[ -n "$what" ]] || what="deploy_user_public_key from the inventory"
    info "[dry-run] would run image-verify.yml (full) and bootstrap.yml as root with $ROOT_KEY against $NEW_IP, installing $what for deploy"
  else
    extra="$(umask 077 && mktemp)"
    python3 -I -c '
import json, sys
v = {"ansible_ssh_private_key_file": sys.argv[1]}
if sys.argv[2]:
    v["deploy_user_public_key"] = open(sys.argv[2]).read().strip()
json.dump(v, open(sys.argv[3], "w"))' "$ROOT_KEY" "$deploy_pub" "$extra"
    rc=0; ans_as_root "${IMAGE_VERIFY_ARGS[@]}" -e "@$extra" || rc=$?
    rm -f "$extra"
    ((rc == 0)) || die "image verification or bootstrap.yml failed (exit $rc); a finding in the image report stops here until --image-findings-reviewed"
  fi
elif [[ "$DRY_RUN" == "1" ]]; then
  info "[dry-run] would run image-verify.yml (full) and bootstrap.yml --ask-pass against $NEW_IP"
else
  ans_as_root "${IMAGE_VERIFY_ARGS[@]}" --ask-pass
fi
if ((BOOTSTRAPPED == 0)) && [[ "$DRY_RUN" != "1" ]]; then
  printf 'bootstrapped=%s\n' "$NEW_IP" >> "$MARKER"
  BOOTSTRAPPED=1
  deploy_reachable_reset
elif ((BOOTSTRAPPED == 0)); then
  info "[dry-run] the box is not signed in to before bootstrap, so a dry run spends none of fail2ban's 5 failed sign-ins"
fi

# --- 4/11 re-key, commit, and the commit on the deployed branch --------------
# The box renders its own env files from secrets/ at every deploy, with its
# own key, and deploys nothing but the signed tip of its branch. So the
# re-key, with the new address (and for a drill the drill settings) in the
# same commit, must be on that branch before the first deploy.
stage "4/11 Re-key the secrets to the new box and commit"
# shellcheck disable=SC2034  # read by rekey_secrets_to_box in lib/orchestrate.sh
REKEY_EXTRA_PATHS=()
# shellcheck disable=SC2034
git ls-files --error-unmatch ansible/inventory.yml >/dev/null 2>&1 && REKEY_EXTRA_PATHS=(ansible/inventory.yml)
# --scaffold: the drill commit carries the submodule pointer, so the box
# exports the scaffold under test.
[[ -z "$SCAFFOLD_COMMIT" || "$MODE" != drill ]] || REKEY_EXTRA_PATHS+=(scaffold)
if [[ "$DRY_RUN" == "1" ]]; then
  if [[ "$MODE" == drill ]]; then
    info "[dry-run] would re-key secrets/ to the drill box's key, commit it with the drill settings on $DRILL_BRANCH, and push only that branch"
  else
    info "[dry-run] would re-key secrets/ to the new server key, commit it with the new address, and wait for that commit on main"
  fi
elif [[ "$MODE" == drill ]]; then
  [[ "$(git rev-parse --abbrev-ref HEAD)" == "$DRILL_BRANCH" ]] || die "this clone is not on $DRILL_BRANCH"
  # shellcheck disable=SC2034  # read by rekey_secrets_to_box
  REKEY_COMMIT_MESSAGE="drill: re-key the secrets to the drill box and set the drill settings ($HOST_ALIAS at $NEW_IP${SCAFFOLD_COMMIT:+, scaffold ${SCAFFOLD_COMMIT:0:12}})"
  rekey_secrets_to_box
  # Only the drill branch is pushed, and never with force.
  if ! secrets_on_branch "$SERVER_AGE_PUB" "$DRILL_BRANCH" \
     || [[ "$(git rev-parse HEAD)" != "$(git rev-parse "origin/$DRILL_BRANCH" 2>/dev/null)" ]]; then
    git push -q origin "HEAD:refs/heads/$DRILL_BRANCH" || die "could not push $DRILL_BRANCH to origin"
    secrets_on_branch "$SERVER_AGE_PUB" "$DRILL_BRANCH" || die "origin/$DRILL_BRANCH does not carry the re-key after the push"
  fi
  ok "the signed re-key and drill settings are on origin/$DRILL_BRANCH; main is unchanged"
else
  # shellcheck disable=SC2034  # read by rekey_secrets_to_box
  REKEY_COMMIT_MESSAGE="secrets: re-key to the rebuilt server and record its address ($HOST_ALIAS at $NEW_IP)"
  rekey_secrets_to_box
  if ! secrets_on_main "$SERVER_AGE_PUB"; then
    printf '\n%sCHECKPOINT (a person):%s push the signed re-key commit to main.\n' "$_C_YELLOW" "$_C_RESET"
    info "  git push origin HEAD:main"
    info "If main is protected, open a pull request with the commit instead, and merge it."
    info "The old server is gone, so replacing its key on main is correct. Then re-run the same command."
    exit 2
  fi
  ok "the re-key commit is on main; the deploy stage can render on the box"
fi

# The remote helper owns the state transitions. Its arguments are internal
# action names, the checked branch, a boolean and the fixed ledger options.
# A process that the last action left behind keeps the lock, because it may
# still be at work. The wait is for that one. Exit code 99: the lock was never
# free, so the action has not begun.
rebuild() {
  local rc=0
  ssh_box "sudo -n flock -w ${REBUILD_LOCK_WAIT:-60} -E 99 /run/vps-rebuild.lock bash -s -- $1 $rebuild_branch $FORCE_DATA${2:-}" < "$SCRIPT_DIR/lib/rebuild.sh" || rc=$?
  [[ $rc -ne 99 ]] || warn "Another step of a rebuild still holds /run/vps-rebuild.lock on the server, so this step has not begun. Wait a few minutes, and then run the same command again."
  return "$rc"
}
refused() {  # refused TEXT, after a rebuild action that failed
  local rc=$?
  [[ $rc -ne 99 ]] || exit 99
  die "$1"
}
data=pending
if [[ "$DRY_RUN" != 1 ]]; then
  read_restore_state || refused "could not verify the rebuild state and isolation"
  if [[ "$data" == replacing ]] && ! ((FORCE_DATA)); then
    die "the forced data restore was interrupted. Check the data before repeating --force-data"
  fi
  if ((STOP_BEFORE_DEPLOY == 0)) && [[ "$data" == pending || "$FORCE_DATA" == 1 ]] && gateway_record_missing; then
    # The first site play installs zstd on the server, and may not have run.
    if remote_test 'command -v zstd'; then ask_for_gateway_record server; else ask_for_gateway_record; fi
  fi
fi

# --- 5/11 the read-only deploy key ---------------------------------------------
# Bootstrap makes the key, and the first site play copies it to
# /etc/vps-scaffold/deploy-key, so the key is registered before that play.
# The run registers it with gh, read-only, and confirms it through GitHub's
# API, every time (docs/15 §9).
stage "5/11 Read-only deploy key"
if [[ "$DRY_RUN" == "1" ]] && ! ((BOOTSTRAPPED)); then
  info "[dry-run] would register the box's deploy key on GitHub with gh, read-only, or stop for a person to register it"
else
  ensure_deploy_key "$DEPLOY_URL"
fi

if [[ "$data" == pending || "$FORCE_DATA" == 1 ]]; then
  stage "6/11 Site hardening (release tree)"
  # AIDE can finish before a later task fails. Reapply the site on resume.
  if [[ "$DRY_RUN" != 1 ]] && remote_test 'sudo -n test -f /var/lib/aide/aide.db'; then
    ans scaffold/ansible/site-quick.yml -e "${ISOLATION_SETTINGS[*]}"
  else
    ans scaffold/ansible/site-first-run.yml -e trim_apply=true -e "${ISOLATION_SETTINGS[*]}"
  fi

  stage "7/11 Install restic and the backup units"
  # The site play already includes the backup role for SOPS backups.
  if [[ ! -f secrets/backup/config.env.sops ]]; then
    ans ansible/backup.yml -e "${ISOLATION_SETTINGS[*]}"
  fi
  release=new
  if [[ "$DRY_RUN" != 1 ]]; then
    release="$(rebuild prepare)" || refused "could not verify isolation before deploy"
  fi
  if ((STOP_BEFORE_DEPLOY)); then
    if [[ "$release" == new ]]; then
      stage "Stopped before the first deploy (--stop-before-deploy)"
      info "No app has started. Check anything else you want to, then re-run the same command without --stop-before-deploy to deploy."
    else
      stage "Stopped before deploy (--stop-before-deploy)"
      info "A release is already in place. Stopped before preparing it again."
    fi
    exit 0
  fi

  stage "8/11 Prepare the release tree (sudo vps-deploy --prepare-restore)"
  if [[ "$DRY_RUN" == 1 ]]; then
    run_box 'sudo -n vps-deploy --prepare-restore'
  else
    rebuild deploy || refused "could not prepare the release and verify isolation"
    remote_test 'sudo -n test -f /etc/restic/config.env' \
      || die "/etc/restic/config.env is missing after preparing the release, so there is nothing to restore from. Check secrets/backup/config.env.sops on the deployed branch."
  fi
elif ((STOP_BEFORE_DEPLOY)); then
  die "data already restored this rebuild"
fi

# --- 9/11 restore data from restic and start the stack ---------------------
# The rebuild starts the PostgreSQL containers needed to restore dumps.
# The rebuild records loaded before the normal deploy starts the stack.
# A failed start leaves the loaded phase in place for the next run.
stage "9/11 Restore data from backups"
if [[ "$data" != pending && "$FORCE_DATA" == 0 ]]; then
  skip "data already restored this rebuild"
elif gateway_record_missing; then
  # The checks before the long stages have asked already. This one keeps the
  # restore from starting without an answer.
  ask_for_gateway_record server
elif [[ "$DRY_RUN" == "1" ]]; then
  if [[ -n "$GATEWAY_LEDGER" ]]; then
    info "[dry-run] would copy the gateway ledger ($GATEWAY_LEDGER) to /root/restore-ledger/ on the box"
    info "[dry-run] would run: sudo RESTORE_NO_CONFIRM=true RESTORE_START_DATABASES=true /opt/backup/restore.sh --gateway-ledger-dir /root/restore-ledger (restore ALL; the gateway's ledger is put back before it starts)"
  else
    ((GATEWAY_GUARDED == 0)) || info "[dry-run] the gateway is restored without its ledger (--no-gateway-ledger, or none given)"
    info "[dry-run] would run: sudo RESTORE_NO_CONFIRM=true RESTORE_START_DATABASES=true /opt/backup/restore.sh (restore ALL)"
  fi
else
  ledger_arg=""
  if [[ -n "$GATEWAY_LEDGER" ]]; then
    run_box 'sudo -n rm -rf /root/restore-ledger && sudo -n install -d -m 0700 /root/restore-ledger'
    for f in "$LEDGER_STAGE"/*/revocations.jsonl; do
      v="$(basename "$(dirname "$f")")"
      # shellcheck disable=SC2029  # v is a checked volume name, expanded here on purpose
      ssh "${_SSH_OPTS[@]}" "$SSH_TARGET" "sudo -n install -d -m 0700 /root/restore-ledger/$v && sudo -n install -m 0600 /dev/stdin /root/restore-ledger/$v/revocations.jsonl" < "$f" \
        || die "could not copy the gateway ledger for $v to the box"
    done
    ledger_arg=" --gateway-ledger-dir /root/restore-ledger"
  fi
  ((NO_GATEWAY_LEDGER == 0)) || ledger_arg=" --no-gateway-ledger"
  info "restoring all services from the latest snapshots..."
  # A failed connection can mean the reply was lost after a good
  # restore. Use the record on the box before suggesting another run.
  data=uncertain
  rc=0
  rebuild restore "$ledger_arg" || rc=$?
  [[ $rc -ne 99 ]] || exit 99
  if [[ $rc -ne 0 ]]; then
    read_restore_state || :  # A failed lookup leaves data=uncertain.
    # A restored record can be the previous run's. Preparation has
    # already changed a previous loaded record to replacing.
    if [[ "$FORCE_DATA" == 1 && "$data" == restored ]]; then data=uncertain; fi
    FORCE_DATA=0
    die "could not confirm the data restore"
  fi
  data=loaded
  FORCE_DATA=0
  [[ -z "$ledger_arg" ]] || run_box 'sudo -n rm -rf /root/restore-ledger'
  ok "data restored"
fi

if [[ "$DRY_RUN" == 1 ]]; then
  run_box 'sudo -n vps-deploy'
elif [[ "$data" == loaded ]]; then
  rebuild start || refused "could not deploy and verify isolation"
  data=restored
fi

# --- 10/11 DNS cutover --------------------------------------------------------
smoke() {
  bash scripts/post-provision-smoke-test.sh "$SSH_TARGET" "$@" ${SSH_IDENTITY:+--identity "$SSH_IDENTITY"}
}
# report_open_sites HOSTS — say which sites answer with a public certificate.
# Caddy asks for the certificates once it has started, so a site can need a few
# minutes. One that does not answer never stops the rebuild: stage 11 checks.
report_open_sites() {
  local h waiting="$1" next until=$((SECONDS + ${OPEN_WAIT_SEC:-180}))
  while :; do
    next=""
    for h in $waiting; do
      curl -s -o /dev/null --connect-timeout 5 --max-time 15 --resolve "$h:443:$NEW_IP" "https://$h/" || next+="$h "
    done
    waiting="$next"
    [[ -n "$waiting" && $SECONDS -lt $until ]] || break
    sleep "${OPEN_RETRY_SEC:-10}"
  done
  if [[ -z "$waiting" ]]; then
    ok "The sites are open: every hostname answers at $NEW_IP with a public certificate."
  else
    warn "The server is open, but these hostnames do not answer with a public certificate yet: $waiting. Caddy keeps trying by itself."
  fi
}
if [[ "$MODE" == drill ]]; then
  stage "10/11 No DNS change (drill)"
  info "Leave DNS on production. Check the drill box by its address, not by the hostnames in DNS."
  if [[ "$DRY_RUN" != 1 ]]; then
    phase="$(rebuild status)" || refused "could not verify drill isolation"
    [[ "$phase" == restored ]] || die "could not verify drill isolation"
    domain="$(ssh_box "sudo -n sed -n 's/^DOMAIN=//p' /opt/deploy/.env" | tr -d '"')" || domain=""
    site="$(site_hosts "$domain" deployed | head -1)" || site=""
    if [[ -n "$domain" && -n "$site" ]]; then
      info "This command asks it for $site:"
      print_command curl -sk --resolve "$site:443:$NEW_IP" "https://$site/"
    fi
  fi
  export RESTORE_DRILL_IP="$NEW_IP"
elif [[ "$data" == live ]]; then
  skip "DNS cutover and deploy already complete"
elif [[ "$data" == open ]]; then
  skip "DNS cutover and deploy already complete; the sites are open"
else
  stage "10/11 DNS cutover (manual)"
  if [[ "$DRY_RUN" != 1 ]]; then
    smoke --access-only || die "the rebuilt server's access posture is weaker than the defaults and no exception is declared (docs/08, Declared access exceptions)"
  fi
  info "Point the apex and app subdomains at $NEW_IP, then re-run without --force-data."
  if [[ "$DRY_RUN" != 1 ]]; then
    # Check the names on the replacement, even if this clone has changed.
    domain="$(ssh_box "sudo -n sed -n 's/^DOMAIN=//p' /opt/deploy/.env" | tr -d '"')" || die "could not read the deployed domain"
    [[ "$domain" =~ ^[A-Za-z0-9][A-Za-z0-9.-]*$ ]] || die "missing or invalid deployed domain"
    hosts="$(site_hosts "$domain" deployed)" || die "could not read the deployed routes"
    [[ -n "$hosts" ]] || die "no site hosts in the deployed routes"
    ip6="$(ssh_box "ip -6 -o addr show scope global | awk '{print \$4}' | cut -d/ -f1 | head -1")"
    check_cutover_dns "$domain" "$NEW_IP" "$ip6" "$hosts"
    ((${#GATE_FAILS[@]} == 0)) || exit 2
    rebuild cutover || refused "could not verify the restored server before cutover"
  fi
  # Only a real rebuild can obtain public certificates or resume scheduled
  # work. The certificates need the containers' way out and nothing else of the
  # site play, which can take most of an hour, so that play comes after the
  # sites are open. The regular signed deploy replaces the temporary Caddy
  # container.
  ans scaffold/ansible/rebuild-open.yml
  if [[ "$DRY_RUN" != 1 ]]; then
    rebuild finish || refused "the deploy that opens the sites did not finish. The sites may be open already, but backups, automatic updates and alerts are still off. Run the same command again"
    data=open
    report_open_sites "$hosts"
  fi
fi

if [[ "$MODE" == real && "$data" != live ]]; then
  info "The rebuild continues with the site play, which can take most of an hour. It starts the backups, the automatic updates and the alerts again, which are still off."
  { ans scaffold/ansible/site-quick.yml && { [[ -f secrets/backup/config.env.sops ]] || ans ansible/backup.yml; }; } \
    || die "the site play did not finish. The sites are open, but backups, automatic updates and alerts can still be off. Correct the cause, then re-run"
  if [[ "$DRY_RUN" != 1 ]]; then
    rebuild settle || refused "could not record that the rebuild is complete"
    data=live
  fi
  if [[ "$DRY_RUN" != 1 ]] && inv_true notify_heartbeat_cloudwatch; then
    if aws configure export-credentials --format process 2>/dev/null | grep -q '"AccessKeyId": *"ASIA'; then
      run python3 scripts/heartbeat-setup.py enable
    else
      warn "no aws login session, so the CloudWatch heartbeat was not re-checked. It resumes by itself; to check it, run: aws login, then python3 scripts/heartbeat-setup.py enable"
    fi
  fi
fi

stage "11/11 Verify (smoke --strict)"
if [[ "$DRY_RUN" == "1" ]]; then
  info "[dry-run] would run: scripts/post-provision-smoke-test.sh $SSH_TARGET --require-backup --strict${SSH_IDENTITY:+ --identity $SSH_IDENTITY}"
else
  smoke --require-backup --strict || die "smoke test reported issues"
fi

stage "Done"
by_hand=""
if [[ "$DRY_RUN" != 1 ]]; then
  # Written by /opt/backup/restore.sh, perhaps in an earlier run of this script.
  if ! folders="$(ssh_box 'sudo -n sh -c "cat /var/lib/vps-backup/rebuild-folders 2>/dev/null || :"')"; then
    warn "The server did not say whether every folder was in its snapshot. Read /var/lib/vps-backup/rebuild-folders there."
  elif [[ -n "$folders" ]]; then
    warn "The folders of these snapshots and the folders that are backed up now differ:"
    while IFS= read -r line; do warn "  $line"; done <<< "$folders"
  fi
  by_hand="$(ssh_box 'sudo -n sh -c "cat /var/lib/vps-backup/rebuild-by-hand 2>/dev/null || :"')" \
    || by_hand="The server did not say whether every database is in its place. Read /var/lib/vps-backup/rebuild-by-hand there."
fi
# A site that had no certificate just after the opening is named again here.
[[ "$DRY_RUN" == 1 || -z "${hosts:-}" ]] || report_open_sites "$hosts"
if [[ -n "$by_hand" ]]; then
  warn "The rest of this run is done, but it is not complete. These databases are still open:"
  while IFS= read -r line; do warn "  $line"; done <<< "$by_hand"
  warn "Do what each line says, or put its copy in place, before people use the app again (scaffold/docs/09-recovery.md, \"Several copies of one database\"). Then delete /var/lib/vps-backup/rebuild-by-hand on the server and re-run this command."
  # The exit code of /opt/backup/restore.sh for the same case.
  exit 94
fi
if [[ "$MODE" == drill ]]; then
  ok "Drill complete. Record the time-to-serving in scaffold/docs/09-recovery.md (RTO log)."
  info "When you have finished with the drill box, destroy it at the provider, then remove the drill branch and this run's files:"
  info "  git push origin --delete $DRILL_BRANCH"
  info "  git switch main && git branch -D $DRILL_BRANCH"
  info "  rm -rf ansible/hosts backup/config.env backup/services $MARKER"
  info "Remove the drill box's deploy key from the repository's Settings, Deploy keys."
else
  ok "Rebuild complete. Record the time-to-serving in scaffold/docs/09-recovery.md (RTO log)."
  info "Delete ansible/hosts, backup/config.env, backup/services and $MARKER once the box serves,"
  info "and remove the old server's deploy key from the repository's Settings, Deploy keys."
fi
