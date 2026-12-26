#!/usr/bin/env bash
# The first deploy of a new server, with what the play installed. Run inside
# the scenario's container by verify.yml:
#
#   first-deploy.sh ENGINE_VERSION [SCAFFOLD_COMMIT]
#
# The server repository holds Machine's Caddy and two small public apps, one of
# them declared in backbar.yaml. After the deploys the release must still match
# its manifest, and the second app's files are restored from a backup. The
# scaffold is SCAFFOLD_COMMIT, or the head of Machine's main. Only two things
# are not a new server's: the repository is on this machine, reached over ssh
# as GitHub would be, and a drill box's marker lets the scaffold be a commit
# that is on a branch of Machine.
set -euo pipefail
version="$1" scaffold="${2:-}"
machine=https://github.com/backbar-dev/machine
fail() { echo "FAIL: $*"; exit 1; }

[[ "$(/usr/local/sbin/vps-deployd version)" == "$version" ]] || fail "the installed engine is not $version"
grep -q '^  exec /usr/local/sbin/vps-deployd deploy' /usr/local/sbin/vps-deploy || fail "vps-deploy does not hand the deploy to the engine"
systemctl is-enabled -q vps-deploy-resume.service vps-data-snapshot-expiry.timer || fail "the engine's units are not enabled"

# --- The repository -------------------------------------------------------------
install -d -m 0700 /root/.ssh
cat /etc/vps-scaffold/deploy-key.pub >>/root/.ssh/authorized_keys
chmod 0600 /root/.ssh/authorized_keys
ssh-keyscan -t ed25519 127.0.0.1 2>/dev/null >/etc/vps-scaffold/known_hosts
[[ -s /etc/vps-scaffold/known_hosts ]] || fail "sshd does not answer"
sed -i 's#^REPO_URL=.*#REPO_URL=ssh://root@127.0.0.1/srv/origin.git#' /etc/vps-scaffold/release.env
touch /etc/vps-scaffold/drill-box
[[ -n "$scaffold" ]] || scaffold="$(git ls-remote "$machine" refs/heads/main | cut -f1)"

git init -q --bare -b main /srv/origin.git
git init -q -b main /srv/work
cd /srv/work
git config user.email molecule@example.invalid
git config user.name molecule
git config gpg.format ssh
git config user.signingkey /root/signing
git config commit.gpgsign true
git submodule add -q "$machine" scaffold
git -C scaffold fetch -q origin "$scaffold"
git -C scaffold checkout -q "$scaffold"
image="$(sed -n 's/^ *image: \(caddy:[^ ]*\)$/\1/p' scaffold/docker/caddy.base.yml | sort -u)"
mkdir -p apps/hello
cat >apps/hello/docker-compose.yml <<YML
services:
  hello:
    image: $image
    command: ["caddy", "respond", "--listen", ":8080", "hello from the first deploy"]
    user: "65532:65532"
    cap_drop: [ALL]
    cap_add: [NET_BIND_SERVICE]
    security_opt: [no-new-privileges:true]
    read_only: true
    tmpfs: [/tmp, /data, /config]
    restart: unless-stopped
    mem_limit: 128m
    pids_limit: 128
    healthcheck:
      test: ["CMD", "wget", "-qO-", "http://127.0.0.1:8080/"]
      interval: 5s
YML
# shellcheck disable=SC2016  # {$DOMAIN} is Caddy's placeholder, not the shell's
printf '# scaffold-lint: public -- this repository has no gateway\nhello.{$DOMAIN} {\n\treverse_proxy hello:8080 {\n\t\timport strip_auth_cookie\n\t}\n}\n' >apps/hello/hello.caddy
mkdir -p apps/files
cat >apps/files/backbar.yaml <<'YML'
backbar: 1
name: files
title: Files
site:
  port: 8080
  health: { command: [CMD, nc, -z, 127.0.0.1, "8080"] }
run:
  command: [httpd, -f, -p, "8080", -h, /data]
data: { class: none }
storage:
  - { path: /data, kind: data, backup: files }
