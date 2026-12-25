#!/usr/bin/env bash
# Tests `setup.sh replace-recovery-key` with real sops, made-up age keys and
# signed commits, run by CI's secrets checks and by hand:
#
#   bash docker/tests/test-replace-recovery-key.sh
#
# The repository has the key rules that Theatre and other new server
# repositories have. SERVER_REPO=<checkout> uses a clone of that repository
# instead; its .sops.yaml must still have the placeholders of a new server.
# Every key is made in a temporary folder, which is also the home folder of
# every command, so no key of this computer is read. Needs sops 3.12.0 or
# later and age-keygen 1.3.0 or later.
# ok/bad report and never fail; stubs are written literally; --filename-override
# names the output only to pick its rule.
# shellcheck disable=SC2015,SC2016,SC2094
set -uo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
work="$(cd "$(mktemp -d)" && pwd -P)"; trap 'rm -rf "$work"' EXIT
for v in $(compgen -e | grep '^SOPS_' || true); do unset "$v"; done
unset XDG_CONFIG_HOME SERVER_ROOT
export HOME="$work/home" GIT_CONFIG_GLOBAL="$work/home/.gitconfig" GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0 SOPS_AGE_KEY_FILE="$work/owner.txt"
mkdir -p "$HOME"
git config --global user.name test; git config --global user.email test@example.invalid
git config --global init.defaultBranch main; git config --global protocol.file.allow always
failures=0
ok() { echo "ok: $1"; }
bad() { echo "FAIL: $1"; failures=$((failures + 1)); }
check() { local what="$1"; shift; if "$@"; then ok "$what"; else bad "$what"; fi; }

for k in owner recovery server; do
  # The server's key is a classical one, as on a server built before 2026-12.
  if [[ $k == server ]]; then age-keygen -o "$work/$k.txt" 2>/dev/null; else age-keygen -pq -o "$work/$k.txt" 2>/dev/null; fi
done
pub() { age-keygen -y "$work/$1.txt"; }
recovery="$(pub recovery)" server="$(pub server)"
ssh-keygen -q -t ed25519 -N '' -f "$work/signing"
echo "test@example.invalid $(cat "$work/signing.pub")" > "$work/signers"

encrypt() {  # encrypt PATH TYPE < content
  mkdir -p "$(dirname "$1")"
  cat > "$work/plain"
  sops --encrypt --input-type "$2" --output-type "$2" --filename-override "$1" "$work/plain" > "$1"
  rm "$work/plain"
}

# --- The repository of a server that is set up --------------------------------
seed="$work/seed"
if [[ -n "${SERVER_REPO:-}" ]]; then
  git clone -q --no-recurse-submodules "$SERVER_REPO" "$seed" && git -C "$seed" checkout -q -B main && git -C "$seed" remote remove origin
  # Each clone below uses this Machine, in place of the one that is pinned.
  git -C "$seed" rm -q --cached scaffold .gitmodules; rm -rf "$seed/scaffold" "$seed/.gitmodules"
else
  mkdir -p "$seed/scripts"; git init -q "$seed"
  cp "$root/server-files/scripts/setup.sh" "$seed/scripts/setup.sh"
  cat > "$seed/.sops.yaml" <<'YAML'
#   recovery  the offline recovery key (<recovery short>)
creation_rules:
  - path_regex: ^secrets/recovery\.sops$
    age: >-
      <owner public key>,
      <recovery public key>
  - path_regex: ^secrets/.*\.sops$
    age: >-
      <owner public key>,
      <recovery public key>
YAML
fi
cd "$seed" || exit 1
for k in owner recovery; do
  python3 - "$k" "$(pub "$k")" <<'PY'
import sys
s = open(".sops.yaml").read()
s = s.replace(f"<{sys.argv[1]} public key>", sys.argv[2]).replace("<recovery short>", sys.argv[2][:10] + "…" if sys.argv[1] == "recovery" else "<recovery short>")
open(".sops.yaml", "w").write(s)
PY
done
[[ "$(python3 -I "$root/scripts/server/sops-server-key.py" .sops.yaml "$server")" == added ]] || bad "the server's key is on its rule"
printf 'DOMAIN=example.org\n' | encrypt secrets/.env.sops dotenv
printf 'MAIL_PASSWORD=made-up-value\n' | encrypt secrets/apps/web/.env.sops dotenv
printf -- '-----BEGIN KEY-----\nmade-up-value\n' | encrypt secrets/apps/web/config/oidc.pem.sops binary
printf 'notify_ntfy_token=made-up-value\n' | encrypt secrets/host/vars.env.sops dotenv
printf 'RESTIC_PASSWORD=made-up-value\n' | encrypt secrets/backup/config.env.sops dotenv
printf 'ANSIBLE_HOSTS_B64=eA==\n' | encrypt secrets/recovery.sops dotenv
mkdir -p docs; printf 'The recovery key of this server is %s.\n' "$recovery" > "docs/our keys.md"
git add -A && git -c commit.gpgsign=false commit -qm "A server that is set up" || exit 1
git clone -q --bare "$seed" "$work/origin.git"

