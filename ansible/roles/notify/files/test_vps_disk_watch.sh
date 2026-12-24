#!/usr/bin/env bash
# shellcheck disable=SC2015  # ok never fails, so A && ok || bad is if-then-else here
# Tests for vps-disk-watch's per-volume alerts, with stub docker, du, df,
# nice and ionice. No Docker or root needed.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
fails=0
ok() { echo "ok   $*"; }
bad() { echo "FAIL $*"; fails=$((fails + 1)); }

mkdir -p "$TMP/bin" "$TMP/state" "$TMP/vol/app_data" "$TMP/vol/db_data"
echo 100 > "$TMP/size.app_data"
echo 100 > "$TMP/size.db_data"

# docker: two volumes, each mounted at $TMP/vol/<name>.
cat > "$TMP/bin/docker" <<STUB
#!/bin/sh
case "\$1 \$2" in
  "volume ls") printf 'app_data\ndb_data\n' ;;
  "volume inspect") for a; do v=\$a; done; echo "$TMP/vol/\$v" ;;
esac
STUB
# du: the size (MiB) written in $TMP/size.<volume>.
cat > "$TMP/bin/du" <<STUB
#!/bin/sh
for a; do p=\$a; done
p="\$(cd "\$p" && pwd)"
printf '%s\t%s\n' "\$(cat "$TMP/size.\$(basename "\$p")")" "\$p"
STUB
# df: a 10000 MiB root file system at 10% for the host sweep.
cat > "$TMP/bin/df" <<'STUB'
#!/bin/sh
case "$*" in
  *--output=size*) printf ' 1M-blocks\n10000\n' ;;
  *--output=target,pcent*) printf 'Mounted on Use%%\n/ 10%%\n' ;;
  *--output=target*) printf 'Mounted on\n/\n' ;;
  *) printf 'Filesystem Size Used Avail Use%% Mounted on\n/dev/vda1 10G 1G 9G 10%% /\n' ;;
esac
STUB
# nice: it refuses an argument that is not valid UTF-8, as Ubuntu 26.04's does.
cat > "$TMP/bin/nice" <<'STUB'
#!/bin/sh
for a; do printf '%s' "$a" | iconv -f UTF-8 -t UTF-8 >/dev/null 2>&1 || exit 125; done
shift 2; exec "$@"
STUB
printf '#!/bin/sh\nshift; exec "$@"\n' > "$TMP/bin/ionice"
cat > "$TMP/bin/vps-notify" <<STUB
#!/bin/sh
echo "\$1|\$2" >> "$TMP/sent"
STUB
chmod +x "$TMP/bin/"*

# run [VAR=value...]: one sweep, with the hourly volume gate cleared.
run() {
  : > "$TMP/sent"
  rm -f "$TMP/state/volumes.measured"
  env PATH="$TMP/bin:$PATH" VPS_NOTIFY_CONF=/dev/null VPS_NOTIFY_STATE_DIR="$TMP/state" "$@" \
    bash "$HERE/vps-disk-watch"
}
sent() { cat "$TMP/sent"; }

run
[ ! -s "$TMP/sent" ] && ok "small volumes send nothing" || bad "small volumes alerted: $(sent)"

echo 3000 > "$TMP/size.app_data"
run
grep -q '^Volume app_data is growing fast|' "$TMP/sent" && ok "fast growth alerts" || bad "no growth alert: $(sent)"
grep -q '^Volume app_data holds 3000 MB|.*30% of the file system' "$TMP/sent" && ok "a volume over 25% of the disk warns" \
  || bad "no share warning: $(sent)"
grep -q 'db_data' "$TMP/sent" && bad "an unchanged volume alerted" || ok "other volumes stay quiet"

run
[ ! -s "$TMP/sent" ] && ok "the same level alerts once" || bad "repeated alert: $(sent)"

echo 4500 > "$TMP/size.app_data"
run
grep -q '^Volume app_data holds 4500 MB|' "$TMP/sent" && ok "over 40% is critical" || bad "no critical alert: $(sent)"
grep -q 'growing fast' "$TMP/sent" && ok "growth alerts again after a quiet hour" || bad "no second growth alert: $(sent)"

echo 4600 > "$TMP/size.app_data"
run
grep -q 'growing fast' "$TMP/sent" && bad "slow growth alerted" || ok "slow growth stays quiet"

echo 900 > "$TMP/size.db_data"
run DISK_WATCH_VOLUME_LIMITS="db_data=1000"
grep -q '^Volume db_data holds 900 MB|.*which is 90% of its ceiling of 1000 MB' "$TMP/sent" && ok "a ceiling warns at 80%" \
  || bad "no ceiling warning: $(sent)"

