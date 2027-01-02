#!/usr/bin/env bash
# shellcheck disable=SC2016  # box-side commands are single-quoted on purpose
# provision.sh — one-shot, idempotent, re-runnable full provision of a VPS.
#
# Chains the (already idempotent) scaffold plays + setup scripts into a single
# converging run: preflight (lib/preflight.sh: every check that can run
# before the server changes, in seconds, all findings at once) -> image verification + bootstrap -> AWS -> server key into SOPS ->
# deploy key -> hardening -> backups -> first deploy -> alerting -> recovery
# set -> strict verify. Re-running skips completed stages by inspecting real
# box/inventory/repo state. For a server that keeps its secrets in SOPS
# (docs/13-secrets.md); no plaintext secret is copied to the box.
#
# The server is built straight onto the release tree (docs/15): root fetches,
# verifies and exports each signed commit, and the box never holds a
# checkout. The inventory sets deploy_release_tree and deploy_repo_url, and
# may set restricted mode from the start (the plays then connect as admin).
#
# The first site play runs on the server itself, from the commit on main that
# root fetched and verified (docs/12, "The first site play"). Once stage 6 has
# started it, this computer may sleep or lose its connection: run the same
# command again to follow the play and finish the later stages.
#
# Prompts: the root credential (bootstrap, only when the provider gave a root
# password). After bootstrap the run re-encrypts the secrets to the server's
# new age key, commits, and pushes the commit to main itself (a fast-forward
# of its own commits only; a pull request when main is protected). It then
# registers the server's read-only deploy key with the operator's gh sign-in
# and confirms through GitHub's API that the key is read-only. Either step
# stops for a person only when GitHub refuses it, or when gh is missing or
# not signed in as a repository administrator (the preflight says so).
#
# Manual bookend (out of scope by design): create the VPS. DNS must point
# at it before the run: the preflight checks every site host. With
# --skip-dns-check the run finishes without DNS, and the server gets its
# certificates by itself once the records arrive (vps-dns-arrival).
# scripts/setup.sh walks through everything that comes before this script.
#
# Usage:
#   scripts/provision.sh [HOST_ALIAS] [options]
#     --dry-run                 preview every stage and list every failed gate;
#                               mutates nothing (read-only ssh checks still run)
#     --ask-pass                force root-password bootstrap (else auto-detected)
#     --no-ask-pass             stop if root refuses the key, and ask for no password
#     --aws-backup-bucket NAME  --aws-backup-user NAME   set up the restic bucket
#     --aws-logs-bucket NAME    --aws-logs-user NAME     set up the log-export bucket
#     --aws-profile NAME        --aws-region NAME        (for the AWS steps)
#     --skip-dns-check          do not require DNS to point at the box yet
#     --provider-account NAME   the account the provider set up for signing in
#                               (ubuntu, say). root must already accept your key.
#                               It is deleted, with its files, once admin's
#                               sign-in is proved
#     --retry-first-run         start the first site play again after one failed
#     --image-findings-reviewed carry on after reading the image verification
#                               report's findings (stage 1 stops on them)
#   HOST_ALIAS defaults to the first host in ansible/hosts.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091  # lives beside this file in scaffold/scripts/server/lib
# shellcheck source=lib/orchestrate.sh
source "$SCRIPT_DIR/lib/orchestrate.sh"
# shellcheck disable=SC1091  # lives beside this file in scaffold/scripts/server/lib
# shellcheck source=lib/preflight.sh
source "$SCRIPT_DIR/lib/preflight.sh"
cd "${SERVER_ROOT:-$SCRIPT_DIR/../../..}"

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//; $d'; }

