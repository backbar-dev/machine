#!/usr/bin/env bash
# setup.sh — the guided path to a first server, for a person or an assistant
# working with one. It changes nothing on its own: each run checks, in order,
# everything provision.sh needs, reports what is done, and gives the exact
# next action. Steps marked "a person" are human checkpoints (an account, a
# purchase, a passphrase, a decision); an assistant stops there and asks.
# When every step is done, it hands over to scripts/provision.sh.
#
#   bash scripts/setup.sh                 check every step; exit 0 when all done
#   bash scripts/setup.sh --json          the same checks, as one JSON object for an
#                                         assistant: each step's id, state (done, todo
#                                         or blocked-on-human), what is missing, the
#                                         remediation, and whether and why a person acts
#   bash scripts/setup.sh signing         set up SSH commit signing for this repo
#                                         (a person types the key's passphrase)
#   bash scripts/setup.sh seal-inventory  store ansible/hosts in secrets/recovery.sops
#   bash scripts/setup.sh gateway-keys [APP] [--new-gateway]
#                                         generate the sign-in gateway's SESSION_SECRET
#                                         and DATA_ENCRYPTION_KEY, and a new gateway's
#                                         TOTP_SETUP_CODE, into SOPS, unseen;
#                                         a key already set is left unchanged
#   bash scripts/setup.sh ntfy-password   generate ntfy's NTFY_ADMIN_PASSWORD and the host's
#                                         alert token into SOPS, unseen; a value
#                                         already set is left unchanged
#   bash scripts/setup.sh deploy-trigger  declare the user, topic and token with which a push
#                                         to GitHub starts a deploy, in SOPS and unseen
#   bash scripts/setup.sh age-keys [--recovery]
#                                         create this laptop's owner age key as a hybrid
#                                         post-quantum key, unless one exists; with
#                                         --recovery, also a new recovery key in a
#                                         temporary folder, for the password manager
#   bash scripts/setup.sh replace-recovery-key [--recovery-key-stored ENDING]
#                                         make a new recovery key, encrypt every file to it
#                                         in place of the old one, check them and commit
#
# Exit status: 0 all done, 3 a step is pending, 2 usage.
# See docs/03-provisioning-a-server.md.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091  # lives beside this file in scaffold/scripts/server/lib
# shellcheck source=lib/orchestrate.sh
source "$SCRIPT_DIR/lib/orchestrate.sh"
cd "${SERVER_ROOT:-$SCRIPT_DIR/../../..}"
export DRY_RUN=1   # the shared checks only read

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//; $d'; }

# --- setup.sh signing --------------------------------------------------------
do_signing() {
  local key="${1:-$HOME/.ssh/git-signing}"
  [[ -t 0 && -t 1 ]] || die "signing needs a person at a terminal to type the key's passphrase; ask them to run: bash scripts/setup.sh signing"
  if [[ ! -f "$key" ]]; then
    info "Creating an SSH signing key at $key. Choose a passphrase and keep it in your password manager."
    ssh-keygen -t ed25519 -C "git signing $(git config --get user.email || true)" -f "$key"
  fi
  if ssh-keygen -y -P '' -f "$key" >/dev/null 2>&1; then
    die "$key has no passphrase, so anyone who copies the file can sign as you. Add one (ssh-keygen -p -f $key), then run this again."
  fi
  git config gpg.format ssh
  git config user.signingkey "$key.pub"
  git config commit.gpgsign true
  git config tag.gpgsign true
  ok "this repo now signs every commit with $key.pub"
  info "Add the key to the agent once per session so git does not ask for the passphrase each time:"
  info "  ssh-add $key        (macOS: ssh-add --apple-use-keychain $key)"
  info "Add $key.pub on GitHub as a signing key (Settings, SSH and GPG keys, New SSH key, type Signing)."
  info "When you later turn on signed deploys (docs/05-access-model.md), add this line to the host's variables in ansible/hosts."
  info "Write it exactly as shown: a list in square brackets, with no quote marks outside the brackets. A value wrapped in outer quotes is read as one string and the play refuses it."
  info "  deploy_allowed_signers=[\"$(git config --get user.email || echo you@example.org) $(cut -d' ' -f1,2 "$key.pub")\"]"
}

# --- setup.sh gateway-keys ---------------------------------------------------
# The sign-in gateway needs two keys, each 32 random bytes written as 64 hex
# characters. SESSION_SECRET signs sessions; DATA_ENCRYPTION_KEY encrypts the
# TOTP seeds and break-glass tokens the gateway stores. Each comes from its own
# draw, never one derived from the other, so the two rotate separately. A key
# already set is never replaced, because a new DATA_ENCRYPTION_KEY makes what
# the gateway has stored unreadable. Each value goes from openssl to
# set-app-secret.sh through a pipe: it is never printed, logged or put on a
# command line. A gateway that has never run also gets AUTH_SIGNING_KEY, the
# Ed25519 seed that signs Remote-Assertion for the apps, and its public line in
# signing-keys.pub.
GATEWAY_KEYS=(SESSION_SECRET DATA_ENCRYPTION_KEY)

# settings_with_values <file>: print the name of every setting that holds a
# value in <file>, one per line (nothing when the file does not exist yet).
# Fails when the file cannot be decrypted. Only names leave the pipe.
settings_with_values() {
  [[ -f "$1" ]] || return 0
  sops_dotenv "$1" | sed -n 's/^\([A-Z][A-Z0-9_]*\)=..*$/\1/p'
}

# write_generated FILE KEY...: a new value for each KEY, all in one rename, so
# that a stop at any moment leaves either every one of them or none. The values
# pass through pipes only.
write_generated() {
  local f="$1" new="$1.new" key; shift
  mkdir -p "$(dirname "$f")"
  if [[ -f "$f" ]]; then
    cp "$f" "$new" || return 1
    for key in "$@"; do
      openssl rand -hex 32 | sed 's/.*/"&"/' \
        | sops set --input-type dotenv --output-type dotenv --value-stdin "$new" "[\"$key\"]" || { rm -f "$new"; return 1; }
    done
  else
    for key in "$@"; do printf '%s=' "$key"; openssl rand -hex 32; done \
      | sops --encrypt --input-type dotenv --output-type dotenv --filename-override "$f" /dev/stdin > "$new" \
      || { rm -f "$new"; return 1; }
  fi
  mv "$new" "$f"
}

