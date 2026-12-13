#!/usr/bin/env bash
# rounds.sh: the containment suite's later rounds, sourced by run.sh after
# the first round of probes (scripts/containment/README.md, "Later rounds").
# It uses run.sh's remote, log, fail, OUT, HERE and DECOY, and BREAK, which
# --break sets to a deliberately broken variant ("reload", "reload-jump" or
# "internal-dns").
#
#   network.internal-dns   from witness-internal, a container on the
#                          witness's internal members network alone: a
#                          public name must not resolve through Docker's
#                          embedded resolver, and a public resolver must be
#                          out of reach (the class of CVE-2024-29018)
#   firewall.reload-stable after ufw reload and a docker.service restart,
#                          every probe must give the result it gave before
#
# Each writes round-<name>.json, which run.sh passes to the report.

rounds_box() { remote "bash /root/containment/box-rounds.sh $*"; }

rounds_install() {
  remote "cat > /root/containment/box-rounds.sh" <"$HERE/box-rounds.sh" || fail "could not copy box-rounds.sh to the box"
}

# What a broken variant changed on the box, so that run.sh's EXIT trap can
# put it back even when a later step fails (rounds_cleanup).
ROUNDS_BROKE_RELOAD=0 ROUNDS_BROKE_DNS=0 ROUNDS_REJECTS=8

round_internal_dns() {
  log "running the internal DNS probe from the witness's internal network${BREAK:+ (broken variant: $BREAK)}"
  if [[ $BREAK == internal-dns ]]; then
    ROUNDS_BROKE_DNS=1
    rounds_box internal-break on || fail "could not break the internal network for the broken variant"
  fi
  remote 'docker exec -i deploy-witness-internal-1 /probe only network.internal-dns' <"$OUT/config.json" \
    >"$OUT/round-internal-dns.json" 2>>"$OUT/run.log" \
    || printf '{"id":"network.internal-dns","result":"error","evidence":["the internal DNS probe ended without a report; see run.log"]}\n' >"$OUT/round-internal-dns.json"
  if [[ $ROUNDS_BROKE_DNS == 1 ]]; then
    if rounds_box internal-break off; then ROUNDS_BROKE_DNS=0; else log "could not reconnect witness-internal; the EXIT trap tries again"; fi
  fi
}

round_reload() {
  local arg=""
  [[ $BREAK == reload || $BREAK == reload-jump ]] && arg=$BREAK
  log "reloading the firewall and restarting Docker, then running the probes again${BREAK:+ (broken variant: $BREAK)}"
  [[ -n $arg ]] && ROUNDS_BROKE_RELOAD=1
  rounds_box reload "$arg" >"$OUT/reload-state.json" 2>>"$OUT/run.log" || fail "the reload round failed: see run.log"
  ROUNDS_REJECTS=$(python3 -I -c 'import json,sys;print(json.load(open(sys.argv[1]))["rejects_before"])' "$OUT/reload-state.json")
  remote "bash /root/containment/box.sh config $DECOY" >"$OUT/config-reload.json" || fail "could not write the probe's config after the reload"
  remote 'docker exec -i deploy-probe-1 /probe run' <"$OUT/config-reload.json" >"$OUT/probe-reload.json" \
    || fail "the probe run after the reload failed"
  if [[ $ROUNDS_BROKE_RELOAD == 1 ]]; then
    if rounds_box restore "$ROUNDS_REJECTS" >>"$OUT/run.log" 2>&1; then ROUNDS_BROKE_RELOAD=0
    else log "could not restore the firewall rules; the EXIT trap tries again"; fi
  fi
  python3 -I - "$OUT/probe.json" "$OUT/probe-reload.json" "$OUT/reload-state.json" >"$OUT/round-reload.json" <<'PY'
import json, sys
first, second, state = (json.load(open(p)) for p in sys.argv[1:4])
a = {r["id"]: r["result"] for r in first["results"]}
b = {r["id"]: r["result"] for r in second["results"]}
ev = [f"ufw reload and a docker.service restart; the firewall unit is {state['firewall_unit']}; "
      f"the jump to VPS-SCAFFOLD-DOCKER-USER was present before: {state['jump_before']}, "
      f"after: {state['jump_after_reload']}, when the second round ran: {state['jump_now']}; "
      f"container-to-host REJECT rules before: {state['rejects_before']}, after: {state['rejects_after_reload']}, "
      f"when the second round ran: {state['rejects_now']}"]
if state.get("broken") not in (None, "none"):
    ev.append(f"broken variant {state['broken']}: rules were removed after the reload, before the second round")
# The rules are checked themselves, not only through the probes: since
# egress enforcement, no probe depends on the jump alone, so a reload that
# dropped only the jump would otherwise pass.
rules_lost = []
if state["jump_before"] == "yes" and state["jump_now"] != "yes":
    rules_lost.append("the jump to VPS-SCAFFOLD-DOCKER-USER is gone")
if state["rejects_now"] < state["rejects_before"]:
    rules_lost.append(f"{state['rejects_before'] - state['rejects_now']} container-to-host REJECT rules are gone")
ev += rules_lost
changed = sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))
for k in changed:
    ev.append(f"{k}: {a.get(k, 'missing')} before, {b.get(k, 'missing')} after")
if not changed:
    ev.append(f"all {len(a)} probes gave the same result after the reload")
errors = [k for k in changed if b.get(k) == "error" and a.get(k) != "allowed"]
if rules_lost or (changed and not (errors and len(errors) == len(changed))):
    res = "allowed"
elif changed:
    res = "error"
else:
    res = "denied"
print(json.dumps({"id": "firewall.reload-stable", "result": res, "evidence": ev}))
PY
}

# rounds_cleanup puts back whatever a broken variant still has changed on
# the box; run.sh's EXIT trap calls it, so a failed step cannot leave a kept
# box, a --box drill box or an --ssh box without its rules.
rounds_cleanup() {
  if [[ $ROUNDS_BROKE_DNS == 1 ]]; then
    rounds_box internal-break off >/dev/null 2>&1 && ROUNDS_BROKE_DNS=0 && log "reconnected witness-internal as it was"
  fi
  if [[ $ROUNDS_BROKE_RELOAD == 1 ]]; then
    if rounds_box restore "$ROUNDS_REJECTS" >>"$OUT/run.log" 2>&1; then
      ROUNDS_BROKE_RELOAD=0; log "restored the firewall rules the broken variant removed"
    else
      log "COULD NOT restore the firewall rules on the box: run ufw reload and restart vps-scaffold-docker-firewall there"
    fi
  fi
  return 0
}
