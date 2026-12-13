#!/usr/bin/env bash
# =============================================================================
# vuln-scan.sh — Scan the RUNNING container images for CVEs with Trivy.
# =============================================================================
#
# Installed by the vuln-scan Ansible role and run daily by vuln-scan.timer.
# ansible/audit-vuln.yml runs this same script, with its own state directory,
# and fetches the reports. Dated reports accumulate under $STATE_DIR as
# patch-SLA evidence, and a fixable CRITICAL that has outstayed the self-heal
# grace window pushes an urgent alert via vps-notify (no-op until configured).
#
# Each image is scanned once, to JSON, by a Trivy container that has the
# Docker socket (it reads the image through it). The human-readable table is
# then made from that JSON by `trivy convert` in a second container with no
# socket and no network, so the scan's cost is not paid twice.
#
# Images are scanned BY IMAGE ID, not by repo:tag. Tag refs lie twice on a
# digest-pinned host: pulls by digest never move the local :latest tag (so a
# tag ref scans a stale image that is no longer running), and when no local
# tag exists Trivy pulls the registry's current tag (an image that may not be
# deployed yet). The ID is exactly what the container runs.
#
# Alerting is grace-aware: the hands-off update pipeline (weekly app-image
# rebuilds → Renovate digest PRs → auto-deploy timer) is expected to clear a
# fixable CRITICAL by itself within days. Each finding's first-seen date is
# tracked in $STATE_DIR/first-seen.json; the urgent ntfy alert only fires for
# findings still present after $GRACE_DAYS. Every fixable finding still lands
# in the dated summary the day it appears — the grace period gates the page,
# not the record. NOTE: tighten GRACE_DAYS (and the rebuild cadence) if this
# deployment must demonstrate a strict 48-hour critical-patch SLA.
#
# Report-only by design: findings never block anything. The script exits
# non-zero only when the scan itself could not run (Docker down, Trivy pull
# failed) or when any image could not be scanned, which fires the unit's
# OnFailure=notify@ hook. A failed image used to read as zero findings and
# its first-seen dates were dropped, so an intermittent failure could keep
# restarting the grace clock (2026-11-03 review, A-M7). Now the summary
# counts scanned and failed images, and the state keys of a failed image are
# carried forward unchanged.
#
# Configuration comes from the systemd unit (Environment=) or the shell:
#   TRIVY_IMAGE, SEVERITY, CACHE_DIR, STATE_DIR, RETENTION_DAYS, GRACE_DAYS,
#   NOTIFY (1, the default, sends the overdue alert; audit-vuln.yml sets 0
#   and sends its own)
# =============================================================================

set -euo pipefail

TRIVY_IMAGE="${TRIVY_IMAGE:-aquasec/trivy:0.72.0}"
SEVERITY="${SEVERITY:-HIGH,CRITICAL}"
CACHE_DIR="${CACHE_DIR:-/var/cache/trivy}"
STATE_DIR="${STATE_DIR:-/var/lib/vuln-scan}"
RETENTION_DAYS="${RETENTION_DAYS:-400}"
GRACE_DAYS="${GRACE_DAYS:-8}"
NOTIFY="${NOTIFY:-1}"

DATE_UTC="$(date -u +%F)"
OUT_DIR="$STATE_DIR/$DATE_UTC"
FIRST_SEEN="$STATE_DIR/first-seen.json"

log() { echo "[$(date -u +%H:%M:%SZ)] $*"; }

mkdir -p "$CACHE_DIR" "$OUT_DIR"
chmod 750 "$STATE_DIR" "$OUT_DIR"

