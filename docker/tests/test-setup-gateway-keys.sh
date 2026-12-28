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
  && [[ "$out" == *"DATA_ENCRYPTION_KEY AUTH_SIGNING_KEY."*"apps/auth/signing-keys.pub"* && "$out" != *"--public-line"* ]] \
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

# The apps' signing key: the published line is the one that Interlock makes from
# the seed. A re-run, and a key that somebody set, leave everything as it is.
pubfile="$repo/apps/auth/signing-keys.pub"
published() { grep -v '^#' "$pubfile" 2>/dev/null || true; }
line_of() { bash -c 'source "$1/scripts/server/lib/orchestrate.sh"; signing_key_line' _ "$here"; }
[[ "$(printf '9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60' | line_of)" \
   == "kPrK_qmxVWaYVA9wwBF6Iuo3vVzz7TxHCTwXBygrS4k 11qYAYKxCrfVS_7TyWQHOg7hcvPapiMlrwIaaPcHURo" ]] \
  && ok "the example key of RFC 8037 gives its public line" || bad "the example key of RFC 8037"
for wrong in "" abc "$(printf 'zz%.0s' {1..32})"; do printf '%s' "$wrong" | line_of && bad "'$wrong' was taken as a key"; done
seed="$(value AUTH_SIGNING_KEY)"
[[ "$seed" =~ ^[0-9a-f]{64}$ && "$(published)" == "$(printf '%s' "$seed" | line_of)" && "$out" != *"$seed"* ]] \
  && ok "a new gateway gets a signing key, and its public line is published" || bad "the signing key: $(published)"
grep -qF "$seed" "$pubfile" "$repo/$f" && bad "the signing key is in a file in the clear"
kept="$(cksum "$pubfile")"
checklist | grep -q -e AUTH_SIGNING_KEY -e signing-keys.pub && bad "the checklist names a signing key that is there" || ok "the checklist is satisfied with the signing key and its public line"
cp "$pubfile" "$work/pub"
for content in none "" "# only a comment"; do
  if [[ "$content" == none ]]; then rm "$pubfile"; else printf '%s\n' "$content" > "$pubfile"; fi
  [[ "$(checklist)" == *"signing-keys.pub is missing or lists no key"*"gateway-keys auth --public-line"* ]] \
    && ok "the checklist names a signing-keys.pub without a key ('$content')" || bad "the checklist with signing-keys.pub '$content'"
done
cp "$work/pub" "$pubfile"
cp "$repo/$f" "$work/sealed"
(cd "$repo" && "$real_sops" unset --input-type dotenv --output-type dotenv "$f" '["AUTH_SIGNING_KEY"]')
out="$(checklist)"
[[ "$out" == *"has no AUTH_SIGNING_KEY"*"scaffold/docs/07-auth.md"* ]] \
  && ok "the checklist names a missing signing key of a gateway that has its other keys" || bad "a missing AUTH_SIGNING_KEY: $out"
cp "$work/sealed" "$repo/$f"
keys >/dev/null; keys --new-gateway >/dev/null
[[ "$(value AUTH_SIGNING_KEY)" == "$seed" && "$(cksum "$pubfile")" == "$kept" ]] && ok "a re-run keeps the signing key and its public line" || bad "a re-run changed the signing key"
[[ "$(keys)" != *" ! "* ]] && ok "a key with its public line gives no warning" || bad "a warning without a cause"
rm "$pubfile"; out="$(keys)"
[[ ! -e "$pubfile" && "$out" == *"setup.sh gateway-keys auth --public-line"* ]] \
  && ok "a missing public line of a running server is reported with its command, and nothing is written" || bad "a missing public line: $out"
before="$(plain "$f")"; keys auth --public-line >/dev/null
[[ "$(published)" == "$(printf '%s' "$seed" | line_of)" && "$(plain "$f")" == "$before" ]] && ok "that command adds the line, and changes no secret" || bad "--public-line: $(published)"
awk '{ printf "%s\r\n", $0 }' "$pubfile" > "$work/crlf"; cp "$work/crlf" "$pubfile"; out="$(keys --new-gateway)"
cmp -s "$work/crlf" "$pubfile" && [[ "$out" != *" ! "* ]] && ok "a file with Windows line endings already lists the key" || bad "Windows line endings: $out"
printf '# ours\nkid other' > "$pubfile"; out="$(keys --new-gateway)"
[[ "$out" == *"also lists a key other than"* && "$(keys)" == *"also lists a key other than"* ]] && ok "another server's key in the file is reported" || bad "another key: $out"
[[ "$(cat "$pubfile")" == "# ours"$'\n'"kid other"$'\n'"$(printf '%s' "$seed" | line_of)" ]] \
  && ok "a run that stopped before the public line is finished, and other lines stay" || bad "the finished file: $(cat "$pubfile")"
