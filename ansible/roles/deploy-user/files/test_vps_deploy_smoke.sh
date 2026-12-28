#!/bin/bash
# Test of vps-deploy-smoke, the engine's smoke test against the gateway
# (docs/deploy-engine.md). Runs anywhere with bash, awk and python3, no root and no network:
#   bash ansible/roles/deploy-user/files/test_vps_deploy_smoke.sh
# docker and curl are stubs. docker answers `ps` from $DOCKER_PS and the mint
# from $MINT_OUT and $MINT_RC; curl answers from a table of
# "host<TAB>cookie<TAB>status<TAB>location" lines, where cookie is "yes" when
# the request carried the session through --config and "-" otherwise.
# shellcheck disable=SC2016  # the {$DOMAIN} forms are literal Caddy placeholders
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
fail() { echo "FAIL: $*"; exit 1; }
ok() { echo "ok: $*"; }

secret=SmokeValue0123456789abcdefABCDEF_-
mkdir -p "$work/bin" "$work/stack/.generated/caddy"
cat >"$work/bin/docker" <<'EOF'
#!/bin/bash
echo "docker $*" >>"$ARGV_LOG"
case "$1" in
  ps) [[ -n "${DOCKER_PS:-}" ]] && echo "$DOCKER_PS"; exit 0 ;;
  exec) [[ "$*" == *"-smoke-session"* ]] || exit 99
        [[ -n "${MINT_ERR:-}" ]] && echo "$MINT_ERR" >&2
        printf '%s\n' "${MINT_OUT:-}"; exit "${MINT_RC:-0}" ;;
esac
exit 99
EOF
cat >"$work/bin/curl" <<'EOF'
#!/bin/bash
echo "curl $*" >>"$ARGV_LOG"
host=""; cookie="-"; url=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --resolve) host="${2%%:*}"; echo "resolve $2" >>"$CURL_LOG"; shift 2 ;;
    --config) if grep -q "^header = \"Cookie: [A-Za-z_-]*=$SMOKE_SECRET\"$" "$2"; then cookie=yes; else cookie=bad; fi; shift 2 ;;
    -A|--max-time|--connect-timeout|-o|-w) shift 2 ;;
    -*) shift ;;
    *) url="$1"; shift ;;
  esac
done
echo "curl $host $cookie $url" >>"$CURL_LOG"
row="$(awk -F'\t' -v h="$host" -v c="$cookie" '$1 == h && $2 == c { print $3 "\t" $4; exit }' "$CURL_TABLE")"
if [[ -z "$row" ]]; then printf '000\t'; exit 7; fi
printf '%s' "$row"
EOF
chmod 0755 "$work/bin/docker" "$work/bin/curl"
export PATH="$work/bin:$PATH" ARGV_LOG="$work/argv.log" CURL_LOG="$work/curl.log" CURL_TABLE="$work/answers.tsv"
export SMOKE_SECRET="$secret" VPS_DEPLOY_SMOKE_ATTEMPTS=2 VPS_DEPLOY_SMOKE_RETRY_WAIT=0
printf 'DOMAIN=example.org\n' >"$work/stack/.env"
printf 'auth.{$DOMAIN}\tpublic\t*\napp.{$DOMAIN}\tgroups\tstaff\nopen.{$DOMAIN}\tpublic\t*\nmixed.{$DOMAIN}\tgroups\tstaff\nmixed.{$DOMAIN}\tnetwork\tlan\n' \
  >"$work/stack/.generated/caddy/route-access.tsv"
mint() { printf '{"cookie":"%s","value":"%s","expires":"2026-12-07T09:02:00Z","public_url":"%s"}' "$1" "$2" "$3"; }
good_mint="$(mint __Secure-vps_auth_session "$secret" https://auth.example.org)"
answers() { printf '%b' "$1" >"$CURL_TABLE"; }
good_answers='auth.example.org\t-\t200\t\napp.example.org\tyes\t302\thttps://auth.example.org/denied?reason=smoke\n'
run() {
  : >"$ARGV_LOG"; : >"$CURL_LOG"
  rc=0; bash "$here/vps-deploy-smoke" "$work/stack" </dev/null >"$work/out.log" 2>&1 || rc=$?
}
no_secret() {
  if grep -qF "$secret" "$work/out.log" "$ARGV_LOG"; then fail "the session value reached the log or a command line ($1)"; fi
}

# 1. No gateway on the server.
DOCKER_PS="" run
[[ $rc -eq 0 ]] || fail "no gateway should skip, got $rc: $(cat "$work/out.log")"
grep -q 'no running auth service' "$work/out.log" || fail "the skip was not logged"
[[ ! -s "$CURL_LOG" ]] || fail "curl ran with no gateway"
ok "a server with no gateway is skipped"

