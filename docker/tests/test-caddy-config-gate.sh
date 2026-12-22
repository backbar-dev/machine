#!/usr/bin/env bash
# test-caddy-config-gate.sh -- a server refuses a release whose Caddy
# configuration Caddy would refuse, before anything changes.
#
#   bash docker/tests/test-caddy-config-gate.sh
#
# This runs the real vps-deploy, the real vps-deployd, the real stack gate and
# the real pinned Caddy against a Docker daemon of their own, inside one
# privileged container that is removed at the end. Only vps-release, the
# probes and the notifier are stand-ins. The server is made up. Its bundle
# holds the sign-in gateway's catalogue at Interlock 7e29c60 and a site that
# an older renderer wrote (fixtures/caddy-config-gate, from Machine 4f03162,
# which defines a matcher that the catalogue also defines), which together stopped
# Caddy on 2026-12-22.
#
# Needs Docker and the network, or INTERLOCK_DIR naming a clone that holds the
# commit. GATE_REPO names another checkout to test, for a mutated check.
# shellcheck disable=SC2015,SC2016  # fail exits, and {$DOMAIN} is Caddy's
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

if [[ "${1:-}" != inside ]]; then
  DIND=docker:29.8.2-dind@sha256:1e08cdb63405ca788aea94ef35b792d1e299607c667d33d7bcbcae1fd2611ced
  GO=golang:1.27.4-alpine@sha256:70bd7ddea8b6cbe5d6943cde279d6b67feb10cc924fb9100d1d8757c1575b280
  CATALOGUE=7e29c60a2a153c7a41e7835df44c6f4ad8434dd8
  tree="${GATE_REPO:-$REPO}"
  work="$(mktemp -d)"
  box="caddy-config-gate-$$"
  trap 'docker rm -fv "$box" >/dev/null 2>&1 || true; rm -rf "$work"' EXIT
  il="${INTERLOCK_DIR:-}"
  if [[ -z "$il" ]]; then
    il="$work/interlock"
    git init -q "$il"
    git -C "$il" fetch -q --depth 1 https://github.com/backbar-dev/interlock.git "$CATALOGUE"
  fi
  mkdir "$work/in"
  git -C "$il" show "$CATALOGUE:deploy/auth.caddy" > "$work/in/auth.caddy"
  docker run --rm --cpus 2 -v "$tree/deployd":/src:ro -v "$work/in":/out -w /src \
    -e CGO_ENABLED=0 -e GOTOOLCHAIN=local -e GOFLAGS="-mod=readonly -buildvcs=false" \
    "$GO" go build -o /out/vps-deployd ./cmd/vps-deployd
  docker run -d --name "$box" --privileged --cpus 2 -e DOCKER_TLS_CERTDIR= \
    -v "$tree":/r:ro -v "$REPO/docker/tests":/tests:ro -v "$work/in":/in:ro "$DIND" >/dev/null
  for _ in $(seq 60); do docker exec "$box" docker info >/dev/null 2>&1 && break; sleep 1; done
  docker exec "$box" apk add -q --no-progress bash coreutils curl findutils git grep procps python3 py3-jinja2 py3-yaml sed util-linux
  docker exec -e CADDY_CHECK_MEASURE="${CADDY_CHECK_MEASURE:-}" "$box" bash /tests/test-caddy-config-gate.sh inside
  exit
fi

fail() { echo "FAIL: $*"; echo "--- output"; tail -40 /tmp/out.log; echo "--- alerts"; cat /tmp/notify.log; exit 1; }
ok() { echo "ok: $*"; }
cd /
: >/tmp/notify.log; : >/tmp/out.log

# --- The host layer, as the deploy-user role installs it ----------------------
files=/r/ansible/roles/deploy-user/files
lib=/usr/local/lib/vps-scaffold
mkdir -p /usr/local/sbin $lib/bin /etc/vps-scaffold /var/lib/vps-deploy /opt/deploy-releases
ln -sf /usr/local/bin/docker /usr/bin/docker
install -m 0750 $files/vps-deploy-stack-gate /in/vps-deployd /usr/local/sbin/
install -m 0755 $files/vps-compose-project $lib/
install -m 0755 $files/python3-nobytecode $lib/bin/python3
install -m 0644 /r/docker/caddy.host.yml /r/ansible/files/compose-audit/check-compose-hardening.py \
  /r/scripts/server/backbarlib.py /r/scripts/server/check-caddy-adapt.sh $lib/
