#!/usr/bin/env bash
# Sent on stdin by restore.sh. Root holds /run/vps-rebuild.lock for each
# transition. The backup tool and vps-deploy also take their usual locks.
set -euo pipefail
action=$1 branch=$2 force=$3
shift 3
cfg=/etc/vps-scaffold
state=/var/lib/vps-deploy
record=$state/restore-data-done
marker=$cfg/restore-isolated
phase=pending
if [[ -e "$record" ]]; then
  read -r phase saved_branch < "$record"
  test "$saved_branch" = "$branch"
fi
case "$phase" in
  pending|replacing|restored) ;;
  activating|live) [[ "$branch" == main && "$force" == 0 ]] ;;
  *) exit 1 ;;
esac

# Never take a missing or unreadable marker on a deployed host for permission
# to start over. A resumed activation may already have restarted the services.
deployed=false
if [[ -e "$state/last-deployed" || -L /opt/deploy ]]; then deployed=true; fi
if "$deployed" || [[ -e "$cfg/release.env" || -e "$marker" || "$phase" != pending || "$action" != status ]]; then
  [[ "$(grep ^BRANCH= "$cfg/release.env")" == "BRANCH=$branch" ]]
  if [[ "$branch" == main ]]; then
    test ! -e "$cfg/drill-box"
  else
    [[ "$branch" =~ ^drill/[A-Za-z0-9._-]+$ ]]
    test -f "$cfg/drill-box"
  fi
fi

record_phase() {
  local file
  file="$(mktemp "$state/.restore.XXXXXXXX")"
  printf '%s %s\n' "$1" "$branch" > "$file"
  mv -f "$file" "$record"
}

# Only established returns and traffic on the same bridge may precede
# the bridge drops. Port openings for incoming traffic must follow them.
check_rules() {
  local rules
  rules="$("$1" -S)"
  if [[ "$1" == ip6tables ]] && ! grep -qx -- '-N DOCKER-USER' <<<"$rules"; then return 0; fi
  awk '
    $1=="-A" && $2=="FORWARD" && !forward++ {
      if ($0!="-A FORWARD -j DOCKER-USER") bad=1
    }
    $1=="-A" && $2=="DOCKER-USER" && !jump++ {
      if ($0!="-A DOCKER-USER -j VPS-SCAFFOLD-DOCKER-USER") bad=1
    }
    $1=="-A" && $2=="VPS-SCAFFOLD-DOCKER-USER" {
      if (last) bad=1
      if ($0=="-A VPS-SCAFFOLD-DOCKER-USER -j DROP") {last=1; next}
      if ($3=="-i" && $5=="-j" && $6=="DROP" && NF==6) {drop[$4]=1; next}
      if ($NF=="DROP") next
      if ($3=="-i" && $5=="-o" && $4==$6 && ($4=="docker0" || $4=="br+") && $7=="-j" && $8=="RETURN" && NF==8) next
      if ($3=="-m" && $4=="conntrack" && $5=="--ctstate" && $6~/^(RELATED,ESTABLISHED|ESTABLISHED,RELATED)$/ && $7=="-j" && $8=="RETURN" && NF==8) next
      if (drop["docker0"] && drop["br+"] && $0~/ --ctorigdstport [0-9]+ -j RETURN$/) next
      bad=1
    }
    END {exit bad || !forward || !jump || !drop["docker0"] || !drop["br+"] || !last}
  ' <<<"$rules"
}

check_isolation() {
  local unit settings
  [[ "$(grep ^DEPLOY_VERIFY_EXTERNAL= "$cfg/release.env")" == DEPLOY_VERIFY_EXTERNAL=0 ]]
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
  check_rules iptables
  if command -v ip6tables >/dev/null; then check_rules ip6tables; else test ! -e /proc/net/if_inet6; fi
}

case "$phase" in
  live) "$deployed"; test ! -e "$marker" ;;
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
    [[ "$phase" == pending || "$phase" == restored || "$phase" == replacing ]]
    if "$deployed"; then echo deployed; else echo new; fi ;;
  deploy)
    [[ "$phase" == pending || ( "$force" == 1 && ( "$phase" == restored || "$phase" == replacing ) ) ]]
    vps-deploy </dev/null
    check_isolation ;;
  restore)
    "$deployed"
    if [[ "$phase" != pending ]]; then
      [[ "$force" == 1 && ( "$phase" == restored || "$phase" == replacing ) ]]
      record_phase replacing
    fi
    RESTORE_NO_CONFIRM=true /opt/backup/restore.sh "$@" </dev/null
    record_phase restored ;;
  cutover)
    "$deployed"
    [[ "$branch" == main && ( "$phase" == restored || "$phase" == activating ) ]]
    record_phase activating ;;
  finish)
    "$deployed"
    test "$phase" = activating
    rm -f "$marker"
    vps-deploy </dev/null
    record_phase live ;;
  *) exit 1 ;;
esac
