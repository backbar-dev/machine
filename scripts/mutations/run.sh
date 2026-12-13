#!/usr/bin/env bash
# run.sh — the security mutation catalogue (docs/assurance/mutations.md).
#
#   bash scripts/mutations/run.sh            run every active mutation
#   bash scripts/mutations/run.sh ID...      run only these
#   bash scripts/mutations/run.sh --list     print the catalogue and exit
#
# For each active row of scripts/mutations/catalogue.tsv, the baseline runs
# first: the check must pass on the repository as it is, or a failing
# mutant would prove nothing. Then the mutant runs: a throwaway copy of the
# repository with the control turned off (or the gate fed the input it must
# refuse), and the check must fail. A mutant the check does not catch is a
# gap. The run exits 1 on any gap or broken baseline, and writes a table to
# $GITHUB_STEP_SUMMARY when it is set.
#
# Needs bash, python3, git and docker (with compose). The guard mutation
# reads the gateway's deploy/auth.caddy from backbar-dev/interlock main
# over HTTPS, or from $MUTATION_AUTH_CADDY when that names a local file.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
CATALOGUE="$HERE/catalogue.tsv"
UBUNTU_IMAGE="ubuntu:24.04@sha256:562111b88caa79c71391c0c4d3c2114a7d5c35915c20561fd893cb1e07929e6b"
GATEWAY_REPO=backbar-dev/interlock

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

rows() { grep -v '^#' "$CATALOGUE" | grep -v '^[[:space:]]*$'; }
field() { cut -f"$2" <<<"$1"; }

# A throwaway copy of the working tree (tracked and new files, without .git).
copy_repo() {
  local dest="$TMP/$1"
  rm -rf "$dest"; mkdir -p "$dest"
  (cd "$REPO" && git ls-files -z --cached --others --exclude-standard | tar --null -T - -cf -) \
    | tar -xf - -C "$dest"
  printf '%s' "$dest"
}

# caught_by CHECK ARGS... -- PATTERN OUTPUT: run the check on a mutant. It
# passing is a gap (0). It failing counts as caught (1) only when its output
# matches PATTERN, the failure the mutation should cause; a failure for any
# other reason means the mutant broke something else (3).
caught_by() {
  local args=() rc=0
  while [[ "$1" != -- ]]; do args+=("$1"); shift; done
  shift
  "${args[@]}" || rc=$?
  (( rc == 0 )) && return 0
  if grep -Eq "$1" "$2"; then return 1; fi
  echo "   the check failed, but not with the expected failure ($1):" >&2
  tail -n 15 "$2" >&2
  return 3
}

# --- compose-cap-drop ---------------------------------------------------------
compose_audit() {  # compose_audit TREE
  local cfg="$TMP/compose.json"
  DOMAIN=example.org docker compose -p mutation -f "$1/docker/caddy.base.yml" config --format json >"$cfg"
  python3 "$1/ansible/files/compose-audit/check-compose-hardening.py" \
    --compose-config "$cfg" --compose-project mutation >"$TMP/compose-audit.out" 2>&1
}
baseline_compose_cap_drop() { compose_audit "$REPO"; }
mutant_compose_cap_drop() {
  local t; t="$(copy_repo cap-drop)"
  python3 - "$t/docker/caddy.base.yml" <<'PY'
import re, sys
p = sys.argv[1]
lines = open(p, encoding="utf-8").read().split("\n")
out, svc, skip, removed = [], None, False, 0
for l in lines:
    m = re.match(r"^  ([a-z][a-z0-9_-]*):\s*$", l)
    if m:
        svc = m.group(1)
    if skip and re.match(r"^      - ", l):
        continue
    skip = False
    if svc == "caddy" and re.match(r"^    cap_drop:\s*$", l):
        skip, removed = True, removed + 1
        continue
    out.append(l)
if removed != 1:
    sys.exit("the caddy service's cap_drop was not found exactly once")
open(p, "w", encoding="utf-8").write("\n".join(out))
PY
  grep -q 'cap_drop' <(sed -n '/^  caddy:/,/^  [a-z]/p' "$t/docker/caddy.base.yml") && return 3
  caught_by compose_audit "$t" -- '^\[WARN\] mutation-caddy-1: 5\.3 cap_drop ALL$' "$TMP/compose-audit.out"
}

