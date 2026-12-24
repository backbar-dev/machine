#!/usr/bin/env bash
# check-tls-pq.sh -- does a server's HTTPS negotiate the X25519MLKEM768 hybrid?
#
#   bash scripts/server/check-tls-pq.sh [--insecure] HOST[:PORT] [SERVER_NAME]
#
# The client offers X25519MLKEM768 and nothing else, so the handshake either
# uses the hybrid or fails (docs/23-crypto-inventory.md). It runs on the
# laptop or in CI, not on the server: Ubuntu 24.04's OpenSSL 3.0 has no
# ML-KEM. The client is the first of these that can offer the hybrid:
#   1. an OpenSSL 3.5 or later on PATH, or Homebrew's openssl@3;
#   2. Go 1.25 or later (or any Go that can fetch it), running
#      scripts/tls-probe, which uses only the standard library.
#
# Exit 0: the hybrid was negotiated (a "PASS" line).
# Exit 1: it was not, or the handshake failed (a "FAIL" line saying why).
# Exit 2: no client here can offer the hybrid, so nothing was tested (a
#         "NOT TESTED" line with the reason).
# --insecure skips certificate verification, for a local test CA only.
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
insecure=0
if [[ "${1:-}" == "--insecure" ]]; then insecure=1; shift; fi
if [[ $# -lt 1 || $# -gt 2 ]]; then
  echo "usage: check-tls-pq.sh [--insecure] HOST[:PORT] [SERVER_NAME]" >&2
  exit 2
fi
addr="$1"
[[ "$addr" == *:* ]] || addr="$addr:443"
name="${2:-${addr%:*}}"

# An OpenSSL that has ML-KEM: 3.5 or later, and not LibreSSL.
capable_openssl() {
  local c v candidates
  # CHECK_TLS_PQ_OPENSSL names the one OpenSSL to try (the tests use it).
  if [[ -n "${CHECK_TLS_PQ_OPENSSL:-}" ]]; then candidates=("$CHECK_TLS_PQ_OPENSSL")
  else candidates=("$(command -v openssl 2>/dev/null)" /opt/homebrew/opt/openssl@3/bin/openssl /usr/local/opt/openssl@3/bin/openssl)
  fi
  for c in "${candidates[@]}"; do
    [[ -n "$c" && -x "$c" ]] || continue
    v="$("$c" version 2>/dev/null)" || continue
    if [[ "$v" =~ ^OpenSSL\ ([0-9]+)\.([0-9]+) ]] \
       && (( BASH_REMATCH[1] > 3 || (BASH_REMATCH[1] == 3 && BASH_REMATCH[2] >= 5) )); then
      printf '%s' "$c"; return 0
    fi
  done
  return 1
}

if [[ "${CHECK_TLS_PQ_CLIENT:-}" != go ]] && ossl="$(capable_openssl)"; then
  verify=(-verify_return_error)
  (( insecure )) && verify=()
  out="$("$ossl" s_client -connect "$addr" -servername "$name" -tls1_3 -groups X25519MLKEM768 \
          ${verify[@]+"${verify[@]}"} -brief </dev/null 2>&1)"
  if grep -qx 'Negotiated TLS1.3 group: X25519MLKEM768' <<<"$out"; then
    echo "PASS tls-pq: $name ($addr) negotiated TLS 1.3 with X25519MLKEM768 ($("$ossl" version | cut -d' ' -f1-2))"
    exit 0
  fi
  why="$(grep -m1 -iE 'alert|error|verif|refused|timed out|unknown' <<<"$out" | cut -c1-200)"
  echo "FAIL tls-pq: $name ($addr) did not negotiate X25519MLKEM768 when it was the only group offered: ${why:-no hybrid group in the handshake}"
  exit 1
fi

if [[ "${CHECK_TLS_PQ_CLIENT:-}" != openssl ]] && command -v go >/dev/null 2>&1; then
  args=()
  (( insecure )) && args+=(-insecure)
  if out="$(cd "$here/../tls-probe" && GOTOOLCHAIN="${GOTOOLCHAIN:-auto}" go run . ${args[@]+"${args[@]}"} "$addr" "$name" 2>&1)"; then
    echo "PASS tls-pq: $name ($addr) negotiated TLS 1.3 with X25519MLKEM768 (Go probe)"
    exit 0
  fi
  if grep -q '^FAIL tls-probe:' <<<"$out"; then
    echo "FAIL tls-pq: $name ($addr): $(grep -m1 '^FAIL tls-probe:' <<<"$out" | sed 's/^FAIL tls-probe: //' | cut -c1-200)"
    exit 1
  fi
  why="Go on this computer could not run the test: $(tr '\n' ' ' <<<"$out" | head -c 200)"
  echo "NOT TESTED tls-pq: $why. Install OpenSSL 3.5 or later, or Go 1.25 or later, then run the test again."
  exit 2
fi

echo "NOT TESTED tls-pq: whether $name negotiates TLS 1.3 with X25519MLKEM768 was not tested, because this computer has neither OpenSSL 3.5 or later nor Go 1.25 or later. Install one of them, then run the test again."
exit 2
