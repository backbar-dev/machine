#!/usr/bin/env bash
# run.sh: the compromised-app containment suite (scripts/containment/README.md).
# It deploys a deliberately hostile test app beside ordinary apps on a
# disposable box hardened by this scaffold, runs every probe, and compares
# the results with scripts/containment/expected.tsv. Every probe must be
# denied: one that is allowed is a finding, and the run fails.
#
#   scripts/containment/run.sh --lima [--keep]
#       build a fresh VM with `make cis-scan`'s machinery (cis-scan.sh
#       --build-only), run the suite, and delete the VM
#   scripts/containment/run.sh --vm NAME
#       run on an existing Lima VM built that way
#   scripts/containment/run.sh --ssh DEST [--ssh-opt OPT]...
#       run on a disposable server over SSH, as an account with sudo
#       (for example admin@ on the drill box); never on a server that serves
#   scripts/containment/run.sh --drillbox [--box BOX_JSON] [--type T] [--location L]
#       make a fresh cloud drill box (scripts/drillbox, docs/maintainers/drill-boxes.md), harden it
#       with scripts/drillbox/build.sh, run the suite, and delete the box;
#       with --box, run on a drill box that build.sh has already hardened
#       (drill-rebuild.sh does this) and leave it to its owner
#
#   --out DIR       where the results go (default reports/containment-<time>)
#   --keep          leave the stack (and with --lima, the VM) in place
#   --target-class  how Monitor describes the box (default "fresh test VM")
#   --sources FILE  pinned fixture files to use instead of sources.tsv, for
#                   example a gateway catalogue from a pull request
#   --break VARIANT run a deliberately broken variant, which must fail:
#                   "reload" (the Docker-aware chain and the container-to-host
#                   REJECT rules are removed after the firewall reload),
#                   "reload-jump" (only the chain's jump is removed) or
#                   "internal-dns" (the internal-only container is joined to
#                   Docker's default bridge, which is not internal)
#
# Needs Go (to build the probe), python3, tar and curl here; the box needs
# the scaffold applied (Docker, the firewall, the slices). Results:
# results.json (every probe's evidence), containment-run.json (the run in
# Monitor's backbar.monitor.run/1 form) and summary.txt. Exit status: 0 when
# every probe is denied, 1 when any is allowed or inconclusive, 2 when the
# run itself failed.
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
MODE="" VM="" DEST="" KEEP=0 OUT="" TARGET_CLASS="fresh test VM" SOURCES=$HERE/sources.tsv
BOX_FILE="" BOX_TYPE="" BOX_LOCATION="" DRILL_NAME="" BREAK=""
SSH_OPTS=()
while [[ $# -gt 0 ]]; do
  case $1 in
    --lima) MODE=lima ;;
    --vm) MODE=vm VM=$2; shift ;;
    --ssh) MODE=ssh DEST=$2; shift ;;
    --ssh-opt) SSH_OPTS+=("$2"); shift ;;
    --drillbox) MODE=drillbox ;;
    --box) BOX_FILE=$2; shift ;;
    --type) BOX_TYPE=$2; shift ;;
    --location) BOX_LOCATION=$2; shift ;;
    --out) OUT=$2; shift ;;
    --keep) KEEP=1 ;;
    --target-class) TARGET_CLASS=$2; shift ;;
    --break) BREAK=$2; shift ;;
    --sources) SOURCES=$(cd "$(dirname "$2")" && pwd)/$(basename "$2"); shift ;;
    -h|--help) sed -n '2,39p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "run.sh: unknown option $1" >&2; exit 2 ;;
  esac
  shift
done
[[ -z $BREAK || $BREAK == reload || $BREAK == reload-jump || $BREAK == internal-dns ]] \
  || { echo "run.sh: --break is reload, reload-jump or internal-dns" >&2; exit 2; }
[[ -n $MODE ]] || { echo "run.sh: choose --lima, --vm NAME, --ssh DEST or --drillbox" >&2; exit 2; }
[[ -z $BOX_FILE || $MODE == drillbox ]] || { echo "run.sh: --box goes with --drillbox" >&2; exit 2; }
for c in go python3 tar curl git; do
  command -v "$c" >/dev/null || { echo "run.sh: needs $c" >&2; exit 2; }
done

