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
    -v "$tree":/r:ro -v "$REPO/docker/tests":/tests:ro -v "$work/in":/in:ro "$DIND" \
    ${DOCKER_HUB_MIRROR:+--registry-mirror="$DOCKER_HUB_MIRROR"} >/dev/null
  for _ in $(seq 60); do docker exec "$box" docker info >/dev/null 2>&1 && break; sleep 1; done
  docker exec "$box" docker info >/dev/null || { echo "FAIL: the test's own Docker did not start"; exit 1; }
  docker exec "$box" apk add -q --no-progress bash coreutils curl findutils git grep openssl procps python3 py3-jinja2 py3-yaml sed util-linux
  docker exec -e CADDY_CHECK_MEASURE="${CADDY_CHECK_MEASURE:-}" "$box" bash /tests/test-caddy-config-gate.sh inside
  exit
fi

fail() { named=1; echo "FAIL: $*"; echo "--- output"; tail -40 /tmp/out.log; echo "--- alerts"; cat /tmp/notify.log; echo "--- mounted files"; tail -120 /tmp/mounts.log; exit 1; }
ok() { echo "ok: $*"; }
# A command that fails outside a check ends the test too, and is named.
named=""
trap 'code=$?; [[ $code -eq 0 || -n "$named" ]] || { echo "FAIL: exit $code from: $BASH_COMMAND"; tail -40 /tmp/out.log; }' EXIT
cd /
: >/tmp/notify.log; : >/tmp/out.log; : >/tmp/mounts.log

# --- The host layer, as the deploy-user role installs it ----------------------
files=/r/ansible/roles/deploy-user/files
lib=/usr/local/lib/vps-scaffold
mkdir -p /usr/local/sbin $lib/bin $lib/compose-bin /etc/vps-scaffold /var/lib/vps-deploy /opt/deploy-releases
ln -sf /usr/local/bin/docker /usr/bin/docker
install -m 0750 $files/vps-deploy-stack-gate $files/vps-deploy-stale-mounts $files/auto-deploy /in/vps-deployd /usr/local/sbin/
install -m 0755 $files/vps-compose-project $lib/
ln -s ../vps-compose-project $lib/compose-bin/docker
# Each comparison of the mounted files is recorded for a failure's output: what
# every container has mounted, the same file in the release, and the answer.
mv /usr/local/sbin/vps-deploy-stale-mounts /usr/local/sbin/compare-mounts
cat >/usr/local/sbin/vps-deploy-stale-mounts <<'SH'
#!/bin/bash
new="$(readlink -f "$1")"
{
  echo "=== with $new, last deployed: $(cat /var/lib/vps-deploy/last-deployed 2>&1)"
  for c in $(docker ps -q); do
    docker inspect -f '{{.Name}} {{.State.StartedAt}}' "$c"
    grep -oE '/[0-9a-f]{40}/[^ ]* [^ ]+' "/proc/$(docker inspect -f '{{.State.Pid}}' "$c")/mountinfo" | while read -r from at; do
      file="${from%//deleted}"
      echo "  $at is $from"
      stat -c '    %a %u:%g %s bytes %n' "/opt/deploy-releases$file" "$new/${file#/*/}"
    done
  done
} >>/tmp/mounts.log 2>&1
rc=0; /usr/local/sbin/compare-mounts "$@" >/tmp/mounts.out || rc=$?
{ echo "answer (exit $rc):"; cat /tmp/mounts.out; } >>/tmp/mounts.log
cat /tmp/mounts.out; exit "$rc"
SH
chmod 0750 /usr/local/sbin/vps-deploy-stale-mounts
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
umask 022  # as the real one, whoever calls it
S=/var/lib/vps-deploy R=/opt/deploy-releases
case "$1" in
  current) if [[ -L /opt/deploy ]]; then sed -n 's/^commit=//p' /opt/deploy/.release; else echo none; fi ;;
  prepare)
    c="$(git -C /srv/work rev-parse HEAD)"; d="$R/$c"
    if [[ ! -f "$d/.release" ]]; then
      mkdir -p "$d"; git -C /srv/work archive "$c" | tar -x -C "$d"
      printf 'DOMAIN=clinic-fictional.example\nACME_EMAIL=ops@clinic-fictional.example\n' >"$d/.env"; chmod 600 "$d/.env"
      if [[ -f "$d/secrets/apps/notes/signing.key.sops" ]]; then cp "$d/secrets/apps/notes/signing.key.sops" "$d/apps/notes/signing.key"; fi
      printf 'commit=%s\nscaffold=none\nexported=now\n' "$c" >"$d/.release"
    fi
    echo "$d" ;;
  switch) ln -sfn "$2" /opt/.link && mv -T /opt/.link /opt/deploy; echo "$2" >>$S/history ;;
  fetch) git -C /srv/work rev-parse HEAD ;;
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
# Without this option, certmagic issue 426: the storage cleaning at the start can delete a new
# certificate's folder, and Caddy tries again only after 60 seconds.
printf '{\n\tlocal_certs\n\tstorage_clean_interval off\n}\n' >Caddyfile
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
# served: what the site answers. Only a refused connection (curl's exit 7) is
# tried again, for at most 30 s. Every other answer or error is the result.
served() {
  local code
  for _ in $(seq 60); do
    code=0; curl -fsSk -m 5 --resolve notes.clinic-fictional.example:443:127.0.0.1 https://notes.clinic-fictional.example/ 2>/tmp/curl.log || code=$?
    [[ $code -eq 7 ]] || break
    sleep 0.5
  done
  return $code
}
# answers WANT WHEN: the site answers WANT.
answers() {
  local got; got="$(served)" || got+=" ($(cat /tmp/curl.log))"
  [[ "$got" == "$1" ]] || fail "$engine: $2, the site answers '$got', not '$1'"
}
# went_live WHAT [COMMIT]: the deploy succeeded, and COMMIT (the tip) is live.
went_live() {
  [[ $rc -eq 0 ]] || fail "$engine: $1 failed (exit $rc)"
  [[ "$(live)" == "${2:-$tip}" ]] || fail "$engine: after $1, $(live) is live, not ${2:-$tip}"
}
deploy() { : >/tmp/notify.log; rc=0; /usr/local/sbin/vps-deploy "$@" >/tmp/out.log 2>&1 || rc=$?; }
# refused NAME WORDS [TITLE]: the deploy of the current tip is refused in WORDS.
refused() {
  local before title="${3:-Caddy configuration}"; before="$(state)"
  deploy --auto
  [[ $rc -eq 1 ]] || fail "$engine: $1 exited $rc, not 1"
  [[ "$(state)" == "$before" ]] || fail "$engine: $1 changed the server: $(diff <(echo "$before") <(state))"
  [[ "$(grep -c '^ALERT Deploy' /tmp/notify.log)" == 1 ]] && grep -qx "ALERT Deploy refused: $title" /tmp/notify.log \
    || fail "$engine: $1 did not send the one alert"
  grep -qF "$2" /tmp/notify.log || fail "$engine: the alert for $1 does not say: $2"
  if grep -qi 'clinic-fictional' /tmp/notify.log /tmp/out.log; then fail "$engine: $1 printed a setting's value"; fi
  ok "$engine: $1 is refused, and the server is as it was"
}

