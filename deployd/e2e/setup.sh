#!/usr/bin/env bash
# The end-to-end rig for vps-deployd (docs/deploy-engine.md, "Testing"). Runs as root inside
# a throwaway Ubuntu 24.04 VM (deployd/e2e/run.sh starts one with Lima); never
# on a server. It builds a made-up server repo with two apps from
# Gas, one on blue/green ("web") and one recreated in place
# ("plain"), behind the scaffold's Caddy and no gateway, served to the VM's
# own vps-release over ssh from a local bare repository, with signed commits.
#
#   sudo bash setup.sh <scaffold-commit> <path-to-vps-base-template> <path-to-vps-deployd>
#
# The scaffold commit must be on a branch of backbar-dev/machine on
# GitHub (vps-release fetches the scaffold from there) and must carry the
# admin-socket Caddy (run-caddy.sh, caddy.base.yml).
set -euo pipefail
scaffold_commit="$1" base="$2" engine="$3"
[[ $EUID -eq 0 ]] || { echo "setup.sh: run as root" >&2; exit 1; }
[[ "$scaffold_commit" =~ ^[0-9a-f]{40}$ ]] || { echo "setup.sh: give the scaffold commit" >&2; exit 1; }
E=/root/e2e
mkdir -p "$E"
export DEBIAN_FRONTEND=noninteractive

# Docker from Docker's own repository, as the scaffold's docker role installs
# it (Ubuntu's compose refuses the include layout the scaffold uses).
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu noble stable" >/etc/apt/sources.list.d/docker.list
apt-get update -qq
apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-compose-plugin docker-buildx-plugin \
  git python3-jinja2 curl jq openssh-server >/dev/null
systemctl enable --now docker ssh >/dev/null

# The slices caddy.base.yml and the template's compose name.
for s in vps-noswap vps-noswap-front; do
  printf '[Slice]\n' >"/etc/systemd/system/$s.slice"
done
systemctl daemon-reload

# A local registry, so the compose files pin images by digest as on a server.
docker rm -f e2e-registry >/dev/null 2>&1 || true
docker run -d --restart always --name e2e-registry -p 127.0.0.1:5000:5000 registry:2.8.3 >/dev/null

# Two builds of the template app that differ only in their release ID, so
# every deploy changes the image and X-Release says which one answered.
if [[ ! -d "$E/tpl" ]]; then
  git clone -q https://github.com/backbar-dev/gas "$E/tpl"
fi
data_label() { printf 'run.backbar.data=sha256:%s' "$(printf %s "$1" | sha256sum | cut -d" " -f1)"; }
for r in r1 r2; do
  docker build -q --label "$(data_label starter)" --build-arg RELEASE_ID="e2e-$r" -t "localhost:5000/starter:$r" "$E/tpl" >/dev/null
  docker push -q "localhost:5000/starter:$r" >/dev/null
  docker image inspect --format '{{index .RepoDigests 0}}' "localhost:5000/starter:$r" >"$E/image-$r"
done

# The records app (recordsapp/, CRM-008 and HB-031): r1 and r2 are the same
# schema with different release IDs; r2a adds a nullable column; r2b renames
# a column the earlier builds read; rbad is r1 under another release ID, for
# the deploy whose candidate never becomes ready. The builds with the first
# schema carry its data fingerprint. r2a and r2b carry none, as a vendor's
# image. rlie is r2b with the first schema's fingerprint, which is false.
for spec in r1:v1:v1 r2:v1:v1 r2a:v2a: r2b:v2b: rlie:v2b:v1 rbad:v1:v1; do
  IFS=: read -r r schema form <<<"$spec"
  label=(); [[ -z "$form" ]] || label=(--label "$(data_label "records-$form")")
  docker build -q --network host "${label[@]}" --build-arg SCHEMA="$schema" --build-arg RELEASE_ID="e2e-$r" \
    -t "localhost:5000/records:$r" "$base/deployd/e2e/recordsapp" >/dev/null
  docker push -q "localhost:5000/records:$r" >/dev/null
  docker image inspect --format '{{index .RepoDigests 0}}' "localhost:5000/records:$r" >"$E/records-$r"
done

# The git server: a bare repository reached over ssh as user git, with the
# deploy key and pinned host key in root's /etc/vps-scaffold, as on a server.
id git >/dev/null 2>&1 || useradd -m -s /bin/bash git
install -d -m 0755 /etc/vps-scaffold
[[ -f /etc/vps-scaffold/deploy-key ]] || ssh-keygen -q -t ed25519 -N '' -f /etc/vps-scaffold/deploy-key
chmod 0600 /etc/vps-scaffold/deploy-key
install -d -o git -g git -m 0700 /home/git/.ssh
install -o git -g git -m 0600 /etc/vps-scaffold/deploy-key.pub /home/git/.ssh/authorized_keys
cat /root/.ssh/id_ed25519.pub >>/home/git/.ssh/authorized_keys 2>/dev/null || true
for _ in $(seq 1 30); do
  ssh-keyscan -t ed25519 127.0.0.1 2>/dev/null | grep -v "^#" >/etc/vps-scaffold/known_hosts 2>/dev/null || true
  [[ -s /etc/vps-scaffold/known_hosts ]] && break
  sleep 1