for stub in vps-git-heal vps-secrets-render vps-deploy-probes; do
  printf '#!/bin/sh\nexit 0\n' >/usr/local/sbin/$stub; chmod 0755 /usr/local/sbin/$stub
done
printf '#!/bin/sh\necho inactive\n' >/usr/local/bin/systemctl
printf '#!/bin/sh\nprintf "ALERT %%s\\n%%s\\n" "$1" "$2" >>/tmp/notify.log\n' >/usr/local/bin/vps-notify
chmod 0755 /usr/local/bin/systemctl /usr/local/bin/vps-notify
printf 'REPO_URL=https://github.com/example/server\nBRANCH=main\nKEEP=3\nVERIFY_SIGNATURE=0\nPROBE_ROLLBACK=1\nDEPLOY_VERIFY_EXTERNAL=0\nDEPLOY_MIN_FREE_MB=1\nDEPLOY_MIN_FREE_INODES=1\nDEPLOY_MEMORY_RESERVE_MB=0\n' \
  >/etc/vps-scaffold/release.env
export VPS_DEPLOY_COMPOSE_RETRY_WAIT=0
wrapper() {  # wrapper ENGINE: the entry point as a server with that engine has it
  python3 - "$1" <<'PY'
import jinja2, sys
env = jinja2.Environment()
env.filters["bool"] = lambda v: v if isinstance(v, bool) else str(v).lower() in ("true", "1", "yes")
src = open("/r/ansible/roles/deploy-user/templates/vps-deploy.j2").read()
open("/usr/local/sbin/vps-deploy", "w").write(env.from_string(src).render(
    deploy_release_tree=True, deploy_engine=sys.argv[1], deploy_verify_signature=False,
    deploy_user="deploy", deploy_branch="main", deploy_heavy_lock_wait_sec=2))
PY
  chmod 0750 /usr/local/sbin/vps-deploy
}
# vps-release, without the fetch, the signatures and the secrets.
cat >/usr/local/sbin/vps-release <<'SH'
#!/bin/bash
set -euo pipefail
S=/var/lib/vps-deploy R=/opt/deploy-releases
case "$1" in
  current) if [[ -L /opt/deploy ]]; then sed -n 's/^commit=//p' /opt/deploy/.release; else echo none; fi ;;
  prepare)
    c="$(git -C /srv/work rev-parse HEAD)"; d="$R/$c"
    if [[ ! -f "$d/.release" ]]; then
      mkdir -p "$d"; git -C /srv/work archive "$c" | tar -x -C "$d"
      printf 'DOMAIN=clinic-fictional.example\nACME_EMAIL=ops@clinic-fictional.example\n' >"$d/.env"; chmod 600 "$d/.env"
      printf 'commit=%s\nscaffold=none\nexported=now\n' "$c" >"$d/.release"
    fi
    echo "$d" ;;
  switch) ln -sfn "$2" /opt/.link && mv -T /opt/.link /opt/deploy; echo "$2" >>$S/history ;;
  previous) grep -vxF "$(readlink -f /opt/deploy)" $S/history | tail -1 ;;
  hold) echo "$2" >$S/hold ;;
  held) cat $S/hold 2>/dev/null || true ;;
  unhold) rm -f $S/hold ;;
  *) ;;
esac
SH
chmod 0750 /usr/local/sbin/vps-release

# --- The made-up server repository --------------------------------------------
git config --global user.email t@example.org; git config --global user.name t
git config --global --add safe.directory '*'
image="$(sed -n 's/^ *image: \(caddy:[^ ]*\)$/\1/p' /r/docker/caddy.base.yml | sort -u)"
mkdir -p /srv/work/scaffold/scripts /srv/work/apps/{auth,notes}
cp -R /r/docker /srv/work/scaffold/; cp -R /r/scripts/server /srv/work/scaffold/scripts/; cp -R /r/spec /srv/work/scaffold/
cd /srv/work; git init -q; ln -s /srv/work/.git /var/lib/vps-deploy/repo.git
for app in auth notes; do
  cat >apps/$app/docker-compose.yml <<YML
services:
  $app:
    image: $image
    command: ["caddy", "respond", "--listen", ":8080", "$app"]
    user: "10001:10001"
    cap_drop: [ALL]
    cap_add: [NET_BIND_SERVICE]
    security_opt: [no-new-privileges:true]
    read_only: true
    tmpfs: [/tmp, /data, /config]
    mem_limit: 128m
    pids_limit: 128
