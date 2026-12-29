#!/usr/bin/env bash
# world.sh: the network and the outside services of the whole-journey test
# (journey.py), on a throwaway GitHub runner.
#
#   world.sh up DIR             make the network and start the stand-ins
#   world.sh vm DIR NAME LAST   boot a blank Ubuntu server at 192.88.99.LAST
#   world.sh cut DIR NAME       switch the server off and on, as a power cut does
#   world.sh destroy DIR NAME   stop the server and delete its disk
#   world.sh stop DIR           stop the stand-ins, so that their files are complete
#   world.sh logs DIR           keep the logs in DIR/log
#
# The runner is the router. The servers sit on a bridge with addresses that no
# provider uses and that every program takes for public ones (192.88.99.0/24,
# RFC 7526). The product's scripts meet the stand-ins at the real hostnames,
# because the runner answers DNS for them and its own certificate authority is
# in the trust store of the server and of the operator's computer. Nothing in
# the product is told that this is a test. DNS answers only for the stand-ins
# and for allowed-hosts.txt with its aliases, and the router forwards only to the addresses
# that those answers held.
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]] || {
  echo "world.sh changes the network and the users of a GitHub-hosted runner, and runs nowhere else." >&2; exit 2; }
cmd=${1:-} WORLD=${2:-}
[[ $WORLD == /?* ]] || { echo "usage: world.sh up|vm|cut|destroy|stop|logs DIR ..." >&2; exit 2; }
ROUTER=192.88.99.1 STAND_INS=192.88.99.2 NET=192.88.99.0/24 BRIDGE=br-journey OPERATOR=journey-op
export WORLD ROUTER STAND_INS
WORLD_UID=$(id -u) WORLD_GID=$(id -g)
export WORLD_UID WORLD_GID

# The hosts of allowed-hosts.txt, and the names that they stand for now. A
# server's resolver asks for such a name by itself once it has learnt it.
allowed_hosts() {
  local up=$1 host alias
  while read -r host; do
    echo "$host"
    while read -r alias; do
      case .${alias%.} in
        *.s3.amazonaws.com | *".s3.$S3_REGION.amazonaws.com" | *".s3.dualstack.$S3_REGION.amazonaws.com")
          echo "world.sh: $host stands for ${alias%.}, which belongs to the stand-in for S3" >&2 ;;
        *) echo "${alias%.}" ;;
      esac
    done < <(dig +short +time=2 +tries=3 "@$up" "$host" A | grep -E '^[^ ;]+\.$')
  done < <(grep -v '^#' "$HERE/allowed-hosts.txt") | sort -u
}

network() {
  local up host
  sudo ip link add "$BRIDGE" type bridge
  sudo ip address add "$ROUTER/24" dev "$BRIDGE"
  sudo ip address add "$STAND_INS/24" dev "$BRIDGE"
  sudo ip link set "$BRIDGE" up
  docker network create --driver bridge -o "com.docker.network.bridge.name=$OPERATOR" journey-operator >/dev/null
  sudo sysctl -q -w net.ipv4.ip_forward=1
  # Docker drops what it did not start, unless its own chain for this accepts it.
  sudo iptables -I DOCKER-USER -i "$BRIDGE" -j ACCEPT
  sudo iptables -I DOCKER-USER -o "$BRIDGE" -j ACCEPT
  sudo nft -f - <<NFT
table inet journey {
  set allowed { type ipv4_addr; }
  chain pre {
    type nat hook prerouting priority -110;
    iifname { "$BRIDGE", "$OPERATOR" } ip daddr != $NET meta l4proto { tcp, udp } th dport 53 dnat ip to $ROUTER:53
    iifname { "$BRIDGE", "$OPERATOR" } ip daddr $STAND_INS tcp dport 22 dnat ip to $STAND_INS:2022
    iifname { "$BRIDGE", "$OPERATOR" } ip daddr != $NET tcp dport 22 dnat ip to $STAND_INS:2022
  }
  chain forward {
    type filter hook forward priority -10;
    iifname != { "$BRIDGE", "$OPERATOR" } accept
    ct state established,related accept
    ip daddr $NET accept
    ip daddr @allowed tcp dport { 80, 443 } accept
    ip daddr @allowed udp dport 123 accept
    log prefix "journey refused: " counter reject
  }
  chain post {
    type nat hook postrouting priority 100;
    iifname "$BRIDGE" oifname != "$BRIDGE" masquerade
  }
}
NFT
  up=$(awk '$1 == "nameserver" { print $2; exit }' /run/systemd/resolve/resolv.conf)
  allowed_hosts "$up" >"$WORLD/allowed-hosts"
  {
    cat <<CONF
interface=$BRIDGE
listen-address=$ROUTER
bind-interfaces
no-resolv
no-hosts
filter-AAAA
cache-size=2000
log-queries
log-facility=$WORLD/log/dns.log
pid-file=$WORLD/dnsmasq.pid
dhcp-range=192.88.99.0,static,255.255.255.0
dhcp-option=option:router,$ROUTER
dhcp-option=option:dns-server,$ROUTER
dhcp-hostsfile=$WORLD/dhcp
addn-hosts=$WORLD/records
local=/$DOMAIN/amazonaws.com/ntfy.sh/hc-ping.com/api.github.com/acme.journey.internal/$MAIL_HOST/
address=/amazonaws.com/ntfy.sh/hc-ping.com/api.github.com/acme.journey.internal/$MAIL_HOST/$STAND_INS
CONF
    while read -r host; do
      printf 'server=/%s/%s\nnftset=/%s/4#inet#journey#allowed\n' "$host" "$up" "$host"
    done <"$WORLD/allowed-hosts"
  } >"$WORLD/dnsmasq.conf"
  # Only for a Machine commit that is not released yet. The front passes
  # everything else at github.com on to GitHub.
  if [[ -d $WORLD/machine.git ]]; then
    echo "$STAND_INS github.com" >"$WORLD/machine-record"
    echo "addn-hosts=$WORLD/machine-record" >>"$WORLD/dnsmasq.conf"
    setsid python3 -I "$HERE/github.py" machine 127.0.0.1:7082 "$WORLD/machine.git" >>"$WORLD/log/github-machine.log" 2>&1 </dev/null &
  fi
  : >"$WORLD/dhcp"
  touch "$WORLD/records"
  sudo dnsmasq --conf-file="$WORLD/dnsmasq.conf"
}

