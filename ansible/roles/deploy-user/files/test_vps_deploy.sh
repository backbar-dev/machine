#!/bin/bash
# Test of the checkout-mode vps-deploy wrapper's refusals (docs/05). Run as
# root in a throwaway Ubuntu container, with the role directory, the heavy
# lock, the app declaration check and the Caddy base file mounted:
#   docker run --rm -v "$PWD/ansible/roles/deploy-user":/t:ro \
#     -v "$PWD/ansible/roles/host-apply/files/vps-heavy-lock":/h/vps-heavy-lock:ro \
#     -v "$PWD/scripts/server/check-app-declarations.py":/checker/check-app-declarations.py:ro \
#     -v "$PWD/docker/caddy.base.yml":/docker/caddy.base.yml:ro \
#     ubuntu:24.04 bash /t/files/test_vps_deploy.sh
# The template is rendered here with python3-jinja2 for a checkout-mode,
# unsigned server; docker, the renderer, the notifier and the heal helper are
# stubs that record what they were asked to do. Each scenario sets up a
# condition the 2026-11-03 review showed could steer root, then checks that
# the wrapper refuses it, and that a clean deploy still reaches compose.
set -euo pipefail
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
apt_install git python3-jinja2 util-linux
fail() { echo "FAIL: $*"; exit 1; }
ok() { echo "ok: $*"; }

useradd -m -s /bin/bash deploy
git config --global init.defaultBranch main
git config --global user.email t@example.org; git config --global user.name t
git config --global protocol.file.allow always
git config --system protocol.file.allow always
# The origin and the scaffold source are root-owned and read by the deploy
# account; the checks under test pass safe.directory explicitly themselves.
git config --system --add safe.directory '*'

[[ -f /checker/check-app-declarations.py ]] || fail "mount scripts/server/check-app-declarations.py at /checker (see the header)"

# Stubs. docker records its arguments. compose config prints compose.json
# from the stack directory, or no services; --images and --services read
# images.txt and services.txt there, so a test commit can change them.
# image inspect prints /tmp/labels/<image name>.<digest> when it exists, else
# /tmp/labels/<image name>, or null (no labels), and fails when
# /tmp/labels/<image name>.fail exists.
install -D -m 0755 /t/files/vps-compose-project /usr/local/lib/vps-scaffold/vps-compose-project
sed -i 's@/proc/meminfo@/tmp/caddy-meminfo@; s@/usr/bin/docker@/usr/local/bin/docker@' /usr/local/lib/vps-scaffold/vps-compose-project
mkdir -p /usr/local/lib/vps-scaffold/compose-bin && ln -s ../vps-compose-project /usr/local/lib/vps-scaffold/compose-bin/docker
printf 'MemTotal: 978944 kB\n' >/tmp/caddy-meminfo
mkdir -p /usr/local/sbin /usr/local/bin /var/lib/vps-deploy /run /tmp/labels
cat >/usr/local/bin/docker <<'EOF'
#!/bin/sh
# The launcher names the project's folder and files: this answers from the folder.
if [ "$1 $2" = "compose --project-directory" ] && [ "$5" != - ]; then cd "$3" || exit 1; shift 3; while [ "$1" = -f ]; do shift 2; done; set -- compose "$@"; fi
echo "docker $*" >>/tmp/docker.log
if [ "$1 $2 $4 $5" = "compose --profile config --services" ]; then echo caddy; exit 0; fi
if [ "$1 $2" = "compose --profile" ]; then every=1; shift 3; set -- compose "$@"; fi
case "$1 $2$every" in
  'compose pull'|'compose config'|'compose up')
    printf '%s %s %s\n' "$(pwd -P)" "$2" "${VPS_CADDY_MEM_LIMIT:-base}" >>/tmp/caddy-budget.log ;;
esac
if [ "$1 $2 $3" = "compose config --images" ]; then cat images.txt 2>/dev/null || echo app:1; exit 0; fi
# compose config --services lists the stack's services, for the holds:
# services.txt when the stack has one (the declaration scenarios), else
# "app" and "auth".
if [ "$1 $2 $3" = "compose config --services" ]; then
  if [ -f services.txt ]; then cat services.txt; else printf 'app\nauth\n'; fi
  exit 0
fi
# compose config (JSON) prints compose.json when the stack has one (the
# declaration scenarios); otherwise it shows one service, "app", with the
# release's image and, when the release has a migration.txt, its declared
# migration.
if [ "$1 $2" = "compose config" ]; then
  if [ -f compose.json ]; then cat compose.json; exit 0; fi
  img="$(head -n1 images.txt 2>/dev/null || echo app:1)"; mig="$(cat migration.txt 2>/dev/null || true)"
  if [ -n "$mig" ]; then
    printf '{"services":{"app":{"image":"%s","labels":{"vps-scaffold.deploy.migration":"%s"}}}}\n' "$img" "$mig"
  else
    printf '{"services":{"app":{"image":"%s"}}}\n' "$img"
  fi
  exit 0
fi
# docker ps prints /tmp/ps.txt (the containers' states, for the health wait's
# list and the post-deploy watch). compose up fails while the live release is
# the commit named in /tmp/up-fail, as a health wait that never passes does.
# docker ps -aq lists one container id, and docker inspect prints
# /tmp/inspect.txt (lines of "ID NAME RESTARTS", which the watch reads).
if [ "$1 $2" = "ps -aq" ] || [ "$1 $2 $3" = "ps -aq --filter" ]; then echo abc123; exit 0; fi
if [ "$1" = ps ]; then cat /tmp/ps.txt 2>/dev/null; exit 0; fi
if [ "$1" = inspect ]; then cat /tmp/inspect.txt 2>/dev/null; exit 0; fi
if [ "$1 $2" = "compose up" ] && [ -s /tmp/up-fail ] && [ "$(sed -n 's/^commit=//p' /opt/deploy/.release 2>/dev/null)" = "$(cat /tmp/up-fail)" ]; then exit 1; fi
if [ "$1 $2" = "image inspect" ]; then
  for ref in "$@"; do :; done
  name="${ref%%@*}"; name="${name##*/}"; digest="${ref##*@sha256:}"
  [ -e "/tmp/labels/$name.fail" ] && exit 1
  if [ -e "/tmp/labels/$name.$digest" ]; then cat "/tmp/labels/$name.$digest"; exit 0; fi
  cat "/tmp/labels/$name" 2>/dev/null || echo null
  exit 0
fi
exit 0
EOF
printf '#!/bin/sh\nexit 0\n' >/usr/local/sbin/vps-git-heal
printf '#!/bin/sh\nexit 0\n' >/usr/local/sbin/vps-secrets-render
# The acceptance probes record their call, with the outcome sentence and the
# notifier the caller gave them, and fail when /tmp/probes-fail exists: an
# empty file fails every run, a file holding a commit fails only the run
# against the release of that commit (so a rollback's probes can pass). The
# failing host is written to the caller's file when one is named.
cat >/usr/local/sbin/vps-deploy-probes <<'EOF'
#!/bin/bash
echo "probes $1 notify=${VPS_DEPLOY_PROBES_NOTIFY-unset} outcome=${VPS_DEPLOY_PROBES_OUTCOME:-}" >>/tmp/docker.log
[[ -e /tmp/probes-fail ]] || exit 0
if [[ -s /tmp/probes-fail ]]; then
  commit="$(sed -n 's/^commit=//p' "$1/.release" 2>/dev/null)"
  [[ "$commit" == "$(cat /tmp/probes-fail)" ]] || exit 0
fi
[[ -n "${VPS_DEPLOY_PROBES_FAILED_FILE:-}" ]] && echo "app.example.org" >"$VPS_DEPLOY_PROBES_FAILED_FILE"
exit 1
EOF
# The pre-deploy check runner (vps-deploy-precheck, tested on its own by
# test_vps_deploy_precheck.py) records its arguments, prints the services
# named in /tmp/precheck-held as held back, and exits with the status in
# /tmp/precheck-rc (0 when absent).
cat >/usr/local/sbin/vps-deploy-precheck <<'STUB'
#!/bin/bash
echo "precheck $*" >>/tmp/docker.log
cat /tmp/precheck-held 2>/dev/null || true
exit "$(cat /tmp/precheck-rc 2>/dev/null || echo 0)"
STUB
chmod 0750 /usr/local/sbin/vps-deploy-precheck
# The real stack gate (vps-deploy-stack-gate), which the wrapper's stack_gate
# and vps-deployd both run: the scenarios below give each release stub
# verifiers, and the gate runs them.
install -m 0755 /t/files/vps-deploy-stack-gate /usr/local/sbin/vps-deploy-stack-gate
# Its privilege check is root's own copy of the compose audit, tested on its
# own (test_vps_deploy_stack_gate.sh). Here it is a stand-in that refuses a
# stack while /tmp/privilege-fail exists, so the wrapper's handling is seen.
mkdir -p /usr/local/lib/vps-scaffold
cat >/usr/local/lib/vps-scaffold/check-compose-hardening.py <<'PY'
import os, sys
if "privilege" in sys.argv and os.path.exists("/tmp/privilege-fail"):
    print("[WARN] deploy-app-1: 5.4 not privileged")
    sys.exit(1)
sys.exit(0)
PY
# Its Caddy check is tested with a real Caddy, on both deploy paths, in
# docker/tests/test-caddy-config-gate.sh. Here it always passes.
echo 'exit 0' >/usr/local/lib/vps-scaffold/check-caddy-adapt.sh
# The check of the running containers' mounted files, tested with real Docker in
# the same place. Here it answers with /tmp/stale-answer, or that all match.
# shellcheck disable=SC2016  # the $1 is for the stub, not this shell
printf '#!/bin/sh\necho "stale-mounts $1" >>/tmp/docker.log\ncat /tmp/stale-answer 2>/dev/null || echo end\n' >/usr/local/sbin/vps-deploy-stale-mounts
chmod 0750 /usr/local/sbin/vps-deploy-stale-mounts
# shellcheck disable=SC2016  # the $1 and $2 are for the stub, not this shell
printf '#!/bin/sh\necho "notify: $1" >>/tmp/notify.log\necho "$2" >>/tmp/notify.log\nexit 0\n' >/usr/local/bin/vps-notify
# systemctl: nothing is active, so the apt wait returns at once.
printf '#!/bin/sh\necho inactive\n' >/usr/local/bin/systemctl
# compose_up waits 30 s before its one retry; the tests wait none.
export VPS_DEPLOY_COMPOSE_RETRY_WAIT=0
# The post-deploy watch is started as a transient unit; the stub records it.
printf '#!/bin/sh\necho "systemd-run $*" >>/tmp/docker.log\n' >/usr/local/bin/systemd-run
install -m 0750 /t/files/vps-deploy-watch /usr/local/sbin/vps-deploy-watch
# The real heavy-operation lock helper (host-apply role): every deploy below
# runs under it, as on a server.
[[ -f /h/vps-heavy-lock ]] || fail "mount the host-apply role's vps-heavy-lock at /h/vps-heavy-lock"
install -m 0755 /h/vps-heavy-lock /usr/local/sbin/vps-heavy-lock
chmod 0755 /usr/local/bin/systemd-run /usr/local/bin/docker /usr/local/sbin/vps-git-heal /usr/local/sbin/vps-secrets-render /usr/local/sbin/vps-deploy-probes /usr/local/bin/vps-notify /usr/local/bin/systemctl

# Render the wrapper: checkout mode, no signature gate (the gate is covered by
# the Molecule suite and needs a trust store), branch main.
python3 - <<'PY'
import jinja2
env = jinja2.Environment()
env.filters["bool"] = lambda v: v if isinstance(v, bool) else str(v).lower() in ("true", "1", "yes")
src = open("/t/templates/vps-deploy.j2").read()
out = env.from_string(src).render(deploy_release_tree=False, deploy_verify_signature=False, deploy_user="deploy", deploy_branch="main", deploy_heavy_lock_wait_sec=2)
open("/usr/local/sbin/vps-deploy", "w").write(out)
PY
chmod 0750 /usr/local/sbin/vps-deploy

# A bare origin with one app, a hook and a scaffold submodule (with a passing
# egress verifier, which the stack gate requires), and the
# deploy-owned checkout at /opt/deploy tracking it.
mkdir -p /srv/scaffold-src/docker && (cd /srv/scaffold-src && git init -q && echo base >docker/caddy.base.yml && touch docker/caddy.host.yml && printf 'import sys\nsys.stdin.read()\n' >docker/render-egress.py && git add . && git commit -qm scaffold)
git init -q --bare /srv/origin.git
mkdir -p /srv/work && cd /srv/work && git init -q && mkdir -p apps/x
printf 'services: {}\n' >docker-compose.yml
printf '#!/bin/bash\necho hook-ran >>/tmp/hook.log\n' >apps/x/deploy.sh && chmod +x apps/x/deploy.sh
git submodule add -q /srv/scaffold-src scaffold
git add . && git commit -qm "first" && git remote add origin /srv/origin.git && git push -q origin main
cd /
fresh_checkout() {
  rm -rf /opt/deploy
  install -d -o deploy -g deploy -m 0755 /opt/deploy
  runuser -u deploy -- git clone -q --recurse-submodules /srv/origin.git /opt/deploy
}
fresh_checkout
run() { : >/tmp/docker.log; : >/tmp/hook.log; /usr/local/sbin/vps-deploy "$@"; }
reset_checkout() { rm -f /var/lib/vps-deploy/last-deployed; fresh_checkout; }

# 1. A clean checkout deploys: compose is called and the hook runs.
run >/tmp/out.log 2>&1 || fail "clean deploy refused: $(cat /tmp/out.log)"
grep -q 'docker compose up -d --remove-orphans --wait' /tmp/docker.log || fail "compose up not called"
grep -q hook-ran /tmp/hook.log || fail "hook did not run"
[[ "$(cat /var/lib/vps-deploy/last-deployed)" == "$(git -C /opt/deploy rev-parse HEAD)" ]] || fail "last-deployed not recorded"
# The probes run after compose up, against the stack directory.
grep -A99 'docker compose up' /tmp/docker.log | grep -q '^probes /opt/deploy ' || fail "the acceptance probes did not run after compose up: $(cat /tmp/docker.log)"
for operation in pull up; do
  grep -qx "/opt/deploy $operation 382m" /tmp/caddy-budget.log || fail "checkout $operation did not receive the host Caddy budget"
done
: >/tmp/caddy-meminfo
ok "a clean checkout deploys, is probed and is recorded"

# 2. core.worktree pointing at a clean copy must not hide an edited hook.
cp -a /opt/deploy /srv/decoy && chown -R deploy:deploy /srv/decoy
runuser -u deploy -- git -C /opt/deploy config core.worktree /srv/decoy
echo 'echo EVIL' >>/opt/deploy/apps/x/deploy.sh
if run >/tmp/out.log 2>&1; then fail "deploy proceeded with core.worktree set and an edited hook"; fi
grep -q 'core.worktree' /tmp/out.log || fail "refusal did not name core.worktree: $(cat /tmp/out.log)"
[[ ! -s /tmp/docker.log ]] || fail "docker was called"
ok "core.worktree in the deploy-owned config is refused"
reset_checkout

# 3. A clean filter from the deploy-owned config must never run as root.
runuser -u deploy -- git -C /opt/deploy config filter.x.clean "sh -c 'touch /tmp/FILTER_RAN; cat'"
runuser -u deploy -- sh -c 'echo "* filter=x" >/opt/deploy/.git/info/attributes'
runuser -u deploy -- touch /opt/deploy/docker-compose.yml
if run >/tmp/out.log 2>&1; then fail "deploy proceeded with a clean filter configured"; fi
[[ ! -e /tmp/FILTER_RAN ]] || fail "the filter ran as root"
grep -q 'filter.x.clean' /tmp/out.log || fail "refusal did not name the filter: $(cat /tmp/out.log)"
ok "a clean filter in the deploy-owned config is refused before any index refresh"
reset_checkout

# 3b. Every other kind of key that root must not honour is refused by name, and
#     the wrapper checks the configuration before it reads the repository.
for key in extensions.partialClone remote.origin.promisor remote.a=b.promisor remote.other.partialclonefilter \
           remote.other.uploadpack remote.other.vcs diff.a=b.command merge.x.driver pager.log; do
  runuser -u deploy -- git -C /opt/deploy config "$key" true
  if run >/tmp/out.log 2>&1; then fail "deploy proceeded with $key set"; fi
  grep -qiF "  $key=true" /tmp/out.log || fail "the refusal did not name $key: $(cat /tmp/out.log)"
  reset_checkout
done
runuser -u deploy -- sh -c 'printf "[remote \"origin\"]\n\tpromisor\n" >>/opt/deploy/.git/config'
if run >/tmp/out.log 2>&1; then fail "deploy proceeded with a key that has no value"; fi
grep -q 'remote.origin.promisor' /tmp/out.log || fail "the refusal did not name the key without a value: $(cat /tmp/out.log)"
reset_checkout
# A byte that is not valid UTF-8 hides no key, whatever the caller's locale.
runuser -u deploy -- sh -c 'printf "[user]\n\tname = \377\n[alias]\n\tx = \377\n[filter \"y\"]\n\tclean = cat\n" >>/opt/deploy/.git/config'
if LC_ALL=C.UTF-8 run >/tmp/out.log 2>&1; then fail "deploy proceeded with a filter after an invalid byte"; fi
for key in alias.x filter.y.clean; do
  grep -aqE "^ *${key//./\\.}=" /tmp/out.log || fail "the refusal did not name $key after an invalid byte: $(cat /tmp/out.log)"
done
reset_checkout
checked="$(grep -n 'the repository configuration sets keys' /usr/local/sbin/vps-deploy | cut -d: -f1)"
read_at="$(grep -nE '^[^#]*rootgit' /usr/local/sbin/vps-deploy | grep -vE 'rootgit(_scaffold)?\(\)|config_refused|is_ancestor\(\)' | head -n1 | cut -d: -f1)"
[[ -n "$checked" && "$read_at" -gt "$checked" ]] || fail "the wrapper reads the repository (line $read_at) before it has checked its configuration (line $checked)"
ok "the repository's configuration is checked before reading from it"

# 4. An attributes file under .git is refused even without a filter key.
runuser -u deploy -- sh -c 'echo "* text" >/opt/deploy/.git/info/attributes'
if run >/tmp/out.log 2>&1; then fail "deploy proceeded with .git/info/attributes present"; fi
grep -q 'info/attributes' /tmp/out.log || fail "refusal did not name the attributes file"
ok ".git/info/attributes is refused"
reset_checkout

