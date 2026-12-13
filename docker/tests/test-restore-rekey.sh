#!/usr/bin/env bash
# Tests rekey_secrets_to_box (lib/orchestrate.sh) and sops-server-key.py with
# real sops and age keys, run by CI's lint job and by hand:
#
#   bash docker/tests/test-restore-rekey.sh
#
# The 2026-12-06 rebuild drill found two faults. The re-key stopped on a repo
# with a secrets/host/ rule ("expected one general secrets rule"), and
# 'sops updatekeys' failed on every .env.sops file because sops cannot tell
# the type from the .sops extension. These checks cover a rebuild (the old
# server key replaced on every server rule), a new repo (a placeholder, or the
# owner and recovery keys only), a re-run, and a rule set the script must
# refuse. Needs sops 3.12.0 or later and age-keygen 1.3.0 or later.
# ok/bad report and never fail, so A && ok || bad is intended (SC2015). The
# subshells source orchestrate.sh in the repo folder (SC2030, SC2031), and
# --filename-override names the output only to pick its rule (SC2094).
# shellcheck disable=SC2015,SC2030,SC2031,SC2094
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
scaffold="$(cd "$here/../.." && pwd)"
failures=0
ok() { echo "ok: $1"; }
bad() { echo "FAIL: $1"; failures=$((failures + 1)); }

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
# The new server key is a hybrid post-quantum key, as bootstrap now makes
# (age-keygen -pq, age 1.3.0 or later); the owner, recovery and old server
# keys are classical, as on a server built before that. sops-server-key.py
# must tell the two apart and replace one with the other.
for k in owner recovery old new; do
  if [[ "$k" == new ]]; then age-keygen -pq -o "$work/$k.txt" 2>/dev/null
  else age-keygen -o "$work/$k.txt" 2>/dev/null; fi
  printf -v "${k}_pub" '%s' "$(sed -n 's/^# public key: //p' "$work/$k.txt")"
done
# shellcheck disable=SC2154  # set by printf -v above
OWNER="$owner_pub" RECOVERY="$recovery_pub" OLD="$old_pub" NEW="$new_pub"

# new_repo <dir> <sops.yaml text> — a server repo with an env file, the host
# variables, a whole (binary) file and recovery.sops, encrypted by the rules.
new_repo() {
  local d="$1"
  mkdir -p "$d/secrets/apps/web" "$d/secrets/host" "$d/secrets/apps/web/config"
  printf '%s' "$2" > "$d/.sops.yaml"
  git -C "$d" init -q
  git -C "$d" config commit.gpgsign false
  git -C "$d" config user.email t@example.invalid
  git -C "$d" config user.name test
  (
    cd "$d"
    export SOPS_AGE_KEY_FILE="$work/owner.txt"
    printf 'MAIL_PASSWORD=s3cret\n' > plain.env
    sops --encrypt --input-type dotenv --output-type dotenv --filename-override secrets/apps/web/.env.sops plain.env > secrets/apps/web/.env.sops
    printf 'notify_ntfy_token=tk_x\n' > plain.env
    sops --encrypt --input-type dotenv --output-type dotenv --filename-override secrets/host/vars.env.sops plain.env > secrets/host/vars.env.sops
    printf 'ANSIBLE_HOSTS_B64=eA==\n' > plain.env
    sops --encrypt --input-type dotenv --output-type dotenv --filename-override secrets/recovery.sops plain.env > secrets/recovery.sops
    printf -- '-----BEGIN KEY-----\nabc\n' > plain.pem
    sops --encrypt --input-type binary --output-type binary --filename-override secrets/apps/web/config/oidc.pem.sops plain.pem > secrets/apps/web/config/oidc.pem.sops
    rm -f plain.env plain.pem
    git add -A && git commit -q -m init
  )
}

# rekey <dir> — run rekey_secrets_to_box with the box's key read as NEW.
rekey() {
  (
    cd "$1"
    export SOPS_AGE_KEY_FILE="$work/owner.txt" HOST_ALIAS=testbox DRY_RUN=0
    # shellcheck disable=SC1091
    source "$scaffold/scripts/server/lib/orchestrate.sh"
    read_server_age_pub() { SERVER_AGE_PUB="$NEW"; }
    rekey_secrets_to_box
  ) 2>&1
}

decrypts_with() {  # decrypts_with <key> <dir> <file>
  local t=dotenv
  [[ "$3" == *.env.sops || "$3" == *recovery.sops ]] || t=binary
  (cd "$2" && SOPS_AGE_KEY_FILE="$work/$1.txt" sops --decrypt --input-type "$t" --output-type "$t" "$3" >/dev/null 2>&1)
}

