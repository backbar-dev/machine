#!/usr/bin/env bash
# run.sh: the 512 MB benchmark (docs/maintainers/benchmark-512mb.md). Brings up
# one drill box as the server under test, hardened by Machine's own plays,
# runs a Theatre of Caddy, Interlock and three Gas apps on it with the
# kernel limited to 512 MB of RAM, and measures it with k6 from a second
# drill box. Deterministic: no model is involved.
#
#   INTERLOCK_SRC=DIR GAS_SRC=DIR scripts/benchmark-512mb/run.sh OUTDIR [PHASE...]
#
# Phases, all by default and in this order:
#   prepare   make the Theatre and the load tool here (theatre.sh)
#   boxes     make and harden the server box, and make the generator box
#   setup     build the images on the server, still at full memory
#   cap       limit the kernel to 512 MB (mem=512M on its command line), reboot
#   stack     bring the stack up, seed the sessions, open 443 to the generator
#   idle      measure the idle stack
#   load      k6 at stepped arrival rates until p95 passes 1 s or errors 1%
#   hold      70% of the last good rate, held for HOLD_SECONDS
#   recover   probe one page a second after a load step, for RECOVER_SECONDS
#             (BENCH_NOSTOP=1 on load carries a ramp past its first failing
#             step; scripts/benchmark-512mb/graceful.py tabulates the steps)
#   collect   fetch the samples and the facts
#   down      delete both boxes
# Optional phases, for comparisons on the same box, are uncap (all 2 GB) and
# tune (BENCH_VARIANT=caddy-memlimit or trim-host); run their steps with
# BENCH_TAG=x BENCH_APPEND=1 BENCH_WARM=1 and BENCH_RATES.
# BENCH_RATES (default "10 25 50 100 150 200 300 400 600 800") sets the steps,
# BENCH_STEP the seconds each lasts (60), BENCH_MEM the kernel limit (512M).
# The spend is capped by drillbox's own ledger; the run needs about US$0.15.
# The commands sent to the boxes are single-quoted on purpose: their variables
# are to expand there, not here.
# shellcheck disable=SC2016
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
OUT=$(mkdir -p "$1" && cd "$1" && pwd); shift
PHASES="${*:-prepare boxes setup cap stack idle load hold collect down}"
RATES=${BENCH_RATES:-"10 25 50 100 150 200 300 400 600 800"}
STEP=${BENCH_STEP:-60}
MEM=${BENCH_MEM:-512M}
HOLD_SECONDS=${HOLD_SECONDS:-300}
NAME=${BENCH_NAME:-bench512}
DB=$REPO/scripts/drillbox/drillbox
# shellcheck source=scripts/drillbox/lib.sh
source "$REPO/scripts/drillbox/lib.sh"
say() { printf '%s run: %s\n' "$(date +%H:%M:%S)" "$*" >&2; }
mkdir -p "$OUT/steps"

sut() { box_load "$OUT/sut.json"; BOX_AS="admin"; }
S() { sut; box_root "$1"; }
# shellcheck disable=SC2034  # read by lib.sh
gen() { box_load "$OUT/gen.json"; BOX_AS="root"; }
G() { gen; box_root "$1"; }
# put LOCAL REMOTE-DIR on the server or generator, as a tar stream
S_put_tar() { sut; COPYFILE_DISABLE=1 tar --no-xattrs -C "$1" -czf - . | box_root "install -d $2 && tar -xzf - -C $2"; }
SUT_IP() { python3 -I -c 'import json,sys;print(json.load(open(sys.argv[1]))["ipv4"])' "$OUT/sut.json"; }
GEN_IP() { python3 -I -c 'import json,sys;print(json.load(open(sys.argv[1]))["ipv4"])' "$OUT/gen.json"; }

phase_prepare() {
  : "${INTERLOCK_SRC:?}" "${GAS_SRC:?}"
  "$HERE/theatre.sh" "$OUT/work"
  (cd "$INTERLOCK_SRC" && GOOS=linux GOARCH=amd64 CGO_ENABLED=0 go build -trimpath -o "$OUT/work/benchload" ./cmd/benchload)
  git -C "$INTERLOCK_SRC" rev-parse HEAD >"$OUT/interlock.commit"
  git -C "$GAS_SRC" rev-parse HEAD >"$OUT/gas.commit"
  git -C "$REPO" rev-parse HEAD >"$OUT/machine.commit"
  # k6 for the generator, fetched here so that the generator needs nothing else
  if [[ ! -x $OUT/work/k6 ]]; then
    local d; d=$(mktemp -d)
    gh release download -R grafana/k6 -p 'k6-*-linux-amd64.tar.gz' -D "$d"
    tar -xzf "$d"/k6-*.tar.gz -C "$d" && cp "$d"/k6-*/k6 "$OUT/work/k6"
    rm -rf "$d"
  fi
}