for engine in shell deployd; do
  wrapper $engine
  # With the second engine the releases are on a file system of their own, where
  # the kernel names a mount's path from that file system's top.
  if [[ $engine == deployd ]]; then mount -t tmpfs releases /opt/deploy-releases; fi
  if [[ $engine == deployd ]]; then grep -q '^ *exec /usr/local/sbin/vps-deployd' /usr/local/sbin/vps-deploy || fail "the wrapper does not run vps-deployd"; fi
  site "$bad_syntax"
  refused "a first deploy that Caddy refuses" "unrecognized directive: reverse_prxy"
  [[ ! -e /opt/deploy && -z "$(docker ps -aq)" ]] || fail "$engine: the refused first deploy left something behind"

  site "$good$engine one\"
}"
  deploy
  went_live "a valid first deploy"
  [[ ! -s /tmp/notify.log ]] || fail "$engine: a valid deploy sent an alert"
  answers "release $engine one" "after the first deploy"
  first="$tip"
  ok "$engine: a valid bundle deploys, with no Caddy running before it"

  # The renderer takes this site only from an app declared in backbar.yaml.
  # Its container then has the settings that Machine writes for such an app.
  cp $copy/backbar.yaml $copy/backbar-decisions.yaml apps/notes/
  cp apps/notes/docker-compose.yml /tmp/notes.yml
  sed -i 's|tmpfs: .*|tmpfs: ["/tmp:size=16m"]\n    restart: unless-stopped\n    cgroup_parent: vps-noswap.slice|' apps/notes/docker-compose.yml
  site "$duplicate"
  refused "the site an older renderer wrote" "the matcher '@backbar_no_upgrade' is defined more than once"
  answers "release $engine one" "after a refusal"
  rm apps/notes/backbar*.yaml; cp /tmp/notes.yml apps/notes/docker-compose.yml
  site "$bad_syntax"
  refused "an unknown directive" "unrecognized directive: reverse_prxy"
  site "$bad_import"
  refused "a missing import" "a route imports the snippet 'no_such_snippet', which no file on this server defines"

  site "$good$engine two\"
}"
  deploy
  went_live "the fix after a refusal"
  answers "release $engine two" "after the fix"
  deploy --rollback
  went_live "the rollback to the first release" "$first"
  answers "release $engine one" "after the rollback"
  ok "$engine: the fix deploys, and a rollback returns to the older release"
  [[ -z "$(docker ps -aq --filter name=caddy-check)" ]] || fail "$engine: a check left its container"

  # With a check that refuses everything, a deploy stops, and a rollback that
  # a person runs goes on with a warning.
  cp $lib/check-caddy-adapt.sh /tmp/held
  echo 'echo "check-caddy-adapt: Caddy refuses this configuration because of the test"; exit 1' >$lib/check-caddy-adapt.sh
  site "$good$engine three\"
}"
  refused "a deploy when the check refuses everything" "because of the test"
  cp /tmp/held $lib/check-caddy-adapt.sh
  deploy; [[ $rc -eq 0 ]] || fail "$engine: the third release did not deploy (exit $rc)"
  echo 'echo "check-caddy-adapt: Caddy refuses this configuration because of the test"; exit 1' >$lib/check-caddy-adapt.sh
  deploy --rollback
  [[ $rc -eq 0 ]] || fail "$engine: a refusal stopped a rollback (exit $rc)"
  [[ "$(live)" != "$tip" ]] || fail "$engine: a rollback left the newest release live"
  grep -qx 'ALERT Stack gate: Caddy may refuse this rollback' /tmp/notify.log || fail "$engine: the rollback sent no warning"
  cp /tmp/held $lib/check-caddy-adapt.sh
  ok "$engine: a refusal is a warning for a rollback that a person runs"

  # What the gate reads is what the deploy starts. Compose is given the same
  # variables at each call, and the release's own files alone.
  cp apps/notes/docker-compose.yml /tmp/notes.yml
  job() {  # job [SETTING]: a file with one more service
    printf 'services:\n  notes-job:\n    image: %s\n    command: ["sleep", "300"]\n    user: "10001:10001"\n    cap_drop: [ALL]\n    security_opt: [no-new-privileges:true]\n    read_only: true\n    mem_limit: 64m\n    pids_limit: 32\n%s' "$image" "${1:+    $1$'\n'}"
  }
  compose_file() {  # compose_file SETTING TOP: the app's file with both added
    { cat /tmp/notes.yml; printf '%b' "${1:+    $1\n}${2:+$2\n}"; } >apps/notes/docker-compose.yml
    site "$good$engine calls\"
}"
  }
  job >apps/notes/extra.yml
  compose_file 'privileged: "${COMPOSE_EXPERIMENTAL_GIT_REMOTE:-true}"' ''
  real="$(readlink -f /usr/local/bin/docker)"; mv "$real" "$real.real"; : >/tmp/calls
  printf '#!/bin/sh\n[ "$1" != compose ] || { tr "\\0" "\\n" </proc/$$/environ | grep -v "^VPS_CADDY_MEM_LIMIT=" | sort | tr "\\n" " "; echo "| $*"; } >>/tmp/calls\nexec %s "$@"\n' "$real.real" >"$real"; chmod 0755 "$real"
  deploy; mv "$real.real" "$real"
  [[ $rc -eq 0 ]] || fail "$engine: the deploy with recorded calls failed (exit $rc)"
  [[ "$(docker inspect -f '{{.HostConfig.Privileged}}' deploy-notes-1)" == false ]] || fail "$engine: a deploy started something else than the gate read"
  for call in pull 'config --format json' 'up -d'; do grep -q " $call" /tmp/calls || fail "$engine: no call of Compose with $call: $(cat /tmp/calls)"; done
  [[ "$(cut -d'|' -f1 /tmp/calls | sort -u | wc -l)" == 1 ]] || fail "$engine: Compose was called with different variables: $(sort -u /tmp/calls)"
  ok "$engine: every call of Compose has the same variables"

  job 'privileged: true' >apps/notes/extra.yml
  for n in 0 1 2 3 '${SHLVL:-0}'; do job >"apps/notes/x-$n.yml"; done
  compose_file '' 'include:\n  - /opt/deploy/apps/notes/extra.yml'
  refused "an absolute include" "include path /opt/deploy/apps/notes/extra.yml" "Compose settings"
  compose_file '' 'include: [ "x-${SHLVL:-0}.yml" ]'
  refused "an include with a variable" 'include path x-${SHLVL:-0}.yml' "Compose settings"
  compose_file 'volumes: ["${SHLVL:+vv}${SHLVL-/}:/host:ro"]' 'volumes: {vv0: {}, vv1: {}, vv2: {}, vv3: {}}'
  refused "a volume with a variable for its source" "a volume whose source is a variable" "Compose settings"
  compose_file 'privileged: true\n    container_name: deploy-notes-zz-1' "$(job 'profiles: [never]' | sed 1d | sed 's/notes-job/notes-zz/')"
  refused "a service with its container's name set" "notes: privileged" "Compose settings"
  # A tagged path names one file to a reader that ignores the tag, and another
  # to Compose. The harmless file is in the release that runs.
  tagged="$(printf /opt/deploy/apps/notes/extra.yml | base64 | tr -d '\n')"; mkdir -p "apps/notes/$(dirname "$tagged")"
  echo 'services: {}' >"apps/notes/$tagged"
  job >apps/notes/extra.yml; compose_file '' ''; deploy; [[ $rc -eq 0 ]] || fail "$engine: a harmless file beside the app's was refused (exit $rc)"
  job 'privileged: true' >apps/notes/extra.yml
  compose_file '' "include: [ !!binary \"$tagged\" ]"
  refused "a path with a tag" "holds a YAML tag" "Compose settings"
  compose_file '' "!!binary \"$(printf include | base64)\": [ /opt/deploy/apps/notes/extra.yml ]"
  refused "a key with a tag" "holds a YAML tag" "Compose settings"
  rm -r apps/notes/{extra.yml,x-*.yml,"${tagged%%/*}"}
  compose_file 'volumes: ["./:/x"]' ''
  refused "a service that may write to its own folder" "notes may write to apps/notes/" "Compose settings"
  mkdir -p apps/notes/data/sub; touch apps/notes/data/sub/keep
  compose_file 'volumes: ["./data:/x", "./data/sub:/y:ro"]' ''
  refused "a mount inside a folder that a service may write to" "notes may write to apps/notes/data, which holds apps/notes/data/sub" "Compose settings"
  # No part of a path may be a link, wherever the link points.
  ln -s data/sub/.. apps/notes/start; compose_file 'volumes: ["./data:/x", "./start:/y"]' ''
  refused "a mount through a link" "'apps/notes/start' is a link. Name the file or folder itself." "Compose settings"
  job >apps/notes/part.txt; ln -sfn data/sub/../../part.txt apps/notes/start
  compose_file 'volumes: ["./data:/x"]' 'include: [start]'
  refused "an included file that is a link" "'apps/notes/start' is a link" "Compose settings"
  cp apps/notes/docker-compose.yml /tmp/linked.yml; sed '/^include/d' /tmp/linked.yml >apps/notes/part.txt; echo 'include: [start]' >apps/notes/docker-compose.yml
  refused "an app's file that only includes a link" "'apps/notes/start' is a link" "Compose settings"
  rm apps/notes/{start,part.txt}
  # A link that a container leaves in its own folder is not in the next release.
  compose_file 'volumes: ["./data:/x"]' ''; deploy; [[ $rc -eq 0 ]] || fail "$engine: a writable folder of the app was refused (exit $rc)"
  docker exec -u 0 deploy-notes-1 sh -c 'rm -r /x/sub && ln -s / /x/sub'
  [[ -L /opt/deploy/apps/notes/data/sub ]] || fail "$engine: the container left no link"
  compose_file 'volumes: ["./data/sub:/y:ro"]' ''; deploy; [[ $rc -eq 0 ]] || fail "$engine: the deploy after it was refused (exit $rc)"
  docker exec deploy-notes-1 sh -c '[ -e /y/keep ] && [ ! -e /y/etc ]' || fail "$engine: the deploy after it mounted what the container left"
  ok "$engine: a link that a container leaves does not reach the next deploy"
  rm -r apps/notes/data
  cp /tmp/notes.yml apps/notes/docker-compose.yml

  # A deploy after a stopped one recreates everything that changed since the
  # last completed deploy (docs/15). notes gets a mounted file, a rendered
  # secret and a second file, and the site above is the route file.
  cp apps/notes/docker-compose.yml /tmp/notes.yml
  printf '    volumes:\n      - ./settings.txt:/m/settings.txt:ro\n      - ./signing.key:/m/signing.key:ro\n      - ./cur:/m/cur:ro\n      - ./folder/f:/m/f:ro\n' >>apps/notes/docker-compose.yml
  mkdir apps/notes/folder; echo f >apps/notes/folder/f
  release() {  # release WORD: all four kinds of file say WORD
    echo "$1" >apps/notes/settings.txt
    echo "$1" >apps/notes/cur
    mkdir -p secrets/apps/notes; echo "$1" >secrets/apps/notes/signing.key.sops
    site "$good$engine $1\"
}"
  }
  restart() {  # both containers, until Caddy answers again
    docker restart deploy-notes-1 deploy-caddy-1 >/dev/null
    for _ in $(seq 60); do served >/dev/null 2>&1 && return; sleep 0.5; done
    fail "$engine: Caddy did not answer after a restart"
  }
  running() { echo "$({ served || echo " ($(cat /tmp/curl.log))"; } | sed "s/^release $engine //") $(docker exec deploy-notes-1 cat /m/settings.txt /m/signing.key /m/cur | xargs)"; }
  holds() {  # holds WANT WHAT: the route and the three files say WANT
    local got; got="$(running)"
    [[ "$got" == "$1" ]] || fail "$engine: $2: '$got', not '$1'"
  }
  started() { docker inspect -f '{{.Id}}' deploy-notes-1 deploy-caddy-1 deploy-auth-1 | xargs; }
  hook() { printf '#!/bin/sh\nexit %s\n' "$1" >apps/notes/deploy.sh; chmod 0755 apps/notes/deploy.sh; }
  hook 0; release four; deploy
  [[ $rc -eq 0 ]] || fail "$engine: the release with three kinds of file failed (exit $rc)"
  holds "four four four four" "the release with three kinds of file is not what runs"
  for n in one two; do
    hook 1; release "stopped-$n"; before="$(started)"; deploy
    [[ $rc -eq 1 ]] || fail "$engine: a failing hook did not stop the deploy (exit $rc)"
    [[ "$(started)" == "$before" ]] || fail "$engine: a deploy that its hook stopped recreated a container"
  done
  # The next commit changes the hook alone.
  hook 0; git add -A; git commit -qm "repair the hook"; tip="$(git rev-parse HEAD)"; deploy
  [[ $rc -eq 0 ]] || fail "$engine: the deploy after two stopped ones failed (exit $rc)"
  holds "stopped-two stopped-two stopped-two stopped-two" "the deploy after two stopped ones left older files in place"
  ok "$engine: a deploy after two stopped ones brings the route, the mounted file and the secret up to date"

  # A restart opens each mount through the link, which a stopped deploy has
  # moved. The next commit takes the change back.
  hook 1; release six; deploy; [[ $rc -eq 1 ]] || fail "$engine: a failing hook did not stop the deploy (exit $rc)"
  restart
  hook 0; release stopped-two; deploy
  [[ $rc -eq 0 ]] || fail "$engine: the deploy after a stopped one and a restart failed (exit $rc)"
  holds "stopped-two stopped-two stopped-two stopped-two" "files of a stopped deploy stayed in place after a restart"
  # The same without the check of the running containers: the commits find it,
  # and one alert says that the check is missing.
  mv /usr/local/sbin/vps-deploy-stale-mounts /tmp/stale-mounts
  hook 1; release six; deploy; [[ $rc -eq 1 ]] || fail "$engine: a failing hook did not stop the deploy (exit $rc)"
  cp /tmp/notify.log /tmp/notify.first
  restart
  hook 0; release stopped-two; deploy
  [[ $rc -eq 0 ]] || fail "$engine: the deploy without the check failed (exit $rc)"
  holds "stopped-two stopped-two stopped-two stopped-two" "without the check, files of a stopped deploy stayed in place"
  [[ "$(cat /tmp/notify.first /tmp/notify.log | grep -c '^ALERT Mounted files could not be checked')" == 1 ]] || fail "$engine: a missing check did not send one alert: $(cat /tmp/notify.log)"
  mv /tmp/stale-mounts /usr/local/sbin/vps-deploy-stale-mounts
  ok "$engine: a change taken back after a stopped deploy and a restart is gone, also without the check of the containers"

  # A server already in that state, with no new commit: auto-deploy repairs it
  # once, and then leaves the containers alone.
  release seven; stale="$(/usr/local/sbin/vps-release prepare)"; older="$(readlink -f /opt/deploy)"
  deploy; ln -sfn "$older" /opt/.link && mv -T /opt/.link /opt/deploy
  restart
  ln -sfn "$stale" /opt/.link && mv -T /opt/.link /opt/deploy
  holds "stopped-two stopped-two stopped-two stopped-two" "the test did not make a stale container"
  auth="$(docker inspect -f '{{.Id}}' deploy-auth-1)"
  /usr/local/sbin/auto-deploy >/tmp/out.log 2>&1 || fail "$engine: auto-deploy failed"
  holds "seven seven seven seven" "auto-deploy did not repair the containers"
  [[ "$(docker inspect -f '{{.Id}}' deploy-auth-1)" == "$auth" ]] || fail "$engine: the repair recreated a container that was up to date"
  before="$(started)"; rm -f /var/lib/vps-deploy/mounts-checked
  for _ in 1 2; do /usr/local/sbin/auto-deploy >/tmp/out.log 2>&1 || fail "$engine: auto-deploy failed"; done
  [[ "$(started)" == "$before" ]] || fail "$engine: auto-deploy recreated containers that were up to date"
  ok "$engine: auto-deploy repairs containers with older files, once"
  # A container whose own files are the same in the new release stays up.
  notes="$(docker inspect -f '{{.Id}}' deploy-notes-1)"; site "$good$engine eight\"
}"; deploy
  [[ $rc -eq 0 ]] || fail "$engine: the deploy that changes the route alone failed (exit $rc)"
  holds "eight seven seven seven" "after a deploy that changes the route alone"
  [[ "$(docker inspect -f '{{.Id}}' deploy-notes-1)" == "$notes" ]] || fail "$engine: a container whose files did not change was recreated"
  ok "$engine: a container whose files did not change is left alone"
  # A mounted file whose folder became a file differs, and the rest of the
  # answer still arrives.
  rm -rf apps/notes/folder; echo w >apps/notes/folder; echo nine >apps/notes/settings.txt
  git add -A; git commit -qm "a folder becomes a file"
  answer="$(/usr/local/sbin/vps-deploy-stale-mounts "$(/usr/local/sbin/vps-release prepare)")"
  [[ "$answer" == "$(printf 'notes\tapps/notes/folder/f\nnotes\tapps/notes/settings.txt\nend')" ]] || fail "$engine: the check of the mounted files answered: $answer"
  ok "$engine: a folder that became a file is a difference like any other"
  cp /tmp/notes.yml apps/notes/docker-compose.yml; rm -rf apps/notes/{deploy.sh,settings.txt,folder,cur} secrets

  # A container that was started from somewhere else than a release: the check
  # says that it cannot tell, rather than that everything matches.
  # The same holds for a path with a line break, which the answer cannot name.
  for source in x $'x\ny'; do
    says='cannot tell'; [[ "$source" == x ]] || says='cannot read a mounted path'
    mv -T /opt/deploy /opt/.kept; mkdir /opt/deploy; echo x >"/opt/deploy/$source"
    docker run -d --name elsewhere --label com.docker.compose.project=deploy --label com.docker.compose.oneoff=False \
      --label com.docker.compose.service=elsewhere -v "/opt/deploy/$source:/x:ro" --entrypoint sleep "$image" 300 >/dev/null
    rm -rf /opt/deploy; mv -T /opt/.kept /opt/deploy
    rc=0; answer="$(/usr/local/sbin/vps-deploy-stale-mounts /opt/deploy 2>/tmp/out.log)" || rc=$?
    [[ $rc -eq 1 && "$answer" != *end ]] && grep -q "elsewhere: $says" /tmp/out.log || fail "$engine: the check did not say \"$says\" (exit $rc): $answer $(cat /tmp/out.log)"
    docker rm -f elsewhere >/dev/null
  done
  ok "$engine: the check of the mounted files says when it cannot tell"

  # The subnets of the networks. Two apps with a fixed subnet in turn: the
  # second is a rename of the first, and Docker gives a subnet to one network.
  fixed() {  # fixed APP N: an app with the subnet 10.232.N.0/24, beside notes
    mkdir -p "apps/$1"; { echo "# scaffold-proxy-subnet: 10.232.$2.0/24"; sed "s/notes/$1/g" /tmp/notes.yml; } >"apps/$1/docker-compose.yml"
    printf '# scaffold-lint: public -- the test\n%s.{$DOMAIN} {\n\timport strip_client_identity\n\treverse_proxy %s:8080 {\n\t\timport strip_auth_cookie\n\t}\n}\n' "$1" "$1" >"apps/$1/$1.caddy"
    grep -q "apps/$1/" docker-compose.yml || echo "  - apps/$1/docker-compose.yml" >>docker-compose.yml
  }
  gone_app() { rm -r "apps/$1"; sed -i "\|apps/$1/|d" docker-compose.yml; }
  renders() { site "$good$engine $1\"
}"; }
  app_says() { curl -fsSk -m 5 --retry 20 --retry-delay 1 --retry-all-errors --resolve "$1.clinic-fictional.example:443:127.0.0.1" "https://$1.clinic-fictional.example/" 2>&1 || true; }
  fixed oldname 5; renders subnets; deploy; went_live "an app with a fixed subnet"
  [[ "$(app_says oldname)" == oldname ]] || fail "$engine: the app with a fixed subnet does not answer"
  gone_app oldname; fixed newname 5; renders renamed
  refused "a renamed app that keeps its subnet" "The app newname needs the subnet 10.232.5.0/24 for its new network deploy_newname_proxy. The app oldname holds that subnet with the network deploy_oldname_proxy" "a subnet is in use"
  grep -qF '"# scaffold-proxy-subnet: 10.232.1.0/24"' /tmp/notify.log || fail "$engine: the alert does not name a free subnet"
  [[ "$(app_says oldname)" == oldname ]] || fail "$engine: the refused rename took the old app down"
  # With the subnet that the alert names. The first try fails its health wait,
  # so the engine and the shell both go back to the old name.
  fixed newname 1; cp apps/newname/docker-compose.yml /tmp/newname.yml
  printf '    healthcheck: {test: ["CMD", "false"], interval: 1s, retries: 1}\n' >>apps/newname/docker-compose.yml
  renders unhealthy; oldest="$(live)"; deploy
  [[ $rc -eq 7 && "$(live)" == "$oldest" ]] || fail "$engine: a rename that fails its health wait was not rolled back (exit $rc)"
  [[ "$(app_says oldname)" == oldname ]] || fail "$engine: after the rollback of a rename the old app does not answer"
  [[ -z "$(docker ps -aq --filter name=deploy-newname)" ]] || fail "$engine: the rollback of a rename left the new app"
  cp /tmp/newname.yml apps/newname/docker-compose.yml; renders renamed; deploy; went_live "the rename with a subnet of its own"
  [[ "$(app_says newname)" == newname ]] || fail "$engine: the renamed app does not answer"
  # The rollback finds the old network, or makes it again.
  deploy --rollback; went_live "the rollback of a rename" "$oldest"
  [[ "$(app_says oldname)" == oldname ]] || fail "$engine: after a rollback by hand the old app does not answer"
  ok "$engine: a renamed app gets a subnet of its own, and a rollback brings the old name back"
  # An app leaves in one release, and a later one gives its subnet away.
  gone_app newname; renders without; deploy; went_live "the release without the app"
  docker network inspect deploy_oldname_proxy >/dev/null || fail "$engine: Compose removes the network of an app that has gone, so the gate no longer has to"
  docker run -d --name guest --network deploy_oldname_proxy --entrypoint sleep "$image" 300 >/dev/null
  fixed third 5; renders third
  refused "a subnet that a container still uses" "containers on the server still use it" "a subnet is in use"
  docker stop -t 0 guest >/dev/null
  refused "a subnet that a stopped container still has" "containers on the server still use it" "a subnet is in use"
  docker rm guest >/dev/null; before="$(live)"; deploy; went_live "an app on a subnet that another app left"
  if docker network inspect deploy_oldname_proxy >/dev/null 2>&1; then fail "$engine: the unused network is still there"; fi
  [[ "$(app_says third)" == third ]] || fail "$engine: the app on a subnet that another left does not answer"
  deploy --rollback; went_live "the rollback after an unused network was removed" "$before"
  answers "release $engine without" "after the unused network was removed and the deploy rolled back"
  docker network create --subnet 10.232.9.0/24 elsewhere >/dev/null
  gone_app third; fixed third 9; renders other
  refused "a subnet of a network that is not the server's" "it does not belong to this server's apps" "a subnet is in use"
  docker network rm elsewhere >/dev/null; gone_app third
  ok "$engine: an unused network is removed, and one that is in use or not ours is not"

  if [[ $engine == shell ]]; then
    (cd /opt/deploy && docker compose -p deploy down -v >/dev/null 2>&1)
    docker network ls -q --filter label=com.docker.compose.project=deploy | xargs -r docker network rm >/dev/null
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
goes_on "a check that runs out of time" "in time\|out of time"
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
[[ "$(grep -xA1 -- --mount /tmp/run-args | grep -v '^-' | sort)" == "type=bind,source=$rel/.generated/caddy/apps.caddy,target=/etc/caddy/apps.caddy,readonly
type=bind,source=$rel/Caddyfile,target=/etc/caddy/Caddyfile,readonly" ]] || fail "the check's container mounts something else: $(grep -A1 -- --mount /tmp/run-args)"
[[ "$(grep -c -- '^--cap-add' /tmp/run-args)" == 1 && "$(grep -xA1 -- --cap-add /tmp/run-args | tail -1)" == NET_BIND_SERVICE ]] || fail "the check's container adds a capability other than NET_BIND_SERVICE"
if grep -qE '^(-v|--volume|--env|-e|--env-file|--privileged)' /tmp/run-args; then fail "the check's container has an option it should not have"; fi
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
# An update is judged by the Caddy that it brings and not by the running one.
docker build -q -t caddy-next:local - >/dev/null <<DOCKER
FROM $image
RUN mv /usr/bin/caddy /usr/bin/caddy-real && printf '#!/bin/sh\necho "Error: refused by the next version" >&2\nexit 1\n' >/usr/bin/caddy && chmod 0755 /usr/bin/caddy
DOCKER
python3 - <<'PY'
import json
cfg = json.load(open("/tmp/cfg.json"))
cfg["services"]["caddy"]["image"] = "caddy-next:local"
json.dump(cfg, open("/tmp/cfg-next.json", "w"))
PY
check "$rel" /tmp/cfg.json; [[ $rc -eq 0 ]] || fail "the running version refused the release (exit $rc)"
check "$rel" /tmp/cfg-next.json
[[ $rc -eq 1 ]] && grep -q 'refused by the next version' /tmp/out.log || fail "the release's own Caddy was not asked (exit $rc)"
ok "the Caddy that the release brings is the one asked"
# This version does not start without NET_BIND_SERVICE.
older=caddy:2.10.2-alpine@sha256:4c6e91c6ed0e2fa03efd5b44747b625fec79bc9cd06ac5235a779726618e530d
docker pull -q "$older" >/dev/null
sed "s|$image|$older|" /tmp/cfg.json >/tmp/cfg-older.json
grep -q "$older" /tmp/cfg-older.json || fail "the older Caddy was not named"
copy; printf 'x.example {\n\trespond ok\n}\n' >/tmp/rel/.generated/caddy/apps.caddy
check /tmp/rel /tmp/cfg-older.json; [[ $rc -eq 0 ]] || fail "Caddy 2.10.2 did not check a good configuration (exit $rc)"
printf 'x.example {\n\treverse_prxy a:1\n}\n' >/tmp/rel/.generated/caddy/apps.caddy
check /tmp/rel /tmp/cfg-older.json
[[ $rc -eq 1 ]] && grep -q 'unrecognized directive' /tmp/out.log || fail "Caddy 2.10.2 did not refuse a bad directive (exit $rc)"
ok "a Caddy that needs NET_BIND_SERVICE to start is asked"
copy; printf 'x.example {\n\t{$DNS_TOKEN} {$DOMAIN}\n}\n' >>/tmp/rel/.generated/caddy/apps.caddy
check /tmp/rel /tmp/cfg-token.json
[[ $rc -eq 1 ]] && grep -q 'unrecognized directive' /tmp/out.log || fail "a bad directive passed (exit $rc)"
if grep -q 'fictional' /tmp/out.log; then fail "a setting's value was printed"; fi
ok "a refusal that repeats a setting is reported without its value"
copy; printf 'clinic-fictional.example {\n\trespond a\n}\n{$DOMAIN} {\n\trespond b\n}\n' >>/tmp/rel/.generated/caddy/apps.caddy
check /tmp/rel /tmp/cfg.json
[[ $rc -eq 1 ]] && grep -q 'ambiguous site definition' /tmp/out.log || fail "a clash that only the server's own domain shows passed (exit $rc)"
if grep -q 'clinic-fictional' /tmp/out.log; then fail "Caddy's error printed a setting's value"; fi
ok "the server's own domain is used, so a site that repeats it is refused, and the error does not print it"
copy; printf 'y.example {\n\ttls /data/own.crt /data/own.key\n}\n' >>/tmp/rel/.generated/caddy/apps.caddy
check /tmp/rel /tmp/cfg.json
[[ $rc -eq 3 ]] || fail "a file on Caddy's volume was judged (exit $rc)"
ok "a file on one of Caddy's volumes is not a verdict"
copy; sed -i 's/^exec caddy run .*/exec caddy run/' /tmp/rel/scaffold/docker/run-caddy.sh
check /tmp/rel /tmp/cfg.json
[[ $rc -eq 2 ]] || fail "a run-caddy.sh this check does not know was judged (exit $rc)"
ok "a release whose run-caddy.sh starts Caddy another way is not a verdict"
copy; sed -i '2i touch /tmp/ran-as-$(id -u); [ "$(id -u)" = 65531 ] && exit 9; exit 8' /tmp/rel/scaffold/docker/run-caddy.sh
check /tmp/rel /tmp/cfg.json
[[ ! -e /tmp/ran-as-0 && $rc -eq 2 ]] && grep -q "exit 9" /tmp/out.log || fail "run-caddy.sh ran outside the container (exit $rc)"
ok "the release's run-caddy.sh runs only in the container, as Caddy's user"
copy; rm /tmp/rel/Caddyfile
check /tmp/rel /tmp/cfg.json; [[ $rc -eq 1 ]] || fail "a release with no Caddyfile passed (exit $rc)"
check "$rel" /tmp/cfg-none.json; [[ $rc -eq 0 ]] || fail "a stack with no caddy service was refused (exit $rc)"
ok "a missing Caddyfile is refused, and a stack with no caddy service passes"

for link in Caddyfile .generated/caddy/apps.caddy; do
  copy; rm /tmp/rel/$link; ln -s /etc/passwd /tmp/rel/$link
  check /tmp/rel /tmp/cfg.json
  [[ $rc -eq 2 ]] && grep -q "$link is a link" /tmp/out.log || fail "a $link that is a link was read (exit $rc)"
done
ok "a Caddyfile or a bundle that is a link is not read"
for shortage in "too many open files" "cannot allocate memory"; do
  copy; sed -i "2i echo 'Error: open /etc/caddy/x: $shortage' >\&2; exit 10" /tmp/rel/scaffold/docker/run-caddy.sh
  check /tmp/rel /tmp/cfg.json; [[ $rc -eq 2 ]] || fail "'$shortage' was judged (exit $rc)"
done
ok "a shortage of files or memory is not a verdict"

# A setting with spaces, quotes and two lines, and a private file that Caddy
# alone can read: neither is printed, nor any part of them.
python3 - <<'PY'
import json
cfg = json.load(open("/tmp/cfg.json"))
caddy = cfg["services"]["caddy"]
caddy["environment"]["CADDY_PAIR"] = "alphasecret betasecret\n\tgammasecret 'deltasecret\" x"
caddy["volumes"].append({"type": "bind", "source": "/tmp/rel/own", "target": "/etc/caddy/own", "read_only": True})
json.dump(cfg, open("/tmp/cfg-pair.json", "w"))
PY
for body in '{$CADDY_PAIR}' 'respond a {$CADDY_PAIR}' 'log_skip @{$CADDY_PAIR}' 'reverse_proxy {$CADDY_PAIR}:99999' 'import /etc/caddy/own/f'; do
  copy; mkdir /tmp/rel/own; echo 'epsilonsecret zetasecret' >/tmp/rel/own/f; chown 65531 /tmp/rel/own/f; chmod 0400 /tmp/rel/own/f
  printf 'x.example {\n\t%s\n}\n' "$body" >>/tmp/rel/.generated/caddy/apps.caddy
  check /tmp/rel /tmp/cfg-pair.json
  [[ $rc -eq 1 ]] || fail "'$body' was not refused (exit $rc)"
  if grep -qiE '(alpha|beta|gamma|delta|epsilon|zeta)secret' /tmp/out.log; then fail "'$body' printed a secret"; fi
done
ok "no word or line of a setting, and nothing from a private file, is printed"

# --- The limits, on a busy machine --------------------------------------------------
for _ in $(seq 12); do (while :; do :; done) & busy+=" $!"; done
# gone: Docker may take a while to remove a container on a busy machine.
gone() { for _ in $(seq 60); do [[ -n "$(docker ps -aq --filter name=caddy-check)" ]] || return 0; sleep 1; done; return 1; }
took() { local s=$SECONDS; CADDY_CHECK_TIMEOUT=$1 check "$2" /tmp/cfg.json; took=$((SECONDS - s)); }
copy; sed -i '2i sleep 300' /tmp/rel/scaffold/docker/run-caddy.sh
took 8 /tmp/rel
[[ $rc -eq 2 && $took -le 30 ]] || fail "a check that hangs took ${took}s of its 8 (exit $rc)"
gone || fail "a check that hangs left its container"
ok "a check that hangs ends at its limit under load (${took}s for a limit of 8)"
docker create --name "caddy-check-$(($(date +%s) - 5))-old" "$image" >/dev/null
check "$rel" /tmp/cfg.json
[[ $rc -eq 0 ]] || fail "a check beside an expired container failed (exit $rc)"
gone || fail "a check left an expired container of an earlier one"
ok "a check clears an expired container of an earlier one"
copy; sed -i '2i yes AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA' /tmp/rel/scaffold/docker/run-caddy.sh
# A slow machine may need most of the limit to print that much. The message
# tells the two ends apart.
took 60 /tmp/rel
[[ $rc -eq 2 && $took -le 75 ]] || fail "a flood of output held the check for ${took}s (exit $rc)"
grep -q 'printed more than Caddy does' /tmp/out.log || fail "a flood of output ended the check for another reason (${took}s)"
[[ "$(wc -c </tmp/out.log)" -lt 2000 ]] || fail "a flood of output was passed on"
gone || fail "a flood of output left its container"
ok "a flood of output is stopped as it is read (${took}s)"
# The first Docker never answers. The second answers all but the run, which
# only the check's own limit can end.
real="$(readlink -f /usr/local/bin/docker)"; mv "$real" "$real.real"
for hangs in '"$1 $2" == "image inspect" || $1 == run || $1 == rm' '$1 == run'; do
  shim "[[ $hangs ]] && exec sleep 300"
  took 5 "$rel"
  [[ $rc -eq 2 && $took -le 30 ]] || fail "a Docker that hangs ($hangs) held the check for ${took}s (exit $rc)"
  ok "a Docker that hangs ends the check at its limit (${took}s for a limit of 5)"
done
mv "$real.real" "$real"
# shellcheck disable=SC2086  # a list of process ids
kill $busy; wait 2>/dev/null || true
# A client that is stopped before it starts its container, and a container that
# Docker makes only after the client has gone: --rm applies to neither.
mv "$real" "$real.real"
for late in "" "sleep 6; "; do
  shim "if [[ \$1 == run ]]; then shift; { $late$real.real create \"\$@\" >/dev/null; touch /tmp/created; } </dev/null >/dev/null 2>&1 & exec sleep 300; fi"
  rm -f /tmp/created
  took 5 "$rel"
  for _ in $(seq 60); do [[ ! -e /tmp/created ]] || break; sleep 1; done
  [[ $rc -eq 2 ]] || fail "a container that never starts was judged (exit $rc)"
  [[ -e /tmp/created ]] || fail "the container that never starts was not made"
  gone || fail "a container that never started was left (${late:-at once})"
done
mv "$real.real" "$real"
ok "a container that never starts is removed"
# Killed outright: the container still ends, and no file holds a setting. The
# release has a copy of this file, so the word is not written whole here.
word=omega; word+=secret
copy; sed -i '2i sleep 300' /tmp/rel/scaffold/docker/run-caddy.sh
python3 - <<'PY'
import json
cfg = json.load(open("/tmp/cfg.json"))
cfg["services"]["caddy"]["environment"]["CADDY_X"] = "omega" + "secret"
json.dump(cfg, open("/srv/cfg-kill.json", "w"))
PY
CADDY_CHECK_TIMEOUT=20 SERVER_ROOT=/tmp/rel bash $lib/check-caddy-adapt.sh --compose-config /srv/cfg-kill.json >/dev/null 2>&1 & checker=$!
for _ in $(seq 80); do box="$(docker ps -q --filter name=caddy-check)"; [[ -z "$box" ]] || break; sleep 0.2; done
[[ -n "$box" ]] || fail "the check to be killed did not start"
if docker inspect "$box" | grep -q $word; then fail "a setting is in the container's definition"; fi
if pgrep -f $word >/dev/null; then fail "a setting is in the process list"; fi
kill -9 $checker; wait $checker 2>/dev/null || true
held="$(find /tmp /run /var/tmp /dev/shm /var/lib/docker/containers -type f -exec grep -l $word {} + 2>/dev/null || true)"
[[ -z "$held" ]] || fail "a killed check left a setting in $held"
gone || fail "a killed check left its container running"
ok "a check that is killed leaves no setting behind, and its container ends"

# --- An app that extends caddy, against a live Caddy --------------------------------
# shape NAME EXTENSION BODY: a release whose notes app adds EXTENSION.
shape() {
  name="$1"; rel=/srv/shape; rm -rf $rel; mkdir -p $rel
  docker volume rm -f shape_notes_own >/dev/null   # compose down leaves it, as compose did not make it
  git -C /srv/work archive HEAD | tar -x -C $rel
  printf 'DOMAIN=clinic-fictional.example\nACME_EMAIL=ops@clinic-fictional.example\n' >$rel/.env
  printf '%s\n' "$2" >>$rel/apps/notes/docker-compose.yml
  printf '# scaffold-lint: public -- the test\n%s\n' "$3" >$rel/apps/notes/notes.caddy
  mkdir $rel/apps/notes/w; echo 'respond imported' >$rel/apps/notes/w/a.caddy; cp /srv/ca.pem /srv/ca.key $rel/apps/notes/w/
  echo 'import ../own/*.conf' >$rel/apps/notes/w/relative
  chmod -R a+rX $rel/apps
  (cd $rel && bash scaffold/docker/render-caddy-routes.sh) >/tmp/render.log 2>&1 || { cat /tmp/render.log; fail "$name did not render"; }
}
# live_caddy: does the same release's own caddy service start? It stops only
# when its container has ended, however long a busy machine needs.
live_caddy() {
  local verdict="neither starts nor stops"
  (cd $rel && docker compose -p shape run -d --name shape-live caddy) >/tmp/live.log 2>&1 || { cat /tmp/live.log; fail "$name: the live Caddy could not be created"; }
  for _ in $(seq 120); do
    if docker exec shape-live curl -fsS -o /dev/null --unix-socket /run/caddy-admin/admin.sock http://localhost/config/ >/dev/null 2>&1; then verdict=starts; break; fi
    [[ "$(docker inspect -f '{{.State.Running}}' shape-live)" == true ]] || { verdict=stops; break; }
    sleep 0.5
  done
  docker logs shape-live >/tmp/live.log 2>&1 || true
  (cd $rel && docker rm -f shape-live && docker compose -p shape down -v) >/dev/null 2>&1
  echo "$verdict"
}
same() {  # same starts|stops: the gate and a live Caddy both say so
  gate X=1; local said=stops was; [[ $rc -ne 0 ]] || said=starts
  if grep -q 'was not checked' /tmp/out.log; then said="not checked"; fi
  was="$(live_caddy)"
  [[ "$said" == "$1" && "$was" == "$1" ]] || { cat /tmp/live.log; fail "$name: the gate says '$said' and a live Caddy '$was', not '$1'"; }
  ok "$name: the gate and a live Caddy agree that it $1"
}
openssl req -x509 -newkey rsa:2048 -nodes -keyout /srv/ca.key -out /srv/ca.pem -days 9 -subj /CN=fictional 2>/dev/null
with_env() { printf '  caddy:\n    environment:\n'; printf '      %s\n' "$@"; }
mount_w='  caddy:
    volumes: ["./w:/etc/caddy/w:ro"]'
shape "an address range from a setting" "$(with_env 'NOTES_RANGE: 203.0.113.0/24')" 'notes.{$DOMAIN} {
	@in remote_ip {$NOTES_RANGE}
	respond @in ok
}'; same starts
shape "a bad address range from a setting" "$(with_env 'NOTES_RANGE: 203.0.113.999')" 'notes.{$DOMAIN} {
	@in remote_ip {$NOTES_RANGE}
	respond @in ok
}'; same stops
if grep -q '203\.0\.113' /tmp/out.log /tmp/notify.log; then fail "the bad range was printed"; fi
shape "two site addresses from settings" "$(with_env 'NOTES_A: one.example' 'NOTES_B: two.example')" '{$NOTES_A} {
	respond a
}
# scaffold-lint: public -- the test
{$NOTES_B} {
	respond b
}'; same starts
shape "a size and a port from settings" "$(with_env 'NOTES_MAX: 10MB' 'NOTES_PORT: "8080"')" 'notes.{$DOMAIN} {
	request_body {
		max_size {$NOTES_MAX}
	}
	reverse_proxy notes:{$NOTES_PORT} {
		import strip_auth_cookie
	}
}'; same starts
shape "a setting with no value and a default" "$(with_env 'NOTES_UNSET:')" 'notes.{$DOMAIN} {
	reverse_proxy notes:{$NOTES_UNSET:8080} {
		import strip_auth_cookie
	}
}'; same starts
shape "a dollar sign and quotes in a setting" "$(with_env "NOTES_X: 'a\$\$b \"c\" d'")" 'notes.{$DOMAIN} {
	header X-Notes `{$NOTES_X}`
	respond ok
}'; same starts
shape "an empty site address" "$(with_env 'NOTES_HOST: ""')" '{$NOTES_HOST} {
	respond a
}'; same stops
shape "a client CA that the app mounts" "$mount_w" 'notes.{$DOMAIN} {
	tls internal {
		client_auth {
			mode require_and_verify
			trust_pool file /etc/caddy/w/ca.pem
		}
	}
	respond ok
}'; same starts
shape "a snippet that the app mounts" "$mount_w" 'notes.{$DOMAIN} {
	import /etc/caddy/w/a.caddy
}'; same starts
shape "a file missing from the folder that the app mounts" "$mount_w" 'notes.{$DOMAIN} {
	import /etc/caddy/w/none.caddy
}'; same stops

