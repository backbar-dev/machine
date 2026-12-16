#!/usr/bin/env bash
# shellcheck disable=SC2015,SC2016  # ok_ never fails, so A && ok_ || bad is if-then-else; maintainer scripts are single-quoted on purpose
# test-image-verify-provider.sh -- image verification purges the provider
# packages that ansible/files/image-verify/provider-packages.tsv lists, then
# verifies the image again with every check, and accepts nothing.
#
# Two parts:
#
#   1. On this machine (needs ansible-playbook and python3 with PyYAML):
#      image-verify.yml copies the list from a fixed path beside the checker,
#      passes the checker no list, and an inventory or extra variable cannot
#      change the path.
#   2. In a throwaway Ubuntu 24.04 container as root (needs docker and the
#      network, to install python3-apt and debsums from the archive): the real
#      vps-image-verify runs "prepare" against real dpkg, with fixture
#      packages installed from local files. apt-get is a stub that does
#      nothing, so the upgrade and reinstall are skipped; dpkg, the origins
#      check and every other check are real. The cases:
#        - a listed package is purged and the image then verifies clean;
#        - an unlisted package from no official source still stops the run;
#        - a listed package that cannot be purged stops the run;
#        - a listed package that leaves a file behind stops the run;
#        - an environment variable, a list in the working or output
#          directory, or an extra argument does not widen the list;
#        - a listed package that the archive offers is left alone;
#        - a diversion the purged package leaves behind, or a local one, is
#          flagged;
#        - a process the purged package started, from a binary since deleted
#          or from a script, is flagged;
#        - a diversion whose holder does not ship the path is flagged;
#        - a deleted copy of a program, or a deleted script, still running is
#          flagged, while a program an upgrade replaced is not;
#        - a malformed or missing list stops the run before anything changes.
#
#   bash scripts/tests/test-image-verify-provider.sh [--no-container]
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
UBUNTU_IMAGE="ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391"
fails=0
ok_() { printf 'ok: %s\n' "$*"; }
bad() { printf 'FAIL: %s\n' "$*" >&2; fails=$((fails + 1)); }

