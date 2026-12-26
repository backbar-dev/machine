#!/usr/bin/env bash
# Tests for scripts/server/check-backup-coverage.py against throwaway server
# repos: which volumes count as covered, exempt or not backed up, when a
# missing service fails the check, and how check-server-files.sh reports warnings.
set -euo pipefail
# CI runs this under GitHub Actions; the checks below set GITHUB_ACTIONS
# themselves where they want the annotations.
unset GITHUB_ACTIONS

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
CHECK="$REPO/scripts/server/check-backup-coverage.py"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
fails=0
ok() { echo "ok   $*"; }
bad() { echo "FAIL $*"; fails=$((fails + 1)); }
# has LABEL PATTERN TEXT / lacks LABEL PATTERN TEXT
has() { if grep -qF -- "$2" <<<"$3"; then ok "$1"; else bad "$1"; echo "$3"; fi; }
lacks() { if grep -qF -- "$2" <<<"$3"; then bad "$1"; echo "$3"; else ok "$1"; fi; }

# A server with five apps: one covered by path, one by a database dump, one
# exempt, one not backed up at all, and one whose bind mount is not a volume.
srv="$TMP/server"
mkdir -p "$srv"/apps/{notes,board,cache,demo,site} "$srv/backup/services"
cat > "$srv/docker-compose.yml" <<'EOF'
include:
  - scaffold/docker/caddy.base.yml
  - apps/notes/docker-compose.yml
  - apps/board/docker-compose.yml
  - path: apps/cache/docker-compose.yml
  - apps/demo/docker-compose.yml
  - apps/site/docker-compose.yml
EOF
cat > "$srv/apps/notes/docker-compose.yml" <<'EOF'
services:
  notes:
    image: example/notes@sha256:0
    volumes:
      - notes_data:/data   # the SQLite file
      - ./config.yml:/config.yml:ro
volumes:
  notes_data:
EOF
cat > "$srv/apps/board/docker-compose.yml" <<'EOF'
services:
  board:
    image: example/board@sha256:0
    volumes:
      - type: volume
        source: board_uploads
        target: /uploads
  "board-db":
    image: postgres@sha256:0
    container_name: board-db
    volumes:
      - board_db:/var/lib/postgresql/data
volumes:
  board_uploads:
  board_db: {}
EOF
cat > "$srv/apps/cache/docker-compose.yml" <<'EOF'
services:
  cache:
    image: example/cache@sha256:0
    volumes: ["cache_data:/data"]
volumes:
  cache_data:
    name: shared_cache
EOF
cat > "$srv/apps/demo/docker-compose.yml" <<'EOF'
services:
  demo:
    image: example/demo@sha256:0
    volumes:
      - demo_data:/data
volumes:
  demo_data:
EOF
cat > "$srv/apps/site/docker-compose.yml" <<'EOF'
services:
  site:
    image: example/site@sha256:0
    volumes:
      - ./www:/www:ro
EOF
cat > "$srv/backup/services/notes.env" <<'EOF'
SERVICE_NAME=notes
RESTIC_PASSWORD=not-a-real-password
BACKUP_PATHS=/var/lib/docker/volumes/deploy_notes_data/_data/uploads
EOF
cat > "$srv/backup/services/board.env" <<'EOF'
SERVICE_NAME=board
CONTAINER_NAME=board-db
DB_NAME=board
BACKUP_PATHS="/var/lib/docker/volumes/deploy_board_uploads/_data"
EOF
cat > "$srv/backup/services/cache.env" <<'EOF'
SERVICE_NAME=cache
BACKUP_PATHS=/var/lib/docker/volumes/shared_cache/_data
EOF
printf '# volume  reason\ndemo_data   demo transcripts the owner accepts losing\n' > "$srv/backup/exempt-volumes.txt"

