#!/usr/bin/env bash
#
# baseline.sh: the per-release performance baseline (design-docs/research/perf-waterfall-2026-12.md,
# docs/maintainers/drill-boxes.md "The performance baseline").
#
# Run by a maintainer once a Machine release has been tagged. It makes the two disposable drill boxes of
# the waterfall, runs five stages in three interleaved rounds (the native Go control, Caddy with TLS, the
# production preamble, forward_auth with Interlock signing, and a Circuit page), records CPU a request for
# each process, deletes both boxes, writes bench/waterfall/results-<date>.json (schema
# backbar.perf-waterfall/1), compares it with the previous results file, and reports a regression. It never
# blocks a release: the report is an ntfy message and a line in the release's notes, and nothing else.
#
#   bench/waterfall/baseline.sh [--tag vYYYY.MM.DD] [--no-publish]
#
# Needs what run.sh needs: Go, ssh, rsync, the drillbox token (drillbox store-token), and checkouts of
#   BASE      this repository (default: the checkout this file is in),
#   GATEWAY   vps-scaffold-auth, the gateway (Interlock); its checked-out commit is what is measured,
#   TEMPLATE  vps-app-template, the Circuit starter app (its origin/main is what is measured).
# --tag names the Machine release (default: the latest tag in BASE); the renderer and Caddy base are read
# from that tag. A run takes about 25 minutes and costs under US$0.10 (a cpx12 and a cpx22 for one billed
# hour); it stops after 40 minutes whatever it is doing, and the boxes' lifetime is one hour, after which
# the drillbox reaper deletes them as well.
#
# The results file is written into BASE's bench/waterfall/. Commit it on a branch and open a pull request.
# Optional, for the report: BASELINE_NTFY_URL (an ntfy topic URL to post a regression to; unset, the report
# is printed only). The release note is added with `gh release edit` when the tag has a GitHub release.
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
BASE=${BASE:-$(cd "$HERE/../.." && pwd)}
export BASE
TAG=""
PUBLISH=1
while [[ $# -gt 0 ]]; do
  case $1 in
    --tag) TAG=${2:?--tag needs a tag}; shift 2 ;;
    --no-publish) PUBLISH=0; shift ;;
    *) echo "baseline.sh: unknown option $1" >&2; exit 2 ;;
  esac
done
say() { printf '%s %s\n' "$(date +%H:%M:%S)" "$*" >&2; }
git -C "$BASE" fetch -q --tags origin || say "could not fetch tags; using what is checked out"
TAG=${TAG:-$(git -C "$BASE" tag --list 'v*' --sort=-v:refname | head -1)}
[[ -n $TAG ]] || { echo "baseline.sh: no release tag in $BASE; give one with --tag" >&2; exit 2; }
git -C "$BASE" rev-parse -q --verify "refs/tags/$TAG^{commit}" >/dev/null || { echo "baseline.sh: $TAG is not a tag in $BASE" >&2; exit 2; }
export BASE_REF="refs/tags/$TAG"
export DRILLBOX=${DRILLBOX:-$BASE/scripts/drillbox/drillbox}
export MODE=baseline TTL=1h
RUN=${RUN:-pb-$(date +%m%d%H%M)}
export RUN
OUT=${OUT:-${XDG_STATE_HOME:-$HOME/.local/state}/backbar/perf-baseline/$TAG-$(date +%Y%m%d%H%M)}
mkdir -p "$OUT"
DATE=$(date -u +%F)

say "Baseline for $TAG, boxes $RUN-sut and $RUN-lg, output $OUT"
T=()
if command -v timeout >/dev/null; then T=(timeout --kill-after=60 2400); elif command -v gtimeout >/dev/null; then T=(gtimeout --kill-after=60 2400); fi
"${T[@]}" bash "$HERE/run.sh" "$OUT"
[[ -s $OUT/results.jsonl ]] || { echo "baseline.sh: the run left no results" >&2; exit 1; }

# What the two boxes cost, from the drillbox ledger (billed per started hour).
COST=$("$DRILLBOX" spend --json | python3 -I -c '
import json, sys
run = sys.argv[1]
d = json.load(sys.stdin)
print(round(sum(b["cost_usd"] for b in d["boxes"] if b["run"] in (run + "-sut", run + "-lg")), 4))' "$RUN")
say "Boxes deleted; cost US\$$COST"
"$DRILLBOX" list

RESULTS=$(python3 -I "$HERE/baseline.py" export "$OUT/results.jsonl" "$OUT/provenance.txt" --date "$DATE" --cost "$COST" --release "$TAG" --dir "$BASE/bench/waterfall")
say "Wrote $RESULTS"
python3 -I "$HERE/baseline.py" compare "$RESULTS" --dir "$BASE/bench/waterfall" | tee "$OUT/report.txt"

[[ $PUBLISH == 1 ]] || { say "Not publishing (--no-publish). The report is $OUT/report.txt"; exit 0; }
if grep -q '^REGRESSION' "$OUT/report.txt"; then
  SUMMARY="Performance regression at $TAG: $(grep -c '^  - ' "$OUT/report.txt") measure(s) beyond the run-to-run spread. See $(basename "$RESULTS")."
  LINE="Performance baseline: REGRESSION beyond the run-to-run spread; see bench/waterfall/$(basename "$RESULTS")."
  if [[ -n ${BASELINE_NTFY_URL:-} ]]; then
    if curl -fsS -H "Title: Backbar performance regression at $TAG" -H "Tags: warning" \
      -d "$(printf '%s\n%s' "$SUMMARY" "$(sed -n '/^REGRESSION/,$p' "$OUT/report.txt")")" "$BASELINE_NTFY_URL" >/dev/null; then
      say "Posted to ntfy"
    else
      say "The ntfy post failed"
    fi
  else
    say "BASELINE_NTFY_URL is not set: no ntfy message sent"
  fi
else
  LINE="Performance baseline: no regression beyond the run-to-run spread (bench/waterfall/$(basename "$RESULTS"))."
fi
REPO=$(git -C "$BASE" remote get-url origin | sed -E 's#(git@github.com:|https://github.com/)##; s#\.git$##')
if command -v gh >/dev/null && gh release view "$TAG" --repo "$REPO" >/dev/null 2>&1; then
  gh release view "$TAG" --repo "$REPO" --json body -q .body | grep -v '^Performance baseline:' > "$OUT/notes.md" || true
  printf '\n%s\n' "$LINE" >> "$OUT/notes.md"
  gh release edit "$TAG" --repo "$REPO" --notes-file "$OUT/notes.md" && say "Release notes for $TAG updated"
else
  say "No GitHub release for $TAG found; the line for the notes is: $LINE"
fi