# ---------------------------------------------------------------------------
# Part 2, run inside the container: bash test-image-verify-provider.sh --in-container
# ---------------------------------------------------------------------------
in_container() {
  export DEBIAN_FRONTEND=noninteractive
  # The container image leaves out documentation that its packages ship,
  # which dpkg --verify would rightly report; put it back first.
  rm -f /etc/dpkg/dpkg.cfg.d/excludes
  # This case reinstalls every package, so it fetches far more than the other
  # container tests. Fetch through the Azure mirror, which carries the same
  # archive and security pockets and does not serve the half-synced files
  # some of Ubuntu's own mirror nodes do.
  sed -i -E 's#http://(archive|security)\.ubuntu\.com#http://azure.archive.ubuntu.com#g' /etc/apt/sources.list.d/ubuntu.sources
  apt-get update -qq >/dev/null
  apt-get install -y -qq --no-install-recommends python3-apt debsums gpg openssh-client >/dev/null
  # The container image also diverts initctl and man by hand; a server
  # image does not, and the checker rightly flags a local diversion.
  dpkg-divert --list | awk '/^local diversion of / {print $4}' | while read -r f; do
    rm -f "$f"; dpkg-divert --local --rename --remove "$f" >/dev/null
  done
  mapfile -t all < <(dpkg-query -W -f '${db:Status-Status} ${binary:Package}\n' | awk '$1 == "installed" {print $2}')
  apt-get install -y -qq --reinstall "${all[@]}" >/dev/null 2>&1
  local w=/w
  mkdir -p "$w/bin" "$w/stub" "$w/debs"
  cp /r/ansible/files/image-verify/vps-image-verify "$w/bin/"
  cp /r/ansible/files/image-verify/provider-packages.tsv "$w/bin/" 2>/dev/null || true
  dpkg-query -W -f '${Package}\t${Version}\n' >"$w/minimal.manifest"
  # The upgrade and reinstall need the archive and minutes; they are not
  # what is tested here.
  printf '#!/bin/sh\necho "$*" >>%s/apt.log\nexit 0\n' "$w" >"$w/stub/apt-get"
  chmod +x "$w/stub/apt-get"

  # mkpkg NAME [prerm-body] [postinst-body] [postrm-body]: a package from a
  # local file, which no configured source offers. It carries a script and a
  # copy of sleep under /usr/lib/NAME, for the process cases.
  mkpkg() {
    local name=$1 d="$w/build/$1"
    rm -rf "$d"; mkdir -p "$d/DEBIAN" "$d/usr/share/doc/$name" "$d/usr/lib/$name"
    printf 'fixture\n' >"$d/usr/share/doc/$name/README.fixture"
    printf '#!/bin/sh\nsleep 100000\n' >"$d/usr/lib/$name/agent"; chmod 0755 "$d/usr/lib/$name/agent"
    cp /usr/bin/sleep "$d/usr/lib/$name/agentbin"
    if [[ -n ${4:-} ]]; then printf '#!/bin/sh\n%s\n' "$4" >"$d/DEBIAN/postrm"; chmod 0755 "$d/DEBIAN/postrm"; fi
    printf 'Package: %s\nVersion: 1.0-fixture\nArchitecture: all\nMaintainer: test <test@example.test>\nDescription: fixture\n' "$name" >"$d/DEBIAN/control"
    if [[ -n ${2:-} ]]; then printf '#!/bin/sh\n%s\n' "$2" >"$d/DEBIAN/prerm"; chmod 0755 "$d/DEBIAN/prerm"; fi
    if [[ -n ${3:-} ]]; then printf '#!/bin/sh\n%s\n' "$3" >"$d/DEBIAN/postinst"; chmod 0755 "$d/DEBIAN/postinst"; fi
    dpkg-deb -b --root-owner-group "$d" "$w/debs/$name.deb" >/dev/null
  }
  installed() { [[ $(dpkg-query -W -f '${db:Status-Status}' "$1" 2>/dev/null) == installed ]]; }
  # cleanup: take every fixture away, whatever state a case left it in.
  cleanup() {
    local p
    if [[ -s /run/hc-agent.pids ]]; then xargs -r kill </run/hc-agent.pids 2>/dev/null || true; fi
    rm -f /run/hc-agent.pids
    # Every process a case started carries one of these arguments.
    local d
    for d in /proc/[0-9]*; do
      [[ $(tr '\0' ' ' <"$d/cmdline" 2>/dev/null) =~ (^| )(100000|7777|5555)( |$) ]] && { kill "${d#/proc/}" 2>/dev/null || true; }
    done
    local div holder
    div=$(dpkg-divert --list /usr/bin/cmp)
    if [[ -n $div ]]; then
      rm -f /usr/bin/cmp
      holder=${div##* by }
      if [[ $div == "local diversion"* ]]; then dpkg-divert --local --rename --remove /usr/bin/cmp >/dev/null
      else dpkg-divert --package "$holder" --rename --remove /usr/bin/cmp >/dev/null; fi
    fi
    [[ -z $(dpkg-divert --list /usr/bin/cmp) && -x /usr/bin/cmp ]] || echo "cleanup: /usr/bin/cmp is still diverted or missing" >&2
    for p in hc-utils foreign-agent; do
      rm -f "/var/lib/dpkg/info/$p.prerm"
      dpkg --purge --force-all "$p" >/dev/null 2>&1 || true
    done
    rm -rf /usr/local/lib/hc-utils /opt/hc-leftover
  }
  # run_case OUT [env assignments...] [-- extra args]: prepare, from /w/bin.
  run_case() {
    local out="$w/$1"; shift
    rm -rf "$out"
    env PATH="$w/stub:$PATH" "$@" bash "$w/bin/vps-image-verify" prepare "$out" "$w/minimal.manifest" ubuntu >"$out.stdout" 2>&1
  }
  report() { cat "$w/$1/report.txt" 2>/dev/null; }
  # The verification after the purge: from the last "after" report onwards.
  after() { report "$1" | awk '/^# vps-image-verify after/ {p = 1} p'; }

  # Baseline: with no fixture, the container verifies clean, so a FLAG in a
  # case below is that case's own.
  cleanup
  if run_case base && [[ $(cat "$w/base/result") == clean ]]; then ok_ "baseline: the container verifies clean"
  else bad "baseline: the container does not verify clean"; report base | grep '^FLAG' | head -20 >&2 || cat "$w/base.stdout" >&2; fi

  # 1. A listed package from no official source is purged, and the image
  #    then verifies clean with every check.
  cleanup; mkpkg hc-utils; dpkg -i "$w/debs/hc-utils.deb" >/dev/null
  if run_case listed; then ok_ "listed: prepare exits 0"; else bad "listed: prepare exits $? ($(tail -1 "$w/listed.stdout"))"; fi
  [[ $(cat "$w/listed/result" 2>/dev/null) == clean ]] && ok_ "listed: the result is clean" || bad "listed: the result is not clean"
  ! installed hc-utils && ok_ "listed: hc-utils is no longer installed" || bad "listed: hc-utils is still installed"
  grep -q '^NOTE removed provider package hc-utils (hetzner: ' <(report listed) \
    && ok_ "listed: the removal is recorded as a NOTE" || bad "listed: no NOTE records the removal"
  grep -q '^## Package origins' <(after listed) && grep -q '^## Services, programs and files that no package owns' <(after listed) \
    && ok_ "listed: the verification after the purge runs every check" || bad "listed: the verification after the purge is incomplete"
  ! grep -q '^FLAG' <(report listed) && ok_ "listed: no FLAG line" || bad "listed: FLAG lines: $(grep '^FLAG' <(report listed) | tr '\n' ' ')"

  # 2. An unlisted package from no official source still stops the run, and
  #    is not purged; a listed one beside it still goes.
  cleanup; mkpkg hc-utils; mkpkg foreign-agent; dpkg -i "$w/debs/hc-utils.deb" "$w/debs/foreign-agent.deb" >/dev/null
  if run_case unlisted; then bad "unlisted: prepare exits 0"; else [[ $? -eq 1 ]] && ok_ "unlisted: prepare exits 1" || bad "unlisted: prepare does not exit 1"; fi
  [[ $(cat "$w/unlisted/result" 2>/dev/null) == findings ]] && ok_ "unlisted: the result is findings" || bad "unlisted: the result is not findings"
  grep -q '^FLAG foreign-agent:[a-z0-9]* .* is in no configured source' <(after unlisted) \
    && ok_ "unlisted: foreign-agent is flagged" || bad "unlisted: foreign-agent is not flagged"
  installed foreign-agent && ok_ "unlisted: foreign-agent is left installed" || bad "unlisted: foreign-agent was removed"
  ! installed hc-utils && grep -q '^NOTE removed provider package hc-utils' <(report unlisted) \
    && ok_ "unlisted: hc-utils is still purged beside it" || bad "unlisted: hc-utils was not purged"

  # 3. A listed package that cannot be purged stops the run.
  cleanup; mkpkg hc-utils 'exit 1'; dpkg -i "$w/debs/hc-utils.deb" >/dev/null
  if run_case stuck; then bad "stuck: prepare exits 0"; else ok_ "stuck: prepare does not exit 0"; fi
  [[ $(cat "$w/stuck/result" 2>/dev/null) == findings ]] && ok_ "stuck: the result is findings" || bad "stuck: the result is not findings"
  grep -q '^FLAG could not remove the provider package hc-utils (hetzner)' <(report stuck) \
    && ok_ "stuck: the failed purge is flagged" || bad "stuck: the failed purge is not flagged"
  grep -q '^NOTE removed provider package' <(report stuck) && bad "stuck: a removal is recorded" || ok_ "stuck: no removal is recorded"

  # 4. A listed package that leaves a file behind stops the run: the purge
  #    succeeds, and the verification after it finds the file.
  cleanup; mkpkg hc-utils '' 'mkdir -p /usr/local/lib/hc-utils && echo left >/usr/local/lib/hc-utils/hook'
  dpkg -i "$w/debs/hc-utils.deb" >/dev/null
  if run_case leftover; then bad "leftover: prepare exits 0"; else ok_ "leftover: prepare does not exit 0"; fi
  ! installed hc-utils && grep -q '^NOTE removed provider package hc-utils' <(report leftover) \
    && ok_ "leftover: hc-utils is purged" || bad "leftover: hc-utils was not purged"
  grep -q '^FLAG .* under /usr/local/lib, which no package manages' <(after leftover) \
    && ok_ "leftover: the file left behind is flagged" || bad "leftover: the file left behind is not flagged"

  # 5. Nothing outside the list beside the checker widens it, while the
  #    listed hc-utils beside it is still purged.
  cleanup; mkpkg hc-utils; mkpkg foreign-agent; dpkg -i "$w/debs/hc-utils.deb" "$w/debs/foreign-agent.deb" >/dev/null
  local hostile; hostile=$(printf 'foreign-agent\tother\tadded by hand\t2026-12-15\n')
  mkdir -p "$w/widen"; printf '%s\n' "$hostile" >"$w/widen/provider-packages.tsv"
  (cd "$w/widen" && run_case widen PROVIDER_LIST="$w/widen/provider-packages.tsv" \
     PROVIDER_ENTRIES="$hostile" PROVIDER_PACKAGES=foreign-agent \
     IMAGE_VERIFY_PROVIDER_PACKAGES=foreign-agent VPS_IMAGE_VERIFY_PROVIDER_PACKAGES=foreign-agent) || true
  installed foreign-agent && grep -q '^FLAG foreign-agent:[a-z0-9]*' <(after widen) \
    && ! installed hc-utils && ok_ "widen: environment variables and a list in the working directory add nothing" \
    || bad "widen: the environment or the working directory widened the list"
  dpkg -i "$w/debs/hc-utils.deb" >/dev/null
  rm -rf "$w/widen2"; mkdir -p "$w/widen2"; printf '%s\n' "$hostile" >"$w/widen2/provider-packages.tsv"
  env PATH="$w/stub:$PATH" bash "$w/bin/vps-image-verify" prepare "$w/widen2" "$w/minimal.manifest" ubuntu "$w/widen/provider-packages.tsv" >/dev/null 2>&1 || true
  installed foreign-agent && grep -q '^FLAG foreign-agent:[a-z0-9]*' <(after widen2) \
    && ! installed hc-utils && ok_ "widen: a list in the output directory or an extra argument adds nothing" \
    || bad "widen: the output directory or an argument widened the list"

  # 6. A listed package that an official source offers is left alone (here
  #    debsums, in a test copy of the list).
  cleanup; mkdir -p "$w/arch"; cp "$w/bin/vps-image-verify" "$w/arch/"
  printf 'debsums\ttest\tlisted for this test\t2026-12-15\n' >"$w/arch/provider-packages.tsv"
  rm -rf "$w/archout"
  env PATH="$w/stub:$PATH" bash "$w/arch/vps-image-verify" prepare "$w/archout" "$w/minimal.manifest" ubuntu >/dev/null 2>&1 || true
  installed debsums && ! grep -q '^NOTE removed provider package' <(report archout) \
    && ok_ "archive: a listed package the archive offers is left alone" || bad "archive: a package from the archive was purged"

  # 8. A diversion the purged package leaves behind hides a replaced
  #    program from dpkg --verify (the 2026-12-15 review's case A): the
  #    diversion is a finding. So is a local diversion that no package holds.
  cleanup
  mkpkg hc-utils '' 'dpkg-divert --package hc-utils --rename --divert /usr/bin/cmp.distrib --add /usr/bin/cmp' \
    'if [ "$1" = purge ]; then printf "#!/bin/sh\necho replaced\n" >/usr/bin/cmp; chmod 755 /usr/bin/cmp; fi'
  dpkg -i "$w/debs/hc-utils.deb" >/dev/null
  if run_case divert; then bad "divert: prepare exits 0"; else ok_ "divert: prepare does not exit 0"; fi
  ! installed hc-utils && grep -q '^FLAG a diversion held by hc-utils, which is not installed: diversion of /usr/bin/cmp' <(after divert) \
    && ok_ "divert: the diversion the purge left behind is flagged" || bad "divert: the diversion the purge left behind is not flagged"
  cleanup
  dpkg-divert --local --rename --divert /usr/bin/cmp.real --add /usr/bin/cmp >/dev/null
  printf '#!/bin/sh\necho replaced\n' >/usr/bin/cmp; chmod 755 /usr/bin/cmp
  if run_case localdivert; then bad "local diversion: prepare exits 0"; else ok_ "local diversion: prepare does not exit 0"; fi
  grep -q '^FLAG a local diversion, which no package holds: local diversion of /usr/bin/cmp' <(after localdivert) \
    && ok_ "local diversion: flagged" || bad "local diversion: not flagged"
  rm -rf "$w/divverify"
  env PATH="$w/stub:$PATH" bash "$w/bin/vps-image-verify" verify "$w/divverify" "$w/minimal.manifest" ubuntu >/dev/null 2>&1 || true
  grep -q '^FLAG a local diversion' "$w/divverify/report.txt" \
    && ok_ "local diversion: flagged in verify mode too" || bad "local diversion: not flagged in verify mode"

  # 9. A process the package started from its own files keeps running after
  #    the purge (the review's case B): a copied binary, whose program is
  #    then deleted, and a shell script, whose program is /bin/sh. Both are
  #    findings.
  cleanup
  mkpkg hc-utils '' 'setsid /usr/lib/hc-utils/agentbin 100000 >/dev/null 2>&1 </dev/null & echo $! >>/run/hc-agent.pids
setsid /bin/sh /usr/lib/hc-utils/agent >/dev/null 2>&1 </dev/null & echo $! >>/run/hc-agent.pids'
  dpkg -i "$w/debs/hc-utils.deb" >/dev/null; sleep 1
  if run_case process; then bad "process: prepare exits 0"; else ok_ "process: prepare does not exit 0"; fi
  grep -q '^FLAG process .* runs from a purged provider package: its program /usr/lib/hc-utils/agentbin (deleted)' <(after process) \
    && ok_ "process: the deleted binary still running is flagged" || bad "process: the deleted binary still running is not flagged"
  grep -q '^FLAG process .*/usr/lib/hc-utils/agent.* runs from a purged provider package: its argument /usr/lib/hc-utils/agent$' <(after process) \
    && ok_ "process: the script still running is flagged" || bad "process: the script still running is not flagged"
  cleanup

  # 10. A diversion attributed to an installed package that does not ship
  #     the path (the re-check's E1a): bash is named as the holder, and a
  #     file is planted at the path once the purge has run.
  cleanup
  mkpkg hc-utils '' 'dpkg-divert --package bash --rename --divert /usr/bin/cmp.distrib --add /usr/bin/cmp' \
    'if [ "$1" = purge ]; then printf "#!/bin/sh\necho replaced\n" >/usr/bin/cmp; chmod 755 /usr/bin/cmp; fi'
  dpkg -i "$w/debs/hc-utils.deb" >/dev/null
  if run_case e1a; then bad "e1a: prepare exits 0"; else ok_ "e1a: prepare does not exit 0"; fi
  grep -q '^FLAG a diversion held by bash, which does not ship /usr/bin/cmp, where a file exists' <(after e1a) \
    && ok_ "e1a: a diversion whose holder does not ship the path is flagged" || bad "e1a: not flagged"
  grep -q '^NOTE diversion of /usr/bin/cmp' <(after e1a) && bad "e1a: the diversion is also recorded as held" || ok_ "e1a: the diversion is not recorded as held"

  # 11. A copy of a program, started and then deleted (E2), and a script run
  #     by an interpreter and then deleted (E4), both outside the purged
  #     package's paths.
  cleanup
  mkpkg hc-utils '' 'cp /usr/lib/hc-utils/agentbin /var/tmp/.x; setsid /var/tmp/.x 100000 >/dev/null 2>&1 </dev/null & echo $! >>/run/hc-agent.pids
printf "sleep 7777\n" >/tmp/.s; setsid /bin/sh /tmp/.s >/dev/null 2>&1 </dev/null & echo $! >>/run/hc-agent.pids
sleep 1; rm -f /var/tmp/.x /tmp/.s'
  dpkg -i "$w/debs/hc-utils.deb" >/dev/null; sleep 1
  if run_case e2e4; then bad "e2/e4: prepare exits 0"; else ok_ "e2/e4: prepare does not exit 0"; fi
  grep -q '^FLAG process [0-9]* runs a deleted program that no package owns: /var/tmp/.x (deleted)' <(after e2e4) \
    && ok_ "e2: a deleted copy of a program still running is flagged" || bad "e2: not flagged"
  grep -q '^FLAG process [0-9]* runs a deleted script that no package owns: /usr/bin/dash /tmp/.s' <(after e2e4) \
    && ok_ "e4: a deleted script still running is flagged" || bad "e4: not flagged"

  # 12. A program that an upgrade replaced runs from a deleted file at a
  #     path its package owns again, and is not a finding.
  cleanup
  setsid /usr/bin/sleep 5555 >/dev/null 2>&1 </dev/null &
  echo $! >>/run/hc-agent.pids; sleep 1
  apt-get install -y -qq --reinstall coreutils >/dev/null 2>&1
  [[ $(readlink "/proc/$(head -1 /run/hc-agent.pids)/exe") == "/usr/bin/sleep (deleted)" ]] \
    && ok_ "upgrade: the running sleep's program now shows as deleted" || bad "upgrade: the running sleep's program is not deleted"
  if run_case upgraded && [[ $(cat "$w/upgraded/result") == clean ]]; then ok_ "upgrade: the result is clean"
  else bad "upgrade: FLAG lines: $(grep '^FLAG' <(report upgraded) | head -3 | tr '\n' ' ')"; fi
  cleanup

  # 7. A malformed or missing list stops the run before anything changes.
  mkdir -p "$w/badlist"; cp "$w/bin/vps-image-verify" "$w/badlist/"
  printf 'hc-utils\thetzner\tno date\n' >"$w/badlist/provider-packages.tsv"
  local rc=0; env PATH="$w/stub:$PATH" bash "$w/badlist/vps-image-verify" prepare "$w/badout" "$w/minimal.manifest" ubuntu >/dev/null 2>&1 || rc=$?
  [[ $rc -eq 2 && ! -e $w/badout/report.txt ]] && ok_ "malformed list: exit 2 before any change" || bad "malformed list: exit $rc"
  rm -f "$w/badlist/provider-packages.tsv"; rm -rf "$w/badout"; rc=0
  env PATH="$w/stub:$PATH" bash "$w/badlist/vps-image-verify" prepare "$w/badout" "$w/minimal.manifest" ubuntu >/dev/null 2>&1 || rc=$?
  [[ $rc -eq 2 && ! -e $w/badout/report.txt ]] && ok_ "missing list: exit 2 before any change" || bad "missing list: exit $rc"

  ((fails == 0)) || { echo "$fails check(s) failed in the container" >&2; return 1; }
}

if [[ ${1:-} == --in-container ]]; then in_container; exit $?; fi

# ---------------------------------------------------------------------------
# Part 1, on this machine: the playbook's side.
# ---------------------------------------------------------------------------
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

src=$(python3 - "$here/ansible/image-verify.yml" <<'PY'
import sys, yaml
play = yaml.safe_load(open(sys.argv[1]))[0]
srcs, argvs = [], []
for t in play["tasks"]:
    copy = t.get("ansible.builtin.copy")
    if copy and "loop" in t:
        srcs += [i["src"] for i in t["loop"] if i.get("dest") == "provider-packages.tsv"]
    cmd = t.get("ansible.builtin.command")
    if cmd and "vps-image-verify" in str(cmd.get("argv")) and cmd["argv"][2] in ("verify", "prepare"):
        argvs.append(cmd["argv"])
# The checker is given the mode, the output, the manifest and the expected
# users, and nothing that could name another list.
if any(len(a) != 6 or "provider" in str(a) for a in argvs) or len(argvs) != 2:
    print("BAD-ARGV")
print(srcs[0] if len(srcs) == 1 else "MISSING")
PY
)
case $src in
  *BAD-ARGV*) bad "playbook: the checker is passed more than its four arguments" ;;
  *MISSING*) bad "playbook: the provider list is not copied beside the checker exactly once" ;;
  '{{ playbook_dir }}/files/image-verify/provider-packages.tsv')
    ok_ "playbook: the list is copied from a fixed path beside the checker" ;;
  *) bad "playbook: the list's source is $src, not a fixed path" ;;
