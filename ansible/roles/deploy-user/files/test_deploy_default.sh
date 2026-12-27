#!/bin/bash
# Test of the default-mode deploy script (deploy.j2 with neither restricted
# mode nor the release tree): the app declaration check runs there too. Run as
# root in a throwaway Ubuntu container, with the role directory and the check
# mounted:
#   docker run --rm -v "$PWD/ansible/roles/deploy-user":/t:ro \
#     -v "$PWD/scripts/server/check-app-declarations.py":/checker/check-app-declarations.py:ro \
#     ubuntu:24.04 bash /t/files/test_deploy_default.sh
# docker, sudo and the notifier are stubs that record what they were asked to
# do; git is real, against a local origin.
set -euo pipefail
fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { echo "ok: $*"; }

[[ -f /checker/check-app-declarations.py ]] || fail "mount scripts/server/check-app-declarations.py at /checker (see the header)"
export DEBIAN_FRONTEND=noninteractive
# Install test packages. If Ubuntu's mirror is mid-sync and serves a 404 or a
# short index, try once more through the Azure mirror, which carries the same
# archive and security pockets.
apt_install() {
  for mirror in default azure; do
    if [ "$mirror" = azure ]; then
      sed -i -E 's#http://(archive|security)\.ubuntu\.com#http://azure.archive.ubuntu.com#g' /etc/apt/sources.list.d/ubuntu.sources
    fi
    apt-get update -qq >/dev/null && apt-get install -y -qq "$@" >/dev/null && return 0
  done
  return 1
}
apt_install git python3 python3-jinja2

install -D -m 0755 /t/files/vps-compose-project /usr/local/lib/vps-scaffold/vps-compose-project
sed -i 's@/proc/meminfo@/tmp/caddy-meminfo@; s@/usr/bin/docker@/usr/local/bin/docker@' /usr/local/lib/vps-scaffold/vps-compose-project
mkdir -p /usr/local/lib/vps-scaffold/compose-bin && ln -s ../vps-compose-project /usr/local/lib/vps-scaffold/compose-bin/docker
printf 'MemTotal: 978944 kB\n' >/tmp/caddy-meminfo
mkdir -p /usr/local/sbin /usr/local/bin /tmp/labels
# docker: compose config prints compose.json from the stack, or fails when it
# is not JSON; --services prints services.txt; image inspect prints
# /tmp/labels/<image name>, or null.
cat >/usr/local/bin/docker <<'EOF'
#!/bin/sh
# The launcher names the project's folder and files: this answers from the folder.
if [ "$1 $2" = "compose --project-directory" ] && [ "$5" != - ]; then cd "$3" || exit 1; shift 3; while [ "$1" = -f ]; do shift 2; done; set -- compose "$@"; fi
echo "docker $*" >>/tmp/docker.log
if [ "$1 $2" = "compose --profile" ]; then echo caddy; exit 0; fi
case "$1 $2" in
  'compose pull'|'compose config'|'compose up')
    printf '%s %s %s\n' "$(pwd -P)" "$2" "${VPS_CADDY_MEM_LIMIT:-base}" >>/tmp/caddy-budget.log ;;
esac
if [ "$1 $2" = "compose --project-directory" ]; then
  cat >/dev/null
  echo '{"services":{"files":{"environment":{"FILES":"","SEPARATOR":":"}}}}'
  exit 0
fi
if [ "$1 $2 $3" = "compose config --services" ]; then [ -e /tmp/services-fail ] && exit 1; cat services.txt; exit 0; fi
if [ "$1 $2" = "compose config" ]; then cat compose.json; exit 0; fi
if [ "$1 $2" = "image inspect" ]; then
  for ref in "$@"; do :; done
  name="${ref%%@*}"; name="${name##*/}"
  cat "/tmp/labels/$name" 2>/dev/null || echo null
  exit 0
fi
exit 0
EOF
# sudo -n CMD runs CMD; the notifier and the probes record their call.
cat >/usr/local/bin/sudo <<'EOF'
#!/bin/sh
[ "$1" = -n ] && shift
exec "$@"
EOF
cat >/usr/local/bin/vps-notify <<'EOF'
#!/bin/sh
printf 'notify: %s\n%s\n' "$1" "$2" >>/tmp/notify.log
EOF
printf '#!/bin/sh\necho "probes $*" >>/tmp/docker.log\n' >/usr/local/sbin/vps-deploy-probes
chmod +x /usr/local/bin/docker /usr/local/bin/sudo /usr/local/bin/vps-notify /usr/local/sbin/vps-deploy-probes