# Distinct images backing the running containers, as "<image-id> <configured
# ref>" pairs: the ID is what gets scanned, the ref is only for readable
# report names. Dedupe on the ID (several containers often share one image).
mapfile -t image_pairs < <(
  docker ps -q | xargs -r docker inspect --format '{{.Image}} {{.Config.Image}}' \
    | grep -v -F "$TRIVY_IMAGE" | sort -u | awk '!seen[$1]++' || true
)
if [[ ${#image_pairs[@]} -eq 0 ]]; then
  log "No running containers found — nothing to scan."
  echo "TOTAL HIGH=0 CRITICAL=0 CRITICAL_FIXABLE=0 OVERDUE=0 (no running containers)" > "$OUT_DIR/summary.txt"
  exit 0
fi

# Pull trivy once so the per-image runs don't each block on a pull.
docker pull -q "$TRIVY_IMAGE" >/dev/null

# Resource caps on the Trivy container (this is the effective lever — the
# systemd unit's CPUWeight/MemoryHigh do not reach a docker-run child, which
# lives in dockerd's cgroup). On the 2 GB host, cap Trivy at 1 GiB with swap
# disabled for the container (--memory-swap == --memory) so a scan can never
# push the box into swap, and give it a low CPU share so it yields to the app
# tier under contention. 1 GiB is generous for the handful of small images here.
TRIVY_LIMITS=(--memory=1g --memory-swap=1g --cpu-shares=256)
# Per-image outcome: a failed image is named in failed.txt (its ref without
# the digest), its partial reports are removed so the aggregator cannot read
# an empty file as a clean one, and the run as a whole fails at the end.
scanned=0
failed=0
: > "$OUT_DIR/failed.txt"
for pair in "${image_pairs[@]}"; do
  image_id="${pair%% *}"
  ref="${pair#* }"
  # Report name from the configured ref minus any @sha256 pin — stable across
  # digest bumps, so day-to-day reports for one app keep one filename.
  safe="$(printf '%s' "${ref%%@*}" | tr '/:@' '___')"
  log "Scanning ${ref%%@*} (${image_id:7:12})"
  image_ok=1
  if ! docker run --rm "${TRIVY_LIMITS[@]}" \
    -v "$CACHE_DIR:/root/.cache/trivy" \
    -v /var/run/docker.sock:/var/run/docker.sock \
    "$TRIVY_IMAGE" image --quiet --no-progress --scanners vuln \
    --severity "$SEVERITY" --format json --output /dev/stdout "$image_id" \
    > "$OUT_DIR/trivy-$safe.json" 2>"$OUT_DIR/trivy-$safe.err"; then
    image_ok=0
  elif ! docker run --rm "${TRIVY_LIMITS[@]}" --network none \
    -v "$OUT_DIR/trivy-$safe.json:/scan/report.json:ro" \
    "$TRIVY_IMAGE" convert --quiet --scanners vuln --severity "$SEVERITY" \
    --format table --output /dev/stdout /scan/report.json \
    > "$OUT_DIR/trivy-$safe.txt" 2>>"$OUT_DIR/trivy-$safe.err"; then
    image_ok=0
  fi
  if (( image_ok )); then
    scanned=$((scanned + 1))
    rm -f "$OUT_DIR/trivy-$safe.err"
  else
    failed=$((failed + 1))
    log "FAILED to scan ${ref%%@*}: $(tail -n 3 "$OUT_DIR/trivy-$safe.err" 2>/dev/null | tr '\n' ' ')"
    rm -f "$OUT_DIR/trivy-$safe.json" "$OUT_DIR/trivy-$safe.txt"
    printf '%s\n' "${ref%%@*}" >> "$OUT_DIR/failed.txt"
  fi
done

# Aggregate the json: count HIGH/CRITICAL, attribute fixable CRITICALs to
# their image, and age each against the first-seen state file.
summary="$(python3 - "$OUT_DIR" "$FIRST_SEEN" "$GRACE_DAYS" "$DATE_UTC" "$scanned" "$failed" <<'PY'
import datetime, glob, json, os, sys

out, state_path, grace_days, today_s, scanned, failed = (
    sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4],
    int(sys.argv[5]), int(sys.argv[6]))
today = datetime.date.fromisoformat(today_s)

try:
    with open(state_path) as fh:
        state = json.load(fh)
except (OSError, ValueError):
    state = {}

# The images that could not be scanned this run, in every form a state key
# may name them: the configured ref without its digest, that ref without its
# tag (what Trivy's RepoDigests reduce to), and the report file name.
failed_refs = []
try:
    with open(os.path.join(out, "failed.txt")) as fh:
        failed_refs = [line.strip() for line in fh if line.strip()]
except OSError:
    pass
failed_names = set()
for ref in failed_refs:
    failed_names.add(ref)
    last = ref.rsplit("/", 1)[-1]
    if ":" in last:
        failed_names.add(ref[: len(ref) - len(last)] + last.split(":", 1)[0])
    failed_names.add(ref.replace("/", "_").replace(":", "_").replace("@", "_"))

high = crit = 0
fixable = []  # (key, image, description)
for path in sorted(glob.glob(os.path.join(out, "trivy-*.json"))):
    try:
        with open(path) as fh:
            doc = json.load(fh)
    except (ValueError, OSError):
        continue
    meta = doc.get("Metadata") or {}
    refs = meta.get("RepoDigests") or meta.get("RepoTags") or []
    image = refs[0].split("@")[0] if refs else \
        os.path.basename(path)[len("trivy-"):-len(".json")]
    for res in doc.get("Results") or []:
        for v in res.get("Vulnerabilities") or []:
            sev = (v.get("Severity") or "").upper()
            if sev == "HIGH":
                high += 1
            elif sev == "CRITICAL":
                crit += 1
                if v.get("FixedVersion"):
                    key = f"{v.get('VulnerabilityID')}|{v.get('PkgName')}|{image}"
                    fixable.append((key, image, (
                        f"{v.get('VulnerabilityID')} {v.get('PkgName')} "
                        f"{v.get('InstalledVersion')} -> {v.get('FixedVersion')}")))

# Age each finding; keep only findings seen this run in the state so anything
# the pipeline fixed drops out (a re-appearing finding restarts its clock).
# A finding on an image that could not be scanned this run was neither seen
# nor fixed: its first-seen date is carried forward as it stands.
new_state, lines, overdue = {}, [], []
for key, image, desc in fixable:
    first = state.get(key, today_s)
    new_state[key] = first
    age = (today - datetime.date.fromisoformat(first)).days
    line = f"[{image}] {desc} (seen {first})"
    lines.append(line)
    if age >= grace_days:
        overdue.append(line)
carried = 0
for key, first in state.items():
    if key in new_state:
        continue
    image = key.rsplit("|", 1)[-1]
    if image in failed_names:
        new_state[key] = first
        carried += 1

tmp = state_path + ".tmp"
with open(tmp, "w") as fh:
    json.dump(new_state, fh, indent=0, sort_keys=True)
os.replace(tmp, state_path)

print(f"TOTAL HIGH={high} CRITICAL={crit} "
      f"CRITICAL_FIXABLE={len(fixable)} OVERDUE={len(overdue)} "
      f"SCANNED={scanned} FAILED={failed}")
for line in lines[:25]:
    print(f"  FIXABLE: {line}")
for line in overdue[:25]:
    print(f"  OVERDUE: {line}")
for ref in failed_refs:
    print(f"  FAILED: {ref} could not be scanned; its findings are not counted above")
if carried:
    print(f"  CARRIED: {carried} first-seen date(s) kept for the images that failed")
PY
)"

printf '%s\n' "$summary" | tee "$OUT_DIR/summary.txt"

overdue="$(printf '%s\n' "$summary" | head -n1 | sed -E 's/.*OVERDUE=([0-9]+).*/\1/')"
if [[ "$NOTIFY" == 1 && "${overdue:-0}" -gt 0 && -x /usr/local/bin/vps-notify ]]; then
  detail="$(printf '%s\n' "$summary" | grep '^  OVERDUE: ' | head -5)"
  /usr/local/bin/vps-notify \
    "Vulnerability scan: ${overdue} fixable CRITICAL CVE(s) past grace" \
    "Fixes have been available for ${GRACE_DAYS}+ days and the update pipeline has NOT cleared them — this needs a human. ${detail}
See ${OUT_DIR}/summary.txt." \
    urgent \
    rotating_light,package
fi

# Prune old reports so evidence accumulates without filling the disk.
find "$STATE_DIR" -mindepth 1 -maxdepth 1 -type d -mtime "+$RETENTION_DAYS" -exec rm -rf {} + 2>/dev/null || true

if (( failed > 0 )); then
  log "Scan incomplete — $failed of $((scanned + failed)) image(s) could not be scanned; see $OUT_DIR/failed.txt and the trivy-*.err files"
  exit 1
fi
log "Scan complete — $scanned image(s) scanned, reports in $OUT_DIR"