# signing_key_file SECRETS-FILE APP HOW: the public line of AUTH_SIGNING_KEY in
# apps/APP/signing-keys.pub. HOW is write, which adds a missing line, or check,
# which only reports it. No other line of that file is changed.
signing_key_file() {
  local f="$1" app="$2" how="$3" pub="apps/$2/signing-keys.pub" line keys="" why
  if ! line="$(sops_dotenv "$f" | sed -n 's/^AUTH_SIGNING_KEY=//p' | signing_key_line)"; then
    why="Either this computer's openssl cannot make Ed25519 keys (macOS: brew install openssl@4), or AUTH_SIGNING_KEY in $f is not 64 hex characters, or $f could not be decrypted."
    [[ "$how" == check ]] || die "gateway-keys could not make the public line of AUTH_SIGNING_KEY, so $pub is unchanged. $why"
    warn "gateway-keys could not check whether $pub lists the public line of AUTH_SIGNING_KEY. $why"
    return 0
  fi
  if [[ -L "$pub" || ( -e "$pub" && ! -f "$pub" ) ]]; then
    die "$pub is not an ordinary file. Remove it, and run this command again."
  fi
  if [[ -f "$pub" ]]; then
    keys="$(tr -d '\r' < "$pub" | awk '!/^[[:space:]]*(#|$)/ { print $1, $2 }')" || die "$pub could not be read."
  fi
  if grep -qxF -- "$line" <<< "$keys"; then
    :
  elif [[ "$how" == check ]]; then
    warn "$f has an AUTH_SIGNING_KEY, but $pub does not list its public line, so the apps cannot check what this gateway signs. Run bash scripts/setup.sh gateway-keys $app --public-line, which adds the line, then commit $pub signed."
  else
    if ! {
      if [[ -f "$pub" ]]; then
        awk 1 "$pub"  # ends the last line, if it has no line break
      else
        echo "# The public keys of this gateway's Remote-Assertion (scaffold/docs/07-auth.md, \"Signed identity\")."
      fi
      printf '%s\n' "$line"
    } > "$pub.new" || ! mv "$pub.new" "$pub"; then
      die "$pub could not be written."
    fi
    ok "The public line of AUTH_SIGNING_KEY has been written to $pub"
  fi
  if grep -vxF -- "$line" <<< "$keys" | grep -q .; then
    warn "$pub also lists a key other than this gateway's AUTH_SIGNING_KEY, and the apps accept what any listed key signs. If this repository was copied from another server, remove the other server's line and commit $pub signed. If you are changing this gateway's key, keep the line until the change is finished."
  fi
}

