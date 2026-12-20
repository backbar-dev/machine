#!/usr/bin/env bash
# The worked example of docs/adding-an-existing-image.md, end to end: the
# Uptime Kuma handover (fixtures/handover-uptime-kuma.yaml) goes through
# register-app into a stand-in server repo, and the result must pass what a
# server's CI runs on it, as they are on this commit:
#
#   1. register-app writes apps/uptime-kuma/;
#   2. the route renderer accepts the snippet, and route-access.tsv and
#      app-roles.tsv list its guard and its open paths;
#   3. docker compose config resolves the stack, and the compose audit's
#      static mode (check-compose-hardening.py --compose-config) passes every
#      CIS Docker section 5 control for the app and its init, with the deploy
#      account's uid 1000 forbidden;
#   4. check-image-pins passes;
#   5. the pinned Caddy adapts the assembled routes (check-caddy-adapt.sh),
#      with a stand-in for the gateway's snippet catalogue.
#
# With BYO_LIVE=1 it also starts the app as compose would on the server and
# waits for it to report healthy, as the uid it was given, on a read-only
# root, then runs the compose audit against the running containers. That
# pulls the Uptime Kuma image, so CI leaves it to a person.
#
#   bash scripts/tests/test-register-app-image.sh
#   BYO_LIVE=1 bash scripts/tests/test-register-app-image.sh
#
# Docker is needed; the test fails plainly without it.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
scaffold="$(cd "$here/../.." && pwd)"
work="$(mktemp -d)"
project="byo-test-$$"
root="$work/server"
cleanup() {
  if [[ "${BYO_LIVE:-}" == 1 ]]; then
    (cd "$root" && docker compose -p "$project" down -v --remove-orphans >/dev/null 2>&1) || true
  fi
  rm -rf "$work"
}
trap cleanup EXIT

failures=0
pass() { echo "PASS: $*"; }
fail() { echo "FAIL: $*" >&2; failures=$((failures + 1)); }

docker info >/dev/null 2>&1 || { echo "FAIL: Docker is not running" >&2; exit 1; }

mkdir -p "$root/apps/auth"
ln -s "$scaffold" "$root/scaffold"
printf '# Routes live in the app snippets.\n' > "$root/Caddyfile"
printf 'DOMAIN=example.org\n' > "$root/.env"
cat > "$root/docker-compose.yml" <<'EOF'
include:
  - scaffold/docker/caddy.base.yml
  - .generated/caddy/networks.yml
  - apps/auth/docker-compose.yml
  - apps/uptime-kuma/docker-compose.yml
EOF
caddy_image="$(grep -oE 'caddy:[^ ]+@sha256:[0-9a-f]{64}' "$scaffold/docker/caddy.base.yml" | head -1)"
cat > "$root/apps/auth/docker-compose.yml" <<EOF
services:
  auth:
    image: $caddy_image
    command: ["caddy", "respond", "--listen", ":8080", "ok"]
    user: "10900:10900"
    cap_drop: [ALL]
    security_opt: [no-new-privileges:true]
    read_only: true
    cgroup_parent: vps-noswap.slice
    mem_limit: 64m
    pids_limit: 32
    healthcheck:
      test: ["CMD", "true"]
      start_period: 60s
EOF
# A stand-in for the gateway's snippet catalogue: the two snippets that the
# registered app imports, taking the same arguments.
cat > "$root/apps/auth/auth.caddy" <<'EOF'
(role) {
	route {
		reverse_proxy {args[2]}
	}
}
(strip_public) {
	header_up -Remote-User
}
# scaffold-lint: public -- a test fixture
auth.{$DOMAIN} {
	reverse_proxy auth:8080
}
EOF

# 1. register-app.
if out="$(python3 "$scaffold/scripts/server/register-app.py" --root "$root" \
          "$here/fixtures/handover-uptime-kuma.yaml" 2>&1)"; then
  pass "register-app wrote apps/uptime-kuma/"
else
  fail "register-app refused the worked example: $out"
fi

# 2. The renderer.
if out="$(cd "$root" && bash scaffold/docker/render-caddy-routes.sh 2>&1)"; then
  pass "the renderer accepts the snippet"
else
  fail "the renderer refused the snippet: $out"
