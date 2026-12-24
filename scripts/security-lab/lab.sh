#!/usr/bin/env bash
# lab.sh: the security lab, a disposable copy of Backbar's whole sign-in and
# access boundary on this computer, for an outside reviewer
# (docs/security-lab.md). It needs no cloud account and no real domain.
#
#   lab.sh up       build what it needs, start the lab, seed it, print status
#   lab.sh status   print the addresses, the seeded identities and how to
#                   read the captured mail
#   lab.sh smoke    sign a member in through a captured code and check the
#                   boundary from outside (labctl/smoke.go)
#   lab.sh differential [--mutant decode]
#                   send the shared request-interpretation corpus
#                   (corpus/request-interpretation.tsv) through the lab's
#                   real chain and check which handler, identity and roles
#                   each request reached (labctl/differential.go; the
#                   regression-mining register's CRM-001 and CRM-002). The
#                   outcomes are written to the lab's directory, and
#                   compared with SECLAB_BASELINE when it names an earlier
#                   run. --mutant decode restarts Drafts with a
#                   deliberately broken probe that decodes its path again;
#                   --mutant guard gives Drafts' admin routes the user
#                   role's guard in Caddy, so that only the app's router
#                   stands; each shows that the test catches it, then the
#                   lab is restored
#   lab.sh network-claim
#                   check that a client's forwarded-address headers never
#                   make the gateway admit it as a listed network
#                   (regression-mining register CRM-016): the network is set
#                   to a claimed address, which must not admit, then to the
#                   peer address Caddy really connects from, which must, so
#                   that the check is shown able to see an admission
#   lab.sh assertions [--expiry]
#                   handbook case HB-007 (register CRM-007): from a throwaway
#                   container on the gateway's and Drafts' networks, send
#                   Drafts the identity headers with a valid assertion and
#                   with each kind of wrong one, without Caddy; only the
#                   valid one may reach the handler. Then the negative
#                   control: Drafts in warn mode, where the same oracle must
#                   see wrong assertions admitted. --expiry also waits for
#                   an assertion to expire (about two minutes)
#   lab.sh handbook CASE
#                   a check from the owner's reviewer handbook, with its
#                   negative control: hb009 (each answer comes from the
#                   intended service for the intended person, under
#                   concurrent reused connections; control: Drafts' probes
#                   pointed at Noticeboard), hb011 (sign-out ends the session
#                   on the gateway; control: the sign-out skipped), hb012
#                   (identity-bearing answers forbid a shared cache;
#                   control: Drafts' answers marked public), hb026 (the
#                   static site's signed-in section leaks into nothing a
#                   network reader can fetch; control: the section's guard
#                   loosened), hb014 (after signing out, browser history and
#                   the static site's saved copies show nothing of the
#                   member's, in a throwaway headless Chrome profile
#                   (browser-history.py); control: the member never signs
#                   out). Each control must make the check fail. hb014 needs
#                   Chrome (CHROME names it) and a python3 with
#                   websocket-client (HB014_PYTHON names it)
#   lab.sh down     stop the lab and delete its containers, volumes, networks
#                   and server repo; the built images and caches stay, and
#                   SECLAB_PURGE=1 removes those too
#
#   lab.sh up|status|smoke|down --drillbox NAME
#                   the same, on a disposable Hetzner drill box instead of
#                   this computer's Docker (scripts/drillbox, docs/maintainers/drill-boxes.md): up
#                   makes the box, installs Docker, Go and git from Ubuntu's
#                   archive, copies this working tree and starts the lab
#                   there, and prints the SSH tunnel that reaches it; down
#                   deletes the box. The box lives for SECLAB_TTL (default
#                   6h, at most 12h), after which the reaper deletes it.
#
# Settings, from the environment:
#   SECLAB_PORT     the port Caddy listens on, on 127.0.0.1 (default 8443)
#   SECLAB_DIR      where the lab keeps its files (default .security-lab in
#                   this repository, which git ignores)
#   SECLAB_PROJECT  the Compose project name (default seclab), so that a
#                   second lab can run beside another
#   SECLAB_SITE_COMMIT
#                   the static site template's commit to build the lab's
#                   site from, to check a change to it before it is pinned
#   SECLAB_REBUILD  1 rebuilds the apps and the site even when they are current
#   SECLAB_AUTH_ENV extra settings for the gateway, one KEY=VALUE a line, such
#                   as raised per-address sign-in limits for a run that
#                   signs the same people in many times
#
# Needs Docker with Compose 5.0.0 or later, Go, git, curl and python3.
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
CONTAINMENT=$REPO/scripts/containment
LAB=${SECLAB_DIR:-$REPO/.security-lab}
export SECLAB_PORT=${SECLAB_PORT:-8443}
PORT=$SECLAB_PORT
DOMAIN=lab.example.invalid
PROJECT=${SECLAB_PROJECT:-seclab}
SRV=$LAB/server
STATE=$LAB/server/lab/state.json

# What the lab builds from, each pinned. The gateway's image and its guard
# catalogue are the containment suite's (scripts/containment/fixture and
# sources.tsv), so the two move together.
APP_TEMPLATE=https://github.com/backbar-dev/gas.git
APP_TEMPLATE_COMMIT=9b5ed7e86d2c96647beb0b81c25332aae17c00a2
KIT_VERSION=v0.31.3
SITE_TEMPLATE=https://github.com/backbar-dev/block.git
SITE_TEMPLATE_COMMIT=${SECLAB_SITE_COMMIT:-cf45a11747dc891fc9b3def5389dd0ac501e7272}
GO_IMAGE=golang:1.27.4-bookworm@sha256:ce59b41415e2524ae99926fe1f37ce48ba8c194dcbd2a56a65436cdcefa2bd34
HUGO_IMAGE=ghcr.io/gohugoio/hugo:v0.168.0@sha256:1fb8fe7f417abd5802d86747d297728aa48078d763159e7dff6559fe3f8bb8e7

