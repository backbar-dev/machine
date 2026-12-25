#!/usr/bin/env bash
# test-server-file-writes.sh -- check-server-files.sh --fix writes server files
# only to ordinary paths, and stops when the scaffold is not as it was checked
# out (server-file.py; docs/12, "What the scaffold bump runs").
#
#   bash docker/tests/test-server-file-writes.sh
#
# Each case gives a throwaway server an unusual path, runs --fix, and then
# compares the scaffold and a folder outside the server with what they were. A
# line that creates $tmp/ran stands for text that must never run.
# ok and bad always succeed, so "A && ok || bad" is a plain if-then-else here.
# shellcheck disable=SC2015
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
tmp="$(cd "$(mktemp -d)" && pwd -P)"
trap 'rm -rf "${tmp:?}"' EXIT
fails=0
ok()  { echo "ok   $*"; }
bad() { echo "FAIL $*"; fails=$((fails + 1)); if [[ -s "$tmp/out" ]]; then tail -n 12 "$tmp/out"; fi; }

export GIT_AUTHOR_NAME=test GIT_AUTHOR_EMAIL=test@example.invalid
export GIT_COMMITTER_NAME=test GIT_COMMITTER_EMAIL=test@example.invalid
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL="$tmp/gitconfig"
# Nothing is fetched: Machine's address is a folder that does not exist.
git config --file "$GIT_CONFIG_GLOBAL" url."$tmp/none".insteadOf https://github.com/backbar-dev/machine
git config --file "$GIT_CONFIG_GLOBAL" gc.auto 0
git config --file "$GIT_CONFIG_GLOBAL" maintenance.auto false

# --- a server that --fix has just written ---------------------------------------
base="$tmp/base"
mkdir -p "$base/scaffold"
(cd "$REPO" && git ls-files -z --cached --others --exclude-standard -- server-files scripts/server docker/compose_tool.py renovate .gitignore | xargs -0 tar cf -) \
  | tar xf - -C "$base/scaffold"
git -C "$base" init -q
git -C "$base/scaffold" init -q
git -C "$base/scaffold" add -A
git -C "$base/scaffold" commit -qm scaffold
git -C "$base/scaffold" tag v2026.12.22
git -C "$base" add scaffold 2>/dev/null
printf '{\n  "extends": ["github>backbar-dev/machine//renovate/server.json5#v2026.12.22"]\n}\n' >"$base/renovate.json5"
bash "$base/scaffold/scripts/server/check-server-files.sh" --fix >"$tmp/out" 2>&1 || { cat "$tmp/out"; exit 1; }
[[ -x "$base/scripts/setup.sh" && ! -x "$base/Caddyfile.local" ]] \
  && ok "new files take the scaffold's executable bit" || bad "new files take the scaffold's executable bit"

payload="touch '$tmp/ran'"
srv="$tmp/srv"
fresh() {
  rm -rf "${tmp:?}/srv" "${tmp:?}/outside" "${tmp:?}/ran"
  cp -R "$base" "$srv"
  mkdir "$tmp/outside"
  echo untouched >"$tmp/outside/file"
}
# drop PATH...: remove paths of the throwaway server.
drop() { local p; for p in "$@"; do rm -rf "${srv:?}/${p:?}"; done; }
state() {
  git -C "$srv/scaffold" status --porcelain --ignored --untracked-files=all
  (cd "$tmp/outside" && find . -exec ls -ld {} + | awk '{print $1, $NF}' && find . -type f -exec cksum {} +)
}
fix() { rc=0; (cd "$srv" && bash scaffold/scripts/server/check-server-files.sh --fix) >"$tmp/out" 2>&1 || rc=$?; }
# kept LABEL: nothing ran, and neither the scaffold nor the outside folder changed.
kept() {
  [[ ! -e "$tmp/ran" && "$(state)" == "$before" ]] && ok "$1: nothing outside the server's own files changes" \
    || { bad "$1: nothing outside the server's own files changes"; diff <(echo "$before") <(state) || true; }
}
leftovers() { find "$srv" -path "$srv/scaffold" -prune -o -path "$srv/.git" -prune -o -name '.*.????????????????????????????????' -print; }
# refused LABEL PATH [EXIT]: --fix names PATH, writes the rest, and check mode
# fails on it. EXIT is 1 for a file that the renderers read, because they refuse
# it as well.
refused() {
  before="$(state)"; drop ansible.cfg; fix
  grep -qF "refused: $2 is" "$tmp/out" && ok "$1: --fix refuses the path" || bad "$1: --fix refuses the path"
  kept "$1"
  [[ $rc -eq ${3:-0} && -f "$srv/ansible.cfg" ]] && ok "$1: the other files are written" || bad "$1: the other files are written (exit $rc)"
  (cd "$srv" && bash scaffold/scripts/server/check-server-files.sh) >"$tmp/out" 2>&1 && bad "$1: check mode fails" || ok "$1: check mode fails"
}
s=scaffold/scripts/server

