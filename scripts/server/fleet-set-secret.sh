#!/usr/bin/env bash
# fleet-set-secret.sh -- set one secret in every server repo in the fleet, from
# one value read once.
#
#   pbpaste | bash scripts/fleet-set-secret.sh --registry ghcr.io TOKEN
#   bash scripts/fleet-set-secret.sh --prompt --registry ghcr.io TOKEN
#   bash scripts/fleet-set-secret.sh --deploy --prompt --root SOME_SETTING
#
# Everything after this script's own options is what set-app-secret.sh takes
# (<app> <KEY>, --root KEY, --host name, --registry <host> USERNAME|TOKEN and
# so on); the value is read once, from stdin or a hidden prompt, and held in
# memory. For each repo in the fleet list this script:
#   1. fetches origin/main into a temporary worktree, so the repo's own
#      checkout (which may hold uncommitted work) is never touched;
#   2. compares a hash of the value with a hash of the value the repo already
#      holds, decrypted in memory, and leaves the repo alone when they match;
#   3. writes the value with set-app-secret.sh, encrypted to the recipients in
#      that repo's own .sops.yaml;
#   4. makes a signed commit marked [skip ci] and pushes it to main;
#   5. with --deploy, starts the server's deploy over SSH.
# A failure in one repo is reported and the others carry on. One line per repo
# says set, unchanged or failed (with the reason), and the exit status is 1
# when any repo failed.
#
# The value is never printed, never on a command line (sops reads it on
# stdin), and never in a temporary file. Only ciphertext reaches the worktree.
#
# The fleet list (default ~/.config/backbar/fleet, or --fleet FILE, or
# VPS_FLEET_FILE) has one server per line:
#   <local repo path>  [<ssh alias for deploys>]  [auto|home]
# "auto" (the default) deploys with sudo systemctl start auto-deploy.service
# through the alias, as admin in restricted mode; "home" runs ~/deploy as the
# deploy account (a server not yet in restricted mode). Blank lines and lines
# starting with # are skipped; a leading ~ is your home.
#
# Options:
#   --prompt        type the value at a hidden prompt instead of piping it in
#   --deploy        start each server's deploy once its commit is on main
#   --fleet FILE    the fleet list to read
#   --repos A,B     these repo paths instead of the fleet list (no deploys)
#
# A secret under secrets/registry/ is written only to a repo whose scaffold
# renders it (docs/13, "Registry logins"): an older renderer would refuse the
# file and stop that server's deploys. Bump the scaffold first.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SETTER="$HERE/set-app-secret.sh"

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//; $d' >&2; exit 2; }