done
[[ -s /etc/vps-scaffold/known_hosts ]] || { echo "setup.sh: sshd did not answer" >&2; exit 1; }
rm -rf /home/git/server.git && runuser -u git -- git init -q --bare -b main /home/git/server.git

# A signing key for the made-up server repo, trusted by the root store.
[[ -f "$E/signing" ]] || ssh-keygen -q -t ed25519 -N '' -C e2e -f "$E/signing"
printf 'e2e@example.test %s\n' "$(cut -d' ' -f1,2 "$E/signing.pub")" >/etc/ssh/allowed_signers
install -d -m 0700 /etc/vps-scaffold/gnupg

# The scaffold's helpers, installed as the deploy-user role would.
files="$base/ansible/roles/deploy-user/files"
install -m 0755 "$files/vps-release" /usr/local/sbin/vps-release
install -m 0755 "$files/vps-release-bind-check" /usr/local/sbin/vps-release-bind-check
install -m 0755 "$files/vps-deploy-probes" /usr/local/sbin/vps-deploy-probes
install -m 0755 "$files/vps-secrets-render" /usr/local/sbin/vps-secrets-render
# The stack gate both deploy paths run; the engine refuses to deploy without
# it. It runs the release's own render checks with python3 and docker.
install -m 0750 "$files/vps-deploy-stack-gate" /usr/local/sbin/vps-deploy-stack-gate
install -m 0750 "$files/vps-deploy-stale-mounts" /usr/local/sbin/vps-deploy-stale-mounts
# ... and the privilege check it runs from root's own copy.
install -d -m 0755 /usr/local/lib/vps-scaffold
install -m 0755 "$files/vps-compose-project" /usr/local/lib/vps-scaffold/vps-compose-project
install -d -m 0755 /usr/local/lib/vps-scaffold/compose-bin
ln -sfn ../vps-compose-project /usr/local/lib/vps-scaffold/compose-bin/docker
install -m 0644 "$base/docker/caddy.host.yml" /usr/local/lib/vps-scaffold/caddy.host.yml
install -m 0644 "$base/ansible/files/compose-audit/check-compose-hardening.py" /usr/local/lib/vps-scaffold/check-compose-hardening.py
install -m 0644 "$base/scripts/server/check-caddy-adapt.sh" /usr/local/lib/vps-scaffold/check-caddy-adapt.sh
install -m 0750 "$engine" /usr/local/sbin/vps-deployd
printf '#!/bin/sh\nexit 0\n' >/usr/local/sbin/vps-git-heal && chmod 0755 /usr/local/sbin/vps-git-heal
# The notifier writes to a log the run reads.
cat >/usr/local/bin/vps-notify <<'EOF'
#!/bin/sh
printf '%s [%s] %s\n%s\n\n' "$(date -u +%FT%TZ)" "$3" "$1" "$2" >>/root/e2e/notify.log
EOF
chmod 0755 /usr/local/bin/vps-notify
python3 - "$base" <<'PY'
import jinja2, sys
base = sys.argv[1]
env = jinja2.Environment()
env.filters["bool"] = lambda v: v if isinstance(v, bool) else str(v).lower() in ("true", "1", "yes")
t = base + "/ansible/roles/deploy-user/templates/"
vars = dict(deploy_release_tree=True, deploy_engine="deployd", deploy_verify_signature=True, deploy_user="deploy",
            deploy_branch="main", deploy_release_repo_url="ssh://git@127.0.0.1/home/git/server.git",
            deploy_release_keep=3, deploy_probe_rollback=True, deploy_engine_min_free_mb=1024,
            deploy_engine_min_free_inodes=50000, deploy_engine_memory_reserve_mb=128,
            deploy_engine_verify_external=True, ansible_managed="e2e", deploy_heavy_lock_wait_sec=2700)
open("/usr/local/sbin/vps-deploy", "w").write(env.from_string(open(t + "vps-deploy.j2").read()).render(**vars))
open("/etc/vps-scaffold/release.env", "w").write(env.from_string(open(t + "release.env.j2").read()).render(**vars))
PY
chmod 0750 /usr/local/sbin/vps-deploy
chmod 0600 /etc/vps-scaffold/release.env
grep -q 'exec /usr/local/sbin/vps-deployd' /usr/local/sbin/vps-deploy || { echo "setup.sh: the wrapper does not hand over to the engine" >&2; exit 1; }