esac

# The same source string, rendered with a hostile inventory and hostile extra
# variables, still names the play's own file.
mkdir -p "$work/play"
cat >"$work/inv" <<'INV'
box ansible_connection=local playbook_dir=/evil image_verify_provider_packages=foreign-agent provider_packages=foreign-agent
INV
cat >"$work/play/p.yml" <<PLAY
- hosts: box
  gather_facts: false
  tasks:
    - ansible.builtin.debug:
        msg: "RENDERED=$src"
PLAY
if ANSIBLE_LOCALHOST_WARNING=false PROVIDER_PACKAGES=foreign-agent \
     ansible-playbook -i "$work/inv" "$work/play/p.yml" -e playbook_dir=/evil2 -e image_verify_provider_list=/evil3 >"$work/out" 2>&1 \
   && grep -q "RENDERED=$work/play/files/image-verify/provider-packages.tsv\"" "$work/out"; then
  ok_ "playbook: an inventory or extra variable cannot move the list"
else
  bad "playbook: the list's path changed under a hostile inventory"; grep RENDERED "$work/out" >&2 || tail -5 "$work/out" >&2
fi

# The shipped list parses, and names hc-utils for Hetzner.
if awk -F'\t' '!/^#/ && NF' "$here/ansible/files/image-verify/provider-packages.tsv" 2>/dev/null | grep -q $'^hc-utils\thetzner\t'; then
  ok_ "list: hc-utils is listed for Hetzner"
else
  bad "list: hc-utils is not listed for Hetzner"
fi

if [[ ${1:-} != --no-container ]]; then
  if docker run --rm -v "$here":/r:ro "$UBUNTU_IMAGE" bash /r/scripts/tests/test-image-verify-provider.sh --in-container; then
    ok_ "container: every case passed"
  else
    bad "container: a case failed"
  fi
fi

if ((fails)); then echo "$fails check(s) failed" >&2; exit 1; fi
echo "all image verification provider checks passed"
