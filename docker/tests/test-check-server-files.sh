#!/usr/bin/env bash
# Tests for scripts/server/check-server-files.sh's Renovate checks, its
# retired backup-mail warning, the gateway key set an app's mount needs, and check-renovate-config.py, against a throwaway server repo whose scaffold is
# a git copy of this checkout's server-files and scripts.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TMP="$(mktemp -d)"
actions_pid=""
trap '[[ -z "$actions_pid" ]] || kill "$actions_pid"; rm -rf "$TMP"' EXIT
fails=0
ok() { echo "ok   $*"; }
bad() { echo "FAIL $*"; fails=$((fails + 1)); }
# expect_pass LABEL CMD...: the command must succeed.
expect_pass() { local label="$1"; shift; if "$@" >/dev/null 2>&1; then ok "$label"; else bad "$label"; fi; }

# Machine's fixed address goes to a local repository, which the gitlink
# cases below fill; until then a fetch from it fails, as offline.
export GIT_CONFIG_GLOBAL="$TMP/gitconfig"
git config --file "$GIT_CONFIG_GLOBAL" url."$TMP/machine.git".insteadOf https://github.com/backbar-dev/machine.git
git config --file "$GIT_CONFIG_GLOBAL" protocol.file.allow always
# GitHub's release records come from files here.
mkdir -p "$TMP/releases"
export MACHINE_RELEASE_API="file://$TMP/releases/"
# Its records of the Release workflow's runs depend on the query, so they come
# from a server: runs-COMMIT and jobs in this folder.
mkdir "$TMP/actions"
python3 -I - "$TMP/actions" <<'PY' &
import http.server, os, sys, urllib.parse
class API(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        commit = urllib.parse.parse_qs(url.query).get("head_sha", [""])[0]
        name = {"/workflows/release.yml/runs": f"runs-{commit}", "/runs/1/jobs": "jobs"}.get(url.path, "none")
        path = os.path.join(sys.argv[1], name)
        self.send_response(200 if os.path.exists(path) else 404); self.end_headers()
        if os.path.exists(path): self.wfile.write(open(path, "rb").read())
server = http.server.HTTPServer(("127.0.0.1", 0), API)
with open(sys.argv[1] + "/port.new", "w") as f: f.write(str(server.server_port))
os.rename(sys.argv[1] + "/port.new", sys.argv[1] + "/port")
server.serve_forever()
PY
actions_pid=$!; disown
for _ in $(seq 100); do [[ -s "$TMP/actions/port" ]] && break; sleep 0.1; done
MACHINE_ACTIONS_API="http://127.0.0.1:$(cat "$TMP/actions/port")/"
export MACHINE_ACTIONS_API
# release TAG COMMIT [JSON overrides]: the record GitHub would return.
release() {
  local extra="${3:-}"
  [[ -n "$extra" ]] || extra='{}'
  python3 -I - "$1" "$2" "$extra" > "$TMP/releases/$1" <<'PY'
import json, sys
tag, commit, extra = sys.argv[1:4]
record = {"tag_name": tag, "target_commitish": commit, "draft": False, "prerelease": False, "immutable": True,
          "published_at": "2026-01-01T00:00:00Z",
          "author": {"login": "github-actions[bot]", "id": 41898282, "type": "Bot"}}
record.update(json.loads(extra))
print(json.dumps(record))
PY
  ran workflow_run "$2"
}
# ran EVENT COMMIT: GitHub's record of the Release workflow's run for COMMIT.
ran() {
  printf '{"total_count": 1, "workflow_runs": [{"id": 1, "path": ".github/workflows/release.yml", "head_sha": "%s", "head_branch": "main", "event": "%s", "conclusion": "success"}]}' \
    "$2" "$1" > "$TMP/actions/runs-$2"
  printf '{"total_count": 1, "jobs": [{"name": "Tag a release", "steps": [{"name": "Create the release", "conclusion": "success"}]}]}' \
    > "$TMP/actions/jobs"
}

srv="$TMP/server"
mkdir -p "$srv/scaffold/scripts" "$srv/scaffold/docker"
cp "$REPO/docker/compose_tool.py" "$srv/scaffold/docker/"  # new-server reads it
cp -R "$REPO/server-files" "$srv/scaffold/server-files"
cp -R "$REPO/scripts/server" "$srv/scaffold/scripts/server"
cp -R "$REPO/renovate" "$srv/scaffold/renovate"
git -C "$srv/scaffold" init -q
git -C "$srv/scaffold" -c user.name=t -c user.email=t@example.invalid add -A
git -C "$srv/scaffold" -c user.name=t -c user.email=t@example.invalid commit -q -m scaffold
# The scaffold sits at a release, and "Machine" is a bare copy of it.
git -C "$srv/scaffold" tag v2026.12.09.7
# Local hardlink clones can race a repack started by the fixture commit.
git clone -q --no-local --bare "$srv/scaffold" "$TMP/machine.git"
git -C "$srv" init -q
git -C "$srv" add scaffold 2>/dev/null
run() { SERVER_ROOT="$srv" bash "$srv/scaffold/scripts/server/check-server-files.sh" "$@"; }
run --fix >/dev/null
expect_pass "a freshly fixed server repo passes" run
# A new server starts with outbound access enforced; --fix never rewrites an
# existing settings file, so a server set up earlier keeps its own choice.
if grep -qx 'egress_enforced: true' "$srv/.scaffold-server.yml"; then ok "a new server is seeded with egress_enforced: true"
else bad "a new server is seeded with egress_enforced: true"; fi
cp "$srv/.scaffold-server.yml" "$srv/seed.bak"
printf 'gateway_chain: false\n' >"$srv/.scaffold-server.yml"
run --fix >/dev/null 2>&1 || true
if ! grep -q egress_enforced "$srv/.scaffold-server.yml"; then ok "an existing settings file is left as it is"
else bad "an existing settings file is left as it is"; fi
cp "$srv/seed.bak" "$srv/.scaffold-server.yml"; rm -f "$srv/seed.bak"

# The workflows Renovate must leave alone (exact copies that run actions) and
# the ones that name the scaffold commit, which Renovate moves with the bump.
managed_with_actions() {
  awk '$1 == "exact" && $2 ~ /^\.github\/workflows\// {print $2}' "$REPO/server-files/MANIFEST" |
    while read -r p; do if grep -qE '^[[:space:]]*-?[[:space:]]*uses:' "$REPO/server-files/$p"; then echo "$p"; fi; done
}
preset_line='"extends": ["github>backbar-dev/machine//renovate/server.json5#v2026.12.09.7"],'

# A server that extends the shared preset passes: the preset holds the
# ignorePaths and the manager that moves the scaffold commit.
printf '{\n  %s\n}\n' "$preset_line" > "$srv/renovate.json5"
if out="$(run 2>&1)"; then ok "a server that extends the shared preset passes"; else bad "a server that extends the shared preset passes"; echo "$out"; fi

# The move bridge allows exactly the two Interlock sources, still pinned.
cp "$srv/.scaffold-server.yml" "$srv/gateway-config.bak"
for gateway_repo in uppertoe/vps-scaffold-auth backbar-dev/interlock; do
  printf 'gateway_chain: false\ngateway_repo: %s\ngateway_ref: %040d\n' "$gateway_repo" 1 > "$srv/.scaffold-server.yml"
  expect_pass "gateway source $gateway_repo with an exact commit passes" run
done
printf 'gateway_repo: example/interlock\n' > "$srv/.scaffold-server.yml"
if out="$(run 2>&1)"; then bad "an unrelated gateway source passed"
elif grep -qF 'gateway_repo must name' <<<"$out"; then ok "an unrelated gateway source is refused"
else bad "gateway source refusal was not reported"; fi
printf 'gateway_repo: backbar-dev/interlock\ngateway_ref: main\n' > "$srv/.scaffold-server.yml"
if out="$(run 2>&1)"; then bad "a moving gateway ref passed"
elif grep -qF 'gateway_ref must be a 40-character commit hash' <<<"$out"; then ok "the new gateway source still needs an exact ref"
else bad "gateway ref refusal was not reported"; fi
mv "$srv/gateway-config.bak" "$srv/.scaffold-server.yml"

# The digest-age lesson is judged by the checker alone, on a config of its own
# that does not extend the preset (the preset itself sets timestamp-optional).
# mkcfg EXTRA_JSON writes it, with the extra top-level settings added.
chk() { python3 -I "$REPO/scripts/server/check-renovate-config.py" "$srv/renovate.json5"; }
mkcfg() {
  python3 -I - "$REPO" "$1" "$(managed_with_actions | paste -sd, -)" > "$srv/renovate.json5" <<'PY'
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("crc", sys.argv[1] + "/scripts/server/check-renovate-config.py")
crc = importlib.util.module_from_spec(spec); spec.loader.exec_module(crc)
preset = json.loads(crc.strip_json5(open(sys.argv[1] + "/renovate/server.json5").read()))
cfg = {"ignorePaths": [p for p in sys.argv[3].split(",") if p]}
cfg.update(json.loads(sys.argv[2]))
print(json.dumps(cfg, indent=1))
PY
}

# minimumReleaseAge on a digest rule fails, unless timestamp-optional.
mkcfg '{"packageRules": [{"description": "digests", "matchUpdateTypes": ["digest", "pinDigest"], "minimumReleaseAge": "3 days"}]}'
if out="$(chk 2>&1)"; then bad "minimumReleaseAge on a digest rule fails"
elif grep -q "minimumReleaseAge \"3 days\"" <<<"$out"; then ok "minimumReleaseAge on a digest rule fails"
else bad "the failure names the rule"; echo "$out"; fi
mkcfg '{"minimumReleaseAgeBehaviour": "timestamp-optional", "packageRules": [{"description": "digests", "matchUpdateTypes": ["digest", "pinDigest"], "minimumReleaseAge": "3 days"}]}'
expect_pass "timestamp-optional allows an age on digest rules" chk
mkcfg '{"packageRules": [{"description": "digests", "matchUpdateTypes": ["digest", "pinDigest"], "minimumReleaseAgeBehaviour": "timestamp-required", "minimumReleaseAge": "3 days"}]}'
expect_pass "a digest rule that asks for a timestamp itself may have an age" chk

# "0 days" on a digest rule is not an age requirement.
mkcfg '{"packageRules": [{"matchUpdateTypes": ["digest"], "minimumReleaseAge": "0 days"}]}'
expect_pass "\"0 days\" on a digest rule passes" chk

# A config that does not parse fails with a message, not a traceback.
printf '{ "ignorePaths": [ \n' > "$srv/renovate.json5"
if out="$(run 2>&1)"; then bad "an unparseable config fails"
elif grep -q "could not be read as JSON5" <<<"$out" && ! grep -q Traceback <<<"$out"; then ok "an unparseable config fails with a message"
else bad "an unparseable config fails with a message"; echo "$out"; fi

# .scaffold-server.yml's first_party_owners: owner names only.
rm -f "$srv/renovate.json5"
cp "$srv/.scaffold-server.yml" "$srv/cfg.bak"
printf 'first_party_owners: example-org other-org\n' >> "$srv/.scaffold-server.yml"
expect_pass "first_party_owners accepts owner names separated by spaces" run
cp "$srv/cfg.bak" "$srv/.scaffold-server.yml"
printf 'first_party_owners: example-org/app\n' >> "$srv/.scaffold-server.yml"
if out="$(run 2>&1)"; then bad "first_party_owners refuses an image path"
elif grep -q "not a GitHub owner name" <<<"$out"; then ok "first_party_owners refuses an image path"
else bad "first_party_owners refuses an image path"; echo "$out"; fi
cp "$srv/cfg.bak" "$srv/.scaffold-server.yml"

# A backup set that still names ALERT_EMAIL or an SMTP_ key is warned about,
# by key name only, and the check still passes. The values stand in for SOPS
# ciphertext and must never be printed.
mkdir -p "$srv/secrets/backup"
cat > "$srv/secrets/backup/config.env.sops" <<'EOF'
AWS_ACCESS_KEY_ID=ENC[AES256_GCM,data:aaaa,type:str]
ALERT_EMAIL=ENC[AES256_GCM,data:alertcipher,type:str]
SMTP_HOST=ENC[AES256_GCM,data:hostcipher,type:str]
SMTP_PASSWORD=ENC[AES256_GCM,data:passwordcipher,type:str]
sops_version=3.9.0
EOF
if ! out="$(run 2>&1)"; then bad "retired backup mail keys warn without failing"; echo "$out"
elif ! grep -q "warning: secrets/backup/config.env.sops still sets ALERT_EMAIL SMTP_HOST SMTP_PASSWORD\." <<<"$out"; then
  bad "the warning names each retired key"; echo "$out"
elif grep -qE "cipher|ENC\[" <<<"$out"; then bad "the warning prints no value"; echo "$out"
elif grep "still sets" <<<"$out" | grep -q "AWS_ACCESS_KEY_ID"; then bad "the warning names only the retired keys"; echo "$out"
else ok "retired backup mail keys are named in a warning, without values, and the check passes"; fi

# A backup set without them, and one that only mentions them in a comment
# or a longer name, is not warned about.
cat > "$srv/secrets/backup/config.env.sops" <<'EOF'
AWS_ACCESS_KEY_ID=ENC[AES256_GCM,data:aaaa,type:str]
#ENC[AES256_GCM,data:commentcipher,type:str]
NOT_SMTP_HOST=ENC[AES256_GCM,data:bbbb,type:str]
EOF
if out="$(run 2>&1)" && ! grep -q "warning: secrets/backup" <<<"$out"; then ok "a backup set without the retired keys is not warned about"
else bad "a backup set without the retired keys is not warned about"; echo "$out"; fi
rm -rf "$srv/secrets"

# An app that verifies the gateway's signed identity is mounted the gateway's
# signing-keys.pub by the rendered networks.yml. Without the file, the check
# fails and names the gateway and the fix; an empty key set fails too; with
# a key line it passes.
mkdir -p "$srv/.generated/caddy" "$srv/apps/auth-quizbot"
cat > "$srv/.generated/caddy/networks.yml" <<'EOF'
services:
  caddy:
    networks:
      - quizbot_proxy
  quizbot:
    networks:
      - quizbot_proxy
    volumes:
      - type: bind
        source: ../../apps/auth-quizbot/signing-keys.pub
        target: /etc/vps-auth/signing-keys.pub
        read_only: true
        bind:
          create_host_path: false
networks:
  quizbot_proxy: {}
EOF
if out="$(run 2>&1)"; then bad "a missing gateway key set fails"
elif grep -qF "missing: apps/auth-quizbot/signing-keys.pub. apps/quizbot verifies the signed identity of the gateway apps/auth-quizbot" <<<"$out" \
     && grep -qF "does not write a gateway's key set" <<<"$out"; then ok "a missing gateway key set fails, naming the app, the gateway and the fix"
else bad "a missing gateway key set fails, naming the app, the gateway and the fix"; echo "$out"; fi
printf '# no key yet\n\n' > "$srv/apps/auth-quizbot/signing-keys.pub"
if out="$(run 2>&1)"; then bad "an empty gateway key set fails"
elif grep -qF "empty: apps/auth-quizbot/signing-keys.pub lists no key" <<<"$out"; then ok "an empty gateway key set fails"
else bad "an empty gateway key set fails"; echo "$out"; fi
printf '# the gateway key\nkid1 AAAA\n' > "$srv/apps/auth-quizbot/signing-keys.pub"
expect_pass "a gateway key set with a key line passes" run
rm -rf "$srv/.generated" "$srv/apps"

# The workflow callers name the scaffold repository in the server's
# .gitmodules, in each URL form the release tree accepts, and the scaffold's
# home when .gitmodules names no GitHub repository.
commit="$(git -C "$srv/scaffold" rev-parse HEAD)"
caller="$srv/.github/workflows/ci.yml"
if grep -qF "uses: backbar-dev/machine/.github/workflows/server-ci.yml@$commit" "$caller"; then
  ok "without a GitHub URL in .gitmodules, the callers name the scaffold's home"
else bad "without a GitHub URL in .gitmodules, the callers name the scaffold's home"; grep uses: "$caller"; fi
# Exercise legacy callers explicitly; the absent-URL check above uses the seed's home.
printf '[submodule "scaffold"]\n\tpath = scaffold\n\turl = https://github.com/uppertoe/vps-base-template.git\n' > "$srv/.gitmodules"
run --fix >/dev/null
if grep -qF "uses: uppertoe/vps-base-template/.github/workflows/server-ci.yml@$commit" "$caller"; then
  ok "an explicit old URL renders old callers before the move"
else bad "an explicit old URL renders old callers before the move"; fi
for url in https://github.com/backbar-dev/machine.git git@github.com:backbar-dev/machine.git \
           ssh://git@github.com/backbar-dev/machine https://github.com/backbar-dev/machine; do
  printf '[submodule "scaffold"]\n\tpath = scaffold\n\turl = %s\n' "$url" > "$srv/.gitmodules"
  if out="$(run 2>&1)"; then bad "a caller naming the old owner is drift once .gitmodules names another ($url)"
  elif grep -qF "differs: .github/workflows/ci.yml (it does not name backbar-dev/machine" <<<"$out"; then
    ok "a caller naming the old owner is drift, with the reason ($url)"
  else bad "a caller naming the old owner is drift, with the reason ($url)"; echo "$out"; fi
  run --fix >/dev/null
  if grep -qF "uses: backbar-dev/machine/.github/workflows/server-ci.yml@$commit" "$caller" \
     && ! grep -rqF "uppertoe/vps-base-template" "$srv/.github/workflows"; then
    expect_pass "--fix names the .gitmodules repository in every caller, and the check then passes ($url)" run
  else bad "--fix names the .gitmodules repository in every caller ($url)"; grep -r uses: "$srv/.github/workflows"; fi
  printf '[submodule "scaffold"]\n\tpath = scaffold\n\turl = git@github.com:uppertoe/vps-base-template.git\n' > "$srv/.gitmodules"
  run --fix >/dev/null
done
if grep -qF "uses: uppertoe/vps-base-template/.github/workflows/server-ci.yml@$commit" "$caller"; then
  expect_pass "moving .gitmodules back renders the old owner again, and the check passes" run
else bad "moving .gitmodules back renders the old owner again"; fi
rm -f "$srv/.gitmodules"; run --fix >/dev/null
# The handover check: a server without vault.yaml is warned and passes; an
# app secret that no declaration accounts for is a warning; a credential's
# value in accounts.yaml fails, and the value is never printed.
if out="$(run 2>&1)" && grep -qF "warning: no-vault-file" <<<"$out"; then ok "a server without vault.yaml is warned and passes"
else bad "a server without vault.yaml is warned and passes"; echo "$out"; fi
mkdir -p "$srv/secrets/apps/demo" "$srv/apps/demo"
printf 'API_TOKEN=ENC[AES256_GCM,data:x]\nsops_version=3.9.0\n' > "$srv/secrets/apps/demo/.env.sops"
if out="$(run 2>&1)" && grep -qF "warning: undeclared-secret: secrets/apps/demo/.env.sops sets API_TOKEN" <<<"$out"; then
  ok "an undeclared app secret is a warning and the check passes"
else bad "an undeclared app secret is a warning and the check passes"; echo "$out"; fi
fake_key="ghp_$(printf 'a%.0s' {1..36})"
printf '%s\n' 'accounts:' '  - provider: Example' '    purpose: A test' '    settings: [API_TOKEN]' \
  '    owner: organisation' '    paid_by: free' '    vault: Backbar - Example' "    notes: $fake_key" \
  > "$srv/apps/demo/accounts.yaml"
if out="$(run 2>&1)"; then bad "a credential in accounts.yaml fails"
elif grep -qF "handover: apps/demo/accounts.yaml.accounts[0].notes looks like a GitHub token" <<<"$out" && ! grep -qF "$fake_key" <<<"$out"; then
  ok "a credential in accounts.yaml fails, without printing it"
else bad "a credential in accounts.yaml fails, without printing it"; echo "$out"; fi
rm -rf "$srv/apps" "$srv/secrets"

# The app declaration settings are exact booleans, as the others are.
if grep -q '^declarations_enforced: false$' "$srv/.scaffold-server.yml" && grep -q '^image_signing_enforced: false$' "$srv/.scaffold-server.yml"; then
  ok "the seeded settings carry the declaration switches, off"
else bad "the seeded settings carry the declaration switches, off"; fi
sed -i.bak 's/^declarations_enforced: false$/declarations_enforced: yes/' "$srv/.scaffold-server.yml"
if out="$(run 2>&1)"; then bad "declarations_enforced refuses a value other than true or false"
elif grep -q "'declarations_enforced' must be exactly true or false" <<<"$out"; then ok "declarations_enforced refuses a value other than true or false"
else bad "declarations_enforced refuses a value other than true or false"; echo "$out"; fi
cp "$srv/cfg.bak" "$srv/.scaffold-server.yml"

# A scaffold-data or scaffold-egress marker the declaration check cannot read
# fails the check, naming the file and line; a well-formed one passes.
mkdir -p "$srv/apps/notes"
printf 'services:\n  notes:\n    image: ghcr.io/example-org/notes@sha256:%s\n' "$(printf 'a%.0s' $(seq 64))" > "$srv/apps/notes/docker-compose.yml"
printf '# scaffold-data: personal -- notes about rosters\n# scaffold-egress: api.example.org -- lookups\n' > "$srv/apps/notes/notes.caddy"
expect_pass "well-formed scaffold-data and scaffold-egress markers pass" run
printf '# scaffold-data: secret -- no\n' > "$srv/apps/notes/notes.caddy"
if out="$(run 2>&1)"; then bad "a malformed scaffold-data marker fails"
elif grep -q "apps/notes/notes.caddy:1" <<<"$out"; then ok "a malformed scaffold-data marker fails, naming the line"
else bad "a malformed scaffold-data marker fails, naming the line"; echo "$out"; fi
rm -rf "$srv/apps"

# The workflows the scaffold retired (the private-repo image scan, the weekly
# digest check and the quarterly reminder) leave a server on its next sync.
mkdir -p "$srv/.github/workflows"
for w in container-security digest-freshness maintenance-day; do printf 'name: x\n' > "$srv/.github/workflows/$w.yml"; done
out="$(run 2>&1 || true)"
for w in container-security digest-freshness maintenance-day; do
  if grep -qF "retired: .github/workflows/$w.yml" <<<"$out"; then ok "a server still carrying $w.yml is told it is retired"
  else bad "a server still carrying $w.yml is told it is retired"; echo "$out"; fi
done
run --fix >/dev/null 2>&1 || true
for w in container-security digest-freshness maintenance-day; do
  if [[ ! -e "$srv/.github/workflows/$w.yml" ]]; then ok "--fix removes the retired $w.yml"; else bad "--fix removes the retired $w.yml"; fi
done

# A config that does not extend the preset is refused for the callers, whatever else it holds.
mkcfg '{}'
if out="$(run 2>&1)"; then bad "a config that does not extend the preset is refused"
elif grep -qF "does not extend the shared preset" <<<"$out"; then ok "a config that does not extend the preset is refused"
else bad "a config that does not extend the preset is refused"; echo "$out"; fi

# The scaffold update. Renovate moves only the release tag on the preset, and
# the post-upgrade --fix moves the scaffold to exactly that tag's commit, then
# writes the callers from the new checkout. CI then holds the gitlink to the
# tag's commit. "Machine" here is a bare copy of the fixture scaffold.
g() { git -c user.name=t -c user.email=t@example.invalid -c commit.gpgsign=false -c tag.gpgsign=false "$@"; }
printf '{\n  %s\n}\n' "$preset_line" > "$srv/renovate.json5"
run --fix >/dev/null 2>&1 || true
expect_pass "a server whose scaffold is at its preset tag passes" run
oldcommit="$(git -C "$srv/scaffold" rev-parse HEAD)"
up="$TMP/machine-work"; git clone -q --no-local "$TMP/machine.git" "$up"
printf 'a change in the next scaffold release\n' > "$up/server-files/NEWS"
g -C "$up" add -A; g -C "$up" commit -q -m "next release"; g -C "$up" tag v2026.12.20
printf 'between releases\n' > "$up/server-files/NEWS"
g -C "$up" commit -qam "after the release"
g -C "$up" push -q origin HEAD:main --tags
newcommit="$(git -C "$up" rev-parse "v2026.12.20^{commit}")"
release v2026.12.20 "$newcommit"
sed -i.bak 's/#v2026\.12\.09\.7/#v2026.12.20/' "$srv/renovate.json5"
if out="$(run 2>&1)"; then bad "a preset tag ahead of the scaffold gitlink is drift"
elif grep -qF "but the preset tag v2026.12.20 names $newcommit" <<<"$out"; then ok "a preset tag ahead of the scaffold gitlink is drift"
else bad "a preset tag ahead of the scaffold gitlink is drift"; echo "$out"; fi
# Only a stable, immutable release for exactly this commit, published by a
# workflow in Machine's repository, moves the scaffold; anything else leaves the
# gitlink where it is.
# refused_with LABEL WORDS: --fix refuses in one plain sentence and the gitlink stays.
refused_with() {
  if out="$(run --fix 2>&1)"; then bad "$1"
  elif grep -qF "check-server-files: refused: the release v2026.12.20 $2" <<<"$out" && ! grep -q Traceback <<<"$out" \
     && [[ "$(git -C "$srv/scaffold" rev-parse HEAD)" == "$oldcommit" ]]; then ok "$1"
  else bad "$1"; echo "$out"; fi
}
while IFS='|' read -r bad_record why; do
  release v2026.12.20 "$newcommit" "$bad_record"
  refused_with "a release that is not the workflow's own is refused, naming the rule ($bad_record)" "is not eligible: it $why"
done <<'EOF'
{"author": {"login": "person", "id": 42, "type": "User"}}|was not published by a workflow in Machine's repository
{"author": null}|was not published by a workflow in Machine's repository
{"author": {"login": "github-actions[bot]", "id": 41898282.0, "type": "Bot"}}|was not published by a workflow in Machine's repository
{"prerelease": true}|is a draft or a prerelease
{"immutable": false}|is not immutable
{"draft": true}|is a draft or a prerelease
{"target_commitish": "main"}|was not published for this commit
{"tag_name": "v2026.12.19"}|was not published for this commit
{"published_at": null}|has no publication time
EOF
release v2026.12.20 "$newcommit" "{\"published_at\": \"$(date -u +%Y-%m-%dT%H:%M:%SZ)\"}"
refused_with "a recent release is refused, naming the wait" "is not eligible yet: it is less than 3 days old"
release v2026.12.20 "$newcommit" "{\"published_at\": \"$(python3 -c 'import datetime as d; print((d.datetime.now(d.timezone.utc) - d.timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%SZ"))')\"}"
ran push "$newcommit"
refused_with "a release that the Release workflow on main did not publish is refused" "is not eligible: GitHub has no record that the Release workflow on Machine's main released this commit"
release v2026.12.20 "$newcommit" '{"published_at": "2026-01-01T00:00:00Z"}'; ran push "$newcommit"
refused_with "a release whose record GitHub has deleted is refused as unchecked" "could not be checked with GitHub: GitHub keeps this record for 90 days, and this release is about that old or older"
# A release that could not be read says so, and is never called ineligible.
rm -f "$TMP/releases/v2026.12.20"
refused_with "a release record that cannot be read is refused as unchecked" "could not be checked with GitHub: "
echo "<html>" > "$TMP/releases/v2026.12.20"
refused_with "a reply that is not JSON is refused as unchecked" "could not be checked with GitHub: its reply was not JSON"
release v2026.12.20 "$newcommit" '{"published_at": "9999-12-31T00:00:00Z"}'
refused_with "a publication time that cannot be used is refused as unchecked" "could not be checked with GitHub: its publication time"
echo '["a"]' > "$TMP/releases/v2026.12.20"
refused_with "a reply that is not a release is refused as unchecked" "could not be checked with GitHub: its reply was not a release record"
release v2026.12.20 "$newcommit"
if out="$(run --fix 2>&1)" && grep -qF "moved the scaffold to v2026.12.20" <<<"$out" \
   && [[ "$(git -C "$srv/scaffold" rev-parse HEAD)" == "$newcommit" ]] \
   && grep -qF "server-ci.yml@$newcommit" "$srv/.github/workflows/ci.yml" \
   && grep -qF "#v2026.12.20" "$srv/renovate.json5"; then
  ok "--fix moves the gitlink to exactly the tag's commit and writes the callers from it"
