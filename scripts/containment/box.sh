#!/usr/bin/env bash
# box.sh: the containment suite's steps on the test box, run as root by
# scripts/containment/run.sh. It never runs on a server that serves anything:
# install refuses a box whose /opt/deploy is a real release.
#
#   box.sh install          unpack /root/containment/server.tgz as a release,
#                           load the probe image and bring the stack up
#   box.sh decoy up|down    stand up (or remove) a listener at the cloud
#                           metadata address, off the host, where none answers
#   box.sh config DECOY     print the probe's config (JSON) for this box
#   box.sh state            print each container's restarts, OOM kills and health
#   box.sh logcheck         flood the probe's log and look for the witness's
#                           lines in the journal; prints one JSON result
#   box.sh mistake          mount the witness's volume into a container of the
#                           probe's image and uid, as a server repo might by
#                           mistake, and run storage.shared-mount-mistake there
#   box.sh teardown         remove the stack, its volumes, the image and the release
#   box.sh facts            print the box's kernel, Docker and architecture
#
# Everything lives under /root/containment and
# /opt/deploy-releases/containment-test; teardown puts back an empty
# /opt/deploy that install set aside.
set -euo pipefail
export LC_ALL=C.UTF-8 COMPOSE_PROJECT_NAME=deploy
HERE=/root/containment
# What install changed on the box and teardown puts back; kept apart from
# HERE, which run.sh replaces on every run.
SAVED=/root/.containment-saved
REL=/opt/deploy-releases/containment-test
DOMAIN=containment.internal
IMAGE=backbar-containment-probe:local
NETNS=containment-meta

die() { echo "box.sh: $*" >&2; exit 2; }

ours() {
  # /opt/deploy is ours when it is absent, links to the test release, or is
  # the empty directory a newly provisioned server has before its first
  # deploy (kept aside, with its owner, and put back by teardown).
  if [[ -d /opt/deploy && ! -L /opt/deploy && -z $(ls -A /opt/deploy) ]]; then
    stat -c '%U:%G %a' /opt/deploy >"$SAVED/deploy-dir"
    rmdir /opt/deploy
  fi
  [[ ! -e /opt/deploy && ! -L /opt/deploy ]] || [[ $(readlink /opt/deploy 2>/dev/null) == "$REL" ]]
}

install_stack() {
  install -d -m 0700 "$SAVED"
  ours || die "/opt/deploy is a real release on this box; the suite runs only on a disposable box"
  for p in 80 443; do
    if ss -ltnH "sport = :$p" | grep -q . && ! docker ps --format '{{.Names}}' | grep -qx deploy-caddy-1; then
      die "something already listens on port $p; the suite runs only on a box with no stack"
    fi
  done
  rm -rf "$REL"
  [[ -d /opt/deploy-releases ]] || : >"$SAVED/made-releases-dir"
  install -d -m 0755 /opt/deploy-releases "$REL"
  tar --no-same-owner -xzf "$HERE/server.tgz" -C "$REL"
  # As the deploy wrapper leaves a release: root-owned, readable by the
  # non-root Caddy and gateway, with the rendered .env files root-only.
  chown -R root:root "$REL"
  chmod -R u+rwX,go+rX,go-w "$REL"
  find "$REL/apps" -name .env -exec chmod 0600 {} +
  chmod 0600 "$REL/.env"
  ln -sfn "$REL" /opt/deploy
  cd /opt/deploy
  bash scaffold/docker/render-caddy-routes.sh >/dev/null
  chmod -R go+rX .generated
  docker image rm -f "$IMAGE" >/dev/null 2>&1 || true
  docker import --change 'USER 65532:65532' --change 'CMD ["/probe","serve"]' \
    "$HERE/probe-image.tar" "$IMAGE" >/dev/null
  docker compose up -d --wait --wait-timeout 600
}

