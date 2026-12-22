#!/usr/bin/env bash
#
# check-caddy-adapt.sh: load this server's Caddy configuration exactly as the
# Caddy container assembles it at start, and refuse it if Caddy would refuse
# it.
#
# The renderer checks each app's snippet on its own, but only Caddy can tell
# whether the assembled whole parses: an `import` of a snippet that no file
# defines (error_pages, role_gate_person from a newer gateway catalogue), a
# directive Caddy does not know, or a site address used twice. On the box any
# of those stops Caddy, and every site on the server, the sign-in gateway
# included, goes down with it. This check finds them before the deploy.
#
# It runs the Caddy image pinned in scaffold/docker/caddy.base.yml with no
# network, builds the configuration with the scaffold's own run-caddy.sh from
# the committed Caddyfile and .generated/caddy/apps.caddy, and runs
# `caddy adapt --validate` on it. No secret is read: {$VARS} in the routes get
# placeholder values.
#
#   bash scaffold/scripts/server/check-caddy-adapt.sh
#
# Needs Docker. Run it after re-rendering the routes.
#
#   check-caddy-adapt.sh --compose-config FILE
#
# is how a server asks, before a deploy (vps-deploy-stack-gate). FILE is the
# release's stack as `docker compose config --format json` resolves it. The
# image, the memory limit and the settings then come from the release's own
# caddy service, so the configuration checked is the one it would load. The
# image must already be on the server; this check never pulls it. The settings
# go to the container alone, and any that Caddy repeats is replaced by its
# name in the output.
#
# The server runs root's own copy of this script. Everything it takes from
# the release is data here: run-caddy.sh runs only inside the container.
#
# Exit 0: Caddy accepts the configuration, or the stack has no caddy service.
# Exit 1: Caddy refuses it; one line of the output reads
# "check-caddy-adapt: Caddy refuses this configuration because REASON".
# Exit 2: the check could not be made, which says nothing about the
# configuration.

set -euo pipefail

# The server repo root: this file is installed at <server>/scaffold/scripts/server/,
# so three levels up, unless the calling shim says otherwise.
ROOT_DIR="${SERVER_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)}"
cd "$ROOT_DIR"

fail() { echo "check-caddy-adapt: $*" >&2; exit 2; }
refuse() { echo "check-caddy-adapt: Caddy refuses this configuration because $*" >&2; exit 1; }

compose_config=""
case "${1:-}" in
  "") ;;
  --compose-config) compose_config="${2:?--compose-config needs a file}" ;;
  *) fail "usage: check-caddy-adapt.sh [--compose-config FILE]" ;;
esac

CADDY_BASE="scaffold/docker/caddy.base.yml"
RUN_CADDY="scaffold/docker/run-caddy.sh"
BUNDLE=".generated/caddy/apps.caddy"
needs_files() {
  [ -f "$CADDY_BASE" ] && [ -f "$RUN_CADDY" ] \
    || fail "the scaffold submodule is not checked out. Run: git submodule update --init"
  [ -f Caddyfile ] || refuse "there is no Caddyfile at the repository root; the server template ships one, so restore it from the template"
  [ -f "$BUNDLE" ] \
    || refuse "$BUNDLE is missing. Run: bash scaffold/docker/render-caddy-routes.sh && git add .generated"
}
command -v docker >/dev/null 2>&1 || fail "Docker is needed to run Caddy for this check"

WORK="$(mktemp -d)"
container="caddy-check-$$-$RANDOM"
started=0
# shellcheck disable=SC2329  # called by the trap
cleanup() {
  # Stopping the docker client does not stop its container.
  if [ "$started" -eq 1 ]; then limited 30 docker rm -f "$container" >/dev/null 2>&1 || true; fi
  rm -rf "$WORK"
}
trap cleanup EXIT
trap 'exit 2' HUP INT TERM
# macOS has no timeout command; a server always has one.
limited() { if command -v timeout >/dev/null 2>&1; then timeout -k 5 "$@"; else shift; "$@"; fi; }

: > "$WORK/env"
memory=268435456
if [ -n "$compose_config" ]; then
  # The settings run-caddy.sh and the routes read are passed as they are. Any
  # other setting the service has is passed as a placeholder, because it could
  # be a secret. One that the service lacks stays unset, as it will be.
  python3 -I - "$compose_config" "$WORK" <<'PY' || fail "the resolved stack could not be read"