else bad "--fix moves the gitlink to exactly the tag's commit and writes the callers from it"; echo "$out"; fi
expect_pass "after the move the check passes" run
# A gitlink ahead of the tag passes with a warning on Machine's main, and fails off it.
git -C "$srv/scaffold" fetch -q "$TMP/machine.git" main && git -C "$srv/scaffold" checkout -q --detach FETCH_HEAD
run --fix >/dev/null 2>&1 || true
if out="$(run 2>&1)" && grep -qF "ahead of the preset tag v2026.12.20" <<<"$out"; then ok "a gitlink ahead of the tag on Machine's main is a warning"
else bad "a gitlink ahead of the tag on Machine's main is a warning"; echo "$out"; fi
g -C "$srv/scaffold" commit -q --allow-empty -m "not on main"
run --fix >/dev/null 2>&1 || true
if out="$(run 2>&1)"; then bad "a gitlink ahead of the tag and off Machine's main is drift"
elif grep -qF "names $newcommit" <<<"$out"; then ok "a gitlink ahead of the tag and off Machine's main is drift"
else bad "a gitlink ahead of the tag and off Machine's main is drift"; echo "$out"; fi
git -C "$srv/scaffold" checkout -q --detach "$newcommit"
run --fix >/dev/null 2>&1 || true
expect_pass "back at the release, the check passes" run
# A newer release on main that a person made by hand is not eligible: the
# scaffold, the callers and the preset stay at the eligible release.
g -C "$up" checkout -q main; printf 'manual\n' > "$up/manual"; g -C "$up" add manual; g -C "$up" commit -qm manual
g -C "$up" tag v2026.12.22; g -C "$up" push -q origin HEAD:main v2026.12.22
release v2026.12.22 "$(git -C "$up" rev-parse HEAD)" '{"author": {"login": "person", "id": 42, "type": "User"}}'
sed -i.bak 's/#v2026\.12\.20/#v2026.12.22/' "$srv/renovate.json5"
if out="$(run --fix 2>&1)"; then bad "a newer manual release is refused"
elif [[ "$(git -C "$srv/scaffold" rev-parse HEAD)" == "$newcommit" ]] && grep -qF "server-ci.yml@$newcommit" "$srv/.github/workflows/ci.yml"; then
  ok "a newer manual release is refused, and every pin stays at the eligible release"