YML
done
cp /in/auth.caddy apps/auth/auth.caddy
printf 'include:\n  - scaffold/docker/caddy.base.yml\n  - .generated/caddy/networks.yml\n  - apps/auth/docker-compose.yml\n  - apps/notes/docker-compose.yml\n' >docker-compose.yml
printf '{\n\tlocal_certs\n}\n' >Caddyfile
# site BODY: the notes site, rendered into the bundle and committed.
site() {
  printf '%s\n' "$1" >apps/notes/notes.caddy
  bash scaffold/docker/render-caddy-routes.sh >/tmp/render.log 2>&1 || { cat /tmp/render.log; exit 1; }
  git add -A -f; git commit -q --allow-empty -m "$RANDOM"; tip="$(git rev-parse HEAD)"
}
good='# scaffold-lint: public -- the test
notes.{$DOMAIN} {
	import strip_client_identity
	respond "release '
bad_import='# scaffold-lint: public -- the test
notes.{$DOMAIN} {
	import no_such_snippet
	respond ok
}'
bad_syntax='# scaffold-lint: public -- the test
notes.{$DOMAIN} {
	reverse_prxy notes:8080
}'
copy=/tests/fixtures/caddy-config-gate
duplicate="$(cat $copy/notes.caddy)"

live() { sed -n 's/^commit=//p' /opt/deploy/.release; }
# state: everything a refused deploy must leave as it was.
state() {
  readlink /opt/deploy || echo "no release"
  cat /var/lib/vps-deploy/last-deployed 2>/dev/null || true
  docker ps -a --no-trunc --format '{{.ID}} {{.Names}}' | sort
  docker ps -aq | sort | xargs -r docker inspect -f '{{.Name}} {{.State.StartedAt}} {{.RestartCount}}'
}
served() { curl -fsSk -m 5 --resolve notes.clinic-fictional.example:443:127.0.0.1 https://notes.clinic-fictional.example/; }
deploy() { : >/tmp/notify.log; rc=0; /usr/local/sbin/vps-deploy "$@" >/tmp/out.log 2>&1 || rc=$?; }
# refused NAME WORDS: the deploy of the current tip is refused in WORDS.
refused() {
  local before; before="$(state)"
  deploy --auto
  [[ $rc -eq 1 ]] || fail "$engine: $1 exited $rc, not 1"
  [[ "$(state)" == "$before" ]] || fail "$engine: $1 changed the server: $(diff <(echo "$before") <(state))"
  [[ "$(grep -c '^ALERT Deploy' /tmp/notify.log)" == 1 ]] && grep -qx 'ALERT Deploy refused: Caddy configuration' /tmp/notify.log \
    || fail "$engine: $1 did not send the one alert"
  grep -qF "$2" /tmp/notify.log || fail "$engine: the alert for $1 does not say: $2"
  if grep -qi 'clinic-fictional' /tmp/notify.log /tmp/out.log; then fail "$engine: $1 printed a setting's value"; fi
  ok "$engine: $1 is refused, and the server is as it was"
}

for engine in shell deployd; do
  wrapper $engine
  if [[ $engine == deployd ]]; then grep -q '^ *exec /usr/local/sbin/vps-deployd' /usr/local/sbin/vps-deploy || fail "the wrapper does not run vps-deployd"; fi
  site "$bad_syntax"
  refused "a first deploy that Caddy refuses" "unrecognized directive: reverse_prxy"
  [[ ! -e /opt/deploy && -z "$(docker ps -aq)" ]] || fail "$engine: the refused first deploy left something behind"

  site "$good$engine one\"
}"
  deploy
  [[ $rc -eq 0 && "$(live)" == "$tip" ]] || fail "$engine: a valid first deploy did not go live (exit $rc)"
  [[ ! -s /tmp/notify.log ]] || fail "$engine: a valid deploy sent an alert"
  [[ "$(served)" == "release $engine one" ]] || fail "$engine: the site does not answer"
  first="$tip"
  ok "$engine: a valid bundle deploys, with no Caddy running before it"

  # The renderer takes this site only from an app declared in backbar.yaml.
  cp $copy/backbar.yaml $copy/backbar-decisions.yaml apps/notes/
  site "$duplicate"
  refused "the site an older renderer wrote" "the matcher '@backbar_no_upgrade' is defined more than once"
  [[ "$(served)" == "release $engine one" ]] || fail "$engine: the site stopped answering after a refusal"
  rm apps/notes/backbar*.yaml
  site "$bad_syntax"
  refused "an unknown directive" "unrecognized directive: reverse_prxy"
  site "$bad_import"
  refused "a missing import" "a route imports the snippet 'no_such_snippet', which no file on this server defines"

  site "$good$engine two\"
}"
  deploy
  [[ $rc -eq 0 && "$(live)" == "$tip" ]] || fail "$engine: the fix after a refusal did not deploy (exit $rc)"
  deploy --rollback
  [[ $rc -eq 0 && "$(live)" == "$first" && "$(served)" == "release $engine one" ]] || fail "$engine: the rollback did not return to the first release (exit $rc)"
  ok "$engine: the fix deploys, and a rollback returns to the older release"
  [[ -z "$(docker ps -aq --filter name=caddy-check)" ]] || fail "$engine: a check left its container"

  if [[ $engine == shell ]]; then
    (cd /opt/deploy && docker compose -p deploy down -v >/dev/null 2>&1)
    rm -rf /opt/deploy /var/lib/vps-deploy/{history,last-deployed,hold,ran}
  fi
