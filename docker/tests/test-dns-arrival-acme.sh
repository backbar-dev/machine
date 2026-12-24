#!/usr/bin/env bash
# How a new server's Caddy treats Let's Encrypt while its DNS records are
# missing (vps-dns-arrival), run by CI and by hand:
#
#   bash docker/tests/test-dns-arrival-acme.sh [--unheld-seconds N]
#
# The scaffold's own Caddy image and run-caddy.sh, with production's settings,
# on a Docker network with no way out. On that network the names of Let's
# Encrypt's production and staging services lead to Pebble, Let's Encrypt's
# test server, through a proxy that records every request. Nothing here reaches
# a real certificate authority. The test shows that
#   - held back, Caddy has no public issuer at all in its running settings, so
#     it asks for nothing however long it waits and however often it restarts;
#   - once the names arrive, one restart makes one order for each name and
#     gets the certificates;
#   - not held back, every restart makes another failing order in production,
#     which is why the names are held.
# Needs docker, openssl and python3.
# shellcheck disable=SC2015
set -euo pipefail
here="$(cd "$(dirname "$0")/../.." && pwd)"
unheld=20
[[ "${1:-}" == --unheld-seconds ]] && unheld="$2"
failures=0
ok() { echo "ok: $1"; }
bad() { echo "FAIL: $1"; failures=$((failures + 1)); }

caddy_image="$(sed -n 's/^    image: \(caddy:.*\)$/\1/p' "$here/docker/caddy.base.yml" | tail -1)"
pebble_image=ghcr.io/letsencrypt/pebble@sha256:0c81f05db371f436c97fb894bd6d2ab8fc9c8e2ce40f8bef8a8e15941bcd75ef
dns_image=ghcr.io/letsencrypt/pebble-challtestsrv@sha256:0152c8cb506e2ecba2900ed47d23932e27e3e6575a7d2c8ef93c7719ee3dea4c
id="dnsarrival$$"
work="$(mktemp -d)"
cleanup() {
  docker rm -f "$id-caddy" "$id-front" "$id-pebble" "$id-dns" >/dev/null 2>&1 || true
  docker volume rm "$id-data" >/dev/null 2>&1 || true
  docker network rm "$id" >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT
chmod 755 "$work"

# A throwaway authority that vouches for the proxy under Let's Encrypt's names.
le=acme-v02.api.letsencrypt.org staging=acme-staging-v02.api.letsencrypt.org zero=acme.zerossl.com
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=test authority" \
  -keyout "$work/ca.key" -out "$work/ca.pem" 2>/dev/null
openssl req -newkey rsa:2048 -nodes -subj "/CN=$le" -keyout "$work/front.key" -out "$work/front.csr" 2>/dev/null
printf 'subjectAltName=DNS:%s,DNS:%s,DNS:%s\n' "$le" "$staging" "$zero" > "$work/san"
openssl x509 -req -in "$work/front.csr" -CA "$work/ca.pem" -CAkey "$work/ca.key" -CAcreateserial -days 2 \
  -extfile "$work/san" -out "$work/front.pem" 2>/dev/null
cat > "$work/front.caddy" <<CADDY
{
	auto_https off
}
https://$le, https://$staging, https://$zero {
	tls /w/front.pem /w/front.key
	log {
		output stdout
		format json
	}
	rewrite /directory /dir
	reverse_proxy https://pebble:14000 {
		header_up Host {host}
		transport http {
			tls_insecure_skip_verify
		}
	}
}
CADDY
cat > "$work/pebble.json" <<'JSON'
{"pebble": {"listenAddress": "0.0.0.0:14000", "managementListenAddress": "0.0.0.0:15000",
 "certificate": "test/certs/localhost/cert.pem", "privateKey": "test/certs/localhost/key.pem",
 "httpPort": 80, "tlsPort": 443, "ocspResponderURL": "", "externalAccountBindingRequired": false}}
JSON
# shellcheck disable=SC2016  # Caddy, not the shell, fills in the domain
printf '{$DOMAIN}, auth.{$DOMAIN} {\n\trespond "the site"\n}\n' > "$work/Caddyfile"
: > "$work/apps.caddy"
chmod -R a+rX "$work"

docker network create --internal "$id" >/dev/null
docker run -d --name "$id-dns" --network "$id" --network-alias challdns "$dns_image" \
  -defaultIPv4 "" -defaultIPv6 "" -dnsserver :8053 -http01 "" -https01 "" -tlsalpn01 "" -doh "" -management :8055 >/dev/null
docker run -d --name "$id-pebble" --network "$id" --network-alias pebble -e PEBBLE_VA_NOSLEEP=1 -e PEBBLE_WFE_NONCEREJECT=0 \
  -v "$work/pebble.json:/pebble.json:ro" "$pebble_image" -config /pebble.json -dnsserver challdns:8053 >/dev/null
docker run -d --name "$id-front" --network "$id" --network-alias "$le" --network-alias "$staging" --network-alias "$zero" \
  -v "$work:/w:ro" "$caddy_image" caddy run --config /w/front.caddy --adapter caddyfile >/dev/null