# app_data is critical here. A du that fails says nothing about it.
mv "$TMP/bin/du" "$TMP/du"
printf '#!/bin/sh\nexit 1\n' > "$TMP/bin/du"; chmod +x "$TMP/bin/du"
run
[ ! -s "$TMP/sent" ] && [ "$(cat "$TMP/state/volume-app_data.level")" = crit ] && ok "a volume that cannot be measured keeps its level" \
  || bad "a volume that cannot be measured: level $(cat "$TMP/state/volume-app_data.level"), $(sent)"
mv "$TMP/du" "$TMP/bin/du"

echo 100 > "$TMP/size.app_data"
run
grep -q '^Volume app_data is back to 100 MB|' "$TMP/sent" && ok "recovery is announced" || bad "no recovery: $(sent)"

# Two sweeps in one hour measure the volumes once.
: > "$TMP/sent"
env PATH="$TMP/bin:$PATH" VPS_NOTIFY_CONF=/dev/null VPS_NOTIFY_STATE_DIR="$TMP/state" bash "$HERE/vps-disk-watch"
echo 5000 > "$TMP/size.app_data"
env PATH="$TMP/bin:$PATH" VPS_NOTIFY_CONF=/dev/null VPS_NOTIFY_STATE_DIR="$TMP/state" bash "$HERE/vps-disk-watch"
grep -q 'app_data' "$TMP/sent" && bad "volumes were measured twice within the hour" || ok "volumes are measured at most hourly"

# The root file system is looked after by vps-disk-reclaim: with it installed,
# 82% is not announced here (it alerts at 85% itself), but 91% still is.
mkdir -p "$TMP/bin2"
for pct in 82 91; do
  cat > "$TMP/bin2/df" <<STUB
#!/bin/sh
case "\$*" in
  *--output=target,pcent*) printf 'Mounted on Use%%\n/ ${pct}%%\n' ;;
  *--output=target*) printf 'Mounted on\n/\n' ;;
  *) printf 'Filesystem Size Used Avail Use%% Mounted on\n/dev/vda1 10G 9G 1G ${pct}%% /\n' ;;
esac
STUB
  chmod +x "$TMP/bin2/df"
  rm -f "$TMP/state"/disk*.level; : > "$TMP/sent"
  env PATH="$TMP/bin2:$TMP/bin:$PATH" VPS_NOTIFY_CONF=/dev/null VPS_NOTIFY_STATE_DIR="$TMP/state" \
    VPS_DISK_RECLAIM_BIN=/bin/sh bash "$HERE/vps-disk-watch"
  if [ "$pct" = 82 ]; then
    grep -q '^Disk 82%' "$TMP/sent" && bad "82% was announced although vps-disk-reclaim handles it" || ok "82% on / is left to vps-disk-reclaim"
  else
    grep -q '^Disk 91% full' "$TMP/sent" && ok "91% on / is still announced as critical" || bad "no critical alert at 91%: $(sent)"
  fi
done
rm -f "$TMP/state"/disk*.level; : > "$TMP/sent"
env PATH="$TMP/bin2:$TMP/bin:$PATH" VPS_NOTIFY_CONF=/dev/null VPS_NOTIFY_STATE_DIR="$TMP/state" \
  VPS_DISK_RECLAIM_BIN="$TMP/absent" bash "$HERE/vps-disk-watch"
grep -q '^Disk 91% full' "$TMP/sent" && ok "without vps-disk-reclaim the thresholds are as before" || bad "no alert without reclaim"

# A mount point can hold any byte.
odd="$TMP/vol-"$'\xff'
if mkdir "$odd" 2>/dev/null; then  # macOS refuses the name
  mv "$TMP/vol/app_data" "$odd/app_data"
  sed "s|echo \"$TMP/vol/|echo \"$odd/|" "$TMP/bin/docker" > "$TMP/docker" && chmod +x "$TMP/docker" && mv "$TMP/docker" "$TMP/bin/docker"
  rm -rf "$TMP/state"; mkdir "$TMP/state"
  echo 4500 > "$TMP/size.app_data"
  run
  grep -q '^Volume app_data holds 4500 MB|' "$TMP/sent" && ok "a volume at a mount point that is not UTF-8 is measured" \
    || bad "a volume at a mount point that is not UTF-8 was not measured: $(sent)"
fi

[ "$fails" -eq 0 ] && echo "all vps-disk-watch tests passed" || { echo "$fails failed"; exit 1; }
