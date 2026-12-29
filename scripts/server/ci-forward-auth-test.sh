#!/usr/bin/env bash
#
# ci-forward-auth-test.sh — regression guard for the role guard, the security
# lynchpin defined by the (role) snippet in apps/auth/auth.caddy.
#
# It stands up the REAL (role) snippet in Caddy in front of a header-echo
# backend, with a controllable mock auth service (so no sign-in is needed),
# and asserts the security properties the whole auth model depends on:
#   1. On a valid session, client-supplied Remote-* headers are replaced by the
#      auth service's values (no spoofing), the guard names its app and role
#      to the auth service whatever the client sent, and the shared session
#      cookie never reaches the app.
#   2. When the auth service omits a header, the client's copy is dropped, not
#      leaked (you can't smuggle Remote-Roles: admin past a response that
#      carries no roles). Remote-Groups and Remote-Name, which the gateway
#      never sends, reach the app only if strip_client_identity lets a
#      client's copy through, so a forged one checks that snippet directly.
#   3. An unauthenticated guarded request is 302-redirected to sign-in, and a
#      spoofed identity header does not bypass that.
#   4. A session cookie the auth service renews reaches the browser.
#   5. Path scoping works: a public path is not gated.
#   6. Where the guard asks {vars.scaffold_gateway} (docs/07, a second
#      gateway), each site's guard asks the gateway the renderer names on that
#      site, and a site that names none admits nobody.
#   7. Where the guard knows the session cookie's name under TLS,
#      __Secure-vps_auth_session (vps-scaffold-auth#174), a renewal under that
#      name reaches the browser, and a request cookie under that name never
#      reaches the app, as with the plain name in 1 and 4.
#   8. From guard contract 6 (the catalogue's first line, which the renderer
#      copies into the app-roles manifest as @contract), each address holds a
#      session of its own. The mock gateway then answers as the gateway does:
#      /verify sends a browser with no session on the address to that
#      address's /_backbar/start, the sign-in host's /_backbar/hand-off sends
#      it back to the address's /_backbar/session, and that sets the
#      address's cookie. The test follows those hops as a browser does, with
#      each host's own cookies, so checks 1 to 7 hold for a browser that has
#      just been handed its session. A browser that is not signed in ends at
#      the sign-in page, never at the app, and a 2xx from /verify that names
#      no kind of reader admits nothing. The address's session and state
#      cookies never reach the app, and from contract 5 on neither does a
#      client's X-Forwarded-* header.
#   9. From guard contract 7, the snippets settle Cross-Origin-Opener-Policy: a
#      guarded page keeps its app's value in Chromium only, and a public page
#      has the header's default in every browser.
#
# Caddy is the image pinned in scaffold/docker/caddy.base.yml, so the test
# runs the Caddy the servers run; the header-echo backend is pinned by digest
# below. No real auth image is needed. This test covers the (role) snippet
# only; the gateway's own end-to-end suite (the gateway-chain job, run where
# .scaffold-server.yml sets gateway_chain: true) is the authoritative test of
# role_gate, role_gate_person, role_redir and the gateway's decisions.

set -euo pipefail

# The server repo root: this file is installed at <server>/scaffold/scripts/server/,
# so three levels up, unless the calling shim says otherwise.
ROOT_DIR="${SERVER_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)}"
AUTH_CADDY="$ROOT_DIR/apps/auth/auth.caddy"
NET=fa-ci-net
GW_PORT=18091
WORK=""

cleanup() {
  docker rm -f fa-ci-gw fa-ci-auth fa-ci-auth2 fa-ci-whoami >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
  [ -n "$WORK" ] && rm -rf "$WORK"
  return 0
}
trap cleanup EXIT
cleanup  # pre-clean any leftovers from a previous run (WORK not yet created)

WORK="$(mktemp -d)"
[ -f "$AUTH_CADDY" ] || { echo "missing $AUTH_CADDY" >&2; exit 1; }