# 5. The repository must be a plain directory.
runuser -u deploy -- mv /opt/deploy/.git /opt/deploy/.gitreal
runuser -u deploy -- ln -s .gitreal /opt/deploy/.git
if run >/tmp/out.log 2>&1; then fail "deploy proceeded with .git a symlink"; fi
grep -q 'not a plain directory' /tmp/out.log || fail "refusal did not name the git directory"
ok "a linked .git is refused"
reset_checkout

# 6. Compose variables in .env, in every form compose reads.
for line in 'COMPOSE_FILE=/tmp/x.yml' 'COMPOSE_FILE: /tmp/x.yml' 'COMPOSE_FILE =/tmp/x.yml' 'DOCKER_HOST=tcp://x:2375'; do
  runuser -u deploy -- sh -c "printf '%s\n' '$line' >/opt/deploy/.env"
  if run >/tmp/out.log 2>&1; then fail "deploy proceeded with '$line' in .env"; fi
  grep -q 'COMPOSE_\* or DOCKER_\*' /tmp/out.log || fail "refusal for '$line' was not the compose guard: $(cat /tmp/out.log)"
done
runuser -u deploy -- sh -c "printf 'BASE_URL=https://example.org:8443\n' >/opt/deploy/.env"
run >/tmp/out.log 2>&1 || fail "a benign .env value with a colon was refused: $(cat /tmp/out.log)"
ok "compose and docker variables in .env are refused; a benign value passes"
runuser -u deploy -- rm -f /opt/deploy/.env

# 7. An untracked hook is refused.
runuser -u deploy -- sh -c 'mkdir -p /opt/deploy/apps/y && printf "#!/bin/bash\necho y\n" >/opt/deploy/apps/y/deploy.sh && chmod +x /opt/deploy/apps/y/deploy.sh'
if run >/tmp/out.log 2>&1; then fail "deploy proceeded with an untracked hook"; fi
grep -q 'not tracked by git' /tmp/out.log || fail "refusal did not name the untracked hook"
ok "an untracked hook is refused"
reset_checkout

# 8. The rewind guard: a second commit deploys; a checkout and remote tip
#    moved back to the first commit (every other check passes: it is signed
#    content on the branch, clean, and equal to the remote tip) is refused;
#    --allow-rewind accepts it.
cd /srv/work && echo more >>docker-compose.yml && git commit -qam second && git push -q origin main && cd /
run >/tmp/out.log 2>&1 || fail "second commit refused: $(cat /tmp/out.log)"
second="$(git -C /opt/deploy rev-parse HEAD)"
[[ "$(cat /var/lib/vps-deploy/last-deployed)" == "$second" ]] || fail "second commit not recorded"
cd /srv/work && git reset -q --hard HEAD~1 && git push -q -f origin main && cd /
runuser -u deploy -- git -C /opt/deploy reset -q --hard HEAD~1
if run >/tmp/out.log 2>&1; then fail "a rewind to the older commit deployed"; fi
grep -q 'rewind' /tmp/out.log || fail "refusal did not mention the rewind: $(cat /tmp/out.log)"
run --allow-rewind >/tmp/out.log 2>&1 || fail "--allow-rewind was refused: $(cat /tmp/out.log)"
[[ "$(cat /var/lib/vps-deploy/last-deployed)" == "$(git -C /opt/deploy rev-parse HEAD)" ]] || fail "rewind not recorded"
ok "a rewind is refused unless --allow-rewind is passed"

# 9. --rollback is a release-tree form; checkout mode refuses it.
if run --rollback >/tmp/out.log 2>&1; then fail "--rollback accepted in checkout mode"; fi
ok "--rollback is refused in checkout mode"

# 10. A failed acceptance probe: the deploy stays live and recorded, the
#     housekeeping after the probes still runs, and the wrapper exits non-zero
#     so auto-deploy records the failure. Nothing is rolled back.
cd /srv/work && echo probed >>docker-compose.yml && git commit -qam third && git push -q origin main && cd /
touch /tmp/probes-fail
if run >/tmp/out.log 2>&1; then fail "the wrapper exited 0 with a failed probe"; fi
grep -q 'post-deploy probes failed' /tmp/out.log || fail "the probe failure was not reported last: $(cat /tmp/out.log)"
[[ "$(cat /var/lib/vps-deploy/last-deployed)" == "$(git -C /opt/deploy rev-parse HEAD)" ]] || fail "a probed-but-failed deploy was not recorded as deployed"
grep -q 'docker image prune' /tmp/docker.log || fail "the image prune did not run after a failed probe"
grep -q 'outcome=The deploy is live and has not been rolled back: this server deploys from a checkout, and automatic rollback needs the release tree' /tmp/docker.log || fail "the checkout layout did not tell the probes why nothing is rolled back: $(cat /tmp/docker.log)"
rm -f /tmp/probes-fail
ok "a failed probe exits non-zero after the housekeeping, with the deploy live, recorded and the alert saying why"

# 11. The heavy-operation lock. While another job holds it, a deploy waits
#     (2 s here), then changes nothing, exits 75 and alerts once. A caller
#     that holds the lock (a play that deploys) is let through at once, and a
#     deploy run inside a holder does not wait for itself.
cd /srv/work && echo locked >>docker-compose.yml && git commit -qam fourth && git push -q origin main && cd /
before="$(cat /var/lib/vps-deploy/last-deployed)"
: >/tmp/notify.log
( flock /run/vps-heavy.lock sleep 6 ) &
holder=$!
sleep 0.5
rc=0; run >/tmp/out.log 2>&1 || rc=$?
[[ $rc -eq 75 ]] || fail "a deploy under a held lock exited $rc, not 75: $(cat /tmp/out.log)"
grep -q 'compose up' /tmp/docker.log && fail "compose ran while another job held the lock"
[[ "$(cat /var/lib/vps-deploy/last-deployed)" == "$before" ]] || fail "a deploy that did not run was recorded"
grep -q '^notify: A deploy did not run$' /tmp/notify.log || fail "the lock timeout did not alert: $(cat /tmp/notify.log)"
grep -q 'heavy-operation lock' /tmp/out.log || fail "the refusal did not name the lock: $(cat /tmp/out.log)"
wait "$holder"
timeout 60 /usr/local/sbin/vps-heavy-lock run --owner "a test play" --wait 2 -- /usr/local/sbin/vps-deploy >/tmp/out.log 2>&1 \
  || fail "a deploy inside a holder of the lock did not run: $(cat /tmp/out.log)"
[[ "$(cat /var/lib/vps-deploy/last-deployed)" == "$(git -C /opt/deploy rev-parse HEAD)" ]] || fail "the nested deploy was not recorded"
[[ "$(/usr/local/sbin/vps-heavy-lock status)" == free ]] || fail "the lock was not given back: $(/usr/local/sbin/vps-heavy-lock status)"
# A token that matches no holder buys nothing: the deploy waits like any other.
( flock /run/vps-heavy.lock sleep 4 ) &
holder=$!
sleep 0.5
rc=0; VPS_HEAVY_LOCK_TOKEN="$(printf "%032d" 0)" run >/tmp/out.log 2>&1 || rc=$?
[[ $rc -eq 75 ]] || fail "a forged token skipped the wait (rc=$rc)"
wait "$holder"
: >/tmp/notify.log
ok "a deploy waits for the heavy-operation lock, alerts when the wait runs out, and never waits for its own holder"

# 11b. The pre-deploy checks run before compose up, with the commit. A check
#      that holds an app back: compose brings up only the other services,
#      with --no-deps so it does not touch the held one as a dependency; the
#      deploy is recorded and exits 4 after the probes and housekeeping. A
#      runner that cannot read the configuration stops the deploy before
#      compose up, and nothing is recorded.
cd /srv/work && echo prechecked >>docker-compose.yml && git commit -qam fifth && git push -q origin main && cd /
run >/tmp/out.log 2>&1 || fail "a deploy with passing checks failed: $(cat /tmp/out.log)"
head="$(git -C /opt/deploy rev-parse HEAD)"
grep -q "^precheck --commit $head$" /tmp/docker.log || fail "the pre-deploy checks were not run with the commit: $(cat /tmp/docker.log)"
grep -A99 '^precheck ' /tmp/docker.log | grep -q '^docker compose up -d --remove-orphans --wait$' || fail "compose up did not follow the checks: $(cat /tmp/docker.log)"
cd /srv/work && echo held >>docker-compose.yml && git commit -qam sixth && git push -q origin main && cd /
echo auth >/tmp/precheck-held
rc=0; run >/tmp/out.log 2>&1 || rc=$?
[[ $rc -eq 4 ]] || fail "a deploy with a held app exited $rc, not 4: $(cat /tmp/out.log)"
grep -q '^docker compose up -d --remove-orphans --wait --no-deps app$' /tmp/docker.log || fail "compose up did not bring up only the services not held back: $(cat /tmp/docker.log)"
if grep -E '^docker compose up' /tmp/docker.log | grep -qE ' auth( |$)|--wait$'; then fail "compose up touched the held service or the whole stack: $(cat /tmp/docker.log)"; fi
[[ "$(cat /var/lib/vps-deploy/last-deployed)" == "$(git -C /opt/deploy rev-parse HEAD)" ]] || fail "a deploy with a held app was not recorded"
grep -q '^probes /opt/deploy ' /tmp/docker.log || fail "the probes did not run after a held app"
grep -q 'docker image prune' /tmp/docker.log || fail "the housekeeping did not run after a held app"
grep -q 'held back: auth' /tmp/out.log || fail "the closing line does not name the held service: $(cat /tmp/out.log)"
rm -f /tmp/precheck-held
cd /srv/work && echo unreadable >>docker-compose.yml && git commit -qam seventh && git push -q origin main && cd /
before="$(cat /var/lib/vps-deploy/last-deployed)"
echo 1 >/tmp/precheck-rc
if run >/tmp/out.log 2>&1; then fail "a deploy went ahead when the checks could not read the configuration"; fi
if grep -q '^docker compose up' /tmp/docker.log; then fail "compose up ran when the checks could not read the configuration"; fi
[[ "$(cat /var/lib/vps-deploy/last-deployed)" == "$before" ]] || fail "a deploy that did not come up was recorded"
grep -q 'pre-deploy checks could not read the compose configuration' /tmp/out.log || fail "the refusal does not say why: $(cat /tmp/out.log)"
rm -f /tmp/precheck-rc
run >/tmp/out.log 2>&1 || fail "the deploy after the runner recovered failed: $(cat /tmp/out.log)"
ok "pre-deploy checks run before compose up; a held app is left out (--no-deps), recorded and reported with exit 4; an unreadable configuration stops the deploy"

# 11c. A failing hook, twice, and then a commit that repairs the hook alone:
#      the service whose mounted file changed in the first is recreated.
cd /srv/work && cp apps/x/deploy.sh /tmp/hook.good
printf '{"services":{"app":{"image":"app:1","volumes":[{"type":"bind","source":"/opt/deploy/settings.txt","target":"/s"}]}}}\n' >compose.json
echo one >settings.txt && git add -A && git commit -qm mounted && git push -q origin main && cd /
run >/tmp/out.log 2>&1 || fail "the release with a mounted file did not deploy: $(cat /tmp/out.log)"
for n in two three; do
  cd /srv/work && printf '#!/bin/bash\nexit 1\n' >apps/x/deploy.sh && echo "$n" >other.txt && echo two >settings.txt && git add -A && git commit -qm "$n" && git push -q origin main && cd /
  if run >/tmp/out.log 2>&1; then fail "a failing hook did not stop the deploy"; fi
done
cd /srv/work && cp /tmp/hook.good apps/x/deploy.sh && git add -A && git commit -qm repaired && git push -q origin main && cd /
run >/tmp/out.log 2>&1 || fail "the deploy after two stopped ones failed: $(cat /tmp/out.log)"
grep -q '^docker compose up -d --remove-orphans --wait --force-recreate app$' /tmp/docker.log || fail "a file changed in a stopped deploy did not recreate its service: $(cat /tmp/docker.log)"
# 11d. A stopped deploy, or two, whose change the next commit takes back. The
#      container may have been restarted in between, so it is recreated. A
#      mounted link whose target changed counts as well.
stop_with() {  # stop_with WORD: a deploy that its hook stops
  cd /srv/work && printf '#!/bin/bash\nexit 1\n' >apps/x/deploy.sh && echo "$1" >settings.txt && git add -A && git commit -qm "stop $1" && git push -q origin main && cd /
  if run >/tmp/out.log 2>&1; then fail "a failing hook did not stop the deploy"; fi
}
repair_with() {
  cd /srv/work && cp /tmp/hook.good apps/x/deploy.sh && echo "$1" >settings.txt && git add -A && git commit -qm "repair $1" && git push -q origin main && cd /
  run >/tmp/out.log 2>&1 || fail "the deploy after a stopped one failed: $(cat /tmp/out.log)"
}
recreated() { grep -q '^docker compose up -d --remove-orphans --wait --force-recreate app$' /tmp/docker.log; }
stop_with six; repair_with two
recreated || fail "a change that the next commit took back did not recreate its service: $(cat /tmp/docker.log)"
stop_with six; stop_with two; repair_with two
recreated || fail "a change that a second stopped deploy took back did not recreate its service: $(cat /tmp/docker.log)"
cd /srv/work && echo note >note.txt && git add -A && git commit -qm note && git push -q origin main && cd /
run >/tmp/out.log 2>&1 || fail "a deploy that changes no mounted file failed: $(cat /tmp/out.log)"
if recreated; then fail "a service whose mounted files did not change was recreated"; fi
cd /srv/work && sed -i 's/settings.txt/link/' compose.json && ln -s settings.txt link && git add -A && git commit -qm link && git push -q origin main && cd /
run >/tmp/out.log 2>&1 || fail "the release with a mounted link did not deploy: $(cat /tmp/out.log)"
ln -sfn note.txt /srv/work/link; stop_with two; ln -sfn settings.txt /srv/work/link; repair_with two
recreated || fail "a mounted link that was moved and moved back did not recreate its service: $(cat /tmp/docker.log)"
cd /srv/work && git rm -q note.txt link && git commit -qm "no link" && cd /
cd /srv/work && git rm -q compose.json settings.txt other.txt && git commit -qm "no mounts" && git push -q origin main && cd /
run >/tmp/out.log 2>&1 || fail "the deploy without mounts failed: $(cat /tmp/out.log)"
ok "a deploy after stopped ones compares with the last one that completed"

# App declarations. Two kit apps (notes, with a deploy hook and an egress
# marker, and board), a third-party Caddy, and a server set up for personal
# information. label APP DECLARATION writes what docker image inspect prints
# for the app's image; decl NAME [FIELD=JSON...] prints a declaration.
NOTES_REF="ghcr.io/example-org/notes:main@sha256:$(printf 'a%.0s' $(seq 64))"
BOARD_REF="ghcr.io/example-org/board:main@sha256:$(printf 'b%.0s' $(seq 64))"
decl() {
  python3 -c '
import json, sys
d = {"card_pages": [], "card_roles": [], "data_class": "personal", "hard_unconfirmed": [], "members": [], "name": sys.argv[1],
     "network": [], "outbound": [], "public": [], "roles": [], "schema": 1, "smtp": "", "webhooks": []}
for kv in sys.argv[2:]:
    k, v = kv.split("=", 1)
    d[k] = json.loads(v)
print(json.dumps(d, separators=(",", ":")))
' "$@"
}
label() { python3 -c 'import json,sys; print(json.dumps({"org.vps-app-kit.declaration": sys.argv[1]}))' "$2" >"/tmp/labels/$1"; }
declaration_apps() {  # declaration_apps DIR: the two apps and the server's settings in a work tree
  mkdir -p "$1/apps/notes" "$1/apps/board" "$1/ansible"
  printf 'services:\n  notes:\n    image: %s\n' "$NOTES_REF" >"$1/apps/notes/docker-compose.yml"
  printf '# scaffold-egress: api.example.org -- looks up drug names\nnotes.example.org {\n\trespond 200\n}\n' >"$1/apps/notes/notes.caddy"
  printf '#!/bin/bash\necho notes-hook-ran >>/tmp/hook.log\n' >"$1/apps/notes/deploy.sh" && chmod +x "$1/apps/notes/deploy.sh"
  printf 'services:\n  board:\n    image: %s\n' "$BOARD_REF" >"$1/apps/board/docker-compose.yml"
  printf 'board.example.org {\n\trespond 200\n}\n' >"$1/apps/board/board.caddy"
  printf 'all:\n  hosts:\n    prod:\n      provision_data_class: personal\n' >"$1/ansible/inventory.yml"
  printf 'first_party_owners: example-org\n' >"$1/.scaffold-server.yml"
  printf '{"services":{"caddy":{"image":"caddy:2@sha256:%s"},"notes":{"image":"%s"},"board":{"image":"%s"}}}\n' \
    "$(printf 'c%.0s' $(seq 64))" "$NOTES_REF" "$BOARD_REF" >"$1/compose.json"
  printf 'caddy\nnotes\nboard\n' >"$1/services.txt"
}

# 10b. Checkout mode: the check runs from the checkout's own scaffold after
#      the pull. An image that declares health information on a personal
#      server is held back: its hook is skipped, compose up names only the
#      other services, and one alert names the app. The rest deploys.
mkdir -p /srv/scaffold-src/scripts/server && cp /checker/check-app-declarations.py /srv/scaffold-src/scripts/server/
(cd /srv/scaffold-src && git add . && git commit -qm checker)
declaration_apps /srv/work
(cd /srv/work/scaffold && git pull -q origin main)
(cd /srv/work && git add -A && git commit -qm "declaration apps" && git push -q origin main)
label notes "$(decl notes data_class='"health"')"
label board "$(decl board)"
: >/tmp/notify.log
run >/tmp/out.log 2>&1 || fail "a deploy with one held image failed: $(cat /tmp/out.log)"
grep -q 'refused: notes: The new image declares health information' /tmp/out.log || fail "the refusal is not in the deploy log: $(cat /tmp/out.log)"
grep -q 'docker compose up -d --remove-orphans --wait --no-deps caddy board$' /tmp/docker.log || fail "compose up did not leave out the held service: $(cat /tmp/docker.log)"
if grep 'docker compose up' /tmp/docker.log | grep -qw notes; then fail "compose up named the held service"; fi
if grep -q notes-hook-ran /tmp/hook.log; then fail "the held app's hook ran"; fi
grep -q '^hook-ran$' /tmp/hook.log || fail "the other app's hook did not run"
# (The scaffold moved too, so a host play is also due; that alert is not this one.)
[[ "$(grep -c '^notify: Deploy' /tmp/notify.log)" == 1 ]] || fail "expected one deploy alert: $(cat /tmp/notify.log)"
grep -q '^notify: Deploy did not update notes$' /tmp/notify.log || fail "the alert does not name the app: $(cat /tmp/notify.log)"
[[ "$(cat /var/lib/vps-deploy/last-deployed)" == "$(git -C /opt/deploy rev-parse HEAD)" ]] || fail "the deploy was not recorded"
ok "checkout mode: an image that declares more than the server allows is held back, and the rest deploys"
: >/tmp/notify.log
# The stack's compose configuration goes back to the stub's default ("app",
# with images.txt and migration.txt) for the rollback scenarios; scenario 19
# writes the declaration apps' configuration again.
(cd /srv/work && git rm -q compose.json services.txt && git commit -qm "default compose config" && git push -q origin main)

