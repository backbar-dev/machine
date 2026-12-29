#!/bin/bash
# Integration test for vps-release (docs/15-release-tree.md). Run as root in a
# throwaway Ubuntu container with network access:
#   docker run --rm -v "$PWD/ansible/roles/deploy-user/files":/t:ro \
#     -v "$PWD/ansible/files/compose-audit/check-compose-hardening.py":/c/check-compose-hardening.py:ro \
#     ubuntu:24.04 bash /t/test_vps_release.sh
# It deploys snapshots of public Theatre and the reviewed Machine history.
set -euo pipefail
# Install test packages. If Ubuntu's mirror is mid-sync and serves a 404 or a
# short index, try once more through the Azure mirror, which carries the same
# archive and security pockets.
apt_install() {
  for mirror in default azure; do
    if [ "$mirror" = azure ]; then
      sed -i -E 's#http://(archive|security)\.ubuntu\.com#http://azure.archive.ubuntu.com#g' /etc/apt/sources.list.d/ubuntu.sources
    fi
    apt-get update -qq >/dev/null && apt-get install -y -qq "$@" >/dev/null && return 0
  done
  return 1
}
apt_install git openssh-client ca-certificates util-linux python3

# Fetch each public main once per test. Repeated prepares must see the same
# commits, including the prepare immediately after a failed secrets render.
# Only the fixture download retries. A failed fetch by vps-release is fatal.
snapshot() {
  local name="$1" url="https://github.com/backbar-dev/$1" attempt rc error
  git init --quiet --bare -b main "/tmp/$name.git"
  for attempt in 1 2 3; do
    if error="$(GIT_TERMINAL_PROMPT=0 timeout -k 5 60 git -c transfer.fsckObjects=true \
        -c http.followRedirects=false --git-dir="/tmp/$name.git" fetch --quiet --no-tags \
        "$url" refs/heads/main:refs/heads/main 2>&1)"; then
      return 0
    else
      rc=$?
    fi
    printf '%s failed (attempt %s, exit %s) %s\n' "$name" "$attempt" "$rc" "$error" >&2
    if (( attempt == 3 )); then return "$rc"; fi
    # A silent timeout or a single transient response from this origin.
    case "$rc:$error" in
      124:|\
      "128:fatal: unable to access '$url/': SSL connection timeout"|\
      "128:fatal: unable to access '$url/': Could not resolve host: github.com"|\
      "128:fatal: unable to access '$url/': The requested URL returned error: 50"[234])
        sleep "$attempt" ;;
      *) return "$rc" ;;
    esac
  done
}
# Only temporary transport failures get another attempt. Exercise the
# real retry loop with neither network access nor real delays.
(
  git() { [[ "$1" == init ]]; }
  sleep() { printf '%s' "$1" >> /tmp/attempts; }
  timeout() { printf '%s' "$diagnostic" >&2; return "$status"; }
  check_retry() {
    local diagnostic="$1" status="$2" delays="$3" result=0
    : > /tmp/attempts
    snapshot theatre 2>/dev/null || result=$?
    [[ "$result" == "$status" && "$(< /tmp/attempts)" == "$delays" ]] || {
      echo "unexpected retry for $status $diagnostic" >&2
      exit 1
    }
  }
  prefix="fatal: unable to access 'https://github.com/backbar-dev/theatre/': "
  check_retry "" 0 ""
  check_retry "" 124 12
  check_retry "${prefix}SSL connection timeout" 128 12
  check_retry "${prefix}Could not resolve host: github.com" 128 12
  for code in 502 503 504; do check_retry "${prefix}The requested URL returned error: $code" 128 12; done
  check_retry "${prefix}SSL certificate problem" 128 ""
  check_retry "${prefix}The requested URL returned error: 403" 128 ""
  check_retry "${prefix}SSL connection timeout"$'\n'"fatal: bad object" 128 ""
  check_retry "fatal: unable to access 'https://example.invalid/': SSL connection timeout" 128 ""
  check_retry "fatal: couldn't find remote ref refs/heads/main" 128 ""
  check_retry "fatal: bad signature" 124 ""
)
snapshot theatre
snapshot machine

# Substitute only Git's HTTPS transport in this disposable container. The
# real client talks to upload-pack, with both the upstream snapshots and
# the release mirrors separate. No file protocol or deploy key is needed.
mkdir -p /tmp/test-transport
cat >/tmp/test-transport/git-remote-https <<'G'
#!/bin/bash
set -eu
case "$2" in
  https://github.com/backbar-dev/theatre) repo=/tmp/theatre.git ;;
  https://github.com/backbar-dev/machine) repo=/tmp/machine.git ;;
  *) exit 1 ;;
esac
read -r cmd
[[ "$cmd" == capabilities ]] || exit 1
printf 'connect\n\n'
read -r cmd
[[ "$cmd" == 'connect git-upload-pack' ]] || exit 1
printf '\n'
touch "$repo.served"
exec /usr/bin/git upload-pack "$repo"
G
cat >/usr/local/bin/git <<'G'
#!/bin/sh
exec /usr/bin/git --exec-path=/tmp/test-transport "$@"
G
chmod 755 /tmp/test-transport/git-remote-https /usr/local/bin/git

install -m 0755 /t/vps-release /usr/local/sbin/vps-release
# Theatre pins a published scaffold, which may predate the scaffold floor;
# the installed copy takes level 0 for the deploys below, and the F9 cases
# test the floor itself on the script as written.
sed -i 's/^SCAFFOLD_FLOOR=.*/SCAFFOLD_FLOOR=0/' /usr/local/sbin/vps-release
# The template carries a secrets/ directory, so every prepare runs the secrets
# render step; stand in for the renderer before the first one. The stub records
# its arguments for the checks further down.
cat >/usr/local/sbin/vps-secrets-render <<'R'
#!/bin/sh
echo "$@" >/tmp/render-args
echo "vps-secrets-render: .env written"
R
chmod 0755 /usr/local/sbin/vps-secrets-render
# The bind check needs docker; with no containers it has nothing to refuse.
printf '#!/bin/sh\nexit 0\n' >/usr/local/sbin/vps-release-bind-check; chmod 0755 /usr/local/sbin/vps-release-bind-check
mkdir -p /etc/vps-scaffold
: >/etc/vps-scaffold/deploy-key; chmod 600 /etc/vps-scaffold/deploy-key
: >/etc/vps-scaffold/known_hosts
printf 'REPO_URL=https://github.com/backbar-dev/theatre\nBRANCH=main\nKEEP=3\nVERIFY_SIGNATURE=0\n' >/etc/vps-scaffold/release.env
fail() { echo "FAIL: $*"; exit 1; }
ok() { echo "ok: $*"; }