else bad "a newer manual release is refused, and every pin stays at the eligible release"; echo "$out"; fi
sed -i.bak 's/#v2026\.12\.22/#v2026.12.20/' "$srv/renovate.json5"
# A tag that is not on Machine's main, or behind the gitlink's line, is refused.
g -C "$up" checkout -q -b side "$oldcommit"; printf 'side\n' > "$up/side"; g -C "$up" add side; g -C "$up" commit -qm side
g -C "$up" tag v2026.12.21; g -C "$up" push -q origin v2026.12.21
release v2026.12.21 "$(git -C "$up" rev-parse HEAD)"
sed -i.bak 's/#v2026\.12\.20/#v2026.12.21/' "$srv/renovate.json5"
if out="$(run --fix 2>&1)"; then bad "a tag off Machine's main is refused"
elif grep -qF "is not on Machine's main" <<<"$out" && [[ "$(git -C "$srv/scaffold" rev-parse HEAD)" == "$newcommit" ]]; then
  ok "a tag off Machine's main is refused, and the gitlink stays"
else bad "a tag off Machine's main is refused, and the gitlink stays"; echo "$out"; fi
sed -i.bak 's/#v2026\.12\.21/#v2026.12.20/' "$srv/renovate.json5"; rm -f "$srv/renovate.json5.bak"
run --fix >/dev/null 2>&1 || true