fi
access="$root/.generated/caddy/route-access.tsv"
roles="$root/.generated/caddy/app-roles.tsv"
# shellcheck disable=SC2016 # {$DOMAIN} is Caddy's placeholder, matched literally
if awk -F'\t' '$1 == "status.{$DOMAIN}" && $2 == "roles" && $3 == "uptime-kuma user" { found = 1 } END { exit !found }' "$access"; then
  pass "route-access.tsv lists the site's role guard"
else
  fail "route-access.tsv does not list the guard: $(cat "$access" 2>/dev/null)"
fi
if awk -F'\t' '$1 == "@open" && $2 == "uptime-kuma" && $3 == "/api/push/*" { o = 1 }
               $1 == "@label" && $2 == "uptime-kuma" && $3 == "Uptime Kuma" { l = 1 } END { exit !(o && l) }' "$roles"; then
  pass "app-roles.tsv lists the label and the open push path"
else
  fail "app-roles.tsv is missing the label or the open path: $(cat "$roles" 2>/dev/null)"
fi

# 3. Compose config and the audit's static mode.
config="$work/config.json"
if (cd "$root" && docker compose -p "$project" config --format json > "$config" 2>"$work/config.err"); then
  pass "docker compose config resolves the stack"
  if out="$(python3 "$scaffold/ansible/files/compose-audit/check-compose-hardening.py" \
            --compose-config "$config" --compose-project "$project" --forbid-uid 1000 2>&1)"; then
    pass "the compose audit passes every control for the app and its init ($(printf '%s\n' "$out" | tail -1))"
  else
    fail "the compose audit failed: $(printf '%s\n' "$out" | grep -v '\[PASS\]')"
  fi
  if python3 - "$config" <<'PY'
import json, sys
s = json.load(open(sys.argv[1]))["services"]
app, init = s["uptime-kuma"], s["uptime-kuma--init"]
assert app["user"] == "10050:10050" and app["read_only"] is True, app
assert not app.get("ports"), app.get("ports")
assert app["labels"]["vps-scaffold.deploy.migration"] == "incompatible"
assert init["network_mode"] == "none"
assert app["depends_on"]["uptime-kuma--init"]["condition"] == "service_completed_successfully"
PY
  then
    pass "the resolved app runs as its own uid, read-only, with no port, after its init"
  else
    fail "the resolved services are not as register-app wrote them"
  fi
else
  fail "docker compose config failed: $(cat "$work/config.err")"
fi

# 4. Image pins.
if out="$(SERVER_ROOT="$root" bash "$scaffold/scripts/server/check-image-pins.sh" 2>&1)"; then
  pass "check-image-pins passes"
else
  fail "check-image-pins failed: $out"
fi

# 5. Caddy adapts the assembled routes.
if out="$(SERVER_ROOT="$root" bash "$scaffold/scripts/server/check-caddy-adapt.sh" 2>&1)"; then
  pass "Caddy accepts the assembled routes"
else
  fail "Caddy refused the assembled routes: $out"
fi

if [[ "${BYO_LIVE:-}" == 1 ]]; then
  if (cd "$root" && docker compose -p "$project" up -d --wait --wait-timeout 300 uptime-kuma >"$work/up.log" 2>&1); then
    pass "the app starts and reports healthy"
    who="$(cd "$root" && docker compose -p "$project" exec -T uptime-kuma sh -c 'id -u; touch /probe 2>&1 || true')"
    if [[ "$who" == 10050* && "$who" == *"Read-only file system"* ]]; then
      pass "the app runs as 10050 on a read-only root"
    else
      fail "the app's uid or root is not as written: $who"
    fi
    if out="$(python3 "$scaffold/ansible/files/compose-audit/check-compose-hardening.py" \
              --compose-project "$project" --forbid-uid 1000 2>&1)"; then
      pass "the compose audit passes against the running containers"
    else
      fail "the compose audit failed against the running containers: $(printf '%s\n' "$out" | grep -v '\[PASS\]')"
    fi
  else
    fail "the app did not become healthy: $(tail -20 "$work/up.log")"
  fi
fi

if [[ "$failures" -gt 0 ]]; then
  echo "$failures check(s) failed" >&2
  exit 1
fi
echo "All register-app image checks passed."
