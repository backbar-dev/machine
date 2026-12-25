#!/usr/bin/env bash
# run-caddy.sh's global block keeps Caddy's admin API on the unix socket
# whatever the server repo's own Caddyfile says: an admin line there, with
# any block it opens, is dropped, and the socket line is written last, the
# one Caddy keeps. Runs with sh and sed only:
#   bash docker/tests/test-run-caddy-admin.sh
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
pass=0 fail=0
check() {  # check NAME CADDYFILE
  printf '%b' "$2" >"$work/Caddyfile"
  sed "s#/etc/caddy/Caddyfile#$work/Caddyfile#; s#/tmp/Caddyfile#$work/out#g; s#/etc/caddy/apps.caddy#$work/none#; s#^exec caddy.*#cat $work/out#" \
    "$here/../run-caddy.sh" >"$work/run.sh"
  local out global admins
  out="$(sh "$work/run.sh")"
  global="$(printf '%s\n' "$out" | awk '/^\{$/ { g = 1; next } g && /^\}$/ { exit } g')"
  admins="$(printf '%s\n' "$global" | grep -cE '^[[:space:]]*admin([[:space:]]|$)' || true)"
  if [[ "$admins" == 1 && "$(printf '%s\n' "$global" | grep -E '^[[:space:]]*admin' )" == $'\tadmin unix//run/caddy-admin/admin.sock|0600' \
        && "$(printf '%s\n' "$global" | tail -n1)" == $'\tadmin unix//run/caddy-admin/admin.sock|0600' \
        && "$out" != *"origins"* && "$out" == *"respond ok"* ]]; then
    pass=$((pass + 1)); echo "ok: $1"
  else
    fail=$((fail + 1)); echo "FAIL: $1"; printf '%s\n' "$out"
  fi
}
check "no global block of the repo's own" ':80 {\n\trespond ok\n}\n'
check "a global block without admin keeps its options" '{\n\tlocal_certs\n}\n:80 {\n\trespond ok\n}\n'
check "an admin line in the repo's global block is dropped" '{\n\tlocal_certs\n\tadmin localhost:2019\n}\n:80 {\n\trespond ok\n}\n'
check "an admin block, nested braces and all, is dropped" '{\n\tadmin localhost:2019 {\n\t\torigins x\n\t}\n\tlocal_certs\n}\n:80 {\n\trespond ok\n}\n'
check "admin off is dropped" '{\n\tadmin off\n}\n:80 {\n\trespond ok\n}\n'
printf '{\n\tlocal_certs\n}\n:80 {\n\trespond ok\n}\n' >"$work/Caddyfile"
sed "s#/etc/caddy/Caddyfile#$work/Caddyfile#; s#/tmp/Caddyfile#$work/out#g; s#/etc/caddy/apps.caddy#$work/none#; s#^exec caddy.*#cat $work/out#" "$here/../run-caddy.sh" >"$work/run.sh"
if sh "$work/run.sh" | grep -q 'local_certs'; then pass=$((pass + 1)); echo "ok: the repo's other global options are kept"; else fail=$((fail + 1)); echo "FAIL: local_certs lost"; fi
# Exercise the generated options and storage together, then the same site
# after cutover. Do not start Caddy or create a certificate.
printf ':80 {\n\trespond ok\n}\n' >"$work/Caddyfile"
echo "echo \$XDG_DATA_HOME \$XDG_CONFIG_HOME" >>"$work/run.sh"
rebuild="$(ACME_EMAIL=admin@example.test VPS_RESTORE_LOCAL_TLS=1 sh "$work/run.sh")"
[[ "$rebuild" == *"/tmp/restore-data /tmp/restore-config"* && "$rebuild" == *"local_certs"* &&
   "$rebuild" == *"skip_install_trust"* && "$rebuild" == *"storage_clean_interval off"* && "$rebuild" != *"email admin@"* && "$rebuild" == *"respond ok"* ]]
live="$(ACME_EMAIL=admin@example.test XDG_DATA_HOME=/data XDG_CONFIG_HOME=/config VPS_RESTORE_LOCAL_TLS=0 sh "$work/run.sh")"
[[ "$live" == *"/data /config"* && "$live" != *"local_certs"* &&
   "$live" != *"skip_install_trust"* && "$live" != *"storage_clean_interval"* && "$live" == *"email admin@"* && "$live" == *"respond ok"* ]]
echo "run-caddy admin checks: $pass passed, $fail failed"
[[ $fail == 0 ]]