# A legacy checkout at /opt/deploy, as on a server before adoption.
mkdir -p /opt/deploy && echo legacy >/opt/deploy/marker

tip="$(vps-release fetch)"
[[ "$tip" =~ ^[0-9a-f]{40}$ ]] || fail "fetch printed '$tip'"
ok "fetch returns the tip"
[[ "$(git --git-dir=/var/lib/vps-deploy/repo.git rev-parse HEAD)" == "$tip" ]] || fail "the mirror's HEAD is not the fetched tip"
ok "the mirror's HEAD names the fetched branch"
# remote-head asks upstream with one ls-remote and writes nothing.
[[ "$(vps-release remote-head)" == "$tip" ]] || fail "remote-head did not print the upstream tip"
sed -i 's#^BRANCH=.*#BRANCH=no-such-branch-xyz#' /etc/vps-scaffold/release.env
if out="$(vps-release remote-head 2>/dev/null)"; then fail "remote-head answered for a branch that does not exist ($out)"; fi
sed -i 's#^BRANCH=.*#BRANCH=main#' /etc/vps-scaffold/release.env
ok "remote-head prints the upstream tip, and fails for a missing branch"

# A failed fetch fails, rather than falling back to the cached tip.
cp /etc/vps-scaffold/release.env /tmp/release.env
sed -i 's#^REPO_URL=.*#REPO_URL=https://github.com/uppertoe/does-not-exist-xyz#' /etc/vps-scaffold/release.env
if out="$(vps-release prepare 2>/dev/null)"; then fail "prepare succeeded on a failed fetch ($out)"; fi
cp /tmp/release.env /etc/vps-scaffold/release.env
ok "a failed fetch fails prepare"

rm -f /tmp/theatre.git.served /tmp/machine.git.served
rel="$(vps-release prepare)"
[[ -f /tmp/theatre.git.served && -f /tmp/machine.git.served ]] || fail "prepare missed a snapshot"
[[ "$rel" == "/opt/deploy-releases/$tip" ]] || fail "prepare printed '$rel'"
grep -qx "commit=$tip" "$rel/.release" || fail ".release commit"
sc="$(sed -n 's/^scaffold=//p' "$rel/.release")"
[[ "$sc" =~ ^[0-9a-f]{40}$ ]] || fail ".release scaffold '$sc'"
[[ -f "$rel/scaffold/ansible/site-quick.yml" ]] || fail "scaffold not exported"
[[ -z "$(find "$rel" ! -user root -print -quit)" ]] || fail "a file is not root-owned"
[[ -z "$(find "$rel" -perm /022 ! -type l -print -quit)" ]] || fail "something is group- or world-writable"
x="$(find "$rel/scaffold" -name 'render-caddy-routes.sh' -print -quit)"
[[ -x "$x" ]] || fail "an executable lost its mode"
ok "prepare exports the tip and its scaffold, root-owned, no writable bits"
[[ "$(vps-release prepare)" == "$rel" ]] || fail "prepare is not idempotent"
ok "a second prepare reuses the release"

# A rebuild that has restored the data of one commit does not start another.
old=0123456789012345678901234567890123456789
touch /etc/vps-scaffold/restore-isolated
echo "loaded x" >/var/lib/vps-deploy/restore-data-done
ln -sfn "/opt/deploy-releases/$old" /var/lib/vps-deploy/restore-release
if out="$(vps-release prepare 2>&1)"; then fail "prepare took a newer commit than the restored one ($out)"; fi
[[ "$out" == *"restored for commit $old, but main is now at $tip. "*"--force-data"* ]] || fail "prepare does not name the commits: $out"
ln -sfn "$rel" /var/lib/vps-deploy/restore-release
[[ "$(vps-release prepare)" == "$rel" ]] || fail "prepare refused the restored commit"
rm /etc/vps-scaffold/restore-isolated /var/lib/vps-deploy/restore-data-done /var/lib/vps-deploy/restore-release
ok "after a restore, a newer commit is refused with both commits named"

# The secrets render step's progress lines must not reach prepare's stdout.
rm -rf "$rel"
# Give this export a secrets/ directory: check_links runs on the partial tree
# just before the render step, so a test override of it can add one.
# shellcheck source=/dev/null
source /usr/local/sbin/vps-release
# shellcheck disable=SC2317,SC2329  # do_prepare calls this override
out="$( check_links() { mkdir -p "$1/secrets"; }; do_prepare )"
[[ "$out" == "$rel" ]] || fail "prepare's stdout carried render output: '$out'"
if grep -q -- '--restic-dir' /tmp/render-args; then fail "prepare installed the backup set before the declaration gate (got: $(cat /tmp/render-args))"; fi
ok "the render step leaves the backup set to backup-set, after the gate"
# A render failure fails prepare and leaves no partial release behind.
printf '#!/bin/sh\necho "vps-secrets-render: refused" >&2\nexit 1\n' >/usr/local/sbin/vps-secrets-render
rm -rf "$rel"
# shellcheck disable=SC2317,SC2329  # do_prepare calls this override
if out="$( check_links() { mkdir -p "$1/secrets"; }; do_prepare 2>/dev/null )"; then fail "prepare succeeded although the render step failed ($out)"; fi
[[ -z "$(ls -d /opt/deploy-releases/.*.partial 2>/dev/null)" ]] || fail "a partial release survived a failed render"
ok "a failed render fails prepare and removes the partial release"
cat >/usr/local/sbin/vps-secrets-render <<'R'
#!/bin/sh
echo "$@" >/tmp/render-args
echo "vps-secrets-render: .env written"
R
chmod 0755 /usr/local/sbin/vps-secrets-render
# Put the release back for the steps below.
rm -f /tmp/theatre.git.served /tmp/machine.git.served
[[ "$(vps-release prepare)" == "$rel" ]] || fail "prepare did not recreate the release after the failed render"
[[ -f /tmp/theatre.git.served && -f /tmp/machine.git.served ]] || fail "recreation missed a snapshot"
ok "the render step's output stays off prepare's stdout"

# backup-set installs the release's backup set after the gate, naming the held
# copies, and only for a prepared release.
mkdir -p "$rel/secrets"
vps-release backup-set "$rel" notes not_a_copy board >/dev/null 2>&1 || fail "backup-set failed"
grep -q -- "--repo $rel --owner root --restic-only --restic-dir /etc/restic --held-copies notes board" /tmp/render-args \
  || fail "backup-set did not install the backup set with the held copies (got: $(cat /tmp/render-args))"
