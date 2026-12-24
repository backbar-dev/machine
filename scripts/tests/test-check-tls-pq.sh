#!/usr/bin/env bash
# Tests for scripts/server/check-tls-pq.sh with stub clients: an OpenSSL that
# negotiates the hybrid passes, one that does not fails with its reason, an
# OpenSSL too old for ML-KEM is passed over, and with no capable client the
# script says nothing was checked (exit 2) rather than passing.
# The Go probe itself is tested by scripts/tls-probe's go test, and against a
# real Caddy in CI.
set -uo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$here/../server/check-tls-pq.sh"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
bad=0
expect() { # name, wanted exit, wanted prefix, actual exit, output
  if [[ "$4" == "$2" ]] && grep -q "^$3" <<<"$5"; then echo "ok   $1"
  else echo "FAIL $1: wanted exit $2 and '$3', got exit $4:"; echo "$5"; bad=1; fi
}
stub() { # dir, version line, s_client output
  mkdir -p "$T/$1"
  cat >"$T/$1/openssl" <<S
#!/bin/sh
[ "\$1" = version ] && { echo "$2"; exit 0; }
printf '%s\n' "$3"
S
  chmod +x "$T/$1/openssl"
}
mkdir -p "$T/empty"
stub good "OpenSSL 3.5.6 7 Apr 2026" $'Protocol version: TLSv1.3\nNegotiated TLS1.3 group: X25519MLKEM768'
stub classic "OpenSSL 3.6.0 1 Oct 2025" $'80:error:0A000410:SSL routines:ssl3_read_bytes:ssl/tls alert handshake failure'
stub old "OpenSSL 3.0.13 30 Jan 2024" $'Negotiated TLS1.3 group: X25519MLKEM768'
stub libre "LibreSSL 3.3.6" $'Negotiated TLS1.3 group: X25519MLKEM768'

run() { CHECK_TLS_PQ_OPENSSL="$1" CHECK_TLS_PQ_CLIENT="${2:-}" PATH="$T/empty:/usr/bin:/bin" \
          bash "$SCRIPT" example.org 2>&1; }

out="$(run "$T/good/openssl" openssl)"; rc=$?
expect "an OpenSSL that negotiates the hybrid passes" 0 "PASS tls-pq: example.org (example.org:443) negotiated" "$rc" "$out"
out="$(run "$T/classic/openssl" openssl)"; rc=$?
expect "a server without the hybrid fails with the alert" 1 "FAIL tls-pq: example.org (example.org:443) did not negotiate X25519MLKEM768.*handshake failure" "$rc" "$out"
out="$(run "$T/old/openssl" openssl)"; rc=$?
expect "OpenSSL 3.0 is passed over, and nothing is checked" 2 "NOT TESTED tls-pq: whether example.org negotiates .*Install one of them" "$rc" "$out"
out="$(run "$T/libre/openssl" openssl)"; rc=$?
expect "LibreSSL is passed over, and nothing is checked" 2 "NOT TESTED tls-pq" "$rc" "$out"
out="$(CHECK_TLS_PQ_CLIENT=openssl PATH="$T/empty:/usr/bin:/bin" bash "$SCRIPT" 2>&1)"; rc=$?
expect "no host is a usage error" 2 "usage:" "$rc" "$out"

exit "$bad"
