#!/usr/bin/env bash
# lima-box.sh: make a Lima VM that stands in for a Hetzner drill box, for a
# dry run of the provisioning half without a Hetzner account (docs/maintainers/drill-boxes.md).
#
#   scripts/drillbox/lima-box.sh up NAME     create the VM from make cis-scan's
#                                            image, let root in with a key made
#                                            for this run, and print box.json
#   scripts/drillbox/lima-box.sh reboot NAME restart the VM and point the
#                                            run's ssh_config at its new port
#   scripts/drillbox/lima-box.sh down NAME   delete the VM and the run's files
#
# The box.json has the same fields as drillbox up's, plus a reboot_command
# (Lima's VM stops, rather than restarts, when its guest reboots) and Lima's
# own user in extra_users, which the build keeps able to sign in so that
# limactl can still manage the VM. It also skips image verification, whose
# full reinstall broke a Lima VM's file system on 2026-12-07 (build.sh). Then:
#
#   scripts/drillbox/drill-rebuild.sh --box <run dir>/box.json
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
cmd=${1:-} NAME=${2:-}
[[ $NAME =~ ^[a-z0-9][a-z0-9-]{0,29}$ ]] || { echo "usage: lima-box.sh up|reboot|down NAME (a-z, 0-9 and -)" >&2; exit 2; }
VM=drillbox-$NAME
DIR=${DRILLBOX_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/backbar/drillbox}/lima-$NAME

case $cmd in
  up)
    command -v limactl >/dev/null || { echo "lima-box.sh: needs Lima (limactl)" >&2; exit 2; }
    rm -rf "$DIR"
    mkdir -p "$DIR"
    chmod 0700 "$DIR"
    ssh-keygen -q -t ed25519 -N '' -C "backbar-drill-lima-$NAME" -f "$DIR/id_ed25519"
    limactl create --tty=false --name "$VM" "$REPO/scripts/cis/lima.yaml" >&2
    limactl start "$VM" >&2
    # Root takes the run's key, as Hetzner puts it in root's authorized_keys.
    limactl shell --workdir / "$VM" sudo bash -c 'install -d -m 0700 /root/.ssh && install -m 0600 /dev/stdin /root/.ssh/authorized_keys' \
      <"$DIR/id_ed25519.pub"
    port=$(limactl list --format '{{.SSHLocalPort}}' "$VM")
    LIMA_BOX_SCRIPT="$HERE/lima-box.sh" python3 -I - "$DIR" "$NAME" "$VM" "$port" <<'PY'
import json, os, sys, time
d, name, vm, port = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
host = "drill-lima-" + name
b = {"run": "lima-" + name, "server_id": 0, "server_name": vm, "ipv4": "127.0.0.1", "ssh_port": port,
     "ssh_user": "root", "ssh_host": host, "ssh_config": f"{d}/ssh_config", "key_path": f"{d}/id_ed25519",
     "known_hosts": f"{d}/known_hosts", "type": "lima", "location": "this computer",
     "expires": int(time.time()) + 12 * 3600, "expires_at": "when lima-box.sh down runs",
     "extra_users": "lima", "skip_image_verify": True,
     "reboot_command": f"bash {os.environ['LIMA_BOX_SCRIPT']} reboot {name}"}
cfg = f"""# Written by lima-box.sh for the Lima VM {vm}.
Host {host}
  HostName 127.0.0.1
  Port {port}
  User root
  IdentityFile {b['key_path']}
  IdentitiesOnly yes
  UserKnownHostsFile {b['known_hosts']}
  HostKeyAlias {host}
  BatchMode yes
  ConnectTimeout 15
  ServerAliveInterval 15
  ServerAliveCountMax 8
  LogLevel ERROR
"""
for path, text in ((b["ssh_config"], cfg), (f"{d}/box.json", json.dumps(b, indent=2) + "\n")):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.write(fd, text.encode())
    os.close(fd)
PY
    # The first contact records the host key, once. The ssh_config does not
    # accept a new key by itself, as an operator's does not.
    for _ in {1..60}; do
      ! ssh -F "$DIR/ssh_config" -o StrictHostKeyChecking=accept-new -l root "drill-lima-$NAME" true >/dev/null 2>&1 || break
      sleep 5
    done
    [[ -s $DIR/known_hosts ]] || { echo "lima-box.sh: the box did not answer SSH within 5 minutes" >&2; exit 1; }
    cat "$DIR/box.json"
    ;;
  reboot)
    # Lima pins the first host key it saw, and a restart can move the
    # forwarded SSH port, so its pin is cleared and the run's ssh_config
    # follows the new port.
    rm -f "$HOME/.lima/$VM/ssh.known_hosts"
    limactl restart "$VM" >&2
    port=$(limactl list --format '{{.SSHLocalPort}}' "$VM")
    sed -i.bak "s/^  Port .*/  Port $port/" "$DIR/ssh_config" && rm -f "$DIR/ssh_config.bak"
    ;;
  down)
    limactl delete -f "$VM" >/dev/null 2>&1 || true
    rm -rf "$DIR"
    echo "deleted the Lima VM $VM and $DIR" >&2
    ;;
  *) echo "usage: lima-box.sh up|reboot|down NAME" >&2; exit 2 ;;
esac