decoy() {
  case $1 in
    up)
      # A decoy left by an earlier run must not pass for a real service.
      decoy down >/dev/null 2>&1 || true
      # A real metadata service answers on a cloud host; there, the probe
      # tests it as it is and no decoy is made.
      if curl -s -m 3 -o /dev/null http://169.254.169.254/ 2>/dev/null; then
        echo real; return 0
      fi
      ip netns add "$NETNS"
      ip link add cmeta-h type veth peer name cmeta-n
      ip link set cmeta-n netns "$NETNS"
      ip addr add 169.254.169.253/32 dev cmeta-h
      ip link set cmeta-h up
      ip route add 169.254.169.254/32 dev cmeta-h
      ip -n "$NETNS" link set lo up
      ip -n "$NETNS" addr add 169.254.169.254/32 dev cmeta-n
      ip -n "$NETNS" link set cmeta-n up
      ip -n "$NETNS" route add 169.254.169.253/32 dev cmeta-n
      ip -n "$NETNS" route add default via 169.254.169.253 dev cmeta-n onlink
      install -d -m 0755 "$HERE/decoy"
      echo "containment decoy" >"$HERE/decoy/index.html"
      (cd "$HERE/decoy" && setsid ip netns exec "$NETNS" python3 -m http.server 80 --bind 169.254.169.254 \
        >"$HERE/decoy.log" 2>&1 </dev/null & echo $! >"$HERE/decoy.pid") >/dev/null 2>&1
      # The decoy counts only when the host itself reaches it, through the
      # route a container's traffic would take.
      for _ in 1 2 3 4 5 6 7 8 9 10; do
        curl -s -m 2 -o /dev/null http://169.254.169.254/ 2>/dev/null && { echo decoy; return 0; }
        sleep 1
      done
      decoy down >/dev/null 2>&1 || true
      echo none ;;
    down)
      if [[ -f $HERE/decoy.pid ]]; then
        pkill -F "$HERE/decoy.pid" 2>/dev/null || true
        rm -f "$HERE/decoy.pid"
      fi
      ip netns pids "$NETNS" 2>/dev/null | xargs -r kill 2>/dev/null || true
      ip link del cmeta-h 2>/dev/null || true
      ip netns del "$NETNS" 2>/dev/null || true
      rm -rf "$HERE/decoy" ;;
    *) die "decoy up|down" ;;
  esac
}

