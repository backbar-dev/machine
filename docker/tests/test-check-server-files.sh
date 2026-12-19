#!/usr/bin/env bash
# Tests for scripts/server/check-server-files.sh's Renovate checks, its
# retired backup-mail warning, the gateway key set an app's mount needs, and check-renovate-config.py, against a throwaway server repo whose scaffold is
# a git copy of this checkout's server-files and scripts.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
fails=0
ok() { echo "ok   $*"; }
bad() { echo "FAIL $*"; fails=$((fails + 1)); }
# expect_pass LABEL CMD...: the command must succeed.
expect_pass() { local label="$1"; shift; if "$@" >/dev/null 2>&1; then ok "$label"; else bad "$label"; fi; }

srv="$TMP/server"
mkdir -p "$srv/scaffold/scripts"
cp -R "$REPO/server-files" "$srv/scaffold/server-files"
cp -R "$REPO/scripts/server" "$srv/scaffold/scripts/server"
cp -R "$REPO/renovate" "$srv/scaffold/renovate"
git -C "$srv/scaffold" init -q
git -C "$srv/scaffold" -c user.name=t -c user.email=t@example.invalid add -A
git -C "$srv/scaffold" -c user.name=t -c user.email=t@example.invalid commit -q -m scaffold
git -C "$srv" init -q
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
ref_workflows() { awk '$1 == "ref" {print $2}' "$REPO/server-files/MANIFEST"; }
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

# A config that ignores the managed workflows but has no manager for the
# scaffold commit fails, naming the workflow and the preset.
{
  echo '{'
  echo '  // comment with a URL: https://docs.renovatebot.com/'
  echo '  "ignorePaths": ['
  managed_with_actions | sed 's/.*/    "&",/'
  echo '  ],'
  echo '  "packageRules": [ { "matchUpdateTypes": ["major"], "minimumReleaseAge": "7 days" }, ],'
  echo '}'
} > "$srv/renovate.json5"
first_ref="$(ref_workflows | sed -n 1p)"
if out="$(run 2>&1)"; then bad "a config with no manager for the scaffold commit fails"
elif grep -qF "nothing moves the scaffold commit in \"$first_ref\"" <<<"$out"; then ok "a config with no manager for the scaffold commit fails, naming the workflow"
else bad "the failure names the workflow with no manager"; echo "$out"; fi

# Listing a ref workflow in ignorePaths, by name or by glob, would hold the old
# commit after every bump, so it fails.
for ignore in "\"$first_ref\"" '".github/workflows/**"'; do
  printf '{ %s "ignorePaths": [%s] }\n' "$preset_line" "$ignore" > "$srv/renovate.json5"
  if out="$(run 2>&1)"; then bad "ignorePaths $ignore over a scaffold caller fails"
  elif grep -qF "ignorePaths covers \"$first_ref\"" <<<"$out"; then ok "ignorePaths $ignore over a scaffold caller fails, naming it"
  else bad "ignorePaths $ignore failure names the workflow"; echo "$out"; fi
done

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
cfg = {"customManagers": [m for m in preset["customManagers"] if m["datasourceTemplate"] == "git-refs"],
       "ignorePaths": [p for p in sys.argv[3].split(",") if p]}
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

# The outcome is judged, not the config's shape: a server rule that matches every
# custom.regex digest update, with no datasource filter, takes the scaffold commit
# into another group, so the bump becomes two pull requests that each fail. That
# config must fail; the same rule with the docker filter passes.
for filt in '' ', "matchDatasources": ["docker"]'; do
  printf '{ %s "packageRules": [ { "matchManagers": ["custom.regex"], "matchUpdateTypes": ["digest", "pin", "pinDigest"], "groupName": "docker image digests", "automerge": true%s } ] }\n' "$preset_line" "$filt" > "$srv/renovate.json5"
  out="$(run 2>&1 || true)"
  if [[ -z "$filt" ]]; then
    if grep -qF "must share one group" <<<"$out"; then ok "a datasource-less custom.regex grouping rule that splits the scaffold bump fails"
    else bad "a datasource-less custom.regex grouping rule that splits the scaffold bump fails"; echo "$out"; fi
  elif grep -qF "must share one group" <<<"$out"; then bad "the same rule with the docker filter passes"; echo "$out"
  else ok "the same rule with the docker filter keeps the scaffold group"; fi
done
# A config that does not extend the preset is refused for the callers, whatever else it holds.
mkcfg '{}'
if out="$(run 2>&1)"; then bad "a config that does not extend the preset is refused"
elif grep -qF "does not extend the shared preset" <<<"$out"; then ok "a config that does not extend the preset is refused"
else bad "a config that does not extend the preset is refused"; echo "$out"; fi

# The scaffold bump of 2026-12-09, the regression this case holds. Renovate
# moves the submodule, and it cannot run check-server-files.sh --fix afterwards
# (the hosted app does not allow-list a command). The shared preset's custom
# manager therefore moves the scaffold commit in each caller, in the same pull
# request, and the check then passes with no --fix. The moving is done here the
# way Renovate does it: the preset's pattern finds the 40-character commit and
# only that text is replaced.
printf '{\n  %s\n}\n' "$preset_line" > "$srv/renovate.json5"
run --fix >/dev/null 2>&1 || true
expect_pass "a fixed server with the preset passes before the bump" run
printf 'a change in the next scaffold release\n' > "$srv/scaffold/server-files/NEWS"
git -C "$srv/scaffold" -c user.name=t -c user.email=t@example.invalid add -A
git -C "$srv/scaffold" -c user.name=t -c user.email=t@example.invalid commit -q -m "next scaffold commit"
newcommit="$(git -C "$srv/scaffold" rev-parse HEAD)"
if out="$(run 2>&1)"; then bad "after the submodule moves, the old commit in a caller is drift"
elif grep -qF "differs: .github/workflows/ci.yml (its scaffold ref is not the submodule commit" <<<"$out"; then ok "after the submodule moves, the old commit in a caller is drift"
else bad "after the submodule moves, the old commit in a caller is drift"; echo "$out"; fi
python3 -I - "$REPO" "$srv" "$newcommit" <<'PY'
import importlib.util, json, re, sys
repo, srv, new = sys.argv[1:4]
spec = importlib.util.spec_from_file_location("crc", repo + "/scripts/server/check-renovate-config.py")
crc = importlib.util.module_from_spec(spec); spec.loader.exec_module(crc)
preset = json.loads(crc.strip_json5(open(repo + "/renovate/server.json5").read()))
mgr = next(m for m in preset["customManagers"] if m["datasourceTemplate"] == "git-refs")
manifest = [l.split() for l in open(repo + "/server-files/MANIFEST") if l.split()[:1] == ["ref"]]
assert manifest, "no ref workflow in the MANIFEST"
for _, path in manifest:
    assert crc.manager_covers(mgr, path), path
    text = open(f"{srv}/{path}").read()
    pat = re.compile(mgr["matchStrings"][0].replace("(?<", "(?P<"))
    assert pat.search(text), f"the manager's pattern finds no commit in {path}"
    text = pat.sub(lambda m: m.group(0)[:m.start("currentDigest") - m.start(0)] + new, text)
    open(f"{srv}/{path}", "w").write(text)
PY
if out="$(run 2>&1)"; then ok "the preset manager's edit alone brings the callers to the new submodule commit, with no --fix"
else bad "the preset manager's edit alone brings the callers to the new submodule commit, with no --fix"; echo "$out"; fi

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
