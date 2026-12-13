#!/usr/bin/env bash
#
# Tests for scripts/server/check-caddy-adapt.sh: a server whose routes Caddy
# accepts passes, and one that imports an undefined snippet fails with a
# message naming the snippet. Needs Docker (the check runs the pinned Caddy).

# shellcheck disable=SC2016  # the Caddy routes below carry literal {$DOMAIN} placeholders
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
CHECK="$REPO/scripts/server/check-caddy-adapt.sh"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

pass=0
failures=0
ok() { echo "ok: $1"; pass=$((pass + 1)); }
bad() { echo "FAIL: $1" >&2; failures=$((failures + 1)); }

# make_server NAME BUNDLE: a minimal server root with the scaffold linked in.
make_server() {
  local dir="$WORK/$1"
  mkdir -p "$dir/.generated/caddy"
  ln -s "$REPO" "$dir/scaffold"
  printf '# Routes live in the rendered bundle.\n' > "$dir/Caddyfile"
  printf '%s\n' "$2" > "$dir/.generated/caddy/apps.caddy"
  echo "$dir"
}

good="$(make_server good '(error_pages) {
	handle_errors {
		respond "{err.status_code}"
	}
}
site.{$DOMAIN} {
	import error_pages /srv/www/site
	root * /srv/www/site
	file_server
}')"
if SERVER_ROOT="$good" bash "$CHECK" >"$WORK/good.out" 2>&1; then
  ok "a configuration Caddy accepts passes"
else
  cat "$WORK/good.out" >&2
  bad "a configuration Caddy accepts was refused"
fi

missing="$(make_server missing 'site.{$DOMAIN} {
	import error_pages /srv/www/site
	root * /srv/www/site
	file_server
}')"
if SERVER_ROOT="$missing" bash "$CHECK" >"$WORK/missing.out" 2>&1; then
  bad "an import of an undefined snippet passed"
elif grep -q "imports the snippet 'error_pages'" "$WORK/missing.out"; then
  ok "an import of an undefined snippet fails and names the snippet"
else
  cat "$WORK/missing.out" >&2
  bad "an import of an undefined snippet failed without naming the snippet"
fi

broken="$(make_server broken 'site.{$DOMAIN} {
	no_such_directive on
}')"
if SERVER_ROOT="$broken" bash "$CHECK" >"$WORK/broken.out" 2>&1; then
  bad "an unknown directive passed"
elif grep -q "Caddy refuses this configuration" "$WORK/broken.out"; then
  ok "an unknown directive fails"
else
  cat "$WORK/broken.out" >&2
  bad "an unknown directive failed without the general message"
fi

echo "$pass passed, $failures failed"
[ "$failures" -eq 0 ]