DRY_RUN=0
FORCE_ASK_PASS=0
NO_ASK_PASS=0
AWS_BACKUP_BUCKET="" AWS_BACKUP_USER="" AWS_LOGS_BUCKET="" AWS_LOGS_USER=""
AWS_PROFILE="" AWS_REGION=""
SKIP_DNS=0
IMAGE_REVIEWED=false
export RETRY_FIRST_RUN=0   # read by first_run_stage (orchestrate.sh)
HOST_ARG=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --dry-run) DRY_RUN=1 ;;
    --ask-pass) FORCE_ASK_PASS=1 ;;
    --no-ask-pass) NO_ASK_PASS=1 ;;
    --aws-backup-bucket) AWS_BACKUP_BUCKET="$2"; shift ;;
    --aws-backup-user) AWS_BACKUP_USER="$2"; shift ;;
    --aws-logs-bucket) AWS_LOGS_BUCKET="$2"; shift ;;
    --aws-logs-user) AWS_LOGS_USER="$2"; shift ;;
    --aws-profile) AWS_PROFILE="$2"; shift ;;
    --aws-region) AWS_REGION="$2"; shift ;;
    --skip-dns-check) SKIP_DNS=1 ;;
    --provider-account)
      [[ "${2:-}" =~ ^[a-z_][a-z0-9_-]{0,31}$ && ! "$2" =~ ^(root|admin|deploy)$ ]] || die "--provider-account needs the name of the provider's own account, such as ubuntu"
      export PROVIDER_ACCOUNT="$2"; shift ;;
    --retry-first-run) RETRY_FIRST_RUN=1 ;;
    --image-findings-reviewed) IMAGE_REVIEWED=true ;;
    --skip-bundle|--force-bundle) die "$1 is retired: provision.sh keeps the recovery set in SOPS (secrets/recovery.sops); there is no bundle." ;;
    --*) die "unknown option: $1 (see --help)" ;;
    *) HOST_ARG="$1" ;;
  esac
  shift
done
export DRY_RUN
timings_init