# A volume is not given to the check, so a file on it is never a verdict, and
# the alert is not repeated at each deploy.
for body in 'import /srv/own/a.caddy' 'tls /srv/own/ca.pem /srv/own/ca.key'; do
  rm -f /var/lib/vps-deploy/caddy-check-warned
  shape "a volume with '$body'" '  caddy:
    volumes: ["notes_own:/srv/own:ro"]
volumes: {notes_own: {}}' "notes.{\$DOMAIN} {
	$body
}"
  gate X=1; goes_on "$name" "only the running Caddy has"
  gate X=1; [[ $rc -eq 0 && ! -s /tmp/notify.log ]] && grep -q 'was not checked' /tmp/out.log || fail "$name: the second deploy alerted again (exit $rc)"
  docker run --rm -v shape_notes_own:/o -v $rel/apps/notes/w:/w:ro --user 0 --entrypoint cp "$image" -r /w/. /o/
  [[ "$(live_caddy)" == starts ]] || { cat /tmp/live.log; fail "$name: a live Caddy with the file does not start"; }
  ok "$name: a live Caddy starts, and the second deploy sends no alert"
done
# An import with a wildcard that matches nothing is only a warning to Caddy.
# When the files are on a volume, what they define is missing from the check
# alone, however the route writes the path.
glob() {  # glob NAME BODY [EXTENSION]: not checked, and a live Caddy starts
  shape "$1" "$(printf '  caddy:\n    volumes: ["notes_own:%s:ro", "./w:/etc/caddy/w:ro"]\n' "${at:-/srv/own}")${3:-}
volumes: {notes_own: {}}" "$2"
  mkdir $rel/apps/notes/v; printf '(own_snippet) {\n\trespond ok\n}\n' >$rel/apps/notes/v/s.caddy
  printf '@own path /x\n' >$rel/apps/notes/v/m.conf
  rm -f /var/lib/vps-deploy/caddy-check-warned
  gate X=1; goes_on "$name" "only the running Caddy has"
  if grep -q 'own/\*' /tmp/out.log; then fail "$name: the pattern was printed"; fi
  docker run --rm -v shape_notes_own:/o -v $rel/apps/notes/v:/v:ro --user 0 --entrypoint cp "$image" -r /v/. /o/
  [[ "$(live_caddy)" == starts ]] || { cat /tmp/live.log; fail "$name: a live Caddy with the files does not start"; }
  ok "$name: a live Caddy starts"
}
use_matcher='respond @own ok
	respond other
}'
glob "a wildcard on a volume that defines a snippet" 'import /srv/own/*.caddy
# scaffold-lint: public -- the test
notes.{$DOMAIN} {
	import own_snippet
}'
glob "a wildcard on a volume that defines a matcher" "notes.{\$DOMAIN} {
	import /srv/own/*.conf
	$use_matcher"
glob "a relative wildcard to a volume" "notes.{\$DOMAIN} {
	import ../srv/own/*.conf
	$use_matcher"
at=/etc/caddy/own glob "a relative wildcard in a file that the app mounts" "notes.{\$DOMAIN} {
	import /etc/caddy/w/relative
	$use_matcher"
glob "a wildcard with a setting in it" "notes.{\$DOMAIN} {
	import /srv/{\$NOTES_DIR}/*.conf
	$use_matcher" '
    environment: {NOTES_DIR: own}'
glob "a wildcard in the name of the volume's folder" "notes.{\$DOMAIN} {
	import /srv/*/m.conf
	$use_matcher"
