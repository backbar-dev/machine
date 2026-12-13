#!/usr/bin/env bash
#
# check-caddy-adapt.sh: load this server's Caddy configuration exactly as the
# Caddy container assembles it at start, and refuse it if Caddy would refuse
# it.
#
# The renderer checks each app's snippet on its own, but only Caddy can tell
# whether the assembled whole parses: an `import` of a snippet that no file
# defines (error_pages, role_gate_person from a newer gateway catalogue), a
# directive Caddy does not know, or a site address used twice. On the box any
# of those stops Caddy, and every site on the server, the sign-in gateway
# included, goes down with it. This check finds them before the deploy.
#
# It runs the Caddy image pinned in scaffold/docker/caddy.base.yml with no
# network, builds the configuration with the scaffold's own run-caddy.sh from
# the committed Caddyfile and .generated/caddy/apps.caddy, and runs
# `caddy adapt --validate` on it. No secret is read: {$VARS} in the routes get
# placeholder values.
#
#   bash scaffold/scripts/server/check-caddy-adapt.sh
#
# Needs Docker. Run it after re-rendering the routes.

set -euo pipefail

# The server repo root: this file is installed at <server>/scaffold/scripts/server/,
# so three levels up, unless the calling shim says otherwise.
ROOT_DIR="${SERVER_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)}"
cd "$ROOT_DIR"

fail() { echo "check-caddy-adapt: $*" >&2; exit 1; }

CADDY_BASE="scaffold/docker/caddy.base.yml"
RUN_CADDY="scaffold/docker/run-caddy.sh"
BUNDLE=".generated/caddy/apps.caddy"
[ -f "$CADDY_BASE" ] && [ -f "$RUN_CADDY" ] \
  || fail "the scaffold submodule is not checked out. Run: git submodule update --init"
[ -f Caddyfile ] || fail "there is no Caddyfile at the repository root; the server template ships one, so restore it from the template"
[ -f "$BUNDLE" ] \
  || fail "$BUNDLE is missing. Run: bash scaffold/docker/render-caddy-routes.sh && git add .generated"
command -v docker >/dev/null 2>&1 || fail "Docker is needed to run Caddy for this check"

CADDY_IMAGE="$(grep -oE 'image: *caddy:[^ ]+@sha256:[0-9a-f]{64}' "$CADDY_BASE" | head -1 | sed 's/^image: *//')"
[ -n "$CADDY_IMAGE" ] || fail "no digest-pinned caddy image found in $CADDY_BASE"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# run-caddy.sh assembles /tmp/Caddyfile and then starts Caddy. The copy here
# stops at the assembly and adapts instead, so the configuration checked is
# the one production builds. If run-caddy.sh no longer ends that way, this
# check must be updated with it, so that case fails rather than passing.
# shellcheck disable=SC2016  # the literal line in run-caddy.sh
run_line='exec caddy run --config "$generated_config" --adapter caddyfile'
grep -qxF "$run_line" "$RUN_CADDY" \
  || fail "$RUN_CADDY no longer ends with the line this check replaces; update check-caddy-adapt.sh to match it"
awk -v line="$run_line" '$0 == line {
    print "caddy adapt --config \"$generated_config\" --adapter caddyfile --validate >/dev/null"
    next
  } { print }' "$RUN_CADDY" > "$WORK/run-caddy.sh"

# Every {$VAR} the routes read gets a placeholder; DOMAIN gets a real-looking
# domain so the site addresses parse.
env_args=(-e DOMAIN=example.com)
while IFS= read -r var; do
  [ "$var" = DOMAIN ] && continue
  env_args+=(-e "$var=ci-placeholder")
done < <(cat Caddyfile "$BUNDLE" | grep -oE '\{\$[A-Za-z_][A-Za-z0-9_]*' | cut -c3- | sort -u)

echo "Adapting the assembled Caddy configuration with $CADDY_IMAGE"
if ! out="$(docker run --rm --network none --user 65531:65531 --read-only \
    --tmpfs /tmp --tmpfs /data --tmpfs /config --tmpfs /var/log/caddy \
    "${env_args[@]}" \
    -v "$ROOT_DIR/Caddyfile:/etc/caddy/Caddyfile:ro" \
    -v "$ROOT_DIR/$BUNDLE:/etc/caddy/apps.caddy:ro" \
    -v "$WORK/run-caddy.sh:/usr/local/bin/run-caddy.sh:ro" \
    --entrypoint /bin/sh "$CADDY_IMAGE" /usr/local/bin/run-caddy.sh 2>&1)"; then
  printf '%s\n' "$out" >&2
  if printf '%s' "$out" | grep -q 'File to import not found'; then
    snippet="$(printf '%s' "$out" | sed -n 's/.*File to import not found: \([^,"]*\).*/\1/p' | head -1)"
    cat >&2 <<EOF

check-caddy-adapt: a route imports the snippet '${snippet}', which no file on
this server defines, so Caddy would refuse to start and every site would go
down. Either define the snippet (the role guards come from the gateway's
catalogue, apps/auth/auth.caddy, copied from vps-scaffold-auth's
deploy/auth.caddy; error_pages comes with the site builder, apps/orchestrator/
orchestrator.caddy) or remove the import from the app's .caddy file. Then
re-render with: bash scaffold/docker/render-caddy-routes.sh
EOF
  else
    cat >&2 <<EOF

check-caddy-adapt: Caddy refuses this configuration, so it would not start on
the server. The line number above counts from the top of the assembled file
(the global options, then the Caddyfile, then .generated/caddy/apps.caddy).
Fix the app's .caddy file it points to, then re-render with:
bash scaffold/docker/render-caddy-routes.sh
EOF
  fi
  exit 1
fi
echo "check-caddy-adapt: Caddy accepts the assembled configuration."
