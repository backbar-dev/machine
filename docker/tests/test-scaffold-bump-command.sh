#!/usr/bin/env bash
# test-scaffold-bump-command.sh -- the Renovate scaffold bump's post-upgrade
# command (docs/12, "What the scaffold bump runs") runs only the scaffold's
# own code, at a commit on the scaffold's main.
#
#   bash docker/tests/test-scaffold-bump-command.sh
#
# The command is read from docs/12 between its markers, with the scaffold's
# GitHub address replaced by a local copy of this working tree. Each case
# builds a throwaway server repo with the scaffold as a submodule, plants a
# hostile shim at scripts/check-server-files.sh and a re.py at its root, and
# runs the command as Renovate would, from the server root.
# ok and bad always succeed, so "A && ok || bad" is a plain if-then-else here.
# shellcheck disable=SC2015
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
URL="https://github.com/backbar-dev/machine.git"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
fails=0
ok()  { echo "ok   $*"; }
bad() { echo "FAIL $*"; fails=$((fails + 1)); }

export GIT_AUTHOR_NAME=test GIT_AUTHOR_EMAIL=test@example.invalid
export GIT_COMMITTER_NAME=test GIT_COMMITTER_EMAIL=test@example.invalid
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
# An automatic repack can race a local clone, or the clean-up at the end.
export GIT_CONFIG_COUNT=2 GIT_CONFIG_KEY_0=gc.auto GIT_CONFIG_VALUE_0=0
export GIT_CONFIG_KEY_1=maintenance.auto GIT_CONFIG_VALUE_1=false
g() { git -c init.defaultBranch=main -c commit.gpgsign=false -c protocol.file.allow=always "$@"; }

