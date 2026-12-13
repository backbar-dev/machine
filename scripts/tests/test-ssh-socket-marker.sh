#!/usr/bin/env bash
# The SSH socket move's refusal carries a marker that the drill build and the
# CIS scan look for, to reboot the box and run the play again. If the role and
# the two scripts stop agreeing on it, those runs stop instead of retrying.
#   bash scripts/tests/test-ssh-socket-marker.sh
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
MARKER=SSH-SOCKET-REBOOT-NEEDED
fail=0
role="$ROOT/ansible/roles/ssh-hardening/tasks/socket-activation.yml"
n="$(grep -c "$MARKER" "$role" || true)"
# The shell step's message, the refusal's message, and the comment naming it.
if [[ "$n" -lt 3 ]]; then echo "FAIL: $role names $MARKER $n time(s); the shell step and the refusal must both carry it"; fail=1; fi
for s in scripts/drillbox/build.sh scripts/cis/cis-scan.sh; do
  if ! grep -q "grep -q '$MARKER'" "$ROOT/$s"; then echo "FAIL: $s does not look for $MARKER"; fail=1; fi
done
[[ $fail -eq 0 ]] && echo "test-ssh-socket-marker: the role and both scripts agree on $MARKER"
exit "$fail"
