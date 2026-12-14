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

# SOPS is the source: a different token already on the host line is replaced.
printf '[servers]\nclinic ansible_host=192.0.2.10 notify_ntfy_token=tk_other\n' > "$repo/ansible/hosts"
[[ "$(copy_case)" == "$tok" ]] && ok "a different token on the host line is brought into line with SOPS" || bad "a different token on the host line is brought into line with SOPS"

# --- the token is on no command line on the laptop ----------------------------
# awk, and every other tool, is wrapped to log its arguments.
argv_all="$work/argv-all.log"
for tool in awk mktemp mv sed; do
  real="$(command -v "$tool")"
  # shellcheck disable=SC2016  # the stub script is written out literally
  printf '#!/usr/bin/env bash\nprintf "%%s\\n" "$0 $*" >> "%s"\nexec "%s" "$@"\n' "$argv_all" "$real" > "$stubs/$tool"
  chmod +x "$stubs/$tool"
done
printf '[servers]\nclinic ansible_host=192.0.2.10\n' > "$repo/ansible/hosts"
copy_case >/dev/null
[[ -s "$argv_all" ]] && ok "the host line was rewritten through the logged tools" || bad "the host line was rewritten through the logged tools"
grep -qF "$tok" "$argv_all" && bad "the token reached a command line while the host line was written" || ok "the token is on no command line while the host line is written"
rm -f "$stubs/awk" "$stubs/mktemp" "$stubs/mv" "$stubs/sed"

# --- a new password always gets a new hash -----------------------------------
# NTFY_AUTH_USERS is already set but the password is not: the hash of the old
# password must not be kept beside a new one.
mkdir -p "$repo/apps/ntfy"
rm -f "$repo/secrets/apps/ntfy/.env.sops" "$repo/secrets/host/vars.env.sops"
printf '%s' "'admin:\$2a\$10\$stalehashstalehashstalehashstalehashstalehashstalehash0:admin'" \
  | (cd "$repo" && bash "$here/scripts/server/set-app-secret.sh" ntfy NTFY_AUTH_USERS >/dev/null)
setup >/dev/null || bad "ntfy-password exits 0 with a stale hash present"
fresh="$(plain secrets/apps/ntfy/.env.sops | sed -n 's/^NTFY_AUTH_USERS=//p')"
[[ "$fresh" != *stalehash* && "$fresh" == \'admin:\$2a\$10\$* ]] \
  && ok "a new password replaces a stale hash" || bad "a new password replaces a stale hash"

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
