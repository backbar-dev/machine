#!/usr/bin/env bash
# Checks for 'setup.sh gateway-keys' with real encryption, run by CI's lint
# job (beside the other secrets checks) and by hand:
#
#   bash docker/tests/test-setup-gateway-keys.sh
#
# Needs sops, age-keygen and openssl. A throwaway server repo with its own age
# key. Each generated key must be 64 lowercase hex characters from its own
# draw, a key already set must never change, and no value may appear in what
# the script prints or on any sops command line.
# ok and bad always succeed, so 'test && ok || bad' cannot run both.
# shellcheck disable=SC2015
set -euo pipefail

here="$(cd "$(dirname "$0")/../.." && pwd)"
failures=0

ok() { echo "ok: $1"; }
bad() { echo "FAIL: $1"; failures=$((failures + 1)); }

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
repo="$work/server" stubs="$work/bin"
mkdir -p "$repo/scripts" "$repo/apps/auth" "$repo/apps/notes" "$stubs"
ln -s "$here" "$repo/scaffold"
printf 'include:\n  - apps/auth/docker-compose.yml\n' > "$repo/docker-compose.yml"
git -C "$repo" init -q
age-keygen -o "$work/key.txt" 2>/dev/null
pub="$(sed -n 's/^# public key: //p' "$work/key.txt")"
printf 'creation_rules:\n  - path_regex: ^secrets/.*\\.sops$\n    age: %s\n' "$pub" > "$repo/.sops.yaml"
export SOPS_AGE_KEY_FILE="$work/key.txt" SERVER_ROOT="$repo"

# Every sops call goes through a stub that records its command line, so the
# test can show that no value was ever passed as an argument.
real_sops="$(command -v sops)"
argv_log="$work/sops-argv.log"
cat > "$stubs/sops" <<EOF
#!/usr/bin/env bash
printf '%s\n' "\$*" >> "$argv_log"
exec "$real_sops" "\$@"
EOF
chmod +x "$stubs/sops"
export PATH="$stubs:$PATH"

f="secrets/apps/auth/.env.sops"
keys() { (cd "$repo" && bash "$here/scripts/server/setup.sh" gateway-keys "$@" 2>&1); }
plain() { (cd "$repo" && "$real_sops" --decrypt --input-type dotenv --output-type dotenv "$1"); }
value() { plain "$f" | sed -n "s/^$1=//p"; }
checklist() { (cd "$repo" && bash "$here/scripts/server/setup.sh" 2>&1 || true); }

# The checklist asks for the keys while they are missing.
out="$(checklist)"
[[ "$out" == *"has no SESSION_SECRET DATA_ENCRYPTION_KEY"*"setup.sh gateway-keys"* ]] \
  && ok "the checklist asks for the missing keys" || bad "the checklist asks for the missing keys"

# A new gateway: both keys are generated.
out="$(keys)" || bad "generating the keys exits 0: $out"
session="$(value SESSION_SECRET)" dek="$(value DATA_ENCRYPTION_KEY)"
[[ "$dek" =~ ^[0-9a-f]{64}$ ]] && ok "DATA_ENCRYPTION_KEY is 64 lowercase hex characters" \
  || bad "DATA_ENCRYPTION_KEY is 64 lowercase hex characters"
[[ "$session" =~ ^[0-9a-f]{64}$ ]] && ok "SESSION_SECRET is 64 lowercase hex characters" \
  || bad "SESSION_SECRET is 64 lowercase hex characters"
[[ -n "$dek" && "$dek" != "$session" ]] && ok "the two keys differ" || bad "the two keys differ"
[[ "$out" != *"$dek"* && "$out" != *"$session"* ]] && ok "no value is printed" || bad "a value was printed"
grep -q -e "$dek" -e "$session" "$repo/$f" && bad "the file on disk is encrypted" || ok "the file on disk is encrypted"
[[ "$(checklist)" != *"has no SESSION_SECRET"* && "$(checklist)" != *"DATA_ENCRYPTION_KEY."* ]] \
  && ok "the checklist is satisfied once the keys are set" || bad "the checklist is satisfied once the keys are set"