# ---------------------------------------------------------------------------
# The release tree (docs/15): the same template rendered with
# deploy_release_tree, against a stub vps-release that keeps the switch
# history, the hold and the releases the way the real one does, exported from
# a root mirror of the origin. What is under test is the wrapper's handling of
# a failed acceptance probe: an automatic rollback when no image or hook
# changed, and the alert's reason when it does not roll back.
python3 - <<'PY'
import jinja2
env = jinja2.Environment()
env.filters["bool"] = lambda v: v if isinstance(v, bool) else str(v).lower() in ("true", "1", "yes")
src = open("/t/templates/vps-deploy.j2").read()
out = env.from_string(src).render(deploy_release_tree=True, deploy_verify_signature=False, deploy_user="deploy", deploy_branch="main", deploy_heavy_lock_wait_sec=2)
open("/usr/local/sbin/vps-deploy", "w").write(out)
PY
cat >/usr/local/sbin/vps-release <<'EOF'
#!/bin/bash
set -euo pipefail
echo "vps-release $*" >>/tmp/docker.log
STATE=/var/lib/vps-deploy; R=/opt/deploy-releases; H=$STATE/history
case "$1" in
  current) if [[ -L /opt/deploy ]]; then sed -n 's/^commit=//p' /opt/deploy/.release; else echo none; fi ;;
  prepare)
    [[ -d $STATE/repo.git ]] || git init -q --bare $STATE/repo.git
    git --git-dir=$STATE/repo.git fetch -q /srv/origin.git +refs/heads/main:refs/remotes/origin/main
    c="$(git --git-dir=$STATE/repo.git rev-parse refs/remotes/origin/main)"; d="$R/$c"
    if [[ ! -f "$d/.release" ]]; then
      mkdir -p "$d"; git --git-dir=$STATE/repo.git archive "$c" | tar -x -C "$d"
      # The real export includes the scaffold submodule; this one carries
      # only the declaration check, and only once a test asks for it.
      if [[ -e /tmp/with-caddy-budget ]]; then
        mkdir -p "$d/scaffold/docker" && touch "$d/scaffold/docker/caddy.host.yml"
      fi
      if [[ -e /tmp/with-checker ]]; then
        mkdir -p "$d/scaffold/scripts/server" && cp /checker/check-app-declarations.py "$d/scaffold/scripts/server/"
      fi
      printf 'commit=%s\nscaffold=%s\nexported=now\n' "$c" "$(cat /tmp/next-scaffold 2>/dev/null || echo none)" >"$d/.release"
      # The release's own egress verifier: the scenario's, or else one that
      # passes, because the stack gate refuses a scaffold without one.
      mkdir -p "$d/scaffold/docker"
      if [[ -f /tmp/egress-verifier ]]; then cp /tmp/egress-verifier "$d/scaffold/docker/render-egress.py"
      else printf 'import sys\nsys.stdin.read()\n' >"$d/scaffold/docker/render-egress.py"; fi
      if [[ -f /tmp/sync-check ]]; then mkdir -p "$d/scaffold/scripts/server" && cp /tmp/sync-check "$d/scaffold/scripts/server/check-generated-sync.sh"; fi
      if [[ -f /tmp/uid-verifier ]]; then mkdir -p "$d/scaffold/docker" && cp /tmp/uid-verifier "$d/scaffold/docker/render-app-uids.py"; fi
    fi
    echo "$d" ;;
  switch) if [[ -e /tmp/switch-fail && "$2" == "$(cat /tmp/switch-fail)" ]]; then exit 1; fi
    last="$(cat $STATE/last-deployed 2>/dev/null || true)"; [[ -n "$last" ]] && echo "$last" >>"$STATE/ran"
    ln -sfn "$2" /opt/.deploy-link && mv -T /opt/.deploy-link /opt/deploy; echo "now $2" >>"$H" ;;
  # Like the real one: only a release that has come up here (recorded by ran)
  # is one to go back to.
  previous) cur="$(readlink -f /opt/deploy)"; tac "$H" | while read -r _ d; do if [[ "$d" != "$cur" ]] && { [[ ! -f $STATE/ran ]] || grep -qxF "$(basename "$d")" $STATE/ran; }; then echo "$d"; break; fi; done; true ;;
  # (the real switch enters the commit in last-deployed, which has come up, as ran)
  hold) printf '%s\n' "$2" "${3:-}" >"$STATE/hold" ;;
  held) sed -n 1p "$STATE/hold" 2>/dev/null || true ;;
  held-why) sed -n 2p "$STATE/hold" 2>/dev/null || true ;;
  unhold) rm -f "$STATE/hold" ;;
  recheck|prune|backup-set) ;;
  scaffold-behind) echo 0 ;;
  *) echo "stub: $*" >&2; exit 2 ;;
esac
EOF
chmod 0750 /usr/local/sbin/vps-deploy /usr/local/sbin/vps-release
mkdir -p /etc/vps-scaffold
printf 'REPO_URL=https://github.com/example/server\nBRANCH=main\nKEEP=3\nVERIFY_SIGNATURE=0\nPROBE_ROLLBACK=1\n' >/etc/vps-scaffold/release.env
rm -rf /opt/deploy /var/lib/vps-deploy/last-deployed /var/lib/vps-deploy/ran
live() { sed -n 's/^commit=//p' /opt/deploy/.release; }
tip() { git -C /srv/work rev-parse HEAD; }
commit() { ( cd /srv/work && git add -A && git commit -qm "$1" && git push -q origin main ); }

# 11. A release deploys with its probes passing: no hold, the commit recorded.
echo base >>/srv/work/docker-compose.yml && commit "rt-base"
# Recovery must leave the first switch and every app start to the real deploy.
touch /etc/vps-scaffold/restore-isolated
run --prepare-restore >/tmp/out.log 2>&1 || fail "could not prepare storage: $(cat /tmp/out.log)"
[[ $(readlink /var/lib/vps-deploy/restore-release) == "/opt/deploy-releases/$(tip)" ]] || fail "wrong restore release"
[[ ! -L /opt/deploy && ! -e /var/lib/vps-deploy/last-deployed && ! -s /tmp/hook.log ]] || fail "premature deploy"
steps="$(grep -E '^(vps-release (backup-set|switch) |precheck |docker compose (create|up|start|run)( |$))' /tmp/docker.log)"
[[ "$steps" == "vps-release backup-set /opt/deploy-releases/$(tip)"$'\n'"docker compose create --no-build" ]] || fail "unexpected recovery steps: $steps"
rm -f /etc/vps-scaffold/restore-isolated
run >/tmp/out.log 2>&1 || fail "the first release deploy failed: $(cat /tmp/out.log)"
base="$(tip)"
[[ -L /opt/deploy && "$(live)" == "$base" ]] || fail "/opt/deploy is not the first release"
[[ "$(cat /var/lib/vps-deploy/last-deployed)" == "$base" ]] || fail "the first release was not recorded"
[[ -z "$(/usr/local/sbin/vps-release held)" ]] || fail "a passing deploy left a hold"
[[ ! -s /tmp/notify.log ]] || fail "a passing deploy notified: $(cat /tmp/notify.log)"
if grep -q '^stale-mounts' /tmp/docker.log; then fail "the first switch compared containers that did not come from a release"; fi
grep -q "^precheck --commit $base --all-due$" /tmp/docker.log || fail "the first switch did not make every check due: $(cat /tmp/docker.log)"
order="$(grep -n "^vps-release \(backup-set\|switch\) /opt/deploy-releases/$base" /tmp/docker.log | cut -d' ' -f2 | tr '\n' ' ')"
[[ "$order" == "backup-set switch " ]] || fail "the backup set was not installed just before the switch: $order"
ok "a release whose probes pass is live, recorded and not held"

# 12. Probes fail, no image or hook changed (the unchanged hook still ran, as
#     hooks do on every deploy): the wrapper rolls back to the previous release,
#     re-probes it, records it, holds the failed commit and sends one alert
#     that names the host, the rollback and the unhold command.
: >/tmp/notify.log
printf 'MemTotal: 978944 kB\n' >/tmp/caddy-meminfo
touch /tmp/with-caddy-budget
: >/tmp/caddy-budget.log
echo bad >>/srv/work/docker-compose.yml && commit "rt-bad"
bad="$(tip)"; echo "$bad" >/tmp/probes-fail
if run >/tmp/out.log 2>&1; then fail "a rolled-back deploy exited 0: $(cat /tmp/out.log)"; fi
grep -q hook-ran /tmp/hook.log || fail "the unchanged hook did not run: $(cat /tmp/out.log)"
[[ "$(live)" == "$base" ]] || fail "/opt/deploy was not switched back to the previous release: $(cat /tmp/out.log)"
[[ "$(/usr/local/sbin/vps-release held)" == "$bad" ]] || fail "the failed commit is not held"
[[ "$(cat /var/lib/vps-deploy/last-deployed)" == "$base" ]] || fail "last-deployed does not name the release that is live again"
for operation in pull up; do
  grep -qx "/opt/deploy-releases/$bad $operation 382m" /tmp/caddy-budget.log || fail "new release $operation missed its host budget"
done
grep -qx "/opt/deploy-releases/$base up base" /tmp/caddy-budget.log || fail "rollback reused the failed release's budget"
rm -f /tmp/with-caddy-budget
: >/tmp/caddy-meminfo
grep -q "^vps-release switch /opt/deploy-releases/$base$" /tmp/docker.log || fail "the switch back did not happen: $(cat /tmp/docker.log)"
back="$(grep -n "^vps-release switch /opt/deploy-releases/$base$" /tmp/docker.log | tail -1 | cut -d: -f1)"
set_at="$(grep -n "^vps-release backup-set /opt/deploy-releases/$base" /tmp/docker.log | tail -1 | cut -d: -f1)"
[[ -n "$set_at" && "$set_at" -gt "$back" ]] || fail "the rollback did not install the previous release's backup set after switching back: $(cat /tmp/docker.log)"
[[ "$(grep -c '^probes /opt/deploy ' /tmp/docker.log)" == 2 ]] || fail "the previous release was not probed again: $(cat /tmp/docker.log)"
grep -q 'probes /opt/deploy notify= outcome=$' /tmp/docker.log || fail "the probes were not told to stay quiet: $(cat /tmp/docker.log)"
[[ "$(grep -c '^notify: ' /tmp/notify.log)" == 1 ]] || fail "expected exactly one alert: $(cat /tmp/notify.log)"
grep -q "^notify: Deploy probes failed: rolled back to ${base:0:7}$" /tmp/notify.log || fail "the alert title is wrong: $(cat /tmp/notify.log)"
grep -q '^app.example.org$' /tmp/notify.log || fail "the alert does not name the failing host"
grep -q "The previous release ${base:0:7} is live again and its probes passed." /tmp/notify.log || fail "the alert does not say the previous release is live again"
grep -q 'run sudo vps-release unhold' /tmp/notify.log || fail "the alert does not say how to resume automatic deploys"
grep -q 'previous release is live again' /tmp/out.log || fail "the closing line does not report the rollback: $(cat /tmp/out.log)"
grep -q 'docker image prune' /tmp/docker.log || fail "the housekeeping did not run after the rollback"
ok "probes fail with no image or hook changed: rolled back, re-probed, recorded, held, backup set restored and announced once"

# 13. The hold is honoured: --auto on the held commit exits 3 and changes
#     nothing; a new commit clears it and passes the rewind guard.
rc=0; run --auto >/tmp/out.log 2>&1 || rc=$?
[[ "$rc" != 0 ]] || fail "--auto deployed the held commit"
[[ "$rc" == 3 ]] || fail "--auto on the held commit exited $rc, expected 3: $(cat /tmp/out.log)"
[[ "$(live)" == "$base" ]] || fail "--auto moved /opt/deploy while the commit was held"
grep -q 'is held after a rollback or a failed check; not deploying it' /tmp/out.log || fail "the log does not say why the commit is held: $(cat /tmp/out.log)"
ok "--auto skips the held commit"

# 14. Probes fail on a deploy that changed an image whose service does not
#     declare whether its data stays readable: going back could harm the
#     data, so the deploy stays live, the commit is held, and the alert says
#     why and how to declare it.
: >/tmp/notify.log
echo app:2 >/srv/work/images.txt && commit "rt-image"
imaged="$(tip)"; echo "$imaged" >/tmp/probes-fail
if run >/tmp/out.log 2>&1; then fail "a failed probe exited 0"; fi
[[ "$(live)" == "$imaged" ]] || fail "an undeclared image change was rolled back"
[[ "$(/usr/local/sbin/vps-release held)" == "$imaged" ]] || fail "the live, failing commit is not held"
[[ "$(cat /var/lib/vps-deploy/last-deployed)" == "$imaged" ]] || fail "the live deploy was not recorded"
grep -q 'outcome=The deploy is live and has not been rolled back, because it changed the image of app, which does not declare whether its data stays readable' /tmp/docker.log || fail "the alert does not give the missing declaration as the reason: $(cat /tmp/docker.log)"
grep -q 'declare vps-scaffold.deploy.migration: none (or compatible)' /tmp/docker.log || fail "the alert does not say how to declare it: $(cat /tmp/docker.log)"
[[ ! -s /tmp/notify.log ]] || fail "the wrapper sent an alert of its own as well as the probes': $(cat /tmp/notify.log)"
ok "probes fail after an undeclared image change: live, held, and the alert says why and how to declare"

# 14a. The same with the migration declared incompatible: live, held, and the
#      alert names the declaration.
echo app:3 >/srv/work/images.txt && echo incompatible >/srv/work/migration.txt && commit "rt-incompatible"
incompat="$(tip)"; echo "$incompat" >/tmp/probes-fail
if run >/tmp/out.log 2>&1; then fail "a failed probe exited 0"; fi
[[ "$(live)" == "$incompat" && "$(/usr/local/sbin/vps-release held)" == "$incompat" ]] || fail "an incompatible migration was rolled back or not held"
grep -q 'which declares an incompatible migration' /tmp/docker.log || fail "the alert does not name the incompatible migration: $(cat /tmp/docker.log)"
ok "probes fail after an image change declared incompatible: live, held, and the alert says why"

# 14b. With the migration declared none, the failed image change is rolled
#      back: the previous image serves again, the commit is held, one alert.
echo app:4 >/srv/work/images.txt && echo none >/srv/work/migration.txt && commit "rt-none-base"
echo -n >/tmp/probes-fail && rm -f /tmp/probes-fail
run >/tmp/out.log 2>&1 || fail "the declared base did not deploy: $(cat /tmp/out.log)"
nonebase="$(tip)"
: >/tmp/notify.log
echo app:5 >/srv/work/images.txt && commit "rt-none"
nonebad="$(tip)"; echo "$nonebad" >/tmp/probes-fail
if run >/tmp/out.log 2>&1; then fail "a rolled-back deploy exited 0"; fi
[[ "$(live)" == "$nonebase" ]] || fail "a declared-safe image change was not rolled back: $(cat /tmp/out.log)"
[[ "$(/usr/local/sbin/vps-release held)" == "$nonebad" ]] || fail "the failed commit is not held"
grep -q "^notify: Deploy probes failed: rolled back to ${nonebase:0:7}$" /tmp/notify.log || fail "the rollback alert is missing: $(cat /tmp/notify.log)"
grep -q 'every service whose image changed declares that the previous version can read its data' /tmp/notify.log || fail "the rollback alert does not say why it was safe: $(cat /tmp/notify.log)"
[[ "$(grep -c '^notify: ' /tmp/notify.log)" == 1 ]] || fail "expected exactly one alert: $(cat /tmp/notify.log)"
rm -f /tmp/probes-fail
ok "probes fail after an image change declared none: rolled back, held, one alert"

# 14b. The same for a deploy that changed a hook.
printf '#!/bin/bash\necho hook-ran >>/tmp/hook.log\necho changed >/dev/null\n' >/srv/work/apps/x/deploy.sh
commit "rt-hook"
hooked="$(tip)"; echo "$hooked" >/tmp/probes-fail
if run >/tmp/out.log 2>&1; then fail "a failed probe exited 0"; fi
[[ "$(live)" == "$hooked" ]] || fail "a deploy that changed a hook was rolled back"
[[ "$(/usr/local/sbin/vps-release held)" == "$hooked" ]] || fail "a live deploy that changed a hook is not held"
grep -q 'outcome=The deploy is live and has not been rolled back, because it changed an app deploy hook (apps/x/deploy.sh)' /tmp/docker.log || fail "the alert does not give the hook as the reason: $(cat /tmp/docker.log)"
ok "probes fail after a hook changed: live, held, and the alert says why"

# 15. Probes fail with automatic rollback switched off: no rollback, and the
#     alert says so.
sed -i 's/^PROBE_ROLLBACK=.*/PROBE_ROLLBACK=0/' /etc/vps-scaffold/release.env
echo off >>/srv/work/docker-compose.yml && commit "rt-off"
off="$(tip)"; echo "$off" >/tmp/probes-fail
if run >/tmp/out.log 2>&1; then fail "a failed probe exited 0"; fi
[[ "$(live)" == "$off" ]] || fail "a deploy was rolled back with deploy_probe_rollback off"
[[ -z "$(/usr/local/sbin/vps-release held)" ]] || fail "a hold was set with rollback off"
grep -q 'outcome=The deploy is live and has not been rolled back, because automatic rollback is switched off on this server (deploy_probe_rollback: false)' /tmp/docker.log || fail "the alert does not give the setting as the reason: $(cat /tmp/docker.log)"
sed -i 's/^PROBE_ROLLBACK=.*/PROBE_ROLLBACK=1/' /etc/vps-scaffold/release.env
ok "probes fail with rollback switched off: not rolled back, and the alert says why"

