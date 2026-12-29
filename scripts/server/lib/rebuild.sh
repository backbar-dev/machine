#!/usr/bin/env bash
# Sent on stdin by restore.sh. Root holds /run/vps-rebuild.lock for each
# transition. The backup tool and vps-deploy also take their usual locks.
set -euo pipefail
action=$1 branch=$2 force=$3
shift 3
# flock has just made this file on a server that no play has reached yet. Lock
# files belong to root and can be opened only by root (common role).
if [[ $EUID -eq 0 ]]; then
  lock=/run/vps-rebuild.lock
  [[ -f "$lock" && ! -L "$lock" ]] || { echo "$lock is not a regular file, so it cannot be used as a lock." >&2; exit 1; }
  chown root:root "$lock"
  chmod 0600 "$lock"
fi
cfg=/etc/vps-scaffold
state=/var/lib/vps-deploy
record=$state/restore-data-done
prepared=$state/restore-release
marker=$cfg/restore-isolated
phase=pending
if [[ -e "$record" ]]; then
  read -r phase saved_branch < "$record"
  test "$saved_branch" = "$branch"
fi
case "$phase" in
  pending|replacing|loaded|restored) ;;
  activating|open|live) [[ "$branch" == main && "$force" == 0 ]] || exit 1 ;;
  *) exit 1 ;;
esac

# Never take a missing or unreadable marker on a deployed host for permission
# to start over. A resumed activation may already have restarted the services.
deployed=false
if [[ -e "$state/last-deployed" || -L /opt/deploy || -L "$prepared" ]]; then deployed=true; fi
if "$deployed" || [[ -e "$cfg/release.env" || -e "$marker" || "$phase" != pending || "$action" != status ]]; then
  [[ "$(grep ^BRANCH= "$cfg/release.env")" == "BRANCH=$branch" ]] || exit 1
  if [[ "$branch" == main ]]; then
    test ! -e "$cfg/drill-box"
  else
    [[ "$branch" =~ ^drill/[A-Za-z0-9._-]+$ ]] || exit 1
    test -f "$cfg/drill-box"
  fi
fi

record_phase() {
  local file
  file="$(mktemp "$state/.restore.XXXXXXXX")"
  printf '%s %s\n' "$1" "$branch" > "$file"
  mv -f "$file" "$record"
}

# tell TITLE TEXT TAG: an alert from the server, for a person whose terminal
# is closed or has lost the connection. It never stops a rebuild.
tell() { ! command -v vps-notify >/dev/null || vps-notify "$1" "$2" high "$3" </dev/null || true; }

# An active unit cannot prove that a later change left the jumps and
# egress drops in place. Check one filter-table snapshot per family.
check_rules() {
  local rules
  rules="$("$1" -t filter)" || exit 1
  grep -qxF '*filter' <<<"$rules" || exit 1
  grep -q '^:FORWARD ' <<<"$rules" || exit 1
  grep -qx COMMIT <<<"$rules" || exit 1
  # Docker only installs the second hook when it uses IPv6 filtering.
  if [[ "$1" == ip6tables-save ]] && ! grep -q DOCKER <<<"$rules"; then
    grep -qx 0 /proc/sys/net/ipv6/conf/all/forwarding || exit 1
    return 0
  fi
  awk '
    /^-A FORWARD / && !forward++ && $0!="-A FORWARD -j DOCKER-USER" {exit 1}
    /^-A DOCKER-USER / && !jump++ && $0!="-A DOCKER-USER -j VPS-SCAFFOLD-DOCKER-USER" {exit 1}
    sub(/^-A VPS-SCAFFOLD-DOCKER-USER /,"") {
      if (last) exit 1
      if ($0=="-j DROP") {last=1; next}
      if ($0=="-i docker0 -j DROP") bridge=1
      if ($0=="-i br+ -j DROP") custom=1
      if (/ -j DROP$/) next
      if ($0=="-i docker0 -o docker0 -j RETURN" || $0=="-i br+ -o br+ -j RETURN") next
      if (/^-m conntrack --ctstate (RELATED,ESTABLISHED|ESTABLISHED,RELATED) -j RETURN$/) next
      if (bridge && custom && /^-p (tcp|udp) -m conntrack --ctorigdstport [0-9]+ -j RETURN$/) next
      exit 1
    }
    END {if (!forward || !jump || !bridge || !custom || !last) exit 1}
  ' <<<"$rules" || exit 1
}

