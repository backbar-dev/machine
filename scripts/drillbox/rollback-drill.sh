#!/usr/bin/env bash
# The automatic rollback drill (docs/15-release-tree.md, "The health wait, the
# watch and the limits (owner decision, 2026-12-10)"). It runs on a drill test box, as root, with Docker installed:
#
#   scripts/drillbox/drillbox test . --need docker -- \
#     bash scripts/drillbox/rollback-drill.sh SCAFFOLD_COMMIT
#
# SCAFFOLD_COMMIT is a pushed commit of Machine that carries the code under
# test: the drill's release tree takes it as its scaffold, which a drill box
# may do from any branch.
#
# The rig is real where the rollback is: the vps-deploy wrapper rendered from
# its template, the real vps-release and vps-deploy-watch, the heavy-operation
# lock, Docker Compose with `up --wait`, systemd's transient unit and a
# local git origin reached over ssh. Three things are stand-ins, because the box
# has no Caddy, gateway or ntfy: the acceptance probes (one request to the app's
# local port), the notifier (it appends to a file) and the secrets renderer.
set -euo pipefail
SCAFFOLD=${1:?usage: rollback-drill.sh SCAFFOLD_COMMIT}
[[ $SCAFFOLD =~ ^[0-9a-f]{40}$ ]] || { echo "the scaffold commit must be 40 hex digits" >&2; exit 2; }
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
NOTIFY=/var/log/drill-notify.log
pass=0
say() { printf '%s drill: %s\n' "$(date +%H:%M:%S)" "$*"; }
fail() { say "FAIL: $*"; echo "--- notices"; cat "$NOTIFY" 2>/dev/null || true; exit 1; }
ok() { pass=$((pass + 1)); say "PASS: $*"; }

export DEBIAN_FRONTEND=noninteractive
apt-get update -qq >/dev/null
apt-get install -y -qq git python3-jinja2 curl openssh-client openssh-server util-linux >/dev/null
command -v docker >/dev/null || fail "Docker is not installed (use --need docker)"
docker compose version >/dev/null 2>&1 || apt-get install -y -qq docker-compose-v2 >/dev/null 2>&1 \
  || apt-get install -y -qq docker-compose-plugin >/dev/null 2>&1 || true
docker compose version >/dev/null 2>&1 || fail "Docker Compose is not installed"

# --- The real pieces ---------------------------------------------------------
files=$HERE/ansible/roles/deploy-user/files
install -d /usr/local/sbin /usr/local/bin /etc/vps-scaffold /var/lib/vps-deploy
install -m 0755 "$files/vps-release" /usr/local/sbin/vps-release
install -m 0750 "$files/vps-deploy-watch" /usr/local/sbin/vps-deploy-watch
install -m 0755 "$HERE/ansible/roles/host-apply/files/vps-heavy-lock" /usr/local/sbin/vps-heavy-lock
python3 - "$HERE" <<'PY'
import sys, jinja2
env = jinja2.Environment()
env.filters["bool"] = lambda v: v if isinstance(v, bool) else str(v).lower() in ("true", "1", "yes")
src = open(sys.argv[1] + "/ansible/roles/deploy-user/templates/vps-deploy.j2").read()
out = env.from_string(src).render(deploy_release_tree=True, deploy_verify_signature=False, deploy_user="deploy",
                                  deploy_branch="main", deploy_heavy_lock_wait_sec=120)
open("/usr/local/sbin/vps-deploy", "w").write(out)
PY
chmod 0750 /usr/local/sbin/vps-deploy
id deploy >/dev/null 2>&1 || useradd -m -s /bin/bash deploy

# --- The stand-ins -----------------------------------------------------------
: >"$NOTIFY"
cat >/usr/local/bin/vps-notify <<EOF
#!/bin/sh
printf '== %s\n%s\n\n' "\$1" "\$2" >>$NOTIFY
EOF
cat >/usr/local/sbin/vps-deploy-probes <<'EOF'
#!/bin/bash
# One request to the app's local port, in place of the acceptance probes.
if curl -fsS -m 3 http://127.0.0.1:18080/ >/dev/null 2>&1; then exit 0; fi
[[ -n "${VPS_DEPLOY_PROBES_FAILED_FILE:-}" ]] && echo "app.drill.invalid (127.0.0.1:18080)" >"$VPS_DEPLOY_PROBES_FAILED_FILE"
exit 1
EOF
printf '#!/bin/sh\nexit 0\n' >/usr/local/sbin/vps-deploy-stack-gate
printf '#!/bin/sh\nexit 0\n' >/usr/local/sbin/vps-secrets-render
printf '#!/bin/sh\nexit 0\n' >/usr/local/sbin/vps-release-bind-check
printf '#!/bin/sh\nexit 0\n' >/usr/local/sbin/vps-git-heal
chmod 0755 /usr/local/bin/vps-notify /usr/local/sbin/vps-deploy-probes /usr/local/sbin/vps-deploy-stack-gate \
  /usr/local/sbin/vps-secrets-render /usr/local/sbin/vps-release-bind-check /usr/local/sbin/vps-git-heal

