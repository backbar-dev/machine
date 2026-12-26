#!/usr/bin/env bash
# Offline checks for the sign-in gateway's restore guard, run by CI's lint
# job and by hand:
#
#   bash docker/tests/test-restore-guard.sh
#
# 1. The guard volume's shape. A service that sets RESTORE_GUARD_DIR in its
#    environment must mount a named volume, declared in the file and named
#    *_guard, at exactly that directory, writable, in a read-only container,
#    and the variable must not also be set from secrets/apps/<app>/.env.sops.
#    docker/check-restore-guard.py refuses every other shape (exit 1), and
#    render-caddy-routes.sh refuses the same shapes without writing a file.
#    The template's shape, a second gateway's shape and a service without
#    the variable pass.
#
# 2. The guard contract, dormant until apps/auth/auth.caddy begins with
#    "# guard-contract: N". With the marker, every gateway's app-roles.tsv
#    carries "@contract<TAB>N"; without it the rendered files are those the
#    committed renderer writes; a malformed marker is refused.
#    scripts/server/check-guard-contract.sh says it is dormant without the
#    marker (and runs no docker), and with it runs the gateway image's
#    -check-guards and fails when that fails.
#
# 3. The laptop orchestrator (scripts/server/restore.sh) takes
#    --gateway-ledger FILE or --no-gateway-ledger, and its dry run says at
#    stage 9 what it would do with the gateway ledger.
#
# No network and no server. The guard check reads Docker Compose's own
# configuration (docker compose config), so part 1 needs Docker Compose;
# a stub docker stands in for check-guard-contract.sh. Needs python3 with
# PyYAML, git and ssh-keygen.
# ok and bad always succeed, so 'test && ok || bad' cannot run both.
# shellcheck disable=SC2015
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
checker="$here/docker/check-restore-guard.py"
renderer="$here/docker/render-caddy-routes.sh"
contract_check="$here/scripts/server/check-guard-contract.sh"

failures=0
ok() { echo "ok: $1"; }
bad() { echo "FAIL: $1"; failures=$((failures + 1)); }

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

IMAGE='ghcr.io/backbar-dev/interlock:v9.9.9@sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef'

# =============================================================================
# Fixture: a server root with apps/auth in the template's shape.
# =============================================================================
root="$work/srv"

auth_caddy_body() {
  cat <<'EOF'
# scaffold-lint: public -- the sign-in pages
auth.example.org {
	reverse_proxy auth:8080 {
		header_up X-Forwarded-Proto https
	}
}

(auth_gate_role) {
	reverse_proxy {vars.scaffold_gateway} {
		method GET
		rewrite /verify
		header_up X-Auth-App "{args[0]}"
		header_up X-Auth-Role "{args[1]}"
	}
}
EOF
}

# The template's compose for a gateway. Arguments: <service> <data volume>
# <guard volume>.
gateway_compose() {
  cat <<EOF
services:
  $1:
    image: $IMAGE
    user: "65532:65532"
    read_only: true
    cap_drop: [ALL]
    security_opt: [no-new-privileges:true]
    environment:
      - RESTORE_GUARD_DIR=/guard
    volumes:
      - $2:/data
      - $3:/guard

volumes:
  $2:
  $3:
EOF
}

fresh_root() {
  rm -rf "$root"
  mkdir -p "$root/apps/auth" "$root/apps/notes"
  printf 'include:\n  - apps/auth/docker-compose.yml\n  - apps/notes/docker-compose.yml\n' > "$root/docker-compose.yml"
  gateway_compose auth auth_data auth_guard > "$root/apps/auth/docker-compose.yml"
  auth_caddy_body > "$root/apps/auth/auth.caddy"
  # An ordinary app with a bind mount and no guard variable: never refused.
  cat > "$root/apps/notes/docker-compose.yml" <<'EOF'
services:
  notes:
    image: example/notes@sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
    environment:
      - NOTES_DIR=/guard
    volumes:
      - ./notes-data:/guard
      - /srv/notes:/data:ro
EOF
  cat > "$root/apps/notes/notes.caddy" <<'EOF'
# scaffold-lint: public -- a test fixture
notes.example.org {
	reverse_proxy notes:8080 {
		import strip_public
	}
}
EOF
}

add_second_gateway() {  # add_second_gateway [compose on stdin replaces the template's]
  mkdir -p "$root/apps/auth-quizbot"
  printf '  - apps/auth-quizbot/docker-compose.yml\n' >> "$root/docker-compose.yml"
  gateway_compose auth-quizbot auth_quizbot_data auth_quizbot_guard > "$root/apps/auth-quizbot/docker-compose.yml"
  cat > "$root/apps/auth-quizbot/auth-quizbot.caddy" <<'EOF'
# scaffold-gateway-domains: quiz-bot.example.com
# scaffold-lint: public -- the sign-in pages for quiz-bot.example.com
auth.quiz-bot.example.com {
	reverse_proxy auth-quizbot:8080 {
		header_up X-Forwarded-Proto https
	}
}
EOF
}

# set_auth_compose: replace apps/auth/docker-compose.yml with stdin.
set_auth_compose() { cat > "$root/apps/auth/docker-compose.yml"; }

# expect_guard <pass|refuse> <name>: run the checker and the renderer on
# $root and report one line.
expect_guard() {
  local want="$1" name="$2" crc=0 rrc=0 cout out_dir="$work/out" written why=""
  cout="$(python3 "$checker" "$root" 2>&1)" || crc=$?
  rm -rf "$out_dir"
  bash "$renderer" "$root" "$out_dir" > "$work/render.log" 2>&1 || rrc=$?
  written="$( (find "$out_dir" -type f 2>/dev/null || true) | wc -l | tr -d ' ')"
  if [[ "$want" == pass ]]; then
    [[ $crc -eq 0 ]] || why+=" checker exit $crc: $cout;"
    [[ $rrc -eq 0 ]] || why+=" renderer exit $rrc: $(tail -n3 "$work/render.log");"
  else
    [[ $crc -eq 1 ]] || why+=" checker exit $crc (want 1): $cout;"
    [[ $crc -ne 1 || -n "$cout" ]] || why+=" checker refused without a message;"
    [[ $rrc -ne 0 ]] || why+=" renderer exit 0;"
    [[ $rrc -eq 0 || "$written" -eq 0 ]] || why+=" renderer refused but wrote $written file(s);"
  fi
  [[ -z "$why" ]] && ok "$name" || bad "$name:$why"
}

# =============================================================================
# 1. The guard volume's shape
# =============================================================================

fresh_root
expect_guard pass "the template's guard shape passes"

fresh_root; add_second_gateway
expect_guard pass "a second gateway with auth_quizbot_guard passes"

