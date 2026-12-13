#!/usr/bin/env bash
# apply.sh KEY=VALUE...: put the server under test into one configuration of
# the waterfall. Run as root on the box, after setup.sh and the image load.
#
#   app=echo|kit        the app image: the minimal Go server, or the Circuit
#                       starter app (perf build, with the /bench route)
#   assertion=off|enforce   the kit app's GATEWAY_ASSERTION
#   auth=none|unsigned|ed|dual   the gateway: not running, running without a
#                       signing key, with Ed25519, or with Ed25519 and ML-DSA-87
#   caddy="--encode --log --headers"   the preamble layers to keep (shape.py)
#   http=1              plain HTTP on port 80 instead of HTTPS on 443
#   iface=bridge|host   Caddy on the bridge network (production) or the host's
#   userland=0|1        docker's userland proxy (production runs with it off)
#   keepalive=N         Caddy's idle upstream connections for each host (default 32)
#   authimg=bench|prof  the gateway image (prof serves pprof)
#   db=seeded|empty     the kit app's database
# Diagnostics, never production settings:
#   auth=dummy          a trivial Go handler (authdummy) in the gateway's place
#   transport=bridge|unix|loopback   how Caddy reaches the gateway and the app:
#                       the bridge network (production), unix sockets in a shared
#                       directory, or host loopback (dummy and echo only)
#   h2c=1               HTTP/2 without TLS from Caddy to the upstreams (dummy and echo)
#   literal=1           write the gateway's address into the guards, in place of
#                       the vars.scaffold_gateway placeholder
#   logmode=prod|reduced   the access log with its production fields, or with
#                       request headers, TLS details and response headers dropped
#   encodemin=N         encode's minimum_length
#   caddyver=2.11.7     a named Caddy tag in place of the rig's pin
#   gcdebug=1           GODEBUG=gctrace=1 for Caddy and the gateway
#   authcpus=0.5        a CPU limit on the gateway's container (shows throttling)
set -euo pipefail
cd /srv/bench
declare -A o=([app]=echo [assertion]=off [auth]=none [caddy]="" [http]=0 [iface]=bridge [transport]=bridge [h2c]=0 [literal]=0 [logmode]=prod [encodemin]=0 [authcpus]="" [userland]=0 [keepalive]=32 [authimg]=bench [db]=seeded [caddyver]="" [gcdebug]=0)
for kv in "$@"; do o[${kv%%=*}]=${kv#*=}; done

# the Caddy image: the rig's pin, or a named tag for the version comparison
base=scaffold/docker/caddy.base.yml
[[ -f $base.orig ]] || cp $base $base.orig
cp $base.orig $base
if [[ -n ${o[caddyver]} ]]; then
  sed -i -E "s#image: caddy:[^ ]+#image: caddy:${o[caddyver]}-alpine#" $base
  docker pull -q "caddy:${o[caddyver]}-alpine" >/dev/null
fi

# docker's userland proxy, as a daemon setting
want=$([[ ${o[userland]} == 1 ]] && echo true || echo false)
if ! grep -q "\"userland-proxy\": $want" /etc/docker/daemon.json; then
  sed -i "s/\"userland-proxy\": [a-z]*/\"userland-proxy\": $want/" /etc/docker/daemon.json
  systemctl restart docker; sleep 3
fi

# Caddy binds 80 and 443 as a non-root user through the unprivileged-port
# sysctl that Docker sets inside a container's own network namespace; on the
# host network (a diagnostic only) the host's own setting applies
if [[ ${o[iface]} == host || ${o[transport]} == loopback ]]; then sysctl -qw net.ipv4.ip_unprivileged_port_start=0; else sysctl -qw net.ipv4.ip_unprivileged_port_start=1024; fi
img=echo:bench; [[ ${o[app]} == kit ]] && img=starterapp:bench
printf 'DOMAIN=bench.test\nAPP_IMAGE=%s\n' "$img" > .env

cat > apps/starterapp/.env <<ENV
PUBLIC_URL=https://starter.bench.test
AUTH_URL=https://auth.bench.test
GATEWAY_ASSERTION=${o[assertion]}
GATEWAY_SIGNING_KEYS_FILE=/etc/vps-auth/signing-keys.pub
EMAIL_BACKEND=off
TIME_ZONE=Australia/Melbourne
PPROF_PORT=6060
ENV
if [[ ${o[app]} == echo ]]; then echo "PPROF_ADDR=0.0.0.0:6060" >> apps/starterapp/.env; fi

# the gateway's settings, from secrets made once for the run (secrets.env)
secrets=/srv/out/secrets.env
if [[ ! -f $secrets ]]; then
  {
    echo "ADMIN_EMAILS=admin@example.org"
    echo "AUTH_PUBLIC_URL=https://auth.bench.test"
    echo "SESSION_SECRET=$(openssl rand -hex 32)"
    echo "DATA_ENCRYPTION_KEY=$(openssl rand -hex 32)"
    echo "TOTP_SETUP_CODE=$(openssl rand -hex 16)"
    echo "TOTP_ENABLED=true"
    echo "EMAIL_BACKEND=smtp"
    echo "SMTP_HOST=127.0.0.1"
    echo "EMAIL_FROM=bench@bench.test"
  } > $secrets
fi
cp $secrets apps/auth/.env
case ${o[auth]} in
  ed|dual) echo "AUTH_SIGNING_KEY=$(sed -n 1p /srv/out/ed.txt)" >> apps/auth/.env
           echo "AUTH_SIGNING_KEYS_FILE=/etc/vps-auth/signing-keys.pub" >> apps/auth/.env ;;
