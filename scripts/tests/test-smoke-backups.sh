#!/usr/bin/env bash
# The final check's backup and secrets sections, against a stub ssh that
# answers as a server would: sign-in data that no backup service names is a
# failure, and so is a secret that the server cannot read.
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
  *"apps/auth(-"*) [[ -z "${SIGN_IN_OFF:-}" ]] && echo auth; [[ -z "${SECOND:-}" ]] || echo auth-demo; true ;;
  # The real check of what the release declares runs, on a throwaway tree.
  *demogateway*) [[ -n "${SECOND:-}" ]] || exit 1
    sudo() { "$@"; }; systemctl() { [[ "$1" != "${RESET_OFF:-}" ]]; }; export -f sudo systemctl
    bash -c "$(sed "s|/opt/deploy|$SECOND|g; s|/usr/local/sbin|$SECOND|g; s|/usr/bin/python3|python3|" <<<"${cmd#bash-lc}")" ;;
  *"docker ps"*vps-scaffold.side*) for l in "${LABEL-demonstration}" ${OLDER+"$OLDER"}; do
    [[ "$cmd" != *side={{* ]] || l="side=$l"; echo "$l"; done ;;  # one line for each container, the newest first
  *"docker ps"*service=auth-demo*) echo ba9876543210 ;;
  *"docker inspect"*Mounts*ba9876543210*) echo "${data/auth/auth_demo}" ;;
  *TOTP_ENABLED*ba9876543210*|*ba9876543210*TOTP_ENABLED*) false ;;
  *"/opt/backup/backup.sh || -f"*) [[ -z "${NO_STORAGE:-}" ]] ;;
  *"docker ps"*service=auth*) echo 0123456789ab ;;
  *"docker inspect"*Mounts*) echo "$data" ;;
  *"wc -l"*) if [[ -n "${NO_SERVICES:-}" ]]; then echo 0; else echo 1; fi ;;
  *BACKUP_PATHS*) printf '%s\n' "${PATHS:-}" ;;
  # The real script runs, on a throwaway tree, with sudo as a plain command.
  *vps-backup/success*)
    sudo() { "$@"; }; export -f sudo
    bash -c "$(sed "s|/etc/restic/services|$TREE/services|g; s|/var/lib/vps-backup|$TREE|g" <<<"$cmd")" ;;
  *"'*.sops'"*|*"age/key.txt"*|*"secrets-render"*--check*|*"env.bak"*)
    [[ -n "${SECRETS:-}" ]] || exit 1
    sudo() { "$@"; }; export -f sudo
    bash -c "$(sed "s|/opt/deploy|$SECRETS/deploy|g; s|/etc/vps-scaffold|$SECRETS|g; s|/usr/local/sbin|$SECRETS|g
      s|-user root|-user $(id -un)|; s|in /root /home /opt /etc/restic|in $SECRETS/root $SECRETS/none $SECRETS/home|" <<<"${cmd#bash-lc}")" ;;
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

# A second gateway is checked like the first, unless the server resets it.
d="$work/second"
mkdir -p "$d/scaffold/scripts" "$d/ansible" "$d/apps/auth-demo" "$d/.generated/caddy"
ln -s "$here/scripts/server" "$d/scaffold/scripts/server"
printf '#!/bin/sh\n' > "$d/vps-demo-reset"; chmod +x "$d/vps-demo-reset"
printf 'include:\n  - apps/auth-demo/docker-compose.yml\n' > "$d/docker-compose.yml"
echo '# scaffold-gateway-domains: show.demo.test' > "$d/apps/auth-demo/auth-demo.caddy"
printf 'auth-demo\tauth-demo\tauth.show.demo.test\n' > "$d/.generated/caddy/site-gateways.tsv"
printf 'auth.show.demo.test {\n    vars scaffold_gateway auth-demo:8080\n}\n' > "$d/.generated/caddy/apps.caddy"
printf 'all:\n  hosts:\n    clinic:\n      provision_demo_gateway: auth-demo\n' > "$d/ansible/inventory.yml"
second=("PATHS=$v/deploy_auth_data/_data" "SECOND=$d")
code="(TOTP_ENABLED=true in the running gateway auth-demo)"
lost="[FAIL] The sign-in data of apps/auth-demo is not backed up yet."
check "a demonstration needs no backup" "[PASS] apps/auth-demo is the demonstration gateway" "$lost" "${second[@]}"
check "a demonstration needs no second step" "$yes" "$code" "${second[@]}"
second_is_checked() {  # NAME [VAR=VALUE...]: both checks fail
  check "$1: its backup is checked" "$lost" "is the demonstration gateway" "${second[@]}" "${@:2}"
  check "$1: its second step is checked" "[FAIL] Administrators take a second step at the admin door $code" "" "${second[@]}" "${@:2}"
}
second_is_checked "a gateway without the label" LABEL=
second_is_checked "an older container without the label" OLDER=
second_is_checked "a second container with the label" OLDER=demonstration
second_is_checked "a reset that is switched off" RESET_OFF=is-enabled
second_is_checked "a reset that is stopped" RESET_OFF=is-active
mv "$d/vps-demo-reset" "$d/gone"
second_is_checked "no reset on the server"
mv "$d/gone" "$d/vps-demo-reset"
printf 'all:\n  hosts:\n    clinic: {}\n' > "$d/ansible/inventory.yml"
second_is_checked "a label that the release does not declare"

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

# Secrets: the server's key, a check that they decrypt, and no plaintext copy.
s="$work/secrets"
mkdir -p "$s/age" "$s/root" "$s/home" "$s/deploy/secrets/apps/x" "$s/deploy/secrets/registry"; touch "$s/deploy/secrets/apps/x/.env.sops"
echo AGE-SECRET-never-shown > "$s/age/key.txt"; chmod 0400 "$s/age/key.txt"
# Like the real program, it reads secrets/registry/ only with --docker-config.
cat > "$s/vps-secrets-render" <<'EOF'
#!/bin/sh
case " $* " in *" --check "*) ;; *) echo "this would write" >&2; exit 1 ;; esac
broken="$2/secrets/apps/x/.env.sops"
case "$*" in *"--docker-config /root/.docker/config.json"*) broken="$broken $2/secrets/registry/ghcr.io.env.sops" ;; esac
for f in $broken; do
  if grep -qs broken "$f"; then echo "could not decrypt secrets/${f##*/secrets/}" >&2; exit 1; fi