fresh_root
set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      RESTORE_GUARD_DIR: /guard
    volumes:
      - type: volume
        source: auth_data
        target: /data
      - type: volume
        source: auth_guard
        target: /guard
volumes:
  auth_data:
  auth_guard:
EOF
expect_guard pass "a long-syntax guard mount with a map environment passes"

fresh_root
set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      - "RESTORE_GUARD_DIR=/guard"
    volumes:
      - "auth_data:/data"
      - "auth_guard:/guard:rw"
volumes:
  auth_data:
  auth_guard:
EOF
expect_guard pass "quoted entries and an explicit :rw suffix pass"

fresh_root
set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      - RESTORE_GUARD_DIR=/state/guard
    volumes:
      - auth_data:/data
      - auth_guard:/state/guard
volumes:
  auth_data:
  auth_guard:
EOF
expect_guard pass "the guard may live at any directory the variable names"

fresh_root
set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      - RESTORE_GUARD_DIR=/guard
    volumes:
      - auth_data:/data
volumes:
  auth_data:
EOF
expect_guard refuse "the guard variable without a volume mount is refused"

fresh_root
set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      RESTORE_GUARD_DIR: "/guard"
    volumes:
      - auth_data:/data
volumes:
  auth_data:
EOF
expect_guard refuse "the guard variable in map form without a mount is refused"

fresh_root
set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      - RESTORE_GUARD_DIR=/state
    volumes:
      - auth_data:/data
      - auth_guard:/guard
volumes:
  auth_data:
  auth_guard:
EOF
expect_guard refuse "a guard volume mounted elsewhere than the variable's directory is refused"

fresh_root
set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      - RESTORE_GUARD_DIR=/guard
    volumes:
      - auth_data:/data
      - auth_guard:/guard/sub
volumes:
  auth_data:
  auth_guard:
EOF
expect_guard refuse "a guard volume mounted below the directory is refused"

# The literal sources are the point: compose sees them unexpanded.
# shellcheck disable=SC2088,SC2016
for src in ./guard /srv/guard '~/guard' '${GUARD_DIR}' '$GUARD_DIR'; do
  fresh_root
  set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      - RESTORE_GUARD_DIR=/guard
    volumes:
      - auth_data:/data
      - $src:/guard
volumes:
  auth_data:
EOF
  expect_guard refuse "a bind mount ($src) at the guard directory is refused"
done

fresh_root
set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      - RESTORE_GUARD_DIR=/guard
    volumes:
      - auth_data:/data
      - type: bind
        source: ./guard
        target: /guard
volumes:
  auth_data:
EOF
expect_guard refuse "a long-syntax bind at the guard directory is refused"

fresh_root
set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      - RESTORE_GUARD_DIR=/guard
    volumes:
      - auth_data:/data
      - /guard
volumes:
  auth_data:
EOF
expect_guard refuse "an anonymous volume at the guard directory is refused"

fresh_root
set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      - RESTORE_GUARD_DIR=/guard
    tmpfs:
      - /guard
    volumes:
      - auth_data:/data
volumes:
  auth_data:
EOF
expect_guard refuse "a tmpfs at the guard directory is refused"

fresh_root
set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      - RESTORE_GUARD_DIR=/guard
    tmpfs:
      - /tmp
      - /guard:size=1m,mode=0700
    volumes:
      - auth_data:/data
      - auth_guard:/guard
volumes:
  auth_data:
  auth_guard:
EOF
expect_guard refuse "a tmpfs with options over the guard volume is refused"

fresh_root
set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      - RESTORE_GUARD_DIR=/guard
    volumes:
      - auth_data:/data
      - type: tmpfs
        target: /guard
volumes:
  auth_data:
EOF
expect_guard refuse "a long-syntax tmpfs at the guard directory is refused"

fresh_root
set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      - RESTORE_GUARD_DIR=/guard
    volumes:
      - auth_data:/data
      - auth_guard:/guard:ro
volumes:
  auth_data:
  auth_guard:
EOF
expect_guard refuse "a read-only guard mount is refused"

fresh_root
set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      - RESTORE_GUARD_DIR=/guard
    volumes:
      - auth_data:/data
      - type: volume
        source: auth_guard
        target: /guard
        read_only: true
volumes:
  auth_data:
  auth_guard:
EOF
expect_guard refuse "a long-syntax read-only guard mount is refused"

fresh_root
set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      - RESTORE_GUARD_DIR=/guard
    volumes:
      - auth_data:/data
      - auth_guard:/guard
volumes:
  auth_data:
EOF
expect_guard refuse "a guard volume not declared at the top level is refused"

for vol in auth_data2 auth_guardian guard authguard; do
  fresh_root
  set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      - RESTORE_GUARD_DIR=/guard
    volumes:
      - auth_data:/data
      - $vol:/guard
volumes:
  auth_data:
  $vol:
EOF
  expect_guard refuse "a guard volume named $vol (not *_guard) is refused"
done

fresh_root
set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    environment:
      - RESTORE_GUARD_DIR=/guard
    volumes:
      - auth_data:/data
      - auth_guard:/guard
volumes:
  auth_data:
  auth_guard:
EOF
expect_guard refuse "a guarded service without read_only: true is refused"

fresh_root
sed -i.bak 's/read_only: true/read_only: false/' "$root/apps/auth/docker-compose.yml" && rm -f "$root/apps/auth/docker-compose.yml.bak"
expect_guard refuse "a guarded service with read_only: false is refused"

fresh_root
mkdir -p "$root/secrets/apps/auth"
printf 'AUTH_SECRET=ENC[AES256_GCM,data:abc,type:str]\nRESTORE_GUARD_DIR=ENC[AES256_GCM,data:xyz,type:str]\nsops_version=3.9.0\n' > "$root/secrets/apps/auth/.env.sops"
expect_guard refuse "the guard variable named in the app's .env.sops is refused"

fresh_root
mkdir -p "$root/secrets/apps/auth"
printf 'AUTH_SECRET=ENC[AES256_GCM,data:abc,type:str]\nsops_version=3.9.0\n' > "$root/secrets/apps/auth/.env.sops"
expect_guard pass "an .env.sops without the guard variable passes"

# Every service in the file is in scope, not only the one named after the app.
fresh_root
set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      - RESTORE_GUARD_DIR=/guard
    volumes:
      - auth_data:/data
      - auth_guard:/guard
  auth-worker:
    image: $IMAGE
    read_only: true
    environment:
      RESTORE_GUARD_DIR: /guard
    volumes:
      - ./worker-guard:/guard
volumes:
  auth_data:
  auth_guard:
EOF
expect_guard refuse "a second service in the gateway's file with a bind at the guard is refused"

