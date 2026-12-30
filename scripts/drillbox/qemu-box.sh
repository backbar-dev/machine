#!/usr/bin/env bash
# qemu-box.sh: make a KVM virtual machine that stands in for a drill box on a
# GitHub runner, which has KVM and no cloud account. The upgrade test uses it
# (upgrade-test.sh), and so does the first run test (first-run-test.sh);
# lima-box.sh is the same thing for a maintainer's laptop.
#
#   scripts/drillbox/qemu-box.sh up DIR     boot the Ubuntu image pinned in
#                                           scripts/cis/lima.yaml, let root in
#                                           with a key made for this run, and
#                                           write DIR/box.json
#   scripts/drillbox/qemu-box.sh down DIR   stop the VM and delete DIR
#
# Needs qemu-system-x86, qemu-utils, cloud-image-utils and a usable /dev/kvm.
# It skips image verification, as lima-box.sh does (build.sh).
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
cmd=${1:-} DIR=${2:-}
[[ $DIR == /?* ]] || { echo "usage: qemu-box.sh up|down DIR (an absolute path)" >&2; exit 2; }
PORT=${QEMU_BOX_PORT:-2222}
MEMORY=${QEMU_BOX_MEMORY:-3072}  # megabytes

case $cmd in
  up)
    [[ -w /dev/kvm ]] || { echo "qemu-box.sh: /dev/kvm is not usable here" >&2; exit 2; }
    [[ ! -e $DIR ]] || { echo "qemu-box.sh: $DIR already exists" >&2; exit 2; }
    mkdir -p "$DIR"
    chmod 0700 "$DIR"
    read -r url digest < <(python3 -I - "$REPO/scripts/cis/lima.yaml" <<'PY'
import sys, yaml
image, = [i for i in yaml.safe_load(open(sys.argv[1]))["images"] if i["arch"] == "x86_64"]
print(image["location"], image["digest"].removeprefix("sha256:"))
PY
)
    curl -fsSL --retry 3 --proto '=https' -o "$DIR/image.img" "$url"
    echo "$digest  $DIR/image.img" | sha256sum -c --quiet -
    qemu-img create -q -f qcow2 -F qcow2 -b "$DIR/image.img" "$DIR/disk.qcow2" 25G
    ssh-keygen -q -t ed25519 -N '' -C backbar-drill-qemu -f "$DIR/id_ed25519"
    cat >"$DIR/user-data" <<YAML
#cloud-config
disable_root: false
users:
  - name: root
    ssh_authorized_keys:
      - $(cat "$DIR/id_ed25519.pub")
YAML
    printf 'instance-id: drill-qemu\nlocal-hostname: drill-qemu\n' >"$DIR/meta-data"
    cloud-localds "$DIR/seed.img" "$DIR/user-data" "$DIR/meta-data"
    # The disk is thrown away, so nothing waits for it to be written.
    qemu-system-x86_64 -name drill-qemu -machine q35,accel=kvm -cpu host -smp 2 -m "$MEMORY" \
      -drive "file=$DIR/disk.qcow2,if=virtio,format=qcow2,discard=unmap,cache=unsafe" \
      -drive "file=$DIR/seed.img,if=virtio,format=raw,readonly=on" \
      -netdev "user,id=n0,hostfwd=tcp:127.0.0.1:$PORT-:22" -device virtio-net-pci,netdev=n0 \
      -device virtio-rng-pci -display none -serial "file:$DIR/console.log" \
      -daemonize -pidfile "$DIR/qemu.pid"
    python3 -I - "$DIR" "$PORT" <<'PY'
import json, os, sys
d, port = sys.argv[1], int(sys.argv[2])
host = "drill-qemu"
b = {"run": "qemu", "server_name": host, "ipv4": "127.0.0.1", "ssh_port": port, "ssh_user": "root", "ssh_host": host,
     "ssh_config": f"{d}/ssh_config", "key_path": f"{d}/id_ed25519", "known_hosts": f"{d}/known_hosts", "type": "qemu",
     "location": "this computer", "expires_at": "when qemu-box.sh down runs", "extra_users": "", "skip_image_verify": True}
cfg = f"""Host {host}
  HostName 127.0.0.1
  Port {port}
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
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(text)
PY
    # The first contact records the host key, once. The ssh_config does not
    # accept a new key by itself, as an operator's does not.
    for _ in {1..60}; do
      ! ssh -F "$DIR/ssh_config" -o StrictHostKeyChecking=accept-new -l root drill-qemu true >/dev/null 2>&1 || break
      sleep 5
    done
    [[ -s $DIR/known_hosts ]] || { echo "qemu-box.sh: the box did not answer SSH within 5 minutes" >&2; exit 1; }
    echo "$DIR/box.json"
    ;;
  down)
    [[ -f $DIR/qemu.pid ]] || { echo "qemu-box.sh: no VM in $DIR" >&2; exit 2; }
    kill "$(cat "$DIR/qemu.pid")" 2>/dev/null || true
    rm -rf -- "${DIR:?}"
    ;;
  *) echo "usage: qemu-box.sh up|down DIR" >&2; exit 2 ;;
esac
