#!/usr/bin/env bash
# run-app-update-tests.sh [BASE] -- run apps/<app>/test-update.sh for each app
# that changed since the commit BASE, or for every app when there is no BASE or
# it cannot be read. Fails if one of them fails or holds no command.
#
# An update test proves that the app's pinned image starts on the data of each
# version a server could be running, and that those versions start again on what
# it wrote (docs/04-server-repo.md, "An update test"). The Compose Smoke job in
# server-ci.yml runs this on a pull request, and the merge gate requires it.
set -euo pipefail
cd "${SERVER_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)}"

base="${1:-}"
if [[ -n "$base" ]] && changed="$(git diff --name-only "$base...HEAD" -- apps)"; then
  apps="$(cut -d/ -f2 <<<"$changed" | sort -u)"
else
  apps="$(find apps -mindepth 1 -maxdepth 1 -type d -exec basename {} \;)"
fi

failed=()
while read -r app <&3; do
  test="apps/$app/test-update.sh"
  [[ -n "$app" && -f "$test" ]] || continue
  if ! grep -qE '^[[:space:]]*[^#[:space:]]' "$test"; then
    echo "$test holds no command, so it tests nothing." >&2
    failed+=("$app")
    continue
  fi
  echo "Running $test"
  bash "$test" </dev/null || failed+=("$app")
done 3<<<"$apps"
if (( ${#failed[@]} )); then
  echo "The update test failed for: ${failed[*]}. A server could not go back from this version, or could not take it." >&2
  exit 1
fi