# 1b. The stack includes the gateway, and it is not running. A line that is
#     commented out includes nothing.
for line in '  - apps/auth/docker-compose.yml' '  - "./apps/auth/docker-compose.yaml"  # sign-in'; do
  printf 'include:\n%s\n' "$line" >"$work/stack/docker-compose.yml"
  DOCKER_PS="" run
  [[ $rc -eq 1 ]] || fail "a gateway that is not running should fail, got $rc: $(cat "$work/out.log")"
  grep -q 'includes the auth service, but it is not running' "$work/out.log" || fail "the stopped gateway was not named"
done
printf 'include:\n  # - apps/auth/docker-compose.yml\n  - apps/auth-other/docker-compose.yml\n' >"$work/stack/docker-compose.yml"
DOCKER_PS="" run
[[ $rc -eq 0 ]] || fail "a stack that does not include the gateway should skip: $(cat "$work/out.log")"
rm "$work/stack/docker-compose.yml"
ok "a gateway that the stack includes and that is not running fails the smoke test"

# 2. A gateway from before the smoke session (the flag is unknown: exit 2).
export DOCKER_PS=abc123
MINT_OUT="" MINT_RC=2 MINT_ERR="flag provided but not defined: -smoke-session" run
[[ $rc -eq 0 ]] || fail "an older gateway should skip, got $rc: $(cat "$work/out.log")"
grep -q 'from before the smoke session' "$work/out.log" || fail "the older gateway was not named"
[[ ! -s "$CURL_LOG" ]] || fail "curl ran with an older gateway"
ok "a gateway built before the smoke session is skipped cleanly"

# 2b. Exit 2 for any other usage error is a failure, not a skip.
MINT_OUT="" MINT_RC=2 MINT_ERR="flag provided but not defined: -something-else" run
[[ $rc -eq 1 ]] || fail "exit 2 with another usage error was skipped (rc $rc)"
grep -q 'refused the smoke-session command (exit 2)' "$work/out.log" || fail "the usage error was not reported: $(cat "$work/out.log")"
ok "exit 2 is a skip only when the gateway does not know -smoke-session"

# 3. The gateway refuses or does not answer (exit 1).
MINT_OUT="" MINT_RC=1 MINT_ERR="smoke-session: the gateway did not answer" run
[[ $rc -eq 1 ]] || fail "a refused mint should fail, got $rc"
grep -q 'did not issue a smoke session (exit 1): smoke-session: the gateway did not answer' "$work/out.log" || fail "the gateway's reason was not relayed: $(cat "$work/out.log")"
ok "a gateway that does not issue the session fails the smoke test, with its reason"

# 4. Answers that are not in the expected form are refused before curl runs.
for bad in 'not json' "$(mint other_cookie "$secret" https://auth.example.org)" \
           "$(mint __Secure-backbar-session "$secret" https://auth.example.org)" \
           "$(mint __host-backbar-session "$secret" https://auth.example.org)" \
           "$(mint vps_auth_session 'has"quote-and-more-than-sixteen' https://auth.example.org)" \
           "$(mint vps_auth_session "$secret" 'https://auth.example.org/path')"; do
  MINT_OUT="$bad" MINT_RC=0 run
  [[ $rc -eq 1 ]] || fail "an odd answer was accepted ($bad)"
  [[ ! -s "$CURL_LOG" ]] || fail "curl ran on an odd answer ($bad)"
done
ok "an answer of the wrong shape fails before any request"

# 5. Both probes pass; the value never reaches a command line or the log.
export MINT_OUT="$good_mint" MINT_RC=0 MINT_ERR=""
answers "$good_answers"
run
[[ $rc -eq 0 ]] || fail "the good case failed: $(cat "$work/out.log")"
grep -q '^curl auth.example.org - https://auth.example.org/login$' "$CURL_LOG" || fail "probe A was not sent without a cookie: $(cat "$CURL_LOG")"
grep -q '^curl app.example.org yes https://app.example.org/$' "$CURL_LOG" || fail "probe B did not carry the session: $(cat "$CURL_LOG")"
grep -q '^resolve app.example.org:443:127.0.0.1$' "$CURL_LOG" || fail "probe B did not go to the local Caddy"
if grep -q 'open.example.org\|mixed.example.org' "$CURL_LOG"; then fail "probe B chose a site that is not gated alone"; fi
no_secret "the good case"
ok "probe A (sign-in 200) and probe B (gated site 302 to /denied) pass, and the value stays off the log and every command line"

