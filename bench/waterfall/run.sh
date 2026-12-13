#!/usr/bin/env bash
#
# run.sh: the performance waterfall (design-docs/research/perf-waterfall-2026-12.md).
#
# Makes two disposable Hetzner Cloud boxes in one location with the platform's
# drillbox tool (vps-base-template scripts/drillbox, which reads the token
# from ~/.config/backbar/hcloud-token), builds the images, runs the stages,
# the stage 7 variants and the profiles from the load-generator box, fetches
# the results and deletes both boxes.
#
#   bench/waterfall/run.sh OUTDIR
#   MODE=baseline bench/waterfall/run.sh OUTDIR     the short per-release run
#
# MODE=baseline is what baseline.sh runs at each Machine release: five stages in
# interleaved rounds (lg/driver.py baseline), without the profiling tools, the
# profiling image or the nginx control. It still needs the checkouts below. BASE
# may be a tag, through BASE_REF (default origin/main).
#
# Needs here: Go (for the cross builds), ssh and rsync, and checkouts of
# vps-base-template (BASE=..., which holds scripts/drillbox/drillbox as
# DRILLBOX=...), of vps-app-template (TEMPLATE=...) and of vps-scaffold-auth,
# the gateway (GATEWAY=...). A run takes about three and a half hours and
# costs about US$0.25 at Hetzner's hourly prices (a cpx12 and a cpx22 in hel1).
#
# The server under test is a cpx12 (1 shared AMD vCPU, 2 GB), the smallest
# production size; the load generator is a cpx22 (2 vCPUs, 4 GB), the largest
# size the drillbox allow-list gives. Both are in hel1.
#
# Each step below is what the run of 8 December 2026 did, in order.
set -euo pipefail
OUT=$(mkdir -p "$1" && cd "$1" && pwd)
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
GATEWAY=${GATEWAY:?path of a vps-scaffold-auth checkout}
ROOT=$(cd "$GATEWAY" && pwd)
DRILLBOX=${DRILLBOX:?path of vps-base-template scripts/drillbox/drillbox}
TEMPLATE=${TEMPLATE:?path of a vps-app-template checkout}
BASE=${BASE:?path of a vps-base-template checkout, for the renderer and caddy.base.yml}
RUN=${RUN:-wf}
MODE=${MODE:-full}
BASE_REF=${BASE_REF:-origin/main}
say() { printf '%s %s\n' "$(date +%H:%M:%S)" "$*" >&2; }

cleanup() {
  say "Deleting both boxes"
  "$DRILLBOX" down --name "$RUN-sut" || true
  "$DRILLBOX" down --name "$RUN-lg" || true
  "$DRILLBOX" list
}
trap cleanup EXIT

say "Two boxes in hel1"
"$DRILLBOX" up --name "$RUN-sut" --type cpx12 --ttl "${TTL:-6h}" > "$OUT/sut.json"
"$DRILLBOX" up --name "$RUN-lg" --type cpx22 --ttl "${TTL:-6h}" > "$OUT/lg.json"
SC=$(python3 -I -c 'import json,sys;print(json.load(open(sys.argv[1]))["ssh_config"])' "$OUT/sut.json")
GC=$(python3 -I -c 'import json,sys;print(json.load(open(sys.argv[1]))["ssh_config"])' "$OUT/lg.json")
SUT_IP=$(python3 -I -c 'import json,sys;print(json.load(open(sys.argv[1]))["ipv4"])' "$OUT/sut.json")
SUTKEY=$(python3 -I -c 'import json,sys;print(json.load(open(sys.argv[1]))["key_path"])' "$OUT/sut.json")
S() { ssh -F "$SC" -o BatchMode=yes "drill-$RUN-sut" "$@"; }
G() { ssh -F "$GC" -o BatchMode=yes "drill-$RUN-lg" "$@"; }

say "Docker on both boxes, with the current compose plugin on the server under test"
for h in S G; do
  # shellcheck disable=SC2016  # expands on the remote server
  $h 'export DEBIAN_FRONTEND=noninteractive; apt-get -qq update >/dev/null; apt-get -qq install -y docker.io docker-compose-v2 rsync sysstat conntrack '"$([[ $MODE == baseline ]] || echo 'linux-tools-generic linux-tools-$(uname -r) strace')"' >/dev/null 2>&1' &
done
wait
# shellcheck disable=SC2016  # expands on the remote server
S 'V=$(curl -fsSL https://api.github.com/repos/docker/compose/releases/latest | grep -m1 tag_name | cut -d\" -f4); mkdir -p /usr/local/lib/docker/cli-plugins; curl -fsSL -o /usr/local/lib/docker/cli-plugins/docker-compose https://github.com/docker/compose/releases/download/$V/docker-compose-linux-x86_64; chmod +x /usr/local/lib/docker/cli-plugins/docker-compose'