done
EOF
chmod +x "$s/vps-secrets-render"
key="The server's age key exists, and only root can read it"
opens="Every secret that a deploy uses decrypts and is valid (vps-secrets-render --check; secrets/host/ is not covered)"
stray="No plaintext copy of a settings file is left on the server"
check "a repo with no secrets has no check of them" "Summary" "$key" "PATHS=$v/"
check "the server's key passes" "[PASS] $key" "[FAIL] $key" "SECRETS=$s"
check "secrets that decrypt pass" "[PASS] $opens" "[FAIL] $opens" "SECRETS=$s"
check "no plaintext copy passes" "[PASS] $stray" "[WARN] $stray" "SECRETS=$s"
for f in apps/x/.env.sops registry/ghcr.io.env.sops; do
  echo broken > "$s/deploy/secrets/$f"
  check "secrets/$f that does not decrypt fails" "[FAIL] $opens" "[PASS] $opens" "SECRETS=$s"
  check "secrets/$f is named" "  could not decrypt secrets/$f" "" "SECRETS=$s"
  : > "$s/deploy/secrets/$f"
done
missing="The server's secrets were not checked"
check "secrets that the server lacks are a warning" "[WARN] $missing" "$key" "SERVER_ROOT=$s/deploy"
check "a repository with no secrets has no such warning" "Summary" "$missing" "SERVER_ROOT=$s/none"
chmod 0440 "$s/age/key.txt"
check "a key that others can read fails" "[FAIL] $key" "[PASS] $key" "SECRETS=$s"
rm -f "$s/age/key.txt"
check "a missing key fails" "[FAIL] $key" "[PASS] $key" "SECRETS=$s"
for f in .env.bak planka.env.bak planka-env.bak-20260101; do
  echo PASSWORD=never-shown > "$s/root/$f"
  check "a copy called $f is a warning" "[WARN] $stray" "[PASS] $stray" "SECRETS=$s"
  env PATH="$work:$PATH" SECRETS="$s" bash "$here/scripts/server/post-provision-smoke-test.sh" clinic --strict > "$work/strict" 2>&1 || true
  if grep -qF "[FAIL] $stray" "$work/strict" && grep -qF "/root/$f" "$work/strict" && ! grep -q never-shown "$work/strict"; then
    echo "ok: --strict fails and names $f, without its contents"
  else echo "FAIL: --strict on $f"; fails=$((fails + 1)); fi
  rm "$s/root/$f"
done
touch "$s/root/.env.bak" "$s/home/.env.bak"
env PATH="$work:$PATH" SECRETS="$s" bash "$here/scripts/server/post-provision-smoke-test.sh" clinic --strict > "$work/strict" 2>&1 || true
if grep -qx "  $s/root/.env.bak" "$work/strict" && grep -qx "  $s/home/.env.bak" "$work/strict"; then
  echo "ok: copies in two folders are listed on a line each"
else echo "FAIL: copies in two folders"; fails=$((fails + 1)); fi
rm "$s/root/.env.bak" "$s/home/.env.bak"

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
