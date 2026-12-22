#!/usr/bin/env bash
#
# Tests for scripts/server/check-caddy-adapt.sh: a server whose routes Caddy
# accepts passes, and one that imports an undefined snippet fails with a
# message naming the snippet. A rendered backbar.yaml copy loads beside the
# pinned gateway catalogue. Needs Docker (the check runs the pinned Caddy),
# PyYAML, and the network or INTERLOCK_DIR for the catalogue.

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

# A rendered backbar.yaml copy beside the sign-in gateway's own catalogue, at
# the commit pins/interlock.json names. The copy's site imports snippets from
# that catalogue, and Caddy refuses a matcher name defined twice in one site,
# so a new pin can stop every site on a server. INTERLOCK_DIR may name a clone
# that already holds the commit.
pin="$(python3 "$REPO/scripts/coverage/check.py" --print-pin)"
il="${INTERLOCK_DIR:-}"
if [ -z "$il" ]; then
  il="$WORK/interlock"
  git init -q "$il"
  git -C "$il" fetch -q --depth 1 https://github.com/backbar-dev/interlock.git "$pin"
fi

copies="$WORK/copies"
mkdir -p "$copies/ansible" "$copies/apps"
ln -s "$REPO" "$copies/scaffold"
printf 'all:\n  vars:\n    provision_data_class: health\n' > "$copies/ansible/inventory.yml"
cp -R "$REPO/docker/tests/fixtures/server-shapes/server1/apps/auth" "$copies/apps/auth"
git -C "$il" show "$pin:deploy/auth.caddy" > "$copies/apps/auth/auth.caddy"
printf 'include:\n  - apps/auth/docker-compose.yml\n' > "$copies/docker-compose.yml"
printf '# Routes live in the rendered bundle.\n' > "$copies/Caddyfile"

# make_copy NAME WHO: a copy whose one route is open to WHO.
make_copy() {
  mkdir "$copies/apps/$1"
  cat > "$copies/apps/$1/backbar.yaml" <<YAML
backbar: 1
name: $1
title: $1
site:
  port: 8080
  health: { command: [CMD, /app/healthcheck] }
data: { class: none }
routes:
  - { path: /**, methods: [GET, POST], who: $2 }
YAML
  printf 'backbar-decisions: 1\nimage: ghcr.io/backbar-dev/%s:main@sha256:%064d\n' "$1" 1 \
    > "$copies/apps/$1/backbar-decisions.yaml"
  if [ "$2" = public ]; then
    printf 'grants:\n  public: [{ path: /**, methods: [GET, POST], why: a page for everyone }]\n' \
      >> "$copies/apps/$1/backbar-decisions.yaml"
  fi
  printf '  - apps/%s/docker-compose.yml\n' "$1" >> "$copies/docker-compose.yml"
}
make_copy rolecopy user
make_copy opencopy public

if python3 "$REPO/scripts/server/render-backbar-compose.py" --root "$copies" >"$WORK/copies.out" 2>&1 \
    && bash "$REPO/docker/render-caddy-routes.sh" "$copies" >>"$WORK/copies.out" 2>&1 \
    && SERVER_ROOT="$copies" bash "$CHECK" >>"$WORK/copies.out" 2>&1; then
  ok "rendered copies load beside the pinned gateway catalogue"
else
  cat "$WORK/copies.out" >&2
  bad "rendered copies do not load beside the catalogue at Interlock $pin"
fi

# Caddy only meets a clash where a copy's site imports the snippet, and only
# for the routes rendered above, so every name is compared as well. The
# renderer's names all begin bbcopy_, and no catalogue name may.
# matcher_names FILE...: each matcher a file defines or uses, comments apart.
matcher_names() {
  sed 's/^[[:space:]]*#.*//' "$@" | grep -oE '(^|[[:space:]])@[A-Za-z_][A-Za-z0-9_-]*' \
    | sed 's/.*@//' | sort -u
}
matcher_names "$copies/apps/auth/auth.caddy" > "$WORK/catalogue.names"
matcher_names "$copies/apps/rolecopy/rolecopy.caddy" "$copies/apps/opencopy/opencopy.caddy" > "$WORK/copy.names"
shared="$(comm -12 "$WORK/catalogue.names" "$WORK/copy.names")"
unmarked="$(grep -v '^bbcopy_' "$WORK/copy.names" || true)"
reserved="$(grep '^bbcopy_' "$WORK/catalogue.names" || true)"
if [ -s "$WORK/catalogue.names" ] && [ -s "$WORK/copy.names" ] && [ -z "$shared$unmarked$reserved" ]; then
  ok "no matcher name is both the renderer's and the catalogue's"
else
  printf 'shared: %s\nrendered without bbcopy_: %s\ncatalogue with bbcopy_: %s\n' \
    "$shared" "$unmarked" "$reserved" >&2
  bad "the renderer's matcher names are not kept apart from the catalogue's"
fi

echo "$pass passed, $failures failed"
[ "$failures" -eq 0 ]