authority() {
  # The rebuilt server trusts the authority of the server that it replaces.
  [[ -f $WORLD/tls/ca.key ]] || openssl req -x509 -newkey rsa:2048 -nodes -days 7 -subj "/CN=Journey test authority" -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -keyout "$WORLD/tls/ca.key" -out "$WORLD/tls/ca.pem" 2>/dev/null
  openssl req -newkey rsa:2048 -nodes -subj "/CN=Journey stand-ins" -keyout "$WORLD/tls/stand-ins.key" -out "$WORLD/tls/stand-ins.csr" 2>/dev/null
  local names="" n
  for n in "s3.amazonaws.com" "s3.$S3_REGION.amazonaws.com" "s3.dualstack.$S3_REGION.amazonaws.com"; do names+="DNS:$n,DNS:*.$n,"; done
  printf 'subjectAltName=%sDNS:ntfy.sh,DNS:hc-ping.com,DNS:api.github.com,DNS:github.com,DNS:acme.journey.internal,DNS:%s\nextendedKeyUsage=serverAuth\n' "$names" "$MAIL_HOST" >"$WORLD/tls/san"
  openssl x509 -req -in "$WORLD/tls/stand-ins.csr" -CA "$WORLD/tls/ca.pem" -CAkey "$WORLD/tls/ca.key" -CAcreateserial -days 7 \
    -extfile "$WORLD/tls/san" -out "$WORLD/tls/stand-ins.pem" 2>/dev/null
  chmod 0644 "$WORLD"/tls/*  # throwaway keys, read by containers that run as other users
}

# GitHub: an API of the few requests that the scripts make, and Git over SSH
# that knows each deploy key and lets a read-only one read only.
github() {
  sudo install -d -m 0755 /etc/journey-git
  # A rebuild meets the same GitHub, so its host key comes with the backup.
  [[ -f $WORLD/github/host_key ]] || ssh-keygen -q -t ed25519 -N '' -C journey-git -f "$WORLD/github/host_key"
  sudo install -m 0600 "$WORLD/github/host_key" /etc/journey-git/host_key
  sudo install -m 0755 "$HERE/github.py" /usr/local/sbin/journey-github
  sudo useradd --system --create-home --shell /bin/sh git
  sudo usermod -p '*' git  # no password, and not locked, which sshd would refuse
  sudo chown -R git "$WORLD/github/repos"
  printf 'STATE=%s\n' "$WORLD/github" | sudo tee /etc/journey-git/env >/dev/null
  sudo tee /etc/journey-git/sshd_config >/dev/null <<CONF
ListenAddress $STAND_INS:2022
HostKey /etc/journey-git/host_key
PidFile /run/journey-git.pid
AuthorizedKeysFile none
AuthorizedKeysCommand /usr/local/sbin/journey-github key %t %k
AuthorizedKeysCommandUser nobody
AllowUsers git
PasswordAuthentication no
KbdInteractiveAuthentication no
UsePAM no
CONF
  sudo install -d -m 0755 /run/sshd
  sudo /usr/sbin/sshd -f /etc/journey-git/sshd_config -E "$WORLD/log/git-ssh.log"
  STATE="$WORLD/github" setsid python3 -I "$HERE/github.py" api 127.0.0.1:7081 >>"$WORLD/log/github-api.log" 2>&1 </dev/null &
  echo $! >"$WORLD/github-api.pid"
}

case $cmd in
  up)
    # DOMAIN, MAIL_HOST, MAIL_USER, MAIL_PASSWORD, S3_REGION, S3_KEY_ID and S3_SECRET come from journey.py.
    sudo apt-get update -qq
    sudo apt-get install -y -qq --no-install-recommends qemu-system-x86 qemu-utils cloud-image-utils bind9-dnsutils dnsmasq-base nftables openssh-server socat >/dev/null
    sudo chmod 0666 /dev/kvm
    mkdir -p "$WORLD"/{log,s3/data,s3/meta,vm,github/repos}
    chmod 0777 "$WORLD/log"
    mkdir -p "$WORLD/tls"
    chmod a+rX "$WORLD" "$WORLD/tls" "$WORLD/github" "$WORLD/s3"
    network
    authority
    github
    docker compose -f "$HERE/compose.yml" up -d --quiet-pull
    for _ in {1..60}; do
      ! curl -fsSk https://127.0.0.1:15000/roots/0 -o "$WORLD/tls/acme-root.pem" 2>/dev/null || break
      sleep 1
    done
    grep -q BEGIN "$WORLD/tls/acme-root.pem"
    sudo cp "$WORLD/tls/ca.pem" /usr/local/share/ca-certificates/journey.crt
    sudo cp "$WORLD/tls/acme-root.pem" /usr/local/share/ca-certificates/journey-acme.crt
    sudo update-ca-certificates >/dev/null 2>&1
    ;;
  vm)
    name=$3 last=$4 dir="$WORLD/vm/$3" mac="52:54:00:58:63:$(printf %02x "$4")"
    mkdir -m 0700 "$dir"
    if [[ ! -f $WORLD/vm/image.img ]]; then
      read -r url digest < <(python3 - "$REPO/scripts/cis/lima.yaml" <<'PY'
import sys, yaml
image, = [i for i in yaml.safe_load(open(sys.argv[1]))["images"] if i["arch"] == "x86_64"]
print(image["location"], image["digest"].removeprefix("sha256:"))
PY
)
      curl -fsSL --retry 3 --proto '=https' -o "$WORLD/vm/image.img" "$url"
      echo "$digest  $WORLD/vm/image.img" | sha256sum -c --quiet -
    fi
    qemu-img create -q -f qcow2 -F qcow2 -b "$WORLD/vm/image.img" "$dir/disk.qcow2" 25G
    # What a provider does for a new server: root's key from the person who
    # rents it. The two authorities stand for the public ones that every
    # Ubuntu server trusts.
    { printf '#cloud-config\ndisable_root: false\nusers:\n  - name: root\n    ssh_authorized_keys:\n      - %s\nca_certs:\n  trusted:\n' "$(cat "$WORLD/root-key.pub")"
      for f in ca acme-root; do printf '    - |\n'; sed 's/^/      /' "$WORLD/tls/$f.pem"; done; } >"$dir/user-data"
    printf 'instance-id: %s\nlocal-hostname: %s\n' "$name" "$name" >"$dir/meta-data"
    cloud-localds "$dir/seed.img" "$dir/user-data" "$dir/meta-data"
    echo "$mac,192.88.99.$last" >>"$WORLD/dhcp"
    sudo kill -HUP "$(sudo cat "$WORLD/dnsmasq.pid")"
    sudo ip tuntap add "tap-$last" mode tap user "$(id -un)"
    sudo ip link set "tap-$last" master "$BRIDGE" up
    qemu-system-x86_64 -name "$name" -machine q35,accel=kvm -cpu host -smp 2 -m 2048 \
      -drive "file=$dir/disk.qcow2,if=virtio,format=qcow2,discard=unmap" \
      -drive "file=$dir/seed.img,if=virtio,format=raw,readonly=on" \
      -netdev "tap,id=n0,ifname=tap-$last,script=no,downscript=no" -device "virtio-net-pci,netdev=n0,mac=$mac" \
      -device virtio-rng-pci -display none -serial "file:$WORLD/log/console-$name.log" \
      -monitor "unix:$dir/monitor,server,nowait" -daemonize -pidfile "$dir/qemu.pid"
    for _ in {1..60}; do
      ! ssh -i "$WORLD/root-key" -o IdentitiesOnly=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=5 \
        -o BatchMode=yes "root@192.88.99.$last" 'cloud-init status --wait >/dev/null; true' 2>/dev/null || exit 0
      sleep 3
    done
    echo "world.sh: $name did not answer SSH within 5 minutes" >&2
    exit 1
    ;;
  cut) echo system_reset | socat - "UNIX-CONNECT:$WORLD/vm/$3/monitor" >/dev/null ;;
  destroy)
    kill "$(cat "$WORLD/vm/$3/qemu.pid")"
    rm -rf -- "${WORLD:?}/vm/${3:?}"
    ;;
  stop) docker compose -f "$HERE/compose.yml" stop ;;
  logs)
    docker compose -f "$HERE/compose.yml" logs --no-color >"$WORLD/log/stand-ins.log" 2>&1 || true
    sudo dmesg | grep 'journey refused' >"$WORLD/log/refused-connections.log" || true
    sudo chown -R "$(id -u)" "$WORLD/log"
    ;;
  *) echo "usage: world.sh up|vm|cut|destroy|stop|logs DIR ..." >&2; exit 2 ;;
esac
