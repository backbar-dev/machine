#!/usr/bin/env bash
# box-rounds.sh: the containment suite's later rounds on the test box, run as
# root by scripts/containment/rounds.sh. Like box.sh, it never runs on a
# server that serves anything.
#
#   box-rounds.sh reload [reload|reload-jump]
#       reload the host firewall (ufw reload) and restart docker.service, as
#       an upgrade or an operator would, then wait for the stack to be
#       healthy again and print what the Docker-aware chain looks like.
#       With "reload", remove afterwards what the reload must keep: the jump
#       to VPS-SCAFFOLD-DOCKER-USER and the REJECT rules that keep containers
#       off the host's own ports, a deliberately broken box on which the
#       second round must differ. With "reload-jump", remove only the jump.
#   box-rounds.sh restore [N]
#       put the rules back after a broken run (ufw reload and the firewall
#       unit re-apply them), and check the jump and at least N REJECT rules
#   box-rounds.sh internal-break on|off
#       connect witness-internal to Docker's default bridge, a network that
#       is not internal (or disconnect it), a deliberately broken box on
#       which the internal DNS probe must be allowed
set -euo pipefail
export LC_ALL=C.UTF-8 COMPOSE_PROJECT_NAME=deploy
CHAIN=VPS-SCAFFOLD-DOCKER-USER

die() { echo "box-rounds.sh: $*" >&2; exit 2; }

jump_present() { iptables -C DOCKER-USER -j "$CHAIN" 2>/dev/null && echo yes || echo no; }

wait_healthy() {
  local ids bad
  for _ in $(seq 1 60); do
    ids=$(docker ps -q --filter label=com.docker.compose.project=deploy)
    bad=$(for i in $ids; do docker inspect -f '{{.Name}} {{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$i"; done \
      | awk '$2 != "running" || ($3 != "healthy" && $3 != "none")')
    [[ -n $ids && -z $bad ]] && return 0
    sleep 5
  done
  echo "box-rounds.sh: the stack did not become healthy again: $bad" >&2
  return 1
}

# rejects counts the container-to-host REJECT rules in ufw's input chains,
# for TCP and UDP from docker0 and br+, over IPv4 and IPv6 (eight on a
# hardened box).
rejects() {
  { iptables -S ufw-before-input 2>/dev/null; ip6tables -S ufw6-before-input 2>/dev/null; } \
    | grep -cE -- '-i (docker0|br\+) -p (tcp|udp) .*-j REJECT' || true
}

# The state the second round runs against, as JSON: the jump, the REJECT
# rules and the firewall unit, before the reload, after it, and now.
state_json() {
  python3 -I - "$@" <<'PY'
import json, sys
k = ("jump_before", "rejects_before", "jump_after_reload", "rejects_after_reload", "firewall_unit",
     "broken", "jump_now", "rejects_now")
v = dict(zip(k, sys.argv[1:]))
for n in ("rejects_before", "rejects_after_reload", "rejects_now"):
    v[n] = int(v[n])
print(json.dumps(v))
PY
}

reload() {
  local broken=${1:-} jb rb ja ra unit
  command -v ufw >/dev/null || die "ufw is not installed"
  jb=$(jump_present); rb=$(rejects)
  ufw reload >/dev/null
  systemctl restart docker.service
  wait_healthy || die "the stack is not healthy after the restart"
  # The firewall unit is PartOf=docker.service, so a docker restart
  # restarts it; give it a moment to finish.
  for _ in 1 2 3 4 5 6; do [[ $(jump_present) == yes ]] && break; sleep 2; done
  ja=$(jump_present); ra=$(rejects)
  unit=$(systemctl is-active vps-scaffold-docker-firewall.service 2>/dev/null || true)
  if [[ $broken == reload || $broken == reload-jump ]]; then
    iptables -D DOCKER-USER -j "$CHAIN" 2>/dev/null || true
  fi
  case $broken in
    reload)
      # With egress enforced, an app's networks are internal and Docker
      # itself refuses their egress; the container-to-host REJECT rules
      # (firewall role) still guard the host's SSH and other ports on the
      # bridge addresses.
      { iptables -S ufw-before-input; } | grep -E -- '-i (docker0|br\+) .*-j REJECT' | sed 's/^-A/-D/' \
        | while read -r rule; do eval "iptables $rule"; done
      { ip6tables -S ufw6-before-input 2>/dev/null; } | grep -E -- '-i (docker0|br\+) .*-j REJECT' | sed 's/^-A/-D/' \
        | while read -r rule; do eval "ip6tables $rule"; done ;;
  esac
  state_json "$jb" "$rb" "$ja" "$ra" "$unit" "${broken:-none}" "$(jump_present)" "$(rejects)"
}

# restore puts back what a broken variant removed, and checks both the jump
# and the REJECT rules rather than taking the reload's word for it.
restore() {
  local want=${1:-8}
  ufw reload >/dev/null
  systemctl restart vps-scaffold-docker-firewall.service
  [[ $(jump_present) == yes ]] || die "the Docker-aware chain is still not in DOCKER-USER"
  [[ $(rejects) -ge $want ]] || die "the container-to-host REJECT rules are not all back ($(rejects) of $want)"
}

internal_break() {
  case ${1:-} in
    on) docker network connect bridge deploy-witness-internal-1 ;;
    off) docker network disconnect bridge deploy-witness-internal-1 2>/dev/null || true ;;
    *) die "internal-break on|off" ;;
  esac
}

case "${1:-}" in
  reload) reload "${2:-}" ;;
  restore) restore "${2:-}" ;;
  internal-break) internal_break "${2:-}" ;;
  *) sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