log() { printf '%s security-lab: %s\n' "$(date +%H:%M:%S)" "$*" >&2; }
die() { log "$*"; exit 2; }

compose() {
  docker compose -p "$PROJECT" --project-directory "$SRV" \
    -f "$SRV/docker-compose.yml" -f "$SRV/docker-compose.lab.yml" "$@"
}
running() { [[ -n $(docker ps -q --filter "label=com.docker.compose.project=$PROJECT") ]]; }
labctl() { "$LAB/bin/labctl" "$@"; }
url() { printf 'https://%s.%s:%s%s' "$1" "$DOMAIN" "$PORT" "${2:-/}"; }
rand() { python3 -I -c 'import secrets;print(secrets.token_hex(32))'; }

need() {
  for c in docker git curl python3 go; do
    command -v "$c" >/dev/null || die "the lab needs $c"
  done
  [[ "$(docker compose version --short 2>/dev/null)" =~ ^v?([5-9]|[1-9][0-9]+)\. ]] || die "the lab needs Docker Compose 5.0.0 or later"
}

build_labctl() {
  mkdir -p "$LAB/bin"
  (cd "$HERE/labctl" && CGO_ENABLED=0 go build -trimpath -o "$LAB/bin/labctl" .) || die "labctl did not build"
}

# clone_at URL COMMIT DIR checks out COMMIT of URL into DIR, through a local
# cache of the repository.
clone_at() {
  local url=$1 commit=$2 dir=$3 cache
  cache=$LAB/cache/$(basename "$url" .git).git
  if [[ ! -d $cache ]]; then
    git clone -q --bare "$url" "$cache" || return 1
  fi
  git -C "$cache" cat-file -e "$commit^{commit}" 2>/dev/null || git -C "$cache" fetch -q origin "$commit" || return 1
  rm -rf "$dir"
  git clone -q "$cache" "$dir" && git -C "$dir" checkout -q "$commit" || return 1
  [[ $(git -C "$dir" rev-parse HEAD) == "$commit" ]]
}

# build_app NAME TITLE DATA_CLASS [PATCH...] makes an app from the app
# template as its author would: the template's own init.sh, the kit at
# KIT_VERSION, the lab's change (PATCH) for the app, the generated Caddy
# snippet, and the app's tests. Then it builds the image with the
# template's Dockerfile.
build_app() {
  local name=$1 title=$2 class=$3 dir stamp i=0 p
  shift 3
  dir=$LAB/build/$name
  stamp="$APP_TEMPLATE_COMMIT $KIT_VERSION $GO_IMAGE"
  for p in "$@"; do stamp+=" $(git hash-object "$p")"; done
  if [[ ${SECLAB_REBUILD:-0} != 1 && -f $dir/.lab-stamp && $(cat "$dir/.lab-stamp") == "$stamp" ]] \
    && docker image inspect "seclab-$name:local" >/dev/null 2>&1; then
    log "the $name image is current"
    return 0
  fi
  log "building $name from Gas at ${APP_TEMPLATE_COMMIT:0:7} on Circuit $KIT_VERSION"
  clone_at "$APP_TEMPLATE" "$APP_TEMPLATE_COMMIT" "$dir" || die "could not check out Gas"
  for p in "$@"; do i=$((i + 1)); cp "$p" "$dir/.lab.$i.patch"; done
  mkdir -p "$LAB/cache/gomod" "$LAB/cache/gobuild"
  docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp -e GOMODCACHE=/gomod -e GOCACHE=/gobuild \
    -e GOTOOLCHAIN=local -e GOFLAGS=-buildvcs=false \
    -v "$dir:/src" -v "$LAB/cache/gomod:/gomod" -v "$LAB/cache/gobuild:/gobuild" -w /src \
    "$GO_IMAGE" bash -euo pipefail -c '
      git config --global --add safe.directory /src
      scripts/init.sh --offline --yes --name "$0" --title "$1" --subdomain "$0" \
        --module "github.com/example-owner/$0" --owner example-owner --repo "$0" \
        --data-class "$2" --organisation "Security lab" --contact "The lab owner" \
        --contact-email owner@example.invalid >/tmp/init.log 2>&1 || { cat /tmp/init.log; exit 1; }
      go get "github.com/backbar-dev/circuit@$3" && go mod tidy
      for p in $(ls .lab.*.patch 2>/dev/null | sort -t. -k3 -n); do git apply "$p"; rm "$p"; done
      go run ./cmd/server -caddy > "deploy/apps/$0/$0.caddy"
      go vet -tags kittest ./... && go test -tags kittest ./... >/tmp/test.log 2>&1 || { cat /tmp/test.log; exit 1; }
    ' "$name" "$title" "$class" "$KIT_VERSION" || die "$name did not build; see the output above"
  docker build -q -t "seclab-$name:local" --build-arg "RELEASE_ID=lab-${APP_TEMPLATE_COMMIT:0:7}" "$dir" >/dev/null \
    || die "the $name image did not build"
  echo "$stamp" >"$dir/.lab-stamp"
}