check_isolation() {
  local unit settings
  [[ "$(grep ^DEPLOY_VERIFY_EXTERNAL= "$cfg/release.env")" == DEPLOY_VERIFY_EXTERNAL=0 ]] || exit 1
  test -f "$cfg/backup-timers-off"
  test ! -e "$cfg/deploy-trigger.env"
  grep -Fxq HOST_APPLY_ENABLED=false "$cfg/host-apply.env"
  for unit in backup.timer backup-verify.timer restore-drill.timer vps-deadman.timer \
              vps-heartbeat.timer log-export.timer deploy-trigger.service auto-deploy.timer vps-deploy-poll.timer; do
    settings="$(systemctl show -p ActiveState -p UnitFileState -p LoadState "$unit")"
    grep -qx ActiveState=inactive <<<"$settings"
    grep -Eqx 'LoadState=not-found|UnitFileState=(disabled|masked)' <<<"$settings"
  done
  grep -q '^# Container egress is BLOCKED' /usr/local/sbin/vps-scaffold-docker-firewall
  systemctl is-active --quiet vps-scaffold-docker-firewall.service
  check_rules iptables-save
  if command -v ip6tables-save >/dev/null; then check_rules ip6tables-save; else test ! -e /proc/net/if_inet6; fi
}

case "$phase" in
  open|live) "$deployed"; test ! -e "$marker" ;;
  activating) "$deployed" ;;
  *)
    if "$deployed" || [[ "$phase" != pending || -e "$marker" ]]; then
      test -f "$marker"
      check_isolation
    elif [[ "$action" == prepare ]]; then
      check_isolation
      install -m 0600 /dev/null "$marker"
    else
      test "$action" = status
    fi ;;
esac

case "$action" in
  status) printf '%s\n' "$phase" ;;
  prepare)
    [[ "$phase" == pending || "$phase" == loaded || "$phase" == restored || "$phase" == replacing ]] || exit 1
    if "$deployed"; then echo deployed; else echo new; fi ;;
  deploy)
    [[ "$phase" == pending || ( "$force" == 1 && ( "$phase" == loaded || "$phase" == restored || "$phase" == replacing ) ) ]] || exit 1
    # Preparation may select a new release. A forced retry must restore the
    # new release's data before it can resume startup.
    if [[ "$phase" == loaded ]]; then record_phase replacing; fi
    vps-deploy --prepare-restore </dev/null
    check_isolation ;;
  restore)
    test -L "$prepared"
    if [[ "$phase" != pending ]]; then
      [[ "$force" == 1 && ( "$phase" == loaded || "$phase" == restored || "$phase" == replacing ) ]] || exit 1
      record_phase replacing
    fi
    # 93: the data is restored, and a gateway's record of removals has a gap
    # that a person has to accept (EXIT_RECORD_GAP there, which has sent the
    # alert). Restoring again would not fill it.
    # 94: the data is restored, apart from a database that a person has to put
    # in place (EXIT_BY_HAND there).
    result=0
    RESTORE_DEPLOY_DIR="$prepared" RESTORE_NO_CONFIRM=true RESTORE_START_DATABASES=true \
      /opt/backup/restore.sh "$@" </dev/null || result=$?
    [[ "$result" == 0 || "$result" == 93 || "$result" == 94 ]] || exit "$result"
    record_phase loaded
    [[ "$result" != 94 ]] || echo "WARNING: the data is restored, apart from a database that a person has to put in place. The warnings above name it and say what to do. The rebuild carries on." >&2
    [[ "$result" != 93 ]] || echo "WARNING: the data is restored, and the sign-in gateway's record of removals has a gap. The alert says how to accept the gap. The rebuild carries on." >&2 ;;
  start)
    test -L "$prepared"
    test "$phase" = loaded
    vps-deploy </dev/null
    check_isolation
    record_phase restored ;;
  cutover)
    "$deployed"
    [[ "$branch" == main && ( "$phase" == restored || "$phase" == activating ) ]] || exit 1
    record_phase activating ;;
  finish)
    "$deployed"
    test "$phase" = activating
    # Caddy cannot obtain a public certificate while the containers may not
    # call outside services (ansible/rebuild-open.yml ends that).
    if grep -q '^# Container egress is BLOCKED' /usr/local/sbin/vps-scaffold-docker-firewall; then
      echo "The containers may not call outside services yet, so the sites are not opened." >&2
      exit 1
    fi
    rm -f "$marker"
    vps-deploy </dev/null
    record_phase open
    tell "The sites are open, and backups are not running yet" \
      "The rebuilt server is open to the public. Backups, automatic updates and the other alerts start with the site play that scripts/restore.sh runs next, which can take most of an hour. If no second message says that they run, repeat the same scripts/restore.sh --real command." warning ;;
  settle)
    # The sites are open, and the site play has started the scheduled jobs.
    "$deployed"
    test "$phase" = open
    record_phase live
    tell "The rebuilt server is backed up again" "The site play has finished, so backups, automatic updates and alerts run again." white_check_mark ;;
  *) exit 1 ;;
esac