# A re-run changes nothing.
out="$(keys)" || bad "a re-run exits 0: $out"
[[ "$(value SESSION_SECRET)" == "$session" && "$(value DATA_ENCRYPTION_KEY)" == "$dek" ]] \
  && ok "a re-run leaves both keys unchanged" || bad "a re-run leaves both keys unchanged"
[[ "$out" == *"DATA_ENCRYPTION_KEY is already set"* && "$out" != *"$dek"* ]] \
  && ok "a re-run says the key was left alone, without the value" || bad "a re-run says the key was left alone, without the value: $out"

# Two servers never share a key: a second fresh draw differs from the first.
rm "$repo/$f"
keys >/dev/null
[[ "$(value DATA_ENCRYPTION_KEY)" != "$dek" && "$(value SESSION_SECRET)" != "$session" ]] \
  && ok "each run draws new values" || bad "each run draws new values"

# A key set by hand is kept, and only the missing one is generated.
rm "$repo/$f"
hand="$(printf 'ab%.0s' {1..32})"
printf '%s' "$hand" | bash "$here/scripts/server/set-app-secret.sh" auth DATA_ENCRYPTION_KEY >/dev/null
out="$(keys)" || bad "filling in a missing SESSION_SECRET exits 0: $out"
[[ "$(value DATA_ENCRYPTION_KEY)" == "$hand" && "$(value SESSION_SECRET)" =~ ^[0-9a-f]{64}$ ]] \
  && ok "an existing DATA_ENCRYPTION_KEY is kept and SESSION_SECRET is added" \
  || bad "an existing DATA_ENCRYPTION_KEY is kept and SESSION_SECRET is added"

# SESSION_SECRET alone may mean a gateway that has already stored data under
# a key derived from it: refused until a person says the gateway is new.
rm "$repo/$f"
printf '%s' "$hand" | bash "$here/scripts/server/set-app-secret.sh" auth SESSION_SECRET >/dev/null
before="$(plain "$f")"
out="$(keys)" && bad "SESSION_SECRET without DATA_ENCRYPTION_KEY is refused" \
  || ok "SESSION_SECRET without DATA_ENCRYPTION_KEY is refused"
[[ "$out" == *"--new-gateway"* ]] && ok "the refusal names --new-gateway" || bad "the refusal names --new-gateway: $out"
[[ "$(plain "$f")" == "$before" ]] && ok "a refusal writes nothing" || bad "a refusal writes nothing"
out="$(keys --new-gateway)" || bad "--new-gateway exits 0: $out"
[[ "$(value SESSION_SECRET)" == "$hand" && "$(value DATA_ENCRYPTION_KEY)" =~ ^[0-9a-f]{64}$ \
   && "$(value DATA_ENCRYPTION_KEY)" != "$hand" ]] \
  && ok "--new-gateway adds DATA_ENCRYPTION_KEY and keeps SESSION_SECRET" \
  || bad "--new-gateway adds DATA_ENCRYPTION_KEY and keeps SESSION_SECRET"

# Interlock takes the first administrator's code once. One that is there, or a
# gateway that may already have an administrator, is left alone.
[[ "$(value TOTP_SETUP_CODE)" =~ ^[0-9a-f]{64}$ ]] && ok "a gateway that has never run gets a setup code" || bad "no setup code"
code="$(value TOTP_SETUP_CODE)"
out="$(keys --new-gateway)"
[[ "$(value TOTP_SETUP_CODE)" == "$code" && "$out" != *"$code"* ]] && ok "a re-run keeps the setup code, and never shows it" || bad "the setup code changed or was shown"