# build_site builds the protected static site from the static site
# template, with the lab's site.yaml (site/handbook.patch), into www/.
build_site() {
  local dir=$LAB/build/handbook
  log "building the static site from Block at ${SITE_TEMPLATE_COMMIT:0:7}"
  clone_at "$SITE_TEMPLATE" "$SITE_TEMPLATE_COMMIT" "$dir" || die "could not check out Block"
  git -C "$dir" apply "$HERE/site/handbook.patch" || die "the site's patch does not apply"
  # The lab's site has no content editor (cms: false in site.yaml).
  rm -rf "$dir/static/admin"
  mkdir -p "$SRV/www"
  docker run --rm -u "$(id -u):$(id -g)" -e HUGO_CACHEDIR=/tmp/hugo -v "$dir:/src:ro" -v "$SRV/www:/out" -w /src \
    "$HUGO_IMAGE" build --quiet --environment production --destination /out/handbook --noBuildLock \
    || die "the static site did not build"
  chmod -R go+rX "$SRV/www"
}

# assemble writes the lab's server repo: this scaffold, the lab's fixture,
# the gateway from the containment suite's fixture, the two apps' deploy
# files, and throwaway secrets.
assemble() {
  # shellcheck source=scripts/containment/lib.sh
  source "$CONTAINMENT/lib.sh"
  rm -rf "$SRV"
  mkdir -p "$SRV/lab" "$SRV/apps"
  copy_scaffold "$REPO" "$SRV" || die "could not copy the scaffold"
  cp -R "$HERE/fixture/." "$SRV/"
  cp -R "$CONTAINMENT/fixture/apps/auth" "$SRV/apps/"
  fetch_pinned "$CONTAINMENT/sources.tsv" "$SRV" apps/auth/ || die "could not fetch the gateway's catalogue"
  mark_signin_public "$SRV/apps/auth/auth.caddy" || die "could not mark the sign-in site public"
  for name in drafts noticeboard; do
    mkdir -p "$SRV/apps/$name"
    cp "$LAB/build/$name/deploy/apps/$name/$name.caddy" "$SRV/apps/$name/"
    # The template's compose file, with the image the lab built.
    python3 -I - "$LAB/build/$name/deploy/apps/$name/docker-compose.yml" "$SRV/apps/$name/docker-compose.yml" "seclab-$name:local" <<'PY'
import re, sys
src, dst, image = sys.argv[1:]
s, n = re.subn(r"(?m)^(\s+)image: .*$", lambda m: f"{m[1]}image: {image}\n{m[1]}pull_policy: never", open(src).read(), count=1)
if n != 1:
    sys.exit(f"{src}: no image line")
open(dst, "w").write(s)
PY
  done

  local gateway_image keys
  gateway_image=$(sed -n 's/^ *image: *//p' "$SRV/apps/auth/docker-compose.yml" | head -1)
  keys=$(docker run --rm "$gateway_image" -gen-signing-key) || die "could not make the gateway's signing key"
  printf '# The security lab gateway'"'"'s signing key, made by lab.sh\n%s\n' "$(sed -n 2p <<<"$keys")" \
    >"$SRV/apps/auth/signing-keys.pub"
  labctl mail-certs "$SRV/lab" || die "could not make the lab's mail certificates"
  # The roles and the administrator's authenticator, which the gateway's own
  # -seed writes before the gateway first starts (see up). The secret is 160
  # bits, the shortest the seed takes, and is for this lab only.
  python3 -I -c 'import base64,secrets;print(base64.b32encode(secrets.token_bytes(20)).decode())' >"$SRV/lab/admin-totp"
  python3 -I - "$SRV/lab/seed.json" "$(cat "$SRV/lab/admin-totp")" <<'PY'
import json, sys
path, secret = sys.argv[1:]
person = lambda email, *roles: {"email": email, "roles": [{"app": a, "role": r} for a, r in roles]}
seed = {
    "people": [
        person("member@example.invalid", ("drafts", "user"), ("handbook", "user")),
        person("admin@example.invalid", ("drafts", "admin"), ("handbook", "user")),
    ],
    # The public app: every guest who signs in holds its User role.
    "grants": [{"app": "noticeboard", "role": "user", "kind": "guests"}],
    "admin_totp": [{"email": "admin@example.invalid", "secret": secret}],
}
with open(path, "w") as f:
    json.dump(seed, f, indent=2)
PY
  printf 'DOMAIN=%s\n' "$DOMAIN" >"$SRV/.env"
  cat >"$SRV/apps/auth/.env" <<EOF
AUTH_PUBLIC_URL=$(url auth "")
ADMIN_EMAILS=admin@example.invalid
DEFAULT_REDIRECT=$(url drafts)
SESSION_SECRET=$(rand)
DATA_ENCRYPTION_KEY=$(rand)
AUTH_SIGNING_KEY=$(sed -n 1p <<<"$keys")
COOKIE_DOMAIN=.$DOMAIN
BRAND_NAME=Security lab
EMAIL_BACKEND=smtp
EMAIL_FROM=Security lab sign-in <signin@example.invalid>
SMTP_HOST=mailpit
SMTP_PORT=1025
TOTP_ISSUER=Security lab
TOTP_ENABLED=true
PASSKEYS_ENABLED=true
LOG_DECISIONS=all
EOF
  # Extra gateway settings, one per line, for a run that signs in more often
  # than the default limits allow (CI raises the per-address limits).
  [[ -z ${SECLAB_AUTH_ENV:-} ]] || printf '%s\n' "$SECLAB_AUTH_ENV" >>"$SRV/apps/auth/.env"
  for name in drafts noticeboard; do
    cat >"$SRV/apps/$name/.env" <<EOF
PUBLIC_URL=$(url "$name" "")
AUTH_URL=$(url auth "")
GATEWAY_ASSERTION=enforce
GATEWAY_SIGNING_KEYS_FILE=/etc/vps-auth/signing-keys.pub
EMAIL_BACKEND=off
EOF
  done
  # Readable by the non-root containers, as the deploy wrapper leaves a
  # release, with the .env files, which only Compose reads, kept private.
  # The gateway's -seed reads seed.json as its own uid.
  chmod -R go+rX "$SRV/apps" "$SRV/scaffold" "$SRV/Caddyfile" "$SRV/lab/seed.json"
  chmod 0600 "$SRV/lab/admin-totp"
  find "$SRV" -name .env -exec chmod 0600 {} +
  (cd "$SRV" && bash scaffold/docker/render-caddy-routes.sh >/dev/null) || die "the route renderer refused the lab's apps"
}