# The made-up server repo.
W="$E/server"
rm -rf "$W" && mkdir -p "$W" && cd "$W"
git init -q -b main
git config user.email e2e@example.test && git config user.name e2e
git config gpg.format ssh && git config user.signingkey "$E/signing" && git config commit.gpgsign true
git submodule add -q https://github.com/backbar-dev/machine scaffold
git -C scaffold fetch -q origin "$scaffold_commit" && git -C scaffold checkout -q "$scaffold_commit"
# The rig has no gateway, so it defines the one snippet its routes import,
# the gateway catalogue's strip_auth_cookie, itself.
cat >Caddyfile <<'EOF'
{
	local_certs
}

(strip_auth_cookie) {
	header_up Cookie "(^|;\s*)(__Secure-)?vps_auth_session=[^;]*" ""
	header_up Cookie "(^|;\s*)(__Host-)?backbar-session=[^;]*" ""
}
EOF
printf 'DOMAIN=e2e.test\n' >.env
cat >docker-compose.yml <<'EOF'
include:
  - scaffold/docker/caddy.base.yml
  - .generated/caddy/networks.yml
  - apps/web/docker-compose.yml
  - apps/plain/docker-compose.yml
  - apps/records/docker-compose.yml
EOF
app_compose() {  # app_compose NAME IMAGE EXTRA-LABELS [PROXY-PREFIX]
  # Gas needs the address Caddy binds on this app's network. The route
  # renderer assigns Caddy .2 on each declared /24.
  local proxy=${4:-}
  mkdir -p "apps/$1"
  cat >"apps/$1/docker-compose.yml" <<EOF
${proxy:+# scaffold-proxy-subnet: $proxy.0/24}
services:
  $1:
    image: $2
    restart: unless-stopped
    user: "65532:65532"
    cap_drop: [ALL]
    security_opt: [no-new-privileges:true]
    read_only: true
    tmpfs: [/tmp]
    environment:
      PUBLIC_URL: https://$1.e2e.test
      EMAIL_BACKEND: "off"
${proxy:+      BACKBAR_PROXY_ADDRESS: $proxy.2}
    volumes:
      - $1_data:/data
    cgroup_parent: vps-noswap.slice
    mem_limit: 128m
    pids_limit: 128
    stop_grace_period: 20s
    healthcheck:
      test: ["CMD", "/app", "-healthcheck"]
      interval: 15s
      timeout: 5s
      retries: 3
      start_period: 120s
$3
volumes:
  $1_data:
EOF
}
bg_labels='    labels:
      vps-scaffold.deploy.strategy: blue-green
      vps-scaffold.deploy.drain: "30"'
app_compose web "$(cat "$E/image-r1")" "$bg_labels" 10.232.201
app_compose plain "$(cat "$E/image-r1")" "" 10.232.202
# The records app: blue/green where the images carry the same fingerprint.
app_compose records "$(cat "$E/records-r1")" '    labels:
      vps-scaffold.deploy.strategy: blue-green
      vps-scaffold.deploy.drain: "30"'
sed -i 's#^      EMAIL_BACKEND: "off"$#      EMAIL_BACKEND: "off"\n      FAIL_ROOT: "0"\n      NEVER_READY: "0"#' apps/records/docker-compose.yml
# Each app's route, public (the rig has no gateway), rendered by the
# scaffold's own renderer: the stack gate checks .generated/caddy against a
# fresh render, so the rig must not write it by hand.
# shellcheck disable=SC2016  # {$DOMAIN} is Caddy's placeholder, not the shell's
for a in web plain records; do
  printf '# scaffold-lint: public -- the end-to-end rig has no gateway\n%s.{$DOMAIN} {\n\treverse_proxy %s:8080 {\n\t\timport strip_auth_cookie\n\t}\n}\n' "$a" "$a" >"apps/$a/$a.caddy"
done
bash scaffold/docker/render-caddy-routes.sh
git add -A && git commit -qm "e2e: web (blue/green), plain and records on r1"
git remote add origin ssh://git@127.0.0.1/home/git/server.git
GIT_SSH_COMMAND="ssh -i /etc/vps-scaffold/deploy-key -o UserKnownHostsFile=/etc/vps-scaffold/known_hosts" git push -q origin main

# The names are deliberately not in DNS or /etc/hosts: the probes and the
# load generator reach Caddy on 127.0.0.1 by name, and the external layer
# reports the names as not in public DNS, as for a server behind no DNS.

echo "setup.sh: ready. First deploy:"
/usr/local/sbin/vps-deploy
