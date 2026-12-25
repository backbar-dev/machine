#!/usr/bin/env bash
# =============================================================================
# test-version-tags.sh — each backup records the version of the app that made
# it, and retention keeps and forgets exactly the same snapshots with it.
# =============================================================================
#
# Part 1 runs backup.sh against real containers that carry Compose's labels,
# and reads the tags back from restic. test-version-tags-stub.sh covers a
# Docker that hangs and a container replaced during the copy.
# Part 2 builds three repositories with the same snapshots at the same times:
# one without version tags, one with them, and a control whose tags lack the
# "=" that keeps them out of retention. One backup.sh run applies retention to
# each. The first two must keep the same snapshots, and the control must not,
# or the comparison would prove nothing.
#
# Needs docker, restic and python3.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKUP="${BACKUP_SCRIPT:-$HERE/../../ansible/roles/backup/files/backup.sh}"
IMAGE="${VERSION_TAGS_IMAGE:-postgres:17-alpine@sha256:84962f84a57fd2e6333de040999ad81cb6497e10bbf428579955fec06c5db325}"
W="$(cd "$(mktemp -d)" && pwd -P)"
RUN="vtags$$"
FAILED=0
pass() { echo "[PASS] $*"; }
fail() { echo "[FAIL] $*" >&2; FAILED=1; }

# shellcheck disable=SC2329  # called by the trap
cleanup() {
  docker ps -aq --filter "label=backbar-test=$RUN" | xargs -r docker rm -f > /dev/null 2>&1 || true
  docker images -q --filter "label=backbar-test=$RUN" | sort -u | xargs -r docker rmi -f > /dev/null 2>&1 || true
  rm -rf "$W"
}
trap cleanup EXIT

mkdir -p "$W/etc/services" "$W/files"
echo data > "$W/files/data.txt"
: > "$W/etc/config.env"
export BACKUP_CONFIG_DIR="$W/etc" RESTIC_CACHE_DIR="$W/cache" SQLITE_STAGING_DIR="$W/stage" \
  BACKUP_LOCK="$W/lock" BACKUP_STAMP_DIR="$W/stamps" BACKUP_DOCKER_VOLUMES_DIR="$W/volumes" RESTIC_PASSWORD=pw

service() {  # service NAME: a files-only service with its own repository
  printf 'SERVICE_NAME=%s\nRESTIC_REPOSITORY=%s\nRESTIC_PASSWORD=pw\nBACKUP_PATHS=%s\n' \
    "$1" "$W/repo-$1" "$W/files" > "$W/etc/services/$1.env"
}
latest_tags() {  # the version tags of a service's newest snapshot
  restic -r "$W/repo-$1" snapshots --json --latest 1 --tag "$1-files" \
    | python3 -c 'import json,sys; print(" ".join(sorted(t for t in json.load(sys.stdin)[-1]["tags"] if t.startswith("backbar"))))'
}

# ---- part 1: what is recorded ---------------------------------------------

DATA="sha256:$(printf 'd%.0s' {1..64})"
build() {  # build NAME LABEL: an image with that run.backbar.data label
  printf 'FROM %s\nLABEL backbar-test=%s\n%s\n' "$IMAGE" "$RUN" "${2:+LABEL run.backbar.data=\"$2\"}" \
    | docker build --pull=false -q -t "$RUN-$1" - > /dev/null
}
container() {  # container SERVICE IMAGE [ONEOFF] [EXTRA DOCKER ARGS]
  local svc="$1" image="$2" oneoff="${3:-False}"
  docker "${START:-run}" --pull=never --label "backbar-test=$RUN" --label "com.docker.compose.project=${PROJECT:-deploy}" \
    --label "com.docker.compose.service=$svc" --label "com.docker.compose.oneoff=$oneoff" "${@:4}" "$image" true > /dev/null
}
expect() {  # expect SERVICE TAGS WHAT
  local got
  service "$1"
  if ! "$BACKUP" --service "$1" > "$W/log" 2>&1; then
    tail -20 "$W/log" >&2; fail "$3: the backup failed"; return
  fi
  got="$(latest_tags "$1")"
  if [[ "$got" == "$2" ]]; then pass "$3"; else fail "$3: got '$got', expected '$2'"; fi
}
image_id() { docker image inspect -f '{{.Id}}' "$1"; }

