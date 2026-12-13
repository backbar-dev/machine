#!/usr/bin/env bash
# Checks for scripts/server/fleet-set-secret.sh, run by CI's lint job and by
# hand:
#
#   bash docker/tests/test-fleet-set-secret.sh
#
# Three throwaway server repos, each with a bare origin, its own age key in
# .sops.yaml and real SSH commit signing, plus a fourth whose origin is gone.
# Real sops and age do the encryption; a sops on PATH ahead of it records
# every command line it is given, and a sampler records every command line on
# the machine while the script runs. The value must appear in none of them,
# nor in the output, nor in any repo's history. Needs sops, age-keygen and
# ssh-keygen.
# ok and bad always succeed, so 'test && ok || bad' cannot run both.
# shellcheck disable=SC2015
set -euo pipefail

here="$(cd "$(dirname "$0")/../.." && pwd)"
script="$here/scripts/server/fleet-set-secret.sh"
failures=0
ok() { echo "ok: $1"; }
bad() { echo "FAIL: $1"; failures=$((failures + 1)); }

work="$(mktemp -d)"
sampler=""
cleanup() { [[ -z "$sampler" ]] || kill "$sampler" 2>/dev/null || true; rm -rf "$work"; }
trap cleanup EXIT
real_sops="$(command -v sops)"
mkdir -p "$work/bin"
cat > "$work/bin/sops" <<EOF
#!/usr/bin/env bash
printf '%s\n' "\$*" >> "$work/sops-argv.log"
exec "$real_sops" "\$@"
EOF
cat > "$work/bin/ssh" <<EOF
#!/usr/bin/env bash
printf '%s\n' "\$*" >> "$work/ssh.log"
EOF
chmod +x "$work/bin/sops" "$work/bin/ssh"
export PATH="$work/bin:$PATH"
age-keygen -o "$work/key.txt" 2>/dev/null
pub="$(age-keygen -y "$work/key.txt")"
export SOPS_AGE_KEY_FILE="$work/key.txt"
ssh-keygen -q -t ed25519 -N "" -C test -f "$work/signing" >/dev/null
export GIT_CONFIG_GLOBAL="$work/gitconfig"
git config --global protocol.file.allow always
git config --global init.defaultBranch main

# Two scaffolds: one whose renderer knows secrets/registry/, one older.
scaffold_repo() {  # scaffold_repo <dir> <renders registry: 1|0>
  mkdir -p "$1/ansible/roles/deploy-user/files"
  if [[ "$2" == 1 ]]; then echo 'REGISTRY_DIR = "registry"' > "$1/ansible/roles/deploy-user/files/vps-secrets-render"
  else echo 'HOST_DIR = "host"' > "$1/ansible/roles/deploy-user/files/vps-secrets-render"; fi
  git -C "$1" init -q && git -C "$1" add -A && git -C "$1" -c user.email=t@e -c user.name=t -c commit.gpgsign=false commit -q -m scaffold
}
scaffold_repo "$work/scaffold-new" 1
scaffold_repo "$work/scaffold-old" 0

new_repo() {  # new_repo <name> <scaffold>
  local repo="$work/$1"
  git init -q --bare "$repo.origin.git"
  git -C "$work" clone -q "$repo.origin.git" "$1" 2>/dev/null
  git -C "$repo" config user.email test@example.org
  git -C "$repo" config user.name test
  git -C "$repo" config gpg.format ssh
  git -C "$repo" config user.signingkey "$work/signing.pub"
  git -C "$repo" config commit.gpgsign true
  printf 'creation_rules:\n  - path_regex: ^secrets/.*\\.sops$\n    age: %s\n' "$pub" > "$repo/.sops.yaml"
  mkdir -p "$repo/apps/web"; : > "$repo/apps/web/docker-compose.yml"
  git -C "$repo" submodule add -q "$2" scaffold 2>/dev/null
  git -C "$repo" add -A
  git -C "$repo" commit -q -m init
  git -C "$repo" push -q origin HEAD:main
}
new_repo alpha "$work/scaffold-new"
new_repo bravo "$work/scaffold-new"
new_repo charlie "$work/scaffold-old"
# A repo whose origin has gone: it fails, and the others carry on.
new_repo delta "$work/scaffold-new"
mv "$work/delta.origin.git" "$work/delta.origin.gone"
# The owner's own checkout of alpha holds uncommitted work.
echo "work in progress" > "$work/alpha/notes.txt"
alpha_head="$(git -C "$work/alpha" rev-parse HEAD)"