esac
if [[ ${o[auth]} == dual ]]; then
  echo "AUTH_SIGNING_KEY_ML_DSA_87=$(sed -n 1p /srv/out/mldsa.txt)" >> apps/auth/.env
  echo "AUTH_SIGNING_KEYS_FILE_ML_DSA_87=/etc/vps-auth/signing-keys-ml-dsa-87.pub" >> apps/auth/.env
fi

# the Caddy bundle: the rendered text with the chosen layers
full=.generated/caddy/apps.caddy.full
[[ -f $full ]] || cp .generated/caddy/apps.caddy $full
flags=${o[caddy]}; [[ ${o[http]} == 1 ]] && flags="$flags --http"
# shellcheck disable=SC2086  # $flags is a list of separate options
python3 /srv/out/tools/shape.py $full $flags > .generated/caddy/apps.caddy.new
python3 - "${o[keepalive]}" "${o[h2c]}" "${o[transport]}" "${o[literal]}" "${o[logmode]}" "${o[encodemin]}" <<'PY'
import re, sys
keep, h2c, transport, literal, logmode, encodemin = sys.argv[1:7]
p = ".generated/caddy/apps.caddy.new"
s = open(p).read()
gw, app = "auth:8080", "starterapp:8080"
if transport == "unix":
    gw, app = "unix//run/bench/auth.sock", "unix//run/bench/app.sock"
elif transport == "loopback":
    gw, app = "127.0.0.1:18080", "127.0.0.1:18081"
if transport != "bridge":
    s = s.replace("vars scaffold_gateway auth:8080", "vars scaffold_gateway " + gw)
    s = s.replace("starterapp:8080", app)
if literal == "1":
    s = s.replace("reverse_proxy {vars.scaffold_gateway} {", "reverse_proxy " + gw + " {")
lines = []
if keep != "32":
    lines.append("keepalive_idle_conns_per_host " + keep)
if h2c == "1":
    lines.append("versions h2c")
if lines:
    t = "transport http {\n" + "".join("\t\t\t" + l + "\n" for l in lines) + "\t\t}"
    pat = r"(\n\t+)(reverse_proxy (?:\{vars\.scaffold_gateway\}|\{args\[2\]\}|starterapp:8080|auth:8080|unix//[^ ]+|127\.0\.0\.1:\d+)) \{\n"
    s = re.sub(pat, lambda m: m.group(1) + m.group(2) + " {" + m.group(1) + "\t" + t.replace("\n", m.group(1)) + "\n", s)
if logmode == "reduced":
    s = re.sub(
        r"            fields \{\n.*?\n            \}\n", "            fields {\n                request>uri regexp ([/=]|%2[Ff]|%3[Dd])(?:[A-Za-z0-9_-]{16,}([/?&]|%2[Ff]|%3[Ff]|%26|$)|[A-Za-z0-9_-]{32,}(\\.[A-Za-z0-9]{1,8}(?:[/?&]|%2[Ff]|%3[Ff]|%26|$))) ${1}REDACTED${2}${3}\n                request>headers delete\n                request>tls delete\n                resp_headers delete\n            }\n", s, flags=re.S)