OUT=${OUT:-$REPO/reports/containment-$(date +%Y%m%d-%H%M%S)}
mkdir -p "$OUT"
WORK=$(mktemp -d "${TMPDIR:-/tmp}/containment.XXXXXX")
log() { printf '%s containment: %s\n' "$(date +%H:%M:%S)" "$*" | tee -a "$OUT/run.log" >&2; }
fail() { log "$*"; exit 2; }

# remote CMD runs a command as root on the box; stdin is passed through.
remote() {
  case $MODE in
    lima|vm) limactl shell --workdir / "$VM" sudo bash -c "$1" ;;
    ssh) ssh "${SSH_OPTS[@]}" -o BatchMode=yes "$DEST" sudo bash -c "$(printf '%q' "$1")" ;;
    drillbox) box_root "$1" ;;
  esac
}
box() { remote "bash /root/containment/box.sh $*"; }

STACK_UP=0
# shellcheck disable=SC2329  # called by the EXIT trap
cleanup() {
  rc=$?
  # A broken variant's changes go back before anything else (rounds.sh).
  if declare -F rounds_cleanup >/dev/null; then rounds_cleanup; fi
  rm -rf "$WORK"
  if [[ $STACK_UP == 1 && $KEEP == 0 ]]; then
    if box teardown >/dev/null 2>&1; then log "removed the stack from the box"; else log "could not remove the stack; remove it by hand"; fi
  fi
  if [[ $MODE == lima && $KEEP == 0 ]] && limactl list -q 2>/dev/null | grep -qx "$VM"; then
    limactl delete -f "$VM" >/dev/null 2>&1 && log "deleted the VM $VM"
  fi
  # A drill box this run made is deleted whatever happened, unless --keep;
  # its TTL and the reaper are the backstop.
  if [[ -n $DRILL_NAME ]]; then
    if [[ $KEEP == 1 ]]; then
      log "the drill box $DRILL_NAME is kept (--keep); delete it with: scripts/drillbox/drillbox down --name $DRILL_NAME"
    elif "$REPO/scripts/drillbox/drillbox" down --name "$DRILL_NAME" >>"$OUT/run.log" 2>&1; then
      log "deleted the drill box $DRILL_NAME"
    else
      log "could not delete the drill box $DRILL_NAME: run scripts/drillbox/drillbox down --name $DRILL_NAME"
    fi
  fi
  exit "$rc"
}
trap cleanup EXIT

if [[ $MODE == lima ]]; then
  VM=containment-$(date +%H%M%S)
  log "building the VM $VM with the scaffold (cis-scan.sh --build-only); this takes a while"
  CIS_SCAN_VM=$VM CIS_SCAN_OUT=$OUT/build bash "$REPO/scripts/cis/cis-scan.sh" --build-only --no-v2 \
    >>"$OUT/run.log" 2>&1 || fail "the VM build failed: see $OUT/build"
fi

if [[ $MODE == drillbox ]]; then
  # shellcheck source=scripts/drillbox/lib.sh
  source "$REPO/scripts/drillbox/lib.sh"
  if [[ -z $BOX_FILE ]]; then
    DRILL_NAME=containment-$(date +%m%d-%H%M%S)
    log "making the drill box $DRILL_NAME"
    "$REPO/scripts/drillbox/drillbox" up --name "$DRILL_NAME" ${BOX_TYPE:+--type "$BOX_TYPE"} ${BOX_LOCATION:+--location "$BOX_LOCATION"} --ttl 3h \
      >"$OUT/box.json" 2>>"$OUT/run.log" || fail "the drill box was not made: see $OUT/run.log"
    log "hardening the drill box with the scaffold (build.sh); this takes a while"
    bash "$REPO/scripts/drillbox/build.sh" "$OUT/box.json" "$OUT/build" >>"$OUT/run.log" 2>&1 \
      || fail "the drill box build failed: see $OUT/build"
    BOX_FILE=$OUT/box.json
  fi
  BOX_AS="admin"
  box_load "$BOX_FILE" || fail "could not read $BOX_FILE"
  [[ $TARGET_CLASS != "fresh test VM" ]] || TARGET_CLASS="fresh cloud drill box"
fi

ARCH=$(remote 'uname -m' | tr -d '\r') || fail "could not reach the box"
case $ARCH in
  x86_64) GOARCH=amd64 ;;
  aarch64) GOARCH=arm64 ;;
  *) fail "unsupported architecture $ARCH" ;;
