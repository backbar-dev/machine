#!/usr/bin/env bash
# set-app-secret.sh -- set one setting in a server's encrypted settings files,
# without the value ever appearing on screen or in a command line.
#
#   printf '%s' "$TOKEN" | bash scripts/set-app-secret.sh <app> <KEY>
#   bash scripts/set-app-secret.sh --prompt <app> <KEY>      (typed, not echoed)
#   bash scripts/set-app-secret.sh --which-file <app> <KEY>  (print the file only)
#   ... --backup <service> <KEY>   a database's backup settings
#   ... --root <KEY>               the root .env (DOMAIN, shared gateway values)
#   ... --backup-config <KEY>      the shared restic settings (S3 keys, KEEP_*)
#   ... --recovery <KEY>           the recovery set (the inventory, base64)
#   ... --host <name>              a site-play variable (lower case, e.g. log_export_aws_secret_access_key)
#   ... --registry <host> USERNAME|TOKEN   a registry login root's docker pulls with (e.g. ghcr.io)
#
# Run from the server repo, on the laptop that holds the owner's age key. The
# value is read from stdin (or typed at --prompt) and written to
#   secrets/apps/<app>/.env.sops                (an app; apps/<app>/ must exist)
#   secrets/backup/services/<service>.env.sops  (--backup)
#   secrets/.env.sops                           (--root)
#   secrets/backup/config.env.sops              (--backup-config)
#   secrets/recovery.sops                       (--recovery; never rendered)
#   secrets/host/vars.env.sops                  (--host; read only by the site play, docs/12)
#   secrets/registry/<host>.env.sops            (--registry; root's Docker logins, docs/13)
# replacing KEY if it is already there. A missing file is created, encrypted
# to the recipients .sops.yaml names for that path. An app name with no
# apps/<app>/ folder is refused, because nothing would render the file; a new
# backup service needs its app folder too, or --create. Commit the file and
# push; the next deploy renders it, and compose recreates the app because its
# environment changed. See docs/16-working-on-a-server.md.
set -euo pipefail

usage() {
  {
    echo "usage: set-app-secret.sh [--prompt] <app> <KEY>                 (value on stdin)"
    echo "       set-app-secret.sh [--prompt] --backup [--create] <service> <KEY>"
    echo "       set-app-secret.sh [--prompt] --root|--backup-config|--recovery <KEY>"
    echo "       set-app-secret.sh [--prompt] --host <variable>"
    echo "       set-app-secret.sh [--prompt] --registry <registry host> USERNAME|TOKEN"
  } >&2
  exit 2
}

backup=0 prompt=0 create=0 target=app which=0
args=()
while (($#)); do
  case "$1" in
    --backup) backup=1 ;;
    --create) create=1 ;;
    --root) target=root ;;
    --backup-config) target="backup-config" ;;
    --recovery) target=recovery ;;
    --host) target=host ;;
    --registry) target=registry ;;
    -i|--prompt) prompt=1 ;;
    --which-file) which=1 ;;
    -h|--help) usage ;;
    -*) echo "set-app-secret: unknown option $1" >&2; usage ;;
    *) args+=("$1") ;;
  esac
  shift
