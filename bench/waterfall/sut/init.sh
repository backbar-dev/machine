#!/usr/bin/env bash
# init.sh: once per run, after setup.sh and the image load. Makes the gateway's
# database with 500 signed-in sessions (the old end-to-end run's smallest
# set) and the starter app's database with 10,000 notes, and records their
# tokens in /srv/out/tokens.txt. /srv/out/ed.txt and mldsa.txt hold the
# gateway's two signing keys (the gateway's -gen-signing-key flags).
set -euo pipefail
cd /srv/bench
SESSIONS=${SESSIONS:-500}
/srv/out/tools/apply.sh app=echo auth=ed caddy="" http=1 >/dev/null
docker compose stop auth caddy starterapp >/dev/null
vol=$(docker volume inspect -f '{{.Mountpoint}}' bench_auth_data)
/srv/out/seedsessions -db "$vol/auth.db" -n "$SESSIONS" -app starterapp > /srv/out/tokens.txt
chown -R 65532:65532 "$vol"
wc -l < /srv/out/tokens.txt
# the starter app's 10,000 notes, made through its own store
mkdir -p /srv/out/perf
(cd /srv/out && ./starterseed -size 10k -dir /srv/out/perf 2>&1 | tail -2)
vol=$(docker volume inspect -f '{{.Mountpoint}}' bench_starterapp_data)
cp /srv/out/perf/10k-1.db "$vol/app.db"
chown -R 65532:65532 "$vol"
ls -la "$vol"