fresh_root
cat > "$root/apps/notes/docker-compose.yml" <<'EOF'
services:
  notes:
    image: example/notes@sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
    environment:
      - RESTORE_GUARD_DIR=/guard
    volumes:
      - ./notes-guard:/guard
EOF
expect_guard refuse "an ordinary app that sets the guard variable is held to the same shape"

# Scope: an app that is not enabled is not checked.
fresh_root
sed -i.bak '/apps\/notes/d' "$root/docker-compose.yml" && rm -f "$root/docker-compose.yml.bak"
cat > "$root/apps/notes/docker-compose.yml" <<'EOF'
services:
  notes:
    image: example/notes@sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
    environment:
      - RESTORE_GUARD_DIR=/guard
    volumes:
      - ./notes-guard:/guard
EOF
rcc=0; python3 "$checker" "$root" >/dev/null 2>&1 || rcc=$?
[[ $rcc -eq 0 ]] && ok "an app left out of the include list is not checked" || bad "an app left out of the include list is not checked (checker exit $rcc)"

fresh_root; add_second_gateway
cat > "$root/apps/auth-quizbot/docker-compose.yml" <<EOF
services:
  auth-quizbot:
    image: $IMAGE
    read_only: true
    environment:
      - RESTORE_GUARD_DIR=/guard
    volumes:
      - auth_quizbot_data:/data
      - auth_quizbot_data:/guard
volumes:
  auth_quizbot_data:
EOF
expect_guard refuse "a second gateway whose guard is its data volume is refused"

# --- Review M1: shapes the YAML text hides, read from Compose's own config ----
m1_compose() {  # m1_compose <extra service lines> <top-level volume lines>
  set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      - RESTORE_GUARD_DIR=/guard
    volumes:
      - auth_data:/data
      - auth_guard:/guard
$1
volumes:
  auth_data:
$2
EOF
}
fresh_root; m1_compose "" "  auth_guard:
    name: authguardstore"
expect_guard refuse "M1: a guard volume renamed by name: (not *_guard on the box) is refused"
fresh_root; m1_compose "" "  auth_guard:
    external: true
    name: something_else"
expect_guard refuse "M1: an external guard volume is refused"
fresh_root; m1_compose "" "  auth_guard:
    driver_opts:
      type: none
      o: bind
      device: /srv/guard"
expect_guard refuse "M1: a guard volume bound to a host directory by driver_opts is refused"
fresh_root; m1_compose "      - auth_data:/guard/ledger" "  auth_guard:"
expect_guard refuse "M1: a second mount inside the guard is refused"

fresh_root
set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment: [RESTORE_GUARD_DIR=/guard]
    tmpfs: [/guard]
volumes:
  auth_data:
EOF
expect_guard refuse "M1: flow-style environment with a tmpfs at the guard is refused"

fresh_root
set_auth_compose <<EOF
x-env: &env
  RESTORE_GUARD_DIR: /guard
services:
  auth:
    image: $IMAGE
    read_only: true
    environment: *env
    volumes:
      - auth_data:/data
volumes:
  auth_data:
EOF
expect_guard refuse "M1: the variable from an anchor, with no guard mount, is refused"

fresh_root
cat > "$root/apps/auth/base.yml" <<EOF
services:
  base:
    image: $IMAGE
    environment:
      - RESTORE_GUARD_DIR=/guard
EOF
set_auth_compose <<EOF
services:
  auth:
    extends:
      file: base.yml
      service: base
    read_only: true
    volumes:
      - auth_data:/data
volumes:
  auth_data:
EOF
expect_guard refuse "M1: the variable from extends:, with no guard mount, is refused"

fresh_root
cat > "$root/apps/auth/inner.yml" <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      - RESTORE_GUARD_DIR=/guard
    tmpfs:
      - /guard
EOF
set_auth_compose <<EOF
include:
  - inner.yml
EOF
expect_guard refuse "M1: a nested include whose gateway has a tmpfs guard is refused"

fresh_root
cat > "$root/apps/auth/override.yml" <<EOF
services:
  auth:
    read_only: false
EOF
printf 'include:\n  - path:\n      - apps/auth/docker-compose.yml\n      - apps/auth/override.yml\n  - apps/notes/docker-compose.yml\n' > "$root/docker-compose.yml"
expect_guard refuse "M1: a root include override that drops read_only is refused"

fresh_root
cat > "$root/apps/auth/override.yml" <<EOF
services:
  auth:
    environment:
      - EXTRA=1
EOF
printf 'include:\n  - path:\n      - apps/auth/docker-compose.yml\n      - apps/auth/override.yml\n  - apps/notes/docker-compose.yml\n' > "$root/docker-compose.yml"
# The renderer now refuses a service defined in two files (each app's files
# stay in its own folder), so only the guard check is asked here.
rc=0; out="$(python3 "$checker" "$root" 2>&1)" || rc=$?
[[ $rc -eq 0 ]] && ok "M1: a root include override that keeps the guard passes the guard check" || bad "M1: an override that keeps the guard: $out"

fresh_root
set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      - "RESTORE_GUARD_DIR_IS_NOT=1"
    volumes:
      - auth_data:/data
volumes:
  auth_data:
EOF
expect_guard pass "M1: a longer name that merely contains the variable's is not a guard"

# --- The final review's three gaps ---------------------------------------------
# 1. The variable reaches the gateway from a file outside the app directory:
#    Compose's resolved configuration is read, so it is still seen.
fresh_root
mkdir -p "$root/shared"
cat > "$root/shared/gw.yml" <<EOF
services:
  base:
    image: $IMAGE
    environment:
      - RESTORE_GUARD_DIR=/guard
EOF
set_auth_compose <<EOF
services:
  auth:
    extends:
      file: ../../shared/gw.yml
      service: base
    read_only: true
    tmpfs:
      - /guard
    volumes:
      - auth_data:/data
volumes:
  auth_data:
EOF
expect_guard refuse "gap 1: the variable from extends: in a file outside the app, with a tmpfs guard, is refused"

fresh_root
mkdir -p "$root/shared"
printf 'RESTORE_GUARD_DIR=/guard\n' > "$root/shared/gw.env"
set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    env_file:
      - ../../shared/gw.env
    tmpfs:
      - /guard
    volumes:
      - auth_data:/data
volumes:
  auth_data:
EOF
expect_guard refuse "gap 1: the variable from an env_file outside the app, with a tmpfs guard, is refused"

fresh_root
mkdir -p "$root/shared"
printf 'RESTORE_GUARD_DIR=/guard\n' > "$root/shared/far.env"
cat > "$root/shared/plain.yml" <<EOF
services:
  base:
    image: $IMAGE
    env_file:
      - far.env