done

# --- When the check cannot be made ----------------------------------------------
rel="$(readlink -f /opt/deploy)"
gate() {  # gate [NAME=VALUE]: the gate as a caller runs it
  : >/tmp/notify.log; rc=0
  (cd "$rel" && env COMPOSE_PROJECT_NAME=deploy "$@" $lib/vps-compose-project "$rel" /usr/local/sbin/vps-deploy-stack-gate "$rel") >/tmp/out.log 2>&1 || rc=$?
}
goes_on() {  # goes_on NAME WORDS
  [[ $rc -eq 0 ]] || fail "$1 refused the deploy (exit $rc)"
  grep -qx 'ALERT Stack gate: the Caddy configuration was not checked' /tmp/notify.log && grep -q "$2" /tmp/notify.log \
    || fail "$1 did not send its alert"
  [[ -z "$(docker ps -aq --filter name=caddy-check)" ]] || fail "$1 left a container"
  ok "$1: the deploy goes on, with an alert"
}
gate X=1
[[ $rc -eq 0 && ! -s /tmp/notify.log ]] || fail "a valid release did not pass the gate"
gate CADDY_CHECK_TIMEOUT=0.01
goes_on "a check that runs out of time" "ran out of time or memory"
mv $lib/check-caddy-adapt.sh /tmp/held
gate X=1; goes_on "a missing check" "No such file"
echo 'echo half-way; exit 1' >$lib/check-caddy-adapt.sh
gate X=1; goes_on "a check that stops half-way" "half-way"
mv /tmp/held $lib/check-caddy-adapt.sh

# The docker the gate finds, changed for one kind of failure. It also records
# how the check starts its container.
real="$(readlink -f /usr/local/bin/docker)"
shim() { printf '#!/bin/bash\n%s\nexec %s "$@"\n' "$1" "$real.real" >"$real"; chmod 0755 "$real"; }
mv "$real" "$real.real"
shim '[[ "$1 $2" == "image inspect" && $# -eq 3 ]] && exit 1'
gate X=1; goes_on "an image that is not on the server" "is not on this server"
shim '[[ $1 == run ]] && exit 125'
gate X=1; goes_on "a Docker that cannot start the check" "exit 125"
shim 'if [[ $1 == run ]]; then a=("$@"); for i in "${!a[@]}"; do [[ ${a[i]} == --memory* ]] && a[i+1]=6m; done; set -- "${a[@]}"; fi'
gate X=1; goes_on "a check that runs out of memory" "could not\|ended before"
shim '[[ $1 == run ]] && printf "%s\n" "$@" >/tmp/run-args'
gate X=1
mv "$real.real" "$real"
for want in --read-only --pids-limit --memory --memory-swap no-new-privileges:true; do
  grep -qxF -- "$want" /tmp/run-args || fail "the check's container has no $want"