rm "$pubfile" "$repo/$f"
printf '%s' "$(printf 'ab%.0s' {1..32})" | bash "$here/scripts/server/set-app-secret.sh" auth AUTH_SIGNING_KEY >/dev/null
keys >/dev/null
[[ "$(value AUTH_SIGNING_KEY)" == "$(printf 'ab%.0s' {1..32})" && "$(published)" == "$(value AUTH_SIGNING_KEY | line_of)" ]] \
  && ok "a signing key that somebody set is kept, and its public line is published" || bad "a signing key that somebody set"
# One decryption that fails, at any call, never replaces a value that is set.
mkdir "$work/fail"
cat > "$work/fail/sops" <<EOF
#!/usr/bin/env bash
case "\$1" in --decrypt)
  n=\$((\$(cat "$work/n") - 1)); echo \$n > "$work/n"
  ((n != 0)) || exit 1 ;;
esac
exec "$real_sops" "\$@"
EOF
chmod +x "$work/fail/sops"
hand="$(printf 'ab%.0s' {1..32})" reached=0 kept=1
for at in 1 2 3 4 5; do
  rm -f "$repo/$f" "$pubfile"
  for k in AUTH_SIGNING_KEY TOTP_SETUP_CODE; do printf '%s' "$hand" | bash "$here/scripts/server/set-app-secret.sh" auth $k >/dev/null; done
  echo "$at" > "$work/n"; rc=0
  (cd "$repo" && PATH="$work/fail:$PATH" bash "$here/scripts/server/setup.sh" gateway-keys --new-gateway) >/dev/null 2>&1 || rc=$?
  if (($(cat "$work/n") <= 0)); then reached=$((reached + 1)); ((rc != 0)) || bad "a failed decryption at call $at exits 0"; fi
  [[ "$(value AUTH_SIGNING_KEY)" == "$hand" && "$(value TOTP_SETUP_CODE)" == "$hand" ]] || { kept=0; bad "a failed decryption at call $at replaced a value"; }
done
((reached >= 2 && kept)) && ok "a decryption that fails stops the command, and a value that is set stays" || bad "the failed decryptions ($reached reached)"
# A server without one, whose gateway already has its other keys, gets none.
rm "$pubfile" "$repo/$f"
for k in SESSION_SECRET DATA_ENCRYPTION_KEY; do openssl rand -hex 32 | bash "$here/scripts/server/set-app-secret.sh" auth $k >/dev/null; done
keys >/dev/null; keys --new-gateway >/dev/null
[[ -z "$(value AUTH_SIGNING_KEY)" && ! -e "$pubfile" ]] && ok "an existing gateway without a signing key gets none" || bad "an existing gateway got a signing key"
# An openssl that knows no Ed25519, as macOS has, stops it before a file changes.
rm "$repo/$f"; mkdir "$work/old"
cat > "$work/old/openssl" <<EOF
#!/bin/sh
[ "\$1" != pkey ] || exit 1
exec "$(command -v openssl)" "\$@"
EOF
chmod +x "$work/old/openssl"
out="$(PATH="$work/old:$PATH" keys)" && bad "an openssl without Ed25519 was accepted"
[[ "$out" == *"cannot make Ed25519 keys"* && ! -e "$repo/$f" && ! -e "$pubfile" ]] && ok "an openssl without Ed25519 stops it, and nothing is written" || bad "an openssl without Ed25519: $out"
# With every key set there is nothing to write, so the same openssl, or a
# signing key of another form, gives a warning and the command goes on.
keys >/dev/null; before="$(cat "$repo/$f" "$pubfile")"
out="$(PATH="$work/old:$PATH" keys)" && [[ "$out" == *"could not check"*"openssl cannot make Ed25519 keys"* && "$(cat "$repo/$f" "$pubfile")" == "$before" ]] \
  && ok "a check with an openssl without Ed25519 warns and goes on" || bad "a check without Ed25519: $out"