do_gateway_keys() {
  local app=auth new_gateway=0 public_line=0 f held have key
  while (($#)); do
    case "$1" in
      --new-gateway) new_gateway=1 ;;
      --public-line) public_line=1 ;;
      -*) die "gateway-keys: unknown option $1" ;;
      *) app="$1" ;;
    esac
    shift
  done
  [[ "$app" =~ ^auth(-[a-z0-9][a-z0-9-]*)?$ ]] \
    || die "gateway-keys: '$app' is not a gateway. A gateway's folder is apps/auth/ or apps/auth-<name>/."
  [[ -d "apps/$app" ]] || die "gateway-keys: there is no apps/$app/ folder in this repo."
  command -v openssl >/dev/null || die "gateway-keys: openssl is not installed."
  command -v sops >/dev/null || die "gateway-keys: sops is not installed (macOS: brew install sops age)."
  f="secrets/apps/$app/.env.sops"
  # Every answer below to "is it already set?" comes from this one reading, so
  # that a decryption that fails later is never read as a missing value.
  held="$(settings_with_values "$f")" \
    || die "$f could not be decrypted on this computer, so nothing was written. Check that the owner's age key is in place (secrets/README.md)."
  if ((public_line)); then
    grep -qx AUTH_SIGNING_KEY <<< "$held" || die "gateway-keys: $f has no AUTH_SIGNING_KEY, so there is no public line to write."
    signing_key_file "$f" "$app" write
    return
  fi
  have="$(grep -xF -e SESSION_SECRET -e DATA_ENCRYPTION_KEY <<< "$held" || true)"
  # A gateway that has already run with SESSION_SECRET alone stored its
  # secrets under a key derived from SESSION_SECRET. A new key would leave
  # them unreadable, so a person must say that this gateway has never run.
  if grep -qx SESSION_SECRET <<< "$have" && ! grep -qx DATA_ENCRYPTION_KEY <<< "$have" && ((new_gateway == 0)); then
    die "$f has a SESSION_SECRET but no DATA_ENCRYPTION_KEY. If this gateway has already run, the TOTP seeds and break-glass tokens it stored are encrypted under a key derived from SESSION_SECRET, and a new DATA_ENCRYPTION_KEY would make them unreadable; ask the gateway's maintainers how to move them to a key of their own. If this gateway has never run, run this again with --new-gateway."
  fi
  local -a new_keys=()
  for key in "${GATEWAY_KEYS[@]}"; do
    if grep -qx "$key" <<< "$have"; then
      ok "$key is already set in $f and has been left unchanged"
    else
      new_keys+=("$key")
    fi
  done
  # A gateway that has never run also needs a code for its first
  # administrator's authenticator. Interlock stops accepting the code once any
  # administrator has one, so a gateway that already had its keys gets none.
  # The gateway's demonstration build has no administrators, and does not start
  # with the setting.
  if { [[ -z "$have" ]] || ((new_gateway)); } && ! grep -qx TOTP_SETUP_CODE <<< "$held" \
     && ! grep -qsE '^[[:space:]]*(-[[:space:]]*)?["'"'"']?DEMO_MODE["'"'"']?[[:space:]]*[=:]' "apps/$app/docker-compose.yml" \
     && ! grep -qx DEMO_MODE <<< "$held"; then
    new_keys+=(TOTP_SETUP_CODE)
  fi
  # A gateway without any key has never signed for an app, so it gets the key
  # that signs Remote-Assertion too. RFC 8037's example shows first that this
  # openssl can make the public line.
  if [[ -z "$have" ]] && ! grep -qx AUTH_SIGNING_KEY <<< "$held"; then
    [[ "$(printf '9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60' | signing_key_line)" \
       == "kPrK_qmxVWaYVA9wwBF6Iuo3vVzz7TxHCTwXBygrS4k 11qYAYKxCrfVS_7TyWQHOg7hcvPapiMlrwIaaPcHURo" ]] \
      || die "gateway-keys: the openssl on this computer cannot make Ed25519 keys, so nothing was written. Install OpenSSL 1.1.1 or later (macOS: brew install openssl@4)."
    new_keys+=(AUTH_SIGNING_KEY)
  fi
  if ((${#new_keys[@]})); then
    write_generated "$f" "${new_keys[@]}" || die "gateway-keys could not write ${new_keys[*]} to $f, so $f is unchanged; see the message above."
    for key in "${new_keys[@]}"; do
      if [[ "$key" == TOTP_SETUP_CODE ]]; then
        ok "TOTP_SETUP_CODE has been generated and written to $f. The first administrator needs it once (scaffold/docs/07-auth.md)"
      else
        ok "$key has been generated and written to $f"
      fi
    done
  fi
  # After the seed, so that new-server's next run finishes a run that stopped
  # between the two. The files of a server that already runs are only checked.
  if [[ " ${new_keys[*]-} " == *" AUTH_SIGNING_KEY "* ]] || grep -qx AUTH_SIGNING_KEY <<< "$held"; then
    if [[ -z "$have" ]] || ((new_gateway)); then signing_key_file "$f" "$app" write; else signing_key_file "$f" "$app" check; fi
  fi
  info "Commit $f and any change in apps/$app/ signed, and push. The next deploy gives the keys to the gateway."
}

# --- setup.sh ntfy-password --------------------------------------------------
# The host's alert token belongs to ntfy's admin user. ntfy v2.38.3 reads a
# declared token (NTFY_AUTH_TOKENS) only for a user declared in its own
# configuration (NTFY_AUTH_USERS, with a bcrypt hash): a user made with the CLI
# is refused at start-up ("user admin is not provisioned"). So this makes, on
# the laptop and unseen: the admin password (NTFY_ADMIN_PASSWORD), its bcrypt
# hash (NTFY_AUTH_USERS, single-quoted so Compose keeps the $ signs), the token
# (NTFY_AUTH_TOKENS=admin:tk_...) in secrets/apps/ntfy/.env.sops, and the same
# token as the site play's notify_ntfy_token in secrets/host/vars.env.sops. The
# first site play then carries the token and provision.sh runs no second play.
# Values pass through pipes and are never shown or put on a command line; a
# value already set is never replaced.

# ntfy_bcrypt — read a password on stdin, print its bcrypt hash ($2a$, cost 10).
ntfy_bcrypt() {
  local h
  if command -v htpasswd >/dev/null 2>&1; then
    h="$(htpasswd -niBC 10 admin | cut -d: -f2-)" || return 1
  elif python3 -c 'import bcrypt' 2>/dev/null; then
    h="$(python3 -c 'import bcrypt,sys; print(bcrypt.hashpw(sys.stdin.buffer.read().rstrip(b"\n"), bcrypt.gensalt(10)).decode())')" || return 1
  else
    return 1
  fi
  # shellcheck disable=SC2016  # a sed pattern, not an expansion
  printf '%s' "$h" | sed 's/^\$2[bxy]\$/$2a$/'
}

do_ntfy_password() {
  local f=secrets/apps/ntfy/.env.sops names="" host="" tok="" pw="" hash="" made=0
  [[ -d apps/ntfy ]] || die "ntfy-password: there is no apps/ntfy/ folder in this repo."
  command -v openssl >/dev/null || die "ntfy-password: openssl is not installed."
  command -v sops >/dev/null || die "ntfy-password: sops is not installed (macOS: brew install sops age)."
  command -v htpasswd >/dev/null 2>&1 || python3 -c 'import bcrypt' 2>/dev/null \
    || die "ntfy-password: neither htpasswd (apache2-utils) nor Python's bcrypt module is installed, so ntfy's admin password cannot be hashed."
  if [[ -f "$f" ]]; then
    names="$(sops_dotenv "$f" | sed -n 's/^\([A-Z][A-Z0-9_]*\)=..*$/\1/p')" \
      || die "$f could not be decrypted on this computer, so nothing was written. Check that the owner's age key is in place (secrets/README.md)."
  fi
  if [[ -f secrets/host/vars.env.sops ]]; then
    host="$(sops_dotenv secrets/host/vars.env.sops | sed -n 's/^\([a-z][a-z0-9_]*\)=..*$/\1/p')" \
      || die "secrets/host/vars.env.sops could not be decrypted on this computer, so nothing was written. Check that the owner's age key is in place (secrets/README.md)."
  fi
  if grep -qx NTFY_ADMIN_PASSWORD <<< "$names"; then
    ok "NTFY_ADMIN_PASSWORD is already set in $f and has been left unchanged"
  else
    pw="$(openssl rand -base64 33)"
    printf '%s' "$pw" | SERVER_ROOT="$PWD" bash "$SCRIPT_DIR/set-app-secret.sh" ntfy NTFY_ADMIN_PASSWORD >/dev/null \
      || die "set-app-secret.sh could not write NTFY_ADMIN_PASSWORD to $f; see its message above."
    ok "NTFY_ADMIN_PASSWORD has been generated and written to $f"
    made=1
  fi
  # The hash is of the password, so a password made now always gets a new hash,
  # even where NTFY_AUTH_USERS is already set; otherwise ntfy would keep a hash
  # that no longer matches. An existing password with a hash is left alone.
  if [[ -z "$pw" ]] && grep -qx NTFY_AUTH_USERS <<< "$names"; then
    ok "NTFY_AUTH_USERS is already set in $f and has been left unchanged"
  else
    [[ -n "$pw" ]] || pw="$(sops_dotenv "$f" | sed -n 's/^NTFY_ADMIN_PASSWORD=//p' | head -1)"
    hash="$(printf '%s\n' "$pw" | ntfy_bcrypt)" && [[ "$hash" == \$2a\$* ]] \
      || die "ntfy-password: the admin password could not be hashed."
    printf "'admin:%s:admin'" "$hash" | SERVER_ROOT="$PWD" bash "$SCRIPT_DIR/set-app-secret.sh" ntfy NTFY_AUTH_USERS >/dev/null \
      || die "set-app-secret.sh could not write NTFY_AUTH_USERS to $f; see its message above."
    ok "NTFY_AUTH_USERS has been generated and written to $f"
    made=1
  fi
  pw="" hash=""
  if grep -qx notify_ntfy_token <<< "$host" && grep -qx NTFY_AUTH_TOKENS <<< "$names"; then
    ok "the alert token is already set in $f and secrets/host/vars.env.sops and has been left unchanged"
  else
    if grep -qx notify_ntfy_token <<< "$host"; then
      tok="$(sops_dotenv secrets/host/vars.env.sops | sed -n 's/^notify_ntfy_token=//p' | head -1)"
    else
      # ntfy wants tk_ and 29 characters from a-z0-9: 32 in all.
      tok="tk_$(openssl rand -hex 15 | cut -c1-29)"
    fi
    printf '%s' "$tok" | SERVER_ROOT="$PWD" bash "$SCRIPT_DIR/set-app-secret.sh" --host notify_ntfy_token >/dev/null \
      || die "set-app-secret.sh could not write notify_ntfy_token to secrets/host/vars.env.sops; see its message above."
    printf 'admin:%s' "$tok" | SERVER_ROOT="$PWD" bash "$SCRIPT_DIR/set-app-secret.sh" ntfy NTFY_AUTH_TOKENS >/dev/null \
      || die "set-app-secret.sh could not write NTFY_AUTH_TOKENS to $f; see its message above."
    tok=""
    ok "the alert token has been generated and written to $f and secrets/host/vars.env.sops"
    made=1
  fi
  ((made == 0)) || info "Commit $f and secrets/host/vars.env.sops signed and push. The first deploy declares the admin user and its token to ntfy."
}

# --- setup.sh deploy-trigger -------------------------------------------------
# Push-to-deploy: GitHub's Deploy Ping workflow publishes to an ntfy topic, and
# the server's deploy-trigger service listens on it. This declares the user
# deploy-trigger to ntfy with that topic alone (NTFY_AUTH_USERS,
# NTFY_AUTH_ACCESS) and one token (NTFY_AUTH_TOKENS), and gives the site play
# the same topic and token. A topic and token that the site play already has are
# kept, and any other token or topic declared for the user is removed. Nobody
# signs in with the user's password, so it is not stored.

# others_than_trigger LIST - ntfy's comma-separated list without the entries of
# deploy-trigger.
others_than_trigger() { tr ',' '\n' <<< "$1" | sed '/^ *deploy-trigger:/d' | paste -sd, -; }

do_deploy_trigger() {
  local f=secrets/apps/ntfy/.env.sops h=secrets/host/vars.env.sops app="" host="" users="" tokens="" access="" url="" tok="" topic="" hash="" domain=""
  [[ -d apps/ntfy ]] || die "deploy-trigger: there is no apps/ntfy/ folder in this repo."
  command -v openssl >/dev/null || die "deploy-trigger: openssl is not installed."
  command -v sops >/dev/null || die "deploy-trigger: sops is not installed (macOS: brew install sops age)."
  [[ -f "$f" && -f "$h" ]] || die "deploy-trigger: run bash scripts/setup.sh ntfy-password first."
  { app="$(sops_dotenv "$f")" && host="$(sops_dotenv "$h")"; } \
    || die "$f and $h could not both be decrypted on this computer, so nothing was written. Check that the owner's age key is in place (secrets/README.md)."
  users="$(sed -n "s/^NTFY_AUTH_USERS='\(..*\)'\$/\1/p" <<< "$app")"
  tokens="$(sed -n 's/^NTFY_AUTH_TOKENS=//p' <<< "$app")"
  access="$(sed -n 's/^NTFY_AUTH_ACCESS=//p' <<< "$app")"
  url="$(sed -n 's/^deploy_push_trigger_url=//p' <<< "$host")"
  tok="$(sed -n 's/^deploy_push_trigger_token=//p' <<< "$host")"
  app="" host=""
  [[ -n "$users" && -n "$tokens" ]] || die "deploy-trigger: run bash scripts/setup.sh ntfy-password first."
  [[ "$tokens" != [\'\"]* && "$access" != [\'\"]* ]] || die "deploy-trigger: NTFY_AUTH_TOKENS or NTFY_AUTH_ACCESS in $f starts with a quotation mark, so nothing was written. Write the value again without quotation marks (bash scripts/set-app-secret.sh --prompt ntfy <name>), then run this again."
  topic="${url##*/}"
  [[ -n "$topic" ]] || { topic="deploy-$(openssl rand -hex 8)"; url="http://127.0.0.1:8080/$topic"; }
  [[ "$topic" =~ ^[-_A-Za-z0-9]{1,64}$ ]] || die "deploy-trigger: deploy_push_trigger_url in $h does not end in an ntfy topic."
  [[ -n "$tok" ]] || tok="tk_$(openssl rand -hex 15 | cut -c1-29)"
  if [[ ",$users" != *",deploy-trigger:"* ]]; then
    hash="$(openssl rand -base64 33 | ntfy_bcrypt)" && [[ "$hash" == \$2a\$* ]] \
      || die "deploy-trigger: the user's password could not be hashed. Install htpasswd (apache2-utils) or Python's bcrypt module."
    users+=",deploy-trigger:$hash:user"
  fi
  # Only the present token and topic stay declared: ntfy drops a declared token
  # or topic once it is no longer declared.
  tokens="$(others_than_trigger "$tokens")"
  access="$(others_than_trigger "$access")"
  tokens="${tokens:+$tokens,}deploy-trigger:$tok"
  access="${access:+$access,}deploy-trigger:$topic:rw"
  # The users go first: ntfy does not start with a token for an unknown user.
  { printf "'%s'" "$users" | SERVER_ROOT="$PWD" bash "$SCRIPT_DIR/set-app-secret.sh" ntfy NTFY_AUTH_USERS \
      && printf '%s' "$access" | SERVER_ROOT="$PWD" bash "$SCRIPT_DIR/set-app-secret.sh" ntfy NTFY_AUTH_ACCESS \
      && printf '%s' "$tokens" | SERVER_ROOT="$PWD" bash "$SCRIPT_DIR/set-app-secret.sh" ntfy NTFY_AUTH_TOKENS \
      && printf '%s' "$url" | SERVER_ROOT="$PWD" bash "$SCRIPT_DIR/set-app-secret.sh" --host deploy_push_trigger_url \
      && printf '%s' "$tok" | SERVER_ROOT="$PWD" bash "$SCRIPT_DIR/set-app-secret.sh" --host deploy_push_trigger_token
  } >/dev/null || die "set-app-secret.sh could not write every value to $f and $h; see its message above. Run this again before you commit."
  users="" tokens="" hash="" tok=""
  ok "the deploy-trigger user, its topic and its token are in $f and $h"
  domain="$(sops_dotenv secrets/.env.sops 2>/dev/null | sed -n 's/^DOMAIN=//p' | head -1)" || domain=""
  info "1. Set deploy_push_trigger: true in ansible/inventory.yml, commit it with both files, signed, and push. ntfy needs its public route (apps/ntfy/README.md), so that GitHub can reach it."
  info "2. Give GitHub the same topic and token. Neither command shows them:"
  info "  sops -d --input-type dotenv --output-type dotenv $h | sed -n 's|^deploy_push_trigger_url=.*/|https://ntfy.${domain:-<domain>}/|p' | gh secret set NTFY_DEPLOY_URL"
  info "  sops -d --input-type dotenv --output-type dotenv $h | sed -n 's/^deploy_push_trigger_token=//p' | gh secret set NTFY_DEPLOY_TOKEN"
  info "3. Once the server has deployed the commit, run sudo vps-host-apply --notes-done on the server, so that the server uses the same topic and token. The command also accepts any other host change that waits for a person."
}

# --- setup.sh age-keys -------------------------------------------------------
# The owner and recovery keys are age keys, the same for every server
# (docs/13-secrets.md). New keys are hybrid post-quantum keys: ML-KEM-768
# with X25519, written age1pq1... (age 1.3.0 or later, read by sops 3.12.0 or
# later). An owner key that already exists, hybrid or classical, is never
# replaced: replacing it is a re-key of every server repo (docs/post-quantum-plan.md). The
# recovery key is made only on request, in a fresh temporary folder, because
# it belongs in the password manager and nowhere on this laptop.
age_keygen_has_pq() {
  local v
  v="$(age-keygen --version 2>/dev/null || true)"
  [[ "$v" =~ ^v?([0-9]+)\.([0-9]+) ]] || return 1
  (( BASH_REMATCH[1] > 1 || (BASH_REMATCH[1] == 1 && BASH_REMATCH[2] >= 3) ))
}

do_age_keys() {
  local recovery=0 kf dir pub
  while (($#)); do
    case "$1" in
      --recovery) recovery=1 ;;
      *) die "age-keys: unknown argument $1" ;;
    esac
    shift
  done
  command -v age-keygen >/dev/null || die "age-keys: age is not installed (macOS: brew install sops age)."
  age_keygen_has_pq || die "age-keys: age-keygen $(age-keygen --version 2>/dev/null || echo '(unknown version)') cannot make hybrid post-quantum keys; install age 1.3.0 or later (macOS: brew upgrade age)."
  kf="${SOPS_AGE_KEY_FILE:-$HOME/.config/sops/age/keys.txt}"
  if [[ -f "$kf" ]]; then
    pub="$(age-keygen -y "$kf" 2>/dev/null | head -1 || true)"
    if [[ "$pub" == age1pq1* ]]; then
      ok "the owner key in $kf is a hybrid post-quantum key and has been left unchanged"
    else
      ok "the owner key in $kf has been left unchanged"
      warn "it is a classical X25519 key; moving to a hybrid key means re-keying every server repo that names it (scaffold/docs/post-quantum-plan.md)"
    fi
  else
    mkdir -p "$(dirname "$kf")"
    (umask 077 && age-keygen -pq -o "$kf" 2>/dev/null) || die "age-keys: age-keygen could not write $kf"
    ok "a hybrid post-quantum owner key has been written to $kf"
    [[ -n "${SOPS_AGE_KEY_FILE:-}" ]] || info "Set SOPS_AGE_KEY_FILE=$kf in your shell profile."
  fi
  info "The owner public key, for .sops.yaml: $(age-keygen -y "$kf" | cut -c1-24)… (age-keygen -y $kf prints it in full)"
  if ((recovery)); then
    # new-server names a folder that a restart does not empty.
    dir="$(mktemp -d ${RECOVERY_KEY_DIR:+"$RECOVERY_KEY_DIR/recovery.XXXXXX"})"
    (umask 077 && age-keygen -pq -o "$dir/recovery-key.txt" 2>/dev/null) || die "age-keys: age-keygen could not write the recovery key"
    ok "a hybrid post-quantum recovery key has been written to $dir/recovery-key.txt"
    info "Store the whole file in the password manager, put its public key in .sops.yaml, then delete the folder: rm -r $dir"
    info "The recovery public key: age-keygen -y $dir/recovery-key.txt"
  fi
}

# --- setup.sh replace-recovery-key --------------------------------------------
do_replace_recovery_key() {
  command -v sops >/dev/null || die "replace-recovery-key: sops is not installed (macOS: brew install sops age)."
  command -v age-keygen >/dev/null || die "replace-recovery-key: age is not installed (macOS: brew install sops age)."
  age_keygen_has_pq || die "replace-recovery-key: this age-keygen cannot make hybrid post-quantum keys; install age 1.3.0 or later (macOS: brew upgrade age)."
  exec python3 -I "$SCRIPT_DIR/replace-recovery-key.py" "$@"
}

case "${1:-}" in
  -h|--help) usage; exit 0 ;;
  replace-recovery-key) shift; do_replace_recovery_key "$@" ;;
  age-keys) shift; do_age_keys "$@"; exit 0 ;;
  signing) shift; do_signing "$@"; exit 0 ;;
  seal-inventory)
    require_inventory
    HOST_ALIAS="$(inv_host_alias)"; export HOST_ALIAS; DRY_RUN=0; seal_inventory; exit 0 ;;
  gateway-keys) shift; require_repo_root; do_gateway_keys "$@"; exit 0 ;;
  ntfy-password) shift; (($# == 0)) || { usage >&2; exit 2; }; require_repo_root; do_ntfy_password; exit 0 ;;
  deploy-trigger) shift; (($# == 0)) || { usage >&2; exit 2; }; require_repo_root; do_deploy_trigger; exit 0 ;;
  --json) JSON=1 ;;
  "") ;;
  *) usage >&2; exit 2 ;;