# CI fails closed when the preset tag cannot be read.
sed -i.bak 's/#v2026\.12\.20/#v2026.12.31/' "$srv/renovate.json5"
if out="$(run 2>&1)"; then bad "a preset tag that cannot be read fails the check"
elif grep -qF "the preset tag v2026.12.31 could not be read" <<<"$out"; then ok "a preset tag that cannot be read fails the check"
else bad "a preset tag that cannot be read fails the check"; echo "$out"; fi
sed -i.bak 's/#v2026\.12\.31/#v2026.12.20/' "$srv/renovate.json5"; rm -f "$srv/renovate.json5.bak"

# The wait. A fresh release reaches the platform's demo server at once and a
# production server after 3 days, unless a note it adds says "Urgent: yes".
# The wait follows the Renovate config committed at HEAD, never the proposed
# one, and the mark only an upgrade note in Machine's own tree.
now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
fresh="{\"published_at\": \"$now\"}"
# cfg PRESET TAG: a server's Renovate config.
cfg() { printf '{\n  "extends": ["github>backbar-dev/machine//renovate/%s#%s"]\n}\n' "$1" "$2"; }
# commit_cfg TEXT: the config at HEAD; propose TEXT: the config in the update.
commit_cfg() { printf '%s\n' "$1" > "$srv/renovate.json5"; g -C "$srv" add renovate.json5; g -C "$srv" commit -q --allow-empty -m config
  git -C "$srv" update-ref refs/remotes/origin/main HEAD; }