rc=0; out="$(python3 "$CHECK" --report "$srv")" || rc=$?
if [[ $rc -eq 0 ]]; then ok "the check exits 0"; else bad "the check exits 0 (got $rc)"; fi
has "a volume named in BACKUP_PATHS is covered, also through a path inside it" "notes/notes_data" "$(grep 'covered' <<<"$out")"
has "a long-syntax volume named in BACKUP_PATHS is covered" "board/board_uploads" "$(grep 'covered' <<<"$out")"
has "a database container's volume is covered by its dump" "service board (database dump of board-db)" "$out"
has "a volume with an explicit name: is matched by that name" "cache/cache_data" "$(grep 'covered' <<<"$out")"
has "an exempt volume shows its reason" "demo transcripts the owner accepts losing" "$out"
lacks "a fully covered server prints no warning" "warning:" "$out"
lacks "a read-only bind mount is not a volume" "www" "$out"
lacks "the check never prints a service file's secret" "not-a-real-password" "$out"

# A service that backs up only the folder in which the app puts copies.
notes="$srv/backup/services/notes.env" data=/var/lib/docker/volumes/deploy_notes_data/_data
copies="backs up $data/snapshot and nothing else of that volume"
cp "$notes" "$srv/notes.saved"
printf 'SERVICE_NAME=notes\nBACKUP_PATHS=%s/snapshot\n' "$data" > "$notes"
rc=0; out="$(python3 "$CHECK" "$srv")" || rc=$?
if [[ $rc -eq 0 ]]; then ok "a backup of an app's copies alone exits 0"; else bad "a backup of an app's copies alone exits 0 (got $rc)"; fi
has "it is warned about" "$copies" "$out"
has "the warning names the setting and the folder" "set BACKUP_PATHS to $data instead" "$out"
printf 'SERVICE_NAME=notes\nBACKUP_PATHS=%s/snapshot\nSQLITE_LIVE=%s/app.db\n' "$data" "$data" > "$notes"
lacks "it is not warned about with SQLITE_LIVE" "$copies" "$(python3 "$CHECK" "$srv")"
printf 'SERVICE_NAME=notes\nBACKUP_PATHS=%s/snapshot:%s/app.db\n' "$data" "$data" > "$notes"
lacks "nor when the database is backed up too" "$copies" "$(python3 "$CHECK" "$srv")"
printf 'SERVICE_NAME=notes\nBACKUP_PATHS=%s\n' "$data" > "$notes"
lacks "nor when the whole folder is backed up" "$copies" "$(python3 "$CHECK" "$srv")"
cp "$srv/notes.saved" "$notes"

# Drop the exemption: the volume is reported, by app and name.
: > "$srv/backup/exempt-volumes.txt"
rc=0; out="$(python3 "$CHECK" "$srv")" || rc=$?
if [[ $rc -eq 0 ]]; then ok "an uncovered volume still exits 0"; else bad "an uncovered volume still exits 0 (got $rc)"; fi
has "an uncovered volume is warned about" "apps/demo declares the volume demo_data, and no backup service covers it" "$out"
lacks "the warning is not an annotation outside Actions" "::warning" "$out"
out="$(GITHUB_ACTIONS=true python3 "$CHECK" "$srv")"
has "in Actions the warning is also an annotation on the compose file" "::warning file=apps/demo/docker-compose.yml,title=Backup coverage::" "$out"

# A second volume in a covered app is not covered by the app's service alone
# when the service file can be read.
cat >> "$srv/apps/notes/docker-compose.yml" <<'EOF'
  notes_tmp:
EOF
out="$(python3 "$CHECK" "$srv")"
has "a volume the readable service does not name is warned about, even in a covered app" "the volume notes_tmp" "$out"

# Exemption lines: a reason is required, and a stale line is reported.
printf 'demo_data\nnotes_tmp scratch space\ngone_data the app was removed\n' > "$srv/backup/exempt-volumes.txt"
out="$(python3 "$CHECK" "$srv")"
has "an exemption without a reason is warned about" "exempts demo_data without a reason" "$out"
has "an exemption for a volume no app declares is warned about" "exempts gone_data, which no app declares" "$out"
lacks "an exemption with a reason silences the volume" "the volume notes_tmp" "$out"

