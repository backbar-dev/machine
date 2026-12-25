#!/usr/bin/env bash
# test-image-updates.sh -- the pinned Caddy and nginx can replace any version a
# server could be running, and a failed update can go back to it.
#
#   bash docker/tests/test-image-updates.sh
#
# caddy.base.yml declares that an earlier Caddy reads the data this one writes
# (vps-scaffold.deploy.migration: compatible), and vps-deploy rolls a failed
# update back on the strength of that. A server may skip releases, so this goes
# through every version pinned in the last 90 days (scripts/recent-pins.py).
# It runs the real service definitions on real volumes: the earlier Caddy
# obtains a certificate over ACME, the pinned one takes over and obtains
# another, then the earlier one starts again on what the pinned one wrote. A
# certificate that changed on the way was not read. A deliberately broken
# Caddy must then fail the health wait a deploy uses, with the earlier version
# coming back. The egress proxy keeps no data, so it only has to work at each
# version.
#
# Needs Docker, git history (the earlier pins come from it) and the network.
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
work="$(mktemp -d)"
export COMPOSE_PROJECT_NAME="imgupdate$$"
broken="$COMPOSE_PROJECT_NAME-broken:local"
compose() { docker compose --project-directory "$work" -f "$work/docker-compose.yml" "$@"; }
# shellcheck disable=SC2329  # run by the EXIT trap
cleanup() {
  compose down -v --remove-orphans >/dev/null 2>&1 || true
  docker image rm "$broken" >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT
fail() { echo "FAIL: $*" >&2; compose logs --tail 30 >&2 || true; exit 1; }
ok() { echo "ok: $*"; }

pin() { sed -n "s/^ *image: \($1:[^ ]*@sha256:[0-9a-f]*\)\$/\1/p" "$REPO/$2" | sort -u; }
new_caddy="$(pin caddy docker/caddy.base.yml)"
new_nginx="$(pin nginx docker/egress-proxy.yml)"
[[ -n "$new_caddy" && "$new_caddy" != *$'\n'* && -n "$new_nginx" ]] || { echo "FAIL: expected one Caddy and one nginx pin" >&2; exit 1; }
old_caddies="$(python3 "$REPO/scripts/recent-pins.py" docker/caddy.base.yml caddy)"
old_nginxes="$(python3 "$REPO/scripts/recent-pins.py" docker/egress-proxy.yml nginx)"
echo "Caddy: $new_caddy, from and back to:"$'\n'"$old_caddies"
echo "nginx: $new_nginx, from and back to:"$'\n'"$old_nginxes"

# --- A small server: the scaffold's own files, an ACME service and one app ---
mkdir -p "$work/scaffold/docker" "$work/.generated/caddy" "$work/apps/notes" "$work/acme"
cp "$REPO/docker/caddy.base.yml" "$REPO/docker/egress-proxy.yml" "$REPO/docker/run-caddy.sh" "$work/scaffold/docker/"
printf 'DOMAIN=example.org\n' > "$work/.env"
printf 'services:\n  notes:\n    image: example/notes:1\n' > "$work/apps/notes/docker-compose.yml"
printf '# scaffold-egress: ca.example.org -- the test\n# scaffold-egress-enforce -- the test\nnotes.example.org {\n\trespond 200\n}\n' \
  > "$work/apps/notes/notes.caddy"
python3 -I "$REPO/docker/render-egress.py" "$work" "$work/.generated/caddy" notes >/dev/null
relay="$(sed -n 's/^ *listen \(.*\):443;$/\1/p' "$work/.generated/caddy/egress/notes.conf")"
# Without storage_clean_interval off, certmagic issue 426: the storage cleaning at the start can delete a new
# certificate's folder, and Caddy tries again only after 60 seconds.
printf '{\n\tskip_install_trust\n\tstorage_clean_interval off\n}\nca.example.org {\n\ttls internal\n\tacme_server\n}\n' > "$work/acme/Caddyfile"
printf '{\n\tacme_ca https://ca.example.org/acme/local/directory\n\tacme_ca_root /acme/caddy/pki/authorities/local/root.crt\n\tstorage_clean_interval off\n}\n' > "$work/Caddyfile"
cat > "$work/docker-compose.yml" <<YML
include:
  - path: [scaffold/docker/caddy.base.yml, override.yml]
    project_directory: scaffold/docker
YML
cat > "$work/override.yml" <<YML
services:
  caddy:
    ports: !override []
    depends_on:
      ca: {condition: service_healthy}
    volumes: ["acme_data:/acme:ro"]
    networks:
      default: {aliases: [one.example.org, two.example.org]}
      notes_egress: {ipv4_address: 10.231.0.9}
  # The certificate authority, on one version throughout.
  ca:
    image: $new_caddy
    user: "65531:65531"
    entrypoint: ["/bin/sh", "-c", "exec caddy run --config /etc/caddy/Caddyfile"]
    volumes: ["$work/acme/Caddyfile:/etc/caddy/Caddyfile:ro", "acme_data:/data"]
    depends_on:
      ca-init: {condition: service_completed_successfully}
    healthcheck:
      test: ["CMD", "test", "-s", "/data/caddy/pki/authorities/local/root.crt"]
      interval: 1s
      retries: 30
    networks:
      default: {aliases: [ca.example.org]}
  ca-init:
    image: $new_caddy
    entrypoint: ["chown", "65531:65531", "/data"]
    volumes: ["acme_data:/data"]
  egress-notes:
    extends: {file: $work/scaffold/docker/egress-proxy.yml, service: egress}
    volumes: ["$work/.generated/caddy/egress/notes.conf:/etc/nginx/nginx.conf:ro"]
    networks:
      default:
      notes_egress: {ipv4_address: $relay}
networks:
  # The network and address the renderer gives the proxy.
  notes_egress:
    internal: true
    ipam: {config: [{subnet: 10.231.0.0/28}]}
volumes:
  acme_data:
YML
sites() {
  local s
  for s in "$@"; do printf '%s.example.org {\n\trespond "%s"\n}\n' "$s" "$s"; done > "$work/.generated/caddy/apps.caddy"
}
# start IMAGE: what a deploy does, bring the service up and wait for health.
start() {
  sed -i.bak "s|^\( *image: \)caddy:.*|\1$1|; s|^\( *image: \)$COMPOSE_PROJECT_NAME.*|\1$1|" "$work/scaffold/docker/caddy.base.yml"
  compose up -d --wait --wait-timeout 60 --force-recreate caddy >"$work/up.log" 2>&1
}
# certificate SITE: the fingerprint of the certificate Caddy serves, once it
# has one that the test's authority signed.
certificate() {
  local n
  for ((n = 0; n < 45; n++)); do
    # shellcheck disable=SC2016  # $1 is for the container's shell
    if compose exec -T caddy sh -c \
        'curl -fsS --cacert /acme/caddy/pki/authorities/local/root.crt -o /dev/null "https://$1.example.org" && cat /data/caddy/certificates/*/"$1".example.org/"$1".example.org.crt | sha256sum' \
        sh "$1" 2>/dev/null; then return; fi
    sleep 1
  done
  return 1
}

# --- Caddy: forward, then back, for each earlier version ----------------------
# went_back: the earlier Caddy starts and serves both certificates unchanged.
went_back() { start "$old_caddy" && [[ "$(certificate one)" == "$one" && "$(certificate two)" == "$two" ]]; }
for old_caddy in $old_caddies; do
  was="${old_caddy%%@*}"
  compose down -v >/dev/null 2>&1
  sites one
  start "$old_caddy" || { cat "$work/up.log" >&2; fail "$was did not start"; }
  one="$(certificate one)" || fail "$was did not obtain a certificate"
  sites one two
  start "$new_caddy" || { cat "$work/up.log" >&2; fail "the pinned Caddy did not start on the data of $was"; }
  [[ "$(certificate one)" == "$one" ]] || fail "the pinned Caddy did not keep the certificate of $was"
  two="$(certificate two)" || fail "the pinned Caddy did not obtain a certificate"
  went_back || fail "$was does not read what the pinned Caddy wrote, so a server that runs $was could not go back. A person must decide whether to take this version; the declaration in docker/caddy.base.yml does not change this result"
  ok "the pinned Caddy keeps the certificate of $was, and $was starts again with both certificates"
done

# --- A broken update ----------------------------------------------------------
docker build -q -t "$broken" - >/dev/null <<DOCKER
FROM $new_caddy
RUN printf '#!/bin/sh\necho broken on purpose >&2\nexit 1\n' > /usr/bin/caddy
DOCKER
if start "$broken"; then fail "a Caddy that cannot start passed the health wait"; fi
went_back || fail "$was did not come back after a broken update"
ok "a broken Caddy fails the health wait, and $was comes back with both certificates"

# --- The check can fail ---------------------------------------------------------
# Data the earlier version cannot read, as a newer storage format would be.
start "$new_caddy" || fail "the pinned Caddy did not start again"
# shellcheck disable=SC2016  # $f is for the container's shell
compose exec -T caddy sh -c 'for f in /data/caddy/certificates/*/two.example.org/two.example.org.*; do echo "format 2" > "$f"; done'
if went_back; then fail "unreadable data was not noticed"; fi
ok "data $was cannot read is noticed"

# --- The egress proxy -----------------------------------------------------------
sites one
start "$new_caddy" || fail "the pinned Caddy did not start for the proxy's test"
# through HOST: the status of a request that reaches HOST through the proxy.
through() {
  compose exec -T caddy curl -sS -o /dev/null -w '%{http_code}' --max-time 10 \
    --cacert /acme/caddy/pki/authorities/local/root.crt --connect-to "$1:443:$relay:443" "https://$1/acme/local/directory" 2>/dev/null
}
images="$new_nginx"
for old_nginx in $old_nginxes; do images="$old_nginx $images $old_nginx"; done
for image in $images; do
  sed -i.bak "s|^\( *image: \)nginx:.*|\1$image|" "$work/scaffold/docker/egress-proxy.yml"
  compose up -d --wait --wait-timeout 90 --no-deps --force-recreate egress-notes >"$work/up.log" 2>&1 \
    || { cat "$work/up.log" >&2; fail "the egress proxy did not start on $image"; }
  [[ "$(through ca.example.org)" == 200 ]] || fail "$image did not pass a granted host"
  if through one.example.org >/dev/null; then fail "$image passed a host that was not granted"; fi
done
[[ "$(compose config --format json | python3 -c 'import json, sys
print([v["type"] for v in json.load(sys.stdin)["services"]["egress-notes"]["volumes"] if not v.get("read_only")])')" == "[]" ]] \
  || fail "the egress proxy has a writable volume, so it may keep data"
ok "the egress proxy works at the pinned version and each earlier one, and keeps no data"
