#!/usr/bin/env bash
# access-guard-drill.sh: runs ON a drill box, as root, for the txn-change stage
# of drill-rebuild.sh (docs/maintainers/drill-boxes.md). It holds what has to
# happen on the box; the stage itself, on the maintainer's computer, judges
# the result from outside.
#
#   access-guard-drill.sh hash          print one hash of the access configuration
#                                       the access guard snapshots, to compare
#                                       before and after a revert
#   access-guard-drill.sh rotate-key PUBKEY   name a new admin key in the play variables
#   access-guard-drill.sh harm NAME     do the harm named, then hold it for
#                                       $HOLD seconds (30 by default), so that
#                                       the stage can see from outside that it bites
#
# Harms: sshd (a bad directive in sshd_config, ssh restarted on it), firewall
# (the rule that allows port 22 removed, so the default deny closes it; ufw refuses to insert a deny beside an existing rule for the port), keys (admin's authorized_keys
# emptied). Nothing here runs anywhere but a disposable box.
set -euo pipefail
[[ -f /etc/backbar-drillbox ]] || { echo "access-guard-drill: this is not a drill box (/etc/backbar-drillbox)" >&2; exit 2; }
HOLD=${HOLD:-30}
case ${1:-} in
  hash-noufw)
    # As "hash", without the firewall's files, which ufw may rewrite at boot.
    {
      find /etc/ssh/sshd_config /etc/ssh/sshd_config.d /etc/sudoers /etc/sudoers.d /etc/pam.d /etc/security \
        /etc/docker/daemon.json /home/admin/.ssh/authorized_keys /home/deploy/.ssh/authorized_keys \
        -type f -print0 2>/dev/null | sort -z | xargs -0 sha256sum
      getent passwd admin deploy; getent group sudo docker
    } | sha256sum | cut -d' ' -f1 ;;
  hash)
    {
      find /etc/ssh/sshd_config /etc/ssh/sshd_config.d /etc/sudoers /etc/sudoers.d /etc/pam.d /etc/security \
        /etc/ufw /etc/default/ufw /etc/docker/daemon.json /home/admin/.ssh/authorized_keys \
        /home/deploy/.ssh/authorized_keys -type f -print0 2>/dev/null | sort -z | xargs -0 sha256sum
      getent passwd admin deploy; getent group sudo docker
    } | sha256sum | cut -d' ' -f1 ;;
  harm)
    case ${2:-} in
      sshd)
        printf '\nBrokenDirective yes\n' >>/etc/ssh/sshd_config
        systemctl restart ssh.service || true ;;
      firewall) ufw delete allow 22/tcp >/dev/null ;;
      keys) : >/home/admin/.ssh/authorized_keys ;;
      sudoers)
        # admin loses the file that grants it sudo; deploy's extra grant is tightened (removed) in the same play.
        grep -l '^admin[[:space:]]' /etc/sudoers.d/* 2>/dev/null | xargs -r rm -f
        rm -f /etc/sudoers.d/zz-drill-extra ;;
      *) echo "access-guard-drill: no harm named ${2:-}" >&2; exit 2 ;;
    esac
    sleep "$HOLD" ;;
  caddy-up)
    # Something answers on 127.0.0.1:80, so the guard's caddy check passes before the change.
    systemd-run --quiet --unit=drill-fake-caddy -- python3 -m http.server 80 --bind 127.0.0.1 --directory /var/empty >/dev/null
    for _ in $(seq 1 20); do curl -s -o /dev/null -m 2 http://127.0.0.1/ && exit 0; sleep 1; done
    echo "the stand-in for Caddy did not start" >&2; exit 1
    ;;
  caddy-down) systemctl stop drill-fake-caddy.service ;;
  sudoers-extra)
    printf 'deploy ALL=(root) NOPASSWD: /usr/bin/true\n' > /etc/sudoers.d/zz-drill-extra
    chmod 0440 /etc/sudoers.d/zz-drill-extra
    visudo -cf /etc/sudoers.d/zz-drill-extra >/dev/null
    ;;
  sudoers-tighten) rm -f /etc/sudoers.d/zz-drill-extra ;;
  rotate-key)
    # The inventory change: the drill box's play variables name a new admin key.
    python3 -I - "${2:?a public key}" <<'PY'
import re, sys
p = "/root/cis-scan-vars.yml"
t = open(p).read()
t, n = re.subn(r"^deploy_admin_public_key:.*$", 'deploy_admin_public_key: "' + sys.argv[1] + '"', t, flags=re.M)
assert n == 1, "no deploy_admin_public_key line"
open(p, "w").write(t)
PY
    ;;
  *) echo "usage: access-guard-drill.sh hash | harm sshd|firewall|keys | rotate-key PUBKEY" >&2; exit 2 ;;
esac
