#!/usr/bin/env bash
# shellcheck disable=SC2015  # ok never fails, so A && ok || bad is if-then-else here
# Tests for scripts/server/check-image-provenance.sh: which namespaces are
# first-party, and how it judges the CI of the commit an image was built from.
# For the first, a stub docker reports every image unreadable, so each
# first-party image the script picks shows up as one "cannot read" line. For
# the second, a stub gh gives back answers that GitHub gave (recorded in
# fixtures/image-provenance, less the fields that nothing reads), and each case
# changes what it needs in them. Nothing reaches the network.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
fails=0
ok() { echo "ok   $*"; }
bad() { echo "FAIL $*"; fails=$((fails + 1)); }

mkdir -p "$TMP/bin" "$TMP/srv/apps/one" "$TMP/srv/apps/two"
printf '#!/bin/sh\nexit 1\n' > "$TMP/bin/docker"
chmod +x "$TMP/bin/docker"
cat > "$TMP/srv/apps/one/docker-compose.yml" <<'EOF'
services:
  one:
    image: ghcr.io/example-org/one:1@sha256:1111111111111111111111111111111111111111111111111111111111111111
EOF
cat > "$TMP/srv/apps/two/docker-compose.yml" <<'EOF'
services:
  two:
    image: ghcr.io/other-org/two:1@sha256:2222222222222222222222222222222222222222222222222222222222222222
  three:
    image: docker.io/library/postgres:18@sha256:3333333333333333333333333333333333333333333333333333333333333333
EOF

# run <label> [env...]: runs the check in the fake server repo, output in $out.
run() {
  out="$(cd "$TMP/srv" && env -u GITHUB_STEP_SUMMARY PATH="$TMP/bin:$PATH" "$@" \
    bash "$REPO/scripts/server/check-image-provenance.sh" 2>&1)" || true
}
picked() { grep -oE 'cannot read ghcr\.io/[^ ]+' <<<"$out" | sed 's/cannot read //' | sort | paste -sd' ' -; }

run GITHUB_REPOSITORY_OWNER=example-org
[[ "$(picked)" == "ghcr.io/example-org/one:1" ]] && grep -q "first_party_owners is not set" <<<"$out" \
  && ok "unset: the repository owner's images only, with a note naming the setting" \
  || { bad "unset: the repository owner's images only"; echo "$out"; }

printf 'image_provenance: true\nfirst_party_owners: example-org other-org  # both\n' > "$TMP/srv/.scaffold-server.yml"
run GITHUB_REPOSITORY_OWNER=example-org
[[ "$(picked)" == "ghcr.io/example-org/one:1 ghcr.io/other-org/two:1" ]] && ! grep -q "is not set" <<<"$out" \
  && ok ".scaffold-server.yml: both owners' images, never a third party's" \
  || { bad ".scaffold-server.yml: both owners' images"; echo "$out"; }

run FIRST_PARTY_OWNERS=other-org
[[ "$(picked)" == "ghcr.io/other-org/two:1" ]] && ok "FIRST_PARTY_OWNERS overrides the file" \
  || { bad "FIRST_PARTY_OWNERS overrides the file"; echo "$out"; }

printf 'first_party_owners: "bad owner/name"\n' > "$TMP/srv/.scaffold-server.yml"
run
grep -q "not a GitHub owner name" <<<"$out" && ok "an invalid owner fails with the fix" \
  || { bad "an invalid owner fails with the fix"; echo "$out"; }