EOF
set_auth_compose <<EOF
services:
  auth:
    extends:
      file: ../../shared/plain.yml
      service: base
    read_only: true
    volumes:
      - auth_data:/data
volumes:
  auth_data:
EOF
expect_guard refuse "gap 1: the variable two files away (extends, then its env_file), with no guard mount, is refused"

# An app whose configuration Compose cannot read here, and that never
# mentions the variable, is not refused (an env file only the box has).
fresh_root
cat > "$root/apps/notes/docker-compose.yml" <<'EOF'
services:
  notes:
    image: example/notes@sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
    env_file:
      - ./only-on-the-box.env
EOF
expect_guard pass "gap 1: an app Compose cannot read here, with no mention of the variable, is not refused"
# A compose file Compose cannot parse, with no mention of the variable: the
# checker does not refuse it, but it names the app in a warning.
if command -v docker >/dev/null 2>&1; then
  fresh_root
  printf 'services: [unclosed\n' > "$root/apps/notes/docker-compose.yml"
  warn_rc=0
  warn_out="$(python3 "$checker" "$root" 2>&1 >/dev/null)" || warn_rc=$?
  [[ $warn_rc -eq 0 && "$warn_out" == *"warning: apps/notes"* ]] \
    && ok "an app Compose cannot read is named in a warning, not refused" \
    || bad "an app Compose cannot read is not named in a warning (exit $warn_rc): $warn_out"
fi

# 3. A second service that writes the guard, and a guard through a subpath.
fresh_root
set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      - RESTORE_GUARD_DIR=/guard
    volumes:
      - auth_data:/data
      - auth_guard:/guard
  helper:
    image: $IMAGE
    volumes:
      - auth_guard:/somewhere
volumes:
  auth_data:
  auth_guard:
EOF
expect_guard refuse "gap 3: a second service mounting the guard volume writable is refused"

fresh_root
set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      - RESTORE_GUARD_DIR=/guard
    volumes:
      - auth_data:/data
      - auth_guard:/guard
  reader:
    image: $IMAGE
    volumes:
      - auth_guard:/somewhere:ro
volumes:
  auth_data:
  auth_guard:
EOF
expect_guard pass "gap 3: a second service mounting the guard volume read-only passes"

fresh_root
set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      - RESTORE_GUARD_DIR=/guard
    volumes:
      - auth_data:/data
      - type: volume
        source: auth_guard
        target: /guard
        volume:
          subpath: inner
volumes:
  auth_data:
  auth_guard:
EOF
expect_guard refuse "gap 3: a guard mounted through volume.subpath is refused"

# --- Review of #389, finding 2: a second writer in another app ---------------
# other_app <compose>: apps/notes replaced by the given compose (stdin).
other_app() { cat > "$root/apps/notes/docker-compose.yml"; }

fresh_root
other_app <<EOF
services:
  notes:
    image: $IMAGE
    volumes:
      - stolen:/somewhere
volumes:
  stolen:
    external: true
    name: deploy_auth_guard
EOF
expect_guard refuse "finding 2: another app mounting the guard as an external volume, writable, is refused"

fresh_root
other_app <<EOF
services:
  notes:
    image: $IMAGE
    volumes:
      - stolen:/somewhere:ro
volumes:
  stolen:
    external: true
    name: deploy_auth_guard
EOF
expect_guard pass "finding 2: another app mounting the guard read-only passes"

fresh_root
other_app <<EOF
services:
  notes:
    image: $IMAGE
    volumes:
      - /var/lib/docker/volumes/deploy_auth_guard/_data:/somewhere
EOF
expect_guard refuse "finding 2: another app binding the guard's directory writable is refused"

fresh_root
other_app <<EOF
services:
  notes:
    image: $IMAGE
    volumes:
      - /var/lib/docker//volumes/./deploy_auth_guard/_data/ledger:/somewhere
EOF
expect_guard refuse "finding 2: a bind of the guard written with // and ./ is refused"

fresh_root
other_app <<EOF
services:
  notes:
    image: $IMAGE
    volumes:
      - /var/lib/docker:/somewhere
EOF
expect_guard refuse "finding 2: a writable bind of a directory above the volumes directory is refused"

fresh_root
other_app <<EOF
services:
  notes:
    image: $IMAGE
    volumes:
      - /var/lib/docker/volumes/deploy_notes_data/_data:/somewhere
EOF
expect_guard pass "finding 2: a bind of another, non-guard volume's directory passes"

# --- Re-check of #389: volumes_from and driver_opts --------------------------
fresh_root
other_app <<EOF
services:
  notes:
    image: $IMAGE
    volumes_from:
      - container:deploy-auth-1
EOF
expect_guard refuse "re-check: another app's volumes_from the gateway's container is refused"

fresh_root
other_app <<EOF
services:
  notes:
    image: $IMAGE
    volumes_from:
      - container:deploy-auth-1:ro
EOF
expect_guard pass "re-check: another app's volumes_from the gateway's container, read-only, passes"

fresh_root
set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      - RESTORE_GUARD_DIR=/guard
    volumes:
      - auth_data:/data
      - auth_guard:/guard
  helper:
    image: $IMAGE
    volumes_from:
      - service:auth
  helper2:
    image: $IMAGE
    volumes_from:
      - helper
volumes:
  auth_data:
  auth_guard:
EOF
expect_guard refuse "re-check: volumes_from the gateway's service, and a chain through it, is refused"

fresh_root
set_auth_compose <<EOF
services:
  auth:
    image: $IMAGE
    read_only: true
    environment:
      - RESTORE_GUARD_DIR=/guard
    volumes:
      - auth_data:/data
      - auth_guard:/guard
  reader:
    image: $IMAGE
    volumes_from:
      - auth:ro
volumes:
  auth_data:
  auth_guard:
EOF
expect_guard pass "re-check: volumes_from the gateway's service, read-only, passes"

fresh_root
other_app <<EOF
services:
  notes:
    image: $IMAGE
    volumes:
      - sneaky:/somewhere
volumes:
  sneaky:
    driver: local
    driver_opts:
      type: none
      o: bind
      device: /var/lib/docker//volumes/./deploy_auth_guard/_data
EOF
expect_guard refuse "re-check: a local volume whose driver_opts bind the guard, mounted writable, is refused"

fresh_root
other_app <<EOF
services:
  notes:
    image: $IMAGE
    volumes:
      - sneaky:/somewhere:ro
volumes:
  sneaky:
    driver: local
    driver_opts:
      type: none
      o: bind
      device: /var/lib/docker/volumes
EOF
expect_guard pass "re-check: a driver_opts bind of the volumes directory, mounted read-only, passes"