prompt=0 deploy=0 fleet="${VPS_FLEET_FILE:-$HOME/.config/backbar/fleet}" repos_arg=""
while (($#)); do
  case "$1" in
    --prompt) prompt=1 ;;
    --deploy) deploy=1 ;;
    --fleet) [[ $# -ge 2 ]] || usage; fleet="$2"; shift ;;
    --repos) [[ $# -ge 2 ]] || usage; repos_arg="$2"; shift ;;
    -h|--help) usage ;;
    *) break ;;
  esac
  shift
done
target=("$@")
((${#target[@]} >= 1)) || usage
for a in "${target[@]}"; do
  [[ "$a" != --prompt && "$a" != -i && "$a" != --which-file ]] || { echo "fleet-set-secret: put --prompt before the setting" >&2; exit 2; }
done
key="${target[${#target[@]}-1]}"

# The servers: path, alias, deploy method.
paths=() aliases=() methods=()
if [[ -n "$repos_arg" ]]; then
  IFS=, read -r -a paths <<< "$repos_arg"
  for _ in "${paths[@]}"; do aliases+=(""); methods+=(auto); done
  ((deploy == 0)) || { echo "fleet-set-secret: --deploy needs the fleet list, which names each server's alias" >&2; exit 2; }
else
  [[ -f "$fleet" ]] || { echo "fleet-set-secret: no fleet list at $fleet. Create it with one line per server repo: <path> [ssh alias] [auto|home]" >&2; exit 2; }
  while read -r p a m _; do
    [[ -z "$p" || "$p" == \#* ]] && continue
    paths+=("${p/#\~/$HOME}"); aliases+=("${a:-}"); methods+=("${m:-auto}")
  done < "$fleet"
fi
((${#paths[@]} > 0)) || { echo "fleet-set-secret: the fleet list names no repos" >&2; exit 2; }

# Read the value once. A terminal on stdin without --prompt would echo it.
if ((prompt)); then
  [[ -r /dev/tty ]] || { echo "fleet-set-secret: --prompt needs a terminal" >&2; exit 2; }
  printf 'Value for %s (not shown): ' "$key" > /dev/tty
  IFS= read -rs value < /dev/tty
  printf '\n' > /dev/tty
else
  [[ -t 0 ]] && { echo "fleet-set-secret: pipe the value in, or use --prompt to type it unseen" >&2; exit 2; }
  value="$(cat)"
fi
[[ -n "$value" ]] || { echo "fleet-set-secret: the value is empty; nothing written" >&2; exit 1; }
[[ "$value" != *$'\n'* ]] || { echo "fleet-set-secret: the value spans several lines, which a .env file cannot hold" >&2; exit 1; }

sha() { python3 -I -c 'import hashlib, sys; print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())'; }
want="$(printf '%s' "$value" | sha)"

# held_hash <file> <key> — the hash of the value the file holds for key, or
# nothing. The decrypted file goes straight into python and no further.
held_hash() {
  sops --decrypt --input-type dotenv --output-type dotenv "$1" 2>/dev/null | python3 -I -c '
import hashlib, sys
k = sys.argv[1].encode()
for line in sys.stdin.buffer.read().split(b"\n"):
    if line.startswith(k + b"="):
        print(hashlib.sha256(line[len(k) + 1:]).hexdigest())
        break' "$2"
}

# scaffold_renders_registry <repo> <worktree> — the scaffold commit main
# pins carries a renderer that knows secrets/registry/.
scaffold_renders_registry() {
  local repo="$1" wt="$2" sha f=ansible/roles/deploy-user/files/vps-secrets-render
  sha="$(git -C "$wt" rev-parse -q --verify HEAD:scaffold 2>/dev/null)" || return 1
  [[ -d "$repo/scaffold" ]] || return 1
  git -C "$repo/scaffold" cat-file -e "$sha^{commit}" 2>/dev/null || git -C "$repo/scaffold" fetch -q origin 2>/dev/null || true
  git -C "$repo/scaffold" show "$sha:$f" 2>/dev/null | grep -q '^REGISTRY_DIR = "registry"'
}

# one_repo <path> <alias> <method> — prints "<status>: <reason>" and returns
# 1 on failure. Runs in a subshell, so a failure stops only this repo.
one_repo() {
  local repo="$1" alias="$2" method="$3" wt file rel held
  [[ -d "$repo/.git" || -f "$repo/.git" ]] || { echo "failed: not a git repo"; return 1; }
  [[ "$(git -C "$repo" config --get commit.gpgsign || true)" == true && -n "$(git -C "$repo" config --get user.signingkey || true)" ]] \
    || { echo "failed: commit signing is not set up in this repo (bash scripts/setup.sh signing)"; return 1; }
  git -C "$repo" fetch -q origin main 2>/dev/null || { echo "failed: could not fetch main from origin"; return 1; }
  wt="$(mktemp -d)"
  rmdir "$wt"
  git -C "$repo" worktree add -q --detach "$wt" origin/main 2>/dev/null || { echo "failed: could not make a worktree of origin/main"; return 1; }
  trap 'git -C "$repo" worktree remove --force "$wt" >/dev/null 2>&1 || rm -rf "$wt"' RETURN
  rel="$(SERVER_ROOT="$wt" bash "$SETTER" --which-file "${target[@]}" 2>&1)" || { echo "failed: ${rel##*set-app-secret: }"; return 1; }
  if [[ "$rel" == secrets/registry/* ]] && ! scaffold_renders_registry "$repo" "$wt"; then
    echo "failed: the scaffold on main does not render secrets/registry/ yet, so this server would refuse the file; bump the scaffold first"
    return 1
  fi
  file="$wt/$rel"
  if [[ -f "$file" ]]; then
    held="$(cd "$wt" && held_hash "$rel" "$key")"
    if [[ "$held" == "$want" ]]; then echo "unchanged: $rel already holds that value"; return 0; fi
  fi
  local out
  out="$(printf '%s' "$value" | SERVER_ROOT="$wt" bash "$SETTER" "${target[@]}" 2>&1)" || { echo "failed: ${out##*set-app-secret: }"; return 1; }
  git -C "$wt" add -- "$rel"
  git -C "$wt" diff --cached --quiet && { echo "unchanged: $rel already holds that value"; return 0; }
  git -C "$wt" commit -q -m "secrets: set $key in $rel [skip ci]" 2>/dev/null || { echo "failed: the signed commit did not succeed"; return 1; }
  git -C "$wt" push -q origin HEAD:refs/heads/main 2>/dev/null || { echo "failed: the push to main was refused (main may have moved; re-run)"; return 1; }
  if ((deploy)); then
    [[ -n "$alias" ]] || { echo "set: $rel pushed; not deployed, because the fleet list names no alias"; return 0; }
    local cmd='sudo -n systemctl start --no-block auto-deploy.service'
    [[ "$method" == home ]] && cmd='./deploy'
    ssh -o BatchMode=yes -o ConnectTimeout=15 "$alias" "$cmd" >/dev/null 2>&1 \
      || { echo "failed: $rel pushed, but the deploy on $alias did not start"; return 1; }
    echo "set: $rel pushed and the deploy started on $alias"
    return 0
  fi
  echo "set: $rel pushed; the server applies it at its next deploy"
}

failed=0
for i in "${!paths[@]}"; do
  line="$( (one_repo "${paths[$i]}" "${aliases[$i]}" "${methods[$i]}") )" || failed=$((failed + 1))
  printf '%s  %s\n' "$(basename "${paths[$i]}")" "${line:-failed: no result}"
done
unset value
if ((failed)); then
  echo "fleet-set-secret: $failed repo(s) failed" >&2
  exit 1
fi