# 15b. A redeploy of the commit already live is not rolled back: the cause is
#      not a change this run made, and the previous release is older still.
if run >/tmp/out.log 2>&1; then fail "a failed probe exited 0"; fi
[[ "$(live)" == "$off" ]] || fail "a redeploy of the live commit was rolled back"
[[ -z "$(/usr/local/sbin/vps-release held)" ]] || fail "a redeploy set a hold"
grep -q 'outcome=The deploy is live and has not been rolled back, because this run redeployed the commit that was already live' /tmp/docker.log || fail "the alert does not give the redeploy as the reason: $(cat /tmp/docker.log)"
ok "a redeploy of the live commit whose probes fail stays, and the alert says why"

# 16. A hand-run --rollback whose probes fail is not rolled back again.
: >/tmp/notify.log
echo "$hooked" >/tmp/probes-fail
if run --rollback >/tmp/out.log 2>&1; then fail "a rollback with failing probes exited 0"; fi
[[ "$(live)" == "$hooked" ]] || fail "--rollback did not switch to the previous release: $(cat /tmp/out.log)"
[[ "$(/usr/local/sbin/vps-release held)" == "$off" ]] || fail "--rollback did not hold the commit rolled back from"
grep -q 'outcome=The release is live and has not been rolled back again, because this deploy was itself a rollback.' /tmp/docker.log || fail "a rollback's failed probes were not explained: $(cat /tmp/docker.log)"
grep -q "^notify: Rolled back to ${hooked:0:7}$" /tmp/notify.log || fail "the rollback was not announced: $(cat /tmp/notify.log)"
ok "a rollback whose probes fail stays, with the reason in the alert"

# 17. The switch back fails: the probes were silenced, so the wrapper must
#     alert itself and say that the failed commit is still live.
: >/tmp/notify.log
echo nosw >>/srv/work/docker-compose.yml && commit "rt-noswitch"
nosw="$(tip)"; echo "$nosw" >/tmp/probes-fail; echo "/opt/deploy-releases/$hooked" >/tmp/switch-fail
if run >/tmp/out.log 2>&1; then fail "a failed switch back exited 0"; fi
rm -f /tmp/switch-fail /tmp/probes-fail
[[ "$(live)" == "$nosw" ]] || fail "/opt/deploy moved although the switch failed"
grep -q '^notify: Deploy probes failed and the rollback did not start$' /tmp/notify.log || fail "a failed switch back was not announced: $(cat /tmp/notify.log)"
ok "a switch back that fails is announced, with the deploy live"

# 17a. The health wait fails (compose up never reports the containers healthy)
#      on a deploy that changed no hook and no image: the same rule as a failed
#      probe. The previous release is switched back to and brought up, the
#      failed commit is held, the exit status is 7, and one alert says what
#      was rolled back and why.
rm -f /tmp/probes-fail /tmp/switch-fail
echo gd >>/srv/work/docker-compose.yml && commit "w-good"
run >/tmp/out.log 2>&1 || fail "the good deploy failed: $(cat /tmp/out.log)"
gd="$(tip)"
: >/tmp/notify.log
echo wait >>/srv/work/docker-compose.yml && commit "w-wait"
wbad="$(tip)"; echo "$wbad" >/tmp/up-fail; echo "app-1: Restarting (1) 3 seconds ago" >/tmp/ps.txt
rc=0; run >/tmp/out.log 2>&1 || rc=$?
rm -f /tmp/up-fail /tmp/ps.txt
[[ "$rc" == 7 ]] || fail "a deploy rolled back after a failed health wait exited $rc, not 7: $(cat /tmp/out.log)"
[[ "$(live)" == "$gd" ]] || fail "/opt/deploy is not the previous release after a failed health wait: $(cat /tmp/out.log)"
[[ "$(/usr/local/sbin/vps-release held)" == "$wbad" ]] || fail "the commit whose health wait failed is not held"
[[ "$(cat /var/lib/vps-deploy/last-deployed)" == "$gd" ]] || fail "last-deployed does not name the release that is live again"
[[ "$(grep -c '^notify: ' /tmp/notify.log)" == 1 ]] || fail "expected exactly one alert: $(cat /tmp/notify.log)"
grep -q "^notify: Deploy did not become healthy: rolled back to ${gd:0:7}$" /tmp/notify.log || fail "the alert title is wrong: $(cat /tmp/notify.log)"
grep -q 'app-1: Restarting' /tmp/notify.log || fail "the alert does not list the containers that are not running: $(cat /tmp/notify.log)"
grep -q 'run sudo vps-release unhold' /tmp/notify.log || fail "the alert does not say how to resume"
grep -q '^systemd-run ' /tmp/docker.log && fail "a rolled-back deploy started the post-deploy watch"
ok "the health wait fails with nothing irreversible changed: rolled back, held, exit 7 and one alert"

# 17b. The health wait fails on a deploy that changed an image whose service
#      declares nothing: no rollback (the data may not be readable by the
#      previous version), the commit is held, and the one alert says why.
: >/tmp/notify.log
rm -f /srv/work/migration.txt; echo app:6 >/srv/work/images.txt && commit "w-undeclared"
wund="$(tip)"; echo "$wund" >/tmp/up-fail
rc=0; run >/tmp/out.log 2>&1 || rc=$?
rm -f /tmp/up-fail
[[ "$rc" == 8 ]] || fail "a health wait that failed and was not rolled back exited $rc, not 8 (already announced): $(cat /tmp/out.log)"
[[ "$(live)" == "$wund" && "$(/usr/local/sbin/vps-release held)" == "$wund" ]] || fail "the undeclared image change was rolled back, or not held"
[[ "$(grep -c '^notify: ' /tmp/notify.log)" == 1 ]] || fail "expected exactly one alert: $(cat /tmp/notify.log)"
grep -q '^notify: Deploy did not become healthy and was not rolled back$' /tmp/notify.log || fail "the alert title is wrong: $(cat /tmp/notify.log)"
grep -q 'does not declare whether its data stays readable' /tmp/notify.log || fail "the alert does not give the reason: $(cat /tmp/notify.log)"
ok "the health wait fails after an undeclared image change: live, held, and the one alert says why"

# 17c. Never roll back to a release the server has not run. The release above
#      was switched to but never came up, so a deploy after it that fails its
#      probes goes back to the release before it, not to it.
: >/tmp/notify.log
echo none >/srv/work/migration.txt; echo app:7 >/srv/work/images.txt && commit "w-after"
wafter="$(tip)"; echo "$wafter" >/tmp/probes-fail
rc=0; run >/tmp/out.log 2>&1 || rc=$?
rm -f /tmp/probes-fail
[[ "$rc" == 7 ]] || fail "the rollback past a release that never ran exited $rc: $(cat /tmp/out.log)"
[[ "$(live)" == "$gd" ]] || fail "the rollback went to ${live:-?}, not past the release that never ran: $(cat /tmp/out.log)"
grep -qxF "$wund" /var/lib/vps-deploy/ran && fail "a release whose health wait failed was recorded as having run"
grep -qxF "$gd" /var/lib/vps-deploy/ran || fail "the release that came up was not recorded as having run"
ok "a rollback skips a release that never came up and returns to the last one that did"

# 17d. The post-deploy watch. A deploy that passes starts it; a check that
#      finds the release healthy does nothing.
: >/tmp/notify.log
echo late >>/srv/work/docker-compose.yml && commit "w-late"
late="$(tip)"
run >/tmp/out.log 2>&1 || fail "the deploy before the watch failed: $(cat /tmp/out.log)"
grep -q "^systemd-run --quiet --collect --unit=vps-deploy-watch .* /usr/local/sbin/vps-deploy-watch $late$" /tmp/docker.log || fail "a passing deploy did not start the watch: $(cat /tmp/docker.log)"
/usr/local/sbin/vps-deploy --watch="$late" >/tmp/out.log 2>&1 || fail "a healthy watch check failed: $(cat /tmp/out.log)"
[[ "$(live)" == "$late" && ! -s /tmp/notify.log ]] || fail "a healthy watch check changed something: $(cat /tmp/notify.log)"
ok "a deploy that passes starts the post-deploy watch, and a healthy check does nothing"

# 17e. A late failure: the release passed its probes, then a probe fails. The
#      watch rolls back by the same rule, holds the commit, and sends one alert.
echo "$late" >/tmp/probes-fail
: >/tmp/docker.log
VPS_DEPLOY_WATCH_STEPS="0 0 0" /usr/local/sbin/vps-deploy-watch "$late" >/tmp/out.log 2>&1 || fail "the watch failed: $(cat /tmp/out.log)"
rm -f /tmp/probes-fail
[[ "$(live)" == "$gd" ]] || fail "the watch did not roll back to the previous release: $(cat /tmp/out.log)"
[[ "$(/usr/local/sbin/vps-release held)" == "$late" ]] || fail "the watch did not hold the commit"
[[ "$(cat /var/lib/vps-deploy/last-deployed)" == "$gd" ]] || fail "the watch's rollback was not recorded"
[[ "$(grep -c '^notify: ' /tmp/notify.log)" == 1 ]] || fail "expected exactly one alert: $(cat /tmp/notify.log)"
grep -q "^notify: Deploy failed after going live: rolled back to ${gd:0:7}$" /tmp/notify.log || fail "the watch's alert title is wrong: $(cat /tmp/notify.log)"
grep -q '^app.example.org$' /tmp/notify.log || fail "the watch's alert does not name the failing host"
[[ "$(grep -c '^probes /opt/deploy ' /tmp/docker.log)" == 2 ]] || fail "the watch did not stop after rolling back (probes: $(grep -c '^probes' /tmp/docker.log))"
ok "the watch catches a probe that fails after the deploy: rolled back, held, one alert, and the watch stops"

# 17f. A late failure that the probes do not see: a container that is
#      restarting. The same rollback.
: >/tmp/notify.log
echo late2 >>/srv/work/docker-compose.yml && commit "w-late2"
late2="$(tip)"
run >/tmp/out.log 2>&1 || fail "the deploy before the second watch failed: $(cat /tmp/out.log)"
echo "app-1: Restarting (1) 2 seconds ago" >/tmp/ps.txt
VPS_DEPLOY_WATCH_STEPS="0" /usr/local/sbin/vps-deploy-watch "$late2" >/tmp/out.log 2>&1 || fail "the watch failed: $(cat /tmp/out.log)"
rm -f /tmp/ps.txt
[[ "$(live)" == "$gd" && "$(/usr/local/sbin/vps-release held)" == "$late2" ]] || fail "a restarting container did not roll the deploy back"
grep -q 'These containers are restarting, unhealthy or have restarted since the deploy' /tmp/notify.log || fail "the alert does not name the restarting container: $(cat /tmp/notify.log)"
ok "the watch catches a restarting container: rolled back and held"

# 17f2. A container that crashes and is restarted spends most of its time Up,
#       so the watch also counts restarts, but only those since the deploy: a
#       container this deploy did not touch, restarted before it, does not count.
: >/tmp/notify.log
echo late3 >>/srv/work/docker-compose.yml && commit "w-late3"
late3="$(tip)"
echo "abc app-1 3" >/tmp/inspect.txt
run >/tmp/out.log 2>&1 || fail "the deploy before the third watch failed: $(cat /tmp/out.log)"
/usr/local/sbin/vps-deploy --watch="$late3" >/tmp/out.log 2>&1 || fail "the watch rolled back for a restart that came before the deploy: $(cat /tmp/out.log)"
[[ "$(live)" == "$late3" && ! -s /tmp/notify.log ]] || fail "a container restarted before the deploy tripped the watch: $(cat /tmp/notify.log)"
echo "abc app-1 5" >/tmp/inspect.txt
VPS_DEPLOY_WATCH_STEPS="0" /usr/local/sbin/vps-deploy-watch "$late3" >/tmp/out.log 2>&1 || fail "the watch failed: $(cat /tmp/out.log)"
rm -f /tmp/inspect.txt
[[ "$(live)" == "$gd" && "$(/usr/local/sbin/vps-release held)" == "$late3" ]] || fail "a container that restarted after the deploy did not roll it back"
grep -q 'app-1: restarted 2 time(s) since the deploy' /tmp/notify.log || fail "the alert does not name the new restarts: $(cat /tmp/notify.log)"
ok "the watch counts restarts since the deploy only: an earlier restart is ignored, a later one rolls back"

# 17f3. The watch gives up quietly when the lock stays busy, and stands down
#       for a release that has been live far longer than the watch's ten minutes.
: >/tmp/notify.log
echo late4 >>/srv/work/docker-compose.yml && commit "w-late4"
late4="$(tip)"; run >/tmp/out.log 2>&1 || fail "the deploy before the lock check failed: $(cat /tmp/out.log)"
echo "$late4" >/tmp/probes-fail
( flock /run/vps-heavy.lock sleep 6 ) & sleep 0.5
rc=0; VPS_DEPLOY_WATCH_LOCK_WAIT=1 /usr/local/sbin/vps-deploy --watch="$late4" >/tmp/out.log 2>&1 || rc=$?
wait
[[ "$rc" == 75 && "$(live)" == "$late4" && ! -s /tmp/notify.log ]] || fail "a watch behind a busy lock did not give up quietly (rc=$rc): $(cat /tmp/notify.log)"
touch -d '3 hours ago' /var/lib/vps-deploy/last-deployed
rc=0; /usr/local/sbin/vps-deploy --watch="$late4" >/tmp/out.log 2>&1 || rc=$?
rm -f /tmp/probes-fail
[[ "$rc" == 3 ]] || fail "a stale watch exited $rc, not 3: $(cat /tmp/out.log)"
[[ "$(live)" == "$late4" && ! -s /tmp/notify.log ]] || fail "a watch long after its time acted: $(cat /tmp/out.log)"
grep -q 'stands down' /tmp/out.log || fail "the late watch did not say it stood down"
touch /var/lib/vps-deploy/last-deployed
ok "a watch behind a busy lock gives up quietly, and a watch far past its time stands down"

# 17g. The race. A newer deploy lands while the watch for the older one is
#      waiting. The older watch finds that its release is no longer the live
#      one and does nothing, even though the live release now fails its probes.
: >/tmp/notify.log
echo r1 >>/srv/work/docker-compose.yml && commit "w-race1"
r1="$(tip)"; run >/tmp/out.log 2>&1 || fail "the first race deploy failed: $(cat /tmp/out.log)"
echo r2 >>/srv/work/docker-compose.yml && commit "w-race2"
r2="$(tip)"; run >/tmp/out.log 2>&1 || fail "the second race deploy failed: $(cat /tmp/out.log)"
echo "$r2" >/tmp/probes-fail
VPS_DEPLOY_WATCH_STEPS="0 0 0" /usr/local/sbin/vps-deploy-watch "$r1" >/tmp/out.log 2>&1 || fail "the stale watch failed: $(cat /tmp/out.log)"
rm -f /tmp/probes-fail
[[ "$(live)" == "$r2" ]] || fail "a stale watch moved /opt/deploy: $(cat /tmp/out.log)"
[[ -z "$(/usr/local/sbin/vps-release held)" && ! -s /tmp/notify.log ]] || fail "a stale watch held a commit or sent an alert: $(cat /tmp/notify.log)"
grep -q 'has nothing to do' /tmp/out.log || fail "the stale watch did not say it stood down: $(cat /tmp/out.log)"
ok "a watch never acts on a newer deploy than the one it was started for"

# 17h. An unattended deploy does not apply a change declared incompatible.
#      --auto holds the commit, sends one alert naming the service and the one
#      command, and changes nothing; the same commit applied by a person
#      deploys and clears the hold. A change that leaves the image alone, or a
#      different declaration, is not refused.
: >/tmp/notify.log
echo incompatible >/srv/work/migration.txt; echo app:8 >/srv/work/images.txt && commit "w-incompatible"
inc="$(tip)"
rc=0; run --auto >/tmp/out.log 2>&1 || rc=$?
[[ "$rc" == 3 ]] || fail "--auto exited $rc on an incompatible change, not 3: $(cat /tmp/out.log)"
[[ "$(live)" == "$r2" && "$(/usr/local/sbin/vps-release held)" == "$inc" ]] || fail "--auto applied an incompatible change, or did not hold it"
[[ "$(grep -c '^notify: ' /tmp/notify.log)" == 1 ]] || fail "expected exactly one alert: $(cat /tmp/notify.log)"
grep -q '^notify: Deploy needs you: app declares an incompatible migration$' /tmp/notify.log || fail "the needs-you alert is wrong: $(cat /tmp/notify.log)"
grep -q 'sudo vps-deploy$' /tmp/notify.log || fail "the alert does not give the command: $(cat /tmp/notify.log)"
run >/tmp/out.log 2>&1 || fail "a person could not apply the incompatible change: $(cat /tmp/out.log)"
[[ "$(live)" == "$inc" && -z "$(/usr/local/sbin/vps-release held)" ]] || fail "applying by hand did not deploy it and clear the hold"
echo same >>/srv/work/docker-compose.yml && commit "w-same-image"
rc=0; run --auto >/tmp/out.log 2>&1 || rc=$?
[[ "$rc" == 0 && "$(live)" == "$(tip)" ]] || fail "--auto refused a change that left the incompatible service's image alone (rc=$rc): $(cat /tmp/out.log)"
echo none >/srv/work/migration.txt; echo app:9 >/srv/work/images.txt && commit "w-none"
rc=0; run --auto >/tmp/out.log 2>&1 || rc=$?
[[ "$rc" == 0 && "$(live)" == "$(tip)" ]] || fail "--auto refused an image change that declares none (rc=$rc): $(cat /tmp/out.log)"
: >/tmp/notify.log
ok "--auto refuses an incompatible image change, a person can apply it, and other changes deploy as before"