# --- Helpers ------------------------------------------------------------------
fresh() {  # fresh NAME: a clean clone, with signing set up and this Machine
  cd "$work" || exit 1
  git clone -q --no-recurse-submodules "$work/origin.git" "$1" && cd "$1" || exit 1
  rm -rf scaffold; ln -s "$root" scaffold; echo scaffold >> .git/info/exclude
  git config gpg.format ssh; git config user.signingkey "$work/signing.pub"
  git config commit.gpgsign true; git config gpg.ssh.allowedSignersFile "$work/signers"
}
run() { rc=0; out="$(bash scripts/setup.sh replace-recovery-key "$@" 2>&1 </dev/null)" || rc=$?; printf '%s\n' "$out" >> "$work/all-output"; }
wait_dir=.git/replace-recovery-key
clean() { [[ -z "$(git status --porcelain)" ]]; }
opens() {  # opens KEYFILE FILE: with this key and no other
  local t=binary; [[ "$2" == *.env.sops || "$2" == *recovery.sops ]] && t=dotenv
  SOPS_AGE_KEY_FILE="$1" sops --decrypt --input-type $t --output-type $t "$2" >/dev/null 2>&1
}
files() { git ls-files | grep '\.sops$'; }
finished() {  # finished: everything that has to hold at the end
  local f t=0
  [[ $rc == 0 ]] || { echo "  exit $rc: $out"; t=1; }
  git verify-commit HEAD 2>/dev/null || { echo "  the commit is not signed"; t=1; }
  clean || { echo "  the checkout is not clean"; t=1; }
  ! git grep -q -F "$recovery" -- . || { echo "  a file names the old key"; t=1; }
  [[ ! -e $wait_dir ]] || { echo "  the key file is still here"; t=1; }
  for f in $(files); do
    opens "$work/owner.txt" "$f" || { echo "  the owner's key does not open $f"; t=1; }
    opens "$work/saved.txt" "$f" || { echo "  the new key does not open $f"; t=1; }
    ! opens "$work/recovery.txt" "$f" || { echo "  the old key opens $f"; t=1; }
    if [[ $f == secrets/recovery.sops ]]; then ! opens "$work/server.txt" "$f" || { echo "  the server's key opens $f"; t=1; }
    else opens "$work/server.txt" "$f" || { echo "  the server's key does not open $f"; t=1; }; fi
  done
  bash "$root/docker/check-secrets-encrypted.sh" . >"$work/check.log" 2>&1 || { echo "  check-secrets-encrypted.sh: $(cat "$work/check.log")"; t=1; }
  return $t
}
save() { cp $wait_dir/recovery-key.txt "$work/saved.txt"; }

# --- The whole path -------------------------------------------------------------
fresh a
before="$(git rev-parse HEAD)"
run
check "the first run makes a key, says where it is and changes no file" \
  test "$rc" = 3 -a -f $wait_dir/recovery-key.txt -a "$(git rev-parse HEAD)" = "$before" -a -z "$(git status --porcelain)"
check "only its owner can read the key file" test "$(stat -c %a $wait_dir/recovery-key.txt 2>/dev/null || stat -f %Lp $wait_dir/recovery-key.txt)" = 600
save; run
check "a second run without the flag keeps the same key" cmp -s $wait_dir/recovery-key.txt "$work/saved.txt"
run --recovery-key-stored
check "with the flag, every file opens with the new key and none with the old" finished
check "the comment, the rules and the note name the new key" \
  test "$(grep -c "$(age-keygen -y "$work/saved.txt")" .sops.yaml)" = 2 -a "$(grep -c "$(age-keygen -y "$work/saved.txt")" "docs/our keys.md")" = 1
[[ -n "${SERVER_REPO:-}" ]] || check "the short form in the comment is the new key's" grep -q "$(age-keygen -y "$work/saved.txt" | cut -c1-10)…" .sops.yaml
stored_data() { git show "$1:secrets/apps/web/config/oidc.pem.sops" | python3 -c 'import json,sys; print(json.load(sys.stdin)["data"])'; }
check "the values are encrypted again, with a new data key" \
  test "$(stored_data HEAD)" != "$(stored_data HEAD~1)"
git push -q origin HEAD:main
run --recovery-key-stored
check "a repeat after the end changes nothing" test "$rc" = 1 -a -z "$(git status --porcelain)" -a ! -e $wait_dir
git push -q -f origin "$before:main"