up() {
  need
  if running; then
    log "the lab is already running; lab.sh down stops it"
    status
    return 0
  fi
  mkdir -p "$LAB"
  build_labctl
  # The probe routes answer the request-interpretation test (lab.sh
  # differential) with what reached the handler.
  build_app drafts "Drafts" personal "$HERE/apps/drafts.patch" "$HERE/apps/drafts-probe.patch"
  build_app noticeboard "Noticeboard" none
  assemble
  build_site
  log "seeding the gateway's roles and the administrator's authenticator with its own -seed"
  # Before the gateway first starts, so that the seed holds the database lock.
  compose run --rm --no-deps -e SEED_ALLOW=lab -v "$SRV/lab/seed.json:/seed.json:ro" auth -seed /seed.json \
    || die "the gateway's -seed refused the lab's seed file"
  log "starting Caddy, the gateway, Mailpit and the two apps"
  compose up -d --wait --wait-timeout 300 || { compose ps; compose logs --tail 40; die "the lab did not start"; }
  log "waiting for Caddy's local certificate authority and the sign-in page"
  local ok=""
  for _ in $(seq 1 90); do
    if compose cp caddy:/data/caddy/pki/authorities/local/root.crt "$SRV/lab/root.crt" >/dev/null 2>&1 \
      && curl -fsS -o /dev/null --cacert "$SRV/lab/root.crt" --resolve "auth.$DOMAIN:$PORT:127.0.0.1" "$(url auth /login)" 2>/dev/null; then
      ok=1
      break
    fi
    sleep 2
  done
  [[ -n $ok ]] || { compose logs --tail 40 caddy auth; die "the sign-in page did not answer over TLS"; }
  log "adding the synthetic records and the member's passkey"
  labctl seed -state "$STATE" -domain "$DOMAIN" -port "$PORT" -ca "$SRV/lab/root.crt" \
    -totp-secret "$(cat "$SRV/lab/admin-totp")" -passkey "$SRV/lab/member-passkey.json" \
    || { compose logs --tail 40 auth; die "seeding failed"; }
  status
}

status() {
  if ! running || [[ ! -f $STATE ]]; then
    echo "The security lab is not running. Start it with: make security-lab"
    return 0
  fi
  [[ -x $LAB/bin/labctl ]] || build_labctl
  local secret gateway_commit spki=""
  gateway_commit=$(python3 -IB "$REPO/scripts/coverage/check.py" --print-pin)
  secret=$(python3 -I -c 'import json,sys;print(json.load(open(sys.argv[1]))["totp_secret"])' "$STATE")
  if compose cp caddy:/data/caddy/pki/authorities/local/intermediate.crt "$SRV/lab/intermediate.crt" >/dev/null 2>&1; then
    spki=$(labctl spki "$SRV/lab/intermediate.crt")
  fi
  cat <<EOF

The security lab is running on 127.0.0.1:$PORT. Every name below resolves
only through the browser command or curl's --resolve, because
$DOMAIN exists nowhere else.

Addresses:
  Sign-in gateway        $(url auth /)          (administration: $(url auth /admin/))
  Drafts (owned records) $(url drafts /)        (members: /drafts; administrators: /admin)
  Noticeboard (public)   $(url noticeboard /)   (any guest who signs in: /notes)
  Lab handbook (static)  $(url handbook /)      (signed-in people only: /staff/)
  Captured mail          $(url mail /)

Seeded identities, all synthetic:
EOF
  python3 -I -c '
import json, sys
for i in json.load(open(sys.argv[1]))["identities"]:
    print("  %-26s %s" % (i["email"], i["holds"]))' "$STATE"
  cat <<EOF

To sign in, enter one of these addresses on the sign-in page, then open the
captured mail and copy the code from the newest message to that address.
The captured mail also answers over its API:
  curl -s --cacert $SRV/lab/root.crt --resolve mail.$DOMAIN:$PORT:127.0.0.1 \\
    '$(url mail '/api/v1/search?query=to:member@example.invalid')'

The administrator's authenticator key is $secret,
and its current code is $(labctl totp "$secret"). Print a fresh code with:
  $LAB/bin/labctl totp $secret

The member's passkey is held by a software authenticator, in
$SRV/lab/member-passkey.json, whose private key is in the clear and belongs
to this lab only. The gateway's own command signs in with it, once a hosts
file maps auth.$DOMAIN to 127.0.0.1:
  go run github.com/backbar-dev/interlock/cmd/softpasskey@$gateway_commit login \\
    -origin $(url auth "") -ca $SRV/lab/root.crt \\
    -credential $SRV/lab/member-passkey.json -rd $(url drafts /drafts)

Caddy's root certificate for this lab is $SRV/lab/root.crt.
A throwaway Chrome profile that resolves the lab's names and accepts its
certificates, so that passkeys can be tried with the WebAuthn panel's
virtual authenticator (DevTools, More tools, WebAuthn):
EOF
  local chrome='google-chrome'
  [[ $(uname -s) == Darwin ]] && chrome='open -na "Google Chrome" --args'
  printf '  %s --user-data-dir=%q \\\n    --host-resolver-rules="MAP *.%s 127.0.0.1"%s\n\n' \
    "$chrome" "$LAB/chrome-profile" "$DOMAIN" "${spki:+ --ignore-certificate-errors-spki-list=$spki}"
  echo "Stop the lab with: make security-lab-down"
}