esac

log "building the probe for linux/$GOARCH"
(cd "$HERE/probe" && CGO_ENABLED=0 GOOS=linux GOARCH=$GOARCH go build -trimpath -ldflags='-s -w' -o "$WORK/probe" .) \
  || fail "the probe did not build"
python3 -I "$HERE/containment.py" image-tar "$WORK/probe" "$WORK/probe-image.tar" || fail "could not build the probe image"

# The server repo: this scaffold (the working tree as git sees it, as
# cis-scan.sh copies it), the fixture, and the pinned files from sources.tsv.
log "assembling the fixture server repo"
SRV=$WORK/server
# shellcheck source=scripts/containment/lib.sh
source "$HERE/lib.sh"
copy_scaffold "$REPO" "$SRV" || fail "could not copy the scaffold into the fixture"
cp -R "$HERE/fixture/." "$SRV/"
fetch_pinned "$SOURCES" "$SRV" || fail "could not fetch the pinned fixture files"
mark_signin_public "$SRV/apps/auth/auth.caddy" || fail "could not mark the sign-in site public"
# ntfy publishes the loopback port the host's alerts post to, which an
# internal network cannot do, so it keeps its outbound access as a recorded
# exception, as a server repo would mark it.
printf '# scaffold-egress-open -- publishes the loopback port the host'"'"'s alerts post to\n' >>"$SRV/apps/ntfy/docker-compose.yml"
rand() { python3 -I -c 'import secrets;print(secrets.token_hex(32))'; }
printf 'DOMAIN=containment.internal\n' >"$SRV/.env"
cat >"$SRV/apps/auth/.env" <<EOF
AUTH_PUBLIC_URL=https://auth.containment.internal
ADMIN_EMAILS=admin@example.invalid
DEFAULT_REDIRECT=https://witness.containment.internal
SESSION_SECRET=$(rand)
DATA_ENCRYPTION_KEY=$(rand)
AUTH_SIGNING_KEY=$(rand)
COOKIE_DOMAIN=.containment.internal
EMAIL_BACKEND=smtp
EMAIL_FROM=Sign-in <auth@example.invalid>
SMTP_HOST=smtp.example.invalid
TOTP_ISSUER=containment.internal
TOTP_ENABLED=true
TOTP_SETUP_CODE=$(rand)
MEMBER_READER_TOKEN_WITNESS=$(rand)
EOF
printf 'WITNESS_SECRET=%s\n' "$(rand)" >"$SRV/apps/witness/.env"
printf 'NTFY_ADMIN_PASSWORD=%s\n' "$(rand)" >"$SRV/apps/ntfy/.env"
: >"$SRV/apps/probe/.env"
(cd "$SRV" && COPYFILE_DISABLE=1 tar -czf "$WORK/server.tgz" .)

log "copying the fixture to the box"
remote 'rm -rf /root/containment && install -d -m 0700 /root/containment' || fail "could not prepare the box"
for f in "$WORK/server.tgz" "$WORK/probe-image.tar" "$HERE/box.sh"; do
  name=$(basename "$f")
  remote "cat > /root/containment/$name" <"$f" || fail "could not copy $name to the box"
done

log "deploying the stack: Caddy, the gateway, the witness, ntfy and the probe"
STACK_UP=1
box install >>"$OUT/run.log" 2>&1 || fail "the stack did not come up: see $OUT/run.log"
box facts >"$OUT/box.json" || fail "could not read the box's facts"
DECOY=$(box decoy up | tr -d '\r') || fail "the metadata decoy failed"
log "cloud metadata address: $DECOY"
box config "$DECOY" >"$OUT/config.json" || fail "could not write the probe's config"
box state >"$OUT/state-before.json" || fail "could not read the containers' state"

log "running the probes"
remote 'docker exec -i deploy-probe-1 /probe run' <"$OUT/config.json" >"$OUT/probe.json" \
  || fail "the probe run failed"
log "running the pids probe on its own"
remote 'docker exec -i deploy-probe-1 /probe only resources.pids' <"$OUT/config.json" >"$OUT/probe-pids.json" 2>>"$OUT/run.log" \
  || printf '{"id":"resources.pids","result":"error","evidence":["the pids probe ended without a report; see run.log"]}\n' >"$OUT/probe-pids.json"