on_exit() {
  local rc=$?
  preflight_cleanup
  timings_end "$rc"
  if [[ $rc -eq 2 ]]; then
    printf '\n%sStopped at a checkpoint:%s %s. Do the step above, then re-run the same command; completed stages skip.\n' \
      "$_C_YELLOW" "$_C_RESET" "${CURRENT_STAGE:-preflight}" >&2
  elif [[ $rc -ne 0 ]]; then
    printf '\n%sInterrupted at:%s %s — fix, then re-run the same command; completed stages skip.\n' \
      "$_C_YELLOW" "$_C_RESET" "${CURRENT_STAGE:-preflight}" >&2
  elif [[ "$DRY_RUN" == "1" && ${#GATE_FAILS[@]} -gt 0 ]]; then
    printf '\n%sDry run:%s %d gate(s) would stop a real run:\n' "$_C_YELLOW" "$_C_RESET" "${#GATE_FAILS[@]}" >&2
    local g; for g in "${GATE_FAILS[@]}"; do printf '  - %s\n' "$g" >&2; done
    exit 1
  fi
  return 0
}
trap on_exit EXIT

# --- 0/11 preflight + gates ------------------------------------------------
stage "0/11 Preflight + gates"
# A laptop that sleeps ends the run, so keep it awake from here to the end.
keep_awake
require_repo_root
require_inventory
require_cmd ansible-playbook ansible-galaxy ssh scp git python3 openssl sops age-keygen base64
ensure_galaxy
HOST_ALIAS="${HOST_ARG:-$(inv_host_alias)}"
[[ -n "$HOST_ALIAS" ]] || die "no host found in ansible/hosts"
check_ssh_settings
# The ssh checks connect as the plays do: the inventory's ansible_user (admin
# in restricted mode) at the alias's address, with the inventory's key.
use_inventory_identity
SSH_TARGET="$(connect_user)@$HOST_ALIAS"
export SSH_TARGET
BOX_IP="$(inv_get ansible_host)"
if is_placeholder "$BOX_IP" || [[ "$BOX_IP" == YOUR_SERVER_IP ]]; then
  gate_fail "ansible/hosts has no ansible_host for $HOST_ALIAS; set it to the VPS's IPv4 address."
fi
is_placeholder "$BOX_IP" || [[ "$BOX_IP" == YOUR_SERVER_IP ]] || UNRECORDED=gate_fail first_contact "$BOX_IP" "$HOST_ALIAS"
check_ssh_alias "$HOST_ALIAS"
git remote get-url origin >/dev/null 2>&1 || gate_fail "this repo has no git 'origin' remote; the re-key commit is pushed to it. Push the repo to GitHub (private) and add it as origin."
problem="$(release_tree_problem)"
[[ -z "$problem" ]] || gate_fail "$problem"
DEPLOY_URL="$(inv_value deploy_repo_url)"
[[ -n "$problem" ]] || check_github_cli "$DEPLOY_URL"
if [[ ! -f ansible/inventory.yml ]] && ! { deploy_reachable && [[ "$(first_run_state)" == finished ]]; }; then
  gate_fail "there is no ansible/inventory.yml. The first site play runs on the server and reads its settings from that file on main, so write it from scaffold/ansible/inventory/inventory.example.yml (docs/05, \"Where the inventory lives\"), commit it signed and push."
fi
check_signing
check_sops_ready
check_root_settings
check_ntfy_admin
seed_ntfy_token
check_data_class
validate_gates
# Everything that would go wrong late, found in seconds: the
# inventory's types, the tools, every play's syntax, a task delegated to this
# laptop, signing, GitHub, the secrets and a read-only look at the server
# (lib/preflight.sh). Each finding is a gate, listed with the rest below.
preflight_run
# A private image needs a login in secrets/registry/ before the first deploy.
if [[ "$DRY_RUN" == "1" ]]; then check_registry_access --no-decrypt; else check_registry_access; fi
if [[ "$SKIP_DNS" == "1" ]]; then
  warn "--skip-dns-check: DNS is not checked. Caddy requests the TLS certificates once every hostname resolves only to $BOX_IP"
elif [[ -n "$DOMAIN_VALUE" ]]; then
  ip6=""
  if deploy_reachable; then
    ip6="$(box_ipv6)"
  fi
  check_dns "$DOMAIN_VALUE" "$BOX_IP" "$ip6"
fi
gates_report
ok "host: $HOST_ALIAS ($BOX_IP)"
# This run's id on the site-play lock (orchestrate.sh, site_lock_holder_new).
site_lock_holder_new

# --- 1/11 image verification, then bootstrap ---------------------------------
# A new server's image is verified before anything is built on it
# (image-verify.yml, full mode): official sources and keys only, every
# package reinstalled from the archive and checked, then new SSH host keys and
# machine-id, which the play pins in known_hosts. The two plays run in one
# ansible-playbook call, so a root password is asked for once. A finding stops
# the run before bootstrap until --image-findings-reviewed.
stage "1/11 Verify the image, then bootstrap (users, deploy helper, server age key)"
if deploy_reachable; then
  skip "$(connect_user) reachable with sudo — the image was verified and bootstrap done on the first run"
else
  refuse_second_bootstrap
  askpass=()
  if [[ "$FORCE_ASK_PASS" == "1" ]]; then
    askpass=(--ask-pass)
  elif [[ "$DRY_RUN" == "1" ]]; then
    # A dry run does not try root's key: a refused try is a failed sign-in
    # that fail2ban counts once bootstrap starts it.
    info "[dry-run] would try root's key, then fall back to the root password"
  else
    # The preflight made this try already; a second refused key is one more
    # failed sign-in for fail2ban to count. The inventory's key is offered as
    # the plays offer it: new-server puts the admin key on root before the
    # first run.
    if [[ "$PF_ROOT_KEY" == yes ]]; then
      :
    elif [[ "$PF_ROOT_KEY" == no ]] || ! root_key_works; then
      [[ "$NO_ASK_PASS" == 0 ]] || die "$(root_key_problem) This run may not ask for a password (--no-ask-pass). Correct the cause, then run the same command again."
      askpass=(--ask-pass)
      info "root key login unavailable — will prompt for the root password"
    fi
  fi
  ans_as_root scaffold/ansible/image-verify.yml scaffold/ansible/bootstrap.yml \
    -e image_verify_mode=full -e "image_verify_findings_reviewed=$IMAGE_REVIEWED" \
    ${PROVIDER_ACCOUNT:+-e "{\"image_verify_expected_users\": [\"$PROVIDER_ACCOUNT\"]}"} ${askpass[@]+"${askpass[@]}"}
  deploy_reachable_reset
  # From here this clone never tries root's key on this server again.
  bootstrap_record
fi

# --- 2/11 deploy-access gate ----------------------------------------------
stage "2/11 Verify access (do not lock out)"
if deploy_reachable; then
  ok "$(connect_user) has passwordless sudo"
elif [[ "$DRY_RUN" == "1" ]]; then
  info "[dry-run] would verify $(connect_user)'s sudo once the box is bootstrapped"
else
  die "$(connect_user) cannot sudo on $HOST_ALIAS — refusing to harden (would lock you out). Check bootstrap output. $FAIL2BAN_NOTE."
fi

# --- 3/11 AWS setup --------------------------------------------------------
# The scripts write into SOPS (the backup key) and the inventory (the
# log-export key) and never print a secret.
stage "3/11 AWS setup (backups, log export and the dead-man heartbeat)"
if [[ -z "$AWS_BACKUP_BUCKET$AWS_LOGS_BUCKET" ]]; then
  skip "no --aws-* flags — assuming AWS is configured manually"
else
  aws_common=()
  [[ -n "$AWS_PROFILE" ]] && aws_common+=(--profile "$AWS_PROFILE")
  [[ -n "$AWS_REGION" ]] && aws_common+=(--region "$AWS_REGION")
  if [[ -n "$AWS_BACKUP_BUCKET" ]]; then
    [[ -n "$AWS_BACKUP_USER" ]] || die "--aws-backup-bucket needs --aws-backup-user"
    if [[ -f secrets/backup/config.env.sops ]] && sops_dotenv secrets/backup/config.env.sops 2>/dev/null | grep -q '^AWS_SECRET_ACCESS_KEY=.'; then
      skip "secrets/backup/config.env.sops already has AWS credentials"
    else
      run python3 scripts/aws-backup-setup.py --bucket "$AWS_BACKUP_BUCKET" --iam-user "$AWS_BACKUP_USER" "${aws_common[@]}"
      if [[ "$DRY_RUN" != "1" ]] && ! sops_dotenv secrets/backup/config.env.sops 2>/dev/null | grep -q '^AWS_SECRET_ACCESS_KEY=.'; then
        die "the backup access key is still unset: an older key exists on the IAM user and its secret cannot be read back. Delete that key in AWS and re-run."
      fi
    fi
  fi
  if [[ -n "$AWS_LOGS_BUCKET" ]]; then
    [[ -n "$AWS_LOGS_USER" ]] || die "--aws-logs-bucket needs --aws-logs-user"
    if is_placeholder "$(inv_get log_export_aws_access_key_id)"; then
      run python3 scripts/aws-logs-setup.py --bucket "$AWS_LOGS_BUCKET" --iam-user "$AWS_LOGS_USER" "${aws_common[@]}"
      if [[ "$DRY_RUN" != "1" ]] && is_placeholder "$(inv_get log_export_aws_access_key_id)"; then
        die "the log-export access key is still unset: an older key exists on the IAM user and its secret cannot be read back. Delete that key in AWS and re-run."
      fi
    else
      skip "ansible/hosts already has log_export creds"
    fi
  fi
fi

# The dead-man heartbeat is part of commissioning: the same aws login session
# makes the CloudWatch alarm, proves it with a test alarm that reaches ntfy,
# turns it on in the inventory and commits it (scripts/heartbeat-setup.py).
if inv_true notify_heartbeat_cloudwatch || ! is_placeholder "$(inv_get notify_deadman_url)" || inv_true notify_deadman_accept_none; then
  skip "the inventory already has a dead-man heartbeat (or waives it)"
else
  hb_args=()
  [[ -n "$AWS_PROFILE" ]] && hb_args+=(--profile "$AWS_PROFILE")
  [[ -n "$AWS_REGION" ]] && hb_args+=(--region "$AWS_REGION")
  run python3 scripts/heartbeat-setup.py enable --server "$HOST_ALIAS" ${hb_args[@]+"${hb_args[@]}"}
fi

# --- 4/11 secrets to the server's key, pushed to main ------------------------
# The box renders its own .env files from secrets/ at every deploy, with its
# own age key, and deploys only the signed tip of main. So every secrets file
# must be encrypted to that key and the commit must be on main before the
# first deploy. Nothing plaintext is copied. The run pushes only its own
# commits, as a fast-forward of main (push_rekey_commit).
stage "4/11 Encrypt the secrets to the server's key and push to main"
if [[ "$DRY_RUN" == "1" ]] && ! deploy_reachable; then
  info "[dry-run] would read the server's age key, put it in .sops.yaml, re-encrypt secrets/, commit, and push the commit to main (a pull request if main is protected)"
else
  rekey_secrets_to_box
  if [[ "$DRY_RUN" == "1" ]]; then
    info "[dry-run] would push this run's commits to main (a fast-forward only), or open a pull request if main is protected"
  elif secrets_on_main "$SERVER_AGE_PUB"; then
    # The preceding check fetched main. If a person merged a stopped
    # review, start the later inventory seal from that exact squash.
    if ! git merge-base --is-ancestor origin/main HEAD; then
      rekey_adopt_squash "$(github_repo_slug "$DEPLOY_URL")" "$(git rev-parse HEAD)" || _not_fast_forward
    fi
    ok "origin/main carries .sops.yaml and every secrets file encrypted to the server key"
  else
    push_rekey_commit "$(github_repo_slug "$DEPLOY_URL")"
    secrets_on_main "$SERVER_AGE_PUB" \
      || die "origin/main does not carry the secrets encrypted to the server key after the push. Check that this clone's commits include the re-key (git log origin/main..HEAD), then re-run the same command."
    ok "origin/main carries .sops.yaml and every secrets file encrypted to the server key"
  fi
fi

# --- 5/11 the read-only deploy key -------------------------------------------
# The release tree fetches with a read-only deploy key, which bootstrap makes
# and stage 6 copies to /etc/vps-scaffold/deploy-key, so the key
# is registered before that stage. The run registers it with gh and
# confirms through GitHub's API that it is read-only, every time, so a key
# someone gave write access is caught on any re-run.
stage "5/11 Read-only deploy key"
if [[ "$DRY_RUN" == "1" ]] && ! deploy_reachable; then
  info "[dry-run] would register the box's deploy key on GitHub with gh, read-only, and confirm it through GitHub's API"
else
  ensure_deploy_key "$DEPLOY_URL"
fi

# --- 6/11 site hardening (release tree) -----------------------------------
stage "6/11 Site hardening"
# A run of this script that was killed during a site play left the lock held.
deploy_reachable && site_lock_release_stale
if [[ "$DRY_RUN" == "1" ]] && ! deploy_reachable; then
  info "[dry-run] would run prepare-first-run.yml, then have the server run site-first-run.yml -e trim_apply=true itself (box not yet bootstrapped)"
else
  first_run_stage
  # A play that this run did not start: the account may still be there.
  remove_provider_account
fi

# --- 7/11 backups ----------------------------------------------------------
stage "7/11 Backups (restic timers)"
if [[ -f secrets/backup/config.env.sops ]]; then
  ans ansible/backup.yml
else
  warn "no secrets/backup/config.env.sops, so backups have nowhere to go yet: pass --aws-backup-bucket/--aws-backup-user (or run scripts/aws-backup-setup.py) and re-run. The strict check at the end fails until then."
fi

# --- 8/11 deploy the stack -------------------------------------------------
stage "8/11 First deploy from the release tree (sudo vps-deploy renders secrets/ on the box)"
# Caddy requests no certificate until every hostname resolves to this server. The server
# decides that by itself: when the records are there already, the check below
# starts Caddy without the hold and waits for the certificates.
NAMES="done"
if [[ "$DRY_RUN" == "1" ]]; then
  info "[dry-run] would deploy without requesting TLS certificates, and have the server check its DNS records every five minutes"
else
  hold_names
fi
run_box 'sudo -n vps-deploy'
if [[ "$DRY_RUN" != "1" ]]; then
  ssh_box 'sudo -n /usr/local/sbin/vps-dns-arrival check' || true
  NAMES="$(ssh_box 'sudo -n /usr/local/sbin/vps-dns-arrival status' 2>/dev/null)" || NAMES=unknown
  case "$NAMES" in
    done) ok "every hostname has its TLS certificate" ;;
    fault) warn "every hostname has its TLS certificate, but a site did not pass the deploy's probes. The server has sent an alert that names the hostname" ;;
    failing) warn "the server's check of its hostnames is failing, and it tries again every five minutes" ;;
    waiting) warn "waiting for DNS: some hostnames do not resolve only to $BOX_IP yet" ;;
    *) NAMES=certificates; warn "waiting for the TLS certificates of some hostnames" ;;
  esac
