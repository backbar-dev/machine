#!/usr/bin/env bash
# update-manifest.sh: fetch Canonical's Ubuntu 24.04 minimal cloud image
# manifests for one release, verify them, and record them for the trim role.
#
#   scripts/trim/update-manifest.sh RELEASE      e.g. release-20261203
#
# Verification, in order: SHA256SUMS.gpg must be a good signature by the UEC
# Image Automatic Signing Key, whose fingerprint is fixed below and whose
# public key is kept beside the manifests; each manifest must match its line
# in that SHA256SUMS. Only then are the files written to
# ansible/roles/trim/files/manifests/ and the release and checksums to
# ansible/roles/trim/defaults/main.yml. A changed manifest changes the trim
# list on every server, so the change goes through a pull request and a
# `make cis-scan` run like any other, and a server applies it only once a
# person has (the manifests are on ansible/host-apply-needs-person.tsv;
# docs/08, "Least functionality: the trim").
set -euo pipefail

REL=${1:-}
[[ $REL =~ ^release-[0-9]{8}$ ]] || { sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
DIR=$REPO/ansible/roles/trim/files/manifests
DEFAULTS=$REPO/ansible/roles/trim/defaults/main.yml
BASE=https://cloud-images.ubuntu.com/minimal/releases/noble/$REL
FPR=D2EB44626FDDC30B513D5BB71A5D6C4C7DB87C81
ARCHES=(amd64 arm64)

for c in curl gpg python3 shasum; do command -v "$c" >/dev/null || { echo "update-manifest: needs $c" >&2; exit 2; }; done
WORK=$(mktemp -d "${TMPDIR:-/tmp}/trim-manifest.XXXXXX")
trap 'rm -rf "$WORK"' EXIT
mkdir -m 0700 "$WORK/gnupg"

files=(SHA256SUMS SHA256SUMS.gpg)
for a in "${ARCHES[@]}"; do files+=("ubuntu-24.04-minimal-cloudimg-$a.manifest"); done
for f in "${files[@]}"; do curl -fsSL --proto '=https' -o "$WORK/$f" "$BASE/$f"; done

gpg --homedir "$WORK/gnupg" --batch --quiet --import "$DIR/ubuntu-cloudimg-signing-key.asc"
got=$(gpg --homedir "$WORK/gnupg" --batch --with-colons --fingerprint | awk -F: '/^fpr/ {print $10; exit}')
[[ $got == "$FPR" ]] || { echo "update-manifest: the stored key is $got, not $FPR" >&2; exit 1; }
gpg --homedir "$WORK/gnupg" --batch --status-fd 1 --verify "$WORK/SHA256SUMS.gpg" "$WORK/SHA256SUMS" 2>/dev/null \
  | grep -q "^\[GNUPG:\] VALIDSIG $FPR " || { echo "update-manifest: SHA256SUMS is not signed by $FPR" >&2; exit 1; }
(cd "$WORK" && for a in "${ARCHES[@]}"; do grep -E " \*?ubuntu-24.04-minimal-cloudimg-$a\.manifest$" SHA256SUMS; done | shasum -a 256 -c -) \
  || { echo "update-manifest: a manifest does not match SHA256SUMS" >&2; exit 1; }

for f in "${files[@]}"; do install -m 0644 "$WORK/$f" "$DIR/$f"; done
python3 -I - "$DEFAULTS" "noble/$REL" "$DIR" "${ARCHES[@]}" <<'PY'
import hashlib, re, sys
path, rel, d, *arches = sys.argv[1:]
s = open(path).read()
s = re.sub(r"^trim_manifest_release: .*$", f"trim_manifest_release: {rel}", s, flags=re.M)
for a in arches:
    f = f"ubuntu-24.04-minimal-cloudimg-{a}.manifest"
    h = hashlib.sha256(open(f"{d}/{f}", "rb").read()).hexdigest()
    s, n = re.subn(rf"(  {a}:\n    file: {re.escape(f)}\n    sha256: )[0-9a-f]{{64}}", rf"\g<1>{h}", s)
    assert n == 1, f"no trim_manifests entry for {a} in {path}"
open(path, "w").write(s)
PY
echo "update-manifest: recorded noble/$REL; review git diff, then run make cis-scan"
