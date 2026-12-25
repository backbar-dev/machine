#!/usr/bin/env bash
# shellcheck disable=SC2015  # ok never fails, so A && ok || bad is if-then-else here
# Tests for how scripts/server/check-image-provenance.sh chooses the
# first-party namespaces. A stub docker reports every image unreadable, so
# each first-party image the script picks shows up as one "cannot read" line.
# Later cases stub both docker labels and gh for the repository move. Nothing
# reaches the network.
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
  *org.opencontainers.image.revision*) printf '%040d\n' 1 ;;
  *org.opencontainers.image.source*) echo "https://github.com/${SOURCE_OWNER:-backbar-dev}/interlock" ;;
esac
EOF
cat > "$TMP/bin/gh" <<'EOF'
#!/bin/sh
path=""
for arg; do case "$arg" in repos/*) path="$arg" ;; esac; done
case "$path" in
  repos/backbar-dev/interlock) echo backbar-dev/interlock ;;
  repos/backbar-dev/interlock/compare/*) echo 'identical 0' ;;
  repos/backbar-dev/interlock/commits/*/check-runs*) echo 'completed success fixture' ;;
  repos/backbar-dev/interlock/commits/*) echo 'fixture build' ;;
  *) exit 1 ;;
esac
EOF
chmod +x "$TMP/bin/docker" "$TMP/bin/gh"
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

(( fails == 0 )) || { echo "$fails failure(s)"; exit 1; }
echo "all image provenance tests passed"