files=(secrets/apps/web/.env.sops secrets/host/vars.env.sops secrets/apps/web/config/oidc.pem.sops)

# --- a rebuild: three rules, the old server key on two of them ------------
r="$work/rebuild"
new_repo "$r" "# SOPS recipients.
#   server   ${OLD:0:10}…  the old box
#   owner    ${OWNER:0:10}…  the owner's laptop key
creation_rules:
  - path_regex: ^secrets/recovery\\.sops\$
    age: >-
      $OWNER,
      $RECOVERY
  # The site play's secret variables: the server key is a recipient.
  - path_regex: ^secrets/host/vars\\.env\\.sops\$
    age: >-
      $OLD,
      $OWNER,
      $RECOVERY
  - path_regex: ^secrets/.*\\.sops\$
    age: >-
      $OLD,
      $OWNER,
      $RECOVERY
"
out="$(rekey "$r")" && ok "a rebuild with a secrets/host/ rule re-keys" || bad "a rebuild with a secrets/host/ rule re-keys: $out"
[[ "$out" == *"(replaced)"* ]] && ok "the old server key is reported replaced" || bad "the old server key is reported replaced: $out"
[[ "$(grep -c "$NEW" "$r/.sops.yaml")" == 2 ]] && ok "the new key is on the host rule and the general rule" || bad "the new key is on both server rules"
grep -q "$OLD" "$r/.sops.yaml" && bad "the old server key is gone from .sops.yaml" || ok "the old server key is gone from .sops.yaml"
sed -n '/recovery/,/path_regex: \^secrets\/host/p' "$r/.sops.yaml" | grep -q "$NEW" && bad "the recovery rule is unchanged" || ok "the recovery rule is unchanged"
grep -q "server   ${NEW:0:10}…" "$r/.sops.yaml" && ok "the header comment names the new key" || bad "the header comment names the new key"
grep -q "owner    ${OWNER:0:10}…" "$r/.sops.yaml" && ok "the header comment keeps the owner key" || bad "the header comment keeps the owner key"
for f in "${files[@]}"; do
  decrypts_with new "$r" "$f" && ok "the new server key decrypts $f" || bad "the new server key decrypts $f"
  decrypts_with old "$r" "$f" && bad "the old server key no longer decrypts $f" || ok "the old server key no longer decrypts $f"
  decrypts_with recovery "$r" "$f" && ok "the recovery key still decrypts $f" || bad "the recovery key still decrypts $f"
done
decrypts_with new "$r" secrets/recovery.sops && bad "recovery.sops is not encrypted to the server" || ok "recovery.sops is not encrypted to the server"
[[ "$(git -C "$r" log --oneline | wc -l | tr -d ' ')" == 2 ]] && ok "the re-key is committed" || bad "the re-key is committed"
[[ "$(git -C "$r" log -1 --format=%s)" == *"[skip ci]" ]] && ok "the re-key commit is marked [skip ci]" || bad "the re-key commit is marked [skip ci]: $(git -C "$r" log -1 --format=%s)"

# --- a re-run changes nothing ---------------------------------------------
out="$(rekey "$r")" && ok "a re-run succeeds" || bad "a re-run succeeds: $out"
[[ "$out" == *"already names the server key"* ]] && ok "a re-run reports the key present" || bad "a re-run reports the key present: $out"
[[ "$(git -C "$r" log --oneline | wc -l | tr -d ' ')" == 2 ]] && ok "a re-run makes no commit" || bad "a re-run makes no commit"

# --- restore.sh --drill --scaffold: the submodule pointer rides in the commit
sub="$work/scaffold-src"
git init -q "$sub" && git -C "$sub" -c user.email=t@e -c user.name=t commit -q --allow-empty -m one
git -C "$r" -c protocol.file.allow=always submodule add -q "$sub" scaffold 2>/dev/null
git -C "$r" commit -q -m "add the scaffold"
git -C "$r/scaffold" -c user.email=t@e -c user.name=t commit -q --allow-empty -m "unmerged change"
want="$(git -C "$r/scaffold" rev-parse HEAD)"
sed -i.bak "s/$NEW/$OLD/" "$r/.sops.yaml" && rm -f "$r/.sops.yaml.bak"
out="$(
  cd "$r"
  export SOPS_AGE_KEY_FILE="$work/owner.txt" HOST_ALIAS=testbox DRY_RUN=0
  # shellcheck disable=SC1091
  source "$scaffold/scripts/server/lib/orchestrate.sh"
  # shellcheck disable=SC2034,SC2329  # called by rekey_secrets_to_box
  read_server_age_pub() { SERVER_AGE_PUB="$NEW"; }
  # shellcheck disable=SC2034  # read by rekey_secrets_to_box
  REKEY_EXTRA_PATHS=(scaffold)
  rekey_secrets_to_box 2>&1
)" || bad "a re-key carrying the scaffold pointer: $out"
[[ "$(git -C "$r" rev-parse HEAD:scaffold)" == "$want" ]] && ok "the re-key commit carries the scaffold pointer named in REKEY_EXTRA_PATHS" || bad "the re-key commit carries the scaffold pointer"