vps-release backup-set /tmp 2>/dev/null && fail "backup-set accepted a non-release"
ok "backup-set installs the backup set after the gate and keeps each held copy's file"

[[ "$(vps-release current)" == none ]] || fail "current before the switch"

# The first switch refuses env files the release would lose.
mkdir -p /opt/deploy/apps/x && echo A=1 >/opt/deploy/apps/x/.env
vps-release switch "$rel" 2>/dev/null && fail "switch accepted a checkout env file missing from the release"
rm -rf /opt/deploy/apps
ok "the first switch refuses env files missing from the release"

vps-release switch "$rel"
[[ -L /opt/deploy && "$(readlink -f /opt/deploy)" == "$rel" ]] || fail "switch did not link"
[[ -f /opt/deploy-legacy/marker ]] || fail "the legacy checkout was not kept"
[[ "$(vps-release current)" == "$tip" ]] || fail "current after the switch"
ok "the first switch keeps the legacy checkout and links /opt/deploy"
prev="$(vps-release previous)" || fail "previous failed with one release in the history"
[[ -z "$prev" ]] || fail "previous printed '$prev' for the first release"
ok "the first release has no previous, and asking does not fail"

# The manifest: root-only, and verify finds a change, an addition and a
# removal in the live release, then passes once the tree is restored.
[[ "$(stat -c '%a %U' "$rel/.manifest")" == "600 root" ]] || fail "the manifest is not root-only"
vps-release verify >/dev/null || fail "verify failed on an untouched release"
# Capture the whole listing, then take its first line: with pipefail, a find
# piped to head -1 is killed by SIGPIPE (exit 141) when head leaves early.
mds="$(cd "$rel" && find . -type f -name '*.md' ! -path './.*')"
f="${mds%%$'\n'*}"
cp "$rel/$f" /tmp/orig
echo tampered >>"$rel/$f"
out="$(vps-release verify 2>&1)" && fail "verify passed a changed file"
grep -q "changed: $f" <<<"$out" || fail "verify did not name the changed file: $out"
cp /tmp/orig "$rel/$f"
touch "$rel/planted"
out="$(vps-release verify 2>&1)" && fail "verify passed an added file"
grep -q 'added: ./planted' <<<"$out" || fail "verify did not name the added file: $out"
rm "$rel/planted"
# Every kind of entry counts, and not only files and links.
for kind in 'mkfifo' 'mknod_c' 'socket'; do
  case "$kind" in
    mknod_c) mknod "$rel/planted" c 1 3 2>/dev/null || { echo "note: this container cannot make a device"; continue; } ;;
    socket) python3 -c 'import socket, sys; socket.socket(socket.AF_UNIX).bind(sys.argv[1])' "$rel/planted" ;;
    *) "$kind" "$rel/planted" ;;
  esac
  out="$(vps-release verify 2>&1)" && fail "verify passed an added entry ($kind)"
  grep -q 'added: ./planted' <<<"$out" || fail "verify did not name the added entry ($kind): $out"
  rm "${rel:?}/planted"
done
# Docker makes an empty folder for a missing bind mount, which stops nothing.
mkdir "$rel/planted"
vps-release verify >/dev/null 2>&1 || fail "verify refused an empty folder"
vps-release recheck "$rel" >/dev/null 2>&1 || fail "recheck refused an empty folder"
touch "$rel/planted/file"
out="$(vps-release verify 2>&1)" && fail "verify passed a file in an added folder"
grep -q 'added: ./planted/file' <<<"$out" || fail "verify did not name the file in an added folder: $out"
rm -r "${rel:?}/planted"
chmod 0755 "$rel/$f"
vps-release verify >/dev/null 2>&1 && fail "verify passed a changed mode"
chmod 0644 "$rel/$f"
vps-release verify >/dev/null || fail "verify failed after the tree was restored"
ok "the manifest is root-only, and verify finds changed, added and re-moded files, and every special entry, and leaves an empty folder alone"
# recheck, which every rollback runs before it brings a kept release up,
# compares the manifest as well as the commit.
vps-release recheck "$rel" >/dev/null 2>&1 || fail "recheck failed on an untouched release"
echo tampered >>"$rel/$f"
out="$(vps-release recheck "$rel" 2>&1)" && fail "recheck passed a release changed since it was prepared"
grep -q "changed: $f" <<<"$out" || fail "recheck did not name the changed file: $out"
cp /tmp/orig "$rel/$f"
ok "recheck refuses a kept release that differs from its manifest"

# Bytecode that Python wrote into a release after its manifest was made. The
# daily check of the live release reports it and removes nothing, and neither
# does a second deploy of the live commit. A rollback, a restore (verify DIR)
# and a deploy of a kept release remove it first.
py="$(cd "$rel" && find . -type f -name '*.py' | LC_ALL=C sort | sed -n 1p)"
[[ -n "$py" ]] || fail "the release has no Python source to test with"
cache="$(dirname "$py")/__pycache__"; pyc="$cache/$(basename "$py" .py).cpython-312.pyc"
compiled() { mkdir -p "$rel/$cache"; echo not-bytecode >"$rel/$pyc"; }
compiled
out="$(vps-release verify 2>&1)" && fail "the daily check passed a release with bytecode in it"
[[ "$out" == *"added: $pyc"* && -f "$rel/$pyc" ]] || fail "the daily check did not report the bytecode and leave it: $out"
vps-release prepare >/dev/null 2>&1 || fail "prepare refused the live release"
[[ -f "$rel/$pyc" ]] || fail "prepare removed a file from the live release"
for how in "recheck $rel" "verify $rel" prepare; do
  compiled
  if [[ "$how" == prepare ]]; then ln -sfn /opt/deploy-releases/none /opt/deploy; fi
  # shellcheck disable=SC2086  # a command and its argument
  out="$(vps-release $how 2>&1)" || fail "vps-release ${how%% *} refused a release with bytecode in it: $out"
  [[ "$out" == *"removed bytecode"*"$pyc"* && ! -e "$rel/$cache" ]] || fail "vps-release ${how%% *} did not remove and name the bytecode: $out"
  ln -sfn "$rel" /opt/deploy
  vps-release verify >/dev/null 2>&1 || fail "the release differs from its manifest after vps-release ${how%% *}"
