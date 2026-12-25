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
  # The real script runs, on a throwaway tree, with sudo as a plain command.
  *vps-backup/success*)
    sudo() { "$@"; }; export -f sudo
    bash -c "$(sed "s|/etc/restic/services|$TREE/services|g; s|/var/lib/vps-backup|$TREE|g" <<<"$cmd")" ;;
  *"start backup.service"*) echo start >> "$TREE/starts"
    [[ -z "${STORAGE_OK:-}" ]] || for s in ntfy auth; do date -u +%s > "$TREE/success/$s"; done
    [[ -n "${STORAGE_OK:-}" ]] ;;
  *"vps-dns-arrival status"*) echo "${NAMES:-done}" ;;
  *DOMAIN=*) echo clinic.example.test ;;
  *timers-off*) [[ -n "${TIMERS_OFF:-}" ]] ;;
  *--dry-run*) ;;  # it succeeds whatever the storage says
  *) false ;;
esac
EOF
chmod +x "$work/ssh"
export TREE="$work/tree"
tree() {  # tree NTFY_AGE AUTH_AGE [HOURS]: seconds since each service's last backup, or -
  rm -rf "$TREE"; mkdir -p "$TREE/services" "$TREE/success"
  printf 'SERVICE_NAME="ntfy"\nRESTIC_PASSWORD=never-shown\n' > "$TREE/services/ntfy.env"
  printf 'SERVICE_NAME=auth\nBACKUP_INTERVAL_HOURS=%s\n' "${3:-1}" > "$TREE/services/auth.env"
  [[ "$1" == - ]] || echo $(($(date -u +%s) - $1)) > "$TREE/success/ntfy"
  [[ "$2" == - ]] || echo $(($(date -u +%s) - $2)) > "$TREE/success/auth"
}
tree 60 60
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

# A backup counts only once it is in storage. A dry run always succeeds here.
none="[FAIL] The server could not make a backup of auth. To see why, run: ssh clinic sudo journalctl"
tree 60 60
check "recent backups pass, and none is made" "[PASS] A recent backup of auth is in storage" "The server is making a backup now" "PATHS=$v/"
tree 60 -
check "sign-in data that never reached storage fails, although the dry run passes" "$none" "A recent backup of auth" "PATHS=$v/"
if [[ -s "$TREE/starts" ]]; then echo "ok: one real backup is tried first"; else echo "FAIL: no backup was tried"; fails=$((fails + 1)); fi
grep -q never-shown "$work/out" && { echo "FAIL: a setting's value was shown"; fails=$((fails + 1)); }
tree - -
check "a real backup that works is enough" "[PASS] A recent backup of ntfy is in storage" "[FAIL] The server could" "PATHS=$v/" STORAGE_OK=1
tree 60 90000
check "a backup from yesterday is too old for an hourly service" "$none" "" "PATHS=$v/"
tree 60 80000 24
check "a daily service keeps its own interval" "[PASS] A recent backup of auth is in storage" "$none" "PATHS=$v/"
tree 60 -90000
check "a time in the future is not a backup" "$none" "" "PATHS=$v/"
tree - -
check "with the timers off on purpose, no backup is made" "[WARN] The backup-timers-off record" "The server is making a backup now" "PATHS=$v/" TIMERS_OFF=1
check "without --require-backup no backup is made" "[WARN] The server has no recent backup of auth" "The server is making a backup now" "PATHS=$v/" --
printf 'SERVICE_NAME=old\nOPTIONAL=true\n' > "$TREE/services/old.env"
check "an optional service with nothing to save is a warning" "[WARN] old is an optional backup service" "" "PATHS=$v/"
tree 60 60
check "the final check says that it waits for DNS" "[WAIT] waiting for DNS" "the public endpoint was not" "PATHS=$v/" NAMES=waiting
grep -qF "[WAIT] the public endpoint is not tested" "$work/out" || { echo "FAIL: the public endpoint is tested while names wait"; fails=$((fails + 1)); }
check "the final check says that it waits for certificates" "[WAIT] waiting for certificates" "" "PATHS=$v/" NAMES=certificates
check "a finished server waits for nothing" "Summary" "[WAIT]" "PATHS=$v/"

# A computer that cannot offer the hybrid key exchange says nothing about the server.
printf '#!/bin/sh\necho "OpenSSL 3.0.13 30 Jan 2024"\n' > "$work/old-openssl"; chmod +x "$work/old-openssl"
pq=("CHECK_TLS_PQ_OPENSSL=$work/old-openssl" CHECK_TLS_PQ_CLIENT=openssl)
check "a test that this computer cannot make is not a failure" "[NOT TESTED] tls-pq: whether clinic.example.test" "[FAIL] tls-pq" "PATHS=$v/" "${pq[@]}"
check "the summary names it" "Not tested on this computer: 1" "[PASS] tls-pq" "PATHS=$v/" "${pq[@]}"
# shellcheck disable=SC2016  # the stub reads its own argument
printf '#!/bin/sh\n[ "$1" = version ] && echo "OpenSSL 3.5.6 7 Apr 2026" || echo "connect: Connection refused"\n' > "$work/old-openssl"
check "a client that can offer it but gets no connection fails" "[FAIL] tls-pq:" "[NOT TESTED]" "PATHS=$v/" "${pq[@]}"
if ((fails)); then echo "$fails test(s) failed"; exit 1; fi
echo "all final-check backup tests passed"