# Old and new image paths can both describe a build from new Interlock.
# Its source label is used only when that owner is explicitly first-party.
rm -f "$TMP/srv/apps/two/docker-compose.yml"
cat > "$TMP/bin/docker" <<'EOF'
#!/bin/sh
case "$*" in
  *org.opencontainers.image.revision*) echo "${REV:-0000000000000000000000000000000000000001}" ;;
  *org.opencontainers.image.source*) echo "https://github.com/${SOURCE_OWNER:-backbar-dev}/interlock" ;;
  *.Provenance*) [ "$BUILT" = unreadable ] && exit 1
    # Two platforms, over many lines as docker prints them. ARM is the run
    # that the second one names, or none.
    slsa() { echo "{\"SLSA\":{\"builder\":{\"id\":\"https://github.com/backbar-dev/interlock/actions/runs/$1/attempts/1\"}}}"; }
    amd="${BUILT:-51478907692}" arm="${ARM:-${BUILT:-51478907692}}"
    echo '{"linux/amd64":{"os":"linux","rootfs":{"type":"layers"}},"linux/arm64":{"os":"linux","rootfs":{"type":"layers"}}}' | jq .
    echo @@
    [ "$amd" = none ] && { echo '{}'; exit; }
    [ "$arm" = none ] && { echo "{\"linux/amd64\":$(slsa "$amd")}" | jq .; exit; }
    echo "{\"linux/amd64\":$(slsa "$amd"),\"linux/arm64\":$(slsa "$arm")}" | jq . ;;