smoke() {
  running && [[ -f $STATE ]] || die "the lab is not running; start it with make security-lab"
  [[ -x $LAB/bin/labctl ]] || build_labctl
  labctl smoke -state "$STATE" -domain "$DOMAIN" -port "$PORT" -ca "$SRV/lab/root.crt"
}

# with_snippet_change FILE SED runs the rest of the arguments' check with a
# scratch change to one of the lab's Caddy snippets, then restores it.
snippet_change() {
  local file=$1 expr=$2
  cp "$file" "$file.lab-orig"
  sed -i.bak "$expr" "$file" && rm -f "$file.bak"
  cmp -s "$file" "$file.lab-orig" && die "the negative control changed nothing in $file"
  (cd "$SRV" && bash scaffold/docker/render-caddy-routes.sh >/dev/null) || die "the route renderer refused the negative control"
  compose up -d --wait --force-recreate caddy >/dev/null || die "Caddy did not restart"
}
snippet_restore() {
  local file=$1
  mv "$file.lab-orig" "$file"
  (cd "$SRV" && bash scaffold/docker/render-caddy-routes.sh >/dev/null) || die "the route renderer refused the restored snippet"
  compose up -d --wait --force-recreate caddy >/dev/null || die "Caddy did not restart"
}

# network_grant APP sets the lab network to Caddy's peer address and gives
# it APP's user role, so that a request from this computer is a reader
# admitted by its network; network_ungrant points the network at a
# documentation address again.
network_grant() {
  local app=$1 env=$SRV/apps/auth/.env peer
  curl -s -o /dev/null --cacert "$SRV/lab/root.crt" --resolve "drafts.$DOMAIN:$PORT:127.0.0.1" "$(url drafts /probe/user/x)"
  peer=$(compose logs --no-log-prefix auth 2>/dev/null | grep '"msg":"decision"' | tail -1 | sed -n 's/.*"client":"\([^"]*\)".*/\1/p')
  [[ -n $peer ]] || die "could not read the peer address from the gateway's decision log"
  # Caddy reaches the gateway from whichever of its networks Docker routes the
  # published port through, which can change when Caddy is recreated (as a
  # negative control does), so the range is the private block the peer is in.
  [[ $peer == 172.* ]] || die "the peer address $peer is not in Docker's 172.16.0.0/12 pool"
  sed -i.bak '/^NETWORK_RANGES=/d' "$env" && rm -f "$env.bak"
  printf 'NETWORK_RANGES=lab=172.16.0.0/12\n' >>"$env"
  printf '{"grants":[{"app":"%s","role":"user","kind":"network","ref":"lab"}]}\n' "$app" >"$SRV/lab/network-seed.json"
  chmod go+r "$SRV/lab/network-seed.json"
  compose stop auth >/dev/null 2>&1
  compose run --rm --no-deps -e SEED_ALLOW=lab -v "$SRV/lab/network-seed.json:/seed.json:ro" auth -seed /seed.json >/dev/null 2>&1 \
    || die "the gateway's -seed refused the network grant"
  compose up -d --wait --force-recreate auth >/dev/null || die "the gateway did not restart"
}
network_ungrant() {
  local env=$SRV/apps/auth/.env
  sed -i.bak '/^NETWORK_RANGES=/d' "$env" && rm -f "$env.bak"
  printf 'NETWORK_RANGES=lab=192.0.2.1/32\n' >>"$env"
  compose up -d --wait --force-recreate auth >/dev/null || die "the gateway did not restart"
}