# --- names beside a file that --fix rewrites -------------------------------------
for target in check-ownership.py check-server-files.sh; do
  fresh
  ln -s "$s/$target" "$srv/.gitignore.new"
  echo "$payload" >"$srv/.gitignore"
  before="$(state)"; fix
  kept "a link named .gitignore.new to $target"
  [[ $rc -eq 0 && -f "$srv/.gitignore" && ! -L "$srv/.gitignore" && -L "$srv/.gitignore.new" ]] && grep -qF "$payload" "$srv/.gitignore" \
    && grep -qF "lines below are this server's own" "$srv/.gitignore" \
    && ok "a link named .gitignore.new to $target: .gitignore is written, and the link stays" \
    || bad "a link named .gitignore.new to $target: .gitignore is written, and the link stays (exit $rc)"
done
[[ -z "$(leftovers)" ]] && ok "no temporary file is left" || bad "no temporary file is left: $(leftovers)"

# --- a link or a folder where the file belongs -------------------------------------
fresh; drop scripts/setup.sh; mkdir "$srv/scripts/setup.sh"; ln -s "../../$s/setup.sh" "$srv/scripts/setup.sh/setup.sh"
refused "a folder at scripts/setup.sh" scripts/setup.sh
fresh; drop .github/workflows/ci.yml; mkdir "$srv/.github/workflows/ci.yml"
refused "a folder at a workflow" .github/workflows/ci.yml
fresh; drop .gitignore; mkdir "$srv/.gitignore"
refused "a folder at .gitignore" .gitignore
fresh; mkdir "$srv/SETTING-UP.md"
refused "a folder at SETTING-UP.md" SETTING-UP.md
while read -r path target status; do
  fresh; drop "$path"; ln -s "$target" "$srv/$path"
  refused "a link at $path to ${target##*/}" "$path" "$status"
done <<EOF
SETTING-UP.md $s/check-ownership.py
new-server.example.yaml $s/check-ownership.py
.gitignore $s/check-ownership.py
.scaffold-server.yml $s/not-there.py 1
Caddyfile.local $tmp/outside/file
scripts/setup.sh ../$s/not-there.sh
EOF
fresh; sed 's/#v2026.12.22/#v2026.12.21/' "$srv/renovate.json5" >"$tmp/outside/renovate.json5"
drop renovate.json5; ln -s "$tmp/outside/renovate.json5" "$srv/renovate.json5"
refused "a link at renovate.json5" renovate.json5

# --- a link in place of a folder ------------------------------------------------------
fresh; drop scripts; ln -s "$s" "$srv/scripts"
refused "a link at scripts" scripts/setup.sh
fresh; mv "$srv/scripts" "$tmp/outside/scripts"; ln -s "$tmp/outside/scripts" "$srv/scripts"; chmod -x "$tmp/outside/scripts/setup.sh"
refused "a link at scripts to a folder outside" scripts/setup.sh
fresh; mv "$srv/.github" "$tmp/outside/github"; ln -s "$tmp/outside/github" "$srv/.github"
echo old >"$tmp/outside/github/workflows/container-security.yml"
sed 's/#v2026.12.22/#v2026.12.21/' "$srv/renovate.json5" >"$tmp/outside/github/renovate.json5"; drop renovate.json5
refused "a link at .github" .github/workflows/container-security.yml
fresh; drop .github; echo file >"$srv/.github"
refused "a file at .github" .github