done
ok "a rollback, a restore and a deploy of a kept release remove the bytecode that Python wrote, and name it"
# Nothing else goes: a file with no listed source, a link, and a file whose
# name is not that of bytecode are refused and stay where they are.
mkdir -p "$rel/$cache/deeper"
for other in "$cache/deeper/$(basename "$py" .py).cpython-312.pyc" "$cache/planted.cpython-312.pyc" "$cache/planted.py" "$(dirname "$py")/planted.pyc"; do
  echo x >"$rel/$other"
  out="$(vps-release recheck "$rel" 2>&1)" && fail "recheck passed $other"
  [[ "$out" == *"added: $other"* && -f "$rel/$other" ]] || fail "recheck did not refuse and leave $other: $out"
  rm "$rel/$other"
done
ln -s /etc/hostname "$rel/$pyc"
vps-release recheck "$rel" >/dev/null 2>&1 && fail "recheck passed a link in place of bytecode"
rm -r "${rel:?}/$cache"
vps-release verify >/dev/null || fail "verify failed after the tree was restored"
ok "every other added file is refused and stays"

# F6: root's Python in the deploy path writes no bytecode into the release, so
# the manifest still matches after the stack gate has run the release's own
# checkers. The gate here is the real one, with a stub docker that prints one
# hardened service, and root's copy of the privilege check.
install -d -m 0755 /usr/local/lib/vps-scaffold/bin
install -m 0755 /t/python3-nobytecode /usr/local/lib/vps-scaffold/bin/python3
install -m 0755 /t/vps-deploy-stack-gate /usr/local/sbin/vps-deploy-stack-gate
install -m 0755 /t/vps-compose-project /usr/local/lib/vps-scaffold/vps-compose-project
mkdir -p /usr/local/lib/vps-scaffold/compose-bin && ln -s ../vps-compose-project /usr/local/lib/vps-scaffold/compose-bin/docker
ln -s /usr/local/bin/docker /usr/bin/docker
install -m 0644 /c/check-compose-hardening.py /usr/local/lib/vps-scaffold/check-compose-hardening.py
cat >/usr/local/bin/docker <<'D'
#!/bin/sh
# The launcher names the project's folder and files: this answers from the folder.
if [ "$1 $2" = "compose --project-directory" ] && [ "$5" != - ]; then cd "$3" || exit 1; shift 3; while [ "$1" = -f ]; do shift 2; done; set -- compose "$@"; fi
if [ "$1 $2" = "compose config" ] || [ "$1 $2" = "compose --profile" ]; then
  echo '{"services":{"web":{"image":"x@sha256:aa","user":"10001:10001","cap_drop":["ALL"],"security_opt":["no-new-privileges:true"]}}}'
  exit 0
fi
[ "$1" = version ] && { echo 29.0.0; exit 0; }
exit 1
D
chmod 0755 /usr/local/bin/docker
find "$rel" -name '__pycache__' | grep -q . && fail "the release had bytecode before the gate ran"
/usr/local/sbin/vps-deploy-stack-gate "$rel" >/tmp/gate.out 2>&1 || true   # the stub stack may be refused; the checkers have run either way
grep -qE 'privilege check could not run|settings could not run' /tmp/gate.out && fail "the gate could not run its privilege check: $(cat /tmp/gate.out)"
vps-release verify >/dev/null 2>/tmp/verify.out || fail "vps-release verify fails after the stack gate ran: $(cat /tmp/verify.out)"
[[ -z "$(find "$rel" -name '__pycache__' -o -name '*.pyc')" ]] || fail "the gate wrote bytecode into the release"
ok "the release still matches its manifest after the stack gate ran"

# Three more releases, deployed in order A B C after the tip, by switching.
mk() { local d="/opt/deploy-releases/$1"; mkdir -p "$d"; printf 'commit=%s\nscaffold=none\nexported=2020-01-01T00:00:00Z\n' "$1" >"$d/.release"; echo "$d"; }
A=$(mk "$(printf 'a%.0s' {1..40})"); B=$(mk "$(printf 'b%.0s' {1..40})"); C=$(mk "$(printf 'c%.0s' {1..40})")
vps-release switch "$A"; vps-release switch "$B"; vps-release switch "$A"; vps-release switch "$C"
[[ "$(vps-release previous)" == "$A" ]] || fail "previous after A B A C is '$(vps-release previous)', expected A"
ok "previous follows the switch history, not export times"
# `previous` returns only a release that has come up here. `switch` enters the
# commit in last-deployed (which either deploy engine writes once a release
# has come up) just before the link moves away from it, so a release that was
# switched to and never came up is skipped, whichever engine deployed. A server
# with no record yet gets every release already in its history on the first
# entry, and never the one being switched to.
cp /var/lib/vps-deploy/history /tmp/history.keep; cp /var/lib/vps-deploy/last-deployed /tmp/last.keep 2>/dev/null || true
D=$(mk "$(printf 'd%.0s' {1..40})"); E=$(mk "$(printf 'e%.0s' {1..40})"); F=$(mk "$(printf 'f%.0s' {1..40})")
[[ ! -f /var/lib/vps-deploy/ran ]] || fail "the ran record exists before any release came up"
echo "${C##*/}" >/var/lib/vps-deploy/last-deployed        # C came up
vps-release switch "$D"                                    # D is switched to ...
grep -qxF "$(printf 'd%.0s' {1..40})" /var/lib/vps-deploy/ran && fail "the release just switched to was entered as having run"
grep -qxF "${C##*/}" /var/lib/vps-deploy/ran || fail "the release that came up was not entered when the link moved away"
grep -qxF "$(printf 'a%.0s' {1..40})" /var/lib/vps-deploy/ran || fail "the first entry did not seed the record from the history"
vps-release switch "$E"                                    # ... and never came up; E is switched to
[[ "$(vps-release previous)" == "$C" ]] || fail "previous returned '$(vps-release previous)', not C, past D which never ran"
echo "${E##*/}" >/var/lib/vps-deploy/last-deployed        # E came up (as vps-deployd records it)
vps-release switch "$F"
[[ "$(vps-release previous)" == "$E" ]] || fail "previous did not return E, which came up"
rm -rf "$D" "$E" "$F" /var/lib/vps-deploy/ran; cp /tmp/history.keep /var/lib/vps-deploy/history; vps-release switch "$C"; cp /tmp/history.keep /var/lib/vps-deploy/history
rm -f /var/lib/vps-deploy/ran /var/lib/vps-deploy/last-deployed
if [[ -f /tmp/last.keep ]]; then cp /tmp/last.keep /var/lib/vps-deploy/last-deployed; fi
ok "previous skips a release that never came up, whichever engine deployed the others"
# A release a running container still mounts survives prune.
line="3550 3540 253:1 /opt/deploy-releases/${rel##*/}/apps/www /srv rw,relatime - ext4 /dev/vda1 rw"
[[ "$(releases_in_mountinfo <<<"$line")" == "$rel" ]] || fail "mountinfo parsing missed the release"
# shellcheck disable=SC2317,SC2329  # do_prune calls this override
( mounted_releases() { echo "$rel"; }; do_prune )
[[ -d "$rel" ]] || fail "prune removed a release a container still mounts"
ok "prune keeps a release that a running container still mounts"
vps-release prune
[[ -d "$C" && -d "$A" && -d "$B" && ! -d "$rel" ]] || fail "prune kept the wrong set"
ok "prune keeps the current release and the two most recently deployed"
vps-release switch /tmp 2>/dev/null && fail "switch accepted a non-release"
ok "switch refuses a directory that is not a prepared release"