# --- Second re-check of #389: variables, and any writable container ---------
# The files are read without interpolation, so a variable could name the
# guard on the box; a writable mount must spell its source out.
fresh_root
other_app <<'EOF'
services:
  notes:
    image: example/notes@sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
    volumes:
      - ${NOTES_DIR}:/somewhere
EOF
expect_guard refuse "re-check 2: a writable bind whose source is a variable is refused"

fresh_root
other_app <<'EOF'
services:
  notes:
    image: example/notes@sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
    volumes:
      - $NOTES_DIR/sub:/somewhere:ro
EOF
expect_guard pass "re-check 2: a read-only bind whose source is a variable passes"

fresh_root
other_app <<'EOF'
services:
  notes:
    image: example/notes@sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
    volumes:
      - sneaky:/somewhere
volumes:
  sneaky:
    driver: local
    driver_opts:
      type: none
      o: bind
      device: ${NOTES_DEVICE}
EOF
expect_guard refuse "re-check 2: a writable volume whose driver_opts device is a variable is refused"

fresh_root
other_app <<'EOF'
services:
  notes:
    image: example/notes@sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
    volumes:
      - stolen:/somewhere
volumes:
  stolen:
    external: true
    name: ${NOTES_VOLUME}
EOF
expect_guard refuse "re-check 2: a writable external volume whose name is a variable is refused"

fresh_root
other_app <<EOF
services:
  notes:
    image: $IMAGE
    volumes_from:
      - container:some-other-app-1
EOF
expect_guard refuse "re-check 2: any writable volumes_from a container is refused"

# =============================================================================
# 2. The guard contract (dormant until the marker)
# =============================================================================

contract_line_count() {  # contract_line_count <file>: lines starting @contract
  if [[ -f "$1" ]]; then grep -c '^@contract' "$1" || true; else echo 0; fi
}

# Today's output: the committed renderer on the same fixture.
head_tree="$work/head"
mkdir -p "$head_tree"
if git -C "$here" archive HEAD docker scripts/server 2>/dev/null | tar -x -C "$head_tree" 2>/dev/null && [[ -f "$head_tree/docker/render-caddy-routes.sh" ]]; then
  fresh_root; add_second_gateway
  rm -rf "$work/now" "$work/then"
  rc_now=0; bash "$renderer" "$root" "$work/now" >/dev/null 2>&1 || rc_now=$?
  rc_then=0; bash "$head_tree/docker/render-caddy-routes.sh" "$root" "$work/then" >/dev/null 2>&1 || rc_then=$?
  if [[ $rc_now -eq 0 && $rc_then -eq 0 ]] && diff -r "$work/now" "$work/then" >/dev/null; then
    ok "without the marker the rendered files are those the committed renderer writes"
  else
    bad "without the marker the rendered files match the committed renderer (rc now $rc_now, then $rc_then): $(diff -r "$work/now" "$work/then" 2>&1 | head -n5)"
  fi
  [[ "$(contract_line_count "$work/now/app-roles.tsv")" == 0 && "$(contract_line_count "$work/now/auth-quizbot/app-roles.tsv")" == 0 ]] \
    && ok "without the marker no gateway's app-roles.tsv has an @contract line" || bad "without the marker no @contract line"
else
  echo "skip: could not extract the committed renderer from git HEAD"
fi

for n in 1 12; do
  fresh_root; add_second_gateway
  { printf '# guard-contract: %s\n' "$n"; auth_caddy_body; } > "$root/apps/auth/auth.caddy"
  rm -rf "$work/c-out"
  rc=0; bash "$renderer" "$root" "$work/c-out" > "$work/c.log" 2>&1 || rc=$?
  want="$(printf '@contract\t%s' "$n")"
  main_lines="$(grep '^@contract' "$work/c-out/app-roles.tsv" 2>/dev/null || true)"
  mb_lines="$(grep '^@contract' "$work/c-out/auth-quizbot/app-roles.tsv" 2>/dev/null || true)"
  [[ $rc -eq 0 && "$main_lines" == "$want" ]] \
    && ok "with guard-contract: $n, app-roles.tsv carries @contract<TAB>$n once" || bad "with guard-contract: $n, app-roles.tsv carries @contract<TAB>$n once (rc $rc, got '$main_lines'): $(tail -n3 "$work/c.log")"
  [[ $rc -eq 0 && "$mb_lines" == "$want" ]] \
    && ok "with guard-contract: $n, the second gateway's app-roles.tsv carries it too" || bad "with guard-contract: $n, the second gateway's app-roles.tsv carries it (got '$mb_lines')"
done

fresh_root
{ auth_caddy_body | head -n1; printf '# guard-contract: 1\n'; auth_caddy_body | tail -n +2; } > "$root/apps/auth/auth.caddy"
rm -rf "$work/c-out"
bash "$renderer" "$root" "$work/c-out" >/dev/null 2>&1 || true
[[ "$(contract_line_count "$work/c-out/app-roles.tsv")" == 0 ]] \
  && ok "a guard-contract marker below the first line writes no @contract line" || bad "a marker below the first line writes no @contract line"

for v in x 0 1.5 -1 '' '1 2'; do
  fresh_root
  { printf '# guard-contract: %s\n' "$v"; auth_caddy_body; } > "$root/apps/auth/auth.caddy"
  rm -rf "$work/c-out"
  rc=0; bash "$renderer" "$root" "$work/c-out" >/dev/null 2>&1 || rc=$?
  [[ $rc -ne 0 && "$(contract_line_count "$work/c-out/app-roles.tsv")" == 0 ]] \
    && ok "a malformed marker 'guard-contract: $v' is refused" || bad "a malformed marker 'guard-contract: $v' is refused (rc $rc)"
done

# --- the Compose that the check uses, on a computer and on a server -------------
# An old Compose stops the check on a person's computer. The server's own gate
# runs the check too, and goes on with the Compose that it has.
old="$work/old-compose"; mkdir -p "$old/bin" "$old/root/apps/auth"
printf '#!/bin/sh\necho "$*" >> "%s/calls"\ncase "$*" in *"version --short"*) echo 2.40.3 ;; *) echo "{}" ;; esac\n' "$old" > "$old/bin/docker"
printf '#!/bin/sh\nexit 1\n' > "$old/bin/docker-compose"
chmod +x "$old/bin/"*
printf 'include:\n  - apps/auth/docker-compose.yml\n' > "$old/root/docker-compose.yml"
printf 'services: {auth: {environment: {RESTORE_GUARD_DIR: /guard}}}\n' > "$old/root/apps/auth/docker-compose.yml"
run_old() {  # run_old SERVER-FOLDER: main() as on a computer (no such folder) or a server
  : > "$old/calls"
  PATH="$old/bin:$PATH" python3 - "$here/docker/check-restore-guard.py" "$1" "$old/root" 2>&1 <<'EOF' || true
import importlib.util, pathlib, sys
spec = importlib.util.spec_from_file_location("guard", sys.argv[1])
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
m.SERVER = pathlib.Path(sys.argv[2])
m.main([sys.argv[3]])
EOF
}
out="$(run_old "$old/none")"
[[ "$out" == *"Docker Compose 2.40.3 is installed on this computer"* ]] && ! grep -q config "$old/calls" \
  && ok "an old Compose on a computer is named" || bad "an old Compose on a computer: $out"
