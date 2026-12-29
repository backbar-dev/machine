#!/usr/bin/env bash
# shellcheck disable=SC2015  # ok never fails, so A && ok || bad is if-then-else here
# Tests for notify.env.j2 (and deploy-user's deploy-trigger.env.j2): every
# notify script sources the rendered file as shell, as root, so a value
# holding shell metacharacters must come back as the same string and run
# nothing. Renders the real template with the role's
# defaults through ansible-playbook (no Docker), then sources it and runs
# vps-notify against a stub curl.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROLE="$(dirname "$HERE")"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
fails=0
ok() { echo "ok   $*"; }
bad() { echo "FAIL $*"; fails=$((fails + 1)); }

# Each URL tries a different way to run a command: a command separator, a
# background "&", command substitution in both forms, a quote, and a space.
NTFY="https://ntfy.example.org/alerts?a=1&touch \$TMP/ran-amp;touch $TMP/ran-semi #'x"
FALLBACK="https://ntfy.sh/topic?\$(touch $TMP/ran-subst)"
DEADMAN="https://hc.example.org/ping/abc?x=\`touch $TMP/ran-backtick\`&y=2"

render() {  # render <out> <ntfy_url> <fallback_url> <deadman_url>
  python3 - "$TMP/vars.json" "$2" "$3" "$4" <<'PY'
import json, sys
json.dump({"notify_ntfy_url": sys.argv[2], "notify_fallback_url": sys.argv[3],
           "notify_deadman_url": sys.argv[4], "notify_ntfy_token": "tk_'$(x)'",
           "notify_default_priority": "high"}, open(sys.argv[1], "w"))
PY
  cat > "$TMP/render.yml" <<YML
- hosts: localhost
  gather_facts: false
  vars_files:
    - $ROLE/defaults/main.yml
  tasks:
    - ansible.builtin.template:
        src: $ROLE/templates/notify.env.j2
        dest: $1
        mode: "0600"
YML
  ANSIBLE_LOCALHOST_WARNING=False ANSIBLE_INVENTORY_UNPARSED_WARNING=False \
    ansible-playbook -i localhost, -c local -e "@$TMP/vars.json" "$TMP/render.yml" >"$TMP/render.log" 2>&1 \
    || { cat "$TMP/render.log"; exit 1; }
}

render "$TMP/notify.env" "$NTFY" "$FALLBACK" "$DEADMAN"

# shellcheck disable=SC1091
got="$(set -u; . "$TMP/notify.env"; printf '%s\n%s\n%s\n%s' "$NTFY_URL" "$NTFY_FALLBACK_URL" "$DEADMAN_URL" "$NTFY_TOKEN")"
want="$(printf '%s\n%s\n%s\n%s' "$NTFY" "$FALLBACK" "$DEADMAN" "tk_'\$(x)'")"
[[ "$got" == "$want" ]] && ok "sourcing returns every URL and the token unchanged" \
  || bad "sourced values differ: $(diff <(printf '%s\n' "$want") <(printf '%s\n' "$got") || true)"

ran="$(cd "$TMP" && ls ran-* 2>/dev/null || true)"
[[ -z "$ran" ]] && ok "sourcing ran nothing" || bad "sourcing ran a command: $ran"