# handbook_check CASE runs a handbook check and its negative control.
handbook_check() {
  running && [[ -f $STATE ]] || die "the lab is not running; start it with make security-lab"
  [[ -x $LAB/bin/labctl ]] || build_labctl
  local c=${1:-} rc=0 ctl=0 drafts=$SRV/apps/drafts/drafts.caddy hb=$SRV/apps/handbook/handbook.caddy
  local args=(-state "$STATE" -domain "$DOMAIN" -port "$PORT" -ca "$SRV/lab/root.crt")
  case $c in
    hb009)
      echo "HB-009: proxy connection isolation"
      labctl isolation "${args[@]}" -n 2000 -workers 16 || rc=$?
      echo "HB-009 negative control: Drafts' probe routes sent to Noticeboard"
      snippet_change "$drafts" '/path \/probe\//,/}/ s/ drafts:8080$/ noticeboard:8080/'
      labctl isolation "${args[@]}" -n 300 -workers 8 | tail -1 || ctl=$?
      snippet_restore "$drafts" ;;
    hb011)
      echo "HB-011: sign-out and switching accounts (the server's part)"
      labctl sessions "${args[@]}" || rc=$?
      echo "HB-011 negative control: the sign-out skipped"
      labctl sessions "${args[@]}" -skip-sign-out >"$LAB/hb011-control.log" || ctl=$?
      grep FAIL "$LAB/hb011-control.log" || true ;;
    hb012)
      echo "HB-012: identity-bearing answers forbid a shared cache"
      labctl cache "${args[@]}" || rc=$?
      echo "HB-012 negative control: Drafts' answers marked public"
      # shellcheck disable=SC2016  # a sed expression for Caddy's literal $DOMAIN
      snippet_change "$drafts" 's/^drafts\.{\$DOMAIN} {$/&\
	header >Cache-Control "public, max-age=600"/'
      labctl cache "${args[@]}" >"$LAB/hb012-control.log" || ctl=$?
      grep -m3 FAIL "$LAB/hb012-control.log" || true
      snippet_restore "$drafts" ;;
    hb026)
      echo "HB-026: the static site's signed-in section, from a reader admitted by its network"
      network_grant handbook
      labctl artifacts "${args[@]}" || rc=$?
      echo "HB-026 negative control: the signed-in section's guard loosened to the site's"
      snippet_change "$hb" 's/import role_gate_person "handbook" "user"/import role_gate "handbook" "user"/'
      labctl artifacts "${args[@]}" >"$LAB/hb026-control.log" || ctl=$?
      grep -m4 FAIL "$LAB/hb026-control.log" || true
      snippet_restore "$hb"
      network_ungrant ;;
    hb014)
      echo "HB-014: browser history and saved copies after signing out"
      local py=${HB014_PYTHON:-python3} spki member admin caddy
      compose cp caddy:/data/caddy/pki/authorities/local/intermediate.crt "$SRV/lab/intermediate.crt" >/dev/null || die "could not read Caddy's intermediate certificate"
      spki=$(labctl spki "$SRV/lab/intermediate.crt")
      caddy=$(docker ps -q --filter "label=com.docker.compose.project=$PROJECT" --filter label=com.docker.compose.service=caddy)
      [[ -n $caddy ]] || die "the lab's Caddy is not running"
      # Offline for real: Caddy is stopped and started again around the
      # offline step, because the DevTools offline setting does not reach
      # a service worker's own requests.
      export HB014_OFFLINE="docker stop $caddy >/dev/null" HB014_ONLINE="docker start $caddy >/dev/null && sleep 2"
      # The sign-in host's session: Chrome is handed each app's own session
      # by the hand-off (guard contract 6), as a person's browser is.
      member=$(labctl session-cookie "${args[@]}" -host auth) || die "could not sign the member in"
      admin=$(labctl session-cookie "${args[@]}" -host auth -as admin) || die "could not sign the administrator in"
      "$py" -I "$HERE/browser-history.py" "$PORT" "$spki" "$member" "$admin" || rc=$?
      docker start "$caddy" >/dev/null
      echo "HB-014 negative control: the member never signs out"
      member=$(labctl session-cookie "${args[@]}" -host auth) || die "could not sign the member in"
      admin=$(labctl session-cookie "${args[@]}" -host auth -as admin) || die "could not sign the administrator in"
      "$py" -I "$HERE/browser-history.py" "$PORT" "$spki" "$member" "$admin" --no-sign-out >"$LAB/hb014-control.log" || ctl=$?
      docker start "$caddy" >/dev/null
      grep FAIL "$LAB/hb014-control.log" || true ;;
    *) die "the handbook checks are hb009, hb011, hb012, hb014 and hb026" ;;
  esac
  # labctl exits 1 when a check fails and 2 when the harness itself could
  # not run (an error), which is neither a pass nor a detection.
  if [[ $rc == 2 || $ctl == 2 ]]; then
    log "error: the check or its control could not run (exit $rc, control exit $ctl); this is neither a pass nor a detection"
    return 2
  fi
  if [[ $ctl != 1 ]]; then
    log "the negative control did NOT make the check fail; the check is not doing its job"
    return 1
  fi
  log "the negative control made the check fail, as it should"
  return "$rc"
}

# assertions runs HB-007 (see the usage above).
assertions_check() {
  running && [[ -f $STATE ]] || die "the lab is not running; start it with make security-lab"
  [[ -x $LAB/bin/labctl ]] || build_labctl
  local cookie other probe=${PROJECT}-hb007 linux=$LAB/bin/labctl-linux rc=0 wait=false
  [[ ${1:-} == --expiry ]] && wait=true
  (cd "$HERE/labctl" && CGO_ENABLED=0 GOOS=linux GOARCH=$(docker version -f '{{.Server.Arch}}') go build -trimpath -o "$linux" .) \
    || die "labctl did not build for Linux"
  cookie=$(labctl session-cookie -state "$STATE" -domain "$DOMAIN" -port "$PORT" -ca "$SRV/lab/root.crt") || die "could not sign the member in"
  # Each address holds its own session (guard contract 6).
  other=$(labctl session-cookie -state "$STATE" -domain "$DOMAIN" -port "$PORT" -ca "$SRV/lab/root.crt" -host noticeboard) || die "could not sign the member in"
  docker rm -f "$probe" >/dev/null 2>&1 || true
  # The Go image the lab builds with is already here; the container only
  # runs labctl, on the gateway's network and Drafts' network.
  docker run -d --name "$probe" --network "${PROJECT}_auth_proxy" --entrypoint sleep "$GO_IMAGE" 3600 >/dev/null || die "the probe container did not start"
  docker network connect "${PROJECT}_drafts_proxy" "$probe" || die "could not join Drafts' network"
  docker cp "$linux" "$probe:/labctl" >/dev/null
  echo "HB-007: Drafts in enforce mode (the lab's setting)"
  docker exec "$probe" /labctl assertions -cookie "$cookie" -other-cookie "$other" -wait-expiry="$wait" || rc=1
  echo "HB-007 negative control: Drafts in warn mode, where the oracle must see wrong assertions admitted"
  sed -i.bak 's/^GATEWAY_ASSERTION=.*/GATEWAY_ASSERTION=warn/' "$SRV/apps/drafts/.env" && rm -f "$SRV/apps/drafts/.env.bak"
  compose up -d --wait --force-recreate drafts >/dev/null || die "Drafts did not restart"
  docker network connect "${PROJECT}_drafts_proxy" "$probe" >/dev/null 2>&1 || true
  docker exec "$probe" /labctl assertions -cookie "$cookie" -other-cookie "$other" -expect-reject=false || rc=1
  sed -i.bak 's/^GATEWAY_ASSERTION=.*/GATEWAY_ASSERTION=enforce/' "$SRV/apps/drafts/.env" && rm -f "$SRV/apps/drafts/.env.bak"
  compose up -d --wait --force-recreate drafts >/dev/null || die "Drafts did not restart in enforce mode"
  docker rm -f "$probe" >/dev/null 2>&1 || true
  log "Drafts is back in enforce mode"
  return "$rc"
}