out="$(run_old "$old")"
[[ "$out" != *"setup-laptop"* ]] && grep -q "compose .*config" "$old/calls" \
  && ok "a server's check goes on with the server's own Compose" || bad "an old Compose on a server: $out"

# --- check-guard-contract.sh with a stub docker --------------------------------
stub_bin="$work/stub-bin"
mkdir -p "$stub_bin"
cat > "$stub_bin/docker" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$@" > "${STUB_DOCKER_ARGV:?}"
exit "${STUB_DOCKER_RC:-0}"
EOF
chmod +x "$stub_bin/docker"
argv_file="$work/docker.argv"

run_contract() {  # run_contract <docker exit>: sets crc and cout
  rm -f "$argv_file"
  crc=0
  cout="$(cd "$root" && PATH="$stub_bin:$PATH" SERVER_ROOT="$root" STUB_DOCKER_ARGV="$argv_file" STUB_DOCKER_RC="$1" \
    bash "$contract_check" 2>&1)" || crc=$?
}

fresh_root
bash "$renderer" "$root" "$root/.generated/caddy" >/dev/null 2>&1 || true
run_contract 0
[[ $crc -eq 0 ]] && grep -qi dormant <<<"$cout" \
  && ok "check-guard-contract.sh says the contract is dormant without the marker" || bad "check-guard-contract.sh is dormant without the marker (rc $crc): $cout"
[[ ! -e "$argv_file" ]] && ok "a dormant contract check runs no docker" || bad "a dormant contract check runs no docker: $(tr '\n' ' ' < "$argv_file")"

fresh_root
{ printf '# guard-contract: 1\n'; auth_caddy_body; } > "$root/apps/auth/auth.caddy"
bash "$renderer" "$root" "$root/.generated/caddy" >/dev/null 2>&1 || true
run_contract 0
argv="$(tr '\n' ' ' < "$argv_file" 2>/dev/null || true)"
after_flag="$(awk 'f { print; exit } $0 == "-check-guards" { f = 1 }' "$argv_file" 2>/dev/null || true)"
[[ $crc -eq 0 && "$argv" == "run "* && "$argv" == *" $IMAGE "* && -n "$after_flag" ]] \
  && ok "with the marker, check-guard-contract.sh runs the gateway image's -check-guards <path>" || bad "with the marker, the check runs docker run <image> -check-guards <path> (rc $crc, argv: $argv): $cout"
run_contract 1
[[ $crc -ne 0 ]] && ok "check-guard-contract.sh fails when -check-guards fails" || bad "check-guard-contract.sh fails when -check-guards fails (rc $crc)"

# =============================================================================
# 3. The laptop orchestrator: --gateway-ledger / --no-gateway-ledger
# =============================================================================
# The harness of docker/tests/test-restore-modes.sh: a throwaway server repo
# with a bare origin, stub ssh and ansible, real git signing.
if ! command -v ssh-keygen >/dev/null 2>&1; then
  echo "skip: ssh-keygen is missing, so the orchestrator checks cannot run"
else
  stubs="$work/bin"
  mkdir -p "$stubs"
  cat > "$stubs/ssh" <<'EOF'