fi

# --- 9/11 ntfy token ---------------------------------------------------------
# The token is made on the laptop before the run (setup.sh ntfy-password), is
# declared to ntfy (NTFY_AUTH_USERS, NTFY_AUTH_TOKENS) and sits on the host line from the start,
# so the first site play (stage 6) already wrote it into notify.env. Nothing
# is minted from the container and no second site play runs. Only when the
# box's notify.env lacks the token (a server provisioned before this change,
# or a token added later) does the notify role alone run.
stage "9/11 ntfy token"
if is_placeholder "$(inv_get notify_ntfy_token)"; then
  if [[ "$DRY_RUN" == "1" ]]; then
    info "[dry-run] notify_ntfy_token is not in ansible/hosts yet; run bash scripts/setup.sh ntfy-password"
  else
    die "notify_ntfy_token is not in ansible/hosts. Run bash scripts/setup.sh ntfy-password, commit signed and push, then re-run."
  fi
elif deploy_reachable && alerts_wired; then
  skip "notify_ntfy_token set, and the box's notify.env carries it"
  if [[ "$DRY_RUN" != "1" ]]; then
    ntfy_token_accepted || die "the box's notify.env carries the alert token, but ntfy does not accept it. Check that secrets/apps/ntfy/.env.sops holds NTFY_AUTH_USERS and NTFY_AUTH_TOKENS (bash scripts/setup.sh ntfy-password), then re-deploy."
  fi