esac

# --- the checklist -----------------------------------------------------------
# step <id> <title> <who> <check function...>: run the check; its gate
# messages become the step's to-do list. who is "you" (the assistant can do
# it) or "a person" (a human checkpoint). step_meta gives each id what the
# --json output adds: who acts (you, person, or person-then-you), the exact
# command that settles the step, the doc that explains it, and why a person
# must act.
JSON="${JSON:-0}"
PENDING=0 NEXT="" NEXT_ID="" STEPS_JSON=()

# A fresh clone can have the tracked inventory without the local file provision.sh needs.
tracked_inventory_only() {
  [[ -f ansible/inventory.yml && ! -f ansible/hosts ]]
}

step_meta() {
  ACTOR=you CMD="" DOC="scaffold/docs/03-provisioning-a-server.md" WHY=""
  case "$1" in
    tools) DOC="scaffold/docs/01-prerequisites.md" ;;
    signing) ACTOR=person CMD="bash scripts/setup.sh signing"
      WHY="The signing key's passphrase belongs to the person, who types it at a terminal." ;;
    codeowners) ;;
    encryption-keys) ACTOR=person DOC="secrets/README.md"
      WHY="The owner and recovery keys belong to people, and only a person keeps the recovery key." ;;
    recovery-key-offline) ACTOR=person DOC="secrets/README.md"
      WHY="Only a person can store the recovery key in the password manager." ;;
    inventory) ACTOR=person-then-you
      if tracked_inventory_only; then
        DOC="scaffold/docs/12-applying-scaffold-updates.md"
        WHY="The server operator handles provisioning and host updates."
      else
        WHY="Buying the VPS is a purchase, and the data class is a decision about what the server may hold."
      fi ;;
    domain) CMD="printf '%s' <domain> | bash scripts/set-app-secret.sh --root DOMAIN" ;;
    ntfy-password) CMD="bash scripts/setup.sh ntfy-password" ;;
    outside-services) ACTOR=person
      WHY="The heartbeat monitor and the AWS account are accounts that a person holds." ;;
    email) ACTOR=person-then-you CMD="python3 scripts/aws-ses-setup.py"
      WHY="A person requests SES production access in the AWS console." ;;
    gateway-keys) CMD="bash scripts/setup.sh gateway-keys" ;;
    dns) ACTOR=person
      WHY="DNS records are changed at the domain's DNS host, under a person's account." ;;
  esac
}