# The Caddy under test is the one the servers run.
CADDY_BASE="$ROOT_DIR/scaffold/docker/caddy.base.yml"
CADDY_IMAGE="$(grep -oE 'image: *caddy:[^ ]+@sha256:[0-9a-f]{64}' "$CADDY_BASE" 2>/dev/null | head -1 | sed 's/^image: *//')"
[ -n "$CADDY_IMAGE" ] || { echo "no digest-pinned caddy image found in $CADDY_BASE (is the scaffold submodule checked out?)" >&2; exit 1; }
# Header-echo backend, pinned by digest (multi-arch index of traefik/whoami v1.11.0).
WHOAMI_IMAGE="traefik/whoami:v1.11.0@sha256:200689790a0a0ea48ca45992e0450bc26ccab5307375b41c84dfc4f2475937ab"

# The catalogue's guard contract: its first line, "# guard-contract: N",
# which the renderer copies into the app-roles manifest as @contract. A
# catalogue from before the contracts declares none, and reads as 0.
contract=0
if [[ "$(head -1 "$AUTH_CADDY")" =~ ^#\ guard-contract:\ ([1-9][0-9]*)[[:space:]]*$ ]]; then
  contract="${BASH_REMATCH[1]}"
fi
if [ "$contract" = 0 ] && head -1 "$AUTH_CADDY" | grep -qi 'guard-contract'; then
  echo "apps/auth/auth.caddy:1 must read \"# guard-contract: N\"; got: $(head -1 "$AUTH_CADDY")" >&2
  exit 1
fi
echo "apps/auth/auth.caddy declares guard contract $contract"

# Mock auth. The guard forwards the original request (cookies included) to
# /verify with X-Auth-App and X-Auth-Role; the mock admits only when they name
# the app and role the guard was given, and decides from a test cookie.
cat > "$WORK/auth.Caddyfile" <<'EOF'
{
	admin off
	auto_https off
}
:8080 {
	@full {
		path /verify
		header X-Auth-App app
		header X-Auth-Role user
		header_regexp Cookie test_session=full
	}
	handle @full {
		header Remote-User realuser@example.com
		header Remote-Email realuser@example.com
		header Remote-Roles user
		respond 200
	}
	@partial {
		path /verify
		header X-Auth-App app
		header X-Auth-Role user
		header_regexp Cookie test_session=partial
	}
	handle @partial {
		header Remote-User realuser@example.com
		respond 200
	}
	@renewed {
		path /verify
		header X-Auth-App app
		header X-Auth-Role user
		header_regexp Cookie test_session=renew
	}
	handle @renewed {
		header Remote-User realuser@example.com
		header Set-Cookie "vps_auth_session=renewed; Path=/; HttpOnly; Secure"
		respond 200
	}
	@renewed_prefixed {
		path /verify
		header X-Auth-App app
		header X-Auth-Role user
		header_regexp Cookie test_session=prefixed
	}
	handle @renewed_prefixed {
		header Remote-User realuser@example.com
		header Set-Cookie "__Secure-vps_auth_session=renewed-prefixed; Path=/; HttpOnly; Secure"
		respond 200
	}
	@named {
		path /verify
		header X-Auth-App app
		header X-Auth-Role user
	}
	handle @named {
		redir https://auth.example.com/login?rd={http.request.header.X-Forwarded-Uri} 302
	}
	handle {
		respond "the guard did not name its app and role" 403
	}
}
EOF

# From guard contract 6 the mock answers as the gateway does: a session is
# held by each address, and is handed to it by the hops in check 8. The
# browser's session on the sign-in host names the case (full, partial, renew,
# prefixed, noreader or badreader), and the address's cookie, backbar-session (the name
# without TLS), carries the address and the case. Every admission names the
# kind of reader, a person, without which the gate admits nothing. Whether a
# session handed to one address is refused at another is the gateway's own
# decision, which this mock does not imitate: the gateway-chain job tests it
# against the real gateway.
if [ "$contract" -ge 6 ]; then
  cat > "$WORK/auth.Caddyfile" <<'EOF'
{
	admin off
	auto_https off
}
:8080 {
	# A client's copy of an identity or reader header that reaches the
	# gateway is answered as a forged person, whom check 1 looks for.
	@leaked_user {
		path /verify
		header Remote-User *
	}
	@leaked_reader {
		path /verify
		header Remote-Reader *
	}
	@leaked_xreader {
		path /verify
		header X-Reader *
	}
	handle @leaked_user {
		header Remote-User leaked@evil.example
		header Remote-Reader person
		respond 200
	}
	handle @leaked_reader {
		header Remote-User leaked@evil.example
		header Remote-Reader person
		respond 200
	}
	handle @leaked_xreader {
		header Remote-User leaked@evil.example
		header Remote-Reader person
		respond 200
	}
	@full {
		path /verify
		header X-Auth-App app
		header X-Auth-Role user
		header X-Auth-Readers *person*
		header_regexp Cookie `(^|;\s*)backbar-session=f[ad]\.test~full(;|$)`
	}
	handle @full {
		header Remote-User realuser@example.com
		header Remote-Email realuser@example.com
		header Remote-Roles user
		header Remote-Reader person
		respond 200
	}
	@partial {
		path /verify
		header X-Auth-App app
		header X-Auth-Role user
		header X-Auth-Readers *person*
		header_regexp Cookie `(^|;\s*)backbar-session=f[ad]\.test~partial(;|$)`
	}
	handle @partial {
		header Remote-User realuser@example.com
		header Remote-Reader person
		respond 200
	}
	@renewed {
		path /verify
		header X-Auth-App app
		header X-Auth-Role user
		header X-Auth-Readers *person*
		header_regexp Cookie `(^|;\s*)backbar-session=f[ad]\.test~renew(;|$)`
	}
	handle @renewed {
		header Remote-User realuser@example.com
		header Remote-Reader person
		header Set-Cookie "backbar-session=renewed; Path=/; HttpOnly"
		respond 200
	}
	@renewed_prefixed {
		path /verify
		header X-Auth-App app
		header X-Auth-Role user
		header X-Auth-Readers *person*
		header_regexp Cookie `(^|;\s*)backbar-session=f[ad]\.test~prefixed(;|$)`
	}
	handle @renewed_prefixed {
		header Remote-User realuser@example.com
		header Remote-Reader person
		header Set-Cookie "__Host-backbar-session=renewed-prefixed; Path=/; HttpOnly; Secure"
		respond 200
	}
	@noreader {
		path /verify
		header X-Auth-App app
		header X-Auth-Role user
		header_regexp Cookie `(^|;\s*)backbar-session=f[ad]\.test~noreader(;|$)`
	}
	handle @noreader {
		header Remote-User realuser@example.com
		header Remote-Roles user
		respond 200
	}
	@badreader {
		path /verify
		header X-Auth-App app
		header X-Auth-Role user
		header_regexp Cookie `(^|;\s*)backbar-session=f[ad]\.test~badreader(;|$)`
	}
	handle @badreader {
		header Remote-User realuser@example.com
		header Remote-Roles user
		header Remote-Reader everyone
		respond 200
	}
	@named {
		path /verify
		header X-Auth-App app
		header X-Auth-Role user
	}
	handle @named {
		redir "http://{http.request.header.X-Forwarded-Host}/_backbar/start?rd={http.request.header.X-Forwarded-Uri}" 302
	}
	@start {
		host fa.test fb.test fd.test
		path /_backbar/start
	}
	handle @start {
		header Set-Cookie "backbar-state={http.request.uri.query.rd}; Path=/; HttpOnly"
		redir "http://signin.test/_backbar/hand-off?rd=http://{http.request.host}&state=mock" 302
	}
	@handoff_signed_in {
		host signin.test
		path /_backbar/hand-off
		header_regexp Cookie `(^|;\s*)backbar-session=[a-z]+(;|$)`
	}
	handle @handoff_signed_in {
		redir "{http.request.uri.query.rd}/_backbar/session?code={http.request.cookie.backbar-session}" 302
	}
	@handoff {
		host signin.test
		path /_backbar/hand-off
	}
	handle @handoff {
		redir "http://signin.test/login?rd={http.request.uri}" 302
	}
	@issue {
		host fa.test fb.test fd.test
		path /_backbar/session
		header_regexp Cookie `(^|;\s*)backbar-state=/`
	}
	handle @issue {
		header +Set-Cookie "backbar-session={http.request.host}~{http.request.uri.query.code}; Path=/; HttpOnly"
		header +Set-Cookie "backbar-state=; Path=/; Max-Age=0"
		redir "http://{http.request.host}{http.request.cookie.backbar-state}" 302
	}
	@refused path /_backbar/session
	handle @refused {
		respond "We have not been able to sign you in to this page." 400
	}
	handle /_backbar/* {
		respond 404
	}
	handle {
		respond "the guard did not name its app and role" 403
	}
}
EOF
fi

# A second mock gateway, which admits everyone as a person of its own, for
# the per-site gateway check (6).
cat > "$WORK/auth2.Caddyfile" <<'EOF'
{
	admin off
	auto_https off
}
:8080 {
	header Remote-User second@example.net
	header Remote-Reader person
	respond 200
}
EOF

# From contract 6, fd.test is guarded throughout, so its /_backbar hops
# pass through the role guard itself.
guarded_fd=""
if [ "$contract" -ge 6 ]; then
  guarded_fd="http://fd.test {
	vars scaffold_gateway auth:8080
	import role \"app\" \"user\" whoami:80
}"
fi

# From contract 6 a route on a guarded host that holds no guard sends
# /_backbar to the gateway itself, as the renderer writes it.
public_fa="reverse_proxy whoami:80"
if [ "$contract" -ge 6 ]; then
  public_fa="route {
			import backbar_paths
			reverse_proxy whoami:80
		}"
fi

# From contract 7 the snippets settle Cross-Origin-Opener-Policy. fe.test has
# an app that sends its own, behind the guard and on two public routes.
opener_fe=""
if [ "$contract" -ge 7 ]; then
  opener_fe="http://:8090 {
	header Cross-Origin-Opener-Policy same-origin
	respond app
}
http://fe.test {
	vars scaffold_gateway auth2:8080
	handle /admin/* {
		import role \"app\" \"user\" 127.0.0.1:8090
	}
	handle /public/* {
		reverse_proxy 127.0.0.1:8090 {
			import strip_public
		}
	}
	handle /open/* {
		route {
			import public_route
			reverse_proxy 127.0.0.1:8090 {
				import strip_public
			}
		}
	}
}"
fi

# Gateway imports the REAL (role) snippet and uses it to guard /admin/*. Each
# site names its gateway as the renderer does (render-caddy-routes.sh), which
# a snippet that still names auth:8080 ignores. signin.test stands for the
# sign-in host, auth.{$DOMAIN}, which the catalogue serves over TLS only.
cat > "$WORK/gw.Caddyfile" <<EOF
{
	admin off
	auto_https off
}
import /srv/auth.caddy
http://fa.test {
	vars scaffold_gateway auth:8080
	handle /admin/* {
		import role "app" "user" whoami:80
	}
	handle {
		$public_fa
	}
}
$guarded_fd
$opener_fe
http://signin.test {
	reverse_proxy auth:8080
}
http://fb.test {
	vars scaffold_gateway auth2:8080
	handle /admin/* {
		import role "app" "user" whoami:80
	}
}
http://fc.test {
	handle /admin/* {
		import role "app" "user" whoami:80
	}
}
EOF

docker network create "$NET" >/dev/null
docker run -d --name fa-ci-whoami --network "$NET" --network-alias whoami "$WHOAMI_IMAGE" >/dev/null
docker run -d --name fa-ci-auth --network "$NET" --network-alias auth \
  -v "$WORK/auth.Caddyfile:/etc/caddy/Caddyfile:ro" "$CADDY_IMAGE" >/dev/null
docker run -d --name fa-ci-auth2 --network "$NET" --network-alias auth2 \
  -v "$WORK/auth2.Caddyfile:/etc/caddy/Caddyfile:ro" "$CADDY_IMAGE" >/dev/null
docker run -d --name fa-ci-gw --network "$NET" -p "$GW_PORT:80" -e DOMAIN=example.com \
  -v "$WORK/gw.Caddyfile:/etc/caddy/Caddyfile:ro" \
  -v "$AUTH_CADDY:/srv/auth.caddy:ro" "$CADDY_IMAGE" >/dev/null

# Wait for the gateway to answer.
ready=0
for _ in $(seq 1 20); do
  if curl -fsS -o /dev/null -H "Host: fa.test" "http://127.0.0.1:$GW_PORT/" 2>/dev/null; then ready=1; break; fi
  sleep 1
done
[ "$ready" = 1 ] || { echo "gateway did not become ready" >&2; docker logs fa-ci-gw >&2 || true; exit 1; }

base="http://127.0.0.1:$GW_PORT"
fail=0
check() { if eval "$2"; then echo "  ok: $1"; else echo "  FAIL: $1" >&2; fail=1; fi; }

# A browser: each host's cookies, kept in order in $WORK/jar/<browser>/<host>,
# one "name=value" a line.
jar_set() {  # jar_set BROWSER HOST NAME VALUE; an empty VALUE deletes the cookie
  local f="$WORK/jar/$1/$2"
  mkdir -p "${f%/*}"
  touch "$f"
  awk -v n="$3=" 'index($0, n) != 1' "$f" >"$f.new"
  mv "$f.new" "$f"
  [ -z "$4" ] || printf '%s=%s\n' "$3" "$4" >>"$f"
}
jar_cookie() {  # jar_cookie BROWSER HOST: the Cookie header that browser sends to that host
  [ -f "$WORK/jar/$1/$2" ] || return 0
  awk 'NR > 1 { printf "; " } { printf "%s", $0 }' "$WORK/jar/$1/$2"
}
# sign_in BROWSER CASE: the browser holds a session for the mock's case. From
# contract 6 that is a session on the sign-in host, which the hand-off gives
# to the address; before it, the case rides on fa.test's own test cookie.
sign_in() {
  if [ "$contract" -ge 6 ]; then jar_set "$1" signin.test backbar-session "$2"
  else jar_set "$1" fa.test test_session "$2"; fi
}

# browse BROWSER HOST PATH [CURL ARGS...]: ask for HOST's PATH as the browser
# does, with that host's cookies and the given headers on every request, and
# follow a redirect only where a browser that the hand-off is serving would
# arrive at the page: a hop to a /_backbar path, and the return from
# /_backbar/session to the page asked for. Any other redirect, a sign-in page
# among them, is where the browser stops, so it is never read as the app's
# answer. Sets code, loc, hdrs (the headers) and body of the last response,
# and hops, the addresses asked for.
browse() {
  local b="$1" host="$2" path="$3" want="$2$3" n line nv name nhost npath
  local -a cookie
  shift 3
  hops="$host$path"
  for n in 1 2 3 4 5 6; do
    cookie=()
    [ -z "$(jar_cookie "$b" "$host")" ] || cookie=(-H "Cookie: $(jar_cookie "$b" "$host")")
    hdrs="$(curl -s -D - -o "$WORK/body" -H "Host: $host" ${cookie[@]+"${cookie[@]}"} "$@" "$base$path" | tr -d '\r')"
    body="$(cat "$WORK/body")"
    code="$(awk 'NR == 1 { print $2 }' <<<"$hdrs")"
    loc="$(awk 'tolower($1) == "location:" { print $2 }' <<<"$hdrs")"
    while IFS= read -r line; do
      nv="${line#*: }"
      nv="${nv%%;*}"
      name="${nv%%=*}"
      if grep -qiE ';[[:space:]]*max-age=(0|-)' <<<"$line"; then jar_set "$b" "$host" "$name" ""
      else jar_set "$b" "$host" "$name" "${nv#*=}"; fi
    done < <(grep -i '^set-cookie:' <<<"$hdrs" || true)
    case "$code" in 301|302|303|307|308) ;; *) return 0 ;; esac
    if [[ "$loc" =~ ^https?://([^/]+)(/.*)?$ ]]; then
      nhost="${BASH_REMATCH[1]}"; npath="${BASH_REMATCH[2]:-/}"
    elif [[ "$loc" == /* ]]; then
      nhost="$host"; npath="$loc"
    else
      return 0
    fi
    if [[ "$npath" != /_backbar/* ]] && ! [[ "$path" == /_backbar/session* && "$nhost$npath" == "$want" ]]; then
      return 0
    fi
    [ "$n" -lt 6 ] || { echo "  the hand-off did not end: $hops" >&2; return 0; }
    host="$nhost"; path="$npath"; hops="$hops -> $host$path"
  done
}

echo "1. authenticated request replaces spoofed identity with the auth values"
jar_set b1 fa.test vps_auth_session estate-secret
jar_set b1 fa.test test_session full
sign_in b1 full
browse b1 fa.test /admin/x \
  -H "Remote-User: attacker@evil.com" -H "Remote-Roles: spoofed-admin" \
  -H "Remote-Groups: spoofed-group" -H "Remote-Name: Spoofed Name" \
  -H "X-Auth-App: other" -H "X-Auth-Role: admin" \
  -H "X-Forwarded-Host: spoofed-host.example" -H "X-Forwarded-Prefix: /spoofed-prefix" \
  -H "X-Forwarded-Port: 6666" -H "Remote-Reader: spoofed-reader" -H "X-Reader: spoofed-reader"
check "Remote-User comes from auth"      "grep -qi 'Remote-User: realuser@example.com' <<<\"\$body\""
check "Remote-Roles comes from auth"     "grep -qi 'Remote-Roles: user' <<<\"\$body\""
check "spoofed Remote-User is stripped"  "! grep -qi 'attacker@evil.com' <<<\"\$body\""
check "spoofed Remote-Roles is stripped" "! grep -qi 'spoofed-admin' <<<\"\$body\""
check "spoofed Remote-Groups is stripped" "! grep -qi 'spoofed-group' <<<\"\$body\""
check "spoofed Remote-Name is stripped"   "! grep -qi 'Spoofed Name' <<<\"\$body\""
check "session cookie does not reach the app"  "! grep -qi 'estate-secret' <<<\"\$body\""
check "the app's other cookies still reach it" "grep -qi 'test_session=full' <<<\"\$body\""
if [ "$contract" -ge 5 ]; then
  check "spoofed X-Forwarded-* headers are stripped" "! grep -qiE 'spoofed-(host|prefix)|^X-Forwarded-Port: 6666' <<<\"\$body\""
fi
if [ "$contract" -ge 6 ]; then
  check "the address's session cookie does not reach the app" "! grep -qi 'fa.test~full' <<<\"\$body\""
  check "spoofed Remote-Reader and X-Reader do not reach the app" "! grep -qi 'spoofed-reader' <<<\"\$body\""
  check "the gateway never receives a client's identity headers"  "! grep -qi 'leaked@evil.example' <<<\"\$body\""
fi

echo "2. header omitted by auth is not satisfiable by a client-supplied copy"
sign_in b2 partial
browse b2 fa.test /admin/x \
  -H "Remote-Roles: admin" -H "Remote-Email: attacker@evil.com" \
  -H "Remote-Groups: admin" -H "Remote-Name: Forged Name"
check "Remote-User still present"        "grep -qi 'Remote-User: realuser@example.com' <<<\"\$body\""
check "client Remote-Roles not leaked"   "! grep -qiE 'Remote-Roles: admin' <<<\"\$body\""
check "client Remote-Email not leaked"   "! grep -qi 'attacker@evil.com' <<<\"\$body\""
check "client Remote-Groups not leaked"  "! grep -qiE '^Remote-Groups:' <<<\"\$body\""
check "client Remote-Name not leaked"    "! grep -qi 'Forged Name' <<<\"\$body\""

echo "3. unauthenticated guarded request redirects to sign-in; spoof cannot bypass"
code="$(curl -s -o /dev/null -w '%{http_code}' -H "Host: fa.test" -H "Remote-Roles: admin" "$base/admin/x")"
check "guarded path returns 302"         "[ '$code' = 302 ]"
# shellcheck disable=SC2034  # read by the checks, inside eval
loc="$(curl -s -D - -o /dev/null -H "Host: fa.test" "$base/admin/x" | tr -d '\r' | grep -i '^location:')"
check "redirect preserves return URL"    "grep -qi 'rd=/admin/x' <<<\"\$loc\""
if [ "$contract" -ge 6 ]; then
  check "the redirect stays on the address, at /_backbar/start" "grep -qi '^location: http://fa.test/_backbar/start?' <<<\"\$loc\""
fi
browse b3 fa.test /admin/x -H "Remote-User: attacker@evil.com" -H "Remote-Roles: admin"
check "a browser not signed in ends at the sign-in page" "[ '$code' = 302 ] && grep -q '/login?' <<<\"\$loc\""
check "the sign-in redirect is not the app's answer"     "! grep -qiE '^(Hostname|Remote-User):' <<<\"\$body\""

echo "4. a renewed session cookie reaches the browser"
renewed_name=vps_auth_session
[ "$contract" -lt 6 ] || renewed_name=backbar-session
sign_in b4 renew
browse b4 fa.test /admin/x
check "renewed Set-Cookie is forwarded"  "grep -qi '^set-cookie: $renewed_name=renewed' <<<\"\$hdrs\""
check "the renewed request reaches the app" "grep -qi 'Remote-User: realuser@example.com' <<<\"\$body\""

echo "5. public path is not gated"
code="$(curl -s -o /dev/null -w '%{http_code}' -H "Host: fa.test" "$base/")"
check "public path returns 200"          "[ '$code' = 200 ]"

if grep -q '{vars.scaffold_gateway}' "$AUTH_CADDY"; then
  echo "6. each site's guard asks the gateway its site names"
  jar_set b6 fb.test test_session full
  browse b6 fb.test /admin/x
  check "fb.test asks its own gateway"     "grep -qi 'Remote-User: second@example.net' <<<\"\$body\""
  sign_in b6 full
  browse b6 fa.test /admin/x
  check "fa.test still asks auth"          "grep -qi 'Remote-User: realuser@example.com' <<<\"\$body\""
  code="$(curl -s -o /dev/null -w '%{http_code}' -H "Host: fc.test" -H "Cookie: test_session=full" "$base/admin/x")"
  check "a site naming no gateway admits nobody" "[ '$code' -ge 500 ]"
else
  echo "6. skipped: apps/auth/auth.caddy still names auth:8080 (one gateway)"
fi

# The gateway sets the session cookie as __Secure-vps_auth_session under TLS
# from vps-scaffold-auth#174 on; a catalogue from before then never names it,
# and the gateway it ships with never sets it. From contract 6 the session is
# the address's own, __Host-backbar-session under TLS.
if [ "$contract" -ge 6 ]; then
  echo "7. the address's session cookie under its TLS name is renewed, and no session or state cookie reaches the app"
  jar_set b7 fa.test __Secure-vps_auth_session prefixed-first
  jar_set b7 fa.test test_session full
  jar_set b7 fa.test vps_auth_session plain-beside
  jar_set b7 fa.test __Host-backbar-state host-state-beside
  jar_set b7 fa.test __Host-backbar-session host-session-last
  sign_in b7 prefixed
  browse b7 fa.test /admin/x
  check "renewed __Host- Set-Cookie is forwarded" "grep -qi '^set-cookie: __Host-backbar-session=renewed-prefixed' <<<\"\$hdrs\""
  check "the renewal admits the request"          "grep -qi 'Remote-User: realuser@example.com' <<<\"\$body\""
  check "earlier __Secure- session cookie does not reach the app" "! grep -qi 'prefixed-first' <<<\"\$body\""
  check "earlier plain session cookie does not reach the app"     "! grep -qi 'plain-beside' <<<\"\$body\""
  check "__Host- state cookie does not reach the app"             "! grep -qi 'host-state-beside' <<<\"\$body\""
  check "__Host- session cookie does not reach the app"           "! grep -qi 'host-session-last' <<<\"\$body\""
  check "the address's session cookie does not reach the app"     "! grep -qi 'fa.test~prefixed' <<<\"\$body\""
  check "the app's other cookies still reach it"                  "grep -qi 'test_session=full' <<<\"\$body\""
  jar_set b7 fa.test __Host-backbar-session ""
  jar_set b7 fa.test backbar-state stale-state
  browse b7 fa.test /admin/x
  check "the state cookie does not reach the app"                 "grep -qi 'Remote-User: realuser@example.com' <<<\"\$body\" && ! grep -qi 'stale-state' <<<\"\$body\""
elif grep -q '__Secure-vps_auth_session' "$AUTH_CADDY"; then
  echo "7. the session cookie under its TLS name is renewed and stripped as the plain name is"
  # shellcheck disable=SC2034  # read by the checks, inside eval
  hdrs="$(curl -s -D - -H "Host: fa.test" -H "Cookie: test_session=prefixed" "$base/admin/x" | tr -d '\r')"
  check "renewed __Secure- Set-Cookie is forwarded" "grep -qi '^set-cookie: __Secure-vps_auth_session=renewed-prefixed' <<<\"\$hdrs\""
  check "the renewal admits the request"            "grep -qi 'Remote-User: realuser@example.com' <<<\"\$hdrs\""
  # shellcheck disable=SC2034  # read by the checks, inside eval
  body="$(curl -s -H "Host: fa.test" \
    -H "Cookie: __Secure-vps_auth_session=prefixed-first; test_session=full; vps_auth_session=plain-beside; __Secure-vps_auth_session=prefixed-last" \
    "$base/admin/x")"
  check "__Secure- session cookie, listed first, does not reach the app" "! grep -qi 'prefixed-first' <<<\"\$body\""
  check "__Secure- session cookie, listed last, does not reach the app"  "! grep -qi 'prefixed-last' <<<\"\$body\""
  check "plain session cookie beside it does not reach the app"          "! grep -qi 'plain-beside' <<<\"\$body\""
  check "the app's other cookies still reach it"                         "grep -qi 'test_session=full' <<<\"\$body\""
else
  echo "7. skipped: apps/auth/auth.caddy predates the __Secure- session cookie (vps-scaffold-auth#174)"
fi

if [ "$contract" -ge 6 ]; then
  echo "8. the hand-off gives each address its own session"
  sign_in b8 full
  browse b8 fa.test /admin/x
  check "the browser is handed a session at the address" "grep -q 'fa.test/_backbar/start.*signin.test/_backbar/hand-off.*fa.test/_backbar/session.*fa.test/admin/x' <<<\"\$hops\""
  check "the address holds its own session cookie"       "grep -qx 'backbar-session=fa.test~full' '$WORK/jar/b8/fa.test'"
  check "the hand-off's state cookie is cleared"         "! grep -q '^backbar-state=' '$WORK/jar/b8/fa.test'"
  browse b8 fa.test /admin/x
  check "the address's session admits the next request without a hand-off" "[ '$code' = 200 ] && [ \"\$hops\" = fa.test/admin/x ] && grep -qi 'Remote-User: realuser@example.com' <<<\"\$body\""
  code="$(curl -s -o /dev/null -w '%{http_code}' -H "Host: fa.test" "$base/_backbar/session?code=full")"
  check "a code without the browser's state sets no session" "[ '$code' = 400 ]"
  sign_in b8d full
  browse b8d fd.test /x
  check "the hand-off passes through a site guarded throughout" "grep -q 'fd.test/_backbar/start.*fd.test/_backbar/session.*fd.test/x' <<<\"\$hops\" && grep -qi 'Remote-User: realuser@example.com' <<<\"\$body\""
  sign_in b8r badreader
  browse b8r fa.test /admin/x
  check "a 2xx that names another kind of reader admits nothing" "! grep -qiE '^(Hostname|Remote-User):' <<<\"\$body\""
  sign_in b8n noreader
  browse b8n fa.test /admin/x
  check "a 2xx that names no kind of reader admits nothing" "! grep -qiE '^(Hostname|Remote-User):' <<<\"\$body\" && ! grep -qi '^Remote-' <<<\"\$hdrs\""
fi

if [ "$contract" -ge 7 ]; then
  echo "9. the snippets settle which Cross-Origin-Opener-Policy a page keeps"
  # opener PATH [CURL ARGS...]: the values of the header at fe.test's PATH.
  opener() {
    local path="$1"
    shift
    curl -s -D - -o /dev/null -H "Host: fe.test" "$@" "$base$path" | tr -d '\r' \
      | awk 'tolower($1) == "cross-origin-opener-policy:" { print $2 }' | paste -sd, -
  }
  # shellcheck disable=SC2034  # read by the checks, inside eval
  chromium='Sec-CH-UA: "Chromium";v="147", "Google Chrome";v="147"'
  check "a guarded page keeps its app's value in Chromium"      "[ \"\$(opener /admin/x -H \"\$chromium\")\" = same-origin ]"
  check "a guarded page has the default in every other browser" "[ \"\$(opener /admin/x)\" = unsafe-none ]"
  check "a public page has the default in every browser"        "[ \"\$(opener /public/x)\$(opener /public/x -H \"\$chromium\")\" = unsafe-noneunsafe-none ]"
  check "a public route has the default in every browser"       "[ \"\$(opener /open/x)\$(opener /open/x -H \"\$chromium\")\" = unsafe-noneunsafe-none ]"
fi

if [ "$fail" = 0 ]; then
  echo "role guard security checks passed."
else
  echo "role guard security checks FAILED" >&2
  exit 1
fi