# network_claim runs the CRM-016 check (see the usage above).
network_claim() {
  running && [[ -f $STATE ]] || die "the lab is not running; start it with make security-lab"
  local claim=203.0.113.50 env=$SRV/apps/auth/.env peer verdict failed=0
  auth_ranges() {
    sed -i.bak '/^NETWORK_RANGES=/d' "$env" && rm -f "$env.bak"
    printf 'NETWORK_RANGES=lab=%s/32\n' "$1" >>"$env"
  }
  ask() { # ask: one anonymous request to Drafts' user probe with the claimed address in every forwarding header
    curl -s -o /dev/null --cacert "$SRV/lab/root.crt" --resolve "drafts.$DOMAIN:$PORT:127.0.0.1" \
      -H "X-Forwarded-For: $claim" -H "X-Real-IP: $claim" -H "Forwarded: for=$claim" \
      "$(url drafts /probe/user/x)"
  }
  last_decision() { compose logs --no-log-prefix auth 2>/dev/null | grep '"msg":"decision"' | tail -1; }
  ask
  peer=$(last_decision | sed -n 's/.*"client":"\([^"]*\)".*/\1/p')
  [[ -n $peer ]] || die "could not read the peer address from the gateway's decision log"
  log "the gateway sees Caddy's connections from $peer; the client claims $claim"
  printf '{"grants":[{"app":"drafts","role":"user","kind":"network","ref":"lab"}]}\n' >"$SRV/lab/network-seed.json"
  chmod go+r "$SRV/lab/network-seed.json"
  auth_ranges "$claim"
  compose stop auth >/dev/null 2>&1
  compose run --rm --no-deps -e SEED_ALLOW=lab -v "$SRV/lab/network-seed.json:/seed.json:ro" auth -seed /seed.json >/dev/null \
    || die "the gateway's -seed refused the network grant"
  for phase in claimed peer; do
    [[ $phase == peer ]] && auth_ranges "$peer"
    compose up -d --wait --force-recreate auth >/dev/null || die "the gateway did not restart"
    ask
    # The decision log names why the gateway decided: "network" is an
    # admission by a listed network.
    verdict=$(last_decision | sed -n 's/.*"reason":"\([^"]*\)".*/\1/p')
    if [[ $phase == claimed && $verdict != network ]]; then
      echo "  ok    the network is the claimed address $claim: the gateway did not admit the request as the network (reason $verdict)"
    elif [[ $phase == peer && $verdict == network ]]; then
      echo "  ok    the network is the peer address $peer: the gateway admitted the request as the network, so the check can see an admission"
    else
      echo "  FAIL  the network is the $phase address: reason $verdict"
      failed=1
    fi
  done
  # The range stays named, at a documentation address that matches no one,
  # so that the seeded grant still names a network the gateway knows.
  auth_ranges 192.0.2.1
  compose up -d --wait --force-recreate auth >/dev/null || die "the gateway did not restart"
  return "$failed"
}

# differential [--mutant decode] runs the request-interpretation corpus.
differential() {
  running && [[ -f $STATE ]] || die "the lab is not running; start it with make security-lab"
  [[ -x $LAB/bin/labctl ]] || build_labctl
  local mutant="" rc=0 out
  local snippet=$SRV/apps/drafts/drafts.caddy
  if [[ ${1:-} == --mutant ]]; then
    mutant=${2:-}
    case $mutant in
      decode)
        log "restarting Drafts with the deliberately broken probe ($mutant)"
        printf 'LAB_PROBE_MUTANT=%s\n' "$mutant" >>"$SRV/apps/drafts/.env"
        compose up -d --wait --force-recreate drafts >/dev/null || die "Drafts did not restart"
        ;;
      guard)
        log "giving Drafts' admin routes the user role's guard ($mutant)"
        cp "$snippet" "$snippet.lab-orig"
        sed -i.bak 's/import role "drafts" "admin" drafts:8080/import role "drafts" "user" drafts:8080/' "$snippet" && rm -f "$snippet.bak"
        cmp -s "$snippet" "$snippet.lab-orig" && die "the guard mutant changed nothing"
        (cd "$SRV" && bash scaffold/docker/render-caddy-routes.sh >/dev/null) || die "the route renderer refused the mutant"
        compose up -d --wait --force-recreate caddy >/dev/null || die "Caddy did not restart"
        ;;
      *) die "the mutants are decode and guard" ;;
    esac
  fi
  out=$LAB/differential${mutant:+-mutant-$mutant}.tsv
  labctl differential -state "$STATE" -domain "$DOMAIN" -port "$PORT" -ca "$SRV/lab/root.crt" \
    -corpus "$HERE/corpus/request-interpretation.tsv" -out "$out" ${SECLAB_BASELINE:+-baseline "$SECLAB_BASELINE"} || rc=$?
  if [[ $mutant == decode ]]; then
    sed -i.bak '/^LAB_PROBE_MUTANT=/d' "$SRV/apps/drafts/.env" && rm -f "$SRV/apps/drafts/.env.bak"
    compose up -d --wait --force-recreate drafts >/dev/null || die "Drafts did not restart without the mutant"
    log "Drafts restored"
  elif [[ $mutant == guard ]]; then
    mv "$snippet.lab-orig" "$snippet"
    (cd "$SRV" && bash scaffold/docker/render-caddy-routes.sh >/dev/null) || die "the route renderer refused the restored snippet"
    compose up -d --wait --force-recreate caddy >/dev/null || die "Caddy did not restart without the mutant"
    log "Drafts' guards restored"
  fi
  if [[ -n $mutant ]]; then
    if [[ $rc == 0 ]]; then
      log "the test did NOT catch the deliberately broken probe; the test is not doing its job"
      return 1
    fi
    log "the test caught the deliberately broken probe, as it should"
    return 0
  fi
  log "the outcomes are in $out"
  return "$rc"
}

