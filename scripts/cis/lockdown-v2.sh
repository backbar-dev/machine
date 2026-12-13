#!/usr/bin/env bash
# lockdown-v2.sh: the CIS Ubuntu 24.04 v2.0.0 scorer (Ansible Lockdown's audit,
# run by syver), fetched and checked on this machine against the pins in
# ansible/cis/content.yml. docs/06, "The CIS v2.0.0 scorer".
#
#   lockdown-v2.sh fetch ARCH DIR
#       Put a checked syver binary (DIR/syver), the audit at the pinned commit
#       (DIR/audit.tgz) and the audit's variables with our overrides
#       (DIR/lockdown-vars.yml) into DIR, for ARCH (x86_64 or aarch64).
#       `make cis-scan` uses this, then runs the audit inside its VM.
#
#   lockdown-v2.sh remote SSH-HOST OUTDIR
#       Score the drill box: fetch as above, copy the three files to SSH-HOST
#       (an alias whose account has sudo, such as the admin alias), run the
#       audit there as root, bring the report back to OUTDIR/lockdown-v2.json
#       and remove everything it put on the host. Never point it at a
#       production server: syver is young, has few users and runs as root.
#
# syver is pinned by version and by SHA-256 per architecture. When gpg is
# installed the release's signed SHA256SUMS is also verified against the
# project key's fingerprint in content.yml. Checked files are kept in
# ${XDG_CACHE_HOME:-~/.cache}/vps-cis-scan and checked again on every use.
set -euo pipefail

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
die() { echo "lockdown-v2: $*" >&2; exit 2; }
sha256ok() {
  if command -v sha256sum >/dev/null; then echo "$1  $2" | sha256sum -c --status -
  else echo "$1  $2" | shasum -a 256 -c --status -; fi
}

fetch() {
  local arch=$1 dir=$2 goarch url cache syver audit g
  read -r v2_repo v2_commit syver_ver syver_sum syver_fpr < <(python3 -I - "$REPO/ansible/cis/content.yml" "$arch" <<'PY'
import sys, yaml
c = yaml.safe_load(open(sys.argv[1]))
print(c["lockdown_v2_audit_repo"], c["lockdown_v2_audit_commit"], c["syver_version"],
      c["syver_sha256"][sys.argv[2]], c["syver_signer_fingerprint"])
PY
)
  case $arch in aarch64) goarch=arm64 ;; x86_64) goarch=amd64 ;; *) die "no syver pin for $arch" ;; esac
  cache=${CIS_SCAN_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/vps-cis-scan}
  mkdir -p "$cache" "$dir"
  syver="$cache/syver-$syver_ver-linux-$goarch"
  url="https://github.com/krameff/syver/releases/download/v$syver_ver"
  if ! sha256ok "$syver_sum" "$syver" 2>/dev/null; then
    curl -fsSL --proto '=https' --retry 5 -o "$syver.tmp" "$url/syver-linux-$goarch"
    sha256ok "$syver_sum" "$syver.tmp" || { rm -f "$syver.tmp"; die "syver-linux-$goarch does not match the pinned SHA-256"; }
    if command -v gpg >/dev/null; then
      g=$(mktemp -d)
      for f in "syver_${syver_ver}_SHA256SUMS" "syver_${syver_ver}_SHA256SUMS.sig" krameff-syver-key.asc; do
        curl -fsSL --proto '=https' --retry 5 -o "$g/$f" "$url/$f"
      done
      GNUPGHOME="$g" gpg -q --batch --import "$g/krameff-syver-key.asc" 2>/dev/null
      GNUPGHOME="$g" gpg --batch --status-fd 1 --verify "$g/syver_${syver_ver}_SHA256SUMS.sig" \
          "$g/syver_${syver_ver}_SHA256SUMS" 2>/dev/null | grep -q "^\[GNUPG:\] VALIDSIG $syver_fpr " \
        || { rm -rf "$g"; die "syver's SHA256SUMS signature does not verify against $syver_fpr"; }
      grep -qx "$syver_sum  syver-linux-$goarch" "$g/syver_${syver_ver}_SHA256SUMS" \
        || { rm -rf "$g"; die "the signed SHA256SUMS does not list the pinned SHA-256"; }
      rm -rf "$g"
      echo "lockdown-v2: syver $syver_ver matches the pinned SHA-256 and the signed SHA256SUMS" >&2
    else
      echo "lockdown-v2: syver $syver_ver matches the pinned SHA-256 (gpg is not installed; signature not checked)" >&2
    fi
    mv "$syver.tmp" "$syver"
  fi
  audit="$cache/UBUNTU24-CIS-Audit-$v2_commit"
  if [[ $(git -C "$audit" rev-parse HEAD 2>/dev/null) != "$v2_commit" ]]; then
    rm -rf "$audit"
    git clone -q "$v2_repo" "$audit"
    git -C "$audit" -c advice.detachedHead=false checkout -q "$v2_commit"
  fi
  [[ $(git -C "$audit" rev-parse HEAD) == "$v2_commit" && -z $(git -C "$audit" status --porcelain) ]] \
    || die "the cached audit is not clean at $v2_commit"
  cp "$syver" "$dir/syver"
  git -C "$audit" archive --format=tar.gz --prefix=UBUNTU24-CIS-Audit/ -o "$dir/audit.tgz" HEAD
  python3 -I - "$audit/vars/CIS.yml" "$REPO/ansible/cis/lockdown-v2-overrides.yml" >"$dir/lockdown-vars.yml" <<'PY'