phase_boxes() {
  if [[ ! -f $OUT/sut.json ]]; then
    "$DB" up --name "$NAME-sut" --type cpx12 --location hel1 --ttl 4h >"$OUT/sut.json"
    "$REPO/scripts/drillbox/build.sh" "$OUT/sut.json" "$OUT/build" >"$OUT/build.log" 2>&1
  fi
  if [[ ! -f $OUT/gen.json ]]; then
    "$DB" up --name "$NAME-gen" --type "${BENCH_GEN_TYPE:-cpx22}" --location hel1 --ttl 4h >"$OUT/gen.json"
  fi
  gen; box_wait_ssh 300
  box_put "$OUT/work/k6" /usr/local/bin/k6 && G 'chmod 0755 /usr/local/bin/k6; k6 version' >"$OUT/k6-version.txt"
  G 'nproc; free -m | sed -n 2p; uname -r' >"$OUT/gen-facts.txt"
}

phase_setup() {
  S 'docker --version; docker compose version' >"$OUT/docker-version.txt"
  S_put_tar "$OUT/work/theatre" /srv/bench
  S 'install -d /srv/build/interlock /srv/build/gas1 /srv/build/gas2'
  local t; t=$(mktemp -d); tar -xzf "$OUT/work/interlock.tgz" -C "$t"; S_put_tar "$t" /srv/build/interlock; rm -rf "$t"
  for n in 1 2; do
    t=$(mktemp -d); tar -xzf "$OUT/work/gas.tgz" -C "$t"
    sed -i.bak -e "s/^name: starterapp/name: bench$n/" -e "s/^subdomain: starter/subdomain: app$n/" "$t/app.yaml"; rm -f "$t/app.yaml.bak"
    S_put_tar "$t" /srv/build/gas$n; rm -rf "$t"
  done
  S 'cd /srv/build && docker build -q -t interlock-bench:local interlock && docker build -q -t bench-gas1:local --build-arg RELEASE_ID=bench gas1 && docker build -q -t bench-gas2:local --build-arg RELEASE_ID=bench gas2' >"$OUT/build-images.log" 2>&1
  S 'docker volume create backbar-monitor-evidence >/dev/null; cd /srv/bench && docker compose pull --quiet caddy caddy-init monitor 2>&1 | tail -3'
  S 'docker image ls --digests --format "{{.Repository}}:{{.Tag}} {{.Digest}} {{.Size}}"' >"$OUT/images.txt"
}

phase_cap() {
  S "echo 'GRUB_CMDLINE_LINUX=\"\$GRUB_CMDLINE_LINUX mem=$MEM\"' >/etc/default/grub.d/99-benchmark-mem.cfg && update-grub 2>&1 | tail -2"
  sut; box_reboot
  S 'cat /proc/cmdline; grep -E "MemTotal|SwapTotal" /proc/meminfo; free -m' | tee "$OUT/cap.txt"
  grep -q "mem=$MEM" "$OUT/cap.txt" || { echo "the kernel limit is not in force" >&2; exit 2; }
}

# uncap removes the memory limit and reboots, for a comparison run on the same
# box with all 2 GB (BENCH_TAG=u BENCH_APPEND=1 BENCH_WARM=1 run.sh OUT load).
# It is not one of the default phases.
phase_uncap() {
  S 'rm -f /etc/default/grub.d/99-benchmark-mem.cfg; update-grub 2>&1 | tail -1'
  sut; box_reboot
  S 'grep MemTotal /proc/meminfo' | tee "$OUT/uncap.txt"
  sleep 60
  S 'cd /srv/bench && docker compose ps --format "{{.Service}} {{.State}} {{.Health}}"; rm -f /root/sampler.pid'
  start_sampler
  sleep 60
}