say "Cross-building the load generator, seeder and apps"
B="$OUT/build"; mkdir -p "$B/ctx/data/snapshot"; touch "$B/ctx/data/snapshot/.keep"
build() { GOOS=linux GOARCH=amd64 CGO_ENABLED=0 go build -trimpath "$@"; }
# the load generator and the two stand-in servers use only the standard library
(cd "$HERE" && build -ldflags="-s -w" -o "$B/ctx/wfload" ./wfload \
  && build -ldflags="-s -w" -o "$B/ctx/echo" ./echo \
  && build -ldflags="-s -w" -o "$B/ctx/authdummy" ./authdummy)
# the session seeder imports the gateway's own packages, so it is built inside that checkout
mkdir -p "$ROOT/bench/waterfall" && rm -rf "$ROOT/bench/waterfall/seed" && cp -R "$HERE/seed" "$ROOT/bench/waterfall/seed"
trap 'rm -rf "$ROOT/bench/waterfall/seed"; rmdir "$ROOT/bench/waterfall" "$ROOT/bench" 2>/dev/null; cleanup' EXIT
(cd "$ROOT" && build -ldflags="-s -w" -o "$B/ctx/seedsessions" ./bench/waterfall/seed \
  && cat > "$B/overlay.json" <<JSON
{"Replace":{"$ROOT/pprof_bench.go":"$HERE/interlock-pprof.go.txt"}}
JSON
  if [[ $MODE != baseline ]]; then build -tags benchpprof -overlay "$B/overlay.json" -ldflags="-s -w" -o "$B/ctx/auth-prof" .; fi)
# the starter app, with the /bench route and the profiler of its perf build
rm -rf "$B/tpl"; git -C "$TEMPLATE" worktree add --detach "$B/tpl" origin/main >/dev/null
(cd "$B/tpl" && git apply "$HERE/template-bench.patch" \
  && build -tags perf -ldflags="-s -w" -o "$B/ctx/starterapp" ./cmd/server \
  && build -tags perf -ldflags="-s -w" -o "$B/ctx/starterseed" ./cmd/seed \
  && go run -tags perf ./cmd/server -caddy > "$B/starterapp.caddy")