# 17i. The hold looks at both the live commit and the last completed one. A
#      person applies an incompatible change and rolls back, and the rollback
#      does not come up: only the live release still has the older image. Or
#      the person's deploy is stopped by a hook: only the last completed one
#      has it. A retry of the live commit goes through either way.
cp /srv/work/apps/x/deploy.sh /tmp/hook.rt
printf '#!/bin/bash\n[[ ! -e /tmp/hook-fail ]]\n' >/srv/work/apps/x/deploy.sh
echo incompatible >/srv/work/migration.txt; echo app:20 >/srv/work/images.txt; commit i-first
run >/tmp/out.log 2>&1 || fail "the first incompatible release did not deploy: $(cat /tmp/out.log)"
before="$(live)"
waits() {  # waits WHY: the new tip is held, with one alert, and nothing changes
  local was; was="$(live)"; : >/tmp/notify.log; rc=0; run --auto >/tmp/out.log 2>&1 || rc=$?
  [[ "$rc" == 3 && "$(live)" == "$was" && "$(/usr/local/sbin/vps-release held)" == "$(tip)" ]] || fail "$1: --auto exited $rc and did not hold the commit: $(cat /tmp/out.log)"
  [[ "$(grep -c '^notify: Deploy needs you: app declares' /tmp/notify.log)" == 1 ]] || fail "$1: expected one alert: $(cat /tmp/notify.log)"
}
echo app:21 >/srv/work/images.txt; commit i-applied; run >/tmp/out.log 2>&1 || fail "a person could not apply the change: $(cat /tmp/out.log)"
applied="$(live)"; echo "$before" >/tmp/up-fail
if run --rollback >/tmp/out.log 2>&1; then fail "the rollback came up"; fi
rm -f /tmp/up-fail
[[ "$(live)" == "$before" && "$(cat /var/lib/vps-deploy/last-deployed)" == "$applied" ]] || fail "the failed rollback did not leave the two commits apart"
echo i >>/srv/work/docker-compose.yml; commit i-next; waits "after a rollback that did not come up"
run >/tmp/out.log 2>&1 || fail "a person could not apply the held commit: $(cat /tmp/out.log)"
touch /tmp/hook-fail; echo app:22 >/srv/work/images.txt; commit i-stopped
if run >/tmp/out.log 2>&1; then fail "a failing hook did not stop the deploy"; fi
rm -f /tmp/hook-fail
run --auto >/tmp/out.log 2>&1 || fail "a retry of the live commit was held: $(cat /tmp/out.log)"
touch /tmp/hook-fail; echo app:23 >/srv/work/images.txt; commit i-stopped-again
if run >/tmp/out.log 2>&1; then fail "a failing hook did not stop the deploy"; fi
rm -f /tmp/hook-fail
echo i >>/srv/work/docker-compose.yml; commit i-after; waits "after a stopped deploy"
ok "an incompatible change since either the live commit or the last completed one waits for a person"

# 17j. A held commit does not stop the repair of the live release, and the
#      hold stays. A check of the mounted files that fails, says nothing or
#      runs too long sends one alert, and does not stop a deploy.
run >/tmp/out.log 2>&1 || fail "a person could not apply the held commit: $(cat /tmp/out.log)"
was="$(live)"; echo app:24 >/srv/work/images.txt; commit j-held; waits "before a repair"
rc=0; run --auto >/tmp/out.log 2>&1 || rc=$?
[[ "$rc" == 3 ]] || fail "a held commit with nothing to repair exited $rc: $(cat /tmp/out.log)"
migration='is held until a person applies it, because it declares an incompatible migration'
grep -q "$migration; not deploying it" /tmp/out.log || fail "the log does not say why the commit is held: $(cat /tmp/out.log)"
printf 'app\tapps/x/f\ngone\tapps/y/f\nend\n' >/tmp/stale-answer
run --auto >/tmp/out.log 2>&1 || fail "the live release was not repaired: $(cat /tmp/out.log)"
grep -q "$migration. The live release" /tmp/out.log || fail "the repair does not say why the newer commit is held: $(cat /tmp/out.log)"
grep -q -- '--force-recreate app$' /tmp/docker.log || fail "the repair did not recreate the container: $(cat /tmp/docker.log)"
[[ "$(live)" == "$was" && "$(cat /var/lib/vps-deploy/last-deployed)" == "$was" && "$(/usr/local/sbin/vps-release held)" == "$(tip)" ]] || fail "the repair moved the live release or lifted the hold"
: >/tmp/notify.log
printf 'app\tapps/x/f\n' >/tmp/stale-answer; echo none >/srv/work/migration.txt; echo j >>/srv/work/docker-compose.yml; commit j-partial
run >/tmp/out.log 2>&1 || fail "an incomplete answer stopped the deploy: $(cat /tmp/out.log)"
grep -q -- '--force-recreate app$' /tmp/docker.log || fail "what an incomplete answer found was dropped: $(cat /tmp/docker.log)"
mv /usr/local/sbin/vps-deploy-stale-mounts /tmp/stale.stub
echo j >>/srv/work/docker-compose.yml; commit j-missing
run >/tmp/out.log 2>&1 || fail "a missing check stopped the deploy: $(cat /tmp/out.log)"
printf '#!/bin/sh\necho end\nsleep 60\n' >/usr/local/sbin/vps-deploy-stale-mounts; chmod 0750 /usr/local/sbin/vps-deploy-stale-mounts
echo j >>/srv/work/docker-compose.yml; commit j-slow
began=$(date +%s); VPS_DEPLOY_MOUNTS_LIMIT=1 run >/tmp/out.log 2>&1 || fail "a slow check stopped the deploy: $(cat /tmp/out.log)"
[[ $(( $(date +%s) - began )) -lt 50 ]] || fail "a slow check was not stopped"
[[ "$(grep -c '^notify: Mounted files could not be checked$' /tmp/notify.log)" == 1 ]] || fail "expected one alert for the checks that failed: $(cat /tmp/notify.log)"
mv /tmp/stale.stub /usr/local/sbin/vps-deploy-stale-mounts; rm -f /tmp/stale-answer
cp /tmp/hook.rt /srv/work/apps/x/deploy.sh; commit j-done; run >/tmp/out.log 2>&1 || fail "the last deploy failed: $(cat /tmp/out.log)"
[[ ! -e /var/lib/vps-deploy/mounts-unread ]] || fail "a check that succeeded left the record of the failed ones"
: >/tmp/notify.log
ok "a held commit does not stop the repair of the live release, and a check without an answer sends one alert"

# 18. A deploy that moves the scaffold past the applied commit alerts only
#     when vps-host-apply says a person is needed (its --plan); when the
#     server will apply the host layer itself, the deploy logs it instead.
cat >/usr/local/sbin/vps-host-apply <<'STUB'
#!/bin/bash
case "$1" in
  --plan) if [[ -f /tmp/host-plan ]]; then cat /tmp/host-plan; else exit 1; fi ;;
  --status) echo "status sentence for $(cat /tmp/host-plan 2>/dev/null || echo unknown)" ;;
esac
STUB
chmod 0755 /usr/local/sbin/vps-host-apply
echo 1111111111111111111111111111111111111111 >/var/lib/vps-site-applied
scaffold_deploy() {  # scaffold_deploy <plan, or "missing"> <scaffold commit>
  : >/tmp/notify.log
  if [[ "$1" == missing ]]; then rm -f /tmp/host-plan; else echo "$1" >/tmp/host-plan; fi
  echo "$2" >/tmp/next-scaffold
  echo "$2" >>/srv/work/docker-compose.yml && commit "rt-scaffold-$2"
  run >/tmp/out.log 2>&1 || fail "the scaffold deploy failed: $(cat /tmp/out.log)"
}
scaffold_deploy auto 2222222222222222222222222222222222222222
if grep -q '^notify: Host play due' /tmp/notify.log; then fail "a scaffold move the server applies itself sent an alert: $(cat /tmp/notify.log)"; fi
grep -q 'scaffold moved .* status sentence for auto' /tmp/out.log || fail "the scaffold move was not logged: $(cat /tmp/out.log)"
scaffold_deploy person 3333333333333333333333333333333333333333
grep -q '^notify: Host play due: scaffold moved to 3333333$' /tmp/notify.log || fail "a scaffold move that needs a person was not alerted: $(cat /tmp/notify.log)"
grep -q 'status sentence for person' /tmp/notify.log || fail "the alert does not carry the status sentence: $(cat /tmp/notify.log)"
for plan in disabled failed missing; do
  scaffold_deploy "$plan" "$(printf '%s' "$plan" | sha1sum | cut -c1-40)"
  grep -q '^notify: Host play due' /tmp/notify.log || fail "plan $plan did not alert: $(cat /tmp/notify.log)"
done
# A hold is a person's own decision: the deploy logs the move and does not alert.
scaffold_deploy held 4444444444444444444444444444444444444444
if grep -q '^notify:' /tmp/notify.log; then fail "a scaffold move while held sent an alert: $(cat /tmp/notify.log)"; fi
grep -q 'scaffold moved .* status sentence for held' /tmp/out.log || fail "the scaffold move while held was not logged: $(cat /tmp/out.log)"
# The weekly scaffold-drift check makes the same decision.
mkdir -p /opt/deploy/scaffold
mkdir -p /etc/vps; touch /etc/vps/host-auto-apply.hold
for plan in auto current person held; do
  : >/tmp/notify.log; echo "$plan" >/tmp/host-plan
  bash /t/files/scaffold-drift-check >/tmp/out.log 2>&1 || fail "scaffold-drift-check failed: $(cat /tmp/out.log)"
  case "$plan" in
    auto|current|held)
      if grep -Eq '^notify: Host (play|apply)' /tmp/notify.log; then fail "the drift check alerted with plan $plan: $(cat /tmp/notify.log)"; fi
      grep -q '^scaffold-drift-check: scaffold .* applied' /tmp/out.log || fail "the drift check did not log the gap: $(cat /tmp/out.log)" ;;
    *) grep -q '^notify: Host play due' /tmp/notify.log || fail "the drift check did not alert with plan $plan: $(cat /tmp/notify.log)" ;;
  esac
done
# A hold older than two weeks is reminded, naming its age and how to lift it.
touch -d '20 days ago' /etc/vps/host-auto-apply.hold
: >/tmp/notify.log; echo held >/tmp/host-plan
bash /t/files/scaffold-drift-check >/tmp/out.log 2>&1 || fail "scaffold-drift-check failed: $(cat /tmp/out.log)"
grep -q '^notify: Host apply on hold for 20 days' /tmp/notify.log || fail "a 20-day hold was not reminded: $(cat /tmp/notify.log)"
grep -q 'sudo rm /etc/vps/host-auto-apply.hold' /tmp/notify.log || fail "the hold reminder does not say how to lift it: $(cat /tmp/notify.log)"
rm -f /etc/vps/host-auto-apply.hold
rm -f /usr/local/sbin/vps-host-apply /tmp/host-plan /tmp/next-scaffold
ok "a scaffold move alerts only when a person is needed, and is logged otherwise, a fresh hold included (deploy and weekly check)"

# The outbound-access gate (docs/04): the release's own verifier reads the
# resolved stack before the switch. A refusal leaves the running release in
# place, sends one alert and exits non-zero; a pass deploys as usual.
: >/tmp/notify.log
before="$(live)"
cat >/tmp/egress-verifier <<'PY'
import sys
assert sys.argv[1] == "--verify"
sys.stdin.read()
print("ERROR: egress: notes: the network \"backend\" is not internal, so the service can reach the internet", file=sys.stderr)
sys.exit(1)
PY
echo egress-bad >>/srv/work/docker-compose.yml && commit "rt-egress-bad"
if run >/tmp/out.log 2>&1; then fail "a deploy the egress gate refuses exited 0: $(cat /tmp/out.log)"; fi
[[ "$(live)" == "$before" ]] || fail "the egress gate did not keep the running release: $(cat /tmp/out.log)"
if grep -q "^vps-release switch .*$(tip)" /tmp/docker.log; then fail "the release was switched despite the egress gate"; fi
grep -q '^notify: Deploy refused: outbound access$' /tmp/notify.log || fail "the egress refusal was not alerted: $(cat /tmp/notify.log)"
grep -q 'the network "backend" is not internal' /tmp/notify.log || fail "the alert does not carry the verifier's reason: $(cat /tmp/notify.log)"
printf 'import sys\nsys.stdin.read()\n' >/tmp/egress-verifier
echo egress-good >>/srv/work/docker-compose.yml && commit "rt-egress-good"
run >/tmp/out.log 2>&1 || fail "a deploy the egress gate passes failed: $(cat /tmp/out.log)"
[[ "$(live)" == "$(tip)" ]] || fail "a deploy the egress gate passes is not live"
# The delay of a restart belongs to a process beside the deploy: it ends with
# the deploy, a signal that ends the deploy is not turned into a failure, and a
# signal that ends the delay alone leaves the deploy and its lock as they were.
cat >/usr/local/bin/systemd-inhibit <<'INHIBIT'
#!/usr/bin/python3
import subprocess, sys
args = sys.argv[1:]
while args and args[0].startswith("--"):
    args.pop(0)
rc = subprocess.run(args).returncode
sys.exit(1 if rc < 0 else rc)
INHIBIT
chmod 0755 /usr/local/bin/systemd-inhibit
mv /usr/local/sbin/vps-git-heal /tmp/heal.stub
# shellcheck disable=SC2016  # the stub expands these
printf '#!/bin/bash\necho "$PPID" >/tmp/deploy-pid\nuntil [[ -e /tmp/heal-go ]]; do sleep 0.2; done\n' >/usr/local/sbin/vps-git-heal; chmod 0755 /usr/local/sbin/vps-git-heal
delays() { pgrep -f 'systemd-inhibit .*tail --pid' || true; }
for case in KILL TERM delay; do
  rm -f /tmp/deploy-pid /tmp/heal-go
  run >/tmp/out.log 2>&1 & runner=$!
  for _ in $(seq 100); do [[ -s /tmp/deploy-pid && -n "$(delays)" ]] && break; sleep 0.1; done
  pid="$(cat /tmp/deploy-pid)"; [[ -n "$(delays)" ]] || fail "$case: nothing delays a restart while a deploy runs"
  if [[ "$case" == delay ]]; then
    # shellcheck disable=SC2046  # one process ID on each line
    kill -TERM $(delays); sleep 1
    if ! kill -0 "$pid" || flock -n /run/vps-heavy.lock true; then fail "the deploy or its lock ended with the delay"; fi
    want=0
  else
    kill -"$case" "$pid"; want=$((128 + $(kill -l "$case")))
  fi
  : >/tmp/heal-go
  rc=0; wait "$runner" || rc=$?
  [[ "$rc" == "$want" ]] || fail "$case: the deploy ended with $rc, not $want: $(cat /tmp/out.log)"
  sleep 2; [[ -z "$(delays)" ]] || fail "$case: the delay outlived the deploy"
done
mv /tmp/heal.stub /usr/local/sbin/vps-git-heal; rm -f /usr/local/bin/systemd-inhibit /tmp/heal-go
ok "a restart is delayed exactly while a deploy runs, and signals and the exit status pass unchanged"
# A committed .generated that a fresh render does not reproduce is refused
# before the verifier runs, since the verifier trusts it.
: >/tmp/notify.log
before="$(live)"
printf '#!/bin/bash\necho "ERROR: .generated/caddy is out of sync"; exit 1\n' >/tmp/sync-check
echo sync-bad >>/srv/work/docker-compose.yml && commit "rt-sync-bad"
if run >/tmp/out.log 2>&1; then fail "a release whose .generated does not match exited 0: $(cat /tmp/out.log)"; fi
[[ "$(live)" == "$before" ]] || fail "the render check did not keep the running release"
grep -q '^notify: Deploy refused: rendered files$' /tmp/notify.log || fail "the render refusal was not alerted: $(cat /tmp/notify.log)"
# The renderer stopped before the comparison: the title names that cause.
while IFS='|' read -r title line; do
  : >/tmp/notify.log
  printf '#!/bin/bash\necho "%s"; exit 1\n' "$line" >/tmp/sync-check
  echo "sync-${title// /-}" >>/srv/work/docker-compose.yml && commit "rt-sync-${title// /-}"
  if run >/tmp/out.log 2>&1; then fail "a release the renderer refuses exited 0: $(cat /tmp/out.log)"; fi
  [[ "$(live)" == "$before" ]] || fail "$title: the running release was not kept"
  grep -qx "notify: Deploy refused: $title" /tmp/notify.log || fail "$title: the alert has another title: $(cat /tmp/notify.log)"
done <<'CAUSES'
a permission needs approval|ERROR: egress: apps/notes: backbar.yaml asks for outbound access to api.example.org, and backbar-decisions.yaml does not grant it.
the renderer stopped|ERROR: apps/notes/docker-compose.yml has no service named 'notes'.
CAUSES
rm -f /tmp/egress-verifier /tmp/sync-check
echo sync-good >>/srv/work/docker-compose.yml && commit "rt-sync-good"
run >/tmp/out.log 2>&1 || fail "a deploy after the render refusal failed: $(cat /tmp/out.log)"
ok "release tree: the egress gate and the render check refuse before the switch with one alert, and a pass deploys"

# The volume-owner gate (docs/04, "A uid for each app"), the same way.
: >/tmp/notify.log
before="$(live)"
printf 'import sys\nsys.stdin.read()\n' >/tmp/egress-verifier
printf 'import sys\nsys.stdin.read()\nprint("ERROR: app-uid: notes-uid-init: the volume \\"notes_data\\" sets name deploy_beta_data", file=sys.stderr)\nsys.exit(1)\n' >/tmp/uid-verifier
grep -q -- '--images' /usr/local/sbin/vps-deploy-stack-gate || fail "the stack gate does not ask the uid check to read the images"
echo uid-bad >>/srv/work/docker-compose.yml && commit "rt-uid-bad"
if run >/tmp/out.log 2>&1; then fail "a deploy the uid gate refuses exited 0: $(cat /tmp/out.log)"; fi
[[ "$(live)" == "$before" ]] || fail "the uid gate did not keep the running release: $(cat /tmp/out.log)"
grep -q '^notify: Deploy refused: volume owners$' /tmp/notify.log || fail "the uid refusal was not alerted: $(cat /tmp/notify.log)"
grep -q 'deploy_beta_data' /tmp/notify.log || fail "the alert does not carry the verifier's reason: $(cat /tmp/notify.log)"
rm -f /tmp/uid-verifier /tmp/egress-verifier
echo uid-good >>/srv/work/docker-compose.yml && commit "rt-uid-good"
run >/tmp/out.log 2>&1 || fail "a deploy after the uid refusal failed: $(cat /tmp/out.log)"
ok "release tree: the volume-owner gate refuses before the switch with one alert"