# tune VARIANT applies one change for a comparison run, after cap (not a
# default phase). caddy-memlimit gives Caddy a Go memory limit of 96 MiB, so
# its collector works harder before the heap grows; trim-host does that and
# also stops multipathd and atop, which the cloud image and the host's tools
# keep running. Run the steps afterwards with BENCH_TAG and BENCH_APPEND.
phase_tune() {
  case ${BENCH_VARIANT:?set BENCH_VARIANT to caddy-memlimit or trim-host} in
    caddy-memlimit|trim-host) ;;
    *) echo "unknown variant" >&2; exit 2 ;;
  esac
  S "printf 'services:\n  caddy:\n    environment:\n      - GOMEMLIMIT=96MiB\n' >/srv/bench/docker-compose.override.yml; cd /srv/bench && docker compose up -d caddy 2>&1 | tail -2"
  if [[ $BENCH_VARIANT == trim-host ]]; then
    S 'systemctl disable --now multipathd.service multipathd.socket atop.service atopacct.service 2>&1 | tail -3; free -m | sed -n 2p'
  fi
  sleep 60
  S 'rm -f /root/sampler.pid'; start_sampler
  sleep 30
  S 'free -m | sed -n 2p; grep -E "MemAvailable|Mlocked" /proc/meminfo' | tee "$OUT/tune-$BENCH_VARIANT.txt"
}

phase_stack() {
  local gip; gip=$(GEN_IP)
  S "cd /srv/bench && docker compose up -d --wait --no-build 2>&1 | tail -20" | tee "$OUT/stack-up.txt" || true
  S 'cd /srv/bench && docker compose ps -a --format "{{.Service}} {{.State}} {{.Health}}"' | tee "$OUT/stack-ps.txt"
  # seed the sessions with the gateway stopped, as bench-e2e does
  local tools; tools=$(mktemp -d); cp "$OUT/work/benchload" "$tools/"; S_put_tar "$tools" /srv/bench-tools; rm -rf "$tools"
  S 'chmod 0755 /srv/bench-tools/benchload; cd /srv/bench && docker compose stop auth >/dev/null
     v=$(docker volume inspect -f "{{.Mountpoint}}" bench_auth_data)
     /srv/bench-tools/benchload seedmany -db $v/auth.db -n ${BENCH_PEOPLE:-500} -apps 2 > /root/tokens.txt
     chown -R 65532:65532 $v; docker compose up -d --wait auth >/dev/null; wc -l < /root/tokens.txt'
  S 'cat /root/tokens.txt' | G 'cat > /root/tokens.txt'
  # the host's firewall: 443 from the generator only
  S "if command -v ufw >/dev/null; then ufw allow from $gip to any port 443 proto tcp; ufw status | head -20; fi; nft list ruleset 2>/dev/null | grep -c . || true" | tee "$OUT/firewall.txt"
  S 'sleep 5; docker compose -f /srv/bench/docker-compose.yml ps --format "{{.Service}} {{.State}} {{.Health}}"'
}

start_sampler() {
  S '[ -f /root/sampler.pid ] && kill -- -$(cat /root/sampler.pid) 2>/dev/null; true; cd /srv/bench && (setsid bash /srv/bench-tools/sample.sh /srv/bench >>/root/samples.txt 2>&1 </dev/null & echo $! >/root/sampler.pid)'
}

phase_idle() {
  sut; box_put "$HERE/sample.sh" /srv/bench-tools/sample.sh
  S 'chmod +x /srv/bench-tools/sample.sh; rm -f /root/samples.txt'
  start_sampler
  say "letting the stack settle for 120 s"; sleep 120
  S 'echo "## free -m"; free -m; echo "## meminfo"; grep -E "MemTotal|MemFree|MemAvailable|Buffers|^Cached|SwapTotal|SwapFree|Slab|SReclaimable|Shmem|AnonPages" /proc/meminfo
     echo "## containers (memory.current, bytes)"; cd /srv/bench
     for s in caddy auth bench1 bench2 monitor; do p=$(docker inspect -f "{{.State.Pid}}" $(docker compose ps -q $s)); d=/sys/fs/cgroup$(sed -n "s/^0:://p" /proc/$p/cgroup); echo "$s $(cat $d/memory.current) rss_kb=$(awk "/VmRSS/{print \$2}" /proc/$p/status)"; done
     echo "## docker stats"; docker stats --no-stream --format "{{.Name}} {{.MemUsage}} {{.CPUPerc}}"
     echo "## top 20 processes by RSS"; ps -eo rss,comm,args --sort=-rss | head -21 | cut -c1-120
     echo "## systemd units active"; systemctl list-units --type=service --state=running --no-legend | wc -l
     echo "## load"; cat /proc/loadavg' | tee "$OUT/idle.txt"
}