cp "$(go env GOROOT)/lib/time/zoneinfo.zip" "$B/ctx/"
cp "$HERE"/Dockerfile.app "$HERE"/Dockerfile.interlock-prof "$B/ctx/"
chmod 755 "$B"/ctx/*

say "A mini server repo: the gateway's catalogue, the starter app, the platform's Caddy base and renderer"
R="$B/repo"; rm -rf "$R"; mkdir -p "$R/scaffold" "$R/apps/auth" "$R/apps/starterapp"
git -C "$BASE" archive "$BASE_REF" docker scripts server-files | tar -x -C "$R/scaffold"
cp "$ROOT/deploy/auth.caddy" "$R/apps/auth/auth.caddy"
python3 -I - "$R/apps/auth/auth.caddy" <<'PY'
import sys
p = sys.argv[1]
s = open(p).read().replace("auth.{$DOMAIN} {", "# scaffold-lint: public -- the gateway's own sign-in site\nauth.{$DOMAIN} {", 1)
open(p, "w").write(s)
PY
cp "$HERE"/repo/auth-compose.yml "$R/apps/auth/docker-compose.yml"
cp "$HERE"/repo/Caddyfile "$R/Caddyfile"; cp "$HERE"/repo/docker-compose.yml "$R/docker-compose.yml"
git -C "$B/tpl" archive HEAD deploy/apps/starterapp | tar -x -C "$B" && cp "$B"/deploy/apps/starterapp/docker-compose.yml "$R/apps/starterapp/"
python3 -I - "$R/apps/starterapp/docker-compose.yml" <<'PY'
import sys
p = sys.argv[1]
s = open(p).read().replace("image: ghcr.io/OWNER/REPO:main", "image: ${APP_IMAGE:-starterapp:bench}")
open(p, "w").write(s)
PY
cp "$B/starterapp.caddy" "$R/apps/starterapp/starterapp.caddy"
mkdir -p "$B/secrets"
(cd "$ROOT" && go run . -gen-signing-key) > "$B/secrets/ed.txt"
(cd "$ROOT" && go run . -gen-signing-key-ml-dsa-87) > "$B/secrets/mldsa.txt"
sed -n 2p "$B/secrets/ed.txt" > "$R/apps/auth/signing-keys.pub"
sed -n 2p "$B/secrets/mldsa.txt" > "$R/apps/auth/signing-keys-ml-dsa-87.pub"
(cd "$R" && LC_ALL=C bash scaffold/docker/render-caddy-routes.sh "$R" >/dev/null)

say "Images: the gateway from the repository's own Dockerfile, built on the load-generator box"
rsync -a -e "ssh -F $GC" --exclude .git "$ROOT/" "drill-$RUN-lg:/root/interlock-src/"
rsync -a -e "ssh -F $GC" "$B/ctx/" "drill-$RUN-lg:/root/ctx/"
scp -F "$GC" -q "$SUTKEY" "drill-$RUN-lg:/root/sut_key"
# shellcheck disable=SC2016  # the remote shell expands the single-quoted parts
G 'chmod 600 /root/sut_key; cd /root/interlock-src && docker build -q -t interlock:bench . && cd /root/ctx &&
   docker build -q -f Dockerfile.app --build-arg BIN=echo -t echo:bench . &&
   docker build -q -f Dockerfile.app --build-arg BIN=starterapp -t starterapp:bench . &&
   docker build -q -f Dockerfile.app --build-arg BIN=authdummy -t authdummy:bench . &&
   { [ '"$MODE"' = baseline ] || docker build -q -f Dockerfile.interlock-prof -t interlock:prof . ; } &&
   docker save interlock:bench $([ '"$MODE"' = baseline ] || echo interlock:prof) echo:bench starterapp:bench authdummy:bench | gzip -1 | ssh -i /root/sut_key -o StrictHostKeyChecking=no root@'"$SUT_IP"' "gunzip | docker load"'

say "The server under test"
S 'mkdir -p /srv/out/tools /srv/bench'
rsync -a -e "ssh -F $SC" "$HERE/sut/" "drill-$RUN-sut:/srv/out/tools/"
rsync -a -e "ssh -F $SC" "$R/" "drill-$RUN-sut:/srv/bench/"
rsync -a -e "ssh -F $SC" "$B/secrets/" "$B/ctx/starterseed" "$B/ctx/seedsessions" "$B/ctx/echo" "$B/ctx/authdummy" "drill-$RUN-sut:/srv/out/"
S 'chmod +x /srv/out/tools/* /srv/out/echo /srv/out/seedsessions /srv/out/starterseed; bash /srv/out/tools/setup.sh && /srv/out/tools/init.sh'
S 'cat /srv/out/tokens.txt' | G 'cat > /root/tokens.txt'
rsync -a -e "ssh -F $GC" "$B/ctx/wfload" "$HERE/lg/driver.py" "drill-$RUN-lg:/root/"

if [[ $MODE == baseline ]]; then
  say "Running the baseline (${ROUNDS:-3} interleaved rounds of five stages)"
  G "cd /root && chmod +x wfload && SUT=$SUT_IP ROUNDS=${ROUNDS:-3} BDUR=${BDUR:-12} python3 driver.py baseline"
else
say "Running (about three hours)"
# The run of 8 December took the phases in a different order, and the unix-socket
# transport was rerun after the echo image was rebuilt with socket support; the
# set of measurements is the same.
G "cd /root && chmod +x wfload && SUT=$SUT_IP bash -c 'for p in \"stages\" \"variants\" \"profiles\" \"extras dummy pool transport logging nginx more more2\" \"again\" \"vrepeats\" \"trepeats\" \"mrepeats\" \"erepeats\"; do python3 driver.py \$p; done'"

fi
[[ $MODE == baseline ]] || S 'docker pull -q nginx:1.27-alpine >/dev/null'
S '/srv/out/tools/provenance.sh' > "$OUT/provenance.txt"
for b in wfload echo authdummy starterapp $([[ $MODE == baseline ]] || echo auth-prof); do printf '%s\n' "$(go version -m "$B/ctx/$b" | head -1)" >> "$OUT/provenance.txt"; done
# shellcheck disable=SC2129  # three provenance lines, kept apart for clarity
git -C "$ROOT" rev-parse HEAD >> "$OUT/provenance.txt"; git -C "$B/tpl" rev-parse HEAD >> "$OUT/provenance.txt"; git -C "$BASE" rev-parse "$BASE_REF" >> "$OUT/provenance.txt"
cp "$R/.generated/caddy/apps.caddy" "$OUT/apps.caddy.rendered"
say "Fetching results"
rsync -a -e "ssh -F $GC" "drill-$RUN-lg:/root/results.jsonl" "$OUT/"
rsync -a -e "ssh -F $SC" "drill-$RUN-sut:/srv/out/prof drill-$RUN-sut:/srv/out/perf.*.txt" "$OUT/" || true
[[ $MODE == baseline ]] && exit 0
python3 "$HERE/summarise.py" "$OUT/results.jsonl" > "$OUT/tables.md"
say "Tables in $OUT/tables.md; profiles with: go tool pprof -top -nodecount=30 $OUT/prof/stage7.caddy.pb.gz"
