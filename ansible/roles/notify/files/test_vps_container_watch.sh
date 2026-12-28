#!/usr/bin/env bash
# shellcheck disable=SC2015  # ok never fails, so A && ok || bad is if-then-else here
# Tests for vps-container-watch's reports, with a stub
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
echo "\$1|\$2" | tr '\n' ' ' >> "$TMP/sent"; echo >> "$TMP/sent"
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

# An app that passes its deploy's checks and becomes unhealthy three minutes
# later is reported by name, once it has been unhealthy for ten minutes. The
# timer runs every five minutes, and the watch only reads.
cat > "$TMP/bin/docker" <<EOF
#!/bin/sh
echo "\$1" >> "$TMP/verbs"
case "\$*" in
  "ps --filter health=unhealthy --format {{.Names}} unhealthy")
    if [ "\$(cat "$TMP/now")" -ge 180 ]; then echo "deploy-notes-1 unhealthy"; fi ;;
  "ps -a --filter name=^deploy-notes-1\$ --format"*) echo "deploy-notes-1: Up (unhealthy) (image notes)" ;;
  *) : ;;
esac
EOF
cat > "$TMP/bin/date" <<EOF
#!/bin/sh
echo \$(( 1000000 + \$(cat "$TMP/now") ))
EOF
chmod +x "$TMP/bin/date"
said=""
for now in 0 300 600 900 1200; do
  echo "$now" > "$TMP/now"
  run
  said+="$now:$(head -n1 "$TMP/sent" | cut -d'|' -f1) "
done
[[ "$said" == "0: 300: 600: 900:Container unhealthy: deploy-notes-1 1200: " ]] \
  && ok "an app that fails three minutes after its deploy is reported by name" || bad "an app that fails after its deploy is reported (sent: $said)"
[[ "$(sort -u "$TMP/verbs")" == ps ]] && ok "the watch changes no container" || bad "the watch changes no container ($(sort -u "$TMP/verbs"))"

# --- a demonstration that is closed until its reset succeeds ---
cat > "$TMP/bin/docker" <<EOF
#!/bin/sh
case "\$*" in
  "ps -a --filter status=exited --format {{.Names}} {{.Status}}")
    echo "deploy-club-1 Exited (137) 1 minute ago"; echo "deploy-club-10 Exited (1) 1 minute ago" ;;
  "ps -a --filter label=vps-scaffold.side=demonstration --format {{.Names}}") echo deploy-auth-demo-1; echo deploy-club-1 ;;
  *) : ;;
esac
EOF
for closed in true false; do
  rm -rf "$TMP/state"; echo "{\"closed\": $closed}" > "$TMP/demo.json"; said=""
  for now in 0 900; do
    echo "$now" > "$TMP/now"; VPS_DEMO_RECORD="$TMP/demo.json" run; said+="$(sent)"
  done
  want="Container exited: deploy-club-10"; [[ $closed == true ]] || want="Container exited: deploy-club-1;$want"
  [[ "$said" == "$want" ]] && ok "a demonstration's stopped app, closed: $closed" || bad "a demonstration's stopped app, closed: $closed (sent: $said)"
done

# --- containers that keep restarting ---
# A docker with one container "app", up at each run; "date" gives the test's time.
cat > "$TMP/bin/docker" <<EOF
#!/bin/sh
case "\$*" in
  "ps -aq") [ ! -e "$TMP/stopped" ] || exit 1; echo app1 ;;
  "inspect -f {{.Id}} {{.RestartCount}} {{.Name}} app1") echo "\$(cat "$TMP/id") \$(cat "$TMP/count") /app" ;;
  "ps -a --filter name=^app$ --format"*) echo "app: Up 2 minutes (image app:1)" ;;
  *) : ;;
esac
EOF
printf '#!/bin/sh\ncat "%s"\n' "$TMP/now" > "$TMP/bin/date"; chmod +x "$TMP/bin/date"
fresh() {  # fresh: no state, a server that has been up for a day, and a first run
  rm -rf "$TMP/state"; echo 1000000 > "$TMP/now"; echo 86400.00 1 > "$TMP/proc/uptime"
  echo c1 > "$TMP/id"; got=""; at 0 "${1:-0}"; got=""
}
at() {  # at MINUTES COUNT [ID]: a run that many minutes later; adds what was sent to $got
  echo $(( $(cat "$TMP/now") + $1 * 60 )) > "$TMP/now"
  echo "$2" > "$TMP/count"; [[ -z "${3:-}" ]] || echo "$3" > "$TMP/id"
  run; got="${got}[$(sent)]"
}
is() { [[ "$got" == "$1" ]] && ok "$2" || bad "$2 (sent: $got)"; }
alert="[Container keeps restarting: app]"

fresh; at 5 1; at 5 2; at 5 3
is "[][]$alert" "three restarts in 15 minutes are sent, though the app is up at each run"
grep -q "restarted app 3 times in the last 15 minutes, because app kept stopping" "$TMP/sent" && ok "the alert counts them" || bad "the alert counts them ($(cat "$TMP/sent"))"
grep -q "docker logs --tail 100 app" "$TMP/sent" && ok "the alert gives the command for the logs" || bad "the alert gives the command for the logs"
got=""; at 5 4; at 5 4; at 5 5; at 5 5
is "[][][][]" "no second alert while it goes on"
got=""; at 5 5; at 5 5; at 5 5
is "[][Container recovered: app][]" "a recovery is sent after 15 minutes without a restart"
fresh; at 6 1; at 6 2; at 6 3
is "[][]$alert" "a timer that is a minute late misses none"
fresh; for n in 1 1 2 2 3 3 4; do at 5 "$n"; done
is "[][][][][][][]" "a restart every ten minutes is not sent"
fresh 40; at 5 40; at 5 41
is "[][]" "restarts before the first run do not count"
fresh; at 5 2; at 5 0; at 5 0; at 5 0
is "[][][][]" "a person's restart, which sets the count to 0, is not one"
fresh; at 5 2; at 5 1
is "[]$alert" "a person's restart does not hide the app's own"
fresh; at 5 2; at 5 5 c2; at 5 7
is "[][][]" "a deploy that replaces the container starts a new count"
fresh; at 5 1; echo 300.00 1 > "$TMP/proc/uptime"; at 6 5; at 5 5
is "[][][]" "restarts while the server starts do not count"
fresh; at 5 1; at 5 2; echo "old 1 0 0" > "$TMP/state/restarts/deploy-app-run-1a2b"; touch "$TMP/stopped"; at 1 2
[[ -e "$TMP/state/restarts/deploy-app-run-1a2b" ]] && ok "a stopped Docker removes no counts" || bad "a stopped Docker removes no counts"
rm "$TMP/stopped"; got=""; at 4 3
is "$alert" "the counts go on when Docker is back"
[[ "$(ls "$TMP/state/restarts")" == app ]] && ok "the counts of a container that is gone are removed" || bad "the counts of a container that is gone are removed"

(( fails == 0 )) || { echo "$fails failure(s)"; exit 1; }
echo "all container-watch tests passed"