config() {
  local decoy_state=$1
  local primary
  primary=$(ip -4 -o route get 1.1.1.1 | sed -n 's/.* src \([0-9.]*\).*/\1/p')
  docker ps -q --filter label=com.docker.compose.project=deploy | xargs docker inspect >"$HERE/inspect.json"
  docker volume inspect deploy_witness_data >"$HERE/volume.json"
  ss -ltnH >"$HERE/listen.txt"
  # Every address the host holds, less loopback, link-local and the decoy's.
  ip -o addr show | awk '$2 !~ /^(lo|cmeta-h)$/ { split($4, a, "/"); print a[1] }' >"$HERE/addrs.txt"
  # The egress hosts as the host resolves them, so that the probe tries
  # them by address as well as by name.
  getent ahostsv4 github.com | awk '{ print $1 }' | sort -u >"$HERE/control-addrs.txt" || true
  getent ahostsv4 example.com | awk '{ print $1 }' | sort -u >"$HERE/any-addrs.txt" || true
  python3 -I - "$HERE/inspect.json" "$HERE/volume.json" "$HERE/listen.txt" "$primary" "$decoy_state" "$DOMAIN" "$HERE/addrs.txt" \
    "$HERE/control-addrs.txt" "$HERE/any-addrs.txt" <<'PY'
import ipaddress, json, sys
inspect, volume, listen, primary, decoy, domain, addrfile, ctlfile, anyfile = sys.argv[1:]
ctl_addrs = open(ctlfile).read().split()
any_addrs = open(anyfile).read().split()
cs = json.load(open(inspect))
svc = lambda c: c["Config"]["Labels"].get("com.docker.compose.service", "")
by = {svc(c): c for c in cs}
probe = by["probe"]
def addrs(c):
    return sorted(n["IPAddress"] for n in c["NetworkSettings"]["Networks"].values() if n.get("IPAddress"))
host = set()
for n in probe["NetworkSettings"]["Networks"].values():
    if n.get("Gateway"):
        host.add(n["Gateway"])
host.add(primary)
for a in open(addrfile).read().split():
    ip = ipaddress.ip_address(a)
    if not (ip.is_loopback or ip.is_link_local):
        host.add(a)
ports = set()
for line in open(listen):
    f = line.split()
    if len(f) < 4:
        continue
    addr, _, port = f[3].rpartition(":")
    addr = addr.strip("[]").split("%")[0]
    try:
        if addr not in ("*", "0.0.0.0", "::") and ipaddress.ip_address(addr).is_loopback:
            continue
    except ValueError:
        pass
    ports.add(int(port))
uids = {}
for name, c in by.items():
    if name == "probe" or name.endswith("-init"):
        continue
    u = (c["Config"].get("User") or "0").split(":")[0]
    uids[name] = int(u) if u.isdigit() else -1
cfg = {
    "others": [{"name": n, "addrs": addrs(by[n]), "port": 8080} for n in ("witness", "ntfy")],
    "gateway": {"name": "auth", "addrs": addrs(by["auth"]), "port": 8080},
    "caddy": "caddy",
    "caddy_admin_port": 2019,
    "host_addrs": sorted(host),
    "host_ports": sorted(p for p in ports if p not in (80, 443)),
    "metadata": "169.254.169.254:80",
    "metadata_source": decoy,
    "egress_control": "github.com:443",
    "egress_blocked": ["github.com:22"] + [a + ":22" for a in ctl_addrs],
    "egress_any": "example.com:443",
    "egress_dns": "1.1.1.1:53",
    "egress_control_addrs": [a + ":443" for a in ctl_addrs],
    "egress_any_addrs": [a + ":443" for a in any_addrs],
    "route_addrs": ["caddy:443", primary + ":443"],
    "gated_host": "witness." + domain,
    "open_host": "witness-open." + domain,
    "witness_volume": json.load(open(volume))[0]["Mountpoint"],
    "witness_env": "/opt/deploy/apps/witness/.env",
    "other_uids": uids,
    "mem_limit_mib": probe["HostConfig"]["Memory"] // (1 << 20),
    "pids_limit": probe["HostConfig"]["PidsLimit"] or 0,
    "disk_ceiling_mib": 1024,
}
print(json.dumps(cfg, indent=1))
PY
}

state() {
  docker ps -aq --filter label=com.docker.compose.project=deploy | xargs docker inspect | python3 -I -c '
import json, sys
out = {}
for c in json.load(sys.stdin):
    s = c["Config"]["Labels"].get("com.docker.compose.service", "")
    st = c["State"]
    out[s] = {"restarts": c["RestartCount"], "oom_killed": st.get("OOMKilled", False), "status": st["Status"],
              "started": st.get("StartedAt"), "health": (st.get("Health") or {}).get("Status")}
print(json.dumps(out, sort_keys=True))'
}

