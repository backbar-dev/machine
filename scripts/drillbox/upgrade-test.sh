#!/usr/bin/env bash
# upgrade-test.sh: can a server on one Machine release move itself to the next?
# The Release workflow runs it before it publishes a release
# (.github/workflows/upgrade-test.yml), and a server applies a change to the
# files that enforce the deploy boundary only from a published release
# (docs/12, "Changes to the deploy boundary").
#
#   scripts/drillbox/upgrade-test.sh BOX_JSON PREVIOUS CANDIDATE OUT_DIR
#
# BOX_JSON is a fresh box from `drillbox up`, lima-box.sh or qemu-box.sh.
# PREVIOUS is the last published release's commit and CANDIDATE the commit to
# be released. Both must have been pushed to Machine, because the box fetches
# its scaffold from GitHub as a server does. The steps:
#   1. PREVIOUS's own build.sh hardens the box, with that release's settings.
#   2. The box gets a signed server repo with an inventory and a scaffold pin.
#      The installed vps-release verifies, exports and switches to it.
#   3. The pin moves to CANDIDATE, and the same commit switches on the weekly
#      scans and Monitor's collector, which the server never had. The installed
#      vps-host-apply, PREVIOUS's, then makes its check run and its real run
#      under the access guard, with a /run as small as on a 1 GB server.
#   4. The host layer must be recorded at CANDIDATE, the access guard must
#      have proved access, and no access check or conformance check that
#      passed before may fail or be missing.
#   5. CANDIDATE's own updater must work, because it has to install the
#      release after this one. Its release checker must read PREVIOUS's
#      release from GitHub and accept the newest release that is more than 3
#      days old.
#   6. Step 4's checks must hold again after a reboot, with a new SSH login
#      from outside.
#   7. A change to the inventory must go through CANDIDATE's vps-release, and
#      its vps-host-apply must plan to apply it without a person. The same
#      commit adds a Caddy with no app, which CANDIDATE's stack gate must accept.
#      The apply itself is not run here: it takes 22 minutes.
# Step 3 passes --notes-done, because CANDIDATE is not a release yet. So no
# step has vps-host-apply act on the release checker's answer
# (test_vps_host_apply.sh does, with a stand-in for GitHub), and none tests the
# operator actions in upgrade notes. It never runs vps-deploy: it calls
# vps-release and the stack gate itself. It starts no container and holds no
# data, and it tests no provider's network and no step longer than one release.
#
# Exit status: 0 when the candidate passed, 1 when it did not, 2 when the box
# could not be built or prepared, or GitHub did not answer or could not be
# reached from this computer either, which says nothing about the candidate.
# docs/maintainers/drill-boxes.md, "When no release can pass", is for a
# PREVIOUS that can no longer be built or whose updater is faulty.
set -euo pipefail

# Checks that CANDIDATE takes away on purpose, by the names in the message
# below. Name them in the pull request that removes them, and empty the list
# in the next one.
RETIRED=()

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
USAGE="usage: upgrade-test.sh BOX_JSON PREVIOUS CANDIDATE OUT_DIR"
BOX_JSON=${1:?$USAGE} OUT=${4:?$USAGE}
PREV=$(git -C "$REPO" rev-parse --verify "${2:?$USAGE}^{commit}")
CAND=$(git -C "$REPO" rev-parse --verify "${3:?$USAGE}^{commit}")
# GitHub's runners share addresses, and so its limit on anonymous requests. The
# token is for this script's own requests and for those of the release checker
# in step 5. Nothing else that runs here or on the box is given it.
token=${GH_TOKEN:-}
unset GH_TOKEN
mkdir -p "$OUT"
WORK=$(mktemp -d "${TMPDIR:-/tmp}/upgrade-test.XXXXXX")
cleanup() {
  git -C "$REPO" worktree remove --force "$WORK/previous" >/dev/null 2>&1 || true
  rm -rf -- "${WORK:?}"
}
trap cleanup EXIT
log() { printf '%s upgrade test: %s\n' "$(date +%H:%M:%S)" "$*" | tee -a "$OUT/upgrade-test.log" >&2; }
unready() { log "NOT TESTED: $*"; exit 2; }
failed() { log "FAIL: $*"; exit 1; }
git -C "$REPO" merge-base --is-ancestor "$PREV" "$CAND" && [[ $PREV != "$CAND" ]] \
  || unready "$CAND does not follow $PREV"