printf '# test fleet\n%s alpha-admin\n%s bravo-deploy home\n\n%s\n%s\n' \
  "$work/alpha" "$work/bravo" "$work/charlie" "$work/delta" > "$work/fleet"

# Sample every command line on the machine while the script runs.
secret='github_pat_FLEETSECRET_0123456789'
: > "$work/cmdlines"
(
  while :; do
    if [[ -d /proc/self ]]; then
      for f in /proc/[0-9]*/cmdline; do tr '\0' ' ' < "$f" 2>/dev/null; echo; done
    else
      ps -axww -o command= 2>/dev/null
    fi
    sleep 0.05
  done >> "$work/cmdlines"
) &
sampler=$!

fleet() {  # fleet <args...>; the value on stdin
  bash "$script" --fleet "$work/fleet" "$@" 2>&1
}

rc=0; out="$(printf '%s' "$secret" | fleet --deploy --registry ghcr.io TOKEN)" || rc=$?
echo "$out"
[[ $rc -eq 1 ]] && ok "a run with a failed repo exits 1" || bad "a run with a failed repo exits 1 (got $rc)"
[[ "$out" == *"alpha  set: secrets/registry/ghcr.io.env.sops pushed and the deploy started on alpha-admin"* ]] \
  && ok "alpha is set, pushed and deployed" || bad "alpha is set, pushed and deployed"
[[ "$out" == *"bravo  set: "*"deploy started on bravo-deploy"* ]] && ok "bravo is set and deployed" || bad "bravo is set and deployed"
[[ "$out" == *"charlie  failed: the scaffold on main does not render secrets/registry/ yet"* ]] \
  && ok "a repo on an older scaffold is refused a registry login" || bad "a repo on an older scaffold is refused a registry login"
[[ "$out" == *"delta  failed: could not fetch main from origin"* ]] && ok "a repo whose origin is gone fails alone" || bad "a repo whose origin is gone fails alone"
[[ "$out" != *"$secret"* ]] && ok "the value is not in the output" || bad "the value is in the output"

for r in alpha bravo; do
  got="$(git -C "$work/$r.origin.git" show main:secrets/registry/ghcr.io.env.sops | "$real_sops" --decrypt --input-type dotenv --output-type dotenv /dev/stdin)"
  [[ "$got" == "TOKEN=$secret" ]] && ok "$r's main holds the value, encrypted" || bad "$r's main holds the value: $got"
  msg="$(git -C "$work/$r.origin.git" log -1 --format=%s main)"
  [[ "$msg" == *"[skip ci]"* ]] && ok "$r's commit is marked [skip ci]" || bad "$r's commit message: $msg"
  git -C "$work/$r.origin.git" cat-file commit main | grep -q '^gpgsig -----BEGIN SSH SIGNATURE'  && ok "$r's commit is signed" || bad "$r's commit is signed"
  if git -C "$work/$r.origin.git" log -p --all | grep -qF "$secret"; then bad "the value is in $r's history"; else ok "the value is not in $r's history"; fi
  [[ -z "$(git -C "$work/$r" worktree list --porcelain | grep -c '^worktree' | grep -v '^1$' || true)" ]] \
    && ok "$r's temporary worktree is removed" || bad "$r's temporary worktree is removed"
done
[[ ! -e "$work/charlie.origin.git/refs/heads/x" && -z "$(git -C "$work/charlie.origin.git" ls-tree -r main --name-only | grep '^secrets/' || true)" ]] \
  && ok "the refused repo is untouched" || bad "the refused repo is untouched"
[[ -f "$work/alpha/notes.txt" && "$(git -C "$work/alpha" rev-parse HEAD)" == "$alpha_head" && ! -e "$work/alpha/secrets" ]] \
  && ok "the owner's checkout keeps its work and its HEAD" || bad "the owner's checkout keeps its work and its HEAD"