# A SOPS server whose service files cannot be decrypted here (CI): volumes are
# matched by app name, and the output says so.
sops_srv="$TMP/sops"
cp -R "$srv" "$sops_srv"
rm -rf "$sops_srv/backup/services"
mkdir -p "$sops_srv/secrets/backup/services"
printf 'SERVICE_NAME=ENC[AES256_GCM,data:x,type:str]\nBACKUP_PATHS=ENC[AES256_GCM,data:y,type:str]\n' > "$sops_srv/secrets/backup/services/notes.env.sops"
printf '' > "$sops_srv/backup/exempt-volumes.txt"
out="$(BACKUP_COVERAGE_NO_DECRYPT=1 python3 "$CHECK" --report "$sops_srv")"
has "an unreadable SOPS service covers its app's volumes by name" "service notes (by app name" "$out"
has "the output says which files were matched by name" "could not be decrypted here (notes)" "$out"
has "an app with no service file is still warned about under SOPS" "the volume board_uploads" "$out"
lacks "a plaintext backup/services/ is ignored once secrets/backup/services/ holds files" "service board" "$out"

# A copy declared in backbar.yaml: its backup.plan (render-backbar-compose.py)
# supplies the paths for its backup service and exempts cache volumes.
plan_srv="$TMP/plan"
mkdir -p "$plan_srv/apps/audits" "$plan_srv/secrets/backup/services"
cat > "$plan_srv/apps/audits/docker-compose.yml" <<'EOF'
services:
  audits:
    image: example/audits
    volumes:
      - type: volume
        source: audits_app_data
        target: /data
      - type: volume
        source: audits_app_cache
        target: /cache
      - type: volume
        source: audits_app_thumbs
        target: /thumbs
  audits--db:
    image: postgres
    volumes:
      - type: volume
        source: audits_db_var_lib_postgresql_data
        target: /var/lib/postgresql/data
  audits--mongo:
    image: mongo
    volumes:
      - type: volume
        source: audits_mongo_data_db
        target: /data/db
volumes:
  audits_app_data: {}
  audits_app_cache: {}
  audits_app_thumbs: {}
  audits_db_var_lib_postgresql_data: {}
  audits_mongo_data_db: {}
EOF
cat > "$plan_srv/apps/audits/backup.plan" <<'EOF'
# Generated; do not edit.
SERVICE_NAME=audits
BACKUP_PATHS=/var/lib/docker/volumes/deploy_audits_app_data/_data
SQLITE_SNAPSHOT=true
BACKUP_EXCLUDE=
OPTIONAL=false
BACKUP_DUMPS=postgres:deploy-audits--db-1:postgres:audits
CACHE_VOLUMES=audits_app_cache:board_uploads
UNBACKED_VOLUMES=audits_app_thumbs:audits_mongo_data_db
EOF
printf 'backbar: 1\n' > "$plan_srv/apps/audits/backbar.yaml"
out="$(BACKUP_COVERAGE_NO_DECRYPT=1 python3 "$CHECK" --report "$plan_srv")"
has "a plan alone leaves its folder without a backup" "audits_app_data                    NOT BACKED UP" "$out"
has "a plan alone leaves its database without a backup" "audits_db_var_lib_postgresql_data  NOT BACKED UP" "$out"
lacks "the missing service warning already identifies the remedy" "no backup service covers it" "$out"
has "a plan's cache volume is exempt" "a cache, declared in backbar.yaml" "$out"
has "an unbacked volume is exempt, and reported as not backed up" "audits_app_thumbs                  exempt         not backed up by the platform, as backbar.yaml declares" "$out"
has "a volume whose method version 1 does not take is reported the same way" "audits_mongo_data_db               exempt         not backed up by the platform, as backbar.yaml declares" "$out"
has "a plan cannot exempt another app's volume" "lists the cache board_uploads, which is not audits's" "$out"
has "a plan without a service file is warned about" "warning: apps/audits/backup.plan says what to back up" "$out"
printf 'RESTIC_PASSWORD=ENC[AES256_GCM,data:x,type:str]\n' > "$plan_srv/secrets/backup/config.env.sops"
if out="$(BACKUP_COVERAGE_NO_DECRYPT=1 python3 "$CHECK" "$plan_srv")"; then
  bad "a plan without a service file fails on a server that keeps backups"