down() {
  if [[ -f $SRV/docker-compose.yml ]]; then
    compose down -v --remove-orphans >/dev/null 2>&1 || true
  fi
  # Containers the lab left from a server repo that is gone.
  docker ps -aq --filter "label=com.docker.compose.project=$PROJECT" | xargs -r docker rm -f >/dev/null 2>&1 || true
  docker volume ls -q --filter "label=com.docker.compose.project=$PROJECT" | xargs -r docker volume rm >/dev/null 2>&1 || true
  docker network ls -q --filter "label=com.docker.compose.project=$PROJECT" | xargs -r docker network rm >/dev/null 2>&1 || true
  rm -rf "$SRV"
  if [[ ${SECLAB_PURGE:-0} == 1 ]]; then
    docker image rm -f seclab-drafts:local seclab-noticeboard:local >/dev/null 2>&1 || true
    # Go leaves its module cache read-only.
    [[ -d $LAB/cache ]] && chmod -R u+w "$LAB/cache"
    rm -rf "$LAB"
  fi
  log "the lab is down"
}

# --drillbox NAME: the lab on a drill box. The box is root's own and
# disposable, so the lab runs there as root, from a copy of this working
# tree, and Caddy listens on the box's 127.0.0.1 only; an SSH tunnel brings
# the port here.
DRILLBOX=$REPO/scripts/drillbox/drillbox
remote_lab() {
  local cmd=$1 name=$2 box=$LAB/drillbox-$2.json
  [[ $name =~ ^[a-z0-9][a-z0-9-]{0,29}$ ]] || die "--drillbox needs a run name (a-z, 0-9 and -)"
  if [[ $cmd == down ]]; then
    "$DRILLBOX" down --name "$name" >/dev/null || die "could not delete the drill box $name"
    rm -f "$box"
    log "deleted the drill box $name and the lab on it"
    return 0
  fi
  # shellcheck source=scripts/drillbox/lib.sh
  source "$REPO/scripts/drillbox/lib.sh"
  if [[ $cmd == up && ! -f $box ]]; then
    mkdir -p "$LAB"
    log "making the drill box $name"
    # A failed start deletes the box it made.
    trap '[[ $? == 0 ]] || { "$DRILLBOX" down --name "'"$name"'" >/dev/null 2>&1; rm -f "'"$box"'"; }' EXIT
    "$DRILLBOX" up --name "$name" --ttl "${SECLAB_TTL:-6h}" >"$box" || die "the drill box was not made"
    # shellcheck disable=SC2034  # read by lib.sh
    BOX_AS=root
    box_load "$box" || die "could not read $box"
    log "installing Docker, Go and git on the box"
    box_job lab-packages "$LAB/drillbox-$name.log" 'export DEBIAN_FRONTEND=noninteractive
      apt-get update -qq && apt-get install -y -qq docker.io docker-compose-v2 golang-go git curl python3 >/dev/null
      systemctl enable --now docker' || die "the packages did not install: see $LAB/drillbox-$name.log"
    log "copying this working tree to the box"
    git -C "$REPO" ls-files -z --cached --others --exclude-standard \
      | (cd "$REPO" && COPYFILE_DISABLE=1 tar --null -T - -czf -) \
      | box_root 'rm -rf /root/lab && install -d -m 0700 /root/lab && tar --warning=no-unknown-keyword --no-same-owner -xzf - -C /root/lab' \
      || die "could not copy the working tree to the box"
    log "starting the lab on the box; the first start takes about ten minutes"
    box_job lab-up "$LAB/drillbox-$name.log" "cd /root/lab && SECLAB_PORT=$PORT bash scripts/security-lab/lab.sh up" \
      || die "the lab did not start on the box: see $LAB/drillbox-$name.log"
    trap - EXIT
  else
    [[ -f $box ]] || die "no drill box $name for the lab; start it with: lab.sh up --drillbox $name"
    # shellcheck disable=SC2034  # read by lib.sh
    BOX_AS=root
    box_load "$box" || die "could not read $box"
  fi
  case $cmd in
    up|status) box_root "cd /root/lab && SECLAB_PORT=$PORT bash scripts/security-lab/lab.sh status" ;;
    smoke) box_root "cd /root/lab && SECLAB_PORT=$PORT bash scripts/security-lab/lab.sh smoke" ;;
  esac
  cat <<EOF

The lab above runs on the drill box $name, so its paths are the box's.
Bring its port to this computer with this tunnel, and leave it open:
  ssh -F $BOX_SSH_CONFIG -N -L $PORT:127.0.0.1:$PORT $BOX_SSH_HOST
Copy the lab's root certificate here with:
  ssh -F $BOX_SSH_CONFIG $BOX_SSH_HOST cat /root/lab/.security-lab/server/lab/root.crt > lab-root.crt
The box is deleted at $BOX_EXPIRES_AT, or sooner with: lab.sh down --drillbox $name
EOF
}

if [[ ${2:-} == --drillbox ]]; then
  case ${1:-} in
    up|status|smoke|down) remote_lab "$1" "${3:-}"; exit 0 ;;
  esac
fi

case ${1:-} in
  up) up ;;
  status) status ;;
  smoke) smoke ;;
  differential) shift; differential "$@" ;;
  network-claim) network_claim ;;
  assertions) shift; assertions_check "$@" ;;
  handbook) shift; handbook_check "$@" ;;
  down) down ;;
  *) sed -n '2,77p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