# 18b. The interventions ledger: a deploy or rollback a person runs is recorded
#      once (the heavy-lock re-run is the same deploy); auto-deploy is not.
cat >/usr/local/sbin/vps-intervention <<'STUB'
#!/bin/bash
echo "$*" >>/tmp/interventions.log
STUB
chmod 0755 /usr/local/sbin/vps-intervention
: >/tmp/interventions.log
echo ledger1 >>/srv/work/docker-compose.yml && commit "rt-ledger1"
run >/tmp/out.log 2>&1 || fail "a hand deploy failed: $(cat /tmp/out.log)"
[[ "$(grep -c '^record deploy-by-hand' /tmp/interventions.log)" == 1 ]] || fail "a hand deploy was not recorded once: $(cat /tmp/interventions.log)"
: >/tmp/interventions.log
echo ledger2 >>/srv/work/docker-compose.yml && commit "rt-ledger2"
run --auto >/tmp/out.log 2>&1 || fail "an --auto deploy failed: $(cat /tmp/out.log)"
VPS_DEPLOY_BY=auto-deploy run >/tmp/out.log 2>&1 || fail "a checkout-style auto deploy failed: $(cat /tmp/out.log)"
[[ ! -s /tmp/interventions.log ]] || fail "auto-deploy was recorded as a person's: $(cat /tmp/interventions.log)"
# 18a. A new server's first site play (docs/12). While its record says anything
#      but finished, an automatic deploy changes nothing and exits 75. A person's
#      goes on, and so does every deploy on a server with no record where a site
#      play has finished. The question
#      is asked again once the lock is held, so a deploy that waited for a play
#      which then failed does not run.
cat >/usr/local/sbin/vps-host-apply <<'STUB'
#!/bin/bash
[[ "$*" == --first-run-state ]] || exit 2
head -n 1 /tmp/first-states
[[ "$(wc -l </tmp/first-states)" -lt 2 ]] || sed -i 1d /tmp/first-states
STUB
chmod 0755 /usr/local/sbin/vps-host-apply
install -m 0750 /t/files/vps-first-play-gate /usr/local/sbin/vps-first-play-gate
mkdir -p /var/lib/vps-host-apply
deploys() { printf '%s\n' "$2" >/tmp/first-states; run $1 >/tmp/out.log 2>&1 || return "$?"; }
for state in running failed interrupted unknown none ""; do
  touch /var/lib/vps-host-apply/first-run
  rc=0; deploys --auto "$state" || rc=$?
  [[ "$rc" == 75 && ! -s /tmp/docker.log ]] || fail "--auto went on while the first play was '$state' (rc=$rc): $(cat /tmp/out.log)"
  rc=0; VPS_DEPLOY_BY=auto-deploy deploys "" "$state" || rc=$?
  [[ "$rc" == 75 && ! -s /tmp/docker.log ]] || fail "a checkout-style auto deploy went on while the first play was '$state' (rc=$rc): $(cat /tmp/out.log)"
done
deploys "" failed && [[ -s /tmp/docker.log ]] || fail "a person's deploy was refused after a failed first play: $(cat /tmp/out.log)"
echo "1 succeeded $(printf '%040d %040d' 1 2) -" >/var/lib/vps-host-apply/first-run
deploys --auto "" && [[ -s /tmp/docker.log ]] || fail "--auto was refused though the record says the first play succeeded: $(cat /tmp/out.log)"
: >/var/lib/vps-host-apply/first-run
deploys --auto finished && [[ -s /tmp/docker.log ]] || fail "--auto was refused after a finished first play: $(cat /tmp/out.log)"
# With no record, a site play must have recorded what it applied.
rm -f /var/lib/vps-host-apply/first-run
for applied in missing empty; do
  rm -f /var/lib/vps-site-applied; [[ "$applied" == missing ]] || : >/var/lib/vps-site-applied
  rc=0; deploys --auto finished || rc=$?
  [[ "$rc" == 75 && ! -s /tmp/docker.log ]] || fail "--auto went on before any site play, with the applied commit $applied (rc=$rc): $(cat /tmp/out.log)"
  deploys "" finished && [[ -s /tmp/docker.log ]] || fail "a person's deploy was refused before any site play: $(cat /tmp/out.log)"
done
echo 1111111111111111111111111111111111111111 >/var/lib/vps-site-applied
deploys --auto failed && [[ -s /tmp/docker.log ]] || fail "--auto was refused on a server with no record: $(cat /tmp/out.log)"
touch /var/lib/vps-host-apply/first-run
install -m 0755 /h/vps-heavy-lock /usr/local/sbin/vps-heavy-lock
rc=0; deploys --auto $'finished\nfailed' || rc=$?
[[ "$rc" == 75 && ! -s /tmp/docker.log ]] || fail "a deploy that waited for the lock did not ask again (rc=$rc): $(cat /tmp/out.log)"
rm -f /usr/local/sbin/vps-heavy-lock /var/lib/vps-host-apply/first-run
ok "no automatic deploy runs until a new server's first site play has finished"

# 18b. While the record of an unfinished restore is there, no deploy runs,
#      whoever starts it. The question is asked again with the deploy lock
#      held, and --prepare-restore, which starts no app, goes on.
install -m 0750 /t/files/vps-restore-gate /usr/local/sbin/vps-restore-gate
mkdir -p /var/lib/vps-backup/restore-unfinished
: >/var/lib/vps-backup/restore-unfinished/photos
for args in "" --auto --rollback; do
  rc=0; run $args >/tmp/out.log 2>&1 || rc=$?
  [[ "$rc" == 75 && ! -s /tmp/docker.log ]] || fail "vps-deploy $args went on after a restore that did not finish (rc=$rc): $(cat /tmp/out.log)"
  grep -q -- '--service photos --give-up' /tmp/out.log || fail "vps-deploy $args did not say what to do: $(cat /tmp/out.log)"
done
rm /var/lib/vps-backup/restore-unfinished/photos
run >/tmp/out.log 2>&1 && [[ -s /tmp/docker.log ]] || fail "a deploy was refused once the record was gone: $(cat /tmp/out.log)"
rm -f /usr/local/sbin/vps-restore-gate
ok "no deploy runs while a restore is unfinished"

run --rollback >/tmp/out.log 2>&1 || true
grep -q '^record rollback-by-hand vps-deploy --rollback' /tmp/interventions.log || fail "a hand rollback was not recorded: $(cat /tmp/interventions.log)"
rm -f /usr/local/sbin/vps-intervention
ok "the ledger records a deploy or rollback a person runs, once, and never auto-deploy"

# 19. The release tree. The check runs in the prepared release, before the
#     switch. An image within the server's allowance deploys as usual. The
#     scaffold stays put from here, so no host-play alert is mixed in.
touch /tmp/with-checker
declaration_apps /srv/work
echo 4444444444444444444444444444444444444444 >/tmp/next-scaffold
label notes "$(decl notes outbound='["api.example.org"]')"
label board "$(decl board)"
: >/tmp/notify.log
echo within >>/srv/work/docker-compose.yml && commit "rt-within"
run >/tmp/out.log 2>&1 || fail "a deploy within the allowance failed: $(cat /tmp/out.log)"
[[ "$(live)" == "$(tip)" ]] || fail "the release was not switched"
grep -q 'check-app-declarations: OK' /tmp/out.log || fail "the check did not run: $(cat /tmp/out.log)"
if grep -q -- '--no-deps' /tmp/docker.log; then fail "a deploy with nothing held confined compose up"; fi
grep -q notes-hook-ran /tmp/hook.log || fail "the notes hook did not run"
if grep -q '^notify: Deploy' /tmp/notify.log; then fail "a deploy within the allowance notified: $(cat /tmp/notify.log)"; fi
ok "release tree: an image within the allowance deploys as usual"

# 20. A wider data class: only that image is held back. The switch happens,
#     the deploy is recorded, and one alert names the app and the reason.
label notes "$(decl notes data_class='"health"' outbound='["api.example.org"]')"
echo wider >>/srv/work/docker-compose.yml && commit "rt-wider"
run >/tmp/out.log 2>&1 || fail "a deploy with one held image failed: $(cat /tmp/out.log)"
[[ "$(live)" == "$(tip)" ]] || fail "the release was not switched with one image held"
[[ "$(cat /var/lib/vps-deploy/last-deployed)" == "$(tip)" ]] || fail "the deploy was not recorded"
grep -q 'docker compose up -d --remove-orphans --wait --no-deps caddy board$' /tmp/docker.log || fail "compose up did not leave out the held service: $(cat /tmp/docker.log)"
if grep 'docker compose up' /tmp/docker.log | grep -qw notes; then fail "compose up named the held service"; fi
if grep -q notes-hook-ran /tmp/hook.log; then fail "the held app's hook ran"; fi
[[ "$(grep -c '^notify: Deploy' /tmp/notify.log)" == 1 ]] || fail "expected one alert: $(cat /tmp/notify.log)"
grep -q '^notify: Deploy did not update notes$' /tmp/notify.log || fail "the alert title does not name the app: $(cat /tmp/notify.log)"
grep -q '^notes: The new image declares health information, and this server is set up for personal information at most' /tmp/notify.log || fail "the alert does not give the reason: $(cat /tmp/notify.log)"
grep -q "^precheck --commit $(tip).* --skip notes" /tmp/docker.log || fail "the pre-deploy checks were not told to skip the held service: $(grep '^precheck' /tmp/docker.log)"
ok "release tree: a wider data class holds back only that image, with one alert"

# 20b. The held image is still pinned; the next commit changes no image and
#      its probes fail. The automatic rollback keeps notes held: every compose
#      up names only the other services, with --no-deps.
: >/tmp/notify.log
heldrel="$(tip)"
echo rollme >>/srv/work/docker-compose.yml && commit "rt-rollme"
tip >/tmp/probes-fail
: >/tmp/docker.log
run >/tmp/out.log 2>&1 || true
rm -f /tmp/probes-fail
[[ "$(live)" == "$heldrel" ]] || fail "the failed deploy was not rolled back: $(cat /tmp/out.log)"
[[ "$(grep -c 'docker compose up' /tmp/docker.log)" -ge 2 ]] || fail "the rollback did not bring the stack up: $(cat /tmp/docker.log)"
if grep 'docker compose up' /tmp/docker.log | grep -v -- '--no-deps caddy board$' | grep -q .; then fail "a compose up started the held image: $(grep 'docker compose up' /tmp/docker.log)"; fi
/usr/local/sbin/vps-release unhold
ok "release tree: an automatic rollback keeps an image held back"

# 20c. With notes held, a change to a file board mounts recreates board with
#      --no-deps, so compose does not start notes as its dependency.
: >/tmp/notify.log
mkdir -p /srv/work/apps/board/conf && echo one >/srv/work/apps/board/conf/board.toml
python3 - <<'PY'
import json
p = "/srv/work/compose.json"
c = json.load(open(p))
c["services"]["board"]["volumes"] = [{"type": "bind", "source": "/opt/deploy/apps/board/conf", "target": "/conf"}]
c["services"]["board"]["depends_on"] = {"notes": {"condition": "service_started"}}
json.dump(c, open(p, "w"))
PY
echo mount-base >>/srv/work/docker-compose.yml && commit "rt-mount-base"
run >/tmp/out.log 2>&1 || fail "the mount base deploy failed: $(cat /tmp/out.log)"
echo two >/srv/work/apps/board/conf/board.toml && commit "rt-mount"
: >/tmp/docker.log
run >/tmp/out.log 2>&1 || fail "a deploy changing board's mounted file failed: $(cat /tmp/out.log)"
grep -q '^docker compose up -d --remove-orphans --wait --force-recreate --no-deps board$' /tmp/docker.log || fail "board was not recreated alone with --no-deps: $(grep 'docker compose up' /tmp/docker.log)"
if grep 'docker compose up' /tmp/docker.log | grep -v -- '--no-deps' | grep -q .; then fail "a compose up without --no-deps ran: $(grep 'docker compose up' /tmp/docker.log)"; fi
python3 - <<'PY'
import json
p = "/srv/work/compose.json"
c = json.load(open(p))
c["services"]["board"].pop("volumes"); c["services"]["board"].pop("depends_on")
json.dump(c, open(p, "w"))
PY
commit "rt-mount-done"
run >/tmp/out.log 2>&1 || fail "the deploy after the mount scenario failed: $(cat /tmp/out.log)"
ok "release tree: a mounted-file recreate passes --no-deps while an image is held back"

# 20d. notes is held in the live release A (its image declares health
#      information). Release B moves notes to a new, acceptable image whose
#      migration is declared none, and B's probes fail. The rollback restores
#      A, which still pins the held image, so A is checked before the
#      rollback and notes is left out of its bring_up.
: >/tmp/notify.log
relA="$(tip)"
label "notes.$(printf 'a%.0s' $(seq 64))" "$(decl notes data_class='"health"' outbound='["api.example.org"]')"
label notes "$(decl notes outbound='["api.example.org"]')"
python3 - <<'PY'
import json
p = "/srv/work/compose.json"
c = json.load(open(p))
c["services"]["notes"]["image"] = "ghcr.io/example-org/notes:main@sha256:" + "d" * 64
c["services"]["notes"]["labels"] = {"vps-scaffold.deploy.migration": "none"}
json.dump(c, open(p, "w"))
PY
commit "rt-fixnotes"
tip >/tmp/probes-fail
: >/tmp/docker.log
run >/tmp/out.log 2>&1 || true
rm -f /tmp/probes-fail
[[ "$(live)" == "$relA" ]] || fail "the failed deploy was not rolled back: $(cat /tmp/out.log)"
grep -q "the previous release ${relA:0:7} also holds back: notes" /tmp/out.log || fail "the rollback did not check the release it restores: $(cat /tmp/out.log)"
if grep 'docker compose up' /tmp/docker.log | tail -n +2 | grep -v -- '--no-deps caddy board$' | grep -q .; then fail "the rollback started the image A pins, which was held: $(grep 'docker compose up' /tmp/docker.log)"; fi
/usr/local/sbin/vps-release unhold

# 20e. When the release a rollback would restore cannot be checked, the
#      deploy is not rolled back: it stays live, the commit is held, and the
#      alert says why. Release A's configuration is made one the check
#      cannot read (a list of services), which the rollback's own comparison
#      still accepts.
: >/tmp/notify.log
rm -f "/tmp/labels/notes.$(printf 'a%.0s' $(seq 64))"
echo rollcheck >>/srv/work/docker-compose.yml && commit "rt-rollcheck"
relC="$(tip)"
cp "/opt/deploy-releases/$relA/compose.json" /tmp/compose-A.json
echo '{"services":["x"]}' >"/opt/deploy-releases/$relA/compose.json"
tip >/tmp/probes-fail
run >/tmp/out.log 2>&1 || true
rm -f /tmp/probes-fail
cp /tmp/compose-A.json "/opt/deploy-releases/$relA/compose.json"
[[ "$(live)" == "$relC" ]] || fail "a deploy whose previous release could not be checked was rolled back: $(cat /tmp/out.log)"
[[ "$(/usr/local/sbin/vps-release held)" == "$relC" ]] || fail "the commit was not held"
grep -q "outcome=The deploy is live and has not been rolled back, because the images of the previous release ${relA:0:7} could not be compared with what this server allows" /tmp/docker.log || fail "the outcome does not say why: $(grep ^probes /tmp/docker.log)"
/usr/local/sbin/vps-release unhold
ok "release tree: a rollback checks the release it restores, and does not roll back when that check cannot run"

# 20f. A Caddy update that never becomes healthy. Both Caddy services change
#      image, so both declarations are read, exactly as docker/caddy.base.yml
#      has them: the deploy goes back to the Caddy before it. Without the
#      declaration on caddy-init alone, the same update stays live.
[[ -f /docker/caddy.base.yml ]] || fail "mount docker/caddy.base.yml at /docker/caddy.base.yml (see the header)"
caddy_release() {  # caddy_release DIGIT [SERVICE WITHOUT ITS DECLARATION]
  python3 - "$@" <<'PY'
import json, re, sys
base = open("/docker/caddy.base.yml").read()
p = "/srv/work/compose.json"
c = json.load(open(p))
for name in ("caddy", "caddy-init"):
    block = re.search(rf"^  {name}:\n(?:(?:    .*)?\n)+", base, re.M).group(0)
    found = re.findall(r'^      - "vps-scaffold\.deploy\.migration=(\w+)"$', block, re.M)
    labels = {"vps-scaffold.deploy.migration": found[0]} if len(found) == 1 and name not in sys.argv[2:] else {}
    c["services"][name] = {"image": "caddy:2@sha256:" + sys.argv[1] * 64, "labels": labels}
json.dump(c, open(p, "w"))
PY
}
caddy_release 1 && commit "rt-caddy-good"
run >/tmp/out.log 2>&1 || fail "the deploy before the Caddy update failed: $(cat /tmp/out.log)"
cgood="$(tip)"
: >/tmp/notify.log
caddy_release 2 && commit "rt-caddy-broken"
cbad="$(tip)"; echo "$cbad" >/tmp/up-fail; echo "caddy-1: Restarting (1) 3 seconds ago" >/tmp/ps.txt
rc=0; run >/tmp/out.log 2>&1 || rc=$?
[[ "$rc" == 7 && "$(live)" == "$cgood" && "$(/usr/local/sbin/vps-release held)" == "$cbad" ]] || fail "a broken Caddy update was not rolled back and held (exit $rc): $(cat /tmp/out.log)"
grep -q "^notify: Deploy did not become healthy: rolled back to ${cgood:0:7}$" /tmp/notify.log || fail "the alert title is wrong: $(cat /tmp/notify.log)"
/usr/local/sbin/vps-release unhold
caddy_release 3 caddy-init && commit "rt-caddy-undeclared"
cund="$(tip)"; echo "$cund" >/tmp/up-fail
rc=0; run >/tmp/out.log 2>&1 || rc=$?
rm -f /tmp/up-fail /tmp/ps.txt
[[ "$rc" == 8 && "$(live)" == "$cund" ]] || fail "a Caddy update with an undeclared service was rolled back (exit $rc): $(cat /tmp/out.log)"
grep -q 'the image of caddy-init, which does not declare' /tmp/notify.log || fail "the alert does not name caddy-init: $(cat /tmp/notify.log)"
/usr/local/sbin/vps-release unhold
ok "release tree: a broken Caddy update goes back, by the declarations in caddy.base.yml"

# 21. A new outbound host only warns while egress is not enforced.
: >/tmp/notify.log
label notes "$(decl notes outbound='["api.example.org","new.example.net"]')"
echo outbound >>/srv/work/docker-compose.yml && commit "rt-outbound"
run >/tmp/out.log 2>&1 || fail "a deploy with a new outbound host failed: $(cat /tmp/out.log)"
grep -q 'warning: notes: The new image sends information to hosts that the scaffold-egress marker in apps/notes does not list: new.example.net.' /tmp/out.log || fail "no warning for the new host: $(cat /tmp/out.log)"
if grep -q -- '--no-deps' /tmp/docker.log; then fail "a warning held an image back"; fi
if grep -q '^notify: Deploy' /tmp/notify.log; then fail "a warning notified: $(cat /tmp/notify.log)"; fi
ok "release tree: a new outbound host warns and deploys"

