#!/usr/bin/env bash
# recover.sh: on the generator, after a load step, probe one signed-in page
# once a second and print "seconds-since-start http-status time-total-ms".
# Recovery is the first second after which ten probes in a row were answered
# 200 in under 100 ms. Usage: recover.sh SUT_IP TOKENS SECONDS
set +x
set -u
ip=$1 tokens=$2 secs=${3:-180}
tok=$(head -1 "$tokens")
start=$(date +%s.%N)
for _ in $(seq "$secs"); do
  t0=$(date +%s.%N)
  out=$(printf 'Cookie: vps_auth_session=%s\n' "$tok" | curl -q -sk -o /dev/null -m 10 -w '%{http_code} %{time_total}' --resolve "app1.bench.test:443:$ip" \
    -H @- https://app1.bench.test/notes 2>/dev/null) || out="000 10"
  code=${out%% *}; secs_total=${out##* }
  printf '%.0f %s %.0f\n' "$(echo "$t0 - $start" | bc)" "$code" "$(echo "$secs_total * 1000" | bc)"
  sleep 1
done
