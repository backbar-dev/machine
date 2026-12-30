#!/usr/bin/env bash
# check-server-files.sh -- keep a server repo's copies of the shared files in
# step with the scaffold's canonical set (scaffold/server-files/).
#
# The scaffold is a submodule, so everything under scaffold/ follows the
# pointer by itself. A few files cannot live there: GitHub reads workflows only
# from the repository's own .github/, and the scripts/ shims give operators the
# same `bash scripts/<name>` commands on every server. This check compares
# those copies with the canonical set and fails CI on drift, so a pointer bump
# carries the tooling to every server.
#
#   bash scripts/check-server-files.sh          report drift, exit 1 if any
#   bash scripts/check-server-files.sh --fix    write the canonical copies
#
# server-files/MANIFEST lists each file and how closely it must match. Beyond
# the manifest, the check holds three things --fix cannot write for a server:
# the .gitignore must still ignore the secret paths
# after any lines the server adds below the canonical block; a workflow the
# manifest does not name is listed, and refused if it runs on
# pull_request_target; and .scaffold-server.yml must carry only the known
# keys with values the shared CI can act on, since a value it cannot read
# would silently turn a check off.
#
# The rendered files (each backbar.yaml copy's own, and .generated/caddy) are
# held to a fresh render by this scaffold's renderers in the same way
# (render-server.py). --fix writes them last. If a renderer refuses, --fix
# leaves every rendered file as it was, keeps what it wrote before, and exits 1,
# so that the Renovate pull request opens and shows the reason (docs/12, "What
# the scaffold bump runs").
#
# The shared CI runs this script from the scaffold submodule directly, not
# through the server's scripts/ shim, so the shim is compared and never
# executed before it has been checked.
set -euo pipefail
# The braces make bash read the whole script before it runs any of it.
{

ROOT_DIR="${SERVER_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)}"
CANON="$ROOT_DIR/scaffold/server-files"
MANIFEST="$CANON/MANIFEST"
fix=0; [[ "${1:-}" == "--fix" ]] && fix=1

[[ -f "$MANIFEST" ]] || { echo "check-server-files: $MANIFEST not found; is the scaffold submodule checked out?" >&2; exit 2; }

# Git uses only an ordinary checkout here, in this script and in every program
# it starts. The setting is added after any that the caller passes in the same
# way, and a repository that the caller's own Git command named is forgotten.
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR GIT_OBJECT_DIRECTORY GIT_PREFIX
git_settings="${GIT_CONFIG_COUNT:-0}"
export "GIT_CONFIG_KEY_$git_settings=safe.bareRepository" "GIT_CONFIG_VALUE_$git_settings=explicit"
export GIT_CONFIG_COUNT=$((git_settings + 1))

# scaffold must be the server repository's submodule, checked out, before any
# Git command or program runs in it.
scaffold_is_submodule() {
  local top entry prefix tab=$'\t'
  [[ ! -L "$ROOT_DIR/scaffold" ]] || return 1
  top="$(git -C "$ROOT_DIR" rev-parse --show-toplevel 2>/dev/null)" || return 1
  [[ "$top" == "$(cd "$ROOT_DIR" && pwd -P)" ]] || return 1
  entry="$(git -C "$ROOT_DIR" ls-files -s -- scaffold)" || return 1
  [[ "$entry" =~ ^160000\ [0-9a-f]+\ 0${tab}scaffold$ ]] || return 1
  prefix="$(git -C "$ROOT_DIR/scaffold" rev-parse --show-prefix 2>/dev/null)" || return 1
  [[ -z "$prefix" ]]
}
scaffold_is_submodule || {
  echo "check-server-files: refused: scaffold is not a checked-out submodule of this repository. Run 'git submodule update --init scaffold' at the top of the server repository, then run this again. After a merge conflict in scaffold, first run 'git add scaffold'." >&2
  exit 2
}

# --fix writes in the server repository and runs programs from the scaffold.
# Before it runs one, and at the end, the scaffold must still be as it was
# checked out. A file git ignores there, such as Python's bytecode, may be
# present from the start, but none may appear.
scaffold_state() { git --no-optional-locks -C "$ROOT_DIR/scaffold" status --porcelain --ignored --untracked-files=all; }
if (( fix )); then scaffold_ignored="$(scaffold_state | grep '^!!' || true)"; fi
scaffold_unchanged() {
  (( fix )) || return 0
  local now
  now="$(scaffold_state)" || now="git could not read its state"
  [[ "$now" == "$scaffold_ignored" ]] && return 0
  {
    echo "check-server-files: refused: the scaffold checkout has changes of its own, so nothing more was run from it:"
    head -n 10 <<<"$now" | sed 's/^/  /'
    echo "If the changes are yours, keep them first with: git -C scaffold stash --include-untracked"
    echo "To put it back, which discards every change in scaffold/, run:"
    echo "  git -C scaffold restore --staged --worktree . && git -C scaffold clean -fdx"
    echo "Then review 'git status' in the server repository before you run --fix again."
  } >&2
  exit 1
}
scaffold_unchanged

# The Machine release a server runs is the tag on the shared preset in its
# Renovate config. Renovate moves only that tag, once the release is old
# enough (docs/12, "How a server follows Machine"), and --fix moves the
# scaffold to exactly the tag's commit, then runs again from that checkout to
# write the callers and shared files. The commit must be on Machine's main,
# fetched from its fixed address whatever .gitmodules names, and must descend
# from the scaffold's current commit.
MACHINE_URL="https://github.com/backbar-dev/machine.git"
PRESET_TAG_RE='github>backbar-dev/machine//renovate/[A-Za-z0-9_-]+\.json5#v[0-9]{4}\.[0-9]{2}\.[0-9]{2}(\.[0-9]+)?'
preset_tag() {
  local c
  for c in renovate.json5 renovate.json .github/renovate.json5 .github/renovate.json .renovaterc .renovaterc.json; do
    if [[ -f "$ROOT_DIR/$c" ]]; then
      { grep -oE "$PRESET_TAG_RE" "$ROOT_DIR/$c" || true; } | head -n1 | sed 's/.*#//'
      return
    fi
  done
}
if (( fix )); then
  want="$(preset_tag)"
  sc="$ROOT_DIR/scaffold"
  if [[ -n "$want" ]]; then
    if git -C "$sc" fetch --quiet --no-tags "$MACHINE_URL" "+refs/heads/main:refs/remotes/machine/main" "+refs/tags/$want:refs/tags/$want" 2>/dev/null; then
      target="$(git -C "$sc" rev-parse --verify "refs/tags/$want^{commit}")"
      current="$(git -C "$sc" rev-parse HEAD)"
      # A scaffold already past the tag (a pointer bumped by hand) stays,
      # and the tag is written from it below.
      if [[ "$target" != "$current" ]] && ! git -C "$sc" merge-base --is-ancestor "$target" "$current"; then
        if ! git -C "$sc" merge-base --is-ancestor "$target" refs/remotes/machine/main; then
          echo "check-server-files: refused: $want is not on Machine's main" >&2; exit 1
        fi
        if ! git -C "$sc" merge-base --is-ancestor "$current" "$target"; then
          echo "check-server-files: refused: $want does not descend from the scaffold's commit $current" >&2; exit 1
        fi
        # Only a stable, immutable release that the Release workflow on Machine's
        # main published for exactly this commit, and long enough ago, counts
        # (machine-release.py). A release that could not be read is refused
        # too, and the message says so. The wait is 3 days, the same as the
        # preset's. It is 0 when the server's Renovate config on origin/main,
        # never the proposed branch, extends the demo preset alone, or when
        # the release's own upgrade note, one added since the release before
        # it and read from Machine's tree, says "Urgent: yes".
        base_cfg=""
        for c in renovate.json5 renovate.json .github/renovate.json5 .github/renovate.json .renovaterc .renovaterc.json; do
          if base_cfg="$(git -C "$ROOT_DIR" show "refs/remotes/origin/main:$c" 2>/dev/null)"; then break; fi
          base_cfg=""
        done
        # The release before this one needs every tag. If the tags cannot be
        # fetched, the urgent check is skipped and the wait stays.
        previous=""
        if git -C "$sc" fetch --quiet --no-tags "$MACHINE_URL" "+refs/tags/v*:refs/tags/v*" 2>/dev/null; then
          previous="$(git -C "$sc" describe --first-parent --tags --abbrev=0 --match 'v[0-9]*' "$target^" 2>/dev/null || true)"
        fi
        scaffold_unchanged
        if ! python3 -I -B - "$want" "$target" "$sc" "$previous" "$base_cfg" <<'PY'
import datetime, json, os, runpy, subprocess, sys
want, target, sc, previous, base_cfg = sys.argv[1:6]
machine = runpy.run_path(os.path.join(sc, "scripts/server/machine-release.py"))
try:
    release, _ = machine["fetch"](want, os.environ.get("MACHINE_RELEASE_API", machine["RELEASE_API"]))
except machine["Stop"] as stop:
    sys.exit(f"check-server-files: refused: {stop}")
days = machine["WAIT_DAYS"]
try:
    presets = runpy.run_path(os.path.join(sc, "scripts/server/presets.py"))
    refs = [m.group(1) for r in json.loads(presets["strip_json5"](base_cfg)).get("extends", [])
            if isinstance(r, str) and (m := presets["PRESET_REF"].match(r))]
    if [r for r in refs if r in ("server.json5", "server-demo.json5")] == ["server-demo.json5"]:
        days = 0
except Exception:
    pass
try:
    if not previous:
        raise ValueError("no earlier release")
    header = (release.get("body") or "").partition("\n")[0].rstrip("\r")
    parser = os.path.join(sc, "scripts/server/urgent-note.py")
    notes = subprocess.run([sys.executable, "-I", "-B", parser, "release", previous, target, header],
                           cwd=sc, capture_output=True, text=True, timeout=120)
    if notes.returncode == 0 and notes.stdout.strip() == "yes":
        days = 0
except Exception:
    pass
try:
    now = datetime.datetime.now(datetime.timezone.utc)
    machine["require"](release, want, target, days, now)
    machine["released_from_main"](release, target, now, os.environ.get("MACHINE_ACTIONS_API", machine["ACTIONS_API"]))
except machine["Stop"] as stop:
    sys.exit(f"check-server-files: refused: {stop}")
PY
        then
          exit 1
        fi
        scaffold_unchanged
        git -C "$sc" checkout --quiet --detach "$target"
        scaffold_unchanged
        echo "check-server-files: moved the scaffold to $want ($target)"
        exec bash "$sc/scripts/server/check-server-files.sh" --fix
      fi
    else
      echo "check-server-files: warning: $want could not be fetched from $MACHINE_URL, so the scaffold was not moved to it" >&2
    fi
  fi
fi

scaffold_commit="$(git -C "$ROOT_DIR/scaffold" rev-parse HEAD 2>/dev/null || true)"
[[ -n "$scaffold_commit" ]] || { echo "check-server-files: cannot read the scaffold submodule commit" >&2; exit 2; }

drift=0
hand=0
note() { echo "check-server-files: $*"; }

# Every path --fix writes must be an ordinary file, or absent, in ordinary
# folders. The check reports any other path in both modes, and server-file.py,
# which makes every change, refuses it again. The Renovate scaffold bump runs
# --fix in the bump branch (docs/12, "What the scaffold bump runs"), so the
# server's tree must not choose where the canonical copies land.
unusual_path() {
  local rel="$1" part acc="$ROOT_DIR" parts
  IFS='/' read -r -a parts <<<"$rel"
  for part in "${parts[@]}"; do
    acc="$acc/$part"
    if [[ -L "$acc" ]]; then
      note "refused: $rel is, or sits under, a symbolic link; replace the link with the file itself (--fix does not write through a link)"
      return 0
    fi
    [[ -e "$acc" ]] || return 1
    if [[ "$acc" == "$ROOT_DIR/$rel" ]]; then
      [[ -f "$acc" ]] && return 1
    elif [[ -d "$acc" ]]; then
      continue
    fi
    note "refused: ${acc#"$ROOT_DIR"/} is not an ordinary $([[ "$acc" == "$ROOT_DIR/$rel" ]] && echo file || echo folder); replace it by hand"
    return 0
  done
}
# change ACTION PATH [OPTION]: one change to the server repository. A write
# reads the content from stdin.
change() {
  scaffold_unchanged
  python3 -I -B "$ROOT_DIR/scaffold/scripts/server/server-file.py" "$ROOT_DIR" "$@" || { hand=1; return 1; }
}
# copy SOURCE PATH: SOURCE as it stands, executable if SOURCE is.
copy() {
  if [[ -x "$1" ]]; then change write "$2" --executable <"$1"; else change write "$2" <"$1"; fi
}

# The canonical workflow callers name the scaffold as SCAFFOLD_REPO at
# SCAFFOLD_COMMIT. The server copy names the repository its .gitmodules
# fetches the scaffold from, at the commit its submodule is at, so moving the
# scaffold to another owner is one change to .gitmodules followed by --fix.
# GitHub Actions does not follow a moved repository's redirect for a reusable
# workflow, which is why the caller cannot keep naming the old owner. The
# URL is read in the forms the release tree accepts (vps-release,
# normalise_scaffold_url). Anything else, such as a local path in a test, is
# given the scaffold's home.
DEFAULT_SCAFFOLD_REPO="backbar-dev/machine"
scaffold_url="$(git config --file "$ROOT_DIR/.gitmodules" --get submodule.scaffold.url 2>/dev/null || true)"
if [[ "$scaffold_url" =~ ^(git@github\.com:|ssh://git@github\.com/|https://github\.com/)([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)$ ]]; then
  scaffold_repo="${BASH_REMATCH[2]%.git}"
else
  scaffold_repo="$DEFAULT_SCAFFOLD_REPO"
fi
render_ref() { sed "s#SCAFFOLD_REPO/\(.*\)@SCAFFOLD_COMMIT#${scaffold_repo}/\1@${scaffold_commit}#" "$1"; }

while read -r kind path; do
  [[ -z "$kind" || "$kind" == \#* ]] && continue
  src="$CANON/$path"; dst="$ROOT_DIR/$path"
  # A file the scaffold used to ship and no longer does: a pointer bump
  # cannot delete it, so the check fails while it remains and --fix removes it.
  if [[ "$kind" == retired ]]; then
    if [[ -e "$dst" || -L "$dst" ]]; then
      note "retired: $path (the scaffold no longer ships it)"; drift=$((drift + 1))
      if unusual_path "$path"; then hand=1
      elif (( fix )) && change remove "$path" </dev/null; then note "  removed"; fi
    fi
    continue
  fi
  [[ -f "$src" ]] || { note "manifest names $path but the canonical copy is missing"; drift=$((drift + 1)); hand=1; continue; }
  if unusual_path "$path"; then
    drift=$((drift + 1)); hand=1
    continue
  fi
  case "$kind" in
    exact|optional)
      if [[ ! -f "$dst" ]]; then
        [[ "$kind" == optional ]] && continue
        note "missing: $path"; drift=$((drift + 1))
        if (( fix )) && copy "$src" "$path"; then note "  written"; fi
      elif ! cmp -s "$src" "$dst"; then
        note "differs: $path"; drift=$((drift + 1))
        if (( fix )) && copy "$src" "$path"; then note "  written"; fi
      fi
      ;;
    ref)
      want="$(render_ref "$src")"
      if [[ ! -f "$dst" ]] || [[ "$(cat "$dst")" != "$want" ]]; then
        if [[ -f "$dst" ]] && grep -q '/\.github/workflows/.*@[0-9a-f]\{40\}' "$dst" \
           && ! grep -q "@${scaffold_commit}" "$dst"; then
          note "differs: $path (its scaffold ref is not the submodule commit ${scaffold_commit:0:7})"
        elif [[ -f "$dst" ]] && ! grep -qF "uses: ${scaffold_repo}/" "$dst"; then
          note "differs: $path (it does not name ${scaffold_repo}, the scaffold repository in .gitmodules)"
        else
          note "differs: $path"
        fi
        drift=$((drift + 1))
        if (( fix )) && change write "$path" <<<"$want"; then note "  written"; fi
      fi
      ;;
    block)
      if [[ ! -f "$dst" ]]; then
        note "missing: $path"; drift=$((drift + 1))
        if (( fix )) && copy "$src" "$path"; then note "  written"; fi
      elif ! python3 -I -B - "$src" "$dst" <<'PY'
import sys
canon, dst = open(sys.argv[1]).read(), open(sys.argv[2]).read()
sys.exit(0 if canon.strip("\n") in dst else 1)
PY
      then
        note "differs: $path (the canonical block is not present verbatim)"; drift=$((drift + 1))
        if (( fix )) && change write "$path" < <(cat "$src"; echo; echo "# --- lines below are this server's own ---"; cat "$dst"); then
          note "  canonical block prepended; review the merged file"
        fi
      fi
      # The block being present is not the same as the block holding: a later
      # line such as "!.env" un-ignores what it ignores. Ask git whether the
      # paths the block exists for are still ignored, with the operator's own
      # global excludes set aside so the answer is the repository's alone.
      if [[ "$path" == .gitignore && -f "$dst" ]]; then
        for canary in .env apps/x/.env apps/x/db/.env backup/config.env backup/services/x.env \
                      recovery-bundle-x.tar.gz.enc .recovery-bundle-last docker-compose.override.yml ansible/hosts; do
          if ! git -C "$ROOT_DIR" -c core.excludesFile=/dev/null check-ignore -q --no-index -- "$canary"; then
            note "differs: $path ($canary is not ignored; a line below the canonical block un-ignores it, and --fix cannot remove that line)"; drift=$((drift + 1)); hand=1
          fi
        done
      fi
      ;;
    seed)
      if [[ ! -f "$dst" ]]; then
        note "missing: $path (seed)"; drift=$((drift + 1))
        if (( fix )) && copy "$src" "$path"; then note "  seeded; edit it for this server"; fi
      fi
      ;;
    *) note "unknown kind '$kind' in MANIFEST"; drift=$((drift + 1)) ;;
  esac
done < "$MANIFEST"

# The assistant guidance (CLAUDE.md, AGENTS.md) is the first file an
# assistant reads and the most authoritative-looking. Guidance written for the
# retired model (plaintext .env files on the box, /opt/deploy as a git
# checkout that pulls) leads it to write plaintext secrets on the server, so
# a phrase from that model fails the check. --fix cannot rewrite a server's
# own guidance; Theatre's AGENTS.md is the reference.
for doc in CLAUDE.md AGENTS.md; do
  [[ -f "$ROOT_DIR/$doc" ]] || continue
  while IFS='|' read -r phrase why; do
    if grep -qF -- "$phrase" "$ROOT_DIR/$doc"; then
      note "stale: $doc says \"$phrase\", which $why. Rewrite that part for SOPS and the release tree (the server-instance-template's AGENTS.md is the reference)."; drift=$((drift + 1)); hand=1
    fi
  done <<'RETIRED'
set to mode 600 on the server by|describes .env files kept in plaintext on the server; secrets are SOPS files under secrets/ (docs/13)
per-app `.env` files (gitignored|describes plaintext .env files; secrets are SOPS files under secrets/ (docs/13)
is a clone of this repo|describes /opt/deploy as a checkout; under the release tree it is a link to a root-owned release (docs/15)
git pull --recurse-submodules|describes the retired pull-to-deploy; the server fetches and verifies each signed commit (docs/15)
docs/01`–`12|points at a docs range that stops before secrets, the release tree and working on a server (docs/13–16)
live **only here**|says runtime secrets exist only on the server; they are SOPS files in the repo (docs/13)
RETIRED
done

# Two files are printed by new-server from the scaffold's strings: the
# person's guide and the assistant's example answers. A server that keeps
# either must keep it exactly as new-server prints it, so the wording the
# owner approved is the wording a person reads; --fix prints it again.
for gen in "SETTING-UP.md guide" "new-server.example.yaml example"; do
  read -r file cmd <<<"$gen"
  [[ -e "$ROOT_DIR/$file" || -L "$ROOT_DIR/$file" ]] || continue
  if unusual_path "$file"; then drift=$((drift + 1)); hand=1; continue; fi
  scaffold_unchanged
  want="$(SERVER_ROOT="$ROOT_DIR" python3 -B "$ROOT_DIR/scaffold/scripts/server/new-server" "$cmd" 2>/dev/null)" || {
    note "could not run new-server $cmd to check $file"; drift=$((drift + 1)); continue; }
  if [[ "$want" != "$(cat "$ROOT_DIR/$file")" ]]; then
    note "differs: $file is not what scripts/new-server $cmd prints"; drift=$((drift + 1))
    if (( fix )) && change write "$file" <<<"$want"; then note "  written"; fi
  fi
done

# Shims must stay executable, or `scripts/<name>` stops working for operators.
for f in "$ROOT_DIR"/scripts/*.sh "$ROOT_DIR"/scripts/*.py; do
  [[ -f "$f" && ! -L "$f" && ! -L "$ROOT_DIR/scripts" ]] || continue
  grep -q 'canonical copy lives in the scaffold' "$f" || continue
  if [[ ! -x "$f" ]]; then note "not executable: ${f#"$ROOT_DIR"/}"; drift=$((drift + 1)); if (( fix )); then change executable "${f#"$ROOT_DIR"/}" </dev/null || true; fi; fi
done

# A workflow the manifest does not name is this server's own. It is listed,
# with any write permission it asks for, so a reviewer sees it beside the
# scaffold's set; one that runs on pull_request_target (pull-request code
# with the base branch's secrets and permissions) is refused, since nothing
# in the estate needs that trigger.
manifest_paths="$(awk '$1 !~ /^#/ && NF == 2 {print $2}' "$MANIFEST")"
for wf in "$ROOT_DIR"/.github/workflows/*.yml "$ROOT_DIR"/.github/workflows/*.yaml; do
  [[ -f "$wf" ]] || continue
  rel="${wf#"$ROOT_DIR"/}"
  grep -qxF -- "$rel" <<<"$manifest_paths" && continue
  if grep -qE '^[^#]*\bpull_request_target\b' "$wf"; then
    note "refused: $rel is not in the scaffold's manifest and runs on pull_request_target"; drift=$((drift + 1)); hand=1
    continue
  fi
  writes="$(grep -oE '^[[:space:]]*[a-z-]+:[[:space:]]*write(-all)?' "$wf" | sed -E 's/^[[:space:]]+//' | sort -u | paste -sd, - || true)"
  note "note: $rel is this server's own workflow (not in the scaffold's manifest)${writes:+; it asks for: $writes}"
done

# .scaffold-server.yml is seeded once and then the server's own, so its
# content is not compared, but the shared CI reads it with a plain parser
# and acts only on exact values: "secrets_sops: yes" would turn the SOPS
# check off without a word. Refuse anything the CI would not act on.
cfg="$ROOT_DIR/.scaffold-server.yml"
if [[ -f "$cfg" ]]; then
  if ! cfg_errors="$(python3 -I -B - "$cfg" <<'PY'
import re, sys
booleans = ("gateway_chain", "image_provenance", "secrets_sops", "egress_enforced", "app_uids",
            "declarations_enforced", "image_signing_enforced")
known = set(booleans) | {"gateway_ref", "gateway_repo", "first_party_owners", "egress_subnet_pool", "app_uid_base"}
values, errors = {}, []
for n, raw in enumerate(open(sys.argv[1]), 1):
    line = raw.split("#", 1)[0].rstrip()
    if not line.strip():
        continue
    m = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*):\s*(.*?)\s*", line)
    if not m:
        errors.append(f"line {n}: not a 'key: value' line")
        continue
    key, value = m.group(1), m.group(2).strip("'\"")
    if key not in known:
        errors.append(f"line {n}: unknown key '{key}' (known: {', '.join(sorted(known))})")
        continue
    if key in values:
        errors.append(f"line {n}: '{key}' is set twice")
    values[key] = value
    if key in booleans and value not in ("true", "false"):
        errors.append(f"line {n}: '{key}' must be exactly true or false, not '{value}'")
    if key == "gateway_ref" and value and not re.fullmatch(r"[0-9a-f]{40}", value):
        errors.append(f"line {n}: gateway_ref must be a 40-character commit hash, not '{value}'")
    if key == "gateway_repo" and value not in ("uppertoe/vps-scaffold-auth", "backbar-dev/interlock"):
        errors.append(f"line {n}: gateway_repo must name uppertoe/vps-scaffold-auth or backbar-dev/interlock")
for owner in re.split(r"[\s,]+", values.get("first_party_owners", "").strip()):
    if owner and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", owner):
        errors.append(f"first_party_owners holds '{owner}', which is not a GitHub owner name; separate owners with spaces")
pool = values.get("egress_subnet_pool", "")
if pool and not re.fullmatch(r"(\d{1,3}\.){3}\d{1,3}/(1[6-9]|2[0-8])", pool):
    errors.append(f"egress_subnet_pool must be an IPv4 network from /16 to /28, such as 10.231.0.0/16, not '{pool}'")
base = values.get("app_uid_base", "")
if base and not (base.isdigit() and 60578 <= int(base) <= 61183):
    errors.append(f"app_uid_base must be a number from 60578 to 61183, above every login account's uid and below systemd's dynamic users, not '{base}'")
if values.get("gateway_chain") == "true" and not values.get("gateway_ref"):
    errors.append("gateway_chain is true but gateway_ref names no commit; the suite would run from a moving branch")
print("\n".join(errors))
sys.exit(1 if errors else 0)
PY
  )"; then
    while IFS= read -r line; do note "invalid: .scaffold-server.yml: $line"; done <<<"$cfg_errors"
    note "  (--fix does not edit this file; correct it by hand)"
    drift=$((drift + 1)); hand=1
  fi
fi

# The server's Renovate config is its own, but two things in it break the
# shared files or the update pipeline (check-renovate-config.py says which):
# a managed workflow that Renovate may edit, and an age requirement on digest
# updates. Only a managed workflow with an action reference can be bumped, so
# only those must be listed in ignorePaths.
renovate_cfg=""
for c in renovate.json5 renovate.json .github/renovate.json5 .github/renovate.json .renovaterc .renovaterc.json; do
  [[ -f "$ROOT_DIR/$c" ]] && { renovate_cfg="$c"; break; }
done
if [[ -n "$renovate_cfg" ]]; then
  # A workflow Renovate must leave alone is listed in ignorePaths. A ref
  # workflow is the opposite: it names the scaffold commit, and the Renovate
  # scaffold bump moves that commit in its own pull request (the preset's
  # custom manager), so it must not be ignored and a manager must cover it.
  # The hosted Renovate app cannot run --fix after the bump, so nothing else
  # could bring the commit into step.
  managed_args=()
  while read -r kind path; do
    [[ "$kind" == exact || "$kind" == ref || "$kind" == optional ]] || continue
    [[ "$path" == .github/workflows/* ]] || continue
    [[ "$kind" == optional && ! -f "$ROOT_DIR/$path" ]] && continue
    grep -qE '^[[:space:]]*-?[[:space:]]*uses:[[:space:]]*[^[:space:].]' "$CANON/$path" || continue
    if [[ "$kind" == ref ]]; then managed_args+=(--bumped-workflow "$path"); else managed_args+=(--managed-workflow "$path"); fi
  done < "$MANIFEST"
  # The release tag on the scaffold presets the config extends must be the
  # scaffold's own; --fix writes it, and nothing else in the config, unless
  # the file is, or sits under, a symbolic link.
  renovate_args=(--scaffold-dir scaffold)
  if (( fix )); then
    if unusual_path "$renovate_cfg"; then
      drift=$((drift + 1)); hand=1
    else
      renovate_args+=(--fix)
    fi
  fi
  scaffold_unchanged
  renovate_status=0
  renovate_out="$(cd "$ROOT_DIR" && python3 -I -B scaffold/scripts/server/check-renovate-config.py "$renovate_cfg" ${managed_args[@]+"${managed_args[@]}"} "${renovate_args[@]}")" || renovate_status=$?
  if (( renovate_status )); then
    while IFS= read -r line; do note "differs: ${line#check-renovate-config: }"; done <<<"$renovate_out"
    note "  (--fix writes only the release tag on the scaffold presets; correct anything else in the Renovate config by hand)"
    drift=$((drift + 1)); hand=1
  elif [[ -n "$renovate_out" ]]; then
    while IFS= read -r line; do note "${line#check-renovate-config: }"; done <<<"$renovate_out"
  fi
fi

# The scaffold gitlink must be the commit of the release the preset tag names.
# A later commit on Machine's main is a correction taken before its release,
# and only gives a warning. Anything else fails.
want="$(preset_tag)"
if [[ -n "$want" ]] && ! git -C "$ROOT_DIR/scaffold" rev-parse -q --verify "refs/tags/$want^{commit}" >/dev/null 2>&1; then
  git -C "$ROOT_DIR/scaffold" fetch --quiet --no-tags "$MACHINE_URL" "+refs/tags/$want:refs/tags/$want" 2>/dev/null || true
fi
if [[ -n "$want" ]]; then
  if ! tagged="$(git -C "$ROOT_DIR/scaffold" rev-parse -q --verify "refs/tags/$want^{commit}" 2>/dev/null)"; then
    note "differs: the preset tag $want could not be read from $MACHINE_URL, so the scaffold gitlink could not be compared with it. Run the check again when the network is available."
    drift=$((drift + 1)); hand=1
  elif [[ "$tagged" == "$scaffold_commit" ]]; then :
  elif git -C "$ROOT_DIR/scaffold" fetch --quiet --no-tags "$MACHINE_URL" "+refs/heads/main:refs/remotes/machine/main" 2>/dev/null \
    && git -C "$ROOT_DIR/scaffold" merge-base --is-ancestor "$tagged" "$scaffold_commit" \
    && git -C "$ROOT_DIR/scaffold" merge-base --is-ancestor "$scaffold_commit" refs/remotes/machine/main; then
    note "warning: the scaffold is at $scaffold_commit on Machine's main, ahead of the preset tag $want."
  else
    note "differs: the scaffold is at $scaffold_commit, but the preset tag $want names $tagged. Run bash scripts/check-server-files.sh --fix, which moves the scaffold to the tag."
    drift=$((drift + 1))
  fi
fi

# The files that the scaffold's renderers write. The scaffold is at its final
# commit here, so these are the new release's renderers.
render_args=(--root "$ROOT_DIR"); (( fix )) && render_args+=(--fix)
scaffold_unchanged
render_status=0
render_out="$(python3 -I -B "$ROOT_DIR/scaffold/scripts/server/render-server.py" "${render_args[@]}")" || render_status=$?
case "$render_status" in
  0|4)
    while IFS= read -r line; do
      [[ -n "$line" ]] || continue
      note "$line"
      [[ "$line" != "differs: "* ]] || drift=$((drift + 1))
    done <<<"$render_out"
    ;;
  3)
    if (( fix )); then render_status=2; else note "warning: the rendered files were not compared here: $render_out"; fi
    ;;
  *) render_status=2 ;;
esac
# These two files are the access summary: each site's rules and each app's
# roles. The merge gate leaves a Renovate pull request that changes either for a
# person. --fix ends with exit status 1 after it has written everything, so that
# the pull request says so and names the files (docs/12, "The rendered files").
reach=""
if (( fix )) && was="$(git -C "$ROOT_DIR" rev-parse -q --verify HEAD:scaffold)" && [[ "$was" != "$scaffold_commit" ]]; then
  reach="$(sed -nE 's#^differs: (\.generated/caddy/([^/ ]+/)?(route-access|app-roles)\.tsv) .*#\1#p' <<<"$render_out" | paste -sd' ' -)"
fi
if (( render_status == 2 )); then
  while IFS= read -r line; do note "refused: ${line:-the renderer gave no reason}"; done <<<"$render_out"
  note "  (no rendered file was changed; correct the lines above by hand, then run --fix again)"
  drift=$((drift + 1)); hand=1
fi

# The Renovate scaffold bump used to run the server's own shim
# (scripts/check-server-files.sh) in the fleet runner, with a token that
# reaches the owner's other server repositories. docs/12 ("What the scaffold
# bump runs") gives the verified command that replaces it. This is a
# warning, never drift, because the runner's allow-list has to change with it.
if [[ -n "$renovate_cfg" ]] && grep -qE '"bash scripts/check-server-files\.sh --fix"' "$ROOT_DIR/$renovate_cfg"; then
  note "warning: $renovate_cfg runs bash scripts/check-server-files.sh --fix after a scaffold bump, which runs this repository's own copy of the shim with the Renovate runner's token. Replace it with the verified command in scaffold/docs/12-applying-scaffold-updates.md (\"What the scaffold bump runs\"), once the runner's allow-list accepts it."
fi

# The server's own markers that the app declaration check reads
# (check-app-declarations.py, docs/04 "What an app may declare"): a
# scaffold-data or scaffold-egress marker it cannot read would hold that
# app's next image back on the box, so it fails here first. The images
# themselves are compared in the server CI, which can read the registry.
scaffold_unchanged
if ! python3 -I -B "$ROOT_DIR/scaffold/scripts/server/check-app-declarations.py" --root "$ROOT_DIR" --markers-only; then
  note "invalid: a scaffold-data or scaffold-egress marker (above); --fix does not edit snippets, so correct it by hand"
  drift=$((drift + 1)); hand=1
fi

# An app's named volume that no backup service covers, and that
# backup/exempt-volumes.txt does not exempt with a reason, is reported as a
# warning (docs/14 "Backup coverage"). Whether a volume is worth keeping is
# the owner's call, so a warning never sets drift. The one error is a copy
# declared in backbar.yaml whose backup.plan has nowhere to go on a server
# that keeps backups, which is drift.
scaffold_unchanged
if ! python3 -I -B "$ROOT_DIR/scaffold/scripts/server/check-backup-coverage.py" "$ROOT_DIR"; then
  note "invalid: a backup.plan without its backup service file (above); add secrets/backup/services/<copy>.env.sops"
  drift=$((drift + 1)); hand=1
fi

# The handover check (docs/handover.md): vault.yaml names the vault item
# for each of the estate's fixed items, and apps/<app>/accounts.yaml declares
# each app's outside accounts and the secrets it makes for itself. A fault in
# those files, or a credential's value in them, is drift. Everything else the
# check reports (a missing vault item, an app secret no declaration accounts
# for, an account a person owns or pays for, an expiry) is a warning, because
# the remedy lies with the organisation rather than the repository.
own_status=0
scaffold_unchanged
own_out="$(python3 -I -B "$ROOT_DIR/scaffold/scripts/server/check-ownership.py" "$ROOT_DIR" 2>&1)" || own_status=$?
while IFS= read -r line; do
  [[ -n "$line" ]] || continue
  case "$line" in
    "check-ownership: error: "*) note "handover: ${line#check-ownership: error: }" ;;
    "check-ownership: "[0-9]*" apps, "*) note "handover check: ${line#check-ownership: }" ;;
    *) note "warning: ${line#check-ownership: }" ;;
  esac
done <<<"$own_out"
if [[ $own_status -eq 1 ]]; then
  drift=$((drift + 1)); hand=1
elif [[ $own_status -ne 0 ]]; then
  note "warning: the handover files could not be checked here (see the line above)"
fi

# Backup alerts are ntfy only: backup.sh ignores ALERT_EMAIL and
# SMTP_*, so a backup set that still carries them holds a mail password for
# nothing. This is a warning, never drift. SOPS keeps a dotenv file's key
# names in the clear (NAME=ENC[...]), so the names are read with grep and the
# file is never decrypted; no value is printed.
backup_sops="$ROOT_DIR/secrets/backup/config.env.sops"
if [[ -f "$backup_sops" ]]; then
  retired_keys="$(grep -oE '^[[:space:]]*(export[[:space:]]+)?(ALERT_EMAIL|SMTP_[A-Za-z0-9_]*)=' "$backup_sops" \
    | sed -E 's/^[[:space:]]*(export[[:space:]]+)?//; s/=$//' | sort -u | paste -sd' ' - || true)"
  if [[ -n "$retired_keys" ]]; then
    note "warning: secrets/backup/config.env.sops still sets $retired_keys. The backup scripts ignore these settings, because backup alerts are sent by ntfy only. To remove them, open the file with sops secrets/backup/config.env.sops and delete those lines (UPGRADING.md, 2026-12-06)."
  fi
fi

# An app that verifies the gateway's signed identity is given the gateway's
# public key set by a mount in .generated/caddy/networks.yml, which the
# renderer writes with create_host_path false: a missing file would fail the
# deploy's compose up. Refuse it here first, naming the gateway and the fix.
# The key set is the gateway's own and is never written by --fix.
nets="$ROOT_DIR/.generated/caddy/networks.yml"
key_drift=0
if [[ -f "$nets" ]]; then
  while IFS=$'\t' read -r app src; do
    [[ -n "$src" ]] || continue
    gw="${src#apps/}"; gw="${gw%%/*}"
    if [[ -L "$ROOT_DIR/$src" || ! -f "$ROOT_DIR/$src" ]]; then
      note "missing: $src. apps/$app verifies the signed identity of the gateway apps/$gw, and its deploy would fail without the gateway's public key set. Commit the gateway's public key line in $src (docs/07-auth.md, \"Signed identity\"), or remove the scaffold-signed-identity marker from apps/$app's snippet and render again."; drift=$((drift + 1)); hand=1; key_drift=1
    elif ! grep -Eq '^[[:space:]]*[^#[:space:]]' "$ROOT_DIR/$src"; then
      note "empty: $src lists no key, so apps/$app could not verify any assertion from the gateway apps/$gw. Add the gateway's public key line (docs/07-auth.md, \"Signed identity\")."; drift=$((drift + 1)); hand=1; key_drift=1
    fi
  done < <(awk '
    /^  [A-Za-z0-9_.-]+:[[:space:]]*$/ { svc = $1; sub(/:$/, "", svc) }
    /^[[:space:]]+source:[[:space:]]+\.\.\/\.\.\/apps\/[^\/]+\/signing-keys\.pub[[:space:]]*$/ {
      src = $2; sub(/^\.\.\/\.\.\//, "", src); print svc "\t" src
    }' "$nets")
  if (( key_drift )); then note "  (--fix does not write a gateway's key set; commit it by hand)"; fi
fi

scaffold_unchanged

# The verdict comes last, after every warning and summary above, so that a
# failure is not read as another warning.
if (( drift )); then
  if (( fix )) && (( render_status == 2 )); then
    # Renovate puts what a failed command printed on standard error into the
    # pull request, so the reason is repeated there.
    {
      echo "check-server-files: FAILED. The app copies and Caddy files could not be rendered, so they are unchanged. Every other file that --fix writes has been written."
      printf '%s\n' "$render_out"
      echo "Correct these by hand, run: bash scripts/check-server-files.sh --fix   (then review 'git diff' and commit)"
    } >&2
    exit 1
  fi
  if [[ -n "$reach" ]]; then
    {
      echo "check-server-files: this Machine update changes the access summary (route-access.tsv or an app-roles.tsv), so a person has to merge it."
      echo "Every file has been written. Review the change to: $reach"
      echo "If it is what you want, merge this pull request by hand. The merge gate does not merge it, even after a new commit."
    } >&2
    exit 1
  fi
  if (( fix )); then
    note "fixed; review 'git diff' and commit."
    if (( hand )); then note "Some of the lines above ask for a change by hand, which --fix does not make."; fi
    exit 0
  fi
  {
    echo
    echo "check-server-files: FAILED. $drift problem(s) above show that this repository's shared files or settings differ from the scaffold's."
    if (( hand )); then
      echo "Run: bash scripts/check-server-files.sh --fix   (it writes the files that can be written; then review 'git diff' and commit)"
      echo "Lines above that say 'by hand', 'refused', 'stale' or 'invalid' are not written by --fix and need a change by a person."
    else
      echo "Run: bash scripts/check-server-files.sh --fix   (then review 'git diff' and commit)"
    fi
  } >&2
  exit 1
fi
echo "check-server-files: OK (scaffold ${scaffold_commit:0:7})"
exit 0
}
