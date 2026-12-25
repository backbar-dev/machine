#!/usr/bin/env bash
# test-gateway-answers.sh -- the checks that judge the sign-in gateway's
# answers agree with the gateway that Machine pins.
#
#   bash docker/tests/test-gateway-answers.sh
#
# vps-deploy-smoke, vps-deploy-probes and check-routes.sh each state what a
# signed-out visitor or a smoke session must be answered. Their own tests use
# a stub curl, so they cannot see that the gateway answers otherwise. This
# test assembles a server repository with the gateway of pins/interlock.json,
# its Caddy snippets at the same commit, the real Caddy service and rendered
# routes, and runs the three against it. The sites are one that every signed-in
# user of the app may open, one with an administrators' section, and one that
# is public. It then opens a gate and stops the gateway, which must fail.
#
# The stack runs in a Docker daemon of its own, inside a privileged container,
# and the three scripts run beside it in the servers' Ubuntu, on that daemon's
# network. Both containers are removed at the end. Needs Docker, python3 and
# the network.
# CHECKS_REPO names another checkout whose three scripts are tested instead.
# shellcheck disable=SC2016,SC2329  # {$DOMAIN} is Caddy's, and expect calls the checks
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

DIND=docker:29.8.2-dind@sha256:1e08cdb63405ca788aea94ef35b792d1e299607c667d33d7bcbcae1fd2611ced
checks="${CHECKS_REPO:-$REPO}"
work="$(mktemp -d)"
UBUNTU=ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09
box="gateway-answers-$$"
trap 'docker rm -fv "$box-host" "$box" >/dev/null 2>&1 || true; rm -rf "$work"' EXIT
# shellcheck source=scripts/containment/lib.sh
. "$REPO/scripts/containment/lib.sh"
pin() { python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$REPO/pins/interlock.json" "$1"; }
commit="$(pin commit)"; digest="$(pin image_digest)"
srv="$work/srv"
mkdir -p "$srv/apps/auth"
copy_scaffold "$REPO" "$srv"
# Without the second option, certmagic issue 426: the storage cleaning at the start can delete a new
# certificate's folder, and Caddy tries again only after 60 seconds.
printf '{\n\tlocal_certs\n\tstorage_clean_interval off\n}\n' >"$srv/Caddyfile"
curl -fsSL --proto '=https' --retry 3 -o "$srv/apps/auth/auth.caddy" \
  "https://raw.githubusercontent.com/backbar-dev/interlock/$commit/deploy/auth.caddy"
mark_signin_public "$srv/apps/auth/auth.caddy"
# The gateway as the containment suite deploys it, with the pinned image.
sed -E "s#^( *image: ).*#\\1ghcr.io/backbar-dev/interlock@$digest#" \
  "$REPO/scripts/containment/fixture/apps/auth/docker-compose.yml" >"$srv/apps/auth/docker-compose.yml"
rand() { python3 -I -c 'import secrets; print(secrets.token_hex(32))'; }
cat >"$srv/apps/auth/.env" <<EOF
AUTH_PUBLIC_URL=https://auth.answers.test
ADMIN_EMAILS=admin@example.invalid
DEFAULT_REDIRECT=https://notes.answers.test
SESSION_SECRET=$(rand)
DATA_ENCRYPTION_KEY=$(rand)
COOKIE_DOMAIN=.answers.test
EMAIL_BACKEND=smtp
EMAIL_FROM=Sign-in <signin@example.invalid>
SMTP_HOST=mail.example.invalid
TOTP_ENABLED=true
EOF
echo DOMAIN=answers.test >"$srv/.env"
caddy="$(sed -nE 's/^ *image: (caddy:[^ ]+)$/\1/p' "$REPO/docker/caddy.base.yml" | head -n1)"
{ echo 'include:'; echo '  - scaffold/docker/caddy.base.yml'; echo '  - .generated/caddy/networks.yml'
  echo '  - apps/auth/docker-compose.yml'; } >"$srv/docker-compose.yml"
for app in notes tools public; do
  mkdir -p "$srv/apps/$app"
  echo "  - apps/$app/docker-compose.yml" >>"$srv/docker-compose.yml"
  cat >"$srv/apps/$app/docker-compose.yml" <<EOF
services:
  $app:
    image: $caddy
    user: "65532:65532"
    command: [caddy, respond, --listen, ":8080", "$app"]
    cap_drop: [ALL]
    cap_add: [NET_BIND_SERVICE]
    read_only: true
    tmpfs: ["/config:uid=65532", "/data:uid=65532"]
    mem_limit: 64m
    pids_limit: 64
EOF
done
cat >"$srv/apps/notes/notes.caddy" <<'EOF'
notes.{$DOMAIN} {
	import role "notes" "user" notes:8080
}
EOF
cat >"$srv/apps/tools/tools.caddy" <<'EOF'
# scaffold-roles: admin "Administrator"
tools.{$DOMAIN} {
	handle /admin/* {
		import role "tools" "admin" tools:8080
	}
	handle {
		import role "tools" "user" tools:8080
	}
}
EOF
cat >"$srv/apps/public/public.caddy" <<'EOF'
# scaffold-lint: public -- a public site
public.{$DOMAIN} {
	reverse_proxy public:8080 {
		import strip_public
	}
}
EOF
(cd "$srv" && bash scaffold/docker/render-caddy-routes.sh >/dev/null)
# The containers read these files as users of their own.
chmod -R go+rX "$srv"
docker run -d --name "$box" --privileged --cpus 2 -e DOCKER_TLS_CERTDIR= -v "$srv":/srv/stack "$DIND" \
  ${DOCKER_HUB_MIRROR:+--registry-mirror="$DOCKER_HUB_MIRROR"} >/dev/null
for _ in $(seq 90); do docker exec "$box" docker info >/dev/null 2>&1 && break; sleep 1; done
docker cp -q "$box":/usr/local/bin/docker "$work/docker"
docker run -d --name "$box-host" --network "container:$box" -e DOCKER_HOST=tcp://127.0.0.1:2375 \
  -e VPS_DEPLOY_PROBES_NOTIFY= -e VPS_DEPLOY_PROBES_RETRY_WAIT=2 -e VPS_DEPLOY_SMOKE_RETRY_WAIT=2 \
  -v "$work/docker":/usr/local/bin/docker:ro -v "$srv":/srv/stack:ro -v "$checks":/checks:ro -w /srv/stack \
  "$UBUNTU" sleep infinity >/dev/null
docker exec "$box-host" sh -c 'apt-get -qq update && DEBIAN_FRONTEND=noninteractive apt-get -qq install -y curl python3 >/dev/null 2>&1' \
  || { echo "FAIL: curl and python3 could not be installed"; exit 1; }
compose() { docker exec -w /srv/stack "$box" docker compose -p deploy "$@"; }

files=/checks/ansible/roles/deploy-user/files
smoke() { docker exec "$box-host" bash "$files/vps-deploy-smoke" /srv/stack; }
probes() { docker exec "$box-host" bash "$files/vps-deploy-probes" /srv/stack; }
routes() { docker exec "$box-host" bash /checks/docker/check-routes.sh --connect 127.0.0.1 --insecure answers.test .generated/caddy/app-roles.tsv; }
failed=0
# expect pass|fail LINE CHECK NAME: CHECK passes or fails, and prints LINE.
expect() {
  local rc=0 got=pass
  "$3" >"$work/out.log" 2>&1 || rc=$?
  [[ $rc -eq 0 ]] || got=fail
  if [[ "$got" == "$1" ]] && grep -qF -- "$2" "$work/out.log"; then echo "ok: $4"; return; fi
  echo "FAIL: $4 (exit $rc; expected to $1 and to say: $2)"; sed 's/^/    /' "$work/out.log"; failed=1
}

compose pull -q >"$work/up.log" 2>&1 || { sleep 10; compose pull -q; }
compose up -d --wait --wait-timeout 180 >"$work/up.log" 2>&1 \
  || { cat "$work/up.log"; compose logs --tail 30; echo "FAIL: the stack did not start"; exit 1; }

expect pass 'ok   B: notes.answers.test refuses the smoke session' smoke "the smoke test passes, with a session the gateway issued"
expect pass '4 site(s) answered as their access rules declare' probes "the deploy probes pass on every site"
expect pass 'answered as the manifest declares' routes "the route check passes on every path"

# A site that has lost its gate: the app answers whoever asks.
routes_file="$srv/.generated/caddy/apps.caddy"
cp "$routes_file" "$work/apps.caddy"
sed 's/^\(.*\)import role "notes" "user" notes:8080$/\1reverse_proxy notes:8080/' "$work/apps.caddy" >"$routes_file"
cmp -s "$work/apps.caddy" "$routes_file" && { echo "FAIL: the gate was not removed"; exit 1; }
compose up -d --wait --force-recreate --no-deps caddy >/dev/null 2>&1
expect fail 'FAIL B: notes.answers.test' smoke "the smoke test fails on a site without its gate"
expect fail 'FAIL notes.answers.test with a forged identity header: answered 200' probes "the deploy probes fail on a site without its gate"
expect fail 'FAIL notes.answers.test/' routes "the route check fails on a site without its gate"
cat "$work/apps.caddy" >"$routes_file"
compose up -d --wait --force-recreate --no-deps caddy >/dev/null 2>&1

compose stop auth >/dev/null 2>&1
expect fail 'the auth service, but it is not running' smoke "the smoke test fails while the gateway is stopped"
expect fail 'FAIL auth.answers.test: answered 502' probes "the deploy probes fail while the gateway is stopped"
exit "$failed"
