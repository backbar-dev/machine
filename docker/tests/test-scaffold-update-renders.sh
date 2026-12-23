#!/usr/bin/env bash
# test-scaffold-update-renders.sh -- a scaffold update also renders the server's
# app copies and Caddy files (render-server.py, docs/12, "What the scaffold
# bump runs").
#
#   bash docker/tests/test-scaffold-update-renders.sh
#
# A throwaway server repository sits at an older Machine release, whose script
# runs no renderer and whose renderers write something different. The tests run
# Renovate's own post-upgrade command there, as Renovate would, and then the
# checks that the server's CI runs. Machine's address and GitHub's release
# records are local files. Needs PyYAML. The Caddy check needs Docker, and is
# skipped without it.
# ok and bad always succeed, so "A && ok || bad" is a plain if-then-else here.
# shellcheck disable=SC2015,SC2016
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
URL="https://github.com/backbar-dev/machine.git"
OLD=v2026.12.20 NEW=v2026.12.21
tmp="$(cd "$(mktemp -d)" && pwd -P)"
trap 'rm -rf "$tmp"' EXIT
fails=0
ok()  { echo "ok   $*"; }
bad() { echo "FAIL $*"; fails=$((fails + 1)); if [[ -s "$tmp/out" ]]; then tail -n 25 "$tmp/out"; fi; }

export GIT_AUTHOR_NAME=test GIT_AUTHOR_EMAIL=test@example.invalid
export GIT_COMMITTER_NAME=test GIT_COMMITTER_EMAIL=test@example.invalid
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL="$tmp/gitconfig"
git config --file "$GIT_CONFIG_GLOBAL" url."$tmp/machine".insteadOf "${URL%.git}"
git config --file "$GIT_CONFIG_GLOBAL" protocol.file.allow always
git config --file "$GIT_CONFIG_GLOBAL" init.defaultBranch main
# An automatic repack can race a local clone.
git config --file "$GIT_CONFIG_GLOBAL" gc.auto 0
git config --file "$GIT_CONFIG_GLOBAL" maintenance.auto false