# json_str <text>: <text> as a JSON string, with control characters removed.
json_str() {
  local s
  s="$(printf '%s' "$1" | LC_ALL=C tr -d '\000-\010\013\014\016-\037')"
  s="${s//\\/\\\\}"; s="${s//\"/\\\"}"; s="${s//$'\t'/\\t}"; s="${s//$'\n'/\\n}"; s="${s//$'\r'/\\r}"
  printf '"%s"' "$s"
}

step() {
  local id="$1" title="$2" who="$3"; shift 3
  local before=${#GATE_FAILS[@]} i
  if (( JSON )); then
    "$@" >/dev/null 2>&1 || true
  else
    printf '\n%s%s%s\n' "$_C_BOLD" "$title" "$_C_RESET"
    "$@" 2>/dev/null || true
  fi
  local failed=$(( ${#GATE_FAILS[@]} > before ))
  if (( failed )); then
    PENDING=$((PENDING + 1))
    [[ -n "$NEXT" ]] || { NEXT="$title"; NEXT_ID="$id"; }
  fi
  if (( ! JSON )); then
    if (( failed )); then
      printf '  %sTo do (%s):%s\n' "$_C_YELLOW" "$who" "$_C_RESET"
      for (( i = before; i < ${#GATE_FAILS[@]}; i++ )); do printf '    - %s\n' "${GATE_FAILS[$i]}"; done
    else
      ok "done"
    fi
    return 0
  fi
  # A person acts when the step is theirs, or, for a step a person starts
  # and the assistant finishes, when a message still asks for a person.
  step_meta "$id"
  local state="done" human=false missing="" m
  if (( failed )); then
    state=todo
    for (( i = before; i < ${#GATE_FAILS[@]}; i++ )); do
      m="${GATE_FAILS[$i]}"
      missing+="${missing:+,}$(json_str "$m")"
      [[ "$ACTOR" == person-then-you && "$m" == *[Aa]" person "* ]] && human=true
    done
    [[ "$ACTOR" == person ]] && human=true
    [[ "$human" == true ]] && state=blocked-on-human
  fi
  local why=null cmd=null
  [[ "$human" == true && -n "$WHY" ]] && why="$(json_str "$WHY")"
  [[ -n "$CMD" ]] && cmd="$(json_str "$CMD")"
  STEPS_JSON+=("{\"id\":$(json_str "$id"),\"title\":$(json_str "${title#"${title%%[! ]*}"}"),\"state\":\"$state\",\"human\":$human,\"why\":$why,\"missing\":[$missing],\"remediation\":{\"command\":$cmd,\"doc\":$(json_str "$DOC")}}")
}

check_tools() {
  local c missing=()
  for c in git ssh ssh-keygen python3 ansible-playbook ansible-galaxy sops age-keygen; do
    command -v "$c" >/dev/null 2>&1 || missing+=("$c")
  done
  ((${#missing[@]} == 0)) || gate_fail "install ${missing[*]} (macOS: brew install ansible sops age). See scaffold/docs/01-prerequisites.md."
  if command -v age-keygen >/dev/null 2>&1 && ! age_keygen_has_pq; then
    gate_fail "age-keygen $(age-keygen --version 2>/dev/null) cannot make hybrid post-quantum keys; install age 1.3.0 or later (macOS: brew upgrade age)."
  fi
  if command -v sops >/dev/null 2>&1; then
    local sv
    sv="$(sops --version --disable-version-check 2>/dev/null | sed -n 's/^sops \([0-9]*\.[0-9]*\).*/\1/p' | head -1)"
    if [[ "$sv" =~ ^([0-9]+)\.([0-9]+)$ ]] && (( BASH_REMATCH[1] < 3 || (BASH_REMATCH[1] == 3 && BASH_REMATCH[2] < 12) )); then
      gate_fail "sops $sv cannot read hybrid post-quantum age keys; install sops 3.12.0 or later (macOS: brew upgrade sops)."
    fi
  fi
  python3 -c 'import boto3' 2>/dev/null || info "boto3 is not installed; the AWS steps need it (pip install boto3)"
  command -v gh >/dev/null 2>&1 || info "the GitHub CLI (gh) is optional; it can register the server's deploy key"
}

check_codeowners() {
  local f=.github/CODEOWNERS slug placeholder
  [[ -f "$f" ]] || return 0
  slug="$(github_repo_slug "$(git config --get remote.origin.url || true)")"
  # Match an owner field, leaving paths, comments and team names alone.
  placeholder="$(awk -v owner="${slug%%/*}" '
    { sub(/\r$/, "") }
    $1 !~ /^#/ {
      for (i = 2; i <= NF && $i !~ /^#/; i++) {
        name = tolower($i)
        if (name == "@your-github-handle" || (name == "@uppertoe" && tolower(owner) != "uppertoe")) {
          print $i
          exit
        }
      }
    }' "$f")"
  if [[ -n "$placeholder" ]]; then
    gate_fail "$f still names the template owner ($placeholder). Replace it with the GitHub user or team who reviews deploy hooks here."
  fi
}

check_recovery_key_note() {
  [[ -f recovery-key.txt || -n "$(find . -maxdepth 2 -name 'recovery-key*.txt' 2>/dev/null)" ]] \
    && gate_fail "a recovery key file is in the repo directory. Store the whole file in the password manager, then delete it from this computer (secrets/README.md)."
  return 0
}

check_inventory() {
  if tracked_inventory_only; then
    gate_fail "This checkout has ansible/inventory.yml. The manual checklist needs a local ansible/hosts file. If scripts/new-server stopped, a person can resume in the original checkout with the command it printed. If either is missing, ask the server operator how to continue. For an existing server, see 'Running the play by hand' in scaffold/docs/12-applying-scaffold-updates.md."
    return
  fi
  if [[ ! -f ansible/hosts ]]; then
    gate_fail "A person buys a VPS with Ubuntu 24.04 LTS and at least 1 GB of memory. If provision_data_class will be health, choose a disk encrypted at rest, in a region that the health-record rules allow; Australian rules need an Australian region. Copy ansible/hosts.example to ansible/hosts. Set the host's alias and ansible_host. See steps 1 and 2 in scaffold/docs/03-provisioning-a-server.md."
    return
  fi
  local ip; ip="$(inv_get ansible_host)"
  if is_placeholder "$ip" || [[ "$ip" == YOUR_SERVER_IP ]]; then
    gate_fail "set ansible_host in ansible/hosts to the VPS's IPv4 address."
  fi
  check_data_class
  check_ssh_alias "$(inv_host_alias)"
}

check_outside_services() {
  [[ -f ansible/hosts ]] || { gate_fail "the inventory comes first (above)."; return; }
  local v
  v="$(inv_get notify_deadman_url)"
  if is_placeholder "$v" && [[ "$(inv_get notify_heartbeat_cloudwatch)" != "true" ]] \
     && [[ "$(inv_get notify_deadman_accept_none)" != "true" ]]; then
    info "the dead-man heartbeat is made by provision.sh in the same aws login session as the backups (scripts/heartbeat-setup.py enable does it for a server that is already running)."
  elif deadman_is_ip_literal "$v"; then
    gate_fail "notify_deadman_url points at an IP address. Use a hosted receiver, so a home or office line dropping does not page a false outage."
  fi
  v="$(inv_get log_export_s3_uri)"
  if is_placeholder "$v" && [[ "$(inv_get log_export_accept_none)" != "true" ]]; then
    gate_fail "off-host logs and backups need an AWS account. A person creates one (or uses the organisation's), makes an administrator profile on this computer (aws configure --profile <name>), and chooses the AWS region, such as ap-southeast-2 for Sydney. provision.sh then creates the buckets with --aws-profile <name> --aws-region <region> --aws-backup-bucket ... --aws-logs-bucket ... ."
  fi
}

# Email and the gateway's keys are needed whether or not docker-compose.yml
# includes apps/auth yet: the gateway cannot start without them.
check_email() {
  local f=secrets/apps/auth/.env.sops
  if [[ ! -f "$f" ]] || ! sops_dotenv "$f" 2>/dev/null | grep -Eq '^(SMTP_HOST|RESEND_API_KEY)=.'; then
    gate_fail "the sign-in gateway sends sign-in codes by email, and nobody, the first administrator included, can sign in without it. scripts/new-server sets email up with Amazon SES or another mail service. By hand with Amazon SES: run scripts/aws-ses-setup.py with --no-bounce-alerts and --verify-address (it writes the settings into $f unseen), and add the DNS records it prints. A person opens the link that Amazon sends to the address, and requests SES production access in the SES console, because a new account sends only to verified addresses. By hand with another mail service: set EMAIL_BACKEND to smtp, then EMAIL_FROM, SMTP_HOST, SMTP_PORT and SMTP_USERNAME with scripts/set-app-secret.sh auth, and a person types the password at scripts/set-app-secret.sh --prompt auth SMTP_PASSWORD."
  fi
}

check_gateway_keys() {
  local f=secrets/apps/auth/.env.sops pub=apps/auth/signing-keys.pub have k missing=()
  if ! have="$(settings_with_values "$f" 2>/dev/null)"; then
    gate_fail "$f could not be decrypted on this computer. Check that the owner's age key is in place (secrets/README.md)."
    return
  fi
  for k in "${GATEWAY_KEYS[@]}"; do grep -qx "$k" <<< "$have" || missing+=("$k"); done
  # gateway-keys makes a signing key only for a gateway that has no key yet.
  if ((${#missing[@]} == ${#GATEWAY_KEYS[@]})) && ! grep -qx AUTH_SIGNING_KEY <<< "$have"; then
    gate_fail "$f has no ${missing[*]} AUTH_SIGNING_KEY. Run bash scripts/setup.sh gateway-keys, which generates each missing key without showing it and writes the public line of AUTH_SIGNING_KEY to $pub, then commit $f and $pub signed."
    return
  fi
  ((${#missing[@]} == 0)) \
    || gate_fail "$f has no ${missing[*]}. Run bash scripts/setup.sh gateway-keys, which generates each missing key without showing it, then commit $f signed."
  if ! grep -qx AUTH_SIGNING_KEY <<< "$have"; then
    gate_fail "$f has no AUTH_SIGNING_KEY, so no app can check the signed identity that the gateway sends. The gateway already has its other keys, so gateway-keys does not add this one. Follow \"Signed identity\" in scaffold/docs/07-auth.md."
  elif [[ ! -f "$pub" ]] || ! grep -Evq '^[[:space:]]*(#|$)' "$pub"; then
    gate_fail "$pub is missing or lists no key, so no app can check the signed identity that the gateway sends. Run bash scripts/setup.sh gateway-keys auth --public-line, which writes the public line of AUTH_SIGNING_KEY, then commit $pub signed."
  fi
}

check_dns_step() {
  [[ -f ansible/hosts && -n "$DOMAIN_VALUE" ]] || { gate_fail "DOMAIN and the inventory come first (above)."; return; }
  check_dns "$DOMAIN_VALUE" "$(inv_get ansible_host)" ""
}

(( JSON )) || printf '%sSetting up a server: %s%s\n' "$_C_BOLD" "$(basename "$PWD")" "$_C_RESET"
require_repo_root
step tools "1. Tools on this computer" "you" check_tools
step signing "2. Signed commits" "a person: bash scripts/setup.sh signing" check_signing
step codeowners "3. Code owners" "you" check_codeowners
step encryption-keys "4. Encryption keys (owner and recovery)" "a person" check_sops_ready
step recovery-key-offline "   The recovery key is off this computer" "a person" check_recovery_key_note
step inventory "5. The VPS, its data class and the inventory" "a person, then you" check_inventory
step domain "6. The domain" "you" check_root_settings
step ntfy-password "   The alert server's admin password and token" "you: bash scripts/setup.sh ntfy-password" check_ntfy_admin
step outside-services "7. Dead-man monitor, AWS and off-host logs" "a person" check_outside_services
step email "8. Email for sign-in codes" "a person, then you" check_email
step gateway-keys "   The sign-in gateway's keys" "you: bash scripts/setup.sh gateway-keys" check_gateway_keys
step dns "9. DNS for every site" "a person" check_dns_step

if (( JSON )); then
  # One object on stdout. "next" is the first step not done; "then" is what
  # to run once every step is done.
  then_json="[]"
  if (( ! PENDING )); then
    a="$(inv_host_alias)"
    then_json="[$(json_str "scripts/provision.sh --dry-run $a"),$(json_str "scripts/provision.sh $a [--aws-* options]")]"
  fi
  steps_json="$(IFS=,; printf '%s' "${STEPS_JSON[*]}")"
  printf '{"schema":1,"repo":%s,"complete":%s,"pending":%d,"next":%s,"steps":[%s],"then":%s}\n' \
    "$(json_str "$(basename "$PWD")")" "$( (( PENDING )) && echo false || echo true)" "$PENDING" \
    "$( [[ -n "$NEXT_ID" ]] && json_str "$NEXT_ID" || echo null)" "$steps_json" "$then_json"
  (( PENDING )) && exit 3
  exit 0
fi

printf '\n'
if (( PENDING )); then
  printf '%s%d step(s) pending. Next: %s%s\n' "$_C_YELLOW" "$PENDING" "$NEXT" "$_C_RESET"
  echo "Do that step (stop and ask the person where it says so), then run this again."
  exit 3
fi
ok "Everything provision.sh needs is in place. Next:"
info "  scripts/provision.sh --dry-run $(inv_host_alias)"
info "  scripts/provision.sh $(inv_host_alias) [--aws-* options]"
info "It stops twice for a person: to push the re-encrypted secrets, and to register the server's deploy key."