# vps-notify posts to NTFY_URL as given; a failing stub makes it fall back.
mkdir -p "$TMP/bin"
cat > "$TMP/bin/curl" <<STUB
#!/bin/bash
printf '%s\n' "\${@: -1}" >> "$TMP/posted"
printf '%s\n' "\${@: -2:1}" > "$TMP/last-payload"
exit "\${CURL_RC:-0}"
STUB
# Observe the retry timer's glob before the writer gets the new file back.
cat > "$TMP/bin/mktemp" <<'STUB'
#!/bin/bash
file="$(command -p mktemp "$@")" || exit 1
for item in "$VPS_NOTIFY_SPOOL"/*; do
  if [[ -f "$item" ]]; then touch "$VPS_NOTIFY_SPOOL.early"; fi
done
printf '%s\n' "$file"
STUB
chmod +x "$TMP/bin/curl" "$TMP/bin/mktemp"
PATH="$TMP/bin:$PATH" VPS_NOTIFY_CONF="$TMP/notify.env" bash "$HERE/vps-notify" "Test" "body" >/dev/null 2>&1
[[ "$(cat "$TMP/posted")" == "$NTFY" ]] && ok "vps-notify posts to the URL unchanged" \
  || bad "vps-notify posted to: $(cat "$TMP/posted")"
: > "$TMP/posted"
PATH="$TMP/bin:$PATH" CURL_RC=7 VPS_NOTIFY_SPOOL="$TMP/spool" VPS_NOTIFY_CONF="$TMP/notify.env" \
  bash "$HERE/vps-notify" "Test" "body" >/dev/null 2>&1
[[ "$(tail -n 1 "$TMP/posted")" == "$FALLBACK" ]] && ok "vps-notify falls back to the URL unchanged" \
  || bad "vps-notify fell back to: $(tail -n 1 "$TMP/posted")"
[[ ! -f "$TMP/spool.early" && "$(tail -n 1 "$TMP/spool"/*)" == body ]] \
  && ok "retry sees only the completed alert" || bad "alert missing, incomplete or visible too soon"
: > "$TMP/no-directory"
: > "$TMP/last-payload"
PATH="$TMP/bin:$PATH" CURL_RC=7 VPS_NOTIFY_SPOOL="$TMP/no-directory" VPS_NOTIFY_CONF="$TMP/notify.env" \
  bash "$HERE/vps-notify" "Test" "body" >/dev/null 2>&1
[[ "$(cat "$TMP/last-payload")" == "The usual alert channel could not be reached." ]] \
  && ok "fallback reports the outage" || bad "unexpected fallback when the alert could not be saved"
report() { PATH="$TMP/bin:$PATH" VPS_NOTIFY_SPOOL="$TMP/spool" bash "$HERE/vps-notify" "Test" "body" 2>/dev/null; }
[[ "$(VPS_NOTIFY_REPORT=1 VPS_NOTIFY_CONF="$TMP/notify.env" report)" == sent ]] \
  && ok "vps-notify says sent when asked, once the server has the alert" || bad "vps-notify did not say that the alert was sent"
[[ -z "$(VPS_NOTIFY_CONF="$TMP/notify.env" report)" ]] && ok "vps-notify says nothing unasked" || bad "vps-notify printed something unasked"
[[ -z "$(CURL_RC=7 VPS_NOTIFY_REPORT=1 VPS_NOTIFY_CONF="$TMP/notify.env" report)" \
   && -z "$(VPS_NOTIFY_REPORT=1 VPS_NOTIFY_CONF="$TMP/absent" NTFY_URL='' report)" ]] \
  && ok "vps-notify does not say sent for a failed or unconfigured alert" || bad "vps-notify claimed an alert that did not go out"
ran="$(cd "$TMP" && ls ran-* 2>/dev/null || true)"
[[ -z "$ran" ]] && ok "vps-notify ran nothing" || bad "vps-notify ran a command: $ran"

# Plain values render exactly as before the quoting, and unset URLs stay empty.
render "$TMP/plain.env" "https://ntfy.example.org/alerts" "" ""
grep -qx 'NTFY_URL=https://ntfy.example.org/alerts' "$TMP/plain.env" && ok "a plain URL renders unquoted" \
  || bad "a plain URL changed: $(grep '^NTFY_URL=' "$TMP/plain.env")"
grep -qx 'DEADMAN_URL=' "$TMP/plain.env" && ok "an unset URL renders empty" \
  || bad "an unset URL renders as: $(grep '^DEADMAN_URL=' "$TMP/plain.env")"
grep -qx 'DISK_WATCH_WARN=[0-9]*' "$TMP/plain.env" && ok "numbers render unquoted" \
  || bad "a number changed: $(grep '^DISK_WATCH_WARN=' "$TMP/plain.env")"

# deploy-trigger.env, which deploy-trigger sources the same way.
cat > "$TMP/trigger.yml" <<YML
- hosts: localhost
  gather_facts: false
  tasks:
    - ansible.builtin.template:
        src: $ROLE/../deploy-user/templates/deploy-trigger.env.j2
        dest: $TMP/trigger.env
        mode: "0600"
YML
python3 - "$TMP/trigger.json" "$NTFY" <<'PY'
import json, sys
json.dump({"deploy_push_trigger_url": sys.argv[2], "deploy_push_trigger_token": "tk_;$(x)"}, open(sys.argv[1], "w"))
PY
ANSIBLE_LOCALHOST_WARNING=False ANSIBLE_INVENTORY_UNPARSED_WARNING=False \
  ansible-playbook -i localhost, -c local -e "@$TMP/trigger.json" "$TMP/trigger.yml" >"$TMP/render.log" 2>&1 \
  || { cat "$TMP/render.log"; exit 1; }
# shellcheck disable=SC1091
got="$(set -u; . "$TMP/trigger.env"; printf '%s\n%s' "$DEPLOY_TRIGGER_URL" "$DEPLOY_TRIGGER_TOKEN")"
# shellcheck disable=SC2016  # the token is the literal text $(x)
[[ "$got" == "$(printf '%s\n%s' "$NTFY" 'tk_;$(x)')" ]] && ok "deploy-trigger.env sources unchanged" \
  || bad "deploy-trigger.env sourced as: $got"
ran="$(cd "$TMP" && ls ran-* 2>/dev/null || true)"
[[ -z "$ran" ]] && ok "deploy-trigger.env ran nothing" || bad "deploy-trigger.env ran a command: $ran"

# log-export.env, which log-export.sh sources, with values as a secrets file can give them.
python3 - "$TMP/export.json" <<'PY'
import json, sys
json.dump({"log_export_s3_uri": "s3://bucket/a b/$(x)", "log_export_aws_access_key_id": "id;'x'",
           "log_export_aws_secret_access_key": "se#cret `y` \\", "log_export_aws_region": "region \"z\" \\"}, open(sys.argv[1], "w"))
PY
sed -e "s#deploy-user/templates/deploy-trigger.env.j2#log-export/templates/log-export.env.j2#" -e "s#$TMP/trigger.env#$TMP/export.env#" "$TMP/trigger.yml" > "$TMP/export.yml"
ANSIBLE_LOCALHOST_WARNING=False ANSIBLE_INVENTORY_UNPARSED_WARNING=False \
  ansible-playbook -i localhost, -c local -e "@$TMP/export.json" "$TMP/export.yml" >"$TMP/render.log" 2>&1 \
  || { cat "$TMP/render.log"; exit 1; }
# shellcheck disable=SC1091
got="$(set -u; . "$TMP/export.env"; python3 -c 'import json, sys; print(json.dumps(sys.argv[1:]))' \
  "$LOG_EXPORT_S3_URI" "$AWS_ACCESS_KEY_ID" "$AWS_SECRET_ACCESS_KEY" "$AWS_DEFAULT_REGION")"
[[ "$got" == "$(python3 -c 'import json, sys; print(json.dumps(list(json.load(open(sys.argv[1])).values())))' "$TMP/export.json")" ]] \
  && ok "log-export.env sources unchanged" || bad "log-export.env sourced as: $got"

# A panic guard needs at least one second before it restarts the server.
python3 - "$ROLE/tasks/main.yml" > "$TMP/panic.yml" <<'PY'
import sys, yaml
tasks = [t for t in yaml.safe_load(open(sys.argv[1])) if "panic guard that would never" in t["name"]]
assert len(tasks) == 1
print(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "tasks": tasks}]))
PY
for case in 10:0 1:0 0:2 -5:2 10s:2; do
  rc=0
  ansible-playbook -i localhost, -c local -e notify_panic_guard_enabled=true -e "notify_panic_guard_reboot_secs=${case%:*}" "$TMP/panic.yml" >"$TMP/render.log" 2>&1 || rc=$?
  [[ $rc -eq ${case#*:} ]] && ok "the panic guard's wait ${case%:*} is judged" || bad "the panic guard's wait ${case%:*}: exit $rc, expected ${case#*:}"
done

# vps-image-age calculates with its hours, so it takes nothing but digits.
rc=0; said="$(IMAGE_AGE_HOURS='two words' IMAGE_AGE_TREE="$TMP/none" bash "$ROLE/files/vps-image-age" --dry-run 2>&1)" || rc=$?
[[ $rc -eq 2 && "$said" == *IMAGE_AGE_HOURS* && "$said" != *"two words"* ]] && ok "vps-image-age refuses hours that are not a number" \
  || bad "vps-image-age took hours that are not a number (rc $rc)"

# Every other template and task that writes a setting.
python3 -B "$ROLE/../../../scripts/tests/test_written_values.py" && ok "every setting is written as one value" \
  || bad "a setting is not written as one value"

if (( fails )); then echo "$fails failure(s)"; exit 1; fi
echo "all notify.env checks passed"