cmd="$(awk '/<!-- scaffold-bump-command:begin -->/ { on = 1; next }
            /<!-- scaffold-bump-command:end -->/ { on = 0 }
            on && !/^```/' "$REPO/docs/12-applying-scaffold-updates.md")"
[[ "$cmd" == *"$URL"* ]] || { echo "could not read the command from docs/12"; exit 1; }

# --- Machine: an older release, then this working tree --------------------------
up="$tmp/up"
mkdir "$up"
(cd "$REPO" && git ls-files -z --cached --others --exclude-standard | xargs -0 tar cf - 2>/dev/null) | tar xf - -C "$up"
git -C "$up" init -q
cp "$up/scripts/server/check-server-files.sh" "$tmp/check.new"
cp "$up/scripts/server/backbarproxy.py" "$tmp/proxy.new"
cp "$up/docker/render-caddy-routes.sh" "$tmp/routes.new"
python3 -I - "$up" <<'PY'
import pathlib, re, sys
up = pathlib.Path(sys.argv[1])
def edit(rel, old, new):
    path = up / rel
    text = path.read_text()
    assert old in text, rel
    path.write_text(text.replace(old, new))
edit("scripts/server/backbarproxy.py", "bbcopy_", "oldcopy_")
edit("docker/render-caddy-routes.sh", "# Per-app proxy networks:", "# The older wording of the proxy networks:")
path = up / "scripts/server/check-server-files.sh"
text, n = re.subn(r'render_out="\$\(python3 .*render-server\.py.*', 'render_out=""', path.read_text())
assert n == 1
path.write_text(text)
PY
git -C "$up" add -A; git -C "$up" commit -qm older; git -C "$up" tag "$OLD"
cp "$tmp/check.new" "$up/scripts/server/check-server-files.sh"
cp "$tmp/proxy.new" "$up/scripts/server/backbarproxy.py"
cp "$tmp/routes.new" "$up/docker/render-caddy-routes.sh"
git -C "$up" add -A; git -C "$up" commit -qm newer; git -C "$up" tag "$NEW"
git clone -q --no-local --bare "$up" "$tmp/machine.git"
# GitHub's records of the release, and of the Release workflow's run that made it.
mkdir -p "$tmp/releases" "$tmp/actions/workflows/release.yml" "$tmp/actions/runs/1"
export MACHINE_RELEASE_API="file://$tmp/releases/" MACHINE_ACTIONS_API="file://$tmp/actions/"
python3 -I - "$tmp" "$NEW" "$(git -C "$up" rev-parse "$NEW^{commit}")" <<'PY'
import datetime, json, pathlib, sys
tmp, tag, commit = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[3]
published = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=10)
def write(rel, record):
    # Python 3.14 leaves the query out of a file: address, and 3.13 keeps it.
    for name in {rel, rel.partition("?")[0]}:
        (tmp / name).write_text(json.dumps(record))
write(f"releases/{tag}", {
    "tag_name": tag, "target_commitish": commit, "draft": False, "prerelease": False, "immutable": True,
    "published_at": published.strftime("%Y-%m-%dT%H:%M:%SZ"),
    "author": {"login": "github-actions[bot]", "id": 41898282, "type": "Bot"}})
write(f"actions/workflows/release.yml/runs?head_sha={commit}&per_page=100&page=1", {
    "total_count": 1, "workflow_runs": [{"id": 1, "path": ".github/workflows/release.yml", "head_sha": commit,
                                         "head_branch": "main", "event": "workflow_run", "conclusion": "success"}]})
write("actions/runs/1/jobs?filter=all&per_page=100&page=1", {
    "total_count": 1, "jobs": [{"name": "Tag a release", "steps": [{"name": "Create the release",
                                                                   "conclusion": "success"}]}]})
PY

# --- the server repository ------------------------------------------------------
base="$tmp/base"
examples="$REPO/spec/backbar-yaml/v1/examples/valid"
mkdir -p "$base/apps/audits" "$base/apps/noticeboard" "$base/ansible"
git -C "$base" init -q
git -C "$base" submodule add -q "$URL" scaffold
git -C "$base/scaffold" checkout -q --detach "$OLD"
cp "$examples/services.backbar.yaml" "$base/apps/audits/backbar.yaml"
cp "$examples/services.backbar-decisions.yaml" "$base/apps/audits/backbar-decisions.yaml"
printf 'all:\n  vars:\n    provision_data_class: health\n' >"$base/ansible/inventory.yml"
digest="sha256:$(printf '%064d' 7)"
cat >"$base/apps/noticeboard/docker-compose.yml" <<EOF
# scaffold-data: none -- a public notice board
services:
  noticeboard:
    image: example.org/noticeboard:1@$digest
    user: "65532:65532"
EOF
cat >"$base/apps/noticeboard/noticeboard.caddy" <<'EOF'
# Stand-ins for the sign-in catalogue's snippets, which a copy's site imports.
(strip_client_identity) {
	request_header -Remote-User
}
(strip_auth_cookie) {
	header_up -X-Test
}
# scaffold-lint: public -- the notice board is for everybody
noticeboard.{$DOMAIN} {
	respond "ok" 200
}
EOF
cat >"$base/docker-compose.yml" <<'EOF'
include:
  - scaffold/docker/caddy.base.yml
  - .generated/caddy/networks.yml
  - apps/audits/docker-compose.yml
  - apps/noticeboard/docker-compose.yml
EOF
printf '# Routes live in the rendered bundle.\n' >"$base/Caddyfile"
printf 'DOMAIN=myserver.example.com\n' >"$base/.env.example"
printf 'gateway_chain: false\n' >"$base/.scaffold-server.yml"
printf '{\n  "extends": ["github>backbar-dev/machine//renovate/server.json5#%s"]\n}\n' "$OLD" >"$base/renovate.json5"
(cd "$base" && bash scaffold/scripts/server/check-server-files.sh --fix
 python3 -I -B scaffold/scripts/server/render-backbar-compose.py
 bash scaffold/docker/render-caddy-routes.sh) >"$tmp/out" 2>&1 || { cat "$tmp/out"; exit 1; }
git -C "$base" add -A; git -C "$base" commit -qm server
grep -q oldcopy_ "$base/apps/audits/audits.caddy" && grep -q oldcopy_ "$base/.generated/caddy/apps.caddy" \
  || { echo "the older release did not render the older files"; exit 1; }

# server: a fresh server on the branch where Renovate has moved the tag.
srv="$tmp/srv"
server() {
  rm -rf "$srv" "$tmp/outside" "$tmp/ran"
  cp -Rp "$base" "$srv"
  mkdir "$tmp/outside"
  sed -i.bak "s/#$OLD/#$NEW/" "$srv/renovate.json5"; rm "$srv/renovate.json5.bak"
}
# bump: Renovate's command, from the server's root. Standard error is kept
# apart, because that is what Renovate shows in the pull request.
bump() { (cd "$srv" && bash -c "$cmd") >"$tmp/out" 2>"$tmp/err"; }
check() { (cd "$srv" && bash scaffold/scripts/server/check-server-files.sh) >"$tmp/out" 2>&1; }
moved() { [[ "$(git -C "$srv/scaffold" rev-parse HEAD)" == "$(git -C "$up" rev-parse "$NEW^{commit}")" ]]; }
# held FILES: the update wrote everything and then failed, naming FILES.
held() {
  moved && grep -qF "changes the access summary (route-access.tsv or an app-roles.tsv), so a person has to merge it" "$tmp/err" \
    && grep -qxF "Every file has been written. Review the change to: $1" "$tmp/err"
}
clean_scaffold() { [[ -z "$(git -C "$srv/scaffold" status --porcelain --ignored --untracked-files=all)" ]]; }
# same_render: every rendered file is still the one that main has.
same_render() { diff -r "$base/.generated" "$srv/.generated" >/dev/null && diff -r "$base/apps/audits" "$srv/apps/audits" >/dev/null; }
# server_ci: the checks of server-ci.yml's Static Checks that need no network.
server_ci() {
  (cd "$srv"
   bash scaffold/scripts/server/check-server-files.sh
   bash scaffold/scripts/server/check-template-consistency.sh
   python3 scaffold/scripts/server/check-backbar.py
   python3 scaffold/scripts/server/render-backbar-compose.py --check
   bash scaffold/scripts/server/check-image-pins.sh
   bash scaffold/docker/check-secrets-encrypted.sh
   python3 -I scaffold/docker/check-caddy-pool.py .
   bash scaffold/scripts/server/check-guard-contract.sh) >"$tmp/out" 2>&1
}

# --- 1. a stale copy and stale routes -------------------------------------------
server
git -C "$srv/scaffold" checkout -q --detach "$NEW"
if check; then bad "check mode reports stale rendered files"
elif grep -q "differs: apps/audits/audits.caddy is not what this scaffold renders" "$tmp/out" \
     && grep -q "differs: .generated/caddy/apps.caddy is not what this scaffold renders" "$tmp/out" \
     && grep -q "Run: bash scripts/check-server-files.sh --fix" "$tmp/out" && same_render; then
  ok "check mode reports stale rendered files, names --fix and writes nothing"
else bad "check mode reports stale rendered files, names --fix and writes nothing"; fi

server
bump && moved && ok "the update moves the scaffold and exits 0" || { cat "$tmp/err"; bad "the update moves the scaffold and exits 0"; }
grep -q bbcopy_ "$srv/apps/audits/audits.caddy" && ! grep -q oldcopy_ "$srv/apps/audits/audits.caddy" \
  && ok "the copy is rendered by the new release" || bad "the copy is rendered by the new release"
grep -q bbcopy_ "$srv/.generated/caddy/apps.caddy" && grep -q "# Per-app proxy networks:" "$srv/.generated/caddy/networks.yml" \
  && ok "the routes are rendered by the new release, from the new copy" || bad "the routes are rendered by the new release, from the new copy"
clean_scaffold && ok "the scaffold checkout is left clean, with no __pycache__" || bad "the scaffold checkout is left clean, with no __pycache__"
changed="$(git -C "$srv" status --porcelain --untracked-files=all | sed 's/^...//' | sort | paste -sd' ' -)"
[[ "$changed" == ".generated/caddy/apps.caddy .generated/caddy/networks.yml .github/workflows/ci.yml .github/workflows/secret-scan.yml apps/audits/audits.caddy renovate.json5 scaffold" ]] \
  && ok "only the bump's own files and the rendered files change" || bad "only the bump's own files and the rendered files change: $changed"
git -C "$srv" add -A; git -C "$srv" commit -qm bump
server_ci && ok "the result passes the server CI's own checks" || bad "the result passes the server CI's own checks"
if command -v docker >/dev/null && docker info >/dev/null 2>&1; then
  (cd "$srv" && bash scaffold/scripts/server/check-caddy-adapt.sh) >"$tmp/out" 2>&1 \
    && ok "Caddy accepts the result" || bad "Caddy accepts the result"
else echo "SKIP Caddy accepts the result (no Docker)"; fi
# Renovate starts from a clean clone, and the CI steps above left __pycache__.
git -C "$srv/scaffold" clean -qfdx
bump && [[ -z "$(git -C "$srv" status --porcelain --untracked-files=all)" ]] \
  && ok "a second run changes nothing" || bad "a second run changes nothing"

# --- 2. a file that the renderer no longer writes, and a missing one -------------
server
echo old >"$srv/.generated/caddy/route-groups.tsv"
mkdir "$srv/.generated/caddy/auth-old"; echo old >"$srv/.generated/caddy/auth-old/app-roles.tsv"
echo 'OLD=1' >"$srv/apps/audits/gone.environment"
rm "$srv/.generated/caddy/app-roles.tsv" "$srv/apps/audits/backup.plan"
! bump && held ".generated/caddy/app-roles.tsv .generated/caddy/auth-old/app-roles.tsv" \
  && [[ ! -e "$srv/.generated/caddy/route-groups.tsv" && ! -e "$srv/.generated/caddy/auth-old" \
           && ! -e "$srv/apps/audits/gone.environment" \
           && -s "$srv/.generated/caddy/app-roles.tsv" && -s "$srv/apps/audits/backup.plan" ]] \
  && ok "a file nothing renders is removed, and a missing one is written" || bad "a file nothing renders is removed, and a missing one is written"

# --- 3. servers with no copies, and an older layout -------------------------------
server
rm -rf "$srv/apps/audits"
sed -i.bak '/audits/d' "$srv/docker-compose.yml"; rm "$srv/docker-compose.yml.bak"
! bump && held ".generated/caddy/app-roles.tsv .generated/caddy/route-access.tsv" && ! grep -q audits "$srv/.generated/caddy/apps.caddy" && grep -q noticeboard "$srv/.generated/caddy/apps.caddy" \
  && check && ok "a server with no copies is rendered" || bad "a server with no copies is rendered"
server
rm -rf "$srv/apps" "$srv/.generated" "$srv/docker-compose.yml"
bump && moved && [[ ! -e "$srv/.generated" && ! -e "$srv/apps" ]] \
  && ok "a layout with nothing to render still updates" || bad "a layout with nothing to render still updates"

# --- 4. nothing of the server's own runs ------------------------------------------
server
for d in "$srv" "$srv/apps" "$srv/apps/audits" "$srv/.generated/caddy"; do
  for m in yaml json re sitecustomize backbarlib; do
    printf 'open("%s/ran", "a").write(__file__ + "\\n")\n' "$tmp" >"$d/$m.py"
  done
done
rm "$srv"/.generated/caddy/*.py
printf 'echo filter >>"%s/ran"\ncat\n' "$tmp" >"$srv/filter.sh"
printf '* filter=evil\n' >"$srv/.gitattributes"
git -C "$srv" config filter.evil.clean "bash $srv/filter.sh"
git -C "$srv" config filter.evil.smudge "bash $srv/filter.sh"
mkdir "$srv/hooks" "$srv/bin"
for h in post-checkout post-index-change pre-commit; do printf '#!/bin/sh\necho hook >>"%s/ran"\n' "$tmp" >"$srv/hooks/$h"; done
for b in awk sort python3 bash docker; do printf '#!/bin/sh\necho %s >>"%s/ran"\nexit 1\n' "$b" "$tmp" >"$srv/bin/$b"; done
chmod +x "$srv"/hooks/* "$srv"/bin/*
git -C "$srv" config core.hooksPath "$srv/hooks"
rm -f "$tmp/ran"
bump && grep -q bbcopy_ "$srv/apps/audits/audits.caddy" && [[ ! -e "$tmp/ran" ]] && clean_scaffold \
  && ok "no module, filter or hook of the server's runs" || { bad "no module, filter or hook of the server's runs"; cat "$tmp/ran" 2>/dev/null || true; }
# The same with an environment that points at the server's tree.
render_server=(-I -B "$srv/scaffold/scripts/server/render-server.py" --root "$srv")
sed -i.bak 's/bbcopy_/stale_/' "$srv/apps/audits/audits.caddy"; rm "$srv/apps/audits/audits.caddy.bak"
printf 'echo bash-env >>"%s/ran"\n' "$tmp" >"$srv/env.sh"
(cd "$srv/apps" && PATH="$srv/bin:.:$PATH" PYTHONPATH="$srv" BASH_ENV="$srv/env.sh" ENV="$srv/env.sh" \
  "$(command -v python3)" "${render_server[@]}" --fix) >"$tmp/out" 2>&1 \
  && grep -q bbcopy_ "$srv/apps/audits/audits.caddy" && [[ ! -e "$tmp/ran" ]] \
  && ok "the renderers get a clean environment and none of the server's programs" || { bad "the renderers get a clean environment and none of the server's programs"; cat "$tmp/ran" 2>/dev/null || true; }

# The renderers start outside the server repository. This awk says where it runs.
mkdir "$tmp/outside/where"
printf '#!/bin/sh\npwd >>"%s/where"\nexec "%s" "$@"\n' "$tmp" "$(command -v awk)" >"$tmp/outside/where/awk"; chmod +x "$tmp/outside/where/awk"
(cd "$srv" && PATH="$tmp/outside/where:$PATH" python3 "${render_server[@]}") >"$tmp/out" 2>&1 || true
[[ -s "$tmp/where" ]] && ! grep -qF "$srv" "$tmp/where" \
  && ok "the renderers start outside the server repository" || bad "the renderers start outside the server repository"

# The runner has a docker command without Compose. The update must not need it,
# and the server's CI still makes the check that does.
server
mkdir "$tmp/outside/bin"
printf '#!/bin/sh\necho docker >>"%s/ran"\nexit 1\n' "$tmp" >"$tmp/outside/bin/docker"; chmod +x "$tmp/outside/bin/docker"
printf '    environment:\n      RESTORE_GUARD_DIR: /guard\n' >>"$srv/apps/noticeboard/docker-compose.yml"
PATH="$tmp/outside/bin:$PATH" bump && [[ ! -e "$tmp/ran" ]] \
  && ok "the update runs no Docker command" || bad "the update runs no Docker command"
(cd "$srv" && PATH="$tmp/outside/bin:$PATH" bash scaffold/scripts/server/check-generated-sync.sh) >"$tmp/out" 2>&1 \
  && bad "the server's CI still refuses the unsound restore guard" || ok "the server's CI still refuses the unsound restore guard"

# --- 5. links ---------------------------------------------------------------------
# linked LABEL PATH [TARGET]: PATH moves outside the repository and a link takes its
# place. The update and each renderer refuse it, and nothing outside changes.
linked() {
  local label="$1" path="$2" name
  server
  name="$(basename "$path")"
  mv "$srv/$path" "$tmp/outside/$name"
  ln -s "$tmp/outside/$name" "$srv/$path"
  cp -Rp "$tmp/outside" "$tmp/outside.before"
  if bump; then bad "$label: the update refuses it"
  elif moved && grep -qF "$path is a link" "$tmp/err" && diff -r "$tmp/outside.before" "$tmp/outside" >/dev/null; then ok "$label: the update refuses it"
  else bad "$label: the update refuses it"; cat "$tmp/err"; fi
  # Stale everywhere, so that each renderer has something to write.
  if (cd "$srv" && bash scaffold/docker/render-caddy-routes.sh) >"$tmp/out" 2>&1; then bad "$label: render-caddy-routes.sh refuses it"
  elif diff -r "$tmp/outside.before" "$tmp/outside" >/dev/null; then ok "$label: render-caddy-routes.sh refuses it"
  else bad "$label: render-caddy-routes.sh wrote through it"; fi
  if (cd "$srv" && python3 -I -B scaffold/scripts/server/render-backbar-compose.py) >"$tmp/out" 2>&1; then bad "$label: render-backbar-compose.py refuses it"
  elif diff -r "$tmp/outside.before" "$tmp/outside" >/dev/null && ! grep -q bbcopy_ "$srv/apps/audits/audits.caddy"; then ok "$label: render-backbar-compose.py refuses it"
  else bad "$label: render-backbar-compose.py wrote through it"; fi
  rm -rf "$tmp/outside.before"
}
linked "a linked copy" apps/audits
linked "a linked apps" apps
linked "a linked .generated" .generated
linked "a linked .generated/caddy" .generated/caddy
linked "a linked rendered file" .generated/caddy/networks.yml
linked "a linked compose file" apps/noticeboard/docker-compose.yml
linked "a linked inventory" ansible/inventory.yml
linked "a linked ansible" ansible
linked "a linked Caddyfile" Caddyfile

# --- 6. a renderer refuses ----------------------------------------------------------
# refused LABEL WORDS: the update fails and says why, the scaffold and the shared
# files still move, and no rendered file changes.
refused() {
  if bump; then bad "$1: the update fails"
  elif moved && grep -qF "check-server-files: FAILED. The app copies and Caddy files could not be rendered" "$tmp/err" \
       && grep -qF -- "$2" "$tmp/err" && ! grep -qF "$tmp" "$tmp/err"; then ok "$1: the update fails and gives the reason"
  else bad "$1: the update fails and gives the reason"; cat "$tmp/err"; fi
  same_render && [[ -z "$(find "$srv" -name '.*.????????????????????????????????' -o -name '*.tmp')" ]] \
    && ok "$1: no rendered file changes" || bad "$1: no rendered file changes"
  grep -q "@$(git -C "$up" rev-parse "$NEW^{commit}")" "$srv/.github/workflows/ci.yml" \
    && ok "$1: the rest of the update is kept" || bad "$1: the rest of the update is kept"
}
# The stale copy renders and the routes do not: neither may be written.
server
sed -i.bak '/scaffold-lint/d' "$srv/apps/noticeboard/noticeboard.caddy"; rm "$srv/apps/noticeboard/noticeboard.caddy.bak"
refused "the route renderer refuses" "apps/noticeboard/noticeboard.caddy"
check && bad "check mode fails when a renderer refuses" || ok "check mode fails when a renderer refuses"
server
sed -i.bak 's/^grants:/grunts:/' "$srv/apps/audits/backbar-decisions.yaml"; rm "$srv/apps/audits/backbar-decisions.yaml.bak"
cp "$srv/apps/audits/backbar-decisions.yaml" "$tmp/decisions"
if bump; then bad "the copy renderer refuses: the update fails"
else
  cp "$base/apps/audits/backbar-decisions.yaml" "$srv/apps/audits/backbar-decisions.yaml"
  moved && grep -qF "render-backbar-compose: refused: audits" "$tmp/err" && same_render \
    && ok "the copy renderer refuses: the update fails and no rendered file changes" || bad "the copy renderer refuses: the update fails and no rendered file changes"
fi

# A copy needs PyYAML. Without it --fix must not pass as if it had rendered.
python3 -m venv --without-pip "$tmp/noyaml"
server
if PATH="$tmp/noyaml/bin:$PATH" bump; then bad "without PyYAML the update fails"
elif moved && grep -qF "needs PyYAML" "$tmp/err" && same_render; then ok "without PyYAML the update fails, says so and changes no rendered file"
else bad "without PyYAML the update fails, says so and changes no rendered file"; cat "$tmp/err"; fi
PATH="$tmp/noyaml/bin:$PATH" check || true
grep -qF "warning: the rendered files were not compared here" "$tmp/out" \
  && ok "without PyYAML check mode warns" || bad "without PyYAML check mode warns"

# A message stays on its line and shows the repository's paths, not the runner's.
server
ln -s "$tmp/outside" "$srv/apps/"$'one\ncheck-server-files: OK'
if bump; then bad "a name with a line break stays on one line"
elif grep -qxF "apps/one check-server-files: OK is a link. Replace it with the file or folder itself." "$tmp/err" \
     && ! grep -q "^check-server-files: OK" "$tmp/err" "$tmp/out"; then ok "a name with a line break stays on one line"
else bad "a name with a line break stays on one line"; cat "$tmp/err"; fi
if [[ $EUID -ne 0 ]]; then
  server
  chmod 000 "$srv/apps/noticeboard/docker-compose.yml"
  if bump; then bad "an unreadable file is named without the runner's path"
  elif grep -qxF "apps/noticeboard/docker-compose.yml could not be used (Permission denied)" "$tmp/err" \
       && ! sed -n '/^check-server-files: FAILED/,$p' "$tmp/err" | grep -qF "$tmp"; then ok "an unreadable file is named without the runner's path"
  else bad "an unreadable file is named without the runner's path"; cat "$tmp/err"; fi
  chmod 644 "$srv/apps/noticeboard/docker-compose.yml"
fi

# A folder where a rendered file belongs. The other files stay as they were too.
server
rm "$srv/.generated/caddy/networks.yml"; mkdir "$srv/.generated/caddy/networks.yml"
if bump; then bad "a folder at a rendered file is refused"
elif moved && grep -qF ".generated/caddy/networks.yml could not be used (Is a directory)" "$tmp/err" \
     && rmdir "$srv/.generated/caddy/networks.yml" && cp "$base/.generated/caddy/networks.yml" "$srv/.generated/caddy/" && same_render; then
  ok "a folder at a rendered file is refused, and no rendered file changes"
else bad "a folder at a rendered file is refused, and no rendered file changes"; cat "$tmp/err"; fi
# The step that writes the rendered files keeps server-file.py's rules by itself:
# one path that is not ordinary leaves every file as it was.
server
python3 -I -B - "$REPO/scripts/server/render-server.py" "$srv" "$tmp/outside" >"$tmp/out" 2>&1 <<'PY' && same_render \
  && ok "one path that is not ordinary leaves every rendered file as it was" || bad "one path that is not ordinary leaves every rendered file as it was"
import os, runpy, sys
script, root, outside = sys.argv[1:4]
module = runpy.run_path(script)
caddy = os.path.join(root, ".generated/caddy")
os.symlink(outside, caddy + "/linked")
os.symlink(outside + "/file", caddy + "/linked.tsv")
os.mkdir(caddy + "/folder")
for bad in ("linked/file", "linked.tsv", "folder", "apps.caddy/file"):
    for new in (b"new", None):
        changes = {".generated/caddy/apps.caddy": b"new", ".generated/caddy/networks.yml": None, ".generated/caddy/" + bad: new}
        try:
            module["install"](root, changes)
        except module["Refused"] as e:
            assert bad in str(e), e
        else:
            sys.exit(f"{bad} was accepted")
assert not os.listdir(outside)
for link in ("linked", "linked.tsv"):
    os.unlink(f"{caddy}/{link}")
os.rmdir(caddy + "/folder")
PY
# The scaffold must still be as it was checked out when the renderers start: a
# python3 that changes one of them after the program that runs just before.
server
mkdir "$tmp/outside/bin"
cat >"$tmp/outside/bin/python3" <<EOF
#!/usr/bin/env bash
rc=0; "$(command -v python3)" "\$@" || rc=\$?
if [[ "\$*" == *"/check-renovate-config.py"* ]]; then echo 'open("$tmp/ran", "w").close()' >"$srv/scaffold/scripts/server/render-server.py"; fi
exit \$rc
EOF
chmod +x "$tmp/outside/bin/python3"
if PATH="$tmp/outside/bin:$PATH" bump; then bad "a renderer changed during the run is not started"
elif moved && [[ ! -e "$tmp/ran" ]] && grep -qF "the scaffold checkout has changes of its own" "$tmp/err" && same_render; then
  ok "a renderer changed during the run is not started"
else bad "a renderer changed during the run is not started"; cat "$tmp/err"; fi

# --- 7. an update that changes the access summary -------------------------------------
for f in route-access.tsv app-roles.tsv; do
  server
  echo "# older" >>"$srv/.generated/caddy/$f"
  git -C "$srv" commit -qam "an older render"
  if bump; then bad "a change to $f leaves the update for a person"
  elif held ".generated/caddy/$f" && ! grep -q "# older" "$srv/.generated/caddy/$f" && grep -q bbcopy_ "$srv/apps/audits/audits.caddy" && check; then
    ok "a change to $f leaves the update for a person, with every file written"
  else bad "a change to $f leaves the update for a person, with every file written"; cat "$tmp/err"; fi
done
# The same change with no scaffold move is a person's own work.
git -C "$srv" add -A; git -C "$srv" commit -qm moved
echo "# older" >>"$srv/.generated/caddy/app-roles.tsv"
(cd "$srv" && bash scaffold/scripts/server/check-server-files.sh --fix) >"$tmp/out" 2>&1 && ! grep -q "# older" "$srv/.generated/caddy/app-roles.tsv" \
  && ok "with no scaffold move, --fix writes the same change and exits 0" || bad "with no scaffold move, --fix writes the same change and exits 0"

# --- 8. the shared preset commits what the update writes ----------------------------
python3 -I - "$REPO" "$cmd" >"$tmp/out" 2>&1 <<'PY' && ok "the preset runs this command and commits every file it changes" || bad "the preset runs this command and commits every file it changes"
import json, runpy, sys
repo, cmd = sys.argv[1:3]
strip = runpy.run_path(repo + "/scripts/server/presets.py")["strip_json5"]
rules = json.loads(strip(open(repo + "/renovate/server.json5").read()))["packageRules"]
tasks, = [r["postUpgradeTasks"] for r in rules if "postUpgradeTasks" in r]
# Renovate matches with dot: true, so this takes .generated and .github too.
assert tasks["fileFilters"] == ["**/*"] and tasks["commands"] == [cmd], tasks
PY

(( fails == 0 )) || { echo "$fails failure(s)"; exit 1; }
echo "all scaffold update render tests passed"
