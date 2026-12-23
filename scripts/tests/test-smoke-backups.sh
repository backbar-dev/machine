#!/usr/bin/env bash
# The final check's backup section, against a stub ssh that answers as a
# server would: sign-in data that no backup service names is a failure.
set -euo pipefail
here="$(cd "$(dirname "$0")/../.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
fails=0
cat > "$work/ssh" <<'EOF'
#!/usr/bin/env bash
cmd="$(eval "printf '%s' ${*: -1}")"
data=/var/lib/docker/volumes/deploy_auth_data/_data
case "$cmd" in
  clinic) ;;  # ssh -G and -O exit
  *"apps/auth(-"*) [[ -z "${SIGN_IN_OFF:-}" ]] && echo auth; true ;;
  *"/opt/backup/backup.sh || -f"*) [[ -z "${NO_STORAGE:-}" ]] ;;
  *"docker ps"*service=auth*) echo 0123456789ab ;;
  *"docker inspect"*Mounts*) echo "$data" ;;
  *"wc -l"*) if [[ -n "${NO_SERVICES:-}" ]]; then echo 0; else echo 1; fi ;;
  *BACKUP_PATHS*) printf '%s\n' "${PATHS:-}" ;;
  *) false ;;
esac
EOF
chmod +x "$work/ssh"
check() {  # check NAME WANTED UNWANTED [VAR=VALUE...] [-- FLAGS]
  local name="$1" want="$2" unwanted="$3" flags=(--require-backup); shift 3
  local env=()
  while (($#)); do if [[ "$1" == -- ]]; then flags=(); else env+=("$1"); fi; shift; done
  env ${env[@]+"${env[@]}"} PATH="$work:$PATH" bash "$here/scripts/server/post-provision-smoke-test.sh" clinic ${flags[@]+"${flags[@]}"} > "$work/out" 2>&1 || true
  if grep -qF -- "$want" "$work/out" && { [[ -z "$unwanted" ]] || ! grep -qF -- "$unwanted" "$work/out"; }; then
    echo "ok: $name"
  else
    echo "FAIL: $name"; sed -n '/== Backups ==/,/^== Mon/p' "$work/out"; fails=$((fails + 1))
  fi
}
not="[FAIL] The sign-in data of apps/auth is not backed up yet. To set backups up, run this command"
yes="[PASS] The sign-in data of apps/auth is backed up"
v=/var/lib/docker/volumes
check "only ntfy is backed up" "$not" "$yes" "PATHS=$v/deploy_ntfy_lib/_data"
check "a folder with a longer name does not count" "$not" "$yes" "PATHS=${v}/deploy_auth"
check "the sign-in volume is named" "$yes" "not backed up yet" "PATHS=\"$v/deploy_ntfy_lib/_data:$v/deploy_auth_data/_data\""
check "a folder above the volume is named" "$yes" "not backed up yet" "PATHS=$v/"
check "sign-in is off" "[PASS] Backup service configs exist" "sign-in data" SIGN_IN_OFF=1
check "no backup settings" "[FAIL] Nothing on this server is backed up yet" "$yes" NO_SERVICES=1
check "no backup storage" "scripts/new-server run --aws-profile NAME" "" NO_STORAGE=1
check "without --require-backup it is a warning" "[WARN] The sign-in data of apps/auth is not backed up yet." "[FAIL] The sign-in" "PATHS=/srv" --
if ((fails)); then echo "$fails test(s) failed"; exit 1; fi
echo "all final-check backup tests passed"