grep -qx 'alpha-admin sudo -n systemctl start --no-block auto-deploy.service' <(sed 's/^-o BatchMode=yes -o ConnectTimeout=15 //' "$work/ssh.log") \
  && ok "an auto server deploys through auto-deploy.service" || bad "auto deploy command: $(cat "$work/ssh.log")"
grep -qx 'bravo-deploy ./deploy' <(sed 's/^-o BatchMode=yes -o ConnectTimeout=15 //' "$work/ssh.log") \
  && ok "a home server deploys with ~/deploy" || bad "home deploy command: $(cat "$work/ssh.log")"

# --- a re-run changes nothing ---------------------------------------------------
heads="$(git -C "$work/alpha.origin.git" rev-parse main) $(git -C "$work/bravo.origin.git" rev-parse main)"
rc=0; out="$(printf '%s' "$secret" | bash "$script" --repos "$work/alpha,$work/bravo" --registry ghcr.io TOKEN 2>&1)" || rc=$?
[[ $rc -eq 0 && "$out" == *"alpha  unchanged"* && "$out" == *"bravo  unchanged"* ]] \
  && ok "a re-run with the same value reports unchanged and exits 0" || bad "a re-run (rc $rc): $out"
[[ "$heads" == "$(git -C "$work/alpha.origin.git" rev-parse main) $(git -C "$work/bravo.origin.git" rev-parse main)" ]] \
  && ok "a re-run makes no commit" || bad "a re-run makes no commit"

# --- a new value replaces the old, and any setting works -------------------------
rc=0; out="$(printf '%s' 'second-value' | bash "$script" --repos "$work/alpha" --root SOME_SETTING 2>&1)" || rc=$?
[[ $rc -eq 0 && "$out" == *"alpha  set: secrets/.env.sops pushed"* ]] && ok "any setting set-app-secret.sh takes can be set" || bad "a root setting (rc $rc): $out"
rc=0; out="$(printf '%s' 'github_pat_rotated' | bash "$script" --repos "$work/alpha" --registry ghcr.io TOKEN 2>&1)" || rc=$?
got="$(git -C "$work/alpha.origin.git" show main:secrets/registry/ghcr.io.env.sops | "$real_sops" --decrypt --input-type dotenv --output-type dotenv /dev/stdin)"
[[ $rc -eq 0 && "$got" == "TOKEN=github_pat_rotated" ]] && ok "a changed value replaces the old one" || bad "a changed value (rc $rc): $out"

# --- refusals ----------------------------------------------------------------------
rc=0; out="$(bash "$script" --repos "$work/alpha" --registry ghcr.io TOKEN < /dev/null 2>&1)" || rc=$?
[[ $rc -ne 0 && "$out" == *"value is empty"* ]] && ok "an empty value is refused" || bad "an empty value (rc $rc): $out"
rc=0; out="$(printf 'x' | bash "$script" --repos "$work/alpha" --registry ghcr.io TOKEN --prompt 2>&1)" || rc=$?
[[ $rc -eq 2 ]] && ok "--prompt after the setting is refused" || bad "--prompt after the setting (rc $rc)"
rc=0; out="$(printf 'x' | bash "$script" --fleet "$work/missing" --root A 2>&1)" || rc=$?
[[ $rc -eq 2 && "$out" == *"no fleet list"* ]] && ok "a missing fleet list is named" || bad "a missing fleet list (rc $rc): $out"

kill "$sampler" 2>/dev/null || true; wait "$sampler" 2>/dev/null || true; sampler=""
for v in "$secret" second-value github_pat_rotated; do
  if grep -qF -- "$v" "$work/sops-argv.log"; then bad "a value reached sops' command line"; else ok "the value '${v:0:6}…' never reached sops' command line"; fi
  if grep -qF -- "$v" "$work/cmdlines"; then bad "a value appeared in a process's command line"; else ok "the value '${v:0:6}…' was in no process's command line"; fi
done
[[ -s "$work/cmdlines" ]] && ok "the command-line sampler ran" || bad "the command-line sampler ran"

if ((failures)); then echo "$failures check(s) failed"; exit 1; fi
echo "all fleet-set-secret checks passed"