printf 'another form' | bash "$here/scripts/server/set-app-secret.sh" auth AUTH_SIGNING_KEY >/dev/null
out="$(keys)" && [[ "$out" == *"could not check"* && "$(value AUTH_SIGNING_KEY)" == "another form" ]] \
  && ok "a check of a signing key of another form warns and goes on" || bad "a signing key of another form: $out"
rm "$repo/$f" "$pubfile"
keys >/dev/null; session="$(value SESSION_SECRET)" dek="$(value DATA_ENCRYPTION_KEY)" seed="$(value AUTH_SIGNING_KEY)"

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
  for at in 1 2 3 4 5 6; do
    rm -f "$repo/$f" "$repo/$f.new" "$pubfile"
    [[ $start == none ]] || printf 'smtp' | bash "$here/scripts/server/set-app-secret.sh" auth EMAIL_BACKEND >/dev/null
    echo "$at" > "$work/n"
    (cd "$repo" && PATH="$work/stop:$PATH" bash "$here/scripts/server/setup.sh" gateway-keys --new-gateway) >/dev/null 2>&1 || true
    held="$(plain "$f" 2>/dev/null | grep -cE '^(SESSION_SECRET|DATA_ENCRYPTION_KEY|TOTP_SETUP_CODE|AUTH_SIGNING_KEY)=' || true)"
    [[ "$held" == 0 || "$held" == 4 ]] || bad "a stop at call $at ($start) left $held of the four values"
    keys --new-gateway >/dev/null || bad "the run after a stop at call $at ($start)"
    [[ "$(plain "$f" | grep -cE '^(SESSION_SECRET|DATA_ENCRYPTION_KEY|TOTP_SETUP_CODE|AUTH_SIGNING_KEY)=[0-9a-f]{64}$')" == 4 && "$(published)" == "$(value AUTH_SIGNING_KEY | line_of)" ]] \
      || bad "after a stop at call $at ($start), the next run does not finish the four values"
    [[ $start == none || "$(value EMAIL_BACKEND)" == smtp ]] || bad "another setting was lost"
  done
done
ok "a stop while the keys are written leaves all four values or none, and the next run finishes"

# A second gateway's folder is accepted; an app that is not a gateway is not.
mkdir -p "$repo/apps/auth-staff"
keys auth-staff >/dev/null || bad "a second gateway's keys are generated"
[[ "$(plain secrets/apps/auth-staff/.env.sops | grep -c '^[A-Z_]*=[0-9a-f]\{64\}$')" == 4 && -s "$repo/apps/auth-staff/signing-keys.pub" ]] \
  && ok "a second gateway gets its keys and a setup code" || bad "a second gateway gets its keys and a setup code"
# The demonstration build does not start with a setup code, however the setting is written.
mkdir -p "$repo/apps/auth-demo"
for line in "      - DEMO_MODE=on" '      - "DEMO_MODE=on"' "      DEMO_MODE: 'on'" secret; do
  rm -rf "$repo/secrets/apps/auth-demo" "$repo/apps/auth-demo/signing-keys.pub"
  : > "$repo/apps/auth-demo/docker-compose.yml"
  if [[ "$line" == secret ]]; then printf on | bash "$here/scripts/server/set-app-secret.sh" auth-demo DEMO_MODE >/dev/null
  else printf '    environment:\n%s\n' "$line" > "$repo/apps/auth-demo/docker-compose.yml"; fi
  keys auth-demo >/dev/null; keys auth-demo --new-gateway >/dev/null
  got="$(plain secrets/apps/auth-demo/.env.sops | sed -n 's/=[0-9a-f]\{64\}$//p' | sort | paste -sd' ' -)"
  [[ "$got" == "AUTH_SIGNING_KEY DATA_ENCRYPTION_KEY SESSION_SECRET" && -s "$repo/apps/auth-demo/signing-keys.pub" ]] \
    && ok "a demonstration gateway gets its keys and no setup code ($line)" || bad "a demonstration gateway ($line): $got"
done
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
for v in "$session" "$dek" "$seed" "$(value SESSION_SECRET)" "$(value DATA_ENCRYPTION_KEY)"; do
  grep -qF -- "$v" "$argv_log" && leaked=1
done
[[ -s "$argv_log" && "$leaked" == 0 ]] && ok "no value was passed on a sops command line" \
  || bad "no value was passed on a sops command line"

if ((failures)); then
  echo "$failures check(s) failed"
  exit 1
fi
echo "all setup.sh gateway-keys checks passed"