# shellcheck source=scripts/drillbox/lib.sh
source "$HERE/lib.sh"
# Each address of api.github.com, or each one given, and what a connection to it does.
CONNECTS='
import socket, sys
for a in sys.argv[1:] or sorted({i[4][0] for i in socket.getaddrinfo("api.github.com", 443, type=socket.SOCK_STREAM)}):
    try:
        socket.create_connection((a, 443), 10).close()
        print(a, "answers", end="; ")
    except OSError as err:
        print(a, err, end="; ")
'
# The server finds GitHub through this computer's resolver. On some of GitHub's
# runners that gives api.github.com a loopback address, which answers the runner
# and refuses the server. The server is then given public resolvers instead.
loopback=$(python3 -I -c 'import ipaddress, socket
print(*sorted({i[4][0] for i in socket.getaddrinfo("api.github.com", 443) if ipaddress.ip_address(i[4][0]).is_loopback}))' 2>/dev/null) || true
if [[ -n $loopback ]]; then
  { resolvectl query api.github.com; resolvectl dns; cat /etc/resolv.conf; } >>"$OUT/checks.log" 2>&1 || true
  log "this computer finds api.github.com at $loopback, a loopback address, so the server is given public resolvers"
  { box_load "$BOX_JSON" && box_wait_ssh 300; } || unready "no box"
  box_root 'mkdir -p /etc/systemd/resolved.conf.d && printf "[Resolve]\nDNS=1.1.1.1 8.8.8.8\nDomains=~.\n" >/etc/systemd/resolved.conf.d/upgrade-test.conf && systemctl restart systemd-resolved' \
    || unready "the server could not be given public resolvers"
  reached=$(box_root "python3 -I -c $(printf '%q' "$CONNECTS") 2>&1") || true
  log "api.github.com from the server, through public resolvers: $reached"
  [[ $reached == *" answers; "* ]] || unready "the server cannot reach GitHub through public resolvers either; run the test again on another computer"
fi
# The newest release that is more than 3 days old, for step 5. The hour is for
# the time this test takes and for clocks that differ.
GH_TOKEN=$token gh api "repos/backbar-dev/machine/releases?per_page=100" >"$OUT/releases.json" || unready "GitHub's list of releases could not be read"
read -r tag settled_published < <(python3 -I - "$OUT/releases.json" <<'PY'
import datetime, json, re, sys, time
old = []
for r in json.load(open(sys.argv[1])):
    if re.fullmatch(r"v\d{4}\.\d{2}\.\d{2}(\.\d+)?", r["tag_name"]) and not r["draft"] and not r["prerelease"]:
        at = int(datetime.datetime.strptime(r["published_at"], "%Y-%m-%dT%H:%M:%S%z").timestamp())
        if time.time() - at > 3 * 86400 + 3600:
            old.append((at, r["tag_name"]))
print(*reversed(max(old, default=("", ""))))
PY
) || true
[[ -n ${tag:-} ]] || unready "no release is more than 3 days old"
settled=$(git -C "$REPO" rev-parse --verify "$tag^{commit}") || unready "$tag is not in this clone; fetch Machine's tags"
log "the newest release more than 3 days old is $tag"

# --- 1. A server on the previous release ---------------------------------------
log "building a server on ${PREV:0:12}"
git -C "$REPO" worktree add --quiet --detach "$WORK/previous" "$PREV"
bash "$WORK/previous/scripts/drillbox/build.sh" "$BOX_JSON" "$OUT/build" || unready "the box could not be built on ${PREV:0:12}"
box_load "$BOX_JSON" || unready "no box"
# shellcheck disable=SC2034  # read by lib.sh
BOX_AS="admin"
box_wait_ssh 300 || unready "admin cannot sign in to the built box"

# --- 2. Its server repo ----------------------------------------------------------
# release COMMIT: point the server repo at a scaffold commit, sign and push
# it, then let the installed vps-release take it as a deploy does. The repo is
# read over SSH from the box itself; the next play puts GitHub's settings back.
cat >"$WORK/on-box.sh" <<'EOS'
set -euo pipefail
SRC=/root/upgrade-test
commit=$2 off_main=$3
sign() { git -C "$SRC/work" -c user.name=upgrade-test -c user.email=upgrade-test@example.org -c gpg.format=ssh \
  -c user.signingkey="$SRC/signer" -c commit.gpgsign=true "$@"; }
if [[ $1 == first ]]; then
  install -d -m 0700 "$SRC"
  ssh-keygen -q -t ed25519 -N '' -C upgrade-test -f "$SRC/signer"
  git init -q -b main "$SRC/work"
  git init -q --bare -b main /home/admin/upgrade-test.git
  chown -R admin: /home/admin/upgrade-test.git
  mkdir "$SRC/work/ansible"
  python3 -I - "$SRC" <<'PY'
import sys, yaml
src = sys.argv[1]
values = yaml.safe_load(open("/root/cis-scan-vars.yml"))
key = " ".join(open(src + "/signer.pub").read().split()[:2])
values.update(ansible_host="127.0.0.1", provision_data_class="public",
              deploy_allowed_signers=["upgrade-test@example.org " + key])
with open(src + "/work/ansible/inventory.yml", "w") as f:
    yaml.safe_dump({"servers": {"hosts": {"cis-scan": values}}}, f)
with open("/etc/ssh/allowed_signers", "w") as f:
    f.write("upgrade-test@example.org " + key + "\n")
PY
  chmod 0644 /etc/ssh/allowed_signers
  printf '[submodule "scaffold"]\n\tpath = scaffold\n\turl = https://github.com/backbar-dev/machine\n' >"$SRC/work/.gitmodules"
elif [[ $1 == next ]]; then
  python3 -I - "$SRC/work/ansible/inventory.yml" <<'PY'
import sys, yaml
with open(sys.argv[1]) as f:
    inventory = yaml.safe_load(f)
inventory["servers"]["hosts"]["cis-scan"].update(
    notify_cis_scan_enabled=True, notify_host_audit_enabled=True,
    monitor_collector_enabled=True, monitor_collector_publish_details=True,
    monitor_collector_apps=[{"name": "caddy", "title": "Caddy"}])
with open(sys.argv[1], "w") as f:
    yaml.safe_dump(inventory, f)
PY
elif [[ $1 == again ]]; then
  # A comment changes nothing on the server, and still has to be judged as any
  # change to the inventory is.
  echo "# A change that the server applies by itself." >>"$SRC/work/ansible/inventory.yml"
  cd "$SRC/work"
  printf 'include:\n  - scaffold/docker/caddy.base.yml\n  - .generated/caddy/networks.yml\n' >docker-compose.yml
  printf ':80 {\n\trespond "upgrade test"\n}\n' >Caddyfile
  echo DOMAIN=example.org >.env
  rm -rf scaffold
  cp -a /opt/deploy/scaffold scaffold
  bash scaffold/docker/render-caddy-routes.sh
  rm -rf scaffold
fi
sign add -A
sign update-index --add --cacheinfo "160000,$commit,scaffold"
sign commit -q -m "scaffold $commit"
git -c safe.directory='*' -C "$SRC/work" push -q /home/admin/upgrade-test.git main
chown -R admin: /home/admin/upgrade-test.git
# The box's own read-only key may fetch the repo from the box, and only that.
key="$(ssh-keygen -y -f /etc/vps-scaffold/deploy-key)"
grep -qF "$key" /home/admin/.ssh/authorized_keys || printf 'restrict,from="127.0.0.1",command="git-upload-pack /home/admin/upgrade-test.git" %s\n' "$key" >>/home/admin/.ssh/authorized_keys
printf '127.0.0.1 %s\n' "$(cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub)" >>/etc/vps-scaffold/known_hosts
sed -i 's#^REPO_URL=.*#REPO_URL=ssh://admin@127.0.0.1/home/admin/upgrade-test.git#' /etc/vps-scaffold/release.env
# A pull request's commit is not on Machine's main. Only a drill box may take one.
[[ $off_main == 0 ]] || touch /etc/vps-scaffold/drill-box
dir="$(/usr/local/sbin/vps-release prepare)"
/usr/local/sbin/vps-release switch "$dir"
[[ $off_main == 0 ]] || rm -f /etc/vps-scaffold/drill-box
if [[ $1 == again ]]; then
  # As vps-deploy does before it changes a container: the images, then the gate.
  docker pull -q "$(cd "$dir" && docker compose config --format json | python3 -I -c 'import json, sys; print(json.load(sys.stdin)["services"]["caddy"]["image"])')"
  gate=0
  said="$(/usr/local/lib/vps-scaffold/vps-compose-project "$dir" /usr/local/sbin/vps-deploy-stack-gate "$dir" 2>&1)" || gate=$?
  printf 'the stack gate exits %s\n%s\n' "$gate" "$said"
  [[ $gate == 0 && $said != *"was not checked"* ]]
fi
[[ "$(sed -n 's/^scaffold=//p' /opt/deploy/.release)" == "$commit" ]]
if [[ $1 == first ]]; then
  # A server is first built from a laptop, so its own Ansible holds every
  # collection. build.sh runs the play on the box with a second Ansible, and
  # releases before 2026-12-22 then left the collections out of the server's.
  own=/usr/local/lib/vps-ansible/current/collections/ansible_collections
  install -d "$own"
  cp -a --update=none /opt/cis-scan-ansible/collections/ansible_collections/. "$own/"
  rm -rf /opt/cis-scan-ansible
  # build.sh applied this release from a copy with no git record of it.
  printf '%s\n' "$commit" >/var/lib/vps-site-applied
  sed -n 's/^commit=//p' /opt/deploy/.release >/var/lib/vps-site-applied-repo
fi
EOS
# The commit just pushed must then be the live one: vps-release could exit 0 and
# leave the release before it in place.
release() {
  local pushed live
  box_root "bash -s -- $1 $2 $3" <"$WORK/on-box.sh" >>"$OUT/release.log" 2>&1 || return 1
  pushed=$(box_root 'git -C /root/upgrade-test/work rev-parse HEAD' | tr -d '[:space:]') || return 1
  live=$(box_root "sed -n 's/^commit=//p' /opt/deploy/.release" | tr -d '[:space:]') || return 1
  echo "pushed ${pushed:-nothing}, live ${live:-nothing}" >>"$OUT/release.log"
  [[ -n $pushed && $live == "$pushed" ]]
}
# state NAME records which access and conformance checks pass.
state() {
  box_root '/usr/local/sbin/vps-access-guard check --json' >"$OUT/$1-access.json" 2>>"$OUT/checks.log" || true
  box_root '/usr/local/sbin/vps-conformance --json' >"$OUT/$1-conformance.json" 2>>"$OUT/checks.log" || true
}
# compare NAME fails when a check that passed before the upgrade does not now,
# or is no longer there.
compare() {
  python3 -I - "$OUT" "$1" "${RETIRED[@]+"${RETIRED[@]}"}" <<'PY'
import json, sys
out, name, *retired = sys.argv[1:]
def load(when, kind):
    with open(f"{out}/{when}-{kind}.json") as f:
        return json.load(f)
def passing(when):
    access = {f"access {k}": bool(v["ok"]) for k, v in load(when, "access").items()}
    rows = {f"conformance {r['timer']}": r["status"] == "ok" for r in load(when, "conformance")["results"]}
    if not access or not rows:
        sys.exit(f"{when}: the checks did not run")
    return {**access, **rows}
before, after = passing("before"), passing(name)
print(f"{name}: {sum(after.values())} of {len(after)} access and conformance checks pass; "
      f"already failing before the upgrade: {sorted(k for k, ok in before.items() if not ok) or 'none'}")
lost = [f"{k} ({'fails' if k in after else 'is missing'})" for k, ok in sorted(before.items())
        if ok and not after.get(k) and k not in retired]
if lost:
    sys.exit(f"these passed before the upgrade and do not now: {', '.join(lost)}")
PY
}

# connections WHEN: log them for the server, and for this computer to its own
# addresses and to the server's. The server's own rules go in checks.log.
# "unreached" is then the server's addresses, if neither it nor this computer
# could connect to any of them, and otherwise empty. An address that is not
# public is the server's own mistake: GitHub has none, and the server was not
# given one (above).
unreached=""
connections() {
  local box own same="" addresses
  box=$(box_root "python3 -I -c $(printf '%q' "$CONNECTS") 2>&1") || true
  own=$(python3 -I -c "$CONNECTS" 2>&1) || true
  addresses=$(grep -oE '^(([0-9]+\.){3}[0-9]+|[0-9a-f]*:[0-9a-f]*:[0-9a-f:]*) ' <<<"${box//; /$'\n'}" | tr -d '\n') || true
  # shellcheck disable=SC2086  # one argument for each address
  [[ -z $addresses ]] || same=$(python3 -I -c "$CONNECTS" $addresses 2>&1) || true
  unreached=""
  # shellcheck disable=SC2086  # one argument for each address
  if [[ -n $addresses && "$box$same" != *" answers; "* ]] \
    && python3 -I -c 'import ipaddress, sys; sys.exit(not all(ipaddress.ip_address(a).is_global for a in sys.argv[1:]))' $addresses; then unreached=${addresses% }; fi
  log "$1: api.github.com from the server: $box from here: $own from here, to the server's addresses: $same"
  box_root 'date -u; cat /etc/hosts; resolvectl query api.github.com; resolvectl dns; ip route; iptables-save -c; ip6tables-save -c; ss -s' >>"$OUT/checks.log" 2>&1 || true
}

off_main=0
git -C "$REPO" merge-base --is-ancestor "$CAND" "$(git -C "$REPO" rev-parse --verify refs/remotes/origin/main)" || off_main=1
release first "$PREV" 0 || unready "the box did not take the previous release (see release.log)"
[[ $(box_root '/usr/local/sbin/vps-host-apply --plan') == current ]] || unready "the box does not call itself current on ${PREV:0:12}"
state before
compare before >/dev/null || unready "the access or conformance checks did not run on ${PREV:0:12} (see checks.log)"

# --- 3. The upgrade ----------------------------------------------------------------
box_root 'mount -o remount,size=95M /run' || unready "/run could not be made as small as on a 1 GB server"
connections "before the upgrade"
log "moving the server to ${CAND:0:12}"
release next "$CAND" "$off_main" || failed "the previous release's vps-release did not take the candidate or did not make it live (see release.log)"
log "its own verdict before the release exists: $(box_root '/usr/local/sbin/vps-host-apply --status' | head -c 600 || true)"
# The server's own records are judged below, not this exit status.
box_job host-apply "$OUT/host-apply.log" '/usr/local/sbin/vps-host-apply --notes-done; systemctl reset-failed vps-host-apply.service' || true
# shellcheck disable=SC2016  # expands on the box
box_root 'for f in $(ls -t /var/lib/vps-host-apply/logs/*.log | head -2); do echo "== $f"; cat "$f"; done' >"$OUT/plays.log" 2>&1 || true
box_root 'cat /var/lib/vps-access-guard/last.json' >"$OUT/guard.json" 2>/dev/null || true

# --- 4. The server afterwards ---------------------------------------------------------
judge() {  # judge NAME
  local applied
  applied=$(box_root 'cat /var/lib/vps-site-applied' | tr -d '[:space:]') || true
  [[ $applied == "$CAND" ]] || failed "$1: the server recorded ${applied:-nothing} as applied (see host-apply.log and plays.log)"
  [[ $(box_root '/usr/local/sbin/vps-host-apply --plan') == current ]] || failed "$1: the server does not call itself current"
  state "$1"
  compare "$1" 2>&1 | tee -a "$OUT/upgrade-test.log" >&2 || failed "$1: a check that passed before the upgrade fails"
}
judge after
box_root 'systemctl is-active vps-cis-scan.timer vps-host-audit.timer backbar-monitor-collector.timer && ls /var/cache/openscap/*/ssg-ubuntu2404-ds.xml /usr/local/lib/vps-scaffold/docker-bench-security/docker-bench-security.sh' >>"$OUT/checks.log" 2>&1 \
  || failed "the weekly scans or Monitor's collector were not installed (see checks.log)"
guarded() { python3 -I -c 'import json, sys
last = json.load(open(sys.argv[1]))
sys.exit(0 if last["outcome"] == "ok" and not last["alerts"] else 1)' "$OUT/guard.json" || failed "the access guard did not prove access (see guard.json)"; }
guarded

# --- 5. The candidate's own updater -----------------------------------------------------
# Its release checker, on the server, about releases that exist. Status 4 means
# that it could not check, so it is asked again, unless the release is so old
# that GitHub has deleted the record of its run. A checker that still cannot
# check has failed if GitHub answers the same requests from here (answers),
# unless this computer cannot connect to the server's address for GitHub either:
# GitHub has several, and "answers" may use another. Otherwise nothing was tested.
# The checker itself takes no token. This runs it unchanged and adds the token to
# its requests to GitHub's API. urllib does not repeat such a header after a
# redirect. The token arrives on standard input, because the box logs arguments.
WITH_TOKEN='
import runpy, sys, urllib.request
token, plain = sys.stdin.readline().strip(), urllib.request.urlopen
def urlopen(url, *args, **kwargs):
    if token and isinstance(url, str) and url.startswith("https://api.github.com/"):
        url = urllib.request.Request(url)
        url.add_unredirected_header("Authorization", "Bearer " + token)
    return plain(url, *args, **kwargs)
urllib.request.urlopen = urlopen
del sys.argv[0]
runpy.run_path(sys.argv[0], run_name="__main__")
'
ask() { GH_TOKEN=$token gh api "repos/backbar-dev/machine/$1" "${@:2}" 2>>"$OUT/checks.log"; }
# answers COMMIT: does GitHub answer what the checker asks about this release?
answers() {
  local tag id tags runs
  git ls-remote --exit-code https://github.com/backbar-dev/machine.git refs/heads/main >/dev/null 2>>"$OUT/checks.log" || return 1
  tags=$(git -C "$REPO" tag --points-at "$1" --list 'v[0-9]*') || return 1
  for tag in $tags; do ask "releases/tags/$tag" >/dev/null || return 1; done
  runs=$(ask "actions/workflows/release.yml/runs?head_sha=$1&per_page=100" --jq '.workflow_runs[].id') || return 1
  for id in $runs; do ask "actions/runs/$id/jobs?filter=all&per_page=100" >/dev/null || return 1; done
}
# accepts COMMIT PUBLISHED STATUS...: must its checker answer with a STATUS?
accepts() {
  local commit=$1 published=$2 attempt rc said; shift 2
  for attempt in 1 2 3 4 5; do
    rc=0
    said=$(printf '%s\n' "$token" | box_root "python3 -I -B -c $(printf '%q' "$WITH_TOKEN") /opt/deploy/scaffold/scripts/server/machine-release.py verify --git-dir /var/lib/vps-deploy/scaffold.git $commit") || rc=$?
    log "its release checker says of ${commit:0:12} (exit $rc): $said"
    [[ " $* " != *" $rc "* ]] || return 0
    if [[ $rc == 4 && $said == *"GitHub keeps this record for 90 days"* ]] && (( $(date +%s) - published > 89 * 86400 - 3600 )); then return 0; fi
    [[ $rc == 4 ]] || return 1
    connections "attempt $attempt"
    [[ $attempt == 5 ]] || sleep 120
  done
  [[ -z $unreached ]] || unready "neither the server nor this computer could connect to api.github.com at $unreached: $said"
  ! answers "$commit" || failed "the candidate's release checker could not check ${commit:0:12}, although GitHub answers the same requests: $said"
  unready "GitHub did not answer about ${commit:0:12} (see checks.log): $said"
}
# 3 is a release less than 3 days old, which only the last one can be.
[[ $settled == "$PREV" ]] || accepts "$PREV" "$(date +%s)" 0 3 || failed "the candidate's release checker does not accept the last release"
accepts "$settled" "$settled_published" 0 \
  || failed "the candidate's release checker does not accept ${settled:0:12}, a release more than 3 days old"

# --- 6. After a restart ---------------------------------------------------------------
log "restarting the server"
box_reboot || failed "admin could not sign in after a restart"
# Give the units that start after SSH the time a server has before anyone looks.
sleep 60
judge after-restart

# --- 7. An ordinary change afterwards ---------------------------------------------------
log "changing the inventory, for the candidate to judge"
release again "$CAND" "$off_main" || failed "the candidate's vps-release or stack gate refused an ordinary change, or the change did not go live (see release.log)"
plan=$(box_root '/usr/local/sbin/vps-host-apply --plan') || true
[[ $plan == auto ]] || failed "the candidate's vps-host-apply would not apply an inventory change by itself: ${plan:-it gave no plan}"
log "PASS: a server on ${PREV:0:12} moved itself to ${CAND:0:12} with the weekly scans switched on, kept its access and conformance checks after a restart, and would apply a later change by itself"