# --- guard-header-strip -------------------------------------------------------
gateway_snippet() {  # the gateway's deploy/auth.caddy, into $TMP/auth.caddy
  [[ -s "$TMP/auth.caddy" ]] && return 0
  if [[ -n "${MUTATION_AUTH_CADDY:-}" ]]; then
    cp "$MUTATION_AUTH_CADDY" "$TMP/auth.caddy"
  else
    curl -fsSL --max-time 60 "https://raw.githubusercontent.com/$GATEWAY_REPO/main/deploy/auth.caddy" -o "$TMP/auth.caddy"
  fi
  grep -q '^(strip_client_identity) {' "$TMP/auth.caddy" || { echo "the gateway's auth.caddy has no strip_client_identity snippet" >&2; return 3; }
}
forward_auth_test() {  # forward_auth_test TREE AUTH_CADDY
  local server="$TMP/server"
  rm -rf "$server"; mkdir -p "$server/apps/auth"
  cp "$2" "$server/apps/auth/auth.caddy"
  ln -s "$1" "$server/scaffold"
  SERVER_ROOT="$server" bash "$1/scripts/server/ci-forward-auth-test.sh" >"$TMP/forward-auth.out" 2>&1
}
baseline_guard_header_strip() { gateway_snippet && forward_auth_test "$REPO" "$TMP/auth.caddy"; }
mutant_guard_header_strip() {
  gateway_snippet || return 3
  # Every request_header line inside the strip_client_identity snippet goes.
  awk '/^\(strip_client_identity\) \{/ { inside = 1 }
       inside && /^[[:space:]]*request_header[[:space:]]+-/ { next }
       inside && /^\}/ { inside = 0 }
       { print }' "$TMP/auth.caddy" >"$TMP/auth-mutant.caddy"
  cmp -s "$TMP/auth.caddy" "$TMP/auth-mutant.caddy" && return 3
  caught_by forward_auth_test "$REPO" "$TMP/auth-mutant.caddy" -- 'FAIL: client Remote-(Email|Groups|Name) not leaked' "$TMP/forward-auth.out"
}

# --- deploy-unsigned, deploy-untrusted ----------------------------------------
deploy_gate() {  # deploy_gate MODE: 0 accepted, 1 refused, 3 broken
  local rc=0
  docker run --rm -v "$REPO":/r:ro "$UBUNTU_IMAGE" bash /r/scripts/mutations/deploy-gate.sh "$1" \
    >"$TMP/deploy-gate-$1.out" 2>&1 || rc=$?
  [[ $rc -le 1 ]] || return 3
  return "$rc"
}
baseline_deploy_unsigned() { deploy_gate signed; }
mutant_deploy_unsigned() { deploy_gate unsigned; }
baseline_deploy_untrusted() { deploy_gate signed; }
mutant_deploy_untrusted() { deploy_gate untrusted; }

# --- The run --------------------------------------------------------------------
fn() { printf '%s' "${1//-/_}"; }

if [[ "${1:-}" == --list ]]; then
  rows | awk -F'\t' '{ printf "%-22s %-8s %s\n", $1, $5, $2 }'
  exit 0
fi

# Every active row has its functions, and every function its row.
problems=0
while IFS= read -r row; do
  id="$(field "$row" 1)"; status="$(field "$row" 5)"
  case "$status" in
    active)
      for kind in baseline mutant; do
        declare -F "${kind}_$(fn "$id")" >/dev/null || { echo "run.sh: $id is active but has no ${kind}_$(fn "$id")" >&2; problems=1; }
      done ;;
    pending) [[ -n "$(field "$row" 6)" ]] || { echo "run.sh: $id is pending without a reason" >&2; problems=1; } ;;
    *) echo "run.sh: $id has an unknown status '$status'" >&2; problems=1 ;;
  esac
done < <(rows)
while IFS= read -r f; do
  id="${f#mutant_}"; id="${id//_/-}"
  rows | cut -f1,5 | grep -qx "$id	active" || { echo "run.sh: $f has no active row in the catalogue" >&2; problems=1; }
done < <(declare -F | awk '{ print $3 }' | grep '^mutant_')
(( problems == 0 )) || exit 2

want=("$@")
results=(); gaps=0; broken=0
while IFS= read -r row; do
  id="$(field "$row" 1)"; status="$(field "$row" 5)"
  if (( ${#want[@]} )) && [[ ! " ${want[*]} " == *" $id "* ]]; then continue; fi
  if [[ "$status" == pending ]]; then
    results+=("$id	pending	$(field "$row" 6)")
    continue
  fi
  echo "== $id: $(field "$row" 3)"
  rc=0; "baseline_$(fn "$id")" || rc=$?
  if (( rc != 0 )); then
    echo "   the baseline failed (status $rc), so the mutant would prove nothing"
    results+=("$id	baseline failed	the check fails on the repository as it is (status $rc)")
    broken=1; continue
  fi
  rc=0; "mutant_$(fn "$id")" || rc=$?
  case "$rc" in
    0) echo "   NOT CAUGHT: $(field "$row" 4)"
       results+=("$id	not caught	$(field "$row" 4), but it passed"); gaps=1 ;;
    3) echo "   the mutant could not be built or run"
       results+=("$id	broken	the mutant could not be built or run"); broken=1 ;;
    *) echo "   caught"
       results+=("$id	caught	$(field "$row" 4)") ;;
  esac
done < <(rows)

summary="$(printf '| Mutation | Result | Detail |\n|---|---|---|\n'; printf '%s\n' "${results[@]}" | awk -F'\t' '{ printf "| %s | %s | %s |\n", $1, $2, $3 }')"
echo; echo "$summary"
if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
  { echo "## Security mutation catalogue"; echo; echo "$summary"; } >>"$GITHUB_STEP_SUMMARY"
fi
if (( gaps )); then echo "run.sh: a control's mutation was not caught; that control is a gap" >&2; fi
if (( broken )); then echo "run.sh: a baseline or a mutant broke; see the output above" >&2; fi
(( gaps == 0 && broken == 0 ))