# --- a new repo with the template's placeholder ---------------------------
r="$work/placeholder"
new_repo "$r" "creation_rules:
  - path_regex: ^secrets/recovery\\.sops\$
    age: >-
      $OWNER,
      $RECOVERY
  - path_regex: ^secrets/.*\\.sops\$
    age: >-
      $OWNER,
      $RECOVERY
"
# The template's general rule carries "<server public key>" before the owner.
python3 -I - "$r/.sops.yaml" "$OWNER" <<'PY'
import sys
p, owner = sys.argv[1], sys.argv[2]
t = open(p).read()
head, sep, tail = t.partition("^secrets/.*\\.sops$")
if "<server public key>" not in tail:
    tail = tail.replace(owner, "<server public key>,\n      " + owner, 1)
open(p, "w").write(head + sep + tail)
PY
out="$(rekey "$r")" && ok "a new repo with a placeholder re-keys" || bad "a new repo with a placeholder re-keys: $out"
[[ "$out" == *"(placeholder)"* ]] && ok "the placeholder is reported" || bad "the placeholder is reported: $out"
grep -q "<server public key>" "$r/.sops.yaml" && bad "the placeholder is replaced" || ok "the placeholder is replaced"
decrypts_with new "$r" secrets/apps/web/.env.sops && ok "the new key decrypts the env file" || bad "the new key decrypts the env file"

# --- a new repo whose rules name only the owner and recovery keys ---------
r="$work/added"
new_repo "$r" "creation_rules:
  - path_regex: ^secrets/recovery\\.sops\$
    age: >-
      $OWNER,
      $RECOVERY
  - path_regex: ^secrets/host/vars\\.env\\.sops\$
    age: >-
      $OWNER,
      $RECOVERY
  - path_regex: ^secrets/.*\\.sops\$
    age: $OWNER,$RECOVERY
"
out="$(rekey "$r")" && ok "a new repo with no server key re-keys" || bad "a new repo with no server key re-keys: $out"
[[ "$out" == *"(added)"* ]] && ok "the key is reported added" || bad "the key is reported added: $out"
for f in "${files[@]}"; do
  decrypts_with new "$r" "$f" && ok "the added key decrypts $f" || bad "the added key decrypts $f"
done

# --- a rule set the script cannot read is refused, unchanged --------------
r="$work/ambiguous"
mkdir -p "$r"
printf 'creation_rules:\n  - path_regex: ^secrets/recovery\\.sops$\n    age: %s\n  - path_regex: ^secrets/host/.*$\n    age: %s,%s\n  - path_regex: ^secrets/.*\\.sops$\n    age: %s,%s\n' \
  "$OWNER" "$OLD" "$OWNER" "$RECOVERY" "$OWNER" > "$r/.sops.yaml"
before="$(cat "$r/.sops.yaml")"
out="$(python3 -I "$scaffold/scripts/server/sops-server-key.py" "$r/.sops.yaml" "$NEW")"
[[ "$out" == error:*"more than one key"* ]] && ok "two candidate server keys are refused" || bad "two candidate server keys are refused: $out"
[[ "$(cat "$r/.sops.yaml")" == "$before" ]] && ok "a refused .sops.yaml is left unchanged" || bad "a refused .sops.yaml is left unchanged"
out="$(python3 -I "$scaffold/scripts/server/sops-server-key.py" "$r/.sops.yaml" not-a-key)"
[[ "$out" == error:* ]] && ok "a malformed server key is refused" || bad "a malformed server key is refused"

# --- the store type for each secrets file ---------------------------------
# shellcheck disable=SC1091
types="$(source "$scaffold/scripts/server/lib/orchestrate.sh" && for f in secrets/.env.sops secrets/apps/a/.env.sops secrets/host/vars.env.sops secrets/recovery.sops secrets/apps/a/config/oidc.pem.sops; do printf '%s ' "$(sops_file_type "$f")"; done)"
[[ "$types" == "dotenv dotenv dotenv dotenv binary " ]] && ok "env files and recovery.sops are dotenv; whole files are binary" || bad "sops_file_type: $types"

if ((failures)); then
  echo "$failures check(s) failed"
  exit 1
fi
echo "all re-key checks passed"
