#!/usr/bin/env bash
# Tests for vuln-scan.sh with a stub docker: each image is scanned once (to
# JSON, with the Docker socket), the table is made from that JSON by `trivy
# convert` with no socket and no network, the summary counts come from the
# JSON, and an image that cannot be scanned is counted as failed. No Docker or
# network needed.
# shellcheck disable=SC2015  # ok never fails, so A && ok || bad is if-then-else here
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
fails=0
ok() { echo "ok   $*"; }
bad() { echo "FAIL $*"; fails=$((fails + 1)); }

mkdir -p "$TMP/bin"
# Two running images; "sha256:bbb" fails to scan when /tmp/.../fail-bbb exists.
cat > "$TMP/bin/docker" <<EOF
#!/bin/bash
echo "\$*" >> "$TMP/docker.log"
case "\$1" in
  ps) printf 'c1\nc2\nc3\n' ;;
  inspect) printf 'sha256:aaa ghcr.io/example/app:1@sha256:1111\nsha256:bbb postgres:17\nsha256:aaa ghcr.io/example/app:1@sha256:1111\n' ;;
  pull) : ;;
  run)
    case " \$* " in
      *" image "*)
        id="\${*: -1}"
        if [[ "\$id" == sha256:bbb && -e "$TMP/fail-bbb" ]]; then echo "scan error" >&2; exit 1; fi
        printf '{"Metadata":{"RepoDigests":["%s@sha256:x"]},"Results":[{"Vulnerabilities":[{"VulnerabilityID":"CVE-1","PkgName":"p","InstalledVersion":"1","FixedVersion":"2","Severity":"CRITICAL"},{"VulnerabilityID":"CVE-2","PkgName":"q","Severity":"HIGH"}]}]}\n' "\$id" ;;
      *" convert "*) echo "TABLE" ;;
      *) echo "unexpected run: \$*" >&2; exit 2 ;;
    esac ;;
  *) echo "unexpected docker \$*" >&2; exit 2 ;;
esac
EOF
chmod +x "$TMP/bin/docker"

scan() {
  : > "$TMP/docker.log"
  PATH="$TMP/bin:$PATH" STATE_DIR="$TMP/state" CACHE_DIR="$TMP/cache" NOTIFY=0 GRACE_DAYS=0 \
    TRIVY_IMAGE=aquasec/trivy:test bash "$HERE/vuln-scan.sh" > "$TMP/out.log" 2>&1
}

rc=0; scan || rc=$?
out="$TMP/state/$(date -u +%F)"
[[ $rc -eq 0 ]] && ok "a clean run exits 0" || bad "a clean run exited $rc: $(cat "$TMP/out.log")"
[[ "$(grep -c ' image ' "$TMP/docker.log")" -eq 2 ]] && ok "each distinct image is scanned once" \
  || bad "image scans: $(grep ' image ' "$TMP/docker.log")"
grep ' image ' "$TMP/docker.log" | grep -q -- '--format json' && ! grep ' image ' "$TMP/docker.log" | grep -q -- '--format table' \
  && ok "the scan writes JSON only" || bad "the scan is not JSON-only: $(grep ' image ' "$TMP/docker.log")"
[[ "$(grep -c ' convert ' "$TMP/docker.log")" -eq 2 ]] && ok "each table is converted from the JSON" \
  || bad "convert calls: $(grep ' convert ' "$TMP/docker.log" || true)"
conv="$(grep ' convert ' "$TMP/docker.log")"
[[ "$conv" == *"--network none"* && "$conv" != *docker.sock* ]] && ok "convert runs with no network and no Docker socket" \
  || bad "convert has network or the socket: $conv"
[[ -s "$out/trivy-ghcr.io_example_app_1.txt" && -s "$out/trivy-ghcr.io_example_app_1.json" && -s "$out/trivy-postgres_17.txt" ]] \
  && ok "each image has a table and a JSON report" || bad "reports missing: $(ls "$out")"
head -n1 "$out/summary.txt" | grep -qx 'TOTAL HIGH=2 CRITICAL=2 CRITICAL_FIXABLE=2 OVERDUE=2 SCANNED=2 FAILED=0' \
  && ok "the summary counts come from the JSON" || bad "summary: $(head -n1 "$out/summary.txt")"

touch "$TMP/fail-bbb"
rc=0; scan || rc=$?
[[ $rc -eq 1 ]] && ok "a run with an image that failed exits 1" || bad "a failed image exited $rc"
head -n1 "$out/summary.txt" | grep -q 'SCANNED=1 FAILED=1' && ok "the failed image is counted" \
  || bad "summary: $(head -n1 "$out/summary.txt")"
[[ ! -e "$out/trivy-postgres_17.json" && ! -e "$out/trivy-postgres_17.txt" ]] && grep -qx postgres:17 "$out/failed.txt" \
  && ok "the failed image leaves no report and is named in failed.txt" || bad "failed image reports: $(ls "$out")"
[[ "$(grep -c ' convert ' "$TMP/docker.log")" -eq 1 ]] && ok "no table is converted for a failed scan" \
  || bad "convert calls after a failure: $(grep ' convert ' "$TMP/docker.log" || true)"

if (( fails )); then echo "$fails failure(s)"; exit 1; fi
echo "all vuln-scan tests passed"