elif [[ "$DRY_RUN" == "1" ]]; then
  info "[dry-run] would run only the notify role (site-quick.yml --tags notify) to write the token into the box's notify.env"
else
  info "notify_ntfy_token is in ansible/hosts but not yet on the box; applying the notify role only"
  ans scaffold/ansible/site-quick.yml --tags notify
  alerts_wired || die "the notify role finished, but the box's /etc/vps-scaffold/notify.env does not carry notify_ntfy_token"
  ntfy_token_accepted || die "the box's notify.env carries the alert token, but ntfy does not accept it. Check that secrets/apps/ntfy/.env.sops holds NTFY_AUTH_USERS and NTFY_AUTH_TOKENS (bash scripts/setup.sh ntfy-password), then re-deploy."
fi

# --- 10/11 recovery set ----------------------------------------------------
stage "10/11 Recovery set (inventory sealed into secrets/recovery.sops)"
seal_inventory
[[ "$DRY_RUN" == "1" ]] || python3 "$SCRIPT_DIR/new-server" save-keys || warn "secrets/recovery.sops does not hold every key that a new computer would need; the lines above say why (scaffold/docs/09-recovery.md, \"A lost computer\")."
info "The recovery set is this repository plus the recovery age key: confirm the recovery key is in the password manager and not on this computer."

# --- 11/11 verify ----------------------------------------------------------
stage "11/11 Verify (smoke --strict)"
if [[ "$DRY_RUN" == "1" ]]; then
  info "[dry-run] would run: scripts/post-provision-smoke-test.sh $SSH_TARGET --require-backup --strict${SSH_IDENTITY:+ --identity $SSH_IDENTITY}"
else
  bash scripts/post-provision-smoke-test.sh "$SSH_TARGET" --require-backup --strict ${SSH_IDENTITY:+--identity "$SSH_IDENTITY"}
fi

stage "Done"
if [[ "$DRY_RUN" == "1" ]]; then
  ok "dry run complete"
else
  ok "$HOST_ALIAS provisioned on the release tree. Push any commits the run made (the recovery set)."
  [[ "$NAMES" == "done" ]] || info "Not every site is ready yet. The server checks again every five minutes, and sends an alert when every site answers. If a browser shows a certificate warning, close the page and wait."
  # new-server reads this line.
  names_ip6="$(box_ipv6)"
  info "names: $NAMES${names_ip6:+ $names_ip6}"
  inv_on_by_default deploy_restricted_mode || info "The deploy account still has sudo under the declared unrestricted-deploy exception (docs/08, Declared access exceptions)."
fi