if encodemin != "0":
    s = s.replace("    encode zstd gzip\n", "    encode zstd gzip {\n        minimum_length " + encodemin + "\n    }\n")
open(p, "w").write(s)
PY
mv .generated/caddy/apps.caddy.new .generated/caddy/apps.caddy

# compose: host networking for Caddy is an override that points Caddy at the
# containers' own addresses, read once they are up
files=(-f docker-compose.yml)
docker compose "${files[@]}" down --remove-orphans -t 5 >/dev/null 2>&1 || true
rm -f docker-compose.cpu.yml
rm -f docker-compose.host.yml docker-compose.xport.yml
if [[ ${o[auth]} == dummy ]]; then echo "ASSERT_BYTES=330" >> apps/auth/.env; fi
h2=""; [[ ${o[h2c]} == 1 ]] && h2='H2C: "1"'
if [[ ${o[transport]} == unix ]]; then
  install -d -m 0777 /run/bench; rm -f /run/bench/*.sock
  cat > docker-compose.xport.yml <<YML
services:
  caddy:
    volumes: ["/run/bench:/run/bench"]
  auth:
    volumes: ["/run/bench:/run/bench"]
    environment: {LISTEN_ADDR: "unix:/run/bench/auth.sock", $h2}
    healthcheck: {disable: true}
  starterapp:
    volumes: ["/run/bench:/run/bench"]
    environment: {LISTEN_ADDR: "unix:/run/bench/app.sock", $h2}
    healthcheck: {disable: true}
YML
  files+=(-f docker-compose.xport.yml)
elif [[ ${o[transport]} == loopback ]]; then
  cat > docker-compose.xport.yml <<YML
services:
  caddy:
    network_mode: host
    networks: !reset []
    ports: !reset []
    sysctls: !reset {}
  auth:
    network_mode: host
    networks: !reset []
    environment: {LISTEN_ADDR: "127.0.0.1:18080", $h2}
    healthcheck: {disable: true}
  starterapp:
    network_mode: host
    networks: !reset []
    volumes: !reset []
    environment: {LISTEN_ADDR: "127.0.0.1:18081", $h2}
    healthcheck: {disable: true}
YML
  files+=(-f docker-compose.xport.yml)
elif [[ $h2 != "" ]]; then
  cat > docker-compose.xport.yml <<YML
services:
  auth: {environment: {$h2}}
  starterapp: {environment: {$h2}}
YML
  files+=(-f docker-compose.xport.yml)
fi
if [[ -n ${o[authcpus]} ]]; then
  printf 'services:\n  auth:\n    cpus: "%s"\n' "${o[authcpus]}" >> docker-compose.cpu.yml
  files+=(-f docker-compose.cpu.yml)
fi
if [[ ${o[auth]} == dummy ]]; then
  sed -i "s#image: [a-z]*:[a-z]*\$#image: authdummy:bench#" apps/auth/docker-compose.yml
elif [[ ${o[auth]} != none ]]; then
  sed -i "s#image: [a-z]*:[a-z]*\$#image: interlock:${o[authimg]}#" apps/auth/docker-compose.yml
fi
if [[ ${o[gcdebug]} == 1 ]]; then
  cat > docker-compose.gc.yml <<YML
services:
  caddy: {environment: {GODEBUG: gctrace=1}}
  auth: {environment: {GODEBUG: gctrace=1}}
YML
  files+=(-f docker-compose.gc.yml)
fi
backends=(starterapp)
[[ ${o[auth]} != none ]] && backends+=(auth)
docker compose "${files[@]}" up -d --wait --no-deps "${backends[@]}" 2>&1 | tail -3
if [[ ${o[iface]} == host ]]; then
  ip_of() { docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$1"; }
  cat > docker-compose.host.yml <<YML
services:
  caddy:
    network_mode: host
    networks: !reset []
    ports: !reset []
    sysctls: !reset {}
    extra_hosts:
      - "auth:$(ip_of bench-auth-1 || echo 127.0.0.1)"
      - "starterapp:$(ip_of bench-starterapp-1)"
YML
  files+=(-f docker-compose.host.yml)
fi
docker compose "${files[@]}" up -d --wait caddy 2>&1 | tail -3
docker compose "${files[@]}" ps --format '{{.Name}} {{.Status}}' | sort