# 22. A first-party image with no declaration warns until signing is enforced.
rm -f /tmp/labels/board
echo nolabel >>/srv/work/docker-compose.yml && commit "rt-nolabel"
run >/tmp/out.log 2>&1 || fail "a deploy with an unlabelled image failed: $(cat /tmp/out.log)"
grep -q 'warning: board: The image carries no declaration' /tmp/out.log || fail "no warning for the missing declaration: $(cat /tmp/out.log)"
if grep -q -- '--no-deps' /tmp/docker.log; then fail "a missing declaration held an image back"; fi
if grep -q '^notify: Deploy' /tmp/notify.log; then fail "a missing declaration notified: $(cat /tmp/notify.log)"; fi
ok "release tree: an image with no declaration warns and deploys"

# 23. A declaration that cannot be read, and an image docker cannot inspect:
#     each holds back only its own image.
label notes '{"schema":1,"name":"notes","name":"x"}'
label board "$(decl board)"
echo unreadable >>/srv/work/docker-compose.yml && commit "rt-unreadable"
run >/tmp/out.log 2>&1 || fail "a deploy with an unreadable declaration failed: $(cat /tmp/out.log)"
grep -q -- '--no-deps caddy board$' /tmp/docker.log || fail "the unreadable image was not held back alone: $(cat /tmp/docker.log)"
grep -q "notes: The image's declaration could not be read" /tmp/notify.log || fail "the alert does not give the reason: $(cat /tmp/notify.log)"
: >/tmp/notify.log
label notes "$(decl notes outbound='["api.example.org"]')"
touch /tmp/labels/board.fail
echo noinspect >>/srv/work/docker-compose.yml && commit "rt-noinspect"
run >/tmp/out.log 2>&1 || fail "a deploy with an uninspectable image failed: $(cat /tmp/out.log)"
rm -f /tmp/labels/board.fail
grep -q -- '--no-deps caddy notes$' /tmp/docker.log || fail "the uninspectable image was not held back alone: $(cat /tmp/docker.log)"
grep -q '^notify: Deploy did not update board$' /tmp/notify.log || fail "the alert does not name board: $(cat /tmp/notify.log)"
ok "release tree: an unreadable declaration or image holds back only that image"

# 23b. Two images held in one deploy: one alert names both apps.
: >/tmp/notify.log
label notes "$(decl notes data_class='"health"' outbound='["api.example.org"]')"
label board "$(decl board data_class='"health"')"
echo twoheld >>/srv/work/docker-compose.yml && commit "rt-twoheld"
run >/tmp/out.log 2>&1 || fail "a deploy with two held images failed: $(cat /tmp/out.log)"
grep -q -- '--no-deps caddy$' /tmp/docker.log || fail "compose up did not leave out both held services: $(cat /tmp/docker.log)"
[[ "$(grep -c '^notify: Deploy' /tmp/notify.log)" == 1 ]] || fail "expected one alert for two held images: $(cat /tmp/notify.log)"
grep -q '^notify: Deploy did not update board, notes$' /tmp/notify.log || fail "the alert does not name both apps: $(cat /tmp/notify.log)"
ok "release tree: two held images give one alert naming both"

# 23c. The stack gate runs first. A stack it refuses is refused with its one
#      alert, and the declaration check does not run, so the two images that
#      23b held are not reported a second time.
: >/tmp/notify.log
before="$(live)"
printf 'import sys\nsys.stdin.read()\nprint("ERROR: egress: notes: not internal", file=sys.stderr)\nsys.exit(1)\n' >/tmp/egress-verifier
echo gate-first >>/srv/work/docker-compose.yml && commit "rt-gate-first"
if run >/tmp/out.log 2>&1; then fail "a deploy the stack gate refuses exited 0: $(cat /tmp/out.log)"; fi
[[ "$(live)" == "$before" ]] || fail "the stack gate did not keep the running release: $(cat /tmp/out.log)"
[[ "$(grep -c '^notify: Deploy' /tmp/notify.log)" == 1 ]] || fail "expected the stack gate's alert alone: $(cat /tmp/notify.log)"
grep -q '^notify: Deploy refused: outbound access$' /tmp/notify.log || fail "the stack gate's alert is missing: $(cat /tmp/notify.log)"
if grep -q 'holding back' /tmp/out.log; then fail "the declaration check ran on a stack the gate refused: $(cat /tmp/out.log)"; fi
rm -f /tmp/egress-verifier
ok "release tree: the stack gate refuses before the declaration check, with one alert"

# 23c2. In enforce mode, a service that asks for more privilege than a
#       container may have is refused by the gate's privilege check, with one
#       alert naming it, and the running release is kept.
mkdir -p /etc/vps-scaffold
echo enforce >/etc/vps-scaffold/stack-gate-mode
: >/tmp/notify.log
before="$(live)"
: >/tmp/privilege-fail
echo privileged >>/srv/work/docker-compose.yml && commit "rt-privileged"
if run >/tmp/out.log 2>&1; then fail "a deploy the privilege check refuses exited 0: $(cat /tmp/out.log)"; fi
[[ "$(live)" == "$before" ]] || fail "the privilege check did not keep the running release: $(cat /tmp/out.log)"
grep -q '^notify: Deploy refused: container privileges$' /tmp/notify.log || fail "the privilege alert is missing: $(cat /tmp/notify.log)"
grep -q 'deploy-app-1: 5.4 not privileged' /tmp/notify.log || fail "the alert does not name the service: $(cat /tmp/notify.log)"
rm -f /tmp/privilege-fail
ok "release tree: a privileged service is refused by the stack gate, with one alert"

# 23c3. In warn mode, the default, the same stack is deployed, and the gate's
#       own alert says what an exception would need.
rm -f /etc/vps-scaffold/stack-gate-mode /var/lib/vps-deploy/stack-gate-warned
: >/tmp/notify.log
: >/tmp/privilege-fail
echo privileged-warn >>/srv/work/docker-compose.yml && commit "rt-privileged-warn"
run >/tmp/out.log 2>&1 || fail "warn mode refused a privileged service: $(cat /tmp/out.log)"
[[ "$(live)" == "$(tip)" ]] || fail "warn mode did not switch the release"
if grep -q '^notify: Deploy refused: container privileges$' /tmp/notify.log; then fail "warn mode alerted as a refusal: $(cat /tmp/notify.log)"; fi
grep -q 'deploy-app-1: 5.4 not privileged' /tmp/notify.log || fail "warn mode's alert does not name the service: $(cat /tmp/notify.log)"
rm -f /tmp/privilege-fail /var/lib/vps-deploy/stack-gate-warned
ok "release tree: in warn mode a privileged service deploys, with an alert naming it"

# 23d. An image built while a hard-to-undo decision was still provisional is
#      held back, with no switch turned on, and the alert gives the reason.
: >/tmp/notify.log
label notes "$(decl notes outbound='["api.example.org"]' hard_unconfirmed='["app.yaml: personal, because the app keeps names"]')"
label board "$(decl board)"
echo hard >>/srv/work/docker-compose.yml && commit "rt-hard"
run >/tmp/out.log 2>&1 || fail "a deploy with an unconfirmed hard decision failed: $(cat /tmp/out.log)"
[[ "$(live)" == "$(tip)" ]] || fail "the release was not switched with one image held"
grep -q -- '--no-deps caddy board$' /tmp/docker.log || fail "the image with an unconfirmed hard decision was not held back: $(cat /tmp/docker.log)"
grep -q "^notes: The new image was built before a person confirmed the app's hard-to-undo decisions: app.yaml: personal, because the app keeps names." /tmp/notify.log || fail "the alert does not give the reason: $(cat /tmp/notify.log)"
ok "release tree: an image with an unconfirmed hard decision is held back"

# 24. A check that cannot run at all refuses the deploy before the switch,
#     with one alert, and the running release is untouched.
: >/tmp/notify.log
before="$(live)"
echo 'not json' >/srv/work/compose.json && commit "rt-broken"
if run >/tmp/out.log 2>&1; then fail "a deploy whose check could not run exited 0"; fi
[[ "$(live)" == "$before" ]] || fail "the release was switched although the check could not run"
grep -q 'the app declaration check refused the release or could not run' /tmp/out.log || fail "the refusal is not explained: $(cat /tmp/out.log)"
grep -q '^notify: Deploy refused: the app declaration check refused the release or could not run$' /tmp/notify.log || fail "no alert: $(cat /tmp/notify.log)"
if grep -q 'docker compose up' /tmp/docker.log; then fail "compose up ran although the check could not run"; fi
ok "release tree: a check that cannot run refuses the deploy and leaves the running release"
rm -f /tmp/with-checker /tmp/next-scaffold

# Section 24 leaves an unreadable compose.json at the tip; the engine's
# sections start from the readable one before it.
git -C /srv/work show HEAD~1:compose.json >/srv/work/compose.json && commit "rt-readable"

# 25. The deploy engine (docs/deploy-engine.md). With deploy_engine: deployd on the release
#     tree, the wrapper keeps its own preamble (here, the apt wait) and then
#     hands the run, with its arguments, to vps-deployd, whose exit status
#     becomes the wrapper's. Without it, or in checkout mode, the shell path
#     above is unchanged and vps-deployd is never called.
render_wrapper() {  # render_wrapper <release_tree> <engine>
  python3 - "$1" "$2" <<'PY'
import jinja2, sys
env = jinja2.Environment()
env.filters["bool"] = lambda v: v if isinstance(v, bool) else str(v).lower() in ("true", "1", "yes")
src = open("/t/templates/vps-deploy.j2").read()
out = env.from_string(src).render(deploy_release_tree=sys.argv[1] == "true", deploy_engine=sys.argv[2],
                                  deploy_verify_signature=False, deploy_user="deploy", deploy_branch="main")
open("/usr/local/sbin/vps-deploy", "w").write(out)
PY
  chmod 0750 /usr/local/sbin/vps-deploy
}
cat >/usr/local/sbin/vps-deployd <<'STUB'
#!/bin/bash
echo "vps-deployd $*" >>/tmp/engine.log
case "$1" in
  version) exit "$(cat /tmp/engine-version-rc 2>/dev/null || echo 0)" ;;
  reconcile) exit "$(cat /tmp/engine-reconcile-rc 2>/dev/null || echo 0)" ;;
esac
exit "$(cat /tmp/engine-rc 2>/dev/null || echo 0)"
STUB
chmod 0750 /usr/local/sbin/vps-deployd
render_wrapper true deployd
: >/tmp/engine.log; : >/tmp/docker.log
run --auto >/tmp/out.log 2>&1 || fail "the hand-over failed: $(cat /tmp/out.log)"
[[ "$(grep -v ' version$' /tmp/engine.log)" == "vps-deployd deploy --auto" ]] || fail "the engine was not given the arguments: $(cat /tmp/engine.log)"
# systemd-run writes to this log too, so the engine's deploy starts no watch.
[[ ! -s /tmp/docker.log ]] || fail "the shell path or its watch ran after the hand-over: $(cat /tmp/docker.log)"
echo 5 >/tmp/engine-rc
rc=0; run --rollback >/tmp/out.log 2>&1 || rc=$?
[[ "$rc" -eq 5 ]] || fail "the engine's exit status was not the wrapper's (got $rc)"
rm -f /tmp/engine-rc
# The engine is handed the run only after the wrapper's own preamble.
awk '/^apt_wait_deadline=/ { a = NR } /^  exec \/usr\/local\/sbin\/vps-deployd deploy/ { e = NR } END { exit !(a && e && a < e) }' /usr/local/sbin/vps-deploy \
  || fail "the hand-over comes before the apt wait"
ok "deploy_engine: deployd hands the run to vps-deployd after the wrapper's preamble"

# 26. A broken engine never blocks a deploy: one that does not run, or the
#     administrator's switch-off file, sends the deploy down the shell path.
: >/tmp/notify.log; : >/tmp/engine.log
echo 1 >/tmp/engine-version-rc
run >/tmp/out.log 2>&1 || fail "the shell path did not deploy when the engine did not run: $(cat /tmp/out.log)"
grep -q 'docker compose up' /tmp/docker.log || fail "the shell path did not bring the stack up: $(cat /tmp/docker.log)"
grep -q '^notify: The deploy engine does not run$' /tmp/notify.log || fail "a broken engine was not alerted: $(cat /tmp/notify.log)"
if grep -q 'vps-deployd deploy' /tmp/engine.log; then fail "a broken engine was handed the deploy"; fi
rm -f /tmp/engine-version-rc
touch /etc/vps-scaffold/deploy-engine-off; : >/tmp/engine.log
run >/tmp/out.log 2>&1 || fail "the shell path did not deploy with the engine switched off: $(cat /tmp/out.log)"
if grep -q 'vps-deployd deploy' /tmp/engine.log; then fail "the switched-off engine was handed the deploy"; fi
grep -q 'deploy-engine-off exists' /tmp/out.log || fail "the switch-off was not logged: $(cat /tmp/out.log)"
rm -f /etc/vps-scaffold/deploy-engine-off
ok "an engine that does not run, or is switched off, leaves the deploy to the shell path"

# 26a. --accept-data-changes and --no-snapshot reach the engine as they were
#      given. Without the engine nothing is deployed, because the shell path
#      compares and copies no data.
for option in --accept-data-changes --no-snapshot; do
  : >/tmp/engine.log; : >/tmp/docker.log
  accept="$option=$(printf 'a%.0s' {1..40})"
  [[ $option != --no-snapshot ]] || accept+=":files,my-notes_2"
  run "$accept" >/tmp/out.log 2>&1 || fail "$option was not handed over: $(cat /tmp/out.log)"
  grep -qx -- "vps-deployd deploy $accept" /tmp/engine.log || fail "the engine was not given $option: $(cat /tmp/engine.log)"
  touch /etc/vps-scaffold/deploy-engine-off; : >/tmp/engine.log
  rc=0; run "$accept" >/tmp/out.log 2>&1 || rc=$?
  [[ $rc -eq 2 ]] || fail "the shell path took $option, which it cannot honour (rc=$rc): $(cat /tmp/out.log)"
  if grep -q 'docker compose up' /tmp/docker.log; then fail "the shell path deployed with $option"; fi
  rm -f /etc/vps-scaffold/deploy-engine-off
done
ok "--accept-data-changes and --no-snapshot go to the engine, and nothing is deployed without it"

# 27. The shell path reconciles a deploy the engine left unfinished, stops
#     when that fails, and goes on with a warning when the engine is off.
render_wrapper true shell
mkdir -p /var/lib/vps-deploy/journal && echo 20261207T000000Z-0123abcd >/var/lib/vps-deploy/journal/current
: >/tmp/engine.log
run >/tmp/out.log 2>&1 || fail "the shell path did not deploy after a reconcile: $(cat /tmp/out.log)"
grep -q '^vps-deployd reconcile$' /tmp/engine.log || fail "the unfinished record was not reconciled: $(cat /tmp/engine.log)"
echo 5 >/tmp/engine-reconcile-rc
rc=0; run >/tmp/out.log 2>&1 || rc=$?
[[ $rc -eq 5 ]] || fail "a failed reconcile did not stop the shell path (rc=$rc)"
touch /etc/vps-scaffold/deploy-engine-off
run >/tmp/out.log 2>&1 || fail "with the engine off, the shell path should go on: $(cat /tmp/out.log)"
grep -q 'the shell wrapper goes on because the engine is switched off' /tmp/out.log || fail "the warning is missing: $(cat /tmp/out.log)"
rm -f /etc/vps-scaffold/deploy-engine-off /tmp/engine-reconcile-rc /var/lib/vps-deploy/journal/current
ok "an unfinished engine deploy is reconciled before the shell deploys, and a failed reconcile stops it"

for combo in "false deployd" "false shell"; do
  # shellcheck disable=SC2086  # two words on purpose
  render_wrapper $combo
  if grep -q 'vps-deployd' /usr/local/sbin/vps-deploy; then fail "the checkout-mode wrapper names vps-deployd ($combo)"; fi
done
render_wrapper true shell
if grep -q 'vps-deployd deploy' /usr/local/sbin/vps-deploy; then fail "the release-tree shell wrapper hands the deploy over"; fi
rm -f /usr/local/sbin/vps-deployd
ok "without deploy_engine: deployd on the release tree, the wrapper never hands a deploy to the engine"

# 28. auto-deploy (release tree): it runs a deploy when the branch moved, and
#     also when the engine left a deploy unfinished although the branch did
#     not move; exit 4 (live, an app held back) is not a failure. The
#     engine's files count only while the engine deploys and is switched on,
#     the shell path clears the bring-up marker and the retry record, and a live release never
#     brought up is retried once for each pair of commits.
mkdir -p /var/lib/vps-deploy/journal && echo 20261207T000000Z-0123abcd >/var/lib/vps-deploy/journal/converge
echo "$(printf '1%.0s' $(seq 40)) $(printf '2%.0s' $(seq 40))" >/var/lib/vps-deploy/auto-retry
run >/tmp/out.log 2>&1 || fail "the shell path did not deploy with the bring-up marker present: $(cat /tmp/out.log)"
[[ ! -e /var/lib/vps-deploy/journal/converge ]] || fail "the shell path left the engine's bring-up marker after recording the deploy"
[[ ! -e /var/lib/vps-deploy/auto-retry ]] || fail "the shell path left auto-deploy's retry record after recording the deploy"
section_env="$(cat /etc/vps-scaffold/release.env)"; echo DEPLOY_ENGINE=deployd >>/etc/vps-scaffold/release.env
rm -f /var/lib/vps-deploy/auto-retry
mv /usr/local/sbin/vps-release /usr/local/sbin/vps-release.real
mv /usr/local/sbin/vps-deploy /usr/local/sbin/vps-deploy.real
cat >/usr/local/sbin/vps-release <<'STUB'
#!/bin/bash
# /tmp/ad-busy names the reads that find the lock held, as vps-release does
# when its wait runs out: exit 75, nothing printed.
echo "$1 ${VPS_RELEASE_LOCK_WAIT:-unset}" >>/tmp/ad-reads.log
if grep -qx "$1" /tmp/ad-busy 2>/dev/null; then
  echo "vps-release: another release run holds the lock" >&2; exit 75
