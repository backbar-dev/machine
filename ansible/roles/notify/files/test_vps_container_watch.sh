#!/usr/bin/env bash
# shellcheck disable=SC2015  # ok never fails, so A && ok || bad is if-then-else here
# Tests for vps-container-watch's memory-limit kill report, with a stub
# docker, a fake /proc and a fake cgroup tree. No Docker or root needed.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
fails=0
ok() { echo "ok   $*"; }
bad() { echo "FAIL $*"; fails=$((fails + 1)); }

mkdir -p "$TMP/bin" "$TMP/proc/4242" "$TMP/cg/vps.slice/vps-data.slice/docker-abc.scope" "$TMP/state"
echo "0::/vps.slice/vps-data.slice/docker-abc.scope" > "$TMP/proc/4242/cgroup"
events="$TMP/cg/vps.slice/vps-data.slice/docker-abc.scope/memory.events"
echo abc111 > "$TMP/id"

# docker stub: one running container "db"; every status filter is empty.
cat > "$TMP/bin/docker" <<EOF
#!/bin/sh
case "\$*" in
  "ps --format {{.ID}} {{.Names}}") echo "abc db" ;;
  "inspect -f {{.State.Pid}} abc") echo 4242 ;;
  "inspect -f {{.Id}} abc") cat "$TMP/id" ;;
  "inspect -f {{.HostConfig.Memory}} abc") echo 268435456 ;;
  *) : ;;
esac
EOF
cat > "$TMP/bin/vps-notify" <<EOF
#!/bin/sh
echo "\$1|\$2" >> "$TMP/sent"
EOF
chmod +x "$TMP/bin/docker" "$TMP/bin/vps-notify"

run() {
  : > "$TMP/sent"
  PATH="$TMP/bin:$PATH" VPS_NOTIFY_CONF=/dev/null VPS_NOTIFY_STATE_DIR="$TMP/state" \
    VPS_CGROUP_ROOT="$TMP/cg" VPS_PROC_ROOT="$TMP/proc" bash "$HERE/vps-container-watch"
}
sent() { cut -d'|' -f1 "$TMP/sent" | paste -sd';' -; }

printf 'low 0\nhigh 3\nmax 0\noom 0\noom_kill 0\n' > "$events"
run
[[ -z "$(sent)" ]] && ok "no kills: no alert" || bad "no kills: no alert (sent: $(sent))"

printf 'low 0\nhigh 3\nmax 1\noom 1\noom_kill 1\n' > "$events"
run
[[ "$(sent)" == "Memory limit kill in db" ]] && grep -q "mem_limit 256 MiB" "$TMP/sent" \
  && ok "a kill is sent once, with the limit" || bad "a kill is sent once (sent: $(cat "$TMP/sent"))"

run
[[ -z "$(sent)" ]] && ok "the same count is not sent again" || bad "the same count is not sent again"

printf 'oom_kill 3\n' > "$events"
run
grep -q "killed 2 process" "$TMP/sent" && ok "a rise reports only the new kills" || bad "a rise reports only the new kills ($(cat "$TMP/sent"))"

# A recreated container (new id) starts from its own count.
echo abc222 > "$TMP/id"
printf 'oom_kill 0\n' > "$events"
run
[[ -z "$(sent)" ]] && ok "a recreated container with no kills is quiet" || bad "a recreated container with no kills is quiet"
printf 'oom_kill 1\n' > "$events"
run
[[ "$(sent)" == "Memory limit kill in db" ]] && ok "a kill in the recreated container is sent" || bad "a kill in the recreated container is sent"

(( fails == 0 )) || { echo "$fails failure(s)"; exit 1; }
echo "all container-watch tests passed"
