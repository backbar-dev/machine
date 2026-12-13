#!/usr/bin/env bash
# Tests `setup.sh age-keys`: a laptop with no owner key gets a hybrid
# post-quantum one (age1pq1...), readable only by its owner; an existing owner
# key, hybrid or classical, is left byte for byte as it was, with a note for a
# classical one; --recovery writes a hybrid recovery key into a new temporary
# folder, never beside the owner key; and an age-keygen too old for -pq is
# refused. Needs age-keygen 1.3.0 or later.
# shellcheck disable=SC2015,SC2016  # ok/bad report and never fail; the stub is written literally
set -uo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
setup="$here/../../scripts/server/setup.sh"
failures=0
ok() { echo "ok: $1"; }
bad() { echo "FAIL: $1"; failures=$((failures + 1)); }
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
run() { HOME="$work/home" SOPS_AGE_KEY_FILE="$1" bash "$setup" age-keys "${@:2}" 2>&1; }
mkdir -p "$work/home"

kf="$work/home/.config/sops/age/keys.txt"
out="$(run "$kf")"
pub="$(age-keygen -y "$kf" 2>/dev/null)"
[[ "$pub" == age1pq1* ]] && ok "a new owner key is hybrid" || bad "a new owner key is hybrid: $out"
[[ "$(stat -c %a "$kf" 2>/dev/null || stat -f %Lp "$kf")" == 600 ]] && ok "the owner key is readable by its owner only" || bad "owner key mode"

before="$(shasum -a 256 "$kf")"
out="$(run "$kf")"
[[ "$(shasum -a 256 "$kf")" == "$before" ]] && grep -q "hybrid post-quantum key and has been left unchanged" <<<"$out" \
  && ok "an existing hybrid owner key is left unchanged" || bad "existing hybrid key: $out"

classic="$work/classic.txt"; age-keygen -o "$classic" 2>/dev/null
before="$(shasum -a 256 "$classic")"
out="$(run "$classic")"
[[ "$(shasum -a 256 "$classic")" == "$before" ]] && grep -q "classical X25519 key" <<<"$out" \
  && ok "an existing classical owner key is left unchanged, with a note" || bad "existing classical key: $out"

out="$(run "$kf" --recovery)"
rk="$(sed -n 's/.*recovery key has been written to \(.*recovery-key\.txt\)$/\1/p' <<<"$out")"
[[ -n "$rk" && -f "$rk" && "$rk" != "$work/home/"* ]] && [[ "$(age-keygen -y "$rk")" == age1pq1* ]] \
  && ok "--recovery writes a hybrid recovery key into a temporary folder" || bad "--recovery: $out"
[[ "$(dirname "$rk")" != "$(dirname "$kf")" ]] && ok "the recovery key is not beside the owner key" || bad "recovery key location"
[[ -n "$rk" && "$(basename "$(dirname "$rk")")" == tmp.* ]] && rm -rf "$(dirname "$rk")"

mkdir -p "$work/oldbin"
printf '#!/bin/sh\n[ "$1" = --version ] && { echo v1.1.1; exit 0; }\nexit 1\n' >"$work/oldbin/age-keygen"; chmod +x "$work/oldbin/age-keygen"
out="$(PATH="$work/oldbin:$PATH" run "$work/none.txt")"; rc=$?
[[ $rc != 0 && ! -e "$work/none.txt" ]] && grep -q "cannot make hybrid post-quantum keys" <<<"$out" \
  && ok "an age-keygen older than 1.3.0 is refused" || bad "old age-keygen: rc=$rc $out"

(( failures == 0 )) && echo "all age-keys checks passed" || { echo "$failures failed"; exit 1; }