done
[[ "$(grep -xA1 -- --network /tmp/run-args | tail -1)" == none ]] || fail "the check's container has a network"
[[ "$(grep -xA1 -- --cap-drop /tmp/run-args | tail -1)" == ALL ]] || fail "the check's container keeps capabilities"
[[ "$(grep -xA1 -- -v /tmp/run-args | grep -v '^-' | sort)" == "$rel/.generated/caddy/apps.caddy:/etc/caddy/apps.caddy:ro
$rel/Caddyfile:/etc/caddy/Caddyfile:ro" ]] || fail "the check's container mounts something else: $(grep -A1 -- -v /tmp/run-args)"
if grep -q 'docker.sock\|clinic-fictional' /tmp/run-args; then fail "the check passes a setting or the Docker socket on its command line"; fi
ok "the check's container has no network, two read-only files and its limits"

# --- The checker alone ------------------------------------------------------------
(cd "$rel" && docker compose -p deploy config --format json) >/tmp/cfg.json
check() { rc=0; SERVER_ROOT="$1" bash $lib/check-caddy-adapt.sh --compose-config "$2" >/tmp/out.log 2>&1 || rc=$?; }
copy() { rm -rf /tmp/rel; cp -a "$rel" /tmp/rel; }
python3 - <<'PY'
import json
cfg = json.load(open("/tmp/cfg.json"))
cfg["services"]["caddy"]["environment"]["DNS_TOKEN"] = "fictional-token"
json.dump(cfg, open("/tmp/cfg-token.json", "w"))
del cfg["services"]["caddy"]
json.dump(cfg, open("/tmp/cfg-none.json", "w"))
PY
copy; printf 'x.example {\n\t{$DNS_TOKEN} {$DOMAIN}\n}\n' >>/tmp/rel/.generated/caddy/apps.caddy
check /tmp/rel /tmp/cfg-token.json
[[ $rc -eq 1 ]] || fail "a bad directive passed (exit $rc)"
if grep -q 'fictional' /tmp/out.log; then fail "a setting's value was printed"; fi
ok "a setting the check does not know reaches Caddy as a placeholder"
copy; printf 'clinic-fictional.example {\n\trespond a\n}\n{$DOMAIN} {\n\trespond b\n}\n' >>/tmp/rel/.generated/caddy/apps.caddy
check /tmp/rel /tmp/cfg.json
[[ $rc -eq 1 ]] && grep -q 'ambiguous site definition' /tmp/out.log || fail "a clash that only the server's own domain shows passed (exit $rc)"
if grep -q 'clinic-fictional' /tmp/out.log; then fail "Caddy's error printed a setting's value"; fi
grep -qF 'ambiguous site definition: {$DOMAIN}' /tmp/out.log || fail "the error does not name the setting it hides"
ok "the server's own domain is used, so a site that repeats it is refused, and the error does not print it"
copy; printf 'y.example {\n\ttls /data/own.crt /data/own.key\n}\n' >>/tmp/rel/.generated/caddy/apps.caddy
check /tmp/rel /tmp/cfg.json
[[ $rc -eq 2 ]] || fail "a file on Caddy's volume was judged (exit $rc)"
ok "a file on one of Caddy's volumes is not a verdict"
copy; sed -i 's/^exec caddy run .*/exec caddy run/' /tmp/rel/scaffold/docker/run-caddy.sh
check /tmp/rel /tmp/cfg.json
[[ $rc -eq 2 ]] || fail "a run-caddy.sh this check does not know was judged (exit $rc)"
ok "a release whose run-caddy.sh starts Caddy another way is not a verdict"
copy; sed -i '2i touch /tmp/ran-as-$(id -u); id -u >&2; exit 9' /tmp/rel/scaffold/docker/run-caddy.sh
check /tmp/rel /tmp/cfg.json
[[ ! -e /tmp/ran-as-0 && $rc -eq 2 ]] && grep -q 65531 /tmp/out.log || fail "run-caddy.sh ran outside the container (exit $rc)"
ok "the release's run-caddy.sh runs only in the container, as Caddy's user"
copy; rm /tmp/rel/Caddyfile
check /tmp/rel /tmp/cfg.json; [[ $rc -eq 1 ]] || fail "a release with no Caddyfile passed (exit $rc)"
check "$rel" /tmp/cfg-none.json; [[ $rc -eq 0 ]] || fail "a stack with no caddy service was refused (exit $rc)"
ok "a missing Caddyfile is refused, and a stack with no caddy service passes"

if [[ -n "${CADDY_CHECK_MEASURE:-}" ]]; then
  for _ in 1 2 3 4 5; do
    s=$(date +%s%N); check "$rel" /tmp/cfg.json; echo "check: $(( ($(date +%s%N) - s) / 1000000 )) ms (exit $rc)"
  done
fi
echo "all Caddy configuration gate tests passed"