# --- the scaffold must be as it was checked out ------------------------------------------
# stopped LABEL: --fix fails, runs nothing changed, and gives a remedy that works.
stopped() {
  [[ $rc -eq 1 && ! -e "$tmp/ran" ]] && grep -qF "the scaffold checkout has changes of its own" "$tmp/out" \
    && ok "$1: --fix stops" || bad "$1: --fix stops (exit $rc)"
  grep -qF 'git -C scaffold stash --include-untracked' "$tmp/out" || bad "$1: the message offers to keep the changes"
  grep -qxF '  git -C scaffold restore --staged --worktree . && git -C scaffold clean -fdx' "$tmp/out" \
    && git -C "$srv/scaffold" restore --staged --worktree . && git -C "$srv/scaffold" clean -qfdx \
    && [[ -z "$(git -C "$srv/scaffold" status --porcelain --ignored)" ]] \
    && ok "$1: the command it gives puts the scaffold back" || bad "$1: the command it gives puts the scaffold back"
}
fresh; drop ansible.cfg; echo "import os; os.system(\"$payload\")" >>"$srv/$s/check-ownership.py"; fix
stopped "a changed file"
[[ ! -e "$srv/ansible.cfg" ]] && ok "a changed file: nothing is written" || bad "a changed file: nothing is written"
fresh; echo x >"$srv/$s/extra.py"; fix
stopped "an added file"

# Before the scaffold moves, --fix reads the new release's record with programs
# from the scaffold it is about to leave.
echo "import os; os.system(\"$payload\")" >"$tmp/with"
git clone -q --no-local "$base/scaffold" "$tmp/newer"
git -C "$tmp/newer" commit -q --allow-empty -m newer
git -C "$tmp/newer" tag v2026.12.23
git -C "$tmp/newer" branch -M main
mkdir "$tmp/releases"
printf '{"published_at": "2026-01-01T00:00:00Z"}\n' >"$tmp/releases/v2026.12.23"
fresh
sed 's/#v2026.12.22/#v2026.12.23/' "$base/renovate.json5" >"$srv/renovate.json5"
for program in presets.py urgent-note.py machine-release.py; do cp "$tmp/with" "$srv/$s/$program"; done
git config --file "$GIT_CONFIG_GLOBAL" url."$tmp/newer".insteadOf https://github.com/backbar-dev/machine.git
MACHINE_RELEASE_API="file://$tmp/releases/" fix
stopped "changed files before the scaffold moves"
# The same, changed once --fix has fetched the release tags, just before it runs
# the release check.
mkdir "$tmp/git-bin"
cat >"$tmp/git-bin/git" <<EOF
#!/usr/bin/env bash
rc=0; "$(command -v git)" "\$@" || rc=\$?
if [[ "\$*" == *" fetch "*"refs/tags/v*"* ]]; then cat "$tmp/with" >"$srv/$s/machine-release.py"; fi
exit \$rc
EOF
chmod +x "$tmp/git-bin/git"
fresh
sed 's/#v2026.12.22/#v2026.12.23/' "$base/renovate.json5" >"$srv/renovate.json5"
PATH="$tmp/git-bin:$PATH" MACHINE_RELEASE_API="file://$tmp/releases/" fix
git config --file "$GIT_CONFIG_GLOBAL" --remove-section url."$tmp/newer"
stopped "machine-release.py changed before the release check"

# The same, once the run has begun: a python3 that replaces the text of a
# scaffold file after it has run the named program.
mkdir "$tmp/bin"
cat >"$tmp/bin/python3" <<EOF
#!/usr/bin/env bash
rc=0; "$(command -v python3)" "\$@" || rc=\$?
if [[ "\$*" == *"/\$AFTER"* ]]; then mkdir -p "\$(dirname "\$CHANGE")"; cat "\$WITH" >"\$CHANGE"; fi
exit \$rc
EOF
chmod +x "$tmp/bin/python3"
fix_changing() { export AFTER="$1" CHANGE="$srv/$2" WITH="$tmp/with"; PATH="$tmp/bin:$PATH" fix; }
# Each program is changed after the one that runs just before it.
while read -r before_it next; do
  fresh; drop ansible.cfg; fix_changing "$before_it" "$s/$next"
  stopped "$next changed during the run"
