#!/usr/bin/env bash
# Tests for scripts/server/quarantine-plan.sh (docs/22): the plan names the
# app's own containers, volumes, sites, reader token and settings; it leaves a
# shared service such as Caddy alone; it renames the deploy hook; it handles an
# app that is routes only; it refuses a gateway, a bad name and a missing app;
# it never prints a secret value; and it changes nothing in the repository.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
planner="$here/../../scripts/server/quarantine-plan.sh"
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
failures=0
fail() { echo "FAIL: $*" >&2; failures=$((failures + 1)); }
pass() { echo "ok: $*"; }
T=$'\t'

mkdir -p "$work/apps/notes" "$work/apps/links" "$work/apps/auth" "$work/apps/bare" \
  "$work/.generated/caddy" "$work/secrets/apps/notes"
cat > "$work/docker-compose.yml" <<'EOF'
include:
  - scaffold/docker/caddy.base.yml
  - .generated/caddy/networks.yml
  - apps/auth/docker-compose.yml
  - apps/notes/docker-compose.yml
EOF
cat > "$work/apps/notes/docker-compose.yml" <<'EOF'
services:
  notes:
    image: ghcr.io/example/notes:main@sha256:1111111111111111111111111111111111111111111111111111111111111111
    volumes:
      - notes_data:/data
  notes-db:
    image: postgres:18@sha256:2222222222222222222222222222222222222222222222222222222222222222
    volumes:
      - notes_db:/var/lib/postgresql/data
  caddy:
    volumes:
      - ./overrides:/srv/notes:ro
volumes:
  notes_data:
  notes_db:
EOF
cat > "$work/apps/notes/notes.caddy" <<'EOF'
# scaffold-app-label: "Notes"
notes.{$DOMAIN} {
	import role "notes" "user" notes:8080
}
EOF
printf '#!/bin/sh\nexit 0\n' > "$work/apps/notes/deploy.sh"
printf 'SECRET_KEY=\nMAIL_TOKEN=\n' > "$work/apps/notes/.env.example"
printf 'SECRET_KEY=ENC[AES256_GCM,data:c2VjcmV0,iv:aXY=,tag:dGFn,type:str]\nDB_PASSWORD=ENC[AES256_GCM,data:cGFzcw==,iv:aXY=,tag:dGFn,type:str]\nsops_version=3.9.0\n' \
  > "$work/secrets/apps/notes/.env.sops"
cat > "$work/apps/links/links.caddy" <<'EOF'
go.{$DOMAIN} {
	# scaffold-lint: public -- redirects only
	redir https://example.org{uri}
}
EOF
printf 'services:\n  auth:\n    image: x@sha256:3333333333333333333333333333333333333333333333333333333333333333\n' > "$work/apps/auth/docker-compose.yml"
printf '# generated\nnotes%sstaff\n' "$T" > "$work/.generated/caddy/member-readers.tsv"
# shellcheck disable=SC2016  # {$DOMAIN} is literal, as in the generated file
printf '# generated\nnotes%suser%sUser%snotes.{$DOMAIN}\n' "$T" "$T" "$T" > "$work/.generated/caddy/app-roles.tsv"
printf '{\n  "packageRules": [],\n}\n' > "$work/renovate.json5"

snapshot() { (cd "$work" && find . -type f -exec ls -l {} + | sort && find . -type f -exec cat {} + | shasum); }
before="$(snapshot)"

plan() { SERVER_ROOT="$work" bash "$planner" "$@"; }
out="$(plan notes)"
has() { if grep -qF -- "$2" <<<"$out"; then pass "$1"; else fail "$1: no line with: $2"; fi; }
hasnt() { if grep -qF -- "$2" <<<"$out"; then fail "$1: found: $2"; else pass "$1"; fi; }

has "names both of the app's containers" "containers:     deploy-notes-1, deploy-notes-db-1"
has "pauses the app" "docker pause deploy-notes-1"
has "kills the database too" "docker kill deploy-notes-db-1"
hasnt "never pauses the shared Caddy" "docker pause deploy-caddy-1"
hasnt "never kills the shared Caddy" "docker kill deploy-caddy-1"
has "says Caddy is shared" "adds to:        caddy (shared"
has "copies each volume" "volume-deploy_notes_db.tar"
has "freezes deploys first" "systemctl mask auto-deploy.service"
has "comments out the include line" "# QUARANTINED (docs/22): - apps/notes/docker-compose.yml"
has "renames the route snippet" "git mv apps/notes/notes.caddy apps/notes/notes.caddy.quarantined"
has "renames the deploy hook" "git mv apps/notes/deploy.sh apps/notes/deploy.sh.quarantined"
has "suspends Renovate for the app" '"matchFileNames": ["apps/notes/**"]'
has "names the reader token" "MEMBER_READER_TOKEN_NOTES"
has "lists setting names from the example and the SOPS file" "SECRET_KEY, MAIL_TOKEN, DB_PASSWORD"
hasnt "never lists SOPS metadata" "sops_version"
hasnt "never prints a secret value" "ENC["
hasnt "never prints a decoded value" "c2VjcmV0"
has "gives a reversal" "6. Reversal"

out="$(plan links)"
has "a routes-only app is planned" "containers:     none (routes only)"
has "a routes-only app has its snippet renamed" "git mv apps/links/links.caddy apps/links/links.caddy.quarantined"
hasnt "a routes-only app has nothing to kill" "docker kill"
hasnt "a routes-only app is not reported missing from the stack" "NO: the include line"

refused() {
  local label="$1" msg="$2"; shift 2
  local err
  if err="$(plan "$@" 2>&1 >/dev/null)"; then fail "$label was not refused"
  elif grep -qF -- "$msg" <<<"$err"; then pass "$label is refused"
  else fail "$label: unexpected message: $err"; fi
}
refused "the gateway" "is a sign-in gateway" auth
refused "a path" "is not an app name" ../notes
refused "an app that does not exist" "there is no apps/missing" missing
refused "an app with nothing to quarantine" "nothing to quarantine" bare
refused "no argument" "usage:"

if [[ "$(snapshot)" == "$before" ]]; then pass "the repository is unchanged"; else fail "the plan changed the repository"; fi

if (( failures )); then echo "$failures failure(s)" >&2; exit 1; fi
echo "all quarantine-plan tests passed"
