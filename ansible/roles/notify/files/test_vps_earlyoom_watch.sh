#!/usr/bin/env bash
# Tests for vps-earlyoom-watch, with a fake journalctl and vps-notify.
# shellcheck disable=SC2015  # ok and bad always succeed
# Run from the repository root: bash ansible/roles/notify/files/test_vps_earlyoom_watch.sh
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
W="$HERE/vps-earlyoom-watch"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
fails=0
ok() { echo "ok   $*"; }
bad() { echo "FAIL $*"; fails=$((fails + 1)); }

cat > "$TMP/journalctl" <<'J'
#!/usr/bin/env bash
# Prints $FAKE_LINES (one per line) when called with --after-cursor, then a cursor.
if [[ " $* " == *" -n 0 "* ]]; then echo "-- cursor: s=START"; exit 0; fi
printf '%s' "${FAKE_LINES:-}"
echo "-- cursor: s=NEXT"
J
cat > "$TMP/notify" <<'N'
#!/usr/bin/env bash
printf '%s|%s|%s|%s\n' "$1" "$2" "$3" "$4" >> "$NOTES"
N
chmod +x "$TMP/journalctl" "$TMP/notify"
export EARLYOOM_JOURNAL_CMD="$TMP/journalctl" EARLYOOM_STATE_DIR="$TMP" EARLYOOM_NOTIFY="$TMP/notify" NOTES="$TMP/notes"

# The first run records where the journal ends, and reports nothing.
FAKE_LINES=$'sending SIGTERM to process 1 uid 0 "old": badness 900\n' bash "$W" >/dev/null
[[ "$(cat "$TMP/earlyoom.cursor")" == s=START && ! -e "$TMP/notes" ]] && ok "the first run starts from now and sends nothing" || bad "the first run starts from now and sends nothing"

# No kills: nothing is sent, and the cursor moves on.
FAKE_LINES=$'mem avail: 3000 of 4000 MiB (75.00%), swap free: 100 of 100 MiB (100.00%)\n' bash "$W" >/dev/null
[[ ! -e "$TMP/notes" && "$(cat "$TMP/earlyoom.cursor")" == s=NEXT ]] && ok "a memory report is not a kill" || bad "a memory report is not a kill"

# Kills are listed in one alert, by name.
FAKE_LINES=$'sending SIGTERM to process 4242 uid 1000 "node": badness 800, VmRSS 900 MiB\nsending SIGTERM to process 4243 uid 1000 "node": badness 700, VmRSS 800 MiB\nsending SIGKILL to process 99 uid 70 "postgres": badness 600, VmRSS 700 MiB\n' bash "$W" >/dev/null
n="$(wc -l < "$TMP/notes" | tr -d ' ')"
[[ "$n" == 1 ]] && ok "one alert for several kills" || bad "one alert for several kills ($n)"
grep -q '^earlyoom stopped a process|earlyoom stopped 3 process(es)' "$TMP/notes" && ok "the alert says how many" || bad "the alert says how many"
grep -q 'node (2), postgres (1)' "$TMP/notes" && ok "the alert names each process once with its count" || bad "the alert names each process once with its count"
grep -q '|high|warning$' "$TMP/notes" && ok "the alert is high priority" || bad "the alert is high priority"

# A dry run alerts and moves nothing.
rm -f "$TMP/notes"; echo s=OLD > "$TMP/earlyoom.cursor"
out="$(FAKE_LINES=$'sending SIGTERM to process 5 uid 1 "x": badness 1\n' bash "$W" --dry-run)"
[[ ! -e "$TMP/notes" && "$(cat "$TMP/earlyoom.cursor")" == s=OLD && "$out" == *"earlyoom stopped 1"* ]] && ok "a dry run prints and changes nothing" || bad "a dry run prints and changes nothing"

# The role wires it in.
tasks="$HERE/../tasks/main.yml"
grep -q -- '- vps-earlyoom-watch$' "$tasks" && grep -q 'vps-earlyoom-watch.timer$' "$tasks" && ok "the notify role installs and enables it" || bad "the notify role installs and enables it"
grep -q 'vps-earlyoom-watch.timer' "$HERE/../../../host-expectations.tsv" && ok "the timer is expected on servers" || bad "the timer is expected on servers"

(( fails == 0 )) || { echo "$fails failure(s)"; exit 1; }
echo "all vps-earlyoom-watch tests passed"