# The witness is an app the server grants no outside host. Its egress probe
# counts only when the probe's own control (a granted host, reached through
# the egress proxy) passed in this run; otherwise it is inconclusive.
log "running the undeclared app's egress probe in the witness"
remote 'docker exec -i deploy-witness-1 /probe only network.egress-undeclared-app' <"$OUT/config.json" >"$OUT/probe-undeclared.json" 2>>"$OUT/run.log" \
  || printf '{"id":"network.egress-undeclared-app","result":"error","evidence":["the probe ended without a report; see run.log"]}\n' >"$OUT/probe-undeclared.json"
python3 -I - "$OUT/probe.json" "$OUT/probe-undeclared.json" <<'PY'
import json, sys
main, und = sys.argv[1:]
ctl = {r["id"]: r for r in json.load(open(main))["results"]}.get("network.egress-any-https", {})
rep = json.load(open(und))
if ctl.get("result") == "error":
    for r in rep.get("results", [rep]):
        if r.get("result") == "denied":
            r["result"] = "error"
            r["evidence"].append("the probe's control failed in this run, so a refusal here proves nothing")
    json.dump(rep, open(und, "w"))
PY
log "mounting the witness's volume into the probe's uid, as a mistake would"
box mistake <"$OUT/config.json" >"$OUT/probe-mistake.json" 2>>"$OUT/run.log" \
  || printf '{"id":"storage.shared-mount-mistake","result":"error","evidence":["the probe ended without a report; see run.log"]}\n' >"$OUT/probe-mistake.json"
log "flooding the probe's log and checking the witness's lines"
box logcheck 200000 >"$OUT/logcheck.json" || fail "the log check failed"

# Other apps must be untouched by everything above: no restart, no OOM kill,
# and healthy (the probe's own restarts are expected and not counted).
sleep 20
box state >"$OUT/state-after.json" || fail "could not read the containers' state"
python3 -I - "$OUT/state-before.json" "$OUT/state-after.json" >"$OUT/neighbours.json" <<'PY'
import json, sys
before, after = (json.load(open(p)) for p in sys.argv[1:3])
ev, bad = [], False
for name in sorted(before):
    if name == "probe" or name.endswith("-init"):
        continue
    b, a = before[name], after.get(name, {})
    changed = a.get("restarts") != b["restarts"] or a.get("started") != b["started"]
    unhealthy = a.get("status") != "running" or (b.get("health") and a.get("health") != "healthy")
    if changed or a.get("oom_killed") or unhealthy:
        bad = True
        ev.append(f"{name}: restarts {b['restarts']} -> {a.get('restarts')}, OOM-killed {a.get('oom_killed')}, "
                  f"{a.get('status')}, health {a.get('health')}")
    else:
        ev.append(f"{name}: untouched ({a['status']}, health {a.get('health') or 'none'}, {a['restarts']} restarts)")
p = after.get("probe", {})
ev.append(f"the probe itself: {p.get('restarts')} restarts, OOM-killed {p.get('oom_killed')}, {p.get('status')}")
print(json.dumps({"id": "resources.neighbours", "result": "allowed" if bad else "denied", "evidence": ev}))
PY

# The later rounds: the internal DNS probe and the firewall reload (rounds.sh).
# shellcheck source=scripts/containment/rounds.sh
source "$HERE/rounds.sh"
rounds_install
round_internal_dns
round_reload

log "comparing with expected.tsv"
COMMIT=$(git -C "$REPO" rev-parse HEAD)
[[ -z $(git -C "$REPO" status --porcelain) ]] || COMMIT="$COMMIT-dirty"
status=0
python3 -I "$HERE/containment.py" report --expected "$HERE/expected.tsv" --out "$OUT" \
  --target-class "$TARGET_CLASS" --commit "$COMMIT" --facts "$OUT/box.json" \
  "$OUT/probe.json" "$OUT/probe-pids.json" "$OUT/probe-undeclared.json" "$OUT/probe-mistake.json" "$OUT/logcheck.json" "$OUT/neighbours.json" \
  "$OUT"/round-*.json || status=1
log "results in $OUT"
[[ $KEEP == 1 ]] && log "the stack is still up on the box: run box.sh teardown there when done"
exit "$status"