vps-release hold "$tip"; [[ "$(vps-release held)" == "$tip" ]] || fail "hold"
[[ -z "$(vps-release held-why)" ]] || fail "a hold without a reason gave one"
vps-release hold "$tip" migration; [[ "$(vps-release held)" == "$tip" && "$(vps-release held-why)" == migration ]] || fail "hold with a reason"
vps-release hold "$tip" other 2>/dev/null && fail "hold accepted an unknown reason"
vps-release unhold; [[ -z "$(vps-release held)$(vps-release held-why)" ]] || fail "unhold"
ok "hold and unhold"

# A lock file that cannot be used is a fault, and never "another run is at work"
# (75) or, from check-commit, a verdict on the commit (1).
mkdir -p /etc/tmpfiles.d; touch /etc/tmpfiles.d/vps-locks.conf
printf '#!/bin/sh\nexit 73\n' >/usr/local/bin/systemd-tmpfiles; chmod 0755 /usr/local/bin/systemd-tmpfiles
rc=0; vps-release current >/dev/null 2>/tmp/lock.err || rc=$?
{ [[ $rc -eq 1 ]] && grep -q 'vps-release.lock cannot be used as a lock' /tmp/lock.err; } || fail "an unusable lock file ended with $rc: $(cat /tmp/lock.err)"
rc=0; vps-release check-commit "$(printf 'a%.0s' {1..40})" >/dev/null 2>&1 || rc=$?
[[ $rc -eq 2 ]] || fail "check-commit with an unusable lock file ended with $rc"
rm -f /etc/tmpfiles.d/vps-locks.conf /usr/local/bin/systemd-tmpfiles
ok "a lock file that cannot be used is a fault with its cause"

# Two runs are serialised by the lock.
( exec 8>/run/vps-release.lock; flock 8; sleep 3 ) &
sleep 0.5; t0=$(date +%s); vps-release prune 2>/tmp/lock.err; t1=$(date +%s); wait
(( t1 - t0 >= 2 )) || fail "a second run did not wait for the lock"
grep -q 'a release run is at work .*waiting up to 1800 seconds' /tmp/lock.err || fail "a run that waits does not say so: $(cat /tmp/lock.err)"
ok "runs are serialised by the lock, and the one that waits says so"

# A command that only reads a record answers at once, and says that a run is at work.
( exec 8>/run/vps-release.lock; flock 8; echo "prepare $(date +%s)" >&8; sleep 4 ) &
sleep 0.5; t0=$(date +%s)
for c in current held held-why previous status; do
  vps-release "$c" >/tmp/lock.out 2>/tmp/lock.err || fail "$c failed while a run holds the lock"
  grep -q 'vps-release prepare, since ' /tmp/lock.out /tmp/lock.err || fail "$c does not name the run at work: $(cat /tmp/lock.out /tmp/lock.err)"
done
t1=$(date +%s); wait
(( t1 - t0 <= 2 )) || fail "the reading commands waited for the lock"
ok "the reading commands say that a run is at work, and do not wait"

# A caller that must not queue (the deploy poll) gives up on a held lock after
# VPS_RELEASE_LOCK_WAIT seconds with status 75, which is never a verdict.
( exec 8>/run/vps-release.lock; flock 8; sleep 5 ) &
sleep 0.5; t0=$(date +%s); rc=0
VPS_RELEASE_LOCK_WAIT=1 vps-release check-commit "$(printf 'a%.0s' {1..40})" >/dev/null 2>&1 || rc=$?; t1=$(date +%s)
wait
[[ "$rc" -eq 75 ]] || fail "a held lock gave status $rc, not 75"
(( t1 - t0 <= 3 )) || fail "the short lock wait took $((t1 - t0)) seconds"
ok "a short lock wait gives up with status 75"