python3 - <<'PY'
import jinja2
env = jinja2.Environment()
env.filters["bool"] = lambda v: v if isinstance(v, bool) else str(v).lower() in ("true", "1", "yes")
out = env.from_string(open("/t/templates/deploy.j2").read()).render(deploy_restricted_mode=False, deploy_release_tree=False)
open("/usr/local/bin/deploy", "w").write(out)
PY
chmod +x /usr/local/bin/deploy
grep -q 'check-app-declarations.py' /usr/local/bin/deploy || fail "the default-mode script does not run the declaration check"

# The server repo: two kit apps (notes, with a hook and an egress marker, and
# board) and a server set up for personal information.
NOTES_REF="ghcr.io/example-org/notes:main@sha256:$(printf 'a%.0s' $(seq 64))"
BOARD_REF="ghcr.io/example-org/board:main@sha256:$(printf 'b%.0s' $(seq 64))"
git config --global user.email t@example.org && git config --global user.name t && git config --global init.defaultBranch main
git init -q --bare /srv/origin.git
git clone -q /srv/origin.git /srv/work
w=/srv/work
mkdir -p "$w/scaffold/docker"
touch "$w/docker-compose.yml" "$w/scaffold/docker/caddy.host.yml"
mkdir -p "$w/apps/notes" "$w/apps/board" "$w/ansible" "$w/scaffold/scripts/server" "$w/.generated/caddy"
: >"$w/Caddyfile" && : >"$w/.generated/caddy/apps.caddy"
cp /checker/check-app-declarations.py "$w/scaffold/scripts/server/"
printf 'services:\n  notes:\n    image: %s\n' "$NOTES_REF" >"$w/apps/notes/docker-compose.yml"
printf '# scaffold-egress: api.example.org -- lookups\nnotes.example.org {\n\trespond 200\n}\n' >"$w/apps/notes/notes.caddy"
printf '#!/bin/bash\necho notes-hook-ran >>/tmp/hook.log\n' >"$w/apps/notes/deploy.sh" && chmod +x "$w/apps/notes/deploy.sh"
printf 'services:\n  board:\n    image: %s\n' "$BOARD_REF" >"$w/apps/board/docker-compose.yml"
printf 'board.example.org {\n\trespond 200\n}\n' >"$w/apps/board/board.caddy"
printf 'all:\n  hosts:\n    prod:\n      provision_data_class: personal\n' >"$w/ansible/inventory.yml"
printf 'first_party_owners: example-org\n' >"$w/.scaffold-server.yml"
printf '{"services":{"caddy":{"image":"caddy:2@sha256:%s"},"notes":{"image":"%s"},"board":{"image":"%s"}}}\n' \
  "$(printf 'c%.0s' $(seq 64))" "$NOTES_REF" "$BOARD_REF" >"$w/compose.json"
printf 'caddy\nnotes\nboard\n' >"$w/services.txt"
(cd "$w" && git add -A && git commit -qm base && git push -q origin main)
git clone -q /srv/origin.git /opt/deploy
commit() { (cd "$w" && echo "$1" >>change.txt && git add -A && git commit -qm "$1" && git push -q origin main); }
decl() {
  python3 -c '
import json, sys
d = {"card_pages": [], "card_roles": [], "data_class": "personal", "hard_unconfirmed": [], "members": [],
     "name": sys.argv[1], "network": [], "outbound": [], "public": [], "roles": [], "schema": 1, "smtp": "",
     "webhooks": []}
for kv in sys.argv[2:]:
    k, v = kv.split("=", 1)
    d[k] = json.loads(v)
print(json.dumps(d, separators=(",", ":")))
' "$@"
}
label() { python3 -c 'import json,sys; print(json.dumps({"org.vps-app-kit.declaration": sys.argv[1]}))' "$2" >"/tmp/labels/$1"; }
reset() { : >/tmp/docker.log; : >/tmp/notify.log; : >/tmp/hook.log; }

