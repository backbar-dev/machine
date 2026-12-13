#!/usr/bin/env bash
# deploy-gate.sh — the deploy gate's half of the security mutation catalogue.
#
# Runs as root in a throwaway Ubuntu container, with the repository mounted
# at /r (run.sh starts it):
#   docker run --rm -v "$PWD":/r:ro ubuntu:24.04 bash /r/scripts/mutations/deploy-gate.sh MODE
#
# It installs the real vps-release with signature checking on, a trusted
# signing key in /etc/ssh/allowed_signers, and root's mirror holding one
# commit made according to MODE:
#   signed     signed by the trusted key (the baseline: the gate must accept)
#   unsigned   not signed at all
#   untrusted  signed by a key that allowed_signers does not name
# Then it asks the gate to verify that commit, as vps-release does before
# every deploy and rollback (verify, through `vps-release recheck`). It exits
# 0 when the gate accepted the commit and 1 when it refused it; any other
# status means the test itself broke.
set -euo pipefail
# A failure while setting up is the test breaking, never the gate refusing.
trap 'echo "deploy-gate: the test itself failed at line $LINENO" >&2; exit 3' ERR
mode="${1:-}"
[[ "$mode" =~ ^(signed|unsigned|untrusted)$ ]] || { echo "usage: deploy-gate.sh signed|unsigned|untrusted" >&2; exit 2; }
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq >/dev/null && apt-get install -y -qq git openssh-client util-linux >/dev/null
install -m 0755 /r/ansible/roles/deploy-user/files/vps-release /usr/local/sbin/vps-release

# Root's configuration, as the deploy-user role writes it.
install -d -m 0755 /etc/vps-scaffold /etc/ssh
printf 'REPO_URL=https://example.invalid/server.git\nBRANCH=main\nKEEP=3\nVERIFY_SIGNATURE=1\n' >/etc/vps-scaffold/release.env
ssh-keygen -q -t ed25519 -N '' -C trusted -f /root/trusted
ssh-keygen -q -t ed25519 -N '' -C stranger -f /root/stranger
printf 'operator@example.org namespaces="git" %s\n' "$(cut -d' ' -f1,2 /root/trusted.pub)" >/etc/ssh/allowed_signers

# One commit, made as MODE says, in a work repository; then root's mirror
# receives it as a fetch would.
git config --global init.defaultBranch main
git config --global user.email operator@example.org
git config --global user.name operator
mkdir -p /srv/work && cd /srv/work && git init -q
echo "services: {}" >docker-compose.yml && git add .
case "$mode" in
  signed) git -c gpg.format=ssh -c user.signingkey=/root/trusted.pub commit -q -S -m release ;;
  untrusted) git -c gpg.format=ssh -c user.signingkey=/root/stranger.pub commit -q -S -m release ;;
  unsigned) git commit -q -m release ;;
esac
commit="$(git rev-parse HEAD)"
install -d -m 0700 /var/lib/vps-deploy
git init -q --bare /var/lib/vps-deploy/repo.git
git push -q /var/lib/vps-deploy/repo.git "main:refs/remotes/origin/main"

# A prepared release of that commit, as vps-release prepare leaves it.
dest="/opt/deploy-releases/$commit"
install -d -m 0755 "$dest"
printf 'commit=%s\n' "$commit" >"$dest/.release"

rc=0; out="$(vps-release recheck "$dest" 2>&1)" || rc=$?
if [[ $rc -eq 0 ]]; then
  echo "deploy-gate: the gate accepted the $mode commit"
  exit 0
fi
# Only the gate's own refusal counts; any other error is the test breaking.
if [[ "$out" == *"is not a verified signed commit"* ]]; then
  echo "deploy-gate: the gate refused the $mode commit: $out"
  exit 1
fi
echo "deploy-gate: vps-release failed for another reason: $out" >&2
exit 3