import json, os, sys
svc = (json.load(open(sys.argv[1])).get("services") or {}).get("caddy")
def write(name, text):
    with open(os.path.join(sys.argv[2], name), "w") as f:
        f.write(text)
if svc is None:
    write("absent", "")
    sys.exit(0)
if "/usr/local/bin/run-caddy.sh" not in (svc.get("command") or []):
    sys.exit("check-caddy-adapt: the caddy service does not start with run-caddy.sh")
write("image", svc.get("image") or "")
# The release's own limit, because run-caddy.sh derives settings from it.
write("memory", str(max(64 << 20, min(512 << 20, int(svc.get("mem_limit") or 256 << 20)))))
plain = ("DOMAIN", "ACME_EMAIL", "VPS_RESTORE_LOCAL_TLS", "GOMEMLIMIT")
lines = []
for name, value in (svc.get("environment") or {}).items():
    value = str(value if value is not None else "").replace("$$", "$")
    if name not in plain and not name.startswith("CADDY_"):
        value = "placeholder"
    if "\n" in name + value or "\r" in value:
        sys.exit(f"check-caddy-adapt: the caddy service's {name} has a line break in it")
    lines.append(f"{name}={value}\n")
write("env", "".join(lines))
PY
  if [ -e "$WORK/absent" ]; then
    echo "check-caddy-adapt: this stack has no caddy service, so there is nothing to check."
    exit 0
  fi
  needs_files
  CADDY_IMAGE="$(cat "$WORK/image")"
  memory="$(cat "$WORK/memory")"
  limited 30 docker image inspect "$CADDY_IMAGE" >/dev/null 2>&1 \
    || fail "the Caddy image $CADDY_IMAGE is not on this server"
else
  needs_files
  CADDY_IMAGE="$(grep -oE 'image: *caddy:[^ ]+@sha256:[0-9a-f]{64}' "$CADDY_BASE" | head -1 | sed 's/^image: *//')"
  [ -n "$CADDY_IMAGE" ] || fail "no digest-pinned caddy image found in $CADDY_BASE"
  docker image inspect "$CADDY_IMAGE" >/dev/null 2>&1 || docker pull -q "$CADDY_IMAGE" >/dev/null \
    || fail "$CADDY_IMAGE could not be pulled"
  # Every {$VAR} the routes read gets a placeholder; DOMAIN gets a
  # real-looking domain so the site addresses parse.
  echo DOMAIN=example.com > "$WORK/env"
  { cat Caddyfile "$BUNDLE" | grep -oE '\{\$[A-Za-z_][A-Za-z0-9_]*' || true; } | cut -c3- | sort -u \
    | awk '$0 != "DOMAIN" { print $0 "=ci-placeholder" }' >> "$WORK/env"
fi

# run-caddy.sh assembles /tmp/Caddyfile and then starts Caddy. The copy here
# stops at the assembly and adapts instead, so the configuration checked is
# the one production builds. If run-caddy.sh no longer ends that way, this
# check must be updated with it, so that case never counts as a pass.
# Exit 10 is Caddy's own refusal, apart from every other way to fail (Docker
# uses 125 to 127, and a killed process exits 137).
# shellcheck disable=SC2016  # the literal line in run-caddy.sh
run_line='exec caddy run --config "$generated_config" --adapter caddyfile'
if [ -L "$RUN_CADDY" ] || ! grep -qxF "$run_line" "$RUN_CADDY"; then
  fail "$RUN_CADDY no longer ends with the line this check replaces; update check-caddy-adapt.sh to match it"
fi
awk -v line="$run_line" '$0 == line {
    print "rc=0; caddy adapt --config \"$generated_config\" --adapter caddyfile --validate >/dev/null || rc=$?"
    print "[ \"$rc\" -ne 1 ] || rc=10"
    print "exit \"$rc\""
    next
  } { print }' "$RUN_CADDY" > "$WORK/run-caddy.sh"