propose() { printf '%s\n' "$1" > "$srv/renovate.json5"; }
# release_with TAG NOTE-LINES RECORD: a release on Machine's main that adds one upgrade note.
release_with() {
  local day="${1:1:4}-${1:6:2}-${1:9:2}"
  g -C "$up" checkout -q main; g -C "$up" pull -q origin main
  mkdir -p "$up/upgrading.d"
  printf '## %s — Release %s\n\nAuto-apply: yes\n%s' "$day" "$1" "$2" > "$up/upgrading.d/$day-release.md"
  g -C "$up" add -A; g -C "$up" commit -qm "$1"; g -C "$up" tag "$1"; g -C "$up" push -q origin HEAD:main "$1"
  release "$1" "$(git -C "$up" rev-parse HEAD)" "$3"
}
at() { [[ "$(git -C "$srv/scaffold" rev-parse HEAD)" == "$(git -C "$up" rev-parse "$1^{commit}")" ]]; }
release_with v2026.12.23 "" "$fresh"
commit_cfg "$(cfg server.json5 v2026.12.20)"; propose "$(cfg server.json5 v2026.12.23)"
if run --fix >/dev/null 2>&1 || ! at v2026.12.20; then bad "a production server refuses a fresh release"
else ok "a production server refuses a fresh release, and the gitlink stays"; fi
propose "$(cfg server-demo.json5 v2026.12.23)"
if run --fix >/dev/null 2>&1 || ! at v2026.12.20; then bad "a switch to the demo preset in the same change does not lift the wait"
else ok "a switch to the demo preset in the same change does not lift the wait"; fi
# Renovate reuses its own branch, so a commit there that switches the preset
# is not main's config either.
printf '%s\n' "$(cfg server-demo.json5 v2026.12.20)" > "$srv/renovate.json5"; g -C "$srv" commit -qam switch
propose "$(cfg server-demo.json5 v2026.12.23)"
if run --fix >/dev/null 2>&1 || ! at v2026.12.20; then bad "a switch committed on the update branch does not lift the wait"
else ok "a switch committed on the update branch does not lift the wait"; fi
commit_cfg "$(cfg server-demo.json5 v2026.12.20)"; propose "$(cfg server-demo.json5 v2026.12.23)"
if out="$(run --fix 2>&1)"; at v2026.12.23 && grep -qF "moved the scaffold to v2026.12.23" <<<"$out"; then
  ok "the demo server takes a fresh release"