build good "$DATA"; build none ""; build bad "sha256:short"
container "$RUN-good" "$RUN-good"
expect "$RUN-good" "backbar.data=$DATA backbar.image=$(image_id "$RUN-good")" "a labelled image's data value and ID are recorded"
container "$RUN-none" "$RUN-none"
expect "$RUN-none" "backbar.data=unknown backbar.image=$(image_id "$RUN-none")" "an image with no label is recorded as unknown"
container "$RUN-bad" "$RUN-bad"
expect "$RUN-bad" "backbar.data=unknown backbar.image=$(image_id "$RUN-bad")" "a malformed label is recorded as unknown"
# The container's own label is not the image's, and is not believed.
container "$RUN-forged" "$RUN-none" False --label "run.backbar.data=$DATA"
expect "$RUN-forged" "backbar.data=unknown backbar.image=$(image_id "$RUN-none")" "a label set only on the container is not the image's"
container "$RUN-oneoff" "$RUN-good" True
expect "$RUN-oneoff" "backbar.data=unknown backbar.image=unknown" "a one-off container is not the app"
START=create container "$RUN-never" "$RUN-good"
expect "$RUN-never" "backbar.data=unknown backbar.image=unknown" "a container that never started is not the version"
container "$RUN-two" "$RUN-good"; container "$RUN-two" "$RUN-none"
expect "$RUN-two" "backbar.data=unknown backbar.image=unknown" "two containers: neither is taken as the version"
container "$RUN-project" "$RUN-good"; PROJECT=other container "$RUN-project" "$RUN-none"
expect "$RUN-project" "backbar.data=$DATA backbar.image=$(image_id "$RUN-good")" "another project's container is not the app"
expect "$RUN-absent" "backbar.data=unknown backbar.image=unknown" "an app with no container is recorded as unknown, and is backed up"
digest="$(docker image inspect -f '{{range .RepoDigests}}{{println .}}{{end}}' "$IMAGE" | grep -m1 '@sha256:' || true)"
if [[ -n "$digest" ]]; then
  container "$RUN-digest" "$digest"
  expect "$RUN-digest" "backbar.data=unknown backbar.image=$digest" "an image pinned by digest is recorded by its full reference"
else
  fail "$IMAGE has no repository digest here, so a pinned image was not tested"
fi

# ---- part 2: retention -----------------------------------------------------

seed() {  # seed REPO STYLE: the same history, tagged in STYLE (plain, version, control)
  python3 - "$1" "$2" "$W/files" <<'PY'
import datetime as d, subprocess, sys
repo, style, files = sys.argv[1:4]
r = lambda *a: subprocess.run(["restic", "-r", repo, *a], check=True, stdout=subprocess.DEVNULL)
r("init")
now = d.datetime.now(d.timezone.utc).replace(hour=0, minute=30, second=0, microsecond=0)
# Several a day for ten days, then weekly, then monthly, then long past; the
# version changes in the middle of a day, a week and a month. Both families
# carry one version at one time, as an app's dump and files do, so reading a
# version as a family would thin the two together.
ages = [day + h / 24 for day in range(1, 11) for h in (3, 11, 19)]
ages += [14, 17, 21, 25, 29, 33, 45, 61, 75, 92, 120, 150, 181, 200, 240, 400]
for fam, i, age in ((f, i, a) for f in ("ret-files", "old-files") for i, a in enumerate(ages)):
    if fam == "old-files" and age < 45:
        continue  # a family that has stopped
    t = now - d.timedelta(days=age)
    tags = [fam, t.strftime("%Y-%m-%dT%H:%M:%SZ")]
    v = f"{(i + 5) // 9:064x}"
    if style == "version":
        tags += [f"backbar.image=ghcr.io/x/app:1@sha256:{v}", f"backbar.data=sha256:{v}" if (i + 5) // 9 % 3 else "backbar.data=unknown"]
    elif style == "control":
        tags += [f"backbar.image-{v}"]
    r("backup", "--quiet", "--time", t.strftime("%Y-%m-%d %H:%M:%S"), *sum((["--tag", x] for x in tags), []), files)
PY
}
kept() {  # each seeded snapshot still kept, by family and time, in one order
  restic -r "$1" snapshots --json | python3 -c '
import json, sys
for s in json.load(sys.stdin):
    f = next(t for t in s["tags"] if t.endswith("-files"))
    stamp = next(t for t in s["tags"] if t[:2] == "20")
    if stamp.endswith(":30:00Z"):  # not the one this run took
        print(f, stamp)' | LC_ALL=C sort
}
for style in plain version control; do
  seed "$W/repo-$style" "$style"
  service "$style"
  # Each repository is the same service's: the name is a family tag.
  sed -i.bak 's/^SERVICE_NAME=.*/SERVICE_NAME=ret/' "$W/etc/services/$style.env"
  before="$(kept "$W/repo-$style" | wc -l)"
  "$BACKUP" --verify --service "$style" > "$W/log-$style" 2>&1 || { tail -20 "$W/log-$style" >&2; fail "retention failed on the $style repository"; }
  kept "$W/repo-$style" > "$W/kept-$style"
  echo "  $style: $before snapshots before, $(wc -l < "$W/kept-$style") kept"
done
if [[ -s "$W/kept-plain" ]] && cmp -s "$W/kept-plain" "$W/kept-version"; then
  pass "retention and pruning keep the same snapshots with the version tags as without them"
else
  diff "$W/kept-plain" "$W/kept-version" >&2 || true; fail "the version tags changed what retention keeps"
fi
if grep -q 'Tag backbar' "$W/log-version"; then fail "retention treated a version tag as a family"; else pass "retention names no version tag as a family"; fi
if ! grep -q 'Tag backbar' "$W/log-control"; then
  fail "retention did not read the control's tags as families"
elif cmp -s "$W/kept-plain" "$W/kept-control"; then
  fail "the control kept the same snapshots, so this comparison would miss a tag that retention reads"
else
  pass "a tag without the = does change what is kept, so the comparison can fail"
fi

exit "$FAILED"