# The script goes in on stdin, so the container mounts nothing but the two
# files Caddy reads. NET_BIND_SERVICE is the one capability the caddy service
# keeps: the image's binary carries it, and does not start without it. With no
# network it gives nothing. If the host runs short of memory, the kernel ends
# this container before any app. --log-driver none keeps Caddy's output, which
# can repeat a setting, out of the server's logs.
echo "Adapting the assembled Caddy configuration with $CADDY_IMAGE"
started=1
rc=0
owned=mode=0700,uid=65531,gid=65531   # as caddy-init leaves the volumes
limited "${CADDY_CHECK_TIMEOUT:-120}" docker run --rm -i --name "$container" --pull never \
    --network none --user 65531:65531 --read-only \
    --cap-drop ALL --cap-add NET_BIND_SERVICE --security-opt no-new-privileges:true \
    --memory "$memory" --memory-swap "$memory" --pids-limit 128 --cpu-shares 128 \
    --oom-score-adj 1000 --log-driver none \
    --tmpfs /tmp --tmpfs "/data:$owned" --tmpfs "/config:$owned" --tmpfs "/var/log/caddy:$owned" \
    --env-file "$WORK/env" \
    -v "$ROOT_DIR/Caddyfile:/etc/caddy/Caddyfile:ro" \
    -v "$ROOT_DIR/$BUNDLE:/etc/caddy/apps.caddy:ro" \
    --entrypoint /bin/sh "$CADDY_IMAGE" -s < "$WORK/run-caddy.sh" > "$WORK/out" 2>&1 || rc=$?
if [ "$rc" -eq 0 ]; then
  echo "check-caddy-adapt: Caddy accepts the assembled configuration."
  exit 0
fi

# Caddy's error alone, without its start-up log, control characters or the
# value of any setting.
out="$(python3 -I - "$WORK" <<'PY'
import json, os, re, sys
work = sys.argv[1]
text = open(os.path.join(work, "out"), errors="replace").read()
errors = []
for line in text.splitlines():
    if line.startswith("Error:"):
        errors.append(line)
    elif line.startswith("{"):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("level") in ("error", "fatal", "panic"):
            errors.append(f"Error: {entry.get('msg')} {entry.get('error', '')}".rstrip())
text = "\n".join(errors or text.splitlines()[-5:])
env = [l.rstrip("\n").split("=", 1) for l in open(os.path.join(work, "env"))]
for name, value in sorted(env, key=lambda e: -len(e[1])):
    if len(value) > 1 and value not in ("placeholder", "ci-placeholder"):
        text = re.sub(re.escape(value), lambda m: "{$" + name + "}", text, flags=re.I)
print(re.sub(r"[^\n\x20-\x7e]", " ", text)[:2000])
PY
)" || fail "the check's own output could not be read (exit $rc)"

case "$rc" in
  10) ;;
  124|137) fail "the check was ended before Caddy answered (exit $rc: it ran out of time or memory)" ;;
  *) fail "the check could not run (exit $rc): $out" ;;
esac
# Caddy's volumes are empty here, because they hold private keys, and there is
# no network. An error from either is about this check and not a verdict.
if grep -Eq ' /(data|config|var/log/caddy|tmp|run)(/[^ ]*)?: (no such file|permission denied|read-only file system|no space left)|: (dial|lookup) ' <<<"$out"; then
  fail "the configuration needs one of Caddy's volumes or the network, which this check does not give it: $out"
fi

printf '%s\n' "$out" >&2
if grep -q 'File to import not found' <<<"$out"; then
  snippet="$(sed -n 's/.*File to import not found: \([^,"]*\).*/\1/p' <<<"$out" | head -1)"
  reason="a route imports the snippet '$snippet', which no file on this server defines"
  remedy="Either define the snippet (the role guards come from the gateway's
catalogue, apps/auth/auth.caddy, copied from vps-scaffold-auth's
deploy/auth.caddy; error_pages comes with the site builder, apps/orchestrator/
orchestrator.caddy) or remove the import from the app's .caddy file."
else
  matcher="$(sed -n 's/.*matcher is defined more than once: \(@[^ ,]*\).*/\1/p' <<<"$out" | head -1)"
  if [ -n "$matcher" ]; then
    reason="the matcher '$matcher' is defined more than once in one site"
  else
    reason="Caddy reports $(sed -n 's/^Error: //p' <<<"$out" | head -1 | tail -c 300)"
  fi
  remedy="The line number above counts from the top of the assembled file
(the global options, then the Caddyfile, then .generated/caddy/apps.caddy).
Fix the app's .caddy file it points to. For an app declared in backbar.yaml, run
scaffold/scripts/server/render-backbar-compose.py, which writes that file."
fi
cat >&2 <<EOF

check-caddy-adapt: Caddy refuses this configuration because $reason
Caddy would not start on the server, and every site would go down.
$remedy Then re-render with:
bash scaffold/docker/render-caddy-routes.sh
EOF
exit 1