else bad "the demo server takes a fresh release"; echo "$out"; fi
commit_cfg "$(cfg server.json5 v2026.12.23)"
release_with v2026.12.24 $'\nUrgent: yes\n' "$fresh"
propose "$(cfg server.json5 v2026.12.24)"
# If the release tags cannot be fetched, the urgent check is skipped.
mkdir -p "$TMP/nofetch"
# shellcheck disable=SC2016
printf '#!/usr/bin/env bash\nfor a in "$@"; do [[ "$a" == "+refs/tags/v*:refs/tags/v*" ]] && exit 1; done\nexec %q "$@"\n' "$(command -v git)" > "$TMP/nofetch/git"
chmod +x "$TMP/nofetch/git"
if PATH="$TMP/nofetch:$PATH" run --fix >/dev/null 2>&1 || ! at v2026.12.23; then bad "an urgent release waits when the release tags cannot be fetched"
else ok "an urgent release waits when the release tags cannot be fetched"; fi
if out="$(run --fix 2>&1)"; at v2026.12.24 && grep -qF "moved the scaffold to v2026.12.24" <<<"$out"; then
  ok "an urgent release reaches a production server at once"
else bad "an urgent release reaches a production server at once"; echo "$out"; fi
commit_cfg "$(cfg server.json5 v2026.12.24)"
release_with v2026.12.25 "" "{\"published_at\": \"$now\", \"body\": \"Auto-apply: yes\\nUrgent: yes\\n\"}"
propose "$(cfg server.json5 v2026.12.25)"
if run --fix >/dev/null 2>&1 || ! at v2026.12.24; then bad "an unmarked fresh release waits, whatever its release text says"
else ok "an unmarked fresh release waits, and a mark in the release text alone is ignored"; fi
# A server still behind the urgent release does not take a later, unmarked
# one at once, even when its scaffold lacks the urgent release's tag.
git -C "$srv/scaffold" checkout -q --detach v2026.12.23
git -C "$srv/scaffold" tag -d v2026.12.24 >/dev/null
if run --fix >/dev/null 2>&1 || ! at v2026.12.23; then bad "only the release's own note lifts the wait"
else ok "only the release's own note lifts the wait, not an urgent release before it"; fi
git -C "$srv/scaffold" checkout -q --detach v2026.12.24
commit_cfg "$(cfg server.json5 v2026.12.24)"$'\n// Urgent: yes'; propose "$(cfg server.json5 v2026.12.25)"
if run --fix >/dev/null 2>&1 || ! at v2026.12.24; then bad "a mark in the server's config is ignored"
else ok "a mark in the server's config is ignored"; fi
propose "$(cfg server.json5 v2026.12.24)"; run --fix >/dev/null 2>&1 || true