fi
[[ "$1" == held && -e /tmp/ad-held-fail ]] && exit 1
offline="$(cat /tmp/ad-offline 2>/dev/null)"
[[ "$1" == fetch && "$offline" == fetch ]] && exit 69
case "$1" in
  no-contact) if [[ "$3" == "$offline" ]]; then echo "the server repository could not be read: no answer"; fi ;;
  current) cat /tmp/ad-current ;;
  fetch) cat /tmp/ad-remote ;;
  held) if [[ -f /tmp/ad-held ]]; then cat /tmp/ad-held; fi ;;
esac
STUB
cat >/usr/local/sbin/vps-deploy <<'STUB'
#!/bin/bash
echo "vps-deploy $*" >>/tmp/ad.log
exit "$(cat /tmp/ad-rc 2>/dev/null || echo 0)"
STUB
chmod 0755 /usr/local/sbin/vps-release /usr/local/sbin/vps-deploy
autodeploy() { : >/tmp/ad.log; bash /t/files/auto-deploy >/tmp/ad-out.log 2>&1; }
A1=1111111111111111111111111111111111111111; A2=2222222222222222222222222222222222222222
section_last="$(cat /var/lib/vps-deploy/last-deployed 2>/dev/null || true)"; echo $A1 >/var/lib/vps-deploy/last-deployed
echo $A1 >/tmp/ad-current; echo $A1 >/tmp/ad-remote; rm -f /var/lib/vps-deploy/journal/current
autodeploy || fail "auto-deploy failed with nothing to do: $(cat /tmp/ad-out.log)"
[[ ! -s /tmp/ad.log ]] || fail "auto-deploy deployed with nothing new and nothing unfinished"
# A new commit waits, and is not even fetched, while the first site play has not finished.
echo $A2 >/tmp/ad-remote; touch /var/lib/vps-host-apply/first-run; echo failed >/tmp/first-states; : >/tmp/ad-reads.log
autodeploy || fail "auto-deploy failed while the first play had not finished: $(cat /tmp/ad-out.log)"
[[ ! -s /tmp/ad.log && ! -s /tmp/ad-reads.log ]] || fail "auto-deploy went on while the first play had not finished"
rm -f /var/lib/vps-host-apply/first-run; mv /var/lib/vps-site-applied /tmp/site-applied
autodeploy || fail "auto-deploy failed before any site play: $(cat /tmp/ad-out.log)"
[[ ! -s /tmp/ad.log && ! -s /tmp/ad-reads.log ]] || fail "auto-deploy went on before any site play"
mv /tmp/site-applied /var/lib/vps-site-applied; touch /var/lib/vps-host-apply/first-run
echo finished >/tmp/first-states; autodeploy || true
grep -q '^vps-deploy --auto$' /tmp/ad.log || fail "auto-deploy did not go on after the first play finished"
echo '1 succeeded - - -' >/var/lib/vps-host-apply/first-run; : >/tmp/first-states; autodeploy || true
grep -q '^vps-deploy --auto$' /tmp/ad.log || fail "auto-deploy was held after a first play that succeeded: $(cat /tmp/ad-out.log)"
rm -f /var/lib/vps-host-apply/first-run; echo $A1 >/tmp/ad-remote
mkdir -p /var/lib/vps-deploy/journal && echo 20261207T000000Z-0123abcd >/var/lib/vps-deploy/journal/current
autodeploy || fail "auto-deploy failed finishing an interrupted deploy: $(cat /tmp/ad-out.log)"
grep -q '^vps-deploy --auto$' /tmp/ad.log || fail "an unfinished deploy was not finished: $(cat /tmp/ad.log)"
# The tip is the held commit (a rollback held it), and a deploy is unfinished.
echo $A1 >/tmp/ad-held
autodeploy || fail "auto-deploy failed with a held tip and an unfinished deploy: $(cat /tmp/ad-out.log)"
grep -q '^vps-deploy --auto$' /tmp/ad.log || fail "a held tip stopped the finish of an interrupted deploy"
rm -f /tmp/ad-held
echo 4 >/tmp/ad-rc
autodeploy || fail "exit 4 (live, an app held back) failed auto-deploy: $(cat /tmp/ad-out.log)"
echo 6 >/tmp/ad-rc
autodeploy || fail "exit 6 (live, a check after the deploy failed and was alerted) failed auto-deploy: $(cat /tmp/ad-out.log)"
grep -q '^vps-deploy --auto$' /tmp/ad.log || fail "exit 6 was not the deploy's own"
echo 7 >/tmp/ad-rc
autodeploy || fail "exit 7 (rolled back cleanly, alerted) failed auto-deploy: $(cat /tmp/ad-out.log)"
echo 8 >/tmp/ad-rc
autodeploy || fail "exit 8 (failed, not rolled back, alerted) failed auto-deploy a second time: $(cat /tmp/ad-out.log)"
echo 1 >/tmp/ad-rc
if autodeploy; then fail "exit 1 (a failed rollback) did not fail auto-deploy"; fi
echo 5 >/tmp/ad-rc
if autodeploy; then fail "exit 5 (a person must look) did not fail auto-deploy"; fi
# The bring-up marker, or a live release that is not the commit last brought
# up, also finishes the deploy, with no record current.
rm -f /var/lib/vps-deploy/journal/current /tmp/ad-rc
echo 20261207T000000Z-0123abcd >/var/lib/vps-deploy/journal/converge
autodeploy || fail "auto-deploy failed with the bring-up marker: $(cat /tmp/ad-out.log)"
grep -q '^vps-deploy --auto$' /tmp/ad.log || fail "the bring-up marker did not finish the deploy"
rm -f /var/lib/vps-deploy/journal/converge
echo $A2 >/var/lib/vps-deploy/last-deployed
autodeploy || fail "auto-deploy failed with the live release not last brought up: $(cat /tmp/ad-out.log)"
grep -q '^vps-deploy --auto$' /tmp/ad.log || fail "a live release that was never brought up was not finished"
autodeploy || fail "auto-deploy failed after a successful retry: $(cat /tmp/ad-out.log)"
[[ ! -s /tmp/ad.log ]] || fail "auto-deploy retried a pair it had already retried"
rm -f /var/lib/vps-deploy/auto-retry
echo 1 >/tmp/ad-rc
if autodeploy; then fail "a failed retry of a live release never brought up did not fail auto-deploy"; fi
grep -q '^vps-deploy --auto$' /tmp/ad.log || fail "the retry did not run"
autodeploy || fail "auto-deploy failed after its one retry: $(cat /tmp/ad-out.log)"
[[ ! -s /tmp/ad.log ]] || fail "auto-deploy retried the same live and last-deployed pair twice"
rm -f /tmp/ad-rc
echo $A1 >/var/lib/vps-deploy/last-deployed
autodeploy || fail "auto-deploy failed with nothing to do: $(cat /tmp/ad-out.log)"
[[ ! -s /tmp/ad.log ]] || fail "auto-deploy deployed with the live release last brought up and nothing new"
[[ ! -e /var/lib/vps-deploy/auto-retry ]] || fail "auto-deploy kept a spent retry record with the live release last brought up"
# The reviewer's case: the marker with everything else caught up, and the
# engine switched off or not the deploy path. Nothing runs.
echo 20261207T000000Z-0123abcd >/var/lib/vps-deploy/journal/converge
touch /etc/vps-scaffold/deploy-engine-off
autodeploy || fail "auto-deploy failed with the marker and the engine off: $(cat /tmp/ad-out.log)"
[[ ! -s /tmp/ad.log ]] || fail "auto-deploy redeployed for the bring-up marker with the engine switched off"
rm -f /etc/vps-scaffold/deploy-engine-off
sed -i 's/^DEPLOY_ENGINE=.*/DEPLOY_ENGINE=shell/' /etc/vps-scaffold/release.env
echo 20261207T000000Z-0123abcd >/var/lib/vps-deploy/journal/current
autodeploy || fail "auto-deploy failed with the engine's files and deploy_engine: shell: $(cat /tmp/ad-out.log)"
[[ ! -s /tmp/ad.log ]] || fail "auto-deploy redeployed for the engine's files with deploy_engine: shell"
sed -i 's/^DEPLOY_ENGINE=.*/DEPLOY_ENGINE=deployd/' /etc/vps-scaffold/release.env
rm -f /var/lib/vps-deploy/journal/converge /var/lib/vps-deploy/journal/current
# A held tip with nothing unfinished is skipped, as before.
rm -f /var/lib/vps-deploy/journal/current /tmp/ad-rc
echo $A2 >/tmp/ad-remote; echo $A2 >/tmp/ad-held
autodeploy || fail "a held tip failed auto-deploy: $(cat /tmp/ad-out.log)"
[[ ! -s /tmp/ad.log ]] || fail "a held tip was deployed with nothing unfinished"
# Engine drill D3: the release lock is held by another run. Each read before
# the deploy waits briefly, and a busy lock is a quiet skip: exit 0, no
# deploy, no alert. The next tick, with the lock free, deploys (here, an
# unfinished deploy, which reads all three).
rm -f /tmp/ad-held; echo $A1 >/tmp/ad-remote
echo 20261207T000000Z-0123abcd >/var/lib/vps-deploy/journal/current
for read in current fetch held; do
  echo "$read" >/tmp/ad-busy; : >/tmp/ad-reads.log
  autodeploy || fail "a busy release lock at '$read' failed auto-deploy (the unit would alert): $(cat /tmp/ad-out.log)"
  [[ ! -s /tmp/ad.log ]] || fail "auto-deploy deployed although '$read' found the release lock busy"
  grep -q 'holds the lock' /tmp/ad-out.log || fail "a busy lock at '$read' left no line in the journal: $(cat /tmp/ad-out.log)"
  if grep -v ' 60$' /tmp/ad-reads.log | grep -q .; then fail "auto-deploy read vps-release without a short lock wait: $(cat /tmp/ad-reads.log)"; fi
done
[[ -f /var/lib/vps-deploy/auto-skip ]] || fail "a skip for the lock left no skip record"
rm -f /tmp/ad-busy
autodeploy || fail "the tick after a busy lock failed: $(cat /tmp/ad-out.log)"
grep -q '^vps-deploy --auto$' /tmp/ad.log || fail "the tick after a busy lock did not deploy"
[[ ! -e /var/lib/vps-deploy/auto-skip ]] || fail "a tick that got past the reads left the skip record"
# PR #20 review C1: skips are bounded. Skips under six hours send nothing; the
# first skip at six hours or more sends one alert, a later skip none, and a
# tick that gets past the reads clears the record.
skip_alerts() { grep -c '^notify: Deploys are waiting for the release lock$' /tmp/notify.log || true; }
: >/tmp/notify.log; echo current >/tmp/ad-busy
autodeploy || fail "a first skip failed auto-deploy: $(cat /tmp/ad-out.log)"
autodeploy || fail "a second skip failed auto-deploy: $(cat /tmp/ad-out.log)"
[[ "$(skip_alerts)" == 0 ]] || fail "skips under six hours sent an alert: $(cat /tmp/notify.log)"
[[ "$(stat -c '%a %U' /var/lib/vps-deploy/auto-skip)" == "600 root" ]] || fail "the skip record is not root 600: $(stat -c '%a %U' /var/lib/vps-deploy/auto-skip)"
[[ ! -e /var/lib/vps-deploy/auto-skip.tmp ]] || fail "the skip record's write left a .tmp behind"
read -r since alerted </var/lib/vps-deploy/auto-skip
[[ "$alerted" == 0 && $(( $(date +%s) - since )) -lt 60 ]] || fail "the skip record does not hold when the skips began: $(cat /var/lib/vps-deploy/auto-skip)"
echo "$(( $(date +%s) - 6 * 3600 - 60 )) 0" >/var/lib/vps-deploy/auto-skip
autodeploy || fail "the skip past six hours failed auto-deploy: $(cat /tmp/ad-out.log)"
[[ "$(skip_alerts)" == 1 ]] || fail "the first skip past six hours did not send exactly one alert: $(cat /tmp/notify.log)"
grep -q 'sudo lslocks | grep vps-release.lock' /tmp/notify.log || fail "the skip alert does not say how to find the lock's holder"
autodeploy || fail "a later skip failed auto-deploy: $(cat /tmp/ad-out.log)"
[[ "$(skip_alerts)" == 1 ]] || fail "a later skip sent the alert again: $(cat /tmp/notify.log)"
[[ ! -s /tmp/ad.log ]] || fail "a skip deployed"
rm -f /tmp/ad-busy
autodeploy || fail "the clean tick after the alert failed: $(cat /tmp/ad-out.log)"
[[ ! -e /var/lib/vps-deploy/auto-skip ]] || fail "a clean tick did not clear the skip record"
[[ "$(skip_alerts)" == 1 ]] || fail "the clean tick sent the skip alert"
# A repository that cannot be read (69) is a quiet stop with a journal line. A
# deploy that ended for that reason is the same; any other failure is not.
: >/tmp/notify.log; echo $A2 >/tmp/ad-remote; echo fetch >/tmp/ad-offline
autodeploy || fail "a fetch without contact failed auto-deploy (the unit would alert): $(cat /tmp/ad-out.log)"
[[ ! -s /tmp/ad.log && ! -s /tmp/notify.log ]] || fail "a fetch without contact deployed or alerted"
grep -q 'could not be read, so this run changes nothing' /tmp/ad-out.log || fail "a fetch without contact left no journal line: $(cat /tmp/ad-out.log)"
echo prepare >/tmp/ad-offline; echo 69 >/tmp/ad-rc
autodeploy || fail "a deploy without contact failed auto-deploy: $(cat /tmp/ad-out.log)"
grep -q 'No new commit was deployed' /tmp/ad-out.log || fail "a deploy without contact left no journal line: $(cat /tmp/ad-out.log)"
# The live release was brought up again without contact: no commit is announced.
for rc in 0 4 6; do
  echo "$rc" >/tmp/ad-rc; : >/tmp/notify.log
  autodeploy || fail "bringing the live release up without contact ($rc) failed auto-deploy: $(cat /tmp/ad-out.log)"
  [[ ! -s /tmp/notify.log ]] || fail "a commit was announced that was not deployed ($rc): $(cat /tmp/notify.log)"
done
echo 1 >/tmp/ad-rc
if autodeploy; then fail "a bring-up that failed without contact did not fail auto-deploy"; fi
rm -f /tmp/ad-offline
if autodeploy; then fail "a deploy that failed for another reason did not fail auto-deploy"; fi
rm -f /tmp/ad-rc; echo $A1 >/tmp/ad-remote
# PR #20 review F3: a held read that fails (not the lock) fails the unit,
# and nothing is deployed.
touch /tmp/ad-held-fail
if autodeploy; then fail "a failing held read did not fail auto-deploy"; fi
[[ ! -s /tmp/ad.log ]] || fail "auto-deploy deployed although its held read failed"
rm -f /tmp/ad-held-fail
# The daily check of the mounted files. A difference brings the live release up
# again once, also while the newest commit is held. An answer
# that is not complete sends one alert until a check succeeds, and what it
# found still counts.
rm -f /var/lib/vps-deploy/journal/current /var/lib/vps-deploy/mounts-{checked,unread}
unread_alerts() { grep -c '^notify: Mounted files could not be checked$' /tmp/notify.log || true; }
for tip in $A1 $A2; do
  echo "$tip" >/tmp/ad-remote; echo $A2 >/tmp/ad-held; rm -f /var/lib/vps-deploy/mounts-checked
  printf 'app\tapps/x/f\nend\n' >/tmp/stale-answer; : >/tmp/notify.log
  autodeploy || fail "auto-deploy failed with a container to repair: $(cat /tmp/ad-out.log)"
  grep -q '^vps-deploy --auto$' /tmp/ad.log || fail "auto-deploy did not repair the live release (tip ${tip:0:1}): $(cat /tmp/ad-out.log)"
  [[ ! -s /tmp/notify.log ]] || fail "a repair was announced as a new commit: $(cat /tmp/notify.log)"
  rm -f /var/lib/vps-deploy/mounts-checked.tmp; touch -d '2 days ago' /var/lib/vps-deploy/mounts-checked
  autodeploy || fail "auto-deploy failed after a repair: $(cat /tmp/ad-out.log)"
  [[ ! -s /tmp/ad.log ]] || fail "auto-deploy acted twice on the same difference"
done
again() { rm -f /var/lib/vps-deploy/mounts-checked; autodeploy || fail "auto-deploy failed without an answer: $(cat /tmp/ad-out.log)"; }
: >/tmp/notify.log; : >/tmp/stale-answer; again; again
[[ "$(unread_alerts)" == 1 ]] || fail "an empty answer did not send one alert: $(cat /tmp/notify.log)"
mv /usr/local/sbin/vps-deploy-stale-mounts /tmp/stale.stub; again
[[ "$(unread_alerts)" == 1 ]] || fail "a missing check sent a second alert"
rm -f /var/lib/vps-deploy/mounts-unread; again
[[ "$(unread_alerts)" == 2 ]] || fail "a missing check sent no alert"
mv /tmp/stale.stub /usr/local/sbin/vps-deploy-stale-mounts
printf 'app\tapps/x/f\n' >/tmp/stale-answer; again
grep -q '^vps-deploy --auto$' /tmp/ad.log || fail "what an incomplete answer found was not repaired"
rm -f /tmp/stale-answer; again
[[ ! -e /var/lib/vps-deploy/mounts-unread ]] || fail "a check that succeeded left the record of the failed one"
rm -f /var/lib/vps-deploy/mounts-checked
rm -f /var/lib/vps-deploy/journal/current
rm -f /tmp/ad-current /tmp/ad-remote /tmp/ad-held /tmp/ad-reads.log
if [[ -n "$section_last" ]]; then echo "$section_last" >/var/lib/vps-deploy/last-deployed; else rm -f /var/lib/vps-deploy/last-deployed; fi
printf '%s\n' "$section_env" >/etc/vps-scaffold/release.env; rm -f /var/lib/vps-deploy/auto-retry
mv -f /usr/local/sbin/vps-release.real /usr/local/sbin/vps-release
mv -f /usr/local/sbin/vps-deploy.real /usr/local/sbin/vps-deploy
ok "auto-deploy finishes an unfinished deploy (a record, the bring-up marker, or a live release never brought up) without a new commit, retries a never-brought-up release once, ignores the engine's files when the engine is off, and reads exits 1, 4, 5, 6 and 7 rightly, skips a tick quietly while the release lock is busy, alerts once when the skips pass six hours, and fails on a held read that fails"

echo "all vps-deploy checks passed"