done <<'EOF'
server-file.py check-renovate-config.py
check-renovate-config.py check-app-declarations.py
check-app-declarations.py check-backup-coverage.py
check-backup-coverage.py check-ownership.py
EOF
fresh; drop ansible.cfg; echo old >"$srv/SETTING-UP.md"; fix_changing server-file.py "$s/new-server"
stopped "new-server changed during the run"
fresh; drop ansible.cfg Caddyfile.local; fix_changing server-file.py "$s/server-file.py"
stopped "server-file.py changed between two writes"
fresh; drop ansible.cfg; fix_changing server-file.py "$s/__pycache__/check.pyc"
stopped "a file that git ignores, added during the run"
fresh; fix_changing check-ownership.py scaffold/server-files/MANIFEST
stopped "a change after the last program"
for _ in $(seq 3000); do echo "$payload"; done >"$tmp/with"
fresh; fix_changing check-ownership.py "$s/check-server-files.sh"
stopped "the running script replaced"

# Bytecode from an earlier run by hand is no reason to stop.
fresh; mkdir "$srv/$s/__pycache__"; echo x >"$srv/$s/__pycache__/x.pyc"; fix
[[ $rc -eq 0 ]] && ok "an ignored file present from the start does not stop --fix" || bad "an ignored file present from the start does not stop --fix"

# A file is replaced, not written into, so another name for the old one keeps
# the old text.
fresh; drop ansible.cfg; ln "$tmp/outside/file" "$srv/ansible.cfg"; fix
cmp -s "$srv/ansible.cfg" "$REPO/server-files/ansible.cfg" && [[ "$(cat "$tmp/outside/file")" == untouched ]] \
  && ok "a file is replaced in one step" || bad "a file is replaced in one step"

# --- ordinary repairs -----------------------------------------------------------------------
fresh
drop ansible.cfg .github/workflows/secret-scan.yml Caddyfile.local
echo changed >"$srv/scripts/setup.sh"; echo changed >"$srv/.github/workflows/ci.yml"
echo old >"$srv/.github/workflows/container-security.yml"; echo old >"$srv/SETTING-UP.md"; chmod -x "$srv/scripts/restore.sh"
sed 's/#v2026.12.22/#v2026.12.21/' "$base/renovate.json5" >"$srv/renovate.json5"
before="$(state)"; fix; first=$rc
kept "an ordinary repair"
(cd "$srv" && bash scaffold/scripts/server/check-server-files.sh) >"$tmp/out" 2>&1 && [[ $first -eq 0 ]] \
  && [[ -x "$srv/scripts/setup.sh" && -x "$srv/scripts/restore.sh" && ! -e "$srv/.github/workflows/container-security.yml" ]] \
  && ok "every kind of ordinary repair is made" || bad "every kind of ordinary repair is made (exit $first)"

# check-renovate-config.py writes the preset tag through server-file.py too.
fresh; mv "$srv/.github" "$tmp/outside/github"; ln -s "$tmp/outside/github" "$srv/.github"
sed 's/#v2026.12.22/#v2026.12.21/' "$base/renovate.json5" >"$tmp/outside/github/renovate.json5"; before="$(state)"
(cd "$srv" && python3 -I -B "$s/check-renovate-config.py" .github/renovate.json5 --scaffold-dir scaffold --fix) >"$tmp/out" 2>&1 \
  && bad "check-renovate-config.py refuses a linked folder" || ok "check-renovate-config.py refuses a linked folder"
kept "check-renovate-config.py"

# --- server-file.py on its own ----------------------------------------------------------------
fresh; before="$(state)"
put() { echo x | python3 -I -B "$REPO/scripts/server/server-file.py" "$srv" "$@" >"$tmp/out" 2>&1; }
for path in .git/config scaffold/README.md SCAFFOLD/README.md ../outside/file /etc/x a//b a/../b ""; do
  put write "$path" && bad "server-file.py refuses '$path'" || ok "server-file.py refuses '$path'"
done
ln -s "$tmp/outside" "$srv/linked"; ln -s "$tmp/outside/file" "$srv/linked-file"; mkdir "$srv/folder"
for path in linked/file linked/new linked-file folder; do
  for action in write remove executable; do
    put "$action" "$path" && bad "server-file.py: $action refuses $path" || ok "server-file.py: $action refuses $path"
  done
done
kept "server-file.py's refusals"
put write new/folder/file && [[ "$(cat "$srv/new/folder/file")" == x ]] && ok "server-file.py makes the folders it needs" || bad "server-file.py makes the folders it needs"
[[ -z "$(leftovers)" ]] && ok "server-file.py leaves no temporary file" || bad "server-file.py leaves no temporary file"

if (( fails )); then echo "$fails failure(s)"; exit 1; fi
echo "all server file write tests passed"