shape "a wildcard that matches nothing in the release" "$mount_w" "notes.{\$DOMAIN} {
	import /etc/caddy/w/*.none
	$use_matcher"; same stops
shape "a setting with a dot in its name" "$(with_env 'NOTES.RANGE: 203.0.113.0/24')" 'notes.{$DOMAIN} {
	@in remote_ip {$NOTES.RANGE}
	respond @in ok
}'; gate X=1; goes_on "$name" "rename the setting"
# The app's folder lies under Caddy's own volume, so a snippet's plain name
# must not be taken for a file there.
shape "a missing snippet beside a folder on a volume" '  caddy:
    volumes: ["./w:/data/w:ro"]' 'notes.{$DOMAIN} {
	import no_such_snippet
}'; same stops
# The shell wrapper names its action, so an old journal record of a rollback
# to the same release excuses nothing. vps-deployd names none.
mv /var/lib/vps-deploy/journal /tmp/journal.held 2>/dev/null || true
mkdir /var/lib/vps-deploy/journal; echo old >/var/lib/vps-deploy/journal/current
echo '{"action": "rollback", "state": "validate", "release": "/srv/shape"}' >/var/lib/vps-deploy/journal/old.json
gate VPS_DEPLOY_ACTION=auto; [[ $rc -eq 1 ]] || fail "an old journal record excused a refusal (exit $rc)"
gate X=1; [[ $rc -eq 0 ]] || fail "the journal's rollback was not read (exit $rc)"
rm -r /var/lib/vps-deploy/journal; mv /tmp/journal.held /var/lib/vps-deploy/journal 2>/dev/null || true
ok "the journal counts only when the caller names no action"
# A link in an app's folder that leads to a volume, and one that does not.
rel=/srv/shape; shape "a link to a volume" '  caddy:
    volumes: ["notes_own:/srv/own:ro", "./w:/etc/caddy/w:ro"]
volumes: {notes_own: {}}' 'notes.{$DOMAIN} {
	import /etc/caddy/w/there/*.conf
	respond @own ok
}'
ln -s /srv/own $rel/apps/notes/w/there
rm -f /var/lib/vps-deploy/caddy-check-warned
gate X=1; goes_on "$name" "only the running Caddy has"
ln -sfn /etc $rel/apps/notes/w/there
gate X=1; [[ $rc -eq 1 ]] || fail "a link to a folder of the image was taken for a volume (exit $rc)"
ok "a link is followed only to see whether it leads to a volume"
# A folder that is a link out of the release is not followed.
rel=/srv/shape; rm -rf $rel/apps/notes/w; ln -s /etc $rel/apps/notes/w
python3 - <<'PY'
import json
cfg = json.load(open("/tmp/cfg.json"))
cfg["services"]["caddy"]["volumes"].append(
    {"type": "bind", "source": "/srv/shape/apps/notes/w", "target": "/etc/caddy/w", "read_only": True})
json.dump(cfg, open("/tmp/cfg-link.json", "w"))
PY
printf 'x.example {\n\timport /etc/caddy/w/hostname\n}\n' >>$rel/.generated/caddy/apps.caddy
sed -i '/srv\/own/d' $rel/.generated/caddy/apps.caddy
check $rel /tmp/cfg-link.json
[[ $rc -eq 3 ]] || fail "a link out of the release was followed (exit $rc)"
ok "a link that leads out of the release is not followed"
rel="$(readlink -f /opt/deploy)"

if [[ -n "${CADDY_CHECK_MEASURE:-}" ]]; then
  for _ in 1 2 3 4 5; do
    s=$(date +%s%N); check "$rel" /tmp/cfg.json; echo "check: $(( ($(date +%s%N) - s) / 1000000 )) ms (exit $rc)"
  done
fi
echo "all Caddy configuration gate tests passed"