# 1. Within the allowance: the whole stack comes up as before.
label notes "$(decl notes outbound='["api.example.org"]')"
label board "$(decl board)"
reset; commit one
deploy >/tmp/out.log 2>&1 || fail "a deploy within the allowance failed: $(cat /tmp/out.log)"
grep -q 'check-app-declarations: OK' /tmp/out.log || fail "the check did not run: $(cat /tmp/out.log)"
grep -q '^docker compose up -d --remove-orphans --wait --force-recreate$' /tmp/docker.log || fail "compose up was not the usual one: $(cat /tmp/docker.log)"
grep -q notes-hook-ran /tmp/hook.log || fail "the notes hook did not run"
[[ ! -s /tmp/notify.log ]] || fail "a deploy within the allowance notified: $(cat /tmp/notify.log)"
for operation in pull config up; do
  grep -qx "/opt/deploy $operation 382m" /tmp/caddy-budget.log || fail "$operation did not receive the host Caddy budget"
done
: >/tmp/caddy-meminfo
ok "default mode: an image within the allowance deploys as usual"

# 2. A wider data class: notes is held back, its hook is skipped, compose up
#    names only the other services with --no-deps, and one alert is sent.
label notes "$(decl notes outbound='["api.example.org"]' data_class='"health"')"
reset; commit two
deploy >/tmp/out.log 2>&1 || fail "a deploy with one held image failed: $(cat /tmp/out.log)"
grep -q '^docker compose up -d --remove-orphans --wait --force-recreate --no-deps caddy board$' /tmp/docker.log || fail "compose up did not leave out the held service: $(cat /tmp/docker.log)"
if grep 'docker compose up' /tmp/docker.log | grep -qw notes; then fail "compose up named the held service"; fi
if grep -q notes-hook-ran /tmp/hook.log; then fail "the held app's hook ran"; fi
[[ "$(grep -c '^notify: Deploy' /tmp/notify.log)" == 1 ]] || fail "expected one alert: $(cat /tmp/notify.log)"
grep -q '^notify: Deploy did not update notes$' /tmp/notify.log || fail "the alert does not name the app: $(cat /tmp/notify.log)"
grep -q '^notes: The new image declares health information' /tmp/notify.log || fail "the alert does not give the reason: $(cat /tmp/notify.log)"
ok "default mode: an image that declares more than the server allows is held back, and the rest deploys"

# 2b. An unconfirmed hard decision holds the image back in the same way.
label notes "$(decl notes outbound='["api.example.org"]' hard_unconfirmed='["app.yaml: personal, because the app keeps names"]')"
reset; commit twob
deploy >/tmp/out.log 2>&1 || fail "a deploy with an unconfirmed hard decision failed: $(cat /tmp/out.log)"
grep -q '^docker compose up -d --remove-orphans --wait --force-recreate --no-deps caddy board$' /tmp/docker.log || fail "compose up did not leave out the held service: $(cat /tmp/docker.log)"
grep -q "^notes: The new image was built before a person confirmed the app's hard-to-undo decisions: app.yaml: personal, because the app keeps names." /tmp/notify.log || fail "the alert does not give the reason: $(cat /tmp/notify.log)"
ok "default mode: an image with an unconfirmed hard decision is held back"

# 2c. With an image held, a compose configuration whose service list cannot
#     be read stops the deploy, instead of bringing nothing up in silence.
label notes "$(decl notes outbound='["api.example.org"]' data_class='"health"')"
reset; touch /tmp/services-fail; commit twoc
if deploy >/tmp/out.log 2>&1; then fail "a deploy whose service list could not be read exited 0"; fi
rm -f /tmp/services-fail
if grep -q 'docker compose up' /tmp/docker.log; then fail "compose up ran although the service list could not be read"; fi
grep -q 'the compose configuration could not be read' /tmp/out.log || fail "the refusal does not say why: $(cat /tmp/out.log)"
ok "default mode: a service list that cannot be read stops the deploy"

# 3. A check that cannot run stops the deploy before any container changes.
label notes "$(decl notes outbound='["api.example.org"]')"
reset; (cd "$w" && echo 'not json' >compose.json && git commit -qam broken && git push -q origin main)
if deploy >/tmp/out.log 2>&1; then fail "a deploy whose check could not run exited 0"; fi
if grep -q 'docker compose up' /tmp/docker.log; then fail "compose up ran although the check could not run"; fi
if grep -q notes-hook-ran /tmp/hook.log; then fail "a hook ran although the check could not run"; fi
grep -q '^notify: Deploy refused: the app declaration check refused the release or could not run$' /tmp/notify.log || fail "no alert: $(cat /tmp/notify.log)"
ok "default mode: a check that cannot run stops the deploy before any container changes"

echo "all default-mode deploy checks passed"