esac
EOF
cat > "$TMP/bin/gh" <<'EOF'
#!/bin/sh
path="" jq="" last=""
for arg; do
  case "$arg" in repos/*) path="$arg" ;; esac
  [ "$last" = --jq ] && jq="$arg"
  last="$arg"
done
case "$path" in
  repos/backbar-dev/interlock) echo backbar-dev/interlock ;;
  repos/backbar-dev/interlock/compare/*) echo 'identical 0' ;;
  repos/backbar-dev/interlock/git/matching-refs/tags/main) echo "[{\"ref\":\"refs/tags/${TAG:-main-1}\"}]" | jq -r "$jq" ;;
  repos/backbar-dev/interlock/actions/runs*) [ -z "$RUNS_FAIL" ] && jq -r ".runs | $jq" "$ANSWERS" ;;
  repos/backbar-dev/interlock/commits/*/check-runs*) jq -r ".checks | $jq" "$ANSWERS" ;;
  repos/backbar-dev/interlock/commits/*) echo 'fixture build' ;;
  *) exit 1 ;;
esac
EOF
chmod +x "$TMP/bin/docker" "$TMP/bin/gh"
recorded="$REPO/docker/tests/fixtures/image-provenance"
export ANSWERS="$TMP/passed.json"
# What GitHub said of the commit before anybody started a run by hand.
totals='.runs.total_count = (.runs.workflow_runs | length) | .checks.total_count = (.checks.check_runs | length)'
push_only='.checks.check_runs |= map(select(.check_suite.id | IN(139100843918, 139100843894)))
  | .runs.workflow_runs |= map(select(.event == "push"))'
jq "$push_only | $totals" "$recorded/failed-by-hand.json" > "$ANSWERS"
for image in ghcr.io/uppertoe/vps-scaffold-auth ghcr.io/backbar-dev/interlock; do
  printf 'services:\n  one:\n    image: %s:latest@sha256:%064d\n' "$image" 1 > "$TMP/srv/apps/one/docker-compose.yml"
  printf 'first_party_owners: uppertoe backbar-dev\n' > "$TMP/srv/.scaffold-server.yml"
  : > "$TMP/summary"
  if out="$(cd "$TMP/srv" && env GITHUB_STEP_SUMMARY="$TMP/summary" PATH="$TMP/bin:$PATH" PROVENANCE_STRICT=1 bash "$REPO/scripts/server/check-image-provenance.sh" 2>&1)" \
    && grep -q 'in backbar-dev/interlock' "$TMP/summary"; then
    ok "$image is checked against its approved new source"
  else bad "$image did not use the approved new source"; echo "$out"; fi
done
# Backbar's own images are checked whatever the server lists, and with it.
printf 'first_party_owners: example-org\n' > "$TMP/srv/.scaffold-server.yml"
printf 'services:\n  two:\n    image: ghcr.io/example-org/two:1@sha256:%064d\n  three:\n    image: ghcr.io/other-org/three:1@sha256:%064d\n' 2 3 > "$TMP/srv/apps/two/docker-compose.yml"
run PROVENANCE_STRICT=1
if grep -q '^OK: ghcr.io/backbar-dev/interlock' <<<"$out" && grep -q 'ghcr.io/example-org/two' <<<"$out" && ! grep -q 'other-org' <<<"$out"; then
  ok "Backbar's images are checked as well as the server's own, and no one else's"
else bad "Backbar's images did not join the configured owners"; echo "$out"; fi
rm -f "$TMP/srv/apps/two/docker-compose.yml"
printf 'first_party_owners: uppertoe\n' > "$TMP/srv/.scaffold-server.yml"
printf 'services:\n  one:\n    image: ghcr.io/uppertoe/vps-scaffold-auth:latest@sha256:%064d\n' 1 > "$TMP/srv/apps/one/docker-compose.yml"
if out="$(cd "$TMP/srv" && env GITHUB_STEP_SUMMARY="$TMP/summary" PATH="$TMP/bin:$PATH" SOURCE_OWNER=other-org PROVENANCE_STRICT=1 bash "$REPO/scripts/server/check-image-provenance.sh" 2>&1)"; then
  bad "an unapproved source-label owner was accepted"
elif grep -q 'cannot reach source repo uppertoe/vps-scaffold-auth' <<<"$out"; then
  ok "an unapproved source-label owner does not redirect verification"
else bad "the unapproved source-label refusal was not reported"; echo "$out"; fi

# How the CI of the commit is judged.
printf 'first_party_owners: backbar-dev\n' > "$TMP/srv/.scaffold-server.yml"
printf 'services:\n  one:\n    image: ghcr.io/backbar-dev/interlock:latest@sha256:%064d\n' 1 > "$TMP/srv/apps/one/docker-compose.yml"
# judged pass|refuse LABEL WANTED FIXTURE [JQ]: WANTED is text of the output, or
# with a leading "!" text that must not be there.
judged() {
  local want="$1" label="$2" text="$3" got=pass
  jq "${5:-.} | $totals | ${TOTAL:-.}" "$recorded/$4.json" > "$TMP/case.json"
  : > "$TMP/summary"
  out="$(cd "$TMP/srv" && env GITHUB_STEP_SUMMARY="$TMP/summary" PATH="$TMP/bin:$PATH" ANSWERS="$TMP/case.json" \
    bash "$REPO/scripts/server/check-image-provenance.sh" 2>&1)" || got=refuse
  if [[ "$got" == "$want" ]] && { [[ "$text" == !* ]] && ! grep -qF -- "${text#!}" <<<"$out" || grep -qF -- "$text" <<<"$out"; }; then
    ok "$label"
  else bad "$label (wanted $want with: $text; got $got)"; echo "$out"; fi
}
ci='.runs.workflow_runs |= map(if .path == ".github/workflows/ordinary.yml" then'
test='.checks.check_runs |= map(if .name == "Compile and run selected unit tests" then'
hand='.runs.workflow_runs |= map(if .id == 52065082214 then'  # the run that failed on 27 December
hand_passed="$hand .conclusion = \"success\" else . end) | .checks.check_runs |= map(if .check_suite.id == 140761980313 then .conclusion = \"success\" else . end)"
hand_running="$hand .status = \"in_progress\" | .conclusion = null else . end) | .checks.check_runs |= map(select(.check_suite.id != 140761980313))"
later='in a later run, started'

# The push to main.
judged pass "a push that passed" "!WARN" failed-by-hand "$push_only"
judged refuse "a push that failed, as recorded" 'The check "Publish verified standard image" did not pass (failure) in the push to main.' failed-push
for conclusion in failure cancelled timed_out action_required stale; do
  judged refuse "a check of the push that ended as $conclusion" "\"Compile and run selected unit tests\" did not pass ($conclusion) in the push to main." failed-by-hand "$test .conclusion = \"$conclusion\" else . end)"
done
for conclusion in startup_failure action_required cancelled skipped neutral; do
  judged refuse "a push run that ended as $conclusion, with no check" "The workflow \"Ordinary CI\" did not pass ($conclusion) in the push to main." failed-by-hand \
    "$push_only | $ci .conclusion = \"$conclusion\" else . end) | .checks.check_runs |= map(select(.check_suite.id != 139100843918))"
done
for status in in_progress queued waiting; do
  judged refuse "a push run that is $status" 'The workflow "Ordinary CI" has not finished in the push to main.' failed-by-hand "$push_only | $ci .status = \"$status\" | .conclusion = null else . end)"
done
judged refuse "no push run, although a run by hand passed" "no workflow run for its push to main" failed-by-hand '.runs.workflow_runs |= map(select(.event != "push")) | .checks.check_runs = []'
judged refuse "a push to another branch is not the push to main" "no workflow run for its push to main" failed-by-hand "$push_only | .runs.workflow_runs[].head_branch = \"development/x\""
TAG=main judged refuse "a repository with a tag called main" "The repository has a tag called main" failed-by-hand "$push_only"
# A rerun keeps the run and its event, and GitHub answers with the last attempt.
BUILT=50624012547 judged pass "a rerun that passed replaces the failure" "OK:" failed-push '.runs.workflow_runs[].conclusion = "success" | .checks.check_runs[].conclusion = "success"'
judged refuse "a rerun that failed replaces the pass" "(failure) in the push to main" failed-by-hand "$push_only | $ci .run_attempt = 2 | .conclusion = \"failure\" else . end) | $test .conclusion = \"failure\" else . end)"
# Only the results count, not what the jobs are called.
for name in ship "ci / publish" "release / build (amd64)"; do
  judged pass "the publishing job is called $name, as in a reusable workflow" "OK:" failed-by-hand "$push_only | .checks.check_runs |= map(if .name | startswith(\"Publish\") then .name = \"$name\" else . end)"
done
judged refuse "a job of a reusable workflow failed" 'The check "ci / checks" did not pass (failure) in the push to main.' failed-by-hand "$push_only | $test .name = \"ci / checks\" | .conclusion = \"failure\" else . end)"

# A later run, when the image names the push as its build.
judged pass "27 December 2026: a check that failed in a run started by hand is a warning, by name" \
  "WARN: ghcr.io/backbar-dev/interlock:latest was built from 000000000 in backbar-dev/interlock. The check \"test\" did not pass (failure) $later by hand." failed-by-hand
if grep -q 'a later check failed' "$TMP/summary"; then ok "the summary shows the warning too"; else bad "the summary does not show the warning"; fi
judged pass "a check that failed in a scheduled run is a warning" "The check \"test\" did not pass (failure) $later by schedule." failed-by-hand "$hand .event = \"schedule\" else . end)"
judged pass "a later run that is still going changes nothing" "!WARN" failed-by-hand "$hand_running"
rebuild='.checks.check_runs |= map(if .name == "test" then .name = "rebuild" else . end)'
judged pass "a later job called rebuild failed, and did not build this image" "The check \"rebuild\" did not pass (failure) $later by hand." failed-by-hand "$rebuild"

# The image names no run, or its record cannot be read.
for record in none unreadable; do
  BUILT=$record judged pass "record $record: a push that passed" "!WARN" failed-by-hand "$push_only"
  BUILT=$record judged pass "record $record: a later run that passed" "!WARN" failed-by-hand "$hand_passed"
  BUILT=$record judged refuse "record $record: a later job called rebuild failed" "The check \"rebuild\" did not pass (failure) $later by hand. The image does not name the run that built it" failed-by-hand "$rebuild"
  BUILT=$record judged refuse "record $record: a later run has not finished" "has not finished $later by hand. The image does not name" failed-by-hand "$hand_running"
done

ARM=none judged refuse "only one of two platforms names the push, and a later run failed" "The image does not name the run that built it" failed-by-hand
ARM=none judged pass "only one of two platforms names the push, which passed" "!WARN" failed-by-hand "$push_only"
ARM=52065082214 judged refuse "the second platform names a later run, which failed" "in the run that built the image, started by hand" failed-by-hand

# The image names a later run as its build.
export BUILT=52065082214
judged pass "the later run that built the image passed" "!WARN" failed-by-hand "$hand_passed"
judged refuse "the later run that built the image failed" 'The check "test" did not pass (failure) in the run that built the image, started by hand.' failed-by-hand
judged refuse "the later run that built the image is still running" "has not finished in the run that built the image, started by hand." failed-by-hand "$hand_running"
judged refuse "the later run that built the image was skipped" "did not pass (skipped) in the run that built the image" failed-by-hand "$hand_passed | $hand .conclusion = \"skipped\" else . end)"
judged refuse "the run that built the image is not listed for the commit" "names run 52065082214 as the one that built it, and GitHub does not list that run" failed-by-hand "$push_only"
judged refuse "the later run passed, and the push failed" "in the push to main" failed-by-hand "$hand_passed | $test .conclusion = \"failure\" else . end)"
judged refuse "a pull_request run that built the image failed" "in the run that built the image, started by the event pull_request" failed-by-hand "$hand .event = \"pull_request\" else . end)"
unset BUILT

# Anybody can start a pull_request run on a commit of main.
outsider="$hand .event = \"pull_request\" | .conclusion = \"action_required\" else . end)"
for record in 51478907692 none; do
  BUILT=$record judged pass "an outsider's pull_request run that waits for approval (record $record)" "!WARN" failed-by-hand "$outsider | .checks.check_runs |= map(select(.check_suite.id != 140761980313))"
  BUILT=$record judged pass "an outsider's pull_request run that failed (record $record)" "!WARN" failed-by-hand "$outsider"
done
judged refuse "a failure in a run started by any other event" 'in a run started by the event workflow_run.' failed-by-hand "$hand .event = \"workflow_run\" else . end)"

app='.checks.check_runs += [.checks.check_runs[0] | .id = 1 | .app.slug = "other-app" | .name = "Other"'
judged refuse "a failure from another GitHub app" 'The check "Other" did not pass (failure). GitHub does not say what started this check' failed-by-hand "$push_only | $app | .conclusion = \"failure\"]"
judged pass "another app that has not finished changes nothing" "!WARN" failed-by-hand "$push_only | $app | .status = \"queued\" | .conclusion = null]"
judged refuse "a failure whose run GitHub does not list" 'The check "test" did not pass (failure). GitHub does not say what started this check' failed-by-hand "$hand empty else . end)"

# An answer that is not whole.
RUNS_FAIL=1 judged refuse "the workflow runs cannot be read" "cannot read the tags, workflow runs and check runs" failed-by-hand
TOTAL='.runs.total_count += 1' judged refuse "GitHub lists fewer runs than it counts" "GitHub did not list every run and check" failed-by-hand "$push_only"
TOTAL='.checks.total_count += 1' judged refuse "GitHub lists fewer checks than it counts" "GitHub did not list every run and check" failed-by-hand "$push_only"
for rev in main 0000001 000000000000000000000000000000000000000G; do
  REV=$rev judged refuse "the revision label is $rev" "is not a full commit SHA" failed-by-hand "$push_only"
done
sed "s/'identical 0'/'diverged 3'/" "$TMP/bin/gh" > "$TMP/gh" && cat "$TMP/gh" > "$TMP/bin/gh"
judged refuse "a commit that is not on main" "which is not on backbar-dev/interlock's main branch" failed-by-hand "$push_only"

(( fails == 0 )) || { echo "$fails failure(s)"; exit 1; }
echo "all image provenance tests passed"
