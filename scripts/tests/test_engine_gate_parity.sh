#!/usr/bin/env bash
# Every gate the shell deploy wrapper runs must also run in the deploy engine
# (docs/deploy-engine.md, "Admission and the per-app gates"): a server that opts into
# vps-deployd must not lose a check the shell would have made. Each row pairs
# what the wrapper calls with where the engine calls the same helper. A row
# whose shell side is absent (its pull request not merged yet) is skipped,
# unless it begins with "!": those must be present on both sides. Tokens are
# matched only on lines that are not comments, so a name in a message or a
# comment does not count as a call.
#
# This test only shows that both paths name each helper. What each path
# does with it (the order, the exit codes, the alerts, the rollback and the
# hooks) is tested by the behavioural parity tests in
# deployd/internal/engine/parity_test.go, deployd/internal/system/hooks_test.go
# and deployd/cmd/vps-deployd/main_test.go, which assert the shell wrapper's
# behaviour line by line and read auto-deploy and the wrapper to do it.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
wrapper=ansible/roles/deploy-user/templates/vps-deploy.j2
fail=0
# code FILE prints FILE without its comment lines. Matched with a here-string,
# not a pipe, so that grep -q stopping early is not a pipefail failure.
code() { grep -vE '^[[:space:]]*(#|//)' "$1" || true; }
while IFS='|' read -r shell_token engine_file engine_token; do
  [[ -n "$shell_token" ]] || continue
  required=0
  if [[ "$shell_token" == '!'* ]]; then required=1; shell_token="${shell_token#!}"; fi
  if ! grep -qF -- "$shell_token" <<<"$(code "$wrapper")"; then
    if [[ $required -eq 1 ]]; then
      echo "FAIL: the wrapper does not run $shell_token, which it must"
      fail=1
    else
      echo "skip: the wrapper does not run $shell_token"
    fi
    continue
  fi
  if grep -qF -- "$engine_token" <<<"$(code "$engine_file")"; then
    echo "ok:   $shell_token runs in the wrapper and in $engine_file"
  else
    echo "FAIL: the wrapper runs $shell_token, but $engine_file does not ($engine_token)"
    fail=1
  fi
done <<'ROWS'
vps-deploy-stack-gate|deployd/cmd/vps-deployd/main.go|/usr/local/sbin/vps-deploy-stack-gate
!out="$("$compose_project" "$dir" /usr/local/sbin/vps-deploy-stack-gate "$dir" 2>&1)"|deployd/internal/system/gates.go|g.R.Output(10*time.Minute, dir, nil, g.StackGateBin, dir)
!stack_gate "$release"|deployd/internal/engine/engine.go|e.W.Gates.Stack(r.Release)
check-app-declarations.py|deployd/internal/system/gates.go|check-app-declarations.py
vps-deploy-precheck|deployd/cmd/vps-deployd/main.go|/usr/local/sbin/vps-deploy-precheck
!/usr/local/sbin/vps-deploy-stale-mounts /opt/deploy|deployd/cmd/vps-deployd/main.go|/usr/local/sbin/vps-deploy-stale-mounts
vps-container-logs save|deployd/internal/system/host.go|vps-container-logs
vps-release prepare|deployd/internal/system/releases.go|"prepare"
vps-release recheck|deployd/internal/system/releases.go|"recheck"
vps-deploy-probes|deployd/cmd/vps-deployd/main.go|/usr/local/sbin/vps-deploy-probes
vps-secrets-render|deployd/internal/system/releases.go|vps-release
docker image prune -af|deployd/internal/system/stack.go|"image", "prune", "-af"
ROWS
# The stack gate's checks live in one script both paths run; neither may
# call them on its own, or the two would drift again.
for token in render-egress.py render-app-uids.py check-generated-sync.sh check-caddy-adapt.sh; do
  for f in "$wrapper" deployd/internal/system/*.go deployd/internal/engine/*.go; do
    case "$f" in *_test.go) continue ;; esac
    if grep -qF -- "$token" <<<"$(code "$f")"; then
      echo "FAIL: $f calls $token itself; it belongs in vps-deploy-stack-gate"
      fail=1
    fi
  done
done
exit "$fail"