# --- A local origin over ssh, and a server repo with one small app -----------
systemctl start ssh >/dev/null 2>&1 || systemctl start sshd
ssh-keygen -q -t ed25519 -N '' -f /etc/vps-scaffold/deploy-key
install -d -m 0700 /root/.ssh
cat /etc/vps-scaffold/deploy-key.pub >>/root/.ssh/authorized_keys; chmod 600 /root/.ssh/authorized_keys
ssh-keyscan 127.0.0.1 >/etc/vps-scaffold/known_hosts 2>/dev/null
touch /etc/vps-scaffold/drill-box
printf 'REPO_URL=ssh://root@127.0.0.1/srv/origin.git\nBRANCH=main\nKEEP=3\nVERIFY_SIGNATURE=0\nPROBE_ROLLBACK=1\n' >/etc/vps-scaffold/release.env
git config --global user.email drill@example.org; git config --global user.name drill
git config --global init.defaultBranch main
git init -q --bare /srv/origin.git
mkdir -p /srv/work && cd /srv/work && git init -q
printf '[submodule "scaffold"]\n\tpath = scaffold\n\turl = https://github.com/backbar-dev/machine\n' >.gitmodules
git update-index --add --cacheinfo "160000,$SCAFFOLD,scaffold"
git remote add origin /srv/origin.git   # pushed by path; the box reads it over ssh
# MODE good: serves. MODE bad: exits two seconds after it starts, so the health
# wait fails. MODE late: serves and passes the health wait, then exits after a
# minute and restarts, which is a failure that shows only after the deploy.
# The side service is never touched by a deploy; it restarts itself
# once, to show that an earlier restart does not count.
# IMAGE and DECLARE (yes or no) let a release change the app's image without
# declaring that the previous version can read its data.
write_compose() {  # write_compose MODE [IMAGE [DECLARE]]
  local image=${2:-busybox:1.36} labels='    labels:
      vps-scaffold.deploy.migration: none'
  [[ ${3:-yes} == yes ]] || labels=''
  cat >docker-compose.yml <<EOF
name: deploy
services:
  side:
    image: busybox:1.36
    # It exits once, soon after it first starts, so its restart count is 1 for
    # the rest of the drill.
    command: ["sh", "-c", "if [ ! -f /once ]; then touch /once; sleep 3; exit 1; fi; while true; do sleep 3600; done"]
    restart: unless-stopped
  app:
    image: $image
$labels
    environment:
      MODE: $1
    command:
      - sh
      - -c
      - 'echo ok >/index.html; httpd -p 8080; case "\$\$MODE" in bad) sleep 2; exit 1;; late) sleep 60; exit 1;; *) while true; do sleep 3600; done;; esac'
    ports: ["127.0.0.1:18080:8080"]
    restart: unless-stopped
    healthcheck:
      test: ["CMD", "wget", "-qO-", "http://127.0.0.1:8080/"]
      interval: 2s
      timeout: 2s
      retries: 2
EOF
}
ship() {  # ship MODE LABEL [IMAGE [DECLARE]]: commit the app in that mode and push
  cd /srv/work; write_compose "$1" "${3:-busybox:1.36}" "${4:-yes}"; echo "$2" >label.txt
  git add -A >/dev/null; git commit -qm "$2" || return 1; git push -q -f origin main || return 1
  git rev-parse HEAD
}
live() { sed -n 's/^commit=//p' /opt/deploy/.release; }
held() { /usr/local/sbin/vps-release held; }
notices() { grep -c '^== ' "$NOTIFY" || true; }
served() { curl -fsS -m 3 http://127.0.0.1:18080/ >/dev/null 2>&1; }
cd /

# --- 1. A good release deploys ----------------------------------------------
good=$(ship good "drill: good release")
/usr/local/sbin/vps-deploy >/tmp/d1.log 2>&1 || { cat /tmp/d1.log; fail "the good release did not deploy"; }
[[ $(live) == "$good" ]] || fail "the live release is not the good commit"
served || fail "the good release does not answer"
[[ $(notices) == 0 ]] || fail "a good deploy sent a notice"
ok "a good release deploys and answers (live ${good:0:7})"
sleep 5; systemctl stop vps-deploy-watch.service 2>/dev/null || true   # the drill drives the watch itself below

# --- 2. A release whose app fails its health wait ----------------------------
bad=$(ship bad "drill: release whose app fails health")
rc=0; /usr/local/sbin/vps-deploy --auto >/tmp/d2.log 2>&1 || rc=$?
[[ $rc == 7 ]] || { cat /tmp/d2.log; fail "the failing release exited $rc, not 7"; }
[[ $(live) == "$good" ]] || fail "/opt/deploy did not return to the good release (live $(live))"
served || fail "the good release does not answer after the rollback"
[[ $(held) == "$bad" ]] || fail "the failed commit is not held"
[[ $(notices) == 1 ]] || fail "expected one notice, found $(notices)"
grep -q "^== Deploy did not become healthy: rolled back to ${good:0:7}$" "$NOTIFY" || fail "the notice title is wrong"
ok "a release whose app fails health is rolled back to ${good:0:7}, held, and announced once"
rc=0; /usr/local/sbin/vps-deploy --auto >/tmp/d2b.log 2>&1 || rc=$?
[[ $rc == 3 && $(live) == "$good" ]] || fail "the poll did not skip the held commit (exit $rc)"
ok "the held commit is not retried by the poll (exit 3)"

# --- 3. A fix deploys and clears the hold ------------------------------------
# The untouched side container restarted once when it first started, so its
# restart count is above zero when the watch starts.
for _ in $(seq 1 20); do
  [[ $(docker inspect -f '{{.RestartCount}}' deploy-side-1) -ge 1 ]] && break; sleep 1
done
[[ $(docker inspect -f '{{.RestartCount}}' deploy-side-1) -ge 1 ]] \
  || { docker inspect -f '{{.State.Status}} {{.RestartCount}} {{json .HostConfig.RestartPolicy}}' deploy-side-1; fail "the side container was not restarted"; }
fix=$(ship good "drill: the fix")
/usr/local/sbin/vps-deploy --auto >/tmp/d3.log 2>&1 || { cat /tmp/d3.log; fail "the fix did not deploy"; }
[[ $(live) == "$fix" && -z $(held) ]] || fail "the fix is not live, or the hold remains"
ok "a newer commit deploys and clears the hold (live ${fix:0:7})"
systemctl is-active --quiet vps-deploy-watch.service || fail "the watch was not started for the fix"
: >"$NOTIFY"
/usr/local/sbin/vps-deploy --watch="$fix" >/tmp/d3w.log 2>&1 || { cat /tmp/d3w.log; fail "the watch rolled back for a restart that came before the deploy"; }
[[ $(live) == "$fix" && $(notices) == 0 && -z $(held) ]] || fail "a container restarted before the deploy tripped the watch"
ok "item 1: the watch ignores an untouched container that restarted before the deploy"
# Item 2: the watch gives up quietly behind a busy lock, and stands down when late.
( flock /run/vps-heavy.lock sleep 12 ) & sleep 1
rc=0; VPS_DEPLOY_WATCH_LOCK_WAIT=2 /usr/local/sbin/vps-deploy --watch="$fix" >/tmp/d3l.log 2>&1 || rc=$?
wait
[[ $rc == 75 && $(notices) == 0 ]] || fail "the watch behind a busy lock exited $rc or sent a notice"
touch -d '3 hours ago' /var/lib/vps-deploy/last-deployed
rc=0; /usr/local/sbin/vps-deploy --watch="$fix" >/tmp/d3s.log 2>&1 || rc=$?
touch /var/lib/vps-deploy/last-deployed
[[ $rc == 3 && $(live) == "$fix" && $(notices) == 0 ]] || fail "a watch hours late acted (exit $rc)"
ok "item 2: the watch gives up quietly behind a busy lock (75), and stands down hours late (3)"
systemctl stop vps-deploy-watch.service 2>/dev/null || true

# --- 3b. A failed health wait that the rule does not allow rolling back ------
# The app's image changes and the service declares nothing, so the previous
# version may not read its data. Run by auto-deploy itself: it must leave the
# release live, hold it, and send one notice, not a second from the unit.
install -m 0755 "$files/auto-deploy" /usr/local/sbin/auto-deploy
: >"$NOTIFY"
refused=$(ship bad "drill: image change with no declaration, failing" busybox:1.35 no)
rc=0; /usr/local/sbin/auto-deploy >/tmp/d3b.log 2>&1 || rc=$?
[[ $rc == 0 ]] || { tail -20 /tmp/d3b.log; fail "auto-deploy exited $rc, so its unit would raise a second alert"; }
[[ $(live) == "$refused" && $(held) == "$refused" ]] || fail "the refused release is not live and held"
[[ $(notices) == 1 ]] || fail "expected one notice, found $(notices)"
grep -q "^== Deploy did not become healthy and was not rolled back$" "$NOTIFY" || fail "the notice title is wrong"
ok "item 3: a failed health wait that cannot be rolled back raises one notice, and auto-deploy exits 0"
fix2=$(ship good "drill: the second fix")
/usr/local/sbin/auto-deploy >/tmp/d3c.log 2>&1 || { tail -20 /tmp/d3c.log; fail "the second fix did not deploy"; }
[[ $(live) == "$fix2" && -z $(held) ]] || fail "the second fix is not live"
fix=$fix2
systemctl stop vps-deploy-watch.service 2>/dev/null || true

# --- 4. A late failure: healthy at the deploy, failing a minute later --------
: >"$NOTIFY"
late=$(ship late "drill: release that fails after going live")
/usr/local/sbin/vps-deploy --auto >/tmp/d4.log 2>&1 || { cat /tmp/d4.log; fail "the late-failing release should pass its deploy"; }
[[ $(live) == "$late" ]] || fail "the late-failing release is not live"
systemctl is-active --quiet vps-deploy-watch.service || fail "the post-deploy watch was not started"
ok "the late-failing release passed its health wait and probes, and the watch is running"
say "waiting for the watch (checks at 2, 5 and 10 minutes after the deploy)"
# The switch comes first and the notice last, so wait for the notice.
for _ in $(seq 1 100); do [[ $(notices) -ge 1 ]] && break; sleep 5; done
sleep 3
[[ $(live) == "$fix" ]] || fail "the watch did not roll back to the fix (live $(live))"
[[ $(held) == "$late" ]] || fail "the watch did not hold the late-failing commit"
[[ $(notices) == 1 ]] || fail "expected one notice from the watch, found $(notices)"
! grep -q "side-1" "$NOTIFY" || fail "the notice names the side container, which the deploy did not touch"
grep -q "^== Deploy failed after going live: rolled back to ${fix:0:7}$" "$NOTIFY" || fail "the watch's notice title is wrong"
served || fail "the fix does not answer after the watch's rollback"
ok "the watch caught the late failure, rolled back to ${fix:0:7}, held ${late:0:7} and announced it once"

# --- 5. The race: a newer deploy lands while an older watch waits ------------
: >"$NOTIFY"
r1=$(ship good "drill: race 1"); /usr/local/sbin/vps-deploy >/tmp/d5a.log 2>&1 || fail "race 1 did not deploy"
r2=$(ship good "drill: race 2"); /usr/local/sbin/vps-deploy >/tmp/d5b.log 2>&1 || fail "race 2 did not deploy"
systemctl stop vps-deploy-watch.service 2>/dev/null || true
docker stop deploy-app-1 >/dev/null     # the live release (race 2) now fails its probes
! served || fail "the app should be stopped"
VPS_DEPLOY_WATCH_STEPS="0 0" /usr/local/sbin/vps-deploy-watch "$r1" >/tmp/d5c.log 2>&1 || true
[[ $(live) == "$r2" && -z $(held) && $(notices) == 0 ]] || fail "the stale watch for race 1 acted on race 2 (live $(live))"
grep -q "has nothing to do" /tmp/d5c.log || fail "the stale watch did not say it stood down"
ok "an older watch stood down: the newer deploy was left alone, with no hold and no notice"

say "all $pass drill checks passed"
echo "--- notices sent during the drill"; cat "$NOTIFY"