routes:
  - { path: /**, methods: [GET], who: public }
YML
cat >apps/files/backbar-decisions.yaml <<'YML'
backbar-decisions: 1
image: busybox:1.38.0@sha256:a46257e06c82ad85242d0d38077d0a52d9896389ca60a1a59d3463db586e5fa4
grants:
  public:
    - { path: /**, methods: [GET], why: "the scenario reads the files" }
YML
python3 scaffold/scripts/server/render-backbar-compose.py files >/dev/null
printf 'include:\n  - scaffold/docker/caddy.base.yml\n  - .generated/caddy/networks.yml\n  - apps/hello/docker-compose.yml\n  - apps/files/docker-compose.yml\n' >docker-compose.yml
# The gateway defines these snippets on a real server, and there is none here.
printf '(strip_auth_cookie) {\n\theader_up -Cookie\n}\n(strip_public) {\n\theader_up -Cookie\n}\n(strip_client_identity) {\n\trequest_header -Remote-*\n}\n' >Caddyfile
# These names resolve to this machine but have no certificate, as on a new
# server whose DNS records have just arrived.
printf 'DOMAIN=myserver.test\n' >.env
grep -q hello.myserver.test /etc/hosts || echo '127.0.0.1 hello.myserver.test files.myserver.test' >>/etc/hosts
bash scaffold/docker/render-caddy-routes.sh >/dev/null
git add -A -f
git commit -qm "The first commit"
git push -q /srv/origin.git main
commit="$(git rev-parse HEAD)"
cd /

# --- The deploy -----------------------------------------------------------------
/usr/local/sbin/vps-dns-arrival hold 192.0.2.10
rc=0
/usr/local/sbin/vps-deploy || rc=$?
[[ $rc -eq 0 ]] || fail "the first deploy exited $rc"
/usr/local/sbin/vps-deployd status | python3 -c '
import json, sys
r = json.load(sys.stdin)
assert (r["state"], r["new_head"]) == ("committed", sys.argv[1]), (r["state"], r["new_head"])
' "$commit" || fail "the engine's journal does not show this commit as deployed"
[[ "$(cat /var/lib/vps-deploy/last-deployed)" == "$commit" ]] || fail "the commit is not recorded as deployed"
answer="$(curl -fsSk -m 10 https://hello.myserver.test/)" || fail "the site does not answer"
[[ "$answer" == "hello from the first deploy" ]] || fail "the site answers: $answer"

# A second deploy, while the server still waits for its certificates. The site is
# no longer new, so only the wait keeps the public check from failing.
rc=0
/usr/local/sbin/vps-deploy || rc=$?
[[ $rc -eq 0 ]] || fail "a deploy while the server waits for its DNS records exited $rc"
/usr/local/sbin/vps-deployd status | grep -q 'vps-dns-arrival still waits' || fail "the public check was not left out while the server waits"
if systemctl is-active -q vps-deploy-watch.service; then fail "the engine's deploy started the shell's watch"; fi

# --- The release after the deploys ------------------------------------------------
# The deploy has read the app's backbar.yaml with the release's own Python, and
# has left the release as its manifest lists it.
release="$(readlink -f /opt/deploy)"
[[ -f "$release/apps/files/backbar.yaml" && "$(docker ps -q --filter name=deploy-files-1 --filter health=healthy)" ]] || fail "the app declared in backbar.yaml does not run"
/usr/local/sbin/vps-release verify || fail "the release differs from its manifest after a deploy"
[[ -z "$(find "$release" -name '*.pyc')" ]] || fail "the deploy left bytecode in the release"

# --- One app is restored from its backup ------------------------------------------
# The restore of a sign-in gateway starts with the same comparison (vps-release
# verify DIR). There is no gateway here, so it is made beside the restore.
scaffold="$release/scaffold"
python3 /srv/work/scaffold/scripts/host-tools.py install /usr/local/bin restic >/dev/null
install -d -m 0700 /opt/backup /etc/restic /etc/restic/services /var/lib/vps-backup
install -m 0700 "$scaffold"/ansible/roles/backup/files/{restore.sh,restore-files.py,sqlite-live.py} /opt/backup/
data="$(docker volume inspect -f '{{.Mountpoint}}' deploy_files_app_data)"
: >/etc/restic/config.env
printf 'SERVICE_NAME=files\nRESTIC_REPOSITORY=/srv/restic\nRESTIC_PASSWORD=molecule\nBACKUP_PATHS=%s\n' "$data" >/etc/restic/services/files.env
export RESTIC_REPOSITORY=/srv/restic RESTIC_PASSWORD=molecule
restic init -q
echo "before the backup" >"$data/note.txt"
restic backup -q --tag files-files "$data"
echo "after the backup" >"$data/note.txt"
/usr/local/sbin/vps-release verify "$release" || fail "the release differs from its manifest before a restore"
RESTORE_NO_CONFIRM=true /opt/backup/restore.sh --service files || fail "the restore of one app failed"
[[ "$(cat "$data/note.txt")" == "before the backup" ]] || fail "the restore did not put the app's file back"
[[ "$(docker ps -q --filter name=deploy-files-1)" ]] || fail "the app does not run after its restore"
/usr/local/sbin/vps-release verify || fail "the release differs from its manifest after a restore"
rc=0
/usr/local/sbin/vps-deploy || rc=$?
[[ $rc -eq 0 ]] || fail "a deploy after the restore exited $rc"
/usr/local/sbin/vps-release verify || fail "the release differs from its manifest after the deploy that follows a restore"
echo "the first deploy passed"