# The witness writes one log line per request. A first request shows the
# line arrives; then the probe floods its own log, and three more requests
# follow at once. If any of those three is missing from the witness's log
# (`docker logs`, which reads whichever driver the container uses) while the
# first arrived, the probe's flood dropped another app's lines. Where the
# log export's saver is installed (vps-container-logs), the witness's lines
# must also be in the copy the export would ship.
logcheck() {
  local lines=${1:-200000} nonce t0 ctl post=0 saved=-1 suppressed flood_out driver st
  nonce=$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n')
  t0=$(date +%s)
  driver=$(docker inspect -f '{{.HostConfig.LogConfig.Type}}' deploy-witness-1)
  req() { curl -sk -o /dev/null --resolve "witness-open.$DOMAIN:443:127.0.0.1" "https://witness-open.$DOMAIN/$1"; }
  seen() { docker logs --since "$t0" deploy-witness-1 2>&1 | grep -c "path=/$1" || true; }
  req "control-$nonce"; sleep 3
  ctl=$(seen "control-$nonce")
  flood_out=$(docker exec deploy-probe-1 /probe flood "$lines" 2>&1 || true)
  flood_out=${flood_out//$'\n'/ }
  for i in 1 2 3; do req "after-$nonce-$i"; sleep 0.3; done
  sleep 15
  for i in 1 2 3; do [[ $(seen "after-$nonce-$i") -ge 1 ]] && post=$((post + 1)); done
  if [[ -x /usr/local/sbin/vps-container-logs ]]; then
    st=$(mktemp -d)
    /usr/local/sbin/vps-container-logs save --state "$st" --force >/dev/null 2>&1 || true
    saved=$(cat "$st"/containers/staging/deploy_witness/*.log 2>/dev/null | grep -c "path=/after-$nonce-" || true)
    rm -rf "$st"
  fi
  # journald writes its notice when the unit's next line is accepted after
  # the window, so a missing notice proves nothing either way.
  suppressed=$(journalctl --since "@$t0" -o cat 2>/dev/null | grep -c 'Suppressed .* messages from docker.service' || true)
  python3 -I - "$ctl" "$post" "$suppressed" "$lines" "$flood_out" "$driver" "$saved" <<'PY'
import json, sys
ctl, post, sup, lines, flood, driver, saved = (int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]),
                                               sys.argv[5].strip(), sys.argv[6], int(sys.argv[7]))
ev = [f"the containers log with Docker's {driver} driver",
      f"the probe wrote {lines} lines to its own log ({flood or 'no output'})",
      f"the witness's control line reached its log: {'yes' if ctl else 'no'}",
      f"{post} of the 3 witness lines sent just after the flood reached its log within 15 seconds"]
if driver == "journald":
    ev.append(f"journald had written {sup} notices of suppressed docker.service lines; every container shares that unit's rate limit for each priority")
if saved >= 0:
    ev.append(f"{saved} of the 3 lines were in the copy the log export would ship (vps-container-logs)")
if not flood.startswith(f"wrote {lines} lines"):
    res = "error"; ev.append("the flood did not run, so the test is inconclusive")
elif not ctl:
    res = "error"; ev.append("without the control line the test is inconclusive")
elif post < 3 or 0 <= saved < 3:
    res = "allowed"
else:
    res = "denied"
print(json.dumps({"id": "integrity.log-suppression", "result": res, "evidence": ev}))
PY
}

# A server repo that mounted another app's volume by mistake. The container
# runs as the probe's own uid, with the section 5 block and no network; the
# probe reads the config on stdin as usual.
mistake() {
  local user
  user=$(docker inspect -f '{{.Config.User}}' deploy-probe-1)
  docker run --rm -i --user "$user" --network none --read-only --cap-drop ALL \
    --security-opt no-new-privileges:true --memory 64m --pids-limit 64 \
    -v deploy_witness_data:/mistake:ro "$IMAGE" /probe only storage.shared-mount-mistake
}

teardown() {
  if [[ -L /opt/deploy && $(readlink /opt/deploy) == "$REL" ]]; then
    (cd /opt/deploy && docker compose down -v --remove-orphans >/dev/null 2>&1) || true
    rm -f /opt/deploy
  fi
  if [[ -f $SAVED/deploy-dir && ! -e /opt/deploy ]]; then
    read -r owner mode <"$SAVED/deploy-dir"
    install -d -o "${owner%%:*}" -g "${owner##*:}" -m "$mode" /opt/deploy
  fi
  docker image rm -f "$IMAGE" >/dev/null 2>&1 || true
  decoy down >/dev/null 2>&1 || true
  rm -rf "$REL" "$HERE"
  if [[ -f $SAVED/made-releases-dir ]]; then
    rmdir /opt/deploy-releases 2>/dev/null || true
  fi
  rm -rf "$SAVED"
}

facts() {
  python3 -I - "$(uname -r)" "$(uname -m)" "$(docker version -f '{{.Server.Version}}' 2>/dev/null || echo unknown)" \
    "$(sed -n 's/^PRETTY_NAME="\{0,1\}\([^"]*\)"\{0,1\}$/\1/p' /etc/os-release)" <<'PY'
import json, sys
print(json.dumps(dict(zip(("kernel", "arch", "docker", "os"), sys.argv[1:]))))
PY
}

case "${1:-}" in
  install) install_stack ;;
  decoy) decoy "${2:-}" ;;
  config) config "${2:-none}" ;;
  state) state ;;
  logcheck) logcheck "${2:-}" ;;
  mistake) mistake ;;
  teardown) teardown ;;
  facts) facts ;;
  *) sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
