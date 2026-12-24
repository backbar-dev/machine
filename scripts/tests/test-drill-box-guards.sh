#!/usr/bin/env bash
# Checks that a drill box never subscribes to production's deploy pings,
# never exports logs into production's bucket and never pings production's
# dead-man monitor (docs/09, "Drills and rebuilds before cutover"). Run by
# CI's lint job and by hand:
#
#   bash scripts/tests/test-drill-box-guards.sh
#
# The three scripts run with stand-ins for curl, systemctl, logger and the
# log tools, which record each call, and with VPS_DRILL_MARKER pointing at a
# throwaway marker. The unit files and roles are checked for the same guard.
# ok and bad always succeed, so 'test && ok || bad' cannot run both.
# shellcheck disable=SC2015
set -euo pipefail

here="$(cd "$(dirname "$0")/../.." && pwd)"
failures=0
ok() { echo "ok: $1"; }
bad() { echo "FAIL: $1"; failures=$((failures + 1)); }

py="$(command -v python3)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/bin"
for c in curl systemctl logger journalctl tar zstd python3 sha256sum sleep hostname; do
  cat > "$work/bin/$c" <<EOF
#!/usr/bin/env bash
printf '%s %s\n' "$c" "\$*" >> "$work/calls"
# The first subscription without a marker makes the marker, so the
# subscriber's loop ends after one pass.
[[ "$c" == curl && -n "\${MAKE_MARKER:-}" ]] && : > "\$MAKE_MARKER"
[[ "$c" == curl && -n "\${CURL_STATUS:-}" ]] && printf '\n%s\n' "\$CURL_STATUS"
exit 0
EOF
done
chmod +x "$work/bin"/*
export PATH="$work/bin:$PATH"
marker="$work/drill-box"
calls() { cat "$work/calls" 2>/dev/null || true; }

printf 'DEPLOY_TRIGGER_URL=https://ntfy.production.example/deploy-topic\nDEPLOY_TRIGGER_TOKEN=tk_x\n' > "$work/trigger.env"
printf 'LOG_EXPORT_S3_URI=s3://production-logs/box\n' > "$work/log-export.env"
printf 'DEADMAN_URL=https://status.production.example/production-check\n' > "$work/notify.env"

# --- on a drill box ------------------------------------------------------------
: > "$marker"; : > "$work/calls"
rc=0; VPS_DRILL_MARKER="$marker" DEPLOY_TRIGGER_CONF="$work/trigger.env" \
  bash "$here/ansible/roles/deploy-user/files/deploy-trigger" || rc=$?
[[ $rc -eq 0 ]] && ! calls | grep -q '^curl' && ok "deploy-trigger on a drill box exits without subscribing" || bad "deploy-trigger on a drill box (rc $rc): $(calls)"
: > "$work/calls"
rc=0; VPS_DRILL_MARKER="$marker" LOG_EXPORT_ENV="$work/log-export.env" STATE_DIR="$work/state" \
  bash "$here/ansible/roles/log-export/files/log-export.sh" >/dev/null || rc=$?
[[ $rc -eq 0 && -z "$(calls | grep -vE '^(hostname|logger) ' || true)" ]] && ok "log-export on a drill box exports nothing" || bad "log-export on a drill box (rc $rc): $(calls)"
: > "$work/calls"
rc=0; VPS_DRILL_MARKER="$marker" VPS_NOTIFY_CONF="$work/notify.env" \
  bash "$here/ansible/roles/notify/files/vps-deadman" || rc=$?
[[ $rc -eq 0 ]] && ! calls | grep -q '^curl' && ok "vps-deadman on a drill box sends no ping" || bad "vps-deadman on a drill box (rc $rc): $(calls)"
# vps-heartbeat stops at the marker before it reads its credential or opens a
# connection, so an endpoint that refuses everything proves it sent nothing.
rc=0; out="$(VPS_DRILL_MARKER="$marker" CREDENTIALS_DIRECTORY="$work/no-credentials" HEARTBEAT_ENDPOINT=http://127.0.0.1:9/ \
  "$py" -I "$here/ansible/roles/notify/files/vps-heartbeat" 2>&1)" || rc=$?
[[ $rc -eq 0 && -z "$out" ]] && ok "vps-heartbeat on a drill box sends no heartbeat" || bad "vps-heartbeat on a drill box (rc $rc): $out"

# --- on a production box, the same scripts do act ---------------------------------
rm -f "$marker"; : > "$work/calls"
rc=0; MAKE_MARKER="$marker" VPS_DRILL_MARKER="$marker" DEPLOY_TRIGGER_CONF="$work/trigger.env" \
  timeout 20 bash "$here/ansible/roles/deploy-user/files/deploy-trigger" || rc=$?
calls | grep -q '^curl .*deploy-topic/json' && ok "deploy-trigger without the marker subscribes" || bad "deploy-trigger without the marker (rc $rc): $(calls)"
[[ $rc -eq 0 ]] && ok "deploy-trigger stops once a marker appears" || bad "deploy-trigger stops once a marker appears (rc $rc)"
# A refused sign-in waits two minutes, because ntfy counts it against the address
# that the host's alerts come from. A lost connection does not.
for status in 401 403 429 000 200 502; do
  rm -f "$marker"; : > "$work/calls"
  CURL_STATUS=$status MAKE_MARKER="$marker" VPS_DRILL_MARKER="$marker" DEPLOY_TRIGGER_CONF="$work/trigger.env" \
    timeout 20 bash "$here/ansible/roles/deploy-user/files/deploy-trigger" || true
  want=15; case $status in 401 | 403 | 429) want=135 ;; esac
  got="$(calls | awk '$1 == "sleep" {n += $2} END {print n + 0}')"
  [[ $got == "$want" ]] && ok "deploy-trigger waits $want s after HTTP $status" || bad "deploy-trigger waits $got s after HTTP $status, not $want"
done
rm -f "$marker"; : > "$work/calls"
VPS_DRILL_MARKER="$marker" VPS_NOTIFY_CONF="$work/notify.env" bash "$here/ansible/roles/notify/files/vps-deadman" || true
calls | grep -q '^curl .*production-check' && ok "vps-deadman without the marker pings" || bad "vps-deadman without the marker: $(calls)"

# --- the units and roles carry the same guard ---------------------------------------
for u in ansible/roles/deploy-user/templates/deploy-trigger.service.j2 \
         ansible/roles/log-export/templates/log-export.service.j2 \
         ansible/roles/log-export/templates/log-export.timer.j2 \
         ansible/roles/notify/files/vps-deadman.service \
         ansible/roles/notify/templates/vps-deadman.timer.j2 \
         ansible/roles/notify/files/vps-heartbeat.service \
         ansible/roles/notify/templates/vps-heartbeat.timer.j2; do
  grep -qx 'ConditionPathExists=!/etc/vps-scaffold/drill-box' "$here/$u" && ok "$u will not start on a drill box" || bad "$u lacks the drill-box condition"
done
for triple in "deploy-user:deploy_trigger_run:deploy-trigger.service" "log-export:log_export_run:log-export.timer" "notify:notify_deadman_run:vps-deadman.timer" "notify:notify_heartbeat_run:vps-heartbeat.timer"; do
  IFS=: read -r role fact unit <<< "$triple"
  f="$here/ansible/roles/$role/tasks/main.yml"
  "$py" -I - "$f" "$fact" "$unit" <<'PY' && ok "the $role role enables its unit only through $fact, which the marker turns off" || bad "the $role role's drill-box decision"
import sys, yaml
tasks = yaml.safe_load(open(sys.argv[1]))
fact, unit = sys.argv[2], sys.argv[3]
seen = False
decide = [t for t in tasks if fact in (t.get("ansible.builtin.set_fact") or {})]
assert decide and "drill" in str(decide[0]["ansible.builtin.set_fact"][fact]), "no decision"
for t in tasks:
    sd = t.get("ansible.builtin.systemd")
    if (t.get("ansible.builtin.include_role") or {}).get("name") == "systemd-unit":
        # A call to the shared unit task reads as the systemd task it makes.
        v = t.get("vars") or {}
        sd = {"name": v.get("systemd_unit_name"), "enabled": v.get("systemd_unit_enabled"),
              "state": v.get("systemd_unit_state")}
    if sd and sd.get("name") == unit and sd.get("state") not in ("restarted",) and (sd.get("enabled") is True or "started" in str(sd.get("state"))):
        assert fact in str(t.get("when")) + str(sd), t["name"]
        seen = True
assert seen, "no task enables " + unit
PY
done
"$py" -I - "$here/ansible/host-expectations.tsv" <<'PY' && ok "conformance does not expect the dead-man or log export on a drill box" || bad "conformance and the drill box"
import sys
rows = {l.split()[0]: l.split()[1] for l in open(sys.argv[1]) if l.strip() and not l.startswith(("#", "exempt"))}
for t in ("vps-deadman.timer", "vps-heartbeat.timer", "log-export.timer"):
    assert "!file:/etc/vps-scaffold/drill-box" in rows[t].split("&"), t
PY
for s in deploy_push_trigger=false log_export_s3_uri= log_export_accept_none=true notify_heartbeat_cloudwatch=false; do
  grep -qE "^  $s\$" "$here/scripts/server/restore.sh" && ok "restore.sh --drill sets $s" || bad "restore.sh --drill sets $s"
done

if ((failures)); then echo "$failures check(s) failed"; exit 1; fi
echo "all drill-box guard checks passed"
