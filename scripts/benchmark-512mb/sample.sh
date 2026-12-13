#!/usr/bin/env bash
# sample.sh: on the server under test, one line a second until stopped: the
# time, the machine's CPU counters, the load average, memory and swap, the
# kernel's memory pressure, and each container's CPU time (microseconds),
# memory (bytes) and OOM kills. run.sh reads it for each step of the load.
set -u
cd "${1:-/srv/bench}" || exit 1
declare -A cg
svcs="caddy auth bench1 bench2 monitor"
for s in $svcs; do
  pid=$(docker inspect -f '{{.State.Pid}}' "$(docker compose ps -q "$s")" 2>/dev/null)
  cg[$s]=/sys/fs/cgroup$(sed -n 's/^0:://p' "/proc/$pid/cgroup" 2>/dev/null)
done
while :; do
  read -r _ u n s i w q sq st _ < /proc/stat
  read -r l1 _ < /proc/loadavg
  avail=$(awk '$1=="MemAvailable:"{print $2}' /proc/meminfo)
  free=$(awk '$1=="MemFree:"{print $2}' /proc/meminfo)
  cache=$(awk '$1=="Cached:"{print $2}' /proc/meminfo)
  swapused=$(awk '$1=="SwapTotal:"{t=$2} $1=="SwapFree:"{f=$2} END{print t-f}' /proc/meminfo)
  psi=$(awk '$1=="some"{split($2,a,"=");print a[2]}' /proc/pressure/memory 2>/dev/null)
  line="t=$(date +%s.%N | cut -c1-14) cpu=$u,$n,$s,$i,$w,$q,$sq,$st load=$l1 avail_kb=$avail free_kb=$free cache_kb=$cache swap_kb=$swapused psi_mem10=${psi:-0}"
  for c in $svcs; do
    d=${cg[$c]}
    us=$(awk '$1=="usage_usec"{print $2}' "$d/cpu.stat" 2>/dev/null)
    oom=$(awk '$1=="oom_kill"{print $2}' "$d/memory.events" 2>/dev/null)
    line+=" ${c}_us=${us:-0} ${c}_mem=$(cat "$d/memory.current" 2>/dev/null || echo 0) ${c}_oom=${oom:-0}"
  done
  echo "$line"
  sleep 1
done
