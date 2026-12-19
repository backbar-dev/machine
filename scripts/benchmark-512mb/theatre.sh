#!/usr/bin/env bash
# theatre.sh: assemble the throwaway server repository (a "Theatre") that the
# 512 MB benchmark deploys, in the shape a real one has: Machine's docker/
# folder as scaffold/, Machine's Caddy service, Interlock as apps/auth, and
# three apps. Nothing in it is secret: every key is made for the run.
#
#   INTERLOCK_SRC=DIR GAS_SRC=DIR scripts/benchmark-512mb/theatre.sh OUTDIR
#
# INTERLOCK_SRC is a checkout of Interlock, GAS_SRC one of
# Gas. OUTDIR gets theatre/ (what goes to the server),
# interlock.tgz and gas.tgz (what the server builds images from) and
# keys.env. The apps are bench1 and bench2, two copies of Gas's starter app
# under the names the load tool's seeded sessions hold roles for, and Monitor.
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
OUT=${1:?usage: theatre.sh OUTDIR}
: "${INTERLOCK_SRC:?set INTERLOCK_SRC to a vps-scaffold-auth checkout}" "${GAS_SRC:?set GAS_SRC to a vps-app-template checkout}"
DOMAIN=${BENCH_DOMAIN:-bench.test}
mkdir -p "$OUT"; OUT=$(cd "$OUT" && pwd)
T=$OUT/theatre
rm -rf "$T"; mkdir -p "$T/scaffold" "$T/apps/auth" "$T/apps/bench1" "$T/apps/bench2" "$T/apps/monitor"

# Machine's renderer and its shared rules at the same commit.
git -C "$REPO" archive HEAD docker scripts/server/backbarlib.py | tar -x -C "$T/scaffold"

# Keys, made for the run.
{ read -r SIGN; read -r SIGN_PUB; } < <(cd "$INTERLOCK_SRC" && go run . -gen-signing-key)
printf '%s\n' "$SIGN_PUB" >"$T/apps/auth/signing-keys.pub"
cat >"$T/apps/auth/.env" <<ENV
AUTH_PUBLIC_URL=https://auth.$DOMAIN
ADMIN_EMAILS=admin@example.org
TOTP_SETUP_CODE=$(openssl rand -hex 16)
SESSION_SECRET=$(openssl rand -hex 32)
DATA_ENCRYPTION_KEY=$(openssl rand -hex 32)
AUTH_SIGNING_KEY=$SIGN
AUTH_SIGNING_KEYS_FILE=/etc/vps-auth/signing-keys.pub
EMAIL_BACKEND=log
COOKIE_INSECURE=true
TOTP_ENABLED=true
PASSKEYS_ENABLED=true
ENV
echo "DOMAIN=$DOMAIN" >"$T/.env"

# The gateway: Interlock's own guard snippets, and a compose file in the shape
# of a Theatre's apps/auth (the image is built on the server from INTERLOCK_SRC).
# The server repositories add one marker line, which says the sign-in site is public.
{ echo '# scaffold-lint: public -- the sign-in service itself'; cat "$INTERLOCK_SRC/deploy/auth.caddy"; } >"$T/apps/auth/auth.caddy"
cat >"$T/apps/auth/docker-compose.yml" <<'YML'
services:
  auth:
    image: interlock-bench:local
    restart: unless-stopped
    user: "65532:65532"
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    env_file:
      - path: ./.env
        required: false
    environment:
      - DOMAIN=${DOMAIN}
      - GOMEMLIMIT=100MiB
      - OTP_LENGTH=6
      - OTP_MAX_TOTAL_ATTEMPTS=10
      - RESTORE_GUARD_DIR=/guard
      - ROUTE_ACCESS_FILE=/etc/vps-auth/route-access.tsv
      - APP_ROLES_FILE=/etc/vps-auth/app-roles.tsv
    volumes:
      - auth_data:/data
      - auth_guard:/guard
      - ./signing-keys.pub:/etc/vps-auth/signing-keys.pub:ro
      - ../../.generated/caddy/route-access.tsv:/etc/vps-auth/route-access.tsv:ro
      - ../../.generated/caddy/app-roles.tsv:/etc/vps-auth/app-roles.tsv:ro
    read_only: true
    tmpfs:
      - /tmp:size=16m,noexec,nosuid,nodev
    cgroup_parent: vps-noswap.slice
    oom_score_adj: -800
    mem_limit: 128m
    pids_limit: 128
    healthcheck:
      test: ["CMD", "/app", "-healthcheck"]
      interval: 15s
      timeout: 5s
      retries: 3
      start_period: 120s
volumes:
  auth_data:
  auth_guard:
YML

# Two copies of Gas's starter app, renamed so that each holds its own role.
gas_app() { # N
  local n=$1 name=bench$1 d=$T/apps/bench$1
  cp "$GAS_SRC/deploy/apps/starterapp/docker-compose.yml" "$d/docker-compose.yml"
  cp "$GAS_SRC/deploy/apps/starterapp/starterapp.caddy" "$d/$name.caddy"
  sed -i.bak -e "s/starterapp/$name/g" -e "s#ghcr.io/OWNER/REPO:main#bench-gas$n:local#" \
    -e "s/^starter\.{\$DOMAIN}/app$n.{\$DOMAIN}/" "$d/docker-compose.yml" "$d/$name.caddy"
  rm -f "$d"/*.bak
  cat >"$d/.env" <<ENV
PUBLIC_URL=https://app$n.$DOMAIN
GATEWAY_ASSERTION=enforce
GATEWAY_SIGNING_KEYS_FILE=/etc/vps-auth/signing-keys.pub
EMAIL_BACKEND=off
TIME_ZONE=Australia/Melbourne
ENV
}
gas_app 1; gas_app 2

# Monitor, as its repository ships it.
cp "$HERE/apps/monitor.compose.yml" "$T/apps/monitor/docker-compose.yml"
cp "$HERE/apps/monitor.caddy" "$T/apps/monitor/monitor.caddy"
cat >"$T/apps/monitor/.env" <<ENV
PUBLIC_URL=https://monitor.$DOMAIN
SITE_ORIGIN=https://$DOMAIN
EVIDENCE_DIR=/evidence
EMAIL_BACKEND=off
ENV

cat >"$T/docker-compose.yml" <<'YML'
include:
  - scaffold/docker/caddy.base.yml
  - .generated/caddy/networks.yml
  - apps/auth/docker-compose.yml
  - apps/bench1/docker-compose.yml
  - apps/bench2/docker-compose.yml
  - apps/monitor/docker-compose.yml
YML
# The server's Caddyfile: the shipped one's settings, with Caddy's own CA for
# the certificates, because a drill box has no public name.
cat >"$T/Caddyfile" <<'CADDY'
{
	servers {
		max_header_size 64KB
	}
	local_certs
	skip_install_trust
}
CADDY

# The route bundle, rendered by Machine's own script from the snippets.
(cd "$T" && bash scaffold/docker/render-caddy-routes.sh >"$OUT/render.log" 2>&1) || { cat "$OUT/render.log" >&2; exit 1; }

COPYFILE_DISABLE=1 tar -C "$INTERLOCK_SRC" --exclude .git -czf "$OUT/interlock.tgz" .
(cd "$GAS_SRC" && git archive HEAD) | gzip >"$OUT/gas.tgz"
echo "theatre: $T"