# The upgrade-note lint for the urgent mark: one exact line outside fenced code.
notes="$TMP/notes"; mkdir -p "$notes/upgrading.d"
for text in $'## x\n\nUrgent: yes\n' $'## x\n\n```\n  urgent: yes\n```\n' $'## x\n\nAuto-apply: yes\n'; do
  printf '%s' "$text" > "$notes/upgrading.d/2026-12-01-a.md"
  expect_pass "the urgent-note lint passes a well-formed note ($(head -c 40 <<<"${text//$'\n'/ }"))" \
    python3 -I "$REPO/scripts/server/urgent-note.py" check "$notes"
done
for text in $'## x\n\nurgent: yes\n' $'## x\n\n  Urgent: yes\n' $'## x\n\nUrgent: no\n' $'## x\n\nUrgent: yes\nUrgent: yes\n'; do
  printf '%s' "$text" > "$notes/upgrading.d/2026-12-01-a.md"
  if python3 -I "$REPO/scripts/server/urgent-note.py" check "$notes" >/dev/null 2>&1; then bad "the urgent-note lint fails a malformed mark (${text//$'\n'/ })"
  else ok "the urgent-note lint fails a malformed mark (${text//$'\n'/ })"; fi
done

# A fence must suppress a valid mark as well as a malformed one. Lint
# alone cannot distinguish a valid mark from an example.
if python3 -I - "$REPO/scripts/server/urgent-note.py" <<'PY'
import runpy, sys
urgent = runpy.run_path(sys.argv[1])["urgent"]
for start, end in [("````", "````"), ("~~~md", "~~~~"), ("  ```", " ```  ")]:
    example = f"{start}\n``` sample\nUrgent: yes\n{end}\n"
    assert urgent(example) is False, start
    assert urgent(example + "Urgent: yes\n") is True, start
    assert urgent(start + "\nUrgent: yes\n") is False, start
assert urgent("````\n```\nUrgent: yes\n```\n````") is False
PY
then ok "examples inside indented, tilde and long fences do not lift the wait"
else bad "an example in a fence changed the wait"; fi

# The .24 tag disappears from the source too. Even a successful fetch
# can then leave .23 as the closest tag before .25.
git -C "$srv/scaffold" checkout -q --detach v2026.12.23
git -C "$srv/scaffold" tag -d v2026.12.24 >/dev/null
g -C "$up" push -q origin :refs/tags/v2026.12.24
commit_cfg "$(cfg server.json5 v2026.12.23)"; propose "$(cfg server.json5 v2026.12.25)"
tip="$(git -C "$up" rev-parse v2026.12.25)"
for header in "" "Scaffold release at ${tip:0:12}, after v2026.12.24."; do
  release v2026.12.25 "$tip" "{\"published_at\":\"$now\",\"body\":\"$header\"}"
  if run --fix >/dev/null 2>&1 || ! at v2026.12.23; then bad "a missing release tag widened the urgent range"
  else ok "a missing release tag keeps the wait ($header)"; fi
done
# The same history with .24 never released. The publisher confirms the
# batch from .23 and the urgent mark is in that batch.
release v2026.12.25 "$tip" "{\"published_at\":\"$now\",\"body\":\"Scaffold release at ${tip:0:12}, after v2026.12.23.\\n\\nNotes\"}"
run --fix >/dev/null 2>&1 || true
if at v2026.12.25; then ok "a release covering two commits can ship an urgent fix"
else bad "a release covering two commits missed the urgent fix"; fi

# The preset tag in a server's Renovate config is found by the second manager.
if python3 -I - "$REPO" <<'PY'
import importlib.util, json, re, sys
spec = importlib.util.spec_from_file_location("crc", sys.argv[1] + "/scripts/server/check-renovate-config.py")
crc = importlib.util.module_from_spec(spec); spec.loader.exec_module(crc)
preset = json.loads(crc.strip_json5(open(sys.argv[1] + "/renovate/server.json5").read()))
mgr = next(m for m in preset["customManagers"] if m["datasourceTemplate"] == "github-releases")
line = '"extends": ["config:recommended", "github>backbar-dev/machine//renovate/server.json5#v2026.12.09.7"],'
m = re.search(mgr["matchStrings"][0].replace("(?<", "(?P<"), line)
assert m and m.group("depName") == "backbar-dev/machine" and m.group("currentValue") == "v2026.12.09.7"
assert any(re.search(p[1:-1], f) for p in mgr["managerFilePatterns"] for f in ("renovate.json5", ".github/renovate.json"))
ver = re.compile(mgr["versioningTemplate"][len("regex:"):].replace("(?<", "(?P<"))
assert ver.match("v2026.12.09.7") and ver.match("v2026.12.09")
PY
then ok "the preset's second manager finds the release tag on the extends line"
else bad "the preset's second manager finds the release tag on the extends line"; fi

# The verdict is the last thing printed, plain, and names the one command that
# repairs it; the handover summary line ("N apps, 0 accounts, ...") is printed
# before it and does not read as a warning.
printf 'stale\n' > "$srv/scripts/check-image-pins.sh"
out="$(run 2>&1 || true)"
last="$(printf '%s\n' "$out" | sed '/^$/d' | tail -1)"
verdict_line="$(printf '%s\n' "$out" | grep -n 'check-server-files: FAILED' | cut -d: -f1 | tail -1)"
summary_line="$(printf '%s\n' "$out" | grep -n 'apps, .* accounts, .* errors, .* findings' | cut -d: -f1 | tail -1)"
if [[ "$last" == "Run: bash scripts/check-server-files.sh --fix"* ]] && [[ -n "$verdict_line" && -n "$summary_line" ]] && (( verdict_line > summary_line )); then
  ok "the failure verdict comes after the handover summary, last, with the one repair command"
else bad "the failure verdict comes after the handover summary, last, with the one repair command"; echo "$out"; fi
if grep -q "warning: .*apps, .* accounts" <<<"$out"; then bad "the handover summary is not labelled a warning"; echo "$out"
else ok "the handover summary is not labelled a warning"; fi
run --fix >/dev/null 2>&1 || true
expect_pass "--fix repairs the shim the verdict named" run

# The scaffold's own Renovate config holds to the digest rule.
# SETTING-UP.md and new-server.example.yaml are printed by new-server: a copy
# that differs fails the check, and --fix prints it again.
python3 "$srv/scaffold/scripts/server/new-server" guide > "$srv/SETTING-UP.md"
expect_pass "a SETTING-UP.md that new-server printed passes" run
printf 'An extra line.\n' >> "$srv/SETTING-UP.md"
if out="$(run 2>&1)"; then bad "a SETTING-UP.md that differs from new-server guide passed"
elif [[ "$out" == *"differs: SETTING-UP.md"* ]]; then ok "a SETTING-UP.md that differs from new-server guide fails"
else bad "a differing SETTING-UP.md fails for its own reason: $out"; fi
run --fix >/dev/null 2>&1 || true
expect_pass "--fix prints SETTING-UP.md again" run
rm -f "$srv/SETTING-UP.md"

expect_pass "the scaffold's renovate.json5 passes" python3 "$REPO/scripts/server/check-renovate-config.py" "$REPO/renovate.json5"

(( fails == 0 )) || { echo "$fails failure(s)"; exit 1; }
echo "all check-server-files tests passed"