# start <0|1>: Caddy as compose starts it, with the hold off or on.
start() {
  docker rm -f "$id-caddy" >/dev/null 2>&1 || true
  docker run -d --name "$id-caddy" --network "$id" --tmpfs /tmp --tmpfs /run/caddy-admin -v "$id-data:/data" \
    -e DOMAIN=clinic.example.org -e ACME_EMAIL=owner@example.org -e VPS_RESTORE_LOCAL_TLS="$1" -e SSL_CERT_FILE=/w/ca.pem \
    -v "$work:/w:ro" -v "$work/Caddyfile:/etc/caddy/Caddyfile:ro" -v "$work/apps.caddy:/etc/caddy/apps.caddy:ro" \
    -v "$here/docker/run-caddy.sh:/usr/local/bin/run-caddy.sh:ro" "$caddy_image" /bin/sh /usr/local/bin/run-caddy.sh >/dev/null
  for _ in $(seq 30); do
    docker exec "$id-caddy" curl -fsS -o /dev/null --unix-socket /run/caddy-admin/admin.sock http://localhost/config/ 2>/dev/null && return
    sleep 1
  done
  bad "Caddy did not start: $(docker logs "$id-caddy" 2>&1 | tail -3)"
}
# asked <host> [<path>]: how many requests a certificate authority has had.
asked() {
  docker logs "$id-front" 2>/dev/null | python3 -c '
import json, sys
host, path, n = sys.argv[1], sys.argv[2], 0
for line in sys.stdin:
    try:
        r = json.loads(line).get("request")
    except ValueError:
        continue
    n += bool(r and (host == "any" or r["host"] == host) and r["uri"].startswith(path))
print(n)' "$1" "${2:-/}"
}
answers() { docker exec "$id-caddy" curl -ks --resolve "$1:443:127.0.0.1" "https://$1/" 2>/dev/null || true; }

# --- held back --------------------------------------------------------------
for _ in 1 2 3; do start 1; sleep 3; done
[[ "$(asked any)" == 0 ]] && ok "held back, three starts ask no certificate authority for anything" \
  || bad "a held server asked $(asked any) time(s)"
issuers="$(docker exec "$id-caddy" curl -s --unix-socket /run/caddy-admin/admin.sock http://localhost/config/apps/tls \
  | python3 -c '
import json, sys
p = json.load(sys.stdin)["automation"]["policies"]
print(sorted({i["module"] for x in p for i in x.get("issuers", [{"module": "public (the default)"}])}))')"
[[ "$issuers" == "['internal']" ]] && ok "held back, Caddy has no public issuer, so no later attempt can happen" || bad "issuers while held: $issuers"
[[ "$(answers clinic.example.org)" == "the site" && "$(answers auth.clinic.example.org)" == "the site" ]] \
  && ok "held back, each site still answers the deploy's probes over TLS" || bad "a held site does not answer"

# --- the records arrive -----------------------------------------------------
ip="$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$id-caddy")"
set_dns() {
  local h
  for h in clinic.example.org auth.clinic.example.org; do
    docker exec "$id-front" curl -fsS -o /dev/null -d "{\"host\":\"$h.\",\"addresses\":[\"$1\"]}" http://challdns:8055/add-a
  done
}
set_dns "$ip"
start 0
now="$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$id-caddy")"
[[ "$now" == "$ip" ]] || bad "the test's own address moved from $ip to $now"
issuer=""
for _ in $(seq 60); do
  issuer="$(docker exec "$id-caddy" curl -ksv --resolve auth.clinic.example.org:443:127.0.0.1 https://auth.clinic.example.org/ 2>&1 | sed -n 's/^\* *issuer: //p' || true)"
  [[ "$issuer" == *Pebble* ]] && break
  sleep 1
done
sleep 3
orders="$(asked "$le" /order-plz)"
[[ "$issuer" == *Pebble* && "$orders" == 2 && "$(asked "$staging")" == 0 ]] \
  && ok "after the arrival, one restart makes one order for each of the two names and gets the certificates" \
  || bad "arrival: $orders order(s), issuer '$issuer'"
start 0; sleep 5
[[ "$(asked "$le" /order-plz)" == "$orders" ]] && ok "a later restart keeps the certificates and orders nothing" || bad "a restart ordered again"

# --- for comparison: not held back ------------------------------------------
docker rm -f "$id-caddy" >/dev/null; docker volume rm "$id-data" >/dev/null
set_dns 192.0.2.1
for h in clinic.example.org auth.clinic.example.org; do
  docker exec "$id-front" curl -fsS -o /dev/null -d "{\"host\":\"$h.\"}" http://challdns:8055/clear-a
done
before="$orders"
for _ in 1 2 3; do start 0; sleep "$unheld"; done
wasted=$(( $(asked "$le" /order-plz) - before ))
echo "    not held back, three starts of ${unheld}s each: $wasted failing production order(s), $(asked "$staging" /order-plz) in staging"
((wasted >= 6)) && ok "not held back, each start makes another failing production order for each name" || bad "the comparison made $wasted order(s)"

echo
if ((failures)); then docker logs "$id-caddy" 2>&1 | tail -15; echo "$failures check(s) failed"; exit 1; fi
echo "all DNS arrival certificate checks passed"