# 6. A guard that does not recognise the session (302 to /login) fails.
answers 'auth.example.org\t-\t200\t\napp.example.org\tyes\t302\thttps://auth.example.org/login?next=%2F\n'
run
[[ $rc -eq 1 ]] || fail "a guard sending the session to sign-in should fail"
grep -q 'FAIL B: app.example.org' "$work/out.log" || fail "probe B's failure was not named: $(cat "$work/out.log")"
no_secret "probe B failing"
ok "a guard that sends the smoke session to sign-in fails probe B"

# 7. A sign-in page that does not answer 200 fails.
answers 'auth.example.org\t-\t502\t\napp.example.org\tyes\t302\thttps://auth.example.org/denied?reason=smoke\n'
run
[[ $rc -eq 1 ]] || fail "a 502 sign-in page should fail"
grep -q 'FAIL A' "$work/out.log" || fail "probe A's failure was not named"
ok "a sign-in page that does not answer 200 fails probe A"

# 8. No site gated by the gateway alone: probe B is skipped.
printf 'auth.{$DOMAIN}\tpublic\t*\nopen.{$DOMAIN}\tpublic\t*\n' >"$work/stack/.generated/caddy/route-access.tsv"
answers "$good_answers"
run
[[ $rc -eq 0 ]] || fail "with no gated site the smoke test should pass on probe A"
grep -q 'skip B' "$work/out.log" || fail "the skipped probe B was not logged"
ok "with no gated site, probe B is skipped and logged"

# 8b. A second gateway's sites, which its own table lists, do not know this
#     gateway's session, so probe B takes the first site of this gateway.
mkdir -p "$work/stack/.generated/caddy/auth-demo"
printf 'club.example.org\troles\tclub user\napp.{$DOMAIN}\troles\tapp user\n' >"$work/stack/.generated/caddy/route-access.tsv"
printf 'club.example.org\troles\tclub user\n' >"$work/stack/.generated/caddy/auth-demo/route-access.tsv"
run
[[ $rc -eq 0 ]] || fail "a second gateway's site failed the smoke test: $(cat "$work/out.log")"
grep -q '^curl app.example.org yes ' "$CURL_LOG" || fail "probe B did not choose this gateway's site: $(cat "$CURL_LOG")"
if grep -q 'club.example.org' "$CURL_LOG"; then fail "the session was sent to a second gateway's site"; fi
rm -r "$work/stack/.generated/caddy/auth-demo"
ok "probe B leaves out the sites of a second gateway"

# 9. COOKIE_INSECURE: the plain cookie name and an http gateway on a port.
printf 'app.{$DOMAIN}\tsigned-in\t*\n' >"$work/stack/.generated/caddy/route-access.tsv"
MINT_OUT="$(mint vps_auth_session "$secret" http://auth.example.org:8080)"
answers 'auth.example.org\t-\t200\t\napp.example.org\tyes\t302\thttp://auth.example.org:8080/denied?reason=smoke\n'
run
[[ $rc -eq 0 ]] || fail "the insecure-cookie case failed: $(cat "$work/out.log")"
grep -q '^resolve auth.example.org:8080:127.0.0.1$' "$CURL_LOG" || fail "probe A did not use the gateway's port"
ok "the plain cookie name and a gateway on its own port work"

# 10. The sign-in contract's names (spec A10.3): __Host-backbar-session, and
# backbar-session on a gateway without TLS.
printf 'app.{$DOMAIN}\tgroups\tstaff\n' >"$work/stack/.generated/caddy/route-access.tsv"
MINT_OUT="$(mint __Host-backbar-session "$secret" https://auth.example.org)"
answers "$good_answers"
run
[[ $rc -eq 0 ]] || fail "the per-host cookie name failed: $(cat "$work/out.log")"
grep -q 'smoke session (__Host-backbar-session)' "$work/out.log" || fail "the per-host cookie was not named in the log"
grep -q '^curl app.example.org yes https://app.example.org/$' "$CURL_LOG" || fail "probe B did not carry the per-host session: $(cat "$CURL_LOG")"
no_secret "the per-host cookie"
MINT_OUT="$(mint backbar-session "$secret" http://auth.example.org:8080)"
answers 'auth.example.org\t-\t200\t\napp.example.org\tyes\t302\thttp://auth.example.org:8080/denied?rd=%2F\n'
run
[[ $rc -eq 0 ]] || fail "the per-host cookie without TLS failed: $(cat "$work/out.log")"
ok "the sign-in contract's cookie names, with and without TLS, pass"

echo "all vps-deploy-smoke checks passed"
