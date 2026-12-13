#!/usr/bin/env bash
# shellcheck disable=SC2015  # ok never fails, so A && ok || bad is if-then-else here
# Tests for vps-boot-check's ANALYZE after Postgres crash recovery, with a
# stub docker. No Docker needed.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
fails=0
ok() { echo "ok   $*"; }
bad() { echo "FAIL $*"; fails=$((fails + 1)); }

mkdir -p "$TMP/bin"
# Two Postgres containers (one recovered, one clean) and an app. A status
# filter returns nothing, so the stack counts as healthy at once.
cat > "$TMP/bin/docker" <<EOF
#!/bin/sh
case "\$*" in
  "ps --format {{.Names}} {{.Image}}")
    printf 'app-db postgres:18@sha256:aa\nother-db ghcr.io/example-org/postgis:17\nweb ghcr.io/example-org/web:1\n' ;;
  "ps -q") printf 'a\nb\nc\n' ;;
  "inspect -f {{.State.StartedAt}} "*) echo 2026-12-05T00:00:00Z ;;
  "logs --since 2026-12-05T00:00:00Z app-db") echo "LOG:  database system was not properly shut down; automatic recovery in progress" ;;
  "logs --since"*) echo "LOG:  database system is ready to accept connections" ;;
  "exec "*) echo "\$2" >> "$TMP/analysed"; [ "\$2" != fail-db ] ;;
  *) : ;;
esac
EOF
cat > "$TMP/bin/vps-notify" <<EOF
#!/bin/sh
printf '%s\n%s\n' "\$1" "\$2" > "$TMP/sent"
EOF
chmod +x "$TMP/bin/docker" "$TMP/bin/vps-notify"

run() { : > "$TMP/analysed"; PATH="$TMP/bin:$PATH" VPS_NOTIFY_CONF="$TMP/conf" bash "$HERE/vps-boot-check" >/dev/null; }

: > "$TMP/conf"
run
[[ "$(cat "$TMP/analysed")" == app-db ]] && ok "only the recovered Postgres is analysed" \
  || bad "only the recovered Postgres is analysed (got: $(cat "$TMP/analysed"))"
grep -q "statistics were rebuilt" "$TMP/sent" && grep -q "Rebooted OK" "$TMP/sent" \
  && ok "the boot report says so" || bad "the boot report says so ($(cat "$TMP/sent"))"

echo BOOT_CHECK_PG_ANALYZE=0 > "$TMP/conf"
run
[[ ! -s "$TMP/analysed" ]] && ok "BOOT_CHECK_PG_ANALYZE=0 leaves the statistics alone" \
  || bad "BOOT_CHECK_PG_ANALYZE=0 leaves the statistics alone"

(( fails == 0 )) || { echo "$fails failure(s)"; exit 1; }
echo "all boot-check tests passed"