done
if [[ "$target" == registry ]]; then
  ((backup == 0)) || { echo "set-app-secret: --backup cannot be combined with --registry" >&2; usage; }
  ((${#args[@]} == 2)) || usage
  app="" registry="${args[0]}" key="${args[1]}"
  # The file name is the registry's host, which vps-secrets-render reads back.
  label='[a-z0-9]([a-z0-9-]*[a-z0-9])?'
  [[ "$registry" =~ ^$label(\.$label)+$ ]] || { echo "set-app-secret: '$registry' is not a registry host name (lower case, with a dot, such as ghcr.io)" >&2; exit 2; }
  [[ "$key" == USERNAME || "$key" == TOKEN ]] || { echo "set-app-secret: a registry login holds USERNAME and TOKEN only" >&2; exit 2; }
elif [[ "$target" != app ]]; then
  ((backup == 0)) || { echo "set-app-secret: --backup cannot be combined with --$target" >&2; usage; }
  ((${#args[@]} == 1)) || usage
  app="" key="${args[0]}"
else
  ((${#args[@]} == 2)) || usage
  app="${args[0]}" key="${args[1]}"
  [[ "$app" =~ ^[a-z0-9][a-z0-9-]*$ ]] || { echo "set-app-secret: '$app' is not an app name (lower case, digits and hyphens)" >&2; exit 2; }
fi
if [[ "$target" == host ]]; then
  # Site-play variables are Ansible names. ansible_* and vps_* would change how
  # the play connects or the lock it holds, and vps-secrets-render refuses them.
  [[ "$key" =~ ^[a-z][a-z0-9_]*$ ]] || { echo "set-app-secret: '$key' is not a site-play variable name (lower case, digits and underscores)" >&2; exit 2; }
  [[ "$key" != ansible_* && "$key" != vps_* ]] || { echo "set-app-secret: '$key' may not be set from secrets/host/ (ansible_* and vps_* are refused)" >&2; exit 2; }
else
  [[ "$key" =~ ^[A-Z][A-Z0-9_]*$ ]] || { echo "set-app-secret: '$key' is not a setting name (upper case, digits and underscores)" >&2; exit 2; }
fi
command -v sops >/dev/null || { echo "set-app-secret: sops is not installed" >&2; exit 2; }
[[ "$(sops set --help 2>&1 || true)" == *--value-stdin* ]] \
  || { echo "set-app-secret: this sops cannot read a value from stdin (sops set --value-stdin); install sops 3.10 or later" >&2; exit 2; }

root="${SERVER_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)}"
cd "$root"
[[ -f .sops.yaml ]] || { echo "set-app-secret: no .sops.yaml in $root; run this from a server repo that uses SOPS" >&2; exit 2; }
case "$target" in
  root) file="secrets/.env.sops" ;;
  backup-config) file="secrets/backup/config.env.sops" ;;
  recovery) file="secrets/recovery.sops" ;;
  host) file="secrets/host/vars.env.sops" ;;
  registry) file="secrets/registry/$registry.env.sops" ;;
  app)
    if ((backup)); then
      file="secrets/backup/services/$app.env.sops"
    else
      file="secrets/apps/$app/.env.sops"
    fi
    # A file nothing renders is a silent mistake ("root" for the root .env,
    # a misspelt app). The app's folder must exist; a backup service may be
    # new only when its app exists or --create says it is meant.
    if [[ ! -f "$file" && ! -d "apps/$app" ]]; then
      if ((backup == 0)); then
        hint=""
        [[ "$app" == root ]] && hint=" For the root .env (DOMAIN and the shared gateway values) use: set-app-secret.sh --root $key"
        echo "set-app-secret: there is no apps/$app/ folder, so nothing would render secrets/apps/$app/.env.sops; check the app name.$hint" >&2
        exit 2
      elif ((create == 0)); then
        echo "set-app-secret: there is no apps/$app/ folder and no $file yet. If '$app' is a new backup service on purpose, add --create." >&2
        exit 2
      fi
    fi
    ;;
esac

# --which-file: print the file this call would write, and read no value
# (fleet-set-secret.sh uses it to compare before it writes).
if ((which)); then
  printf '%s\n' "$file"
  exit 0
fi

# A recipient still reading "<... public key>" means .sops.yaml has not been
# filled in; sops would stop with a parse error that does not say so.
placeholders="$(grep -v '^[[:space:]]*#' .sops.yaml | grep -Eo '<[a-z ]*public key>' | sort -u | tr '\n' ' ' || true)"
if [[ -n "$placeholders" ]]; then
  echo "set-app-secret: .sops.yaml still holds placeholder recipients: ${placeholders% }. Put the owner and recovery public keys in place of theirs (secrets/README.md). Delete a <server public key> entry until the server exists: provision.sh adds the server's key after bootstrap and re-encrypts every file to it." >&2
  exit 2
fi

# Read the value. A terminal on stdin without --prompt would echo what is
# typed, so that is refused.
if ((prompt)); then
  [[ -r /dev/tty ]] || { echo "set-app-secret: --prompt needs a terminal" >&2; exit 2; }
  printf 'Value for %s (not shown): ' "$key" > /dev/tty
  IFS= read -rs value < /dev/tty
  printf '\n' > /dev/tty
else
  [[ -t 0 ]] && { echo "set-app-secret: pipe the value in, or use --prompt to type it unseen" >&2; exit 2; }
  value="$(cat)"
fi
[[ -n "$value" ]] || { echo "set-app-secret: the value is empty; nothing written" >&2; exit 1; }
[[ "$value" != *$'\n'* ]] || { echo "set-app-secret: the value spans several lines, which a .env file cannot hold" >&2; exit 1; }
if [[ "$target" == registry ]]; then
  # vps-secrets-render refuses anything else, so refuse it here first.
  [[ "$value" =~ ^[!-~]+$ ]] || { echo "set-app-secret: a registry $key must be printable ASCII with no spaces" >&2; exit 1; }
  [[ "$key" != USERNAME || "$value" != *:* ]] || { echo "set-app-secret: a registry USERNAME cannot hold a colon" >&2; exit 1; }
fi

# The value travels only through pipes: sops reads it on stdin (set
# --value-stdin, or the new file's plaintext), so it is never on a command
# line or in a temporary file. JSON-encoding it for sops set happens in a
# pipe too.
# Two of these at once would each write the settings that it read, and lose the
# other's. The lock is on the repository's folder and ends with this script,
# whatever ends it.
exec 9< .
python3 -I -c 'import fcntl; fcntl.flock(9, fcntl.LOCK_EX)' \
  || { echo "set-app-secret: could not lock $root; nothing written" >&2; exit 1; }
# take_place NEW FILE -- NEW is on the disk before it takes FILE's place.
take_place() {
  python3 -I -c 'import os, sys; f = os.open(sys.argv[1], os.O_RDONLY); os.fsync(f)' "$1" && mv -f "$1" "$2"
}
json_value() { python3 -I -c 'import json, sys; sys.stdout.write(json.dumps(sys.stdin.read()))'; }
if [[ -f "$file" ]]; then
  before="$(cksum < "$file")"
  rc=0
  # sops rewrites a file where it stands, so a run that is killed could leave
  # half of the only copy. It rewrites a copy, which then takes the file's place.
  new="$(git rev-parse --absolute-git-dir 2>/dev/null || dirname "$PWD/$file")/set-app-secret.$$"
  trap 'rm -f "$new"' EXIT
  cp -p "$file" "$new"
  printf '%s' "$value" | json_value \
    | sops set --input-type dotenv --output-type dotenv --value-stdin --idempotent "$new" "[\"$key\"]" || rc=$?
  ((rc == 0)) || { echo "set-app-secret: sops failed ($rc); $file is unchanged" >&2; exit "$rc"; }
  if [[ "$(cksum < "$new")" == "$before" ]]; then
    echo "set-app-secret: $key in $file already had that value; nothing changed"
    exit 0
  fi
  take_place "$new" "$file"
  echo "set-app-secret: $key set in $file"
else
  mkdir -p "$(dirname "$file")"
  enc="$(printf '%s=%s\n' "$key" "$value" \
    | sops --encrypt --input-type dotenv --output-type dotenv --filename-override "$file" /dev/stdin)" \
    || { echo "set-app-secret: sops could not encrypt $file; nothing written" >&2; exit 1; }
  new="$(git rev-parse --absolute-git-dir 2>/dev/null || dirname "$PWD/$file")/set-app-secret.$$"
  trap 'rm -f "$new"' EXIT
  printf '%s\n' "$enc" > "$new"
  take_place "$new" "$file"
  echo "set-app-secret: created $file with $key"
fi
echo "set-app-secret: commit $file and push; the next deploy applies it."