import sys, yaml
base, over = yaml.safe_load(open(sys.argv[1])), yaml.safe_load(open(sys.argv[2]))
unknown = sorted(set(over) - set(base))
if unknown:
    sys.exit(f"lockdown-v2-overrides.yml names keys the audit does not have: {unknown}")
base.update(over)
print("---")
print(yaml.safe_dump(base, sort_keys=False))
PY
}

# The commands run as root on the scanned host, from /tmp/lockdown-v2 where
# the three files were copied. The report is left readable for the copier.
# shellcheck disable=SC2016  # expands on the scanned host
GUEST_RUN='set -e; d=/tmp/lockdown-v2
install -o root -g root -m 0755 "$d/syver" /usr/local/bin/syver
rm -rf /opt/UBUNTU24-CIS-Audit; tar --no-same-owner -xzf "$d/audit.tgz" -C /opt
cd /opt/UBUNTU24-CIS-Audit
AUDIT_BIN=/usr/local/bin/syver bash run_audit.sh -v "$d/lockdown-vars.yml" -f json -m 4 -o "$d/lockdown-v2.json" >"$d/run.log" 2>&1
chmod 0644 "$d/lockdown-v2.json"'
GUEST_CLEAN='rm -rf /tmp/lockdown-v2 /opt/UBUNTU24-CIS-Audit /usr/local/bin/syver'

case "${1:-}" in
  fetch) [[ $# == 3 ]] || die "usage: lockdown-v2.sh fetch ARCH DIR"; fetch "$2" "$3" ;;
  guest-run) printf '%s\n' "$GUEST_RUN" ;;
  remote)
    [[ $# == 3 ]] || die "usage: lockdown-v2.sh remote SSH-HOST OUTDIR"
    host=$2 out=$3
    arch=$(ssh "$host" uname -m)
    work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
    fetch "$arch" "$work"
    ssh "$host" 'rm -rf /tmp/lockdown-v2 && mkdir -m 0700 /tmp/lockdown-v2'
    scp -q "$work/syver" "$work/audit.tgz" "$work/lockdown-vars.yml" "$host:/tmp/lockdown-v2/"
    rc=0
    # shellcheck disable=SC2029  # the commands are meant to expand on the host
    ssh "$host" "sudo bash -c $(printf '%q' "$GUEST_RUN")" || rc=$?
    mkdir -p "$out"
    [[ $rc == 0 ]] && scp -q "$host:/tmp/lockdown-v2/lockdown-v2.json" "$out/lockdown-v2.json"
    # shellcheck disable=SC2029
    ssh "$host" "sudo bash -c $(printf '%q' "$GUEST_CLEAN")"
    [[ $rc == 0 ]] || die "the audit failed on $host (exit $rc)"
    echo "lockdown-v2: report in $out/lockdown-v2.json; compare it with"
    echo "  python3 scripts/cis/cis-results.py compare $out/lockdown-v2.json ansible/cis/expected-results-v2.tsv --arch $arch"
    ;;
  *) die "usage: lockdown-v2.sh fetch ARCH DIR | remote SSH-HOST OUTDIR" ;;
esac
