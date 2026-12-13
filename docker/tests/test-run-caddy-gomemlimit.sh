#!/bin/sh
# run-caddy.sh derives GOMEMLIMIT from the container's memory limit, and caps the
# requests in flight to the gateway, and does both only on a host with less
# memory than CADDY_GOMEMLIMIT_BELOW_MB / CADDY_SHED_BELOW_MB (1800 by default),
# so a 2 GB host is left as it was.
#   sh docker/tests/test-run-caddy-gomemlimit.sh
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
pass=0; fail=0
printf '268435456\n' > "$work/max"           # 256 MiB, as mem_limit: 256m
printf '402653184\n' > "$work/max384"        # 384 MiB
printf 'max\n' > "$work/unlimited"
printf 'MemTotal:         463724 kB\n' > "$work/small"
printf 'MemTotal:         979052 kB\n' > "$work/one"
printf 'MemTotal:        2014000 kB\n' > "$work/big"
: > "$work/Caddyfile"
# The route bundle: the guard's gateway call (with a block), an app's own proxy
# line, and a comment that names the gateway line and must not be matched.
cat > "$work/apps.caddy" <<'APPS'
(gate) {
	reverse_proxy {vars.scaffold_gateway} {
		method GET
	}
	reverse_proxy app:3000 {
		header_up X-A b
	}
}
APPS
# Run the script with its paths pointed at the work directory, stopping where
# it would start Caddy and printing the GOMEMLIMIT and the generated config.
sed "s#/etc/caddy/Caddyfile#$work/Caddyfile#; s#/tmp/Caddyfile#$work/out#g; s#/etc/caddy/apps.caddy#$work/apps.caddy#g; s#^exec caddy.*#echo \"[\${GOMEMLIMIT:-}]\"#" "$here/../run-caddy.sh" > "$work/run.sh"
check() { # name want env...
  name=$1; want=$2; shift 2
  got=$(env -u GOMEMLIMIT "$@" sh "$work/run.sh" | tail -1)
  if [ "$got" = "[$want]" ]; then pass=$((pass+1)); else fail=$((fail+1)); echo "FAIL $name: got $got, want [$want]"; fi
}
capcheck() { # name want-count want-value env...
  name=$1; wantn=$2; wantv=$3; shift 3
  env -u GOMEMLIMIT "$@" sh "$work/run.sh" >/dev/null
  n=$(grep -c 'unhealthy_request_count' "$work/out" || true)
  v=$(grep 'unhealthy_request_count' "$work/out" | head -1 | awk '{print $2}')
  after=$(grep -A1 'reverse_proxy {vars.scaffold_gateway}' "$work/out" | tail -1 | awk '{print $1}')
  if [ "$n" = "$wantn" ] && [ "$v" = "$wantv" ]; then pass=$((pass+1)); else fail=$((fail+1)); echo "FAIL $name: got $n lines, value $v; want $wantn, $wantv"; fi
  if [ "$wantn" != 0 ] && [ "$after" != unhealthy_request_count ]; then fail=$((fail+1)); echo "FAIL $name: the line is not inside the gateway block"; fi
  if [ "$(grep -c 'reverse_proxy app:3000' "$work/out")" != 1 ] || grep -A1 'reverse_proxy app:3000' "$work/out" | grep -q unhealthy; then fail=$((fail+1)); echo "FAIL $name: the app's own proxy was changed"; fi
}
check "512 MB host, 75 percent of 256 MiB" 201326592 CADDY_CGROUP_MEMORY_MAX="$work/max" CADDY_MEMINFO="$work/small"
check "1 GB host, 75 percent of 384 MiB" 301989888 CADDY_CGROUP_MEMORY_MAX="$work/max384" CADDY_MEMINFO="$work/one"
check "2 GB host is left alone with the defaults" "" CADDY_CGROUP_MEMORY_MAX="$work/max" CADDY_MEMINFO="$work/big"
check "percent 0 is off" "" CADDY_GOMEMLIMIT_PERCENT=0 CADDY_CGROUP_MEMORY_MAX="$work/max" CADDY_MEMINFO="$work/small"
check "no limit set on the container" "" CADDY_CGROUP_MEMORY_MAX="$work/unlimited" CADDY_MEMINFO="$work/small"
check "percent can be set" 134217728 CADDY_GOMEMLIMIT_PERCENT=50 CADDY_CGROUP_MEMORY_MAX="$work/max" CADDY_MEMINFO="$work/small"
check "operator value kept" 12345 GOMEMLIMIT=12345 CADDY_CGROUP_MEMORY_MAX="$work/max" CADDY_MEMINFO="$work/small"
# The gateway cap: 48 for each CPU the container sees (here forced), at most a
# quarter of the memory limit in MiB, none on a 2 GB host.
capcheck "1 GB host, 384 MiB, one CPU: 48" 1 48 CADDY_CGROUP_MEMORY_MAX="$work/max384" CADDY_MEMINFO="$work/one" CADDY_CPUS=1
capcheck "512 MB host, 256 MiB: 48 is under a quarter of the limit" 1 48 CADDY_CPUS=1 CADDY_CGROUP_MEMORY_MAX="$work/max" CADDY_MEMINFO="$work/small"
capcheck "two CPUs double the cap" 1 96 CADDY_CPUS=2 CADDY_CGROUP_MEMORY_MAX="$work/max384" CADDY_MEMINFO="$work/one"
capcheck "memory bounds the cap" 1 64 CADDY_CPUS=8 CADDY_CGROUP_MEMORY_MAX="$work/max" CADDY_MEMINFO="$work/small"
capcheck "2 GB host has no cap" 0 "" CADDY_CGROUP_MEMORY_MAX="$work/max" CADDY_MEMINFO="$work/big"
capcheck "0 turns the cap off" 0 "" CADDY_MAX_GATEWAY_REQUESTS=0 CADDY_CGROUP_MEMORY_MAX="$work/max" CADDY_MEMINFO="$work/small"
capcheck "an operator value applies on any host" 1 7 CADDY_MAX_GATEWAY_REQUESTS=7 CADDY_CGROUP_MEMORY_MAX="$work/max" CADDY_MEMINFO="$work/big"
echo "run-caddy checks: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