else
  has "a plan without a service file fails on a server that keeps backups" "error: apps/audits/backup.plan" "$out"
fi
# A readable service supplies the destination. The plan supplies the paths and dumps.
mkdir -p "$plan_srv/backup/services"
printf 'RESTIC_REPOSITORY=/tmp/example\n' > "$plan_srv/backup/services/audits.env"
out="$(python3 "$CHECK" --report "$plan_srv")"
has "a plan's folder covers its data volume" "audits_app_data                    covered        service audits (backup.plan) (path)" "$out"
has "a plan's dump covers the database's volume" "database dump of audits--db" "$out"
rm "$plan_srv/backup/services/audits.env"
printf 'RESTIC_REPOSITORY=ENC[AES256_GCM,data:x,type:str]\n' > "$plan_srv/secrets/backup/services/audits.env.sops"
sed -i.bak '/^CACHE_VOLUMES=/s/:board_uploads//' "$plan_srv/apps/audits/backup.plan"
out="$(BACKUP_COVERAGE_NO_DECRYPT=1 python3 "$CHECK" "$plan_srv")"
lacks "a plan with a service file draws no warning" "warning" "$out"
# A plan's path into another app's volume covers nothing.
other_srv="$TMP/plan-other"
cp -R "$plan_srv" "$other_srv"
rm -rf "$other_srv/secrets"
sed -i.bak 's#^BACKUP_PATHS=.*#BACKUP_PATHS=/var/lib/docker/volumes/deploy_board_uploads/_data#' "$other_srv/apps/audits/backup.plan"
out="$(BACKUP_COVERAGE_NO_DECRYPT=1 python3 "$CHECK" --report "$other_srv")"
has "a plan's path into another app's volume covers nothing" "audits_app_data                    NOT BACKED UP" "$out"
# A plan beside no backbar.yaml is not read, as vps-secrets-render does not read it.
rm "$other_srv/apps/audits/backbar.yaml"
out="$(BACKUP_COVERAGE_NO_DECRYPT=1 python3 "$CHECK" --report "$other_srv")"
lacks "a plan beside no backbar.yaml is not read" "(backup.plan)" "$out"

# check-server-files.sh carries the warnings and still passes.
cs="$TMP/cs"
mkdir -p "$cs/scaffold/scripts"
cp -R "$REPO/server-files" "$cs/scaffold/server-files"
cp -R "$REPO/scripts/server" "$cs/scaffold/scripts/server"
mkdir -p "$cs/scaffold/docker" "$cs/scaffold/spec"
cp "$REPO"/docker/*.* "$cs/scaffold/docker/"
cp -R "$REPO/spec/backbar-yaml" "$cs/scaffold/spec/backbar-yaml"
git -C "$cs/scaffold" init -q
git -C "$cs/scaffold" -c user.name=t -c user.email=t@example.invalid add -A
git -C "$cs/scaffold" -c user.name=t -c user.email=t@example.invalid commit -q -m scaffold
git -C "$cs" init -q
git -C "$cs" add scaffold 2>/dev/null
cp -R "$srv/apps" "$cs/apps"
cp "$srv/docker-compose.yml" "$cs/docker-compose.yml"
SERVER_ROOT="$cs" bash "$cs/scaffold/scripts/server/check-server-files.sh" --fix >/dev/null
if out="$(SERVER_ROOT="$cs" bash "$cs/scaffold/scripts/server/check-server-files.sh" 2>&1)"; then
  ok "check-server-files passes with uncovered volumes"
  has "check-server-files shows the coverage warnings" "warning: apps/demo declares the volume demo_data" "$out"
else
  bad "check-server-files passes with uncovered volumes"; echo "$out"
fi

if (( fails )); then echo "$fails test(s) failed"; exit 1; fi
echo "all backup-coverage tests passed"