K6_ENV() { echo "-e SUT_IP=$(SUT_IP) -e TOKENS=/root/tokens.txt -e DOMAIN=bench.test"; }
# one_step NAME RATE SECONDS runs k6 and records the step's window and summary.
one_step() {
  local name=$1 rate=$2 secs=$3 t0 t1
  t0=$(S 'date +%s.%N')
  G "cd /root && k6 run --quiet --no-color $(K6_ENV) -e RATE=$rate -e DURATION=${secs}s --summary-export=/root/summary-$name.json /root/mix.js >/root/k6-$name.log 2>&1; echo \$?" >"$OUT/steps/$name.rc" || true
  t1=$(S 'date +%s.%N')
  G "cat /root/summary-$name.json" >"$OUT/steps/$name.json" || true
  G "tail -5 /root/k6-$name.log" >"$OUT/steps/$name.log" || true
  printf '%s\t%s\t%s\t%s\n' "$name" "$rate" "$t0" "$t1" >>"$OUT/steps.tsv"
}
# verdict FILE prints "pass" or "fail: why" by the stop rule.
verdict() { python3 -I "$HERE/summarise.py" verdict "$1"; }

phase_load() {
  gen; box_put "$HERE/k6/mix.js" /root/mix.js
  # BENCH_APPEND=1 adds steps to an earlier run's (no warm-up, steps.tsv kept)
  [[ -z ${BENCH_APPEND:-} ]] && : >"$OUT/steps.tsv"
  if [[ -z ${BENCH_APPEND:-} || -n ${BENCH_WARM:-} ]]; then
    say "warm-up at 20 a second for 60 s"; one_step "${BENCH_TAG:-}warmup" 20 60
  fi
  local last_good=0
  for r in $RATES; do
    say "step: $r a second for ${STEP}s"
    one_step "${BENCH_TAG:-}r$r" "$r" "$STEP"
    v=$(verdict "$OUT/steps/${BENCH_TAG:-}r$r.json"); say "  $v"
    if [[ $v == pass* ]]; then last_good=$r; elif [[ -z ${BENCH_NOSTOP:-} ]]; then break; fi
    sleep 10
  done
  if [[ $last_good -gt 0 || -z ${BENCH_APPEND:-} ]]; then echo "$last_good" >"$OUT/last_good_rate"; fi
}

# recover probes one signed-in page a second from the generator for
# RECOVER_SECONDS (180) once the load has stopped, and records the kernel's
# OOM kills. The probe's output, "seconds status milliseconds" a line, is
# steps/TAGrecover.txt. BENCH_NOSTOP=1 keeps a ramp going past its first
# failing step, to see how the server fails.
phase_recover() {
  gen; box_put "$HERE/recover.sh" /root/recover.sh
  local t0; t0=$(S 'date +%s')
  G "bash /root/recover.sh $(SUT_IP) /root/tokens.txt ${RECOVER_SECONDS:-180}" >"$OUT/steps/${BENCH_TAG:-}recover.txt" || true
  S "dmesg -T | grep -c -E 'oom-kill|Out of memory'; docker inspect -f '{{.Name}} restarts={{.RestartCount}} oom={{.State.OOMKilled}}' \$(docker ps -aq)" >"$OUT/steps/${BENCH_TAG:-}oom.txt" || true
  echo "$t0" >>"$OUT/steps/${BENCH_TAG:-}oom.txt"
}

phase_hold() {
  local g; g=$(cat "$OUT/last_good_rate"); local r=$(( g * 7 / 10 )); [[ $r -ge 5 ]] || r=5
  say "hold: $r a second for ${HOLD_SECONDS}s"
  one_step "${BENCH_TAG:-}hold$r" "$r" "$HOLD_SECONDS"
}

phase_collect() {
  S '[ -f /root/sampler.pid ] && kill -- -$(cat /root/sampler.pid) 2>/dev/null; true; cat /root/samples.txt' >"$OUT/samples.txt"
  S 'dmesg -T | grep -i -E "out of memory|oom-kill|killed process" | tail -20; echo "--"; journalctl -k --no-pager | grep -ci "out of memory"; echo "-- docker ps"; docker ps -a --format "{{.Names}} {{.Status}}"; echo "-- restarts"; docker inspect -f "{{.Name}} restarts={{.RestartCount}} oom={{.State.OOMKilled}}" $(docker ps -aq)' >"$OUT/oom.txt" || true
  S 'uname -r; . /etc/os-release; echo $PRETTY_NAME; nproc; docker version -f "{{.Server.Version}}"; cd /srv/bench && docker compose exec -T caddy caddy version; docker image ls --format "{{.Repository}}:{{.Tag}}" | head -20' >"$OUT/sut-facts.txt" || true
  S 'cd /srv/bench && docker compose logs --no-log-prefix --tail 30 auth bench1 2>&1 | cut -c1-300' >"$OUT/app-log-tail.txt" || true
}

phase_down() {
  "$DB" down --name "$NAME-sut" || true
  "$DB" down --name "$NAME-gen" || true
  "$DB" list
}

for p in $PHASES; do say "== $p"; "phase_$p"; done
say "done: $OUT"