#!/usr/bin/env bash
if [[ "$1" == -G ]]; then echo "hostname $2"; exit 0; fi
exit 255
EOF
  for c in ansible-playbook ansible-galaxy scp sops; do printf '#!/usr/bin/env bash\nexit 0\n' > "$stubs/$c"; done
  printf '#!/usr/bin/env bash\nexit 1\n' > "$stubs/ssh-keyscan"
  chmod +x "$stubs"/*
  orig_path="$PATH"
  export PATH="$stubs:$PATH"
  orig_home="$HOME"
  export HOME="$work/home"
  mkdir -p "$HOME"
  : > "$work/age-key.txt"
  export SOPS_AGE_KEY_FILE="$work/age-key.txt"
  ssh-keygen -q -t ed25519 -N "" -C test -f "$work/signing" >/dev/null

  new_repo() {
    local repo="$1" scaffold="$2"
    git init -q --bare "$repo.origin.git"
    mkdir -p "$repo/scripts" "$repo/ansible"
    ln -s "$scaffold" "$repo/scaffold"
    : > "$repo/docker-compose.yml"
    : > "$repo/id_admin"
    sed "s|example-org/myserver|test-org/clinic|; s|ansible_ssh_private_key_file: .*|ansible_ssh_private_key_file: $repo/id_admin|; s|\"you@example.org ssh-ed25519 AAAA...\"|\"test@example.org $(cut -d' ' -f1,2 "$work/signing.pub")\"|" \
      "$here/ansible/inventory/inventory.example.yml" > "$repo/ansible/inventory.yml"
    git -C "$repo" init -q -b main
    git -C "$repo" config user.email test@example.org
    git -C "$repo" config user.name test
    git -C "$repo" config gpg.format ssh
    git -C "$repo" config user.signingkey "$work/signing.pub"
    git -C "$repo" config commit.gpgsign true
    printf 'id_admin\n.restore-decrypted\nansible/hosts\n' > "$repo/.gitignore"
    git -C "$repo" add .gitignore docker-compose.yml ansible/inventory.yml
    git -C "$repo" commit -q -m init
    git -C "$repo" remote add origin "$repo.origin.git"
    git -C "$repo" push -q origin main
  }
  orchestrate() {  # orchestrate <repo> <args...>
    local repo="$1"; shift
    (cd "$repo" && SERVER_ROOT="$repo" bash "$here/scripts/server/restore.sh" "$@" 2>&1)
  }
  stage9() { awk '/9\/11/ { f = 1 } /10\/11/ { f = 0 } f'; }

  ledger="$work/ledger/deploy_auth_guard/revocations.jsonl"
  mkdir -p "$(dirname "$ledger")"
  printf '{"removed":"someone@example.org"}\n' > "$ledger"

  repo="$work/real-ledger"; new_repo "$repo" "$here"
  rc=0; out="$(orchestrate "$repo" --real --dry-run --gateway-ledger "$ledger" 192.0.2.20)" || rc=$?
  [[ $rc -eq 0 && "$out" != *"unknown option"* && "$out" == *"11/11 Verify"* ]] \
    && ok "the orchestrator accepts --gateway-ledger FILE on a real dry run" || bad "the orchestrator accepts --gateway-ledger FILE (rc $rc): $(tail -n5 <<<"$out")"
  stage9 <<<"$out" | grep -qi 'ledger' \
    && ok "the dry run's stage 9 mentions the gateway ledger" || bad "the dry run's stage 9 mentions the gateway ledger: $(stage9 <<<"$out")"

  repo="$work/real-noledger"; new_repo "$repo" "$here"
  rc=0; out="$(orchestrate "$repo" --real --dry-run --no-gateway-ledger 192.0.2.20)" || rc=$?
  [[ $rc -eq 0 && "$out" != *"unknown option"* && "$out" == *"11/11 Verify"* ]] \
    && ok "the orchestrator accepts --no-gateway-ledger on a real dry run" || bad "the orchestrator accepts --no-gateway-ledger (rc $rc): $(tail -n5 <<<"$out")"

  # --- review L3 and M3: the ledger copies on the laptop ----------------------
  # A server with two guards, as quizbot would have.
  two_guards() {  # two_guards <repo>
    mkdir -p "$1/apps/auth" "$1/apps/auth-quizbot"
    gateway_compose auth auth_data auth_guard > "$1/apps/auth/docker-compose.yml"
    gateway_compose auth-quizbot auth_quizbot_data auth_quizbot_guard > "$1/apps/auth-quizbot/docker-compose.yml"
  }
  member() { printf 'files/var/lib/docker/volumes/%s/_data/ledger/revocations.jsonl' "$1"; }
  mk_archive() {  # mk_archive <out.tar> <volume>...: a log archive holding those ledgers
    local d; d="$(mktemp -d "$work/arch.XXXX")"
    for v in "${@:2}"; do mkdir -p "$d/$(dirname "$(member "$v")")"; printf '{"t":%s,"v":"%s"}\n' "${ledger_time:-1765090000}" "$v" > "$d/$(member "$v")"; done
    case "$1" in
      *.zst) (cd "$d" && tar -cf - files | zstd -q > "$1") ;;
      *) (cd "$d" && tar -cf "$1" files) ;;
    esac
  }

  repo="$work/two-bare"; new_repo "$repo" "$here"; two_guards "$repo"
  rc=0; out="$(orchestrate "$repo" --real --dry-run --gateway-ledger "$ledger" 192.0.2.20)" || rc=$?
  [[ $rc -ne 0 && "$out" == *"more than one restore guard"* ]] \
    && ok "M3: a bare revocations.jsonl is refused on a server with two guards" || bad "M3: bare ledger, two guards (rc $rc): $(tail -n3 <<<"$out")"

  repo="$work/two-one"; new_repo "$repo" "$here"; two_guards "$repo"
  mk_archive "$work/one.tar" deploy_auth_guard
  rc=0; out="$(orchestrate "$repo" --real --dry-run --gateway-ledger "$work/one.tar" 192.0.2.20)" || rc=$?
  [[ $rc -ne 0 && "$out" == *"no copy for the guard deploy_auth_quizbot_guard"* ]] \
    && ok "M3: an archive missing one guard's ledger is refused" || bad "M3: one of two ledgers (rc $rc): $(tail -n3 <<<"$out")"

  repo="$work/two-both"; new_repo "$repo" "$here"; two_guards "$repo"
  mk_archive "$work/both.tar" deploy_auth_guard deploy_auth_quizbot_guard
  rc=0; out="$(orchestrate "$repo" --real --dry-run --gateway-ledger "$work/both.tar" 192.0.2.20)" || rc=$?
  [[ $rc -eq 0 && "$out" == *"deploy_auth_quizbot_guard: 1 lines, the newest from 2025-12-07"* ]] \
    && ok "M3: an archive with both guards' ledgers is taken, with each copy's newest time" || bad "M3: both ledgers (rc $rc): $(grep -i ledger <<<"$out" | head -3)"

  # L3: a ledger member stored as a link is never followed on the laptop.
  repo="$work/link-member"; new_repo "$repo" "$here"
  d="$(mktemp -d "$work/arch.XXXX")"; mkdir -p "$d/$(dirname "$(member deploy_auth_guard)")"
  printf 'laptop-secret\n' > "$work/laptop-secret"
  ln -s "$work/laptop-secret" "$d/$(member deploy_auth_guard)"
  (cd "$d" && tar -cf "$work/link.tar" files)
  rc=0; out="$(orchestrate "$repo" --real --dry-run --gateway-ledger "$work/link.tar" 192.0.2.20)" || rc=$?
  [[ $rc -ne 0 && "$out" == *"no gateway ledger as a regular file"* ]] \
    && ok "L3: a ledger member stored as a link is refused" || bad "L3: link member (rc $rc): $(tail -n3 <<<"$out")"

  # M3: fetch-gateway-ledger.py keeps the newest copy for each guard, from a
  # stand-in boto3 serving a local directory as the bucket.
  fake="$work/fakeboto"; bucket="$work/bucket"; mkdir -p "$fake/boto3" "$bucket/srv/web1/$(date -u +%Y)"
  cat > "$fake/boto3/__init__.py" <<'EOF'
import os, shutil
ROOT = os.environ["FAKE_BUCKET"]
class _Pager:
    def paginate(self, Bucket, Prefix):
        out = []
        for d, _, fs in os.walk(ROOT):
            for f in fs:
                k = os.path.relpath(os.path.join(d, f), ROOT)
                if k.startswith(Prefix):
                    out.append({"Key": k})
        yield {"Contents": out}
class _S3:
    def get_paginator(self, name): return _Pager()
    def download_file(self, Bucket, Key, Filename): shutil.copyfile(os.path.join(ROOT, Key), Filename)
def client(name): return _S3()
EOF
  # The checks that fetch an archive need zstd, which the CI runner has.
  if ! command -v zstd >/dev/null 2>&1; then
    [[ -z "${CI:-}" ]] || bad "this runner has no zstd, so fetch-gateway-ledger.py was not tested"
    echo "skip: no zstd here, so fetching a log archive was not tested"
  else
  y="$(date -u +%Y)"
  mk_archive "$bucket/srv/web1/$y/logs-web1-${y}0101T000000Z.tar.zst" deploy_auth_guard deploy_auth_quizbot_guard
  mk_archive "$bucket/srv/web1/$y/logs-web1-${y}0101T010000Z.tar.zst" deploy_auth_guard
  rc=0; out="$(FAKE_BUCKET="$bucket" PYTHONPATH="$fake" python3 "$here/scripts/server/fetch-gateway-ledger.py" \
    --s3-uri s3://b/srv --host web1 --out "$work/fetched.tar" --volume deploy_auth_guard --volume deploy_auth_quizbot_guard 2>&1)" || rc=$?
  got="$(tar -tf "$work/fetched.tar" 2>/dev/null | sort | tr '\n' ' ')"
  [[ $rc -eq 0 && "$got" == *deploy_auth_guard* && "$got" == *deploy_auth_quizbot_guard* \
     && "$out" == *"deploy_auth_guard: from s3://b/srv/web1/$y/logs-web1-${y}0101T010000Z"* \
     && "$out" == *"deploy_auth_quizbot_guard: from s3://b/srv/web1/$y/logs-web1-${y}0101T000000Z"* ]] \
    && ok "M3: fetch-gateway-ledger.py keeps the newest copy of each guard's ledger" || bad "M3: fetch per guard (rc $rc): $out / $got"
  mkdir -p "$bucket/srv/web2/$y"
  [[ "$out" == *"WARNING: the record of deploy_auth_guard ends more than 3 hours ago"* ]] \
    && ok "a record that ends more than 3 hours ago gives a warning" || bad "old record: $out"
  ledger_time="$(date +%s)" mk_archive "$bucket/srv/web2/$y/logs-web2-${y}0101T000000Z.tar.zst" deploy_auth_guard
  rc=0; out="$(FAKE_BUCKET="$bucket" PYTHONPATH="$fake" python3 "$here/scripts/server/fetch-gateway-ledger.py" \
    --s3-uri s3://b/srv --host web2 --out "$work/fresh.tar" --volume deploy_auth_guard 2>&1)" || rc=$?
  [[ $rc -eq 0 && "$out" != *WARNING* ]] && ok "a record that reaches the present gives none" || bad "fresh record (rc $rc): $out"

  # Without zstd on this computer, the server unpacks the archive over SSH and
  # the checks stay here. bare holds only python3 and a stand-in ssh, which
  # runs the command that it is given.
  bare="$work/bare"; mkdir -p "$bare"
  py="$(python3 -c 'import sys; print(sys.executable)')"; ln -s "$py" "$bare/python3"
  # shellcheck disable=SC2016  # the stand-in expands these when it runs
  printf '#!/bin/sh\nfor last; do :; done\necho "$@" > "%s/ssh.args"\n[ ! -f "%s/no-zstd" ] || { echo "sh: zstd: not found" >&2; exit 127; }\nPATH="%s"; export PATH\nexec sh -c "$last"\n' "$work" "$work" "$PATH" > "$bare/ssh"
  chmod +x "$bare/ssh"
  fetch_bare() {  # fetch_bare OUT [ARG...]
    local to="$1"; shift
    PATH="$bare:/nonexistent" FAKE_BUCKET="$bucket" PYTHONPATH="$fake" "$py" "$here/scripts/server/fetch-gateway-ledger.py" \
      --s3-uri s3://b/srv --host web1 --out "$to" "$@" 2>&1
  }
  one_line() { [[ "$1" != *Traceback* && "$(wc -l <<<"$1" | tr -d ' ')" == 1 ]]; }
    rc=0; out="$(fetch_bare "$work/none.tar")" || rc=$?
    [[ $rc -eq 1 && ! -e "$work/none.tar" && "$out" == *"has no zstd program"*"Install the package zstd"*"--unpack-on"* ]] && one_line "$out" \
    && ok "without zstd and without a server, fetch-gateway-ledger.py says what to install" || bad "fetch without zstd (rc $rc): $out"
    rc=0; out="$(fetch_bare "$work/remote.tar" --unpack-on admin@192.0.2.20 --identity /keys/id --volume deploy_auth_guard --volume deploy_auth_quizbot_guard)" || rc=$?
    [[ $rc -eq 0 && "$(cat "$work/ssh.args")" == *"StrictHostKeyChecking=yes"*"-i /keys/id"*"admin@192.0.2.20 zstd -dc" ]] \
        && cmp -s <(tar -xOf "$work/remote.tar") <(tar -xOf "$work/fetched.tar") \
        && ok "the server unpacks the archives when this computer has no zstd" || bad "fetch --unpack-on (rc $rc): $out"
    # A link stored in the newest archive is passed over for the older copy.
    (cd "$d" && tar -cf - files | zstd -q > "$bucket/srv/web1/$y/logs-web1-${y}0101T020000Z.tar.zst")
    rc=0; out="$(fetch_bare "$work/link-out.tar" --unpack-on admin@192.0.2.20)" || rc=$?
    [[ $rc -eq 0 && "$out" == *"T010000Z"* ]] && ! tar -xOf "$work/link-out.tar" | grep -q laptop-secret \
        && ok "L3: a ledger stored as a link in a fetched archive is never followed" || bad "fetch with a link member (rc $rc): $out"
    # Half an archive is refused.
    whole="$bucket/srv/web1/$y/logs-web1-${y}0101T010000Z.tar.zst"
    head -c "$(($(wc -c < "$whole") / 2))" "$whole" > "$bucket/srv/web1/$y/logs-web1-${y}0101T030000Z.tar.zst"
    rc=0; out="$(fetch_bare "$work/half.tar" --unpack-on admin@192.0.2.20)" || rc=$?
    [[ $rc -eq 1 && ! -e "$work/half.tar" && "$out" == *"the server admin@192.0.2.20 could not unpack"* ]] && one_line "$out" \
        && ok "an incomplete archive is refused" || bad "fetch of half an archive (rc $rc): $out"
    : > "$work/no-zstd"
    rc=0; out="$(fetch_bare "$work/none.tar" --unpack-on admin@192.0.2.20)" || rc=$?
    [[ $rc -eq 1 && "$out" == *"the server admin@192.0.2.20 could not unpack"*"zstd: not found"* ]] && one_line "$out" \
    && ok "a server without zstd is named in one line" || bad "fetch --unpack-on a server without zstd (rc $rc): $out"
  fi

  # restore.sh says so at the start when tar cannot read the file.
  repo="$work/unreadable"; new_repo "$repo" "$here"
  printf 'not an archive\n' > "$work/bad.tar.zst"
  rc=0; out="$(orchestrate "$repo" --real --dry-run --gateway-ledger "$work/bad.tar.zst" 192.0.2.20)" || rc=$?
  [[ $rc -ne 0 && "$out" == *"cannot read $work/bad.tar.zst"*"install the package zstd"* && "$out" != *"1/11"* ]] \
    && ok "a log archive that tar cannot read is refused at the start, with the package to install" || bad "unreadable archive (rc $rc): $(tail -n3 <<<"$out")"

  export PATH="$orig_path" HOME="$orig_home"
fi

if ((failures)); then echo "$failures check(s) failed"; exit 1; fi
echo "all restore guard checks passed"