t="$(mktemp -d)"; ln -s /etc/shadow "$t/x"
check_links "$t" 2>/dev/null && fail "check_links accepted a link out of the release"
rm "$t/x"; mkdir -p "$t/a" "$t/c"; ln -s a "$t/b"; ln -s ../a "$t/c/d"
check_links "$t" || fail "check_links refused a link inside the release"
ln -s ../.. "$t/c/up"
check_links "$t" 2>/dev/null && fail "check_links accepted a relative link above the release"
ok "symlinks must stay inside the release"
[[ "$(normalise_scaffold_url git@github.com:o/r.git)" == https://github.com/o/r.git ]] || fail "ssh form"
normalise_scaffold_url https://evil.example/o/r 2>/dev/null && fail "accepted a non-GitHub URL"
ok "scaffold URLs are normalised to https://github.com and others refused"

# An app's mount of the gateway's key set: a release whose networks.yml
# mounts a signing-keys.pub the commit lacks, or one that lists no key, is
# refused with the app, the gateway and the fix; one with a key passes.
g="$(mktemp -d)"; mkdir -p "$g/.generated/caddy" "$g/apps/auth"
cat >"$g/.generated/caddy/networks.yml" <<'N'
services:
  rota:
    networks:
      - rota_proxy
    volumes:
      - type: bind
        source: ../../apps/auth/signing-keys.pub
        target: /etc/vps-auth/signing-keys.pub
        read_only: true
        bind:
          create_host_path: false
N
out="$(check_gateway_keys "$g" 2>&1)" && fail "check_gateway_keys accepted a missing key set"
grep -qF "apps/rota verifies the signed identity of the gateway apps/auth, but this commit has no apps/auth/signing-keys.pub" <<<"$out" || fail "the refusal does not name the app and the gateway: $out"
printf '# none yet\n' >"$g/apps/auth/signing-keys.pub"
out="$(check_gateway_keys "$g" 2>&1)" && fail "check_gateway_keys accepted an empty key set"
grep -qF "lists no key" <<<"$out" || fail "the refusal does not say the key set is empty: $out"
mkdir -p "$g/elsewhere" && printf 'kid1 AAAA\n' >"$g/elsewhere/k" && rm "$g/apps/auth/signing-keys.pub" && ln -s ../../elsewhere/k "$g/apps/auth/signing-keys.pub"
check_gateway_keys "$g" 2>/dev/null && fail "check_gateway_keys accepted a key set that is a link"
rm "$g/apps/auth/signing-keys.pub"; printf 'kid1 AAAA\n' >"$g/apps/auth/signing-keys.pub"
check_gateway_keys "$g" || fail "check_gateway_keys refused a key set with a key"
rm -rf "$g"
ok "a release that mounts a missing, empty or linked gateway key set is refused"
# prepare refuses such a release and leaves nothing behind.
rm -rf "/opt/deploy-releases/$tip"
# shellcheck disable=SC2317,SC2329  # do_prepare calls this override
if out="$( check_links() { mkdir -p "$1/.generated/caddy"; printf 'services:\n  rota:\n    volumes:\n      - type: bind\n        source: ../../apps/auth-none/signing-keys.pub\n' >"$1/.generated/caddy/networks.yml"; }; do_prepare 2>/tmp/prep.err )"; then
  fail "prepare succeeded although the gateway key set is missing ($out)"
fi
grep -qF "the gateway apps/auth-none" /tmp/prep.err || fail "prepare's refusal does not name the gateway: $(cat /tmp/prep.err)"
[[ ! -e "/opt/deploy-releases/$tip" && -z "$(ls -d /opt/deploy-releases/.*.partial 2>/dev/null)" ]] || fail "a refused release was left behind"
ok "prepare refuses a release without its gateway key set and removes the partial release"

# --- F1: every commit from the baseline to the tip is verified -----------------
# A local repository stands in for the server repo's mirror. Commits are signed
# with a throwaway SSH key that /etc/ssh/allowed_signers trusts; the unsigned
# ones are made without a signature.
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.org GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.org
ssh-keygen -q -t ed25519 -N '' -f /tmp/sigkey
mkdir -p /etc/ssh; echo "t@example.org $(cut -d' ' -f1,2 /tmp/sigkey.pub)" >/etc/ssh/allowed_signers
W=/tmp/w; rm -rf "$W"; git init -q -b main "$W"
sgit() { git -C "$W" -c gpg.format=ssh -c user.signingkey=/tmp/sigkey -c commit.gpgsign=true "$@"; }
ugit() { git -C "$W" -c commit.gpgsign=false "$@"; }
mkc() {  # mkc signed|unsigned NAME: one commit that adds a file
  echo "$2" >"$W/$2"; git -C "$W" add "$2"
  if [[ "$1" == signed ]]; then sgit commit -q -m "$2"; else ugit commit -q -m "$2"; fi
  git -C "$W" rev-parse HEAD
}
# The mirror keeps what it has fetched, as root's does when a branch is rewritten.
publish() { [[ -d /tmp/m.git ]] || git init -q --bare /tmp/m.git; git -C "$W" push -q /tmp/m.git "+refs/heads/*:refs/heads/*"; }
# shellcheck disable=SC2034  # read by the sourced vps-release functions
VERIFY_SIGNATURE=1
# shellcheck disable=SC2034
MIRROR=/tmp/m.git
refuses() {  # refuses COMMIT [record]: verify exits non-zero
  if ( verify "$@" ) 2>/tmp/verify.err; then fail "verify accepted $1"; fi
}
accepts() { ( verify "$@" ) 2>/tmp/verify.err || fail "verify refused $1: $(cat /tmp/verify.err)"; }
rm -f "$VERIFIED" "$LAST_DEPLOYED"

A=$(mkc signed a); publish
accepts "$A" record
[[ "$(cat "$VERIFIED")" == "$A" ]] || fail "a verified tip was not recorded"
B=$(mkc unsigned b); C=$(mkc signed c); publish
refuses "$B"
ok "a bare unsigned tip is refused"
refuses "$C" record
grep -q "$B" /tmp/verify.err || fail "the refusal does not name the unsigned commit: $(cat /tmp/verify.err)"
[[ "$(cat "$VERIFIED")" == "$A" ]] || fail "a refused tip moved the baseline"
ok "an unsigned commit beneath a signed tip is refused, and the baseline stays put"

# A signed chain from the baseline is accepted, and moves the baseline.
git -C "$W" reset -q --hard "$A"
D=$(mkc signed d); E=$(mkc signed e); publish
accepts "$E" record
[[ "$(cat "$VERIFIED")" == "$E" ]] || fail "the baseline did not move to the verified tip"
ok "a signed chain is accepted and recorded"

# Re-checking an older, already verified commit (a rollback) is accepted and does not move the baseline.
accepts "$D"
[[ "$(cat "$VERIFIED")" == "$E" ]] || fail "re-checking an older commit moved the baseline"
ok "re-checking an older verified commit is accepted"

# check-commit is the same gate, asked of one commit, and it moves no baseline.
[[ "$(cat "$VERIFIED")" == "$E" ]] || fail "the baseline is not where the checks expect it"
( do_check_commit "$E" ) 2>/tmp/verify.err || fail "check-commit refused a signed chain: $(cat /tmp/verify.err)"
if ( do_check_commit "$B" ) 2>/tmp/verify.err; then fail "check-commit accepted an unsigned commit"; fi
rc=0; ( do_check_commit "$(printf 'e%.0s' {1..40})" ) 2>/tmp/verify.err || rc=$?
[[ "$rc" == 2 ]] || fail "check-commit exited $rc for a commit the mirror does not hold (2 = not checked, so the deploy poll tries again; 1 would read as a refusal)"
rc=0; ( do_check_commit "$B" ) 2>/dev/null || rc=$?
[[ "$rc" == 1 ]] || fail "check-commit exited $rc for an unsigned commit (1 = refused)"
if ( do_check_commit not-a-sha ) 2>/dev/null; then fail "check-commit accepted something that is not a commit id"; fi
[[ "$(cat "$VERIFIED")" == "$E" ]] || fail "check-commit moved the baseline"
ok "check-commit runs the signature gate on one commit and leaves the baseline alone"

# A branch rewritten beneath the baseline is judged from where it parted.
git -C "$W" reset -q --hard "$A"
mkc unsigned x >/dev/null; Y=$(mkc signed y); publish
refuses "$Y" record
git -C "$W" reset -q --hard "$A"
Z=$(mkc signed z); publish
accepts "$Z"
ok "a rewritten branch is judged from the last commit it shares with the baseline"

# An unsigned commit on a merged side branch counts, though the merge is signed.
git -C "$W" reset -q --hard "$E"
git -C "$W" checkout -q -b side; S=$(mkc unsigned s); git -C "$W" checkout -q main
sgit merge -q --no-ff -m merge side; M=$(git -C "$W" rev-parse HEAD); publish
refuses "$M"
grep -q "$S" /tmp/verify.err || fail "the refusal does not name the side-branch commit: $(cat /tmp/verify.err)"
ok "an unsigned commit inside a signed merge is refused"

# A record the mirror cannot place stops the run, rather than falling back to the tip alone.
printf 'd%.0s' {1..40} >"$VERIFIED"
refuses "$E"
grep -q 'vps-release trust' /tmp/verify.err || fail "the refusal does not say how a person accepts the rewrite: $(cat /tmp/verify.err)"
echo "$E" >"$VERIFIED"
ok "a baseline the mirror does not hold stops the run"

# First-run rule: with no record the tip is the baseline, older history is not judged.
git -C "$W" reset -q --hard "$E"; git -C "$W" branch -q -D side
mkc unsigned p >/dev/null; Q=$(mkc signed q); publish
rm -f "$VERIFIED" "$LAST_DEPLOYED"
accepts "$Q" record
grep -q 'first run' /tmp/verify.err || fail "the first-run rule was not said: $(cat /tmp/verify.err)"
[[ "$(cat "$VERIFIED")" == "$Q" ]] || fail "the first run did not record its baseline"
ok "a first run takes the tip as its baseline and records it"
# ... a root-owned last-deployed record is a baseline too, and the old unsigned commit above it is not judged.
rm -f "$VERIFIED"; echo "$Q" >"$LAST_DEPLOYED"
R2=$(mkc signed r); publish
accepts "$R2"
rm -f "$VERIFIED"; echo "$E" >"$LAST_DEPLOYED"
refuses "$R2"
ok "last-deployed is the baseline when nothing is recorded as verified"
# trust sets the baseline by hand.
rm -f "$VERIFIED" "$LAST_DEPLOYED"
do_trust "$Q" >/dev/null
[[ "$(cat "$VERIFIED")" == "$Q" ]] || fail "trust did not record the baseline"
accepts "$R2"
ok "trust records a baseline by hand"

# A branch that has gone backwards (a force push or a reset to an older commit)
# is refused by check-commit and by prepare, unless a person has run trust.
echo "$Q" >"$VERIFIED"
if ( do_check_commit "$E" ) 2>/tmp/verify.err; then fail "check-commit took a commit older than the baseline"; fi
grep -q "vps-release trust $E" /tmp/verify.err || fail "the rewind refusal does not say how to accept it: $(cat /tmp/verify.err)"
# shellcheck disable=SC2317,SC2329  # do_prepare calls this override
if ( do_fetch() { echo "$E"; }; do_prepare ) 2>/tmp/verify.err; then fail "prepare took a commit older than the baseline"; fi
grep -q 'gone backwards' /tmp/verify.err || fail "prepare did not refuse the rewind: $(cat /tmp/verify.err)"
( do_check_commit "$Q" ) 2>/tmp/verify.err || fail "check-commit refused the commit that is the baseline: $(cat /tmp/verify.err)"
( do_check_commit "$R2" ) 2>/tmp/verify.err || fail "check-commit refused a commit above the baseline: $(cat /tmp/verify.err)"
accepts "$E"   # the daily check of a live release older than the baseline is not a rewind
rm -f "$VERIFIED"; echo "$Q" >"$LAST_DEPLOYED"
if ( do_check_commit "$E" ) 2>/dev/null; then fail "a rewind below last-deployed was accepted"; fi
rm -f "$LAST_DEPLOYED"; echo "$Q" >"$VERIFIED"
echo "$E refused 0 1" >"$STATE/poll-state"; echo "$E refused 0 1" >/run/vps-deploy-poll.state
do_trust "$E" >/dev/null
[[ ! -e "$STATE/poll-state" && ! -e /run/vps-deploy-poll.state ]] || fail "trust did not clear the deploy poll's record of a refused commit"
( do_check_commit "$E" ) 2>/tmp/verify.err || fail "trust did not allow the rewind: $(cat /tmp/verify.err)"
rm -f "$VERIFIED" "$LAST_DEPLOYED"
ok "a rewound branch is refused until a person runs trust"
# shellcheck disable=SC2034  # read by the sourced vps-release functions
VERIFY_SIGNATURE=0
# shellcheck disable=SC2034
MIRROR=/var/lib/vps-deploy/repo.git

# --- F9: the scaffold is Machine, and only Machine ------------------------------
# A local repository stands in for Machine: main with M1 then M2, and a branch
# with one commit that main never merged.
SW=/tmp/machine; rm -rf "$SW"; git init -q -b main "$SW"
mk1() { mkdir -p "$SW/$(dirname "$1")"; echo "${2:-$1}" >"$SW/$1"; git -C "$SW" add "$1"; git -C "$SW" -c commit.gpgsign=false commit -q -m "$1"; git -C "$SW" rev-parse HEAD; }
# M0 predates the scaffold floor; M1 records gate level 1.
M0=$(mk1 m0); M1=$(mk1 ansible/roles/deploy-user/files/scaffold-gate-level 1); M2=$(mk1 m2)
git -C "$SW" checkout -q -b feature "$M1"; F1=$(mk1 f1); git -C "$SW" checkout -q main
# The test's own fetch, in place of root's fetch from the pinned URL.
SCAFFOLD_MIRROR=/tmp/scaffold-test.git; rm -rf "$SCAFFOLD_MIRROR"
# shellcheck disable=SC2317,SC2329  # scaffold_commit_ok calls this override
scaffold_fetch() { init_mirror "$SCAFFOLD_MIRROR"; git --git-dir="$SCAFFOLD_MIRROR" fetch -q --no-tags "$SW" "$@"; }
DRILL_MARKER=/nonexistent
# The floor as vps-release ships it.
SCAFFOLD_FLOOR="$(sed -n 's/^SCAFFOLD_FLOOR=//p' /t/vps-release)"
[[ "$SCAFFOLD_FLOOR" -ge 1 ]] || fail "vps-release ships no scaffold floor"
[[ "$(cat /t/scaffold-gate-level)" -ge "$SCAFFOLD_FLOOR" ]] || fail "this scaffold's own gate level is below its floor"
# The old authority's ceiling, which the shipped commit stands for here.
# shellcheck disable=SC2034  # read by the sourced vps-release functions
OLD_AUTHORITY_CEILING="$M2"
select_scaffold_repository https://github.com/uppertoe/vps-base-template
( scaffold_commit_ok "$M2" ) || fail "an ancestor of Machine's main was refused"
( scaffold_commit_ok "$M1" ) || fail "an older ancestor of Machine's main was refused"
ok "a scaffold commit on Machine's main is accepted"
( scaffold_commit_ok "$M0" ) && fail "a scaffold commit below the floor was accepted"
ok "a scaffold commit below the floor is refused, though it is on Machine's main"
old_authority="$SCAFFOLD_URL"
select_scaffold_repository https://github.com/backbar-dev/machine
( scaffold_commit_ok "$M0" ) && fail "a scaffold commit below the floor was accepted under the new authority"
( scaffold_commit_ok "$M2" ) || fail "a scaffold commit at the floor was refused under the new authority"
select_scaffold_repository "$old_authority"
ok "the floor holds under either authority"
# The old authority is capped at a fixed commit; a later commit on its main is
# refused, and the new authority has no ceiling.
[[ "$(sed -n 's/^OLD_AUTHORITY_CEILING=//p' /t/vps-release)" =~ ^[0-9a-f]{40}$ ]] || fail "vps-release ships no old authority ceiling"
M3=$(mk1 m3)
# shellcheck disable=SC2034  # read by the sourced vps-release functions
OLD_AUTHORITY_CEILING="$M2"
( scaffold_commit_ok "$M2" ) || fail "the old authority refused its ceiling"
( scaffold_commit_ok "$M1" ) || fail "the old authority refused a commit below its ceiling"
( scaffold_commit_ok "$M3" ) && fail "the old authority accepted a commit after its ceiling"
DRILL_MARKER=/tmp/drill-box; : >"$DRILL_MARKER"
( scaffold_commit_ok "$M3" ) && fail "a drill box took a commit after the old authority's ceiling"
rm -f "$DRILL_MARKER"; DRILL_MARKER=/nonexistent
select_scaffold_repository https://github.com/backbar-dev/machine
( scaffold_commit_ok "$M3" ) || fail "the new authority refused a commit on its main"
select_scaffold_repository "$old_authority"
# shellcheck disable=SC2034  # read by the sourced vps-release functions
OLD_AUTHORITY_CEILING="$M3"
( scaffold_commit_ok "$M3" ) || fail "the old authority refused a commit at its ceiling"
ok "the old authority takes commits up to its ceiling and none after it"
( scaffold_commit_ok "$F1" ) && fail "a commit on an unmerged branch was accepted"
ok "a scaffold commit that is not an ancestor of Machine's main is refused"
# The unmerged branch is in the mirror now (an earlier drill fetched it, say); that must not matter.
git --git-dir="$SCAFFOLD_MIRROR" fetch -q "$SW" '+refs/heads/*:refs/heads/*'
( scaffold_commit_ok "$F1" ) && fail "a commit that is in the mirror but not on main was accepted"
ok "a commit left in the mirror by another branch is still refused"
DRILL_MARKER=/tmp/drill-box; : >"$DRILL_MARKER"
select_scaffold_repository https://github.com/backbar-dev/machine
( scaffold_commit_ok "$F1" ) || fail "a drill box refused a commit on a branch of the pinned repository"
( scaffold_commit_ok "$M0" ) && fail "a drill box took a commit below the floor"
select_scaffold_repository "$old_authority"
( scaffold_commit_ok "$F1" ) && fail "a drill box took a commit from the old authority that is not below its ceiling"
rm -f "$DRILL_MARKER"; DRILL_MARKER=/nonexistent
ok "a drill box takes a commit from any branch of the pinned repository, at or above the floor"
# shellcheck disable=SC2034  # read by the sourced vps-release functions
select_scaffold_repository https://github.com/uppertoe/vps-base-template || fail "the pinned URL was refused"
select_scaffold_repository https://github.com/uppertoe/vps-base-template.git || fail "the pinned URL with .git was refused"
select_scaffold_repository git@github.com:uppertoe/vps-base-template.git || fail "the pinned URL in ssh form was refused"
select_scaffold_repository https://github.com/backbar-dev/machine || fail "new Machine was refused"
select_scaffold_repository https://github.com/evil/vps-base-template && fail "another owner's scaffold was accepted"
select_scaffold_repository https://github.com/uppertoe/vps-base-template-fork && fail "a different repository of the same owner was accepted"
ok "only the two approved Machine repositories are accepted"
# prepare refuses a .gitmodules that names another repository, before any fetch.
# shellcheck disable=SC2317,SC2329  # do_prepare calls these overrides
if out="$( scaffold_url_of() { echo https://github.com/evil/vps-base-template; }; scaffold_fetch() { echo "FETCHED"; }; do_prepare 2>&1 )"; then
  fail "prepare accepted a scaffold URL other than the pinned one ($out)"
fi
grep -qF 'is not an approved Machine repository' <<<"$out" || fail "the URL refusal is not clear: $out"
grep -q FETCHED <<<"$out" && fail "prepare fetched from a URL it does not accept"
[[ -z "$(ls -d /opt/deploy-releases/.*.partial 2>/dev/null)" ]] || fail "a refused release was left behind"
ok "prepare refuses a scaffold URL other than the pinned one"
# prepare refuses a gitlink that is not on Machine's main.
rm -rf "/opt/deploy-releases/$tip"
# shellcheck disable=SC2317,SC2329  # do_prepare calls these overrides
if out="$( scaffold_of() { echo "$F1"; }; scaffold_url_of() { echo https://github.com/uppertoe/vps-base-template; }; do_prepare 2>&1 )"; then
  fail "prepare accepted a scaffold commit that is not on Machine's main ($out)"
fi
grep -qF 'is not an ancestor of the main branch' <<<"$out" || fail "the ancestry refusal is not clear: $out"
[[ ! -e "/opt/deploy-releases/$tip" && -z "$(ls -d /opt/deploy-releases/.*.partial 2>/dev/null)" ]] || fail "a refused release was left behind"
ok "prepare refuses a scaffold commit that is not on Machine's main, and leaves nothing behind"

echo "all vps-release tests passed"