# --- Interruptions ----------------------------------------------------------------
mkdir "$work/stubs"
stub() { printf '#!/bin/bash\n%s\nexec %q "$@"\n' "$2" "$(command -v "$1")" > "$work/stubs/$1"; chmod +x "$work/stubs/$1"; }
interrupted() { rc=0; out="$(PATH="$work/stubs:$PATH" bash scripts/setup.sh replace-recovery-key --recovery-key-stored 2>&1 </dev/null)" || rc=$?; printf '%s\n' "$out" >> "$work/all-output"; rm -f "$work"/stubs/*; }

fresh b; run; save
stub sops 'for a in "$@"; do [[ $a != rotate ]] || { echo x >> '"$work/count"'; [[ $(wc -l < '"$work/count"') -lt 3 ]] || { kill -9 $PPID; exit 1; }; }; done'
interrupted
check "a run killed while it encrypts has changed no file" test "$rc" != 0 -a -z "$(git status --porcelain)"
run --recovery-key-stored; check "and the next run finishes it" finished

fresh c; run; save
stub git '[[ $1 != commit ]] || { kill -9 $PPID; exit 1; }'
interrupted
[[ "$rc" != 0 ]] && ! clean || bad "the run was to be killed before its commit"
git checkout -q -- secrets/.env.sops; echo half > secrets/.env.sops.new-recovery-key
run --recovery-key-stored; check "a run killed while files are moved into place is finished by the next" finished

fresh d; run; save
stub git '[[ $1 != commit ]] || { '"$(command -v git)"' "$@"; kill -9 $PPID; exit 1; }'
interrupted
run --recovery-key-stored; check "a run killed after its commit is finished by the next, with one commit" finished
check "and it makes no second commit" test "$(git rev-list --count "$before..HEAD")" = 1

fresh e; run; save
git config user.signingkey "$work/none.pub"; run --recovery-key-stored
check "a commit that cannot be signed ends the run and keeps the key" test "$rc" = 1 -a -f $wait_dir/recovery-key.txt -a "$(git rev-parse HEAD)" = "$before"
git config user.signingkey "$work/signing.pub"; run --recovery-key-stored
check "and the next run finishes it once signing works" finished

# --- At a terminal ----------------------------------------------------------------------
at_terminal() {  # at_terminal ANSWER: with a terminal of its own
  rc=0
  out="$(python3 - "$1" <<'PY'
import os, pty, sys
pid, fd = pty.fork()
if pid == 0:
    os.execvp("bash", ["bash", "scripts/setup.sh", "replace-recovery-key"])
seen, asked = b"", False
while True:
    try:
        data = os.read(fd, 65536)
    except OSError:
        break
    if not data:
        break
    seen += data
    if not asked and b"stop here: " in seen:
        asked = True
        os.write(fd, sys.argv[1].encode() + b"\n")
sys.stdout.write(seen.decode())
sys.exit(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]))
PY
)" || rc=$?
  printf '%s\n' "$out" >> "$work/all-output"
}
fresh g; at_terminal ""
check "Enter at the prompt stops, keeps the key and changes nothing" test "$rc" = 3 -a -f $wait_dir/recovery-key.txt -a -z "$(git status --porcelain)"
save; at_terminal stored
check "the answer stored finishes the replacement" finished

# --- Refusals -----------------------------------------------------------------------
refused() {  # refused WHAT TEXT: nothing committed, no key lost
  if [[ $rc == 1 && "$(git rev-parse HEAD)" == "$before" ]] && grep -qF -- "$2" <<<"$out"; then ok "$1"; else bad "$1 (exit $rc): $out"; fi
}
fresh f
run --recovery-key-stored; refused "the flag without a waiting key is refused" "no new recovery key is waiting"
git config commit.gpgsign false; run; refused "unsigned commits are refused" "not signed yet"; git config commit.gpgsign true
SOPS_AGE_KEY_FILE="$work/server.txt" run; refused "another key than the owner's is refused" "does not name the owner's key"
SOPS_AGE_KEY_FILE="$work/none.txt" run; refused "a missing owner's key is refused" "the owner's key was not found"
echo >> .sops.yaml; run; refused "a change that is not committed is refused" "not committed"; git checkout -q .sops.yaml
[[ ! -e $wait_dir ]] && ok "no refusal makes a key" || bad "a refused run made a key"
run; save
printf 'NEW=1\n' | encrypt secrets/apps/web/other.env.sops dotenv; run --recovery-key-stored
refused "a new file that is not committed is refused" "secrets/apps/web/other.env.sops"
rm secrets/apps/web/other.env.sops
echo "a line of mine" >> "docs/our keys.md"; run --recovery-key-stored
refused "a person's own change to a file is kept" "our keys.md"
grep -q "a line of mine" "docs/our keys.md" || bad "the person's line is gone"
git checkout -q -- "docs/our keys.md"
git -C "$seed" -c commit.gpgsign=false commit -q --allow-empty -m newer; git -C "$seed" push -q "$work/origin.git" main
run --recovery-key-stored; refused "a checkout behind main is refused" "git pull"
git pull -q --ff-only origin main; run --recovery-key-stored
check "and works after git pull" finished

if grep -qE 'AGE-SECRET-KEY|made-up-value' "$work/all-output"; then bad "a private key or a value was printed"; else ok "no private key and no value is ever printed"; fi
((failures == 0)) && echo "all replace-recovery-key checks passed" || { echo "$failures failed"; exit 1; }
