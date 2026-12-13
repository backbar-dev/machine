#!/usr/bin/env bash
# direct.sh: drive the gateway's /verify with no Caddy and no TLS, from this box.
# The generator and the gateway share the one vCPU, so the figure is a ceiling
# for the gateway's own work plus the loopback of a bridge, not a like-for-like
# stage. Prints the generator's JSON lines and the gateway's CPU a request.
set -euo pipefail
ip=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' bench-auth-1)
cookie=${COOKIE:-__Secure-vps_auth_session}
args=(-addr "$ip:8080" -host auth.bench.test -path /verify -cookies /srv/out/tokens.txt -cookie-name "$cookie"
  -hdr "X-Forwarded-Host: starter.bench.test" -hdr "X-Forwarded-Proto: https" -hdr "X-Forwarded-Method: GET" -hdr "X-Forwarded-Uri: /bench" -hdr "X-Auth-App: starterapp" -hdr "X-Auth-Role: user")
/srv/out/wfload "${args[@]}" -c 32 -d 4s -warm 1s -label settle >/dev/null
python3 /srv/out/tools/snap.py take > /tmp/direct.a
/srv/out/wfload "${args[@]}" -c 32 -d 20s -warm 2s -label direct.max | tee /tmp/direct.out
python3 /srv/out/tools/snap.py take > /tmp/direct.b
n=$(python3 -c "import json;print(json.loads(open('/tmp/direct.out').read().strip().splitlines()[-1])['completed'])")
python3 /srv/out/tools/snap.py diff /tmp/direct.a /tmp/direct.b "$n"
