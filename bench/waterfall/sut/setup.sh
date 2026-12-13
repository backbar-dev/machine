#!/usr/bin/env bash
# Make the server under test look like a production server for the purposes
# that matter to the waterfall: Docker's daemon settings, the memory and CPU
# slices, and the firewall chain that every published port's traffic crosses.
# Run as root on a fresh Ubuntu 24.04 box that has docker.io installed.
set -euo pipefail

# The settings of the docker role (ansible/roles/docker/defaults/main.yml):
# no userland proxy, no inter-container traffic on the default bridge, the
# local log driver, live-restore and the private address pool.
cat > /etc/docker/daemon.json <<'JSON'
{
  "live-restore": true,
  "icc": false,
  "userland-proxy": false,
  "no-new-privileges": true,
  "log-driver": "local",
  "log-opts": {"max-size": "5m", "max-file": "3", "compress": "true"},
  "default-address-pools": [{"base": "10.200.0.0/16", "size": 24}]
}
JSON
systemctl restart docker

# The slices (ansible/roles/docker/templates/*.slice.j2): Caddy and the
# gateway are given a CPU weight of 400, the apps the default of 100.
cat > /etc/systemd/system/vps.slice <<'UNIT'
[Unit]
Description=All containers
Before=slices.target
[Slice]
MemoryMax=1600M
MemorySwapMax=1024M
UNIT
cat > /etc/systemd/system/vps-noswap.slice <<'UNIT'
[Unit]
Description=Containers that must never swap
Before=slices.target
[Slice]
MemorySwapMax=0
MemoryMax=1100M
UNIT
cat > /etc/systemd/system/vps-noswap-front.slice <<'UNIT'
[Unit]
Description=Caddy and the gateway, ahead of the apps for CPU
Before=slices.target
[Slice]
CPUWeight=400
UNIT
systemctl daemon-reload
for s in vps vps-noswap vps-noswap-front; do systemctl start $s.slice; done

# The firewall chain of ansible/roles/firewall: DOCKER-USER first returns
# established flows through a conntrack match, then drops what is not allowed.
iptables -N VPS-SCAFFOLD-DOCKER-USER 2>/dev/null || true
iptables -F VPS-SCAFFOLD-DOCKER-USER
iptables -A VPS-SCAFFOLD-DOCKER-USER -m conntrack --ctstate RELATED,ESTABLISHED -j RETURN
# traffic inside one bridge network (Caddy to an app) is returned, as the
# role does for each bridge by name
iptables -A VPS-SCAFFOLD-DOCKER-USER -i br+ -o br+ -j RETURN
for p in 80 443; do iptables -A VPS-SCAFFOLD-DOCKER-USER -p tcp -m conntrack --ctorigdstport $p -j RETURN; done
iptables -A VPS-SCAFFOLD-DOCKER-USER -p tcp -m conntrack --ctorigdstport 8081 -j RETURN
iptables -A VPS-SCAFFOLD-DOCKER-USER -p tcp -m conntrack --ctorigdstport 8082 -j RETURN
iptables -A VPS-SCAFFOLD-DOCKER-USER -j DROP
iptables -C DOCKER-USER -j VPS-SCAFFOLD-DOCKER-USER 2>/dev/null || iptables -I DOCKER-USER 1 -j VPS-SCAFFOLD-DOCKER-USER
modprobe nf_conntrack 2>/dev/null || true
install -d /srv/bench /srv/out
echo "setup done: $(docker info -f '{{.Name}} userland-proxy-check')"