# A stop at any call to sops leaves every value or none, and the same command
# then finishes. Before: a stop after the keys left no setup code for good.
cat > "$work/stop-sops" <<EOF
#!/usr/bin/env bash
case "\$1" in set|--encrypt)
  n=\$((\$(cat "$work/n") - 1)); echo \$n > "$work/n"
  if ((n == 0)); then kill -9 \$PPID; sleep 1; exit 1; fi ;;
esac
exec "$real_sops" "\$@"
EOF
chmod +x "$work/stop-sops"; mkdir "$work/stop"; ln -s ../stop-sops "$work/stop/sops"
for start in none other; do
  for at in 1 2 3 4 5; do
    rm -f "$repo/$f" "$repo/$f.new"
    [[ $start == none ]] || printf 'smtp' | bash "$here/scripts/server/set-app-secret.sh" auth EMAIL_BACKEND >/dev/null
    echo "$at" > "$work/n"
    (cd "$repo" && PATH="$work/stop:$PATH" bash "$here/scripts/server/setup.sh" gateway-keys --new-gateway) >/dev/null 2>&1 || true
    held="$(plain "$f" 2>/dev/null | grep -cE '^(SESSION_SECRET|DATA_ENCRYPTION_KEY|TOTP_SETUP_CODE)=' || true)"
    [[ "$held" == 0 || "$held" == 3 ]] || bad "a stop at call $at ($start) left $held of the three values"
    keys --new-gateway >/dev/null || bad "the run after a stop at call $at ($start)"
    [[ "$(plain "$f" | grep -cE '^(SESSION_SECRET|DATA_ENCRYPTION_KEY|TOTP_SETUP_CODE)=[0-9a-f]{64}$')" == 3 ]] \
      || bad "after a stop at call $at ($start), the next run does not finish the three values"
    [[ $start == none || "$(value EMAIL_BACKEND)" == smtp ]] || bad "another setting was lost"
  done
done
ok "a stop while the keys are written leaves all three values or none, and the next run finishes"

# A second gateway's folder is accepted; an app that is not a gateway is not.
mkdir -p "$repo/apps/auth-staff"
keys auth-staff >/dev/null || bad "a second gateway's keys are generated"
[[ "$(plain secrets/apps/auth-staff/.env.sops | grep -c '^[A-Z_]*=[0-9a-f]\{64\}$')" == 3 ]] \
  && ok "a second gateway gets both keys and a setup code" || bad "a second gateway gets both keys and a setup code"
keys notes >/dev/null && bad "an app that is not a gateway is refused" || ok "an app that is not a gateway is refused"
[[ ! -e "$repo/secrets/apps/notes" ]] && ok "a refused app gets no file" || bad "a refused app gets no file"
keys auth-missing >/dev/null && bad "a gateway with no folder is refused" || ok "a gateway with no folder is refused"

# A file this laptop cannot decrypt is never overwritten.
age-keygen -o "$work/other.txt" 2>/dev/null
cp "$work/key.txt" "$work/key.real"
cp "$work/other.txt" "$work/key.txt"
before="$(cat "$repo/$f")"
out="$(keys)" && bad "an undecryptable file is refused" || ok "an undecryptable file is refused"
[[ "$(cat "$repo/$f")" == "$before" ]] && ok "an undecryptable file is left untouched" || bad "an undecryptable file is left untouched"
cp "$work/key.real" "$work/key.txt"

# No value reached a sops command line in any of the runs above.
leaked=0
for v in "$session" "$dek" "$(value SESSION_SECRET)" "$(value DATA_ENCRYPTION_KEY)"; do
  grep -qF -- "$v" "$argv_log" && leaked=1
done
[[ -s "$argv_log" && "$leaked" == 0 ]] && ok "no value was passed on a sops command line" \
  || bad "no value was passed on a sops command line"

if ((failures)); then
  echo "$failures check(s) failed"
  exit 1
fi
echo "all setup.sh gateway-keys checks passed"