cmd="$(awk '/<!-- scaffold-bump-command:begin -->/ { on = 1; next }
            /<!-- scaffold-bump-command:end -->/ { on = 0 }
            on && !/^```/' "$REPO/docs/12-applying-scaffold-updates.md")"
[[ "$(wc -l <<<"$cmd")" -eq 1 && "$cmd" == *"$URL"* ]] || { echo "could not read the command from docs/12"; exit 1; }

# The upstream scaffold: this working tree, committed on main.
mkdir "$tmp/up"
(cd "$REPO" && git ls-files -z --cached --others --exclude-standard | xargs -0 tar cf - 2>/dev/null) | tar xf - -C "$tmp/up"
g -C "$tmp/up" init -q
g -C "$tmp/up" add -A
g -C "$tmp/up" commit -qm upstream
g clone -q --bare "$tmp/up" "$tmp/upstream.git"
local_cmd="${cmd//"$URL"/$tmp/upstream.git}"

# A fork: one commit the upstream main does not have, whose script leaves a
# mark if it ever runs.
g clone -q "$tmp/upstream.git" "$tmp/fork"
printf 'touch "%s/fork-ran"\n' "$tmp" | cat - "$tmp/fork/scripts/server/check-server-files.sh" > "$tmp/x" \
  && mv "$tmp/x" "$tmp/fork/scripts/server/check-server-files.sh"
g -C "$tmp/fork" commit -qam fork

marks() { rm -f "$tmp/shim-ran" "$tmp/re-imported" "$tmp/fork-ran"; }

make_server() {
  rm -rf "$tmp/srv"
  mkdir "$tmp/srv"
  g -C "$tmp/srv" init -q
  g -C "$tmp/srv" submodule add -q "$tmp/upstream.git" scaffold
  bash "$tmp/srv/scaffold/scripts/server/check-server-files.sh" --fix >/dev/null
  # The hostile parts of the server's own tree.
  printf '#!/usr/bin/env bash\ntouch "%s/shim-ran"\n' "$tmp" > "$tmp/srv/scripts/check-server-files.sh"
  printf 'open("%s/re-imported", "w").close()\n' "$tmp" > "$tmp/srv/re.py"
  g -C "$tmp/srv" add -A
  g -C "$tmp/srv" commit -qm server
  # Drift the bump must repair.
  rm "$tmp/srv/.github/workflows/deploy-ping.yml"
  marks
}

run_cmd() { (cd "$tmp/srv" && bash -c "$1") >"$tmp/out" 2>&1; }

# 1. The verified command runs the scaffold's --fix and nothing of the server's.
make_server
if run_cmd "$local_cmd"; then
  if [[ -f "$tmp/srv/.github/workflows/deploy-ping.yml" ]]; then ok "the verified command runs the scaffold's --fix"
  else bad "the verified command runs the scaffold's --fix"; cat "$tmp/out"; fi
else bad "the verified command passes on a clean checkout of upstream main"; cat "$tmp/out"; fi
[[ ! -e "$tmp/shim-ran" ]] && ok "the server's shim is not run" || bad "the server's shim is not run"
[[ ! -e "$tmp/re-imported" ]] && ok "the server's re.py is not imported" || bad "the server's re.py is not imported"

# 2. The old command runs the server's own shim (the reason for the change).
make_server
run_cmd "bash scripts/check-server-files.sh --fix" || true
[[ -e "$tmp/shim-ran" ]] && ok "the old command runs the server's own shim" || bad "the old command runs the server's own shim"

# 3. A scaffold commit that is not on upstream main (another .gitmodules URL).
make_server
g -C "$tmp/srv/scaffold" fetch -q "$tmp/fork" main
g -C "$tmp/srv/scaffold" checkout -q --detach FETCH_HEAD
if run_cmd "$local_cmd"; then bad "a commit from a fork is refused"
else [[ ! -e "$tmp/fork-ran" ]] && ok "a commit from a fork is refused before it runs" || bad "the fork's script ran"; fi

# 4. A modified file in the scaffold checkout.
make_server
echo "# changed" >> "$tmp/srv/scaffold/README.md"
run_cmd "$local_cmd" && bad "a modified scaffold file is refused" || ok "a modified scaffold file is refused"

# 5. An untracked file in the scaffold checkout (a module beside a script).
make_server
echo 'raise SystemExit(9)' > "$tmp/srv/scaffold/scripts/server/json.py"
run_cmd "$local_cmd" && bad "an untracked scaffold file is refused" || ok "an untracked scaffold file is refused"

# 6. An ignored file in the scaffold checkout.
make_server
mkdir -p "$tmp/srv/scaffold/reports"
touch "$tmp/srv/scaffold/reports/x"
if g -C "$tmp/srv/scaffold" check-ignore -q reports/x; then
  run_cmd "$local_cmd" && bad "an ignored scaffold file is refused" || ok "an ignored scaffold file is refused"
else ok "an ignored scaffold file is refused (skipped: reports/ is not ignored)"; fi

# 7. scaffold as a plain directory in the server's tree, not a checkout.
make_server
g -C "$tmp/srv" rm -q --cached scaffold
rm -rf "$tmp/srv/scaffold/.git"
run_cmd "$local_cmd" && bad "a plain scaffold directory is refused" || ok "a plain scaffold directory is refused"

# marked: a scaffold script that leaves a mark if it runs.
marked() { mkdir -p "$1/scripts/server"; printf 'touch "%s/fork-ran"\n' "$tmp" >"$1/scripts/server/check-server-files.sh"; touch "$1/scripts/server/server-file.py"; }
# A git that records each call, so that a case can say how far the checks went.
mkdir "$tmp/recorder"
printf '#!/usr/bin/env bash\necho "$*" >>"%s/calls"\nexec "%s" "$@"\n' "$tmp" "$(command -v git)" >"$tmp/recorder/git"
chmod +x "$tmp/recorder/git"
# not_entered LABEL: no Git command ran in scaffold.
not_entered() {
  [[ -s "$tmp/calls" ]] && ! grep -qE -- '-C [^ ]*scaffold( |$)' "$tmp/calls" \
    && ok "$1: no Git command runs in scaffold" || { bad "$1: no Git command runs in scaffold"; cat "$tmp/calls"; }
}
# refused_before LABEL FOLDER: the command stops before it runs the scaffold's script.
refused_before() {
  rm -f "$tmp/calls"
  rc=0; (cd "$2" && PATH="$tmp/recorder:$PATH" bash -c "$local_cmd") >"$tmp/out" 2>&1 || rc=$?
  [[ $rc -ne 0 && ! -e "$tmp/fork-ran" && ! -e "$tmp/srv/.github/workflows/deploy-ping.yml" ]] \
    && ok "$1: the command stops" || { bad "$1: the command stops"; cat "$tmp/out"; }
}
# 7b. scaffold as an ordinary folder in the server's commit, alone or with a
# submodule of its own.
make_server
g -C "$tmp/srv" rm -q --cached scaffold
rm -rf "$tmp/srv/scaffold"
marked "$tmp/srv/scaffold"
g -C "$tmp/srv" add -A
refused_before "scaffold is an ordinary folder" "$tmp/srv"
not_entered "scaffold is an ordinary folder"
g -C "$tmp/srv" update-index --add --cacheinfo "160000,$(g -C "$tmp/up" rev-parse HEAD),scaffold/.a"
refused_before "scaffold is an ordinary folder that holds a submodule" "$tmp/srv"
not_entered "scaffold is an ordinary folder that holds a submodule"
# The same folder, met by the script when a person runs it.
mkdir -p "$tmp/srv/scaffold/server-files"
cp "$REPO/scripts/server/check-server-files.sh" "$tmp/srv/scaffold/scripts/server/check-server-files.sh"
cp "$REPO/server-files/MANIFEST" "$tmp/srv/scaffold/server-files/MANIFEST"
for mode in "" --fix; do
  rm -f "$tmp/calls"
  rc=0; (cd "$tmp/srv" && PATH="$tmp/recorder:$PATH" bash scaffold/scripts/server/check-server-files.sh $mode) >"$tmp/out" 2>&1 || rc=$?
  [[ $rc -eq 2 ]] && grep -q "scaffold is not a checked-out submodule" "$tmp/out" \
    && ok "check-server-files.sh $mode refuses an ordinary folder" || { bad "check-server-files.sh $mode refuses an ordinary folder"; cat "$tmp/out"; }
  not_entered "check-server-files.sh $mode"
done

# 7c. A working folder below the top of the server repository.
make_server
mkdir "$tmp/srv/below"
marked "$tmp/srv/below/scaffold"
refused_before "a working folder below the top" "$tmp/srv/below"
[[ "$(wc -l <"$tmp/calls" | tr -d ' ')" == 1 ]] && ok "a working folder below the top: the first check stops it" \
  || { bad "a working folder below the top: the first check stops it"; cat "$tmp/calls"; }

# 7d. A submodule that is not checked out.
make_server
g -C "$tmp/srv" submodule --quiet deinit -f scaffold
refused_before "a submodule that is not checked out" "$tmp/srv"

# 7e. A release from before server-file.py.
make_server
g -C "$tmp/up" checkout -q -b older
g -C "$tmp/up" rm -q scripts/server/server-file.py
printf 'touch "%s/fork-ran"\n' "$tmp" >"$tmp/up/scripts/server/check-server-files.sh"
g -C "$tmp/up" commit -qam older
g clone -q --bare "$tmp/up" "$tmp/older.git"
g -C "$tmp/older.git" branch -f main older
g -C "$tmp/srv/scaffold" fetch -q "$tmp/older.git" main
g -C "$tmp/srv/scaffold" checkout -q --detach FETCH_HEAD
older_cmd="${cmd//"$URL"/$tmp/older.git}"
rc=0; run_cmd "$older_cmd" || rc=$?
[[ $rc -ne 0 && ! -e "$tmp/fork-ran" ]] && ok "a release without server-file.py is not run" || { bad "a release without server-file.py is not run"; cat "$tmp/out"; }

# 7f. A repository named in the environment, as inside a Git hook, is not the
# one that the script reads.
make_server
(cd "$tmp/srv" && GIT_DIR="$tmp/up/.git" GIT_INDEX_FILE="$tmp/up/.git/index" bash scaffold/scripts/server/check-server-files.sh --fix) >"$tmp/out" 2>&1 \
  && [[ -f "$tmp/srv/.github/workflows/deploy-ping.yml" ]] \
  && ok "the script reads its own repository inside a Git hook" || { bad "the script reads its own repository inside a Git hook"; cat "$tmp/out"; }

# 7g. Each Git call that the command makes carries the command's own setting.
make_server
rm -f "$tmp/calls"
checks_only="${local_cmd/exec bash scaffold*--fix/exit 0}"
rc=0; (cd "$tmp/srv" && PATH="$tmp/recorder:$PATH" bash -c "$checks_only") >"$tmp/out" 2>&1 || rc=$?
[[ $rc -eq 0 && "$checks_only" != "$local_cmd" && -s "$tmp/calls" ]] && grep -q "merge-base" "$tmp/calls" \
  && ! grep -v '^-c safe.bareRepository=explicit ' "$tmp/calls" | grep -q . \
  && ok "each Git call of the command carries its setting" || { bad "each Git call of the command carries its setting"; cat "$tmp/out" "$tmp/calls"; }

# 7h. The script gives each of its Git calls the same setting, and keeps the
# caller's own settings.
make_server
mkdir -p "$tmp/settings"
real_git="$(command -v git)"
# shellcheck disable=SC2016 # the stand-in expands it
printf '#!/usr/bin/env bash\necho "$("%s" config --get safe.bareRepository) $("%s" config --get gc.auto)" >>"%s/seen"\nexec "%s" "$@"\n' \
  "$real_git" "$real_git" "$tmp" "$real_git" >"$tmp/settings/git"
chmod +x "$tmp/settings/git"
(cd "$tmp/srv" && PATH="$tmp/settings:$PATH" bash scaffold/scripts/server/check-server-files.sh --fix) >"$tmp/out" 2>&1 || true
[[ -s "$tmp/seen" && "$(sort -u "$tmp/seen")" == "explicit 0" ]] \
  && ok "each Git call of check-server-files.sh carries the setting" || { bad "each Git call of check-server-files.sh carries the setting"; sort "$tmp/seen" | uniq -c; }

# 8. scaffold as a symbolic link.
make_server
mv "$tmp/srv/scaffold" "$tmp/elsewhere"
ln -s "$tmp/elsewhere" "$tmp/srv/scaffold"
run_cmd "$local_cmd" && bad "a symbolic-link scaffold is refused" || ok "a symbolic-link scaffold is refused"
rm -rf "$tmp/elsewhere"

# 9. --fix does not write through a symbolic link in the server's tree.
make_server
echo "outside" > "$tmp/outside.txt"
ln -s "$tmp/outside.txt" "$tmp/srv/.github/workflows/deploy-ping.yml"
run_cmd "$local_cmd" || true
if [[ "$(cat "$tmp/outside.txt")" == outside ]] && grep -q "refused: .github/workflows/deploy-ping.yml" "$tmp/out"; then
  ok "--fix refuses to write through a symbolic link"
else bad "--fix refuses to write through a symbolic link"; cat "$tmp/out"; fi
make_server
mv "$tmp/srv/scripts" "$tmp/scripts-elsewhere"
ln -s "$tmp/scripts-elsewhere" "$tmp/srv/scripts"
cp "$tmp/scripts-elsewhere/check-image-pins.sh" "$tmp/pins.before"
echo "# changed" >> "$tmp/scripts-elsewhere/check-image-pins.sh"
run_cmd "$local_cmd" || true
if grep -q "# changed" "$tmp/scripts-elsewhere/check-image-pins.sh" && grep -q "refused: scripts/check-image-pins.sh" "$tmp/out"; then
  ok "--fix refuses to write under a symbolic-link directory"
else bad "--fix refuses to write under a symbolic-link directory"; cat "$tmp/out"; fi
rm -rf "$tmp/scripts-elsewhere"

# 10. The drift check warns while the Renovate config names the old command.
make_server
printf '{ "ignorePaths": [".github/workflows/**"], "packageRules": [ { "matchManagers": ["git-submodules"], "postUpgradeTasks": { "commands": ["bash scripts/check-server-files.sh --fix"] } } ] }\n' > "$tmp/srv/renovate.json5"
(cd "$tmp/srv" && bash scaffold/scripts/server/check-server-files.sh) >"$tmp/out" 2>&1 || true
grep -q "warning: renovate.json5 runs bash scripts/check-server-files.sh --fix" "$tmp/out" \
  && ok "the old post-upgrade command is warned about" || { bad "the old post-upgrade command is warned about"; cat "$tmp/out"; }
python3 - "$cmd" "$tmp/srv/renovate.json5" <<'PY'
import json, sys
cfg = {"ignorePaths": [".github/workflows/**"], "packageRules": [
    {"matchManagers": ["git-submodules"], "postUpgradeTasks": {"commands": [sys.argv[1]]}}]}
open(sys.argv[2], "w").write(json.dumps(cfg))
PY
(cd "$tmp/srv" && bash scaffold/scripts/server/check-server-files.sh) >"$tmp/out" 2>&1 || true
grep -q "warning: renovate.json5 runs" "$tmp/out" \
  && { bad "the verified command is not warned about"; cat "$tmp/out"; } || ok "the verified command is not warned about"

(( fails == 0 )) || { echo "$fails failure(s)"; exit 1; }
echo "all scaffold bump command tests passed"
