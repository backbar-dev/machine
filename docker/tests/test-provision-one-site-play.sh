#!/usr/bin/env bash
# Checks that provisioning runs the site play once (phase 3 of the 15 December
# 2026 provisioning design), run by CI's lint job and by hand:
#
#   bash docker/tests/test-provision-one-site-play.sh
#
# Stage 9 of provision.sh must not run site-quick.yml again. The ntfy alert
# token is made on the laptop into SOPS (ntfy's declared token and the site
# play's variable), copied onto the host line before the first play, and never
# shown or passed on a command line. Needs sops, age-keygen and openssl.
# ok and bad always succeed, so 'test && ok || bad' cannot run both.
# shellcheck disable=SC2015
set -euo pipefail

here="$(cd "$(dirname "$0")/../.." && pwd)"
failures=0
ok() { echo "ok: $1"; }
bad() { echo "FAIL: $1"; failures=$((failures + 1)); }

# --- stage 9 does not run the whole site play ---------------------------------
stage9="$(sed -n '/^stage "9\/11/,/^# --- 10\/11/p' "$here/scripts/server/provision.sh")"
[[ -n "$stage9" ]] && ok "stage 9 was found in provision.sh" || bad "stage 9 was found in provision.sh"
if grep -E 'site-quick\.yml|site-first-run\.yml' <<< "$stage9" | grep -qv -- '--tags notify'; then
  bad "stage 9 runs a whole site play"
else
  ok "stage 9 runs no whole site play"
fi
grep -q 'ntfy token add' "$here/scripts/server/provision.sh" \
  && bad "provision.sh still mints the token inside the container" || ok "provision.sh no longer mints the token inside the container"

# --- the token is made on the laptop, into SOPS ------------------------------
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
repo="$work/server" stubs="$work/bin"
mkdir -p "$repo/scripts" "$repo/apps/ntfy" "$repo/ansible" "$stubs"
ln -s "$here" "$repo/scaffold"
printf 'include:\n  - apps/ntfy/docker-compose.yml\n' > "$repo/docker-compose.yml"
printf '[servers]\nclinic ansible_host=192.0.2.10\n' > "$repo/ansible/hosts"
git -C "$repo" init -q
age-keygen -o "$work/key.txt" 2>/dev/null
pub="$(sed -n 's/^# public key: //p' "$work/key.txt")"
printf 'creation_rules:\n  - path_regex: ^secrets/.*\\.sops$\n    age: %s\n' "$pub" > "$repo/.sops.yaml"
export SOPS_AGE_KEY_FILE="$work/key.txt" SERVER_ROOT="$repo"

real_sops="$(command -v sops)"
argv_log="$work/sops-argv.log"
cat > "$stubs/sops" <<STUB
#!/usr/bin/env bash
printf '%s\n' "\$*" >> "$argv_log"
exec "$real_sops" "\$@"
STUB
chmod +x "$stubs/sops"
export PATH="$stubs:$PATH"

plain() { (cd "$repo" && "$real_sops" --decrypt --input-type dotenv --output-type dotenv "$1"); }
setup() { (cd "$repo" && bash "$here/scripts/server/setup.sh" ntfy-password 2>&1); }

out="$(setup)" || bad "ntfy-password exits 0: $out"
tok="$(plain secrets/host/vars.env.sops | sed -n 's/^notify_ntfy_token=//p')"
app="$(plain secrets/apps/ntfy/.env.sops | sed -n 's/^NTFY_AUTH_TOKENS=//p')"
[[ "$tok" =~ ^tk_[a-z0-9]{29}$ ]] && ok "the token is tk_ and 29 characters of a-z0-9, which ntfy accepts" || bad "the token has ntfy's format"
[[ "$app" == "admin:$tok" ]] && ok "ntfy's declared token is the admin user's, and the same value" || bad "ntfy's declared token matches the host's"
plain secrets/apps/ntfy/.env.sops | grep -q '^NTFY_ADMIN_PASSWORD=.' && ok "the admin password is set too" || bad "the admin password is set too"
# ntfy refuses a declared token for a CLI-made user, so the admin is declared
# with a bcrypt hash of that password, single-quoted for Compose.
users="$(plain secrets/apps/ntfy/.env.sops | sed -n 's/^NTFY_AUTH_USERS=//p')"
[[ "$users" =~ ^\'admin:\$2a\$10\$[./A-Za-z0-9]{53}:admin\'$ ]] && ok "the admin user is declared with a bcrypt hash" || bad "the admin user is declared with a bcrypt hash"
[[ "$out" != *"$tok"* ]] && ok "the token is not printed" || bad "the token was printed"
grep -qF "$tok" "$argv_log" && bad "the token reached a sops command line" || ok "the token is on no sops command line"
grep -rqF "$tok" "$repo/secrets" && bad "the token is in a file in plain text" || ok "both files hold the token encrypted"

setup >/dev/null || bad "a re-run exits 0"
[[ "$(plain secrets/host/vars.env.sops | sed -n 's/^notify_ntfy_token=//p')" == "$tok" ]] \
  && ok "a re-run leaves the token unchanged" || bad "a re-run leaves the token unchanged"

# --- provision.sh copies it onto the host line before the first play ----------
copy_case() {
  ( cd "$repo"
    DRY_RUN=0; INVENTORY_FILE="$repo/ansible/hosts"
    # shellcheck source=/dev/null
    source "$here/scripts/server/lib/orchestrate.sh"
    seed_ntfy_token >/dev/null
    inv_get notify_ntfy_token )
}
[[ "$(copy_case)" == "$tok" ]] && ok "the token is copied onto the host line for the first play" || bad "the token is copied onto the host line for the first play"

# --- the gate asks for all three values ---------------------------------------
gate_case() {
  ( cd "$repo"
    # shellcheck disable=SC2034  # read by the sourced library
    DRY_RUN=0
    # shellcheck disable=SC2034
    INVENTORY_FILE="$repo/ansible/hosts"
    # shellcheck source=/dev/null
    source "$here/scripts/server/lib/orchestrate.sh"
    printf '[servers]\nclinic ansible_host=192.0.2.10\n' > "$repo/ansible/hosts"
    GATE_FAILS=()
    check_ntfy_admin
    echo "${#GATE_FAILS[@]}" )
}
[[ "$(gate_case)" == 0 ]] && ok "the preflight is satisfied once the token is in SOPS" || bad "the preflight is satisfied once the token is in SOPS"
rm -f "$repo/secrets/host/vars.env.sops"
[[ "$(gate_case)" == 1 ]] && ok "the preflight stops when the host variable is missing" || bad "the preflight stops when the host variable is missing"

if ((failures)); then echo "$failures check(s) failed"; exit 1; fi
echo "all one-site-play checks passed"
