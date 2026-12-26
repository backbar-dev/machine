## 2026-12-26 — The checklist names the signing key, and an outage is still alerted

Auto-apply: yes

- The checklist of `bash scripts/setup.sh` names a missing `AUTH_SIGNING_KEY`,
  and an `apps/auth/signing-keys.pub` that is missing or lists no key, with what
  to do about each. A server whose gateway has no signing key therefore shows
  the step for the gateway's keys as not done. Nothing else on it changes.
- `vps-deploy-poll` still sends its alert that the server cannot reach its
  repository when no start of a deploy is left. The alert then says that the
  next daily automatic deploy tries again.
- Once an interrupted deploy has been finished without contact, the commit that
  waits is started again without waiting for the daily deploy. A deploy that
  ended at its own fetch no longer counts as a start.
- A deploy that renames an app with a fixed subnet is refused before anything
  changes, by `server-push check` and by the server's stack gate. The text names
  both apps, the subnet and the line to change. Until now Docker refused the new
  network in the middle of the deploy.
- The stack gate removes a network that an app left behind when a new network
  needs its subnet, no container has it, and the release that a rollback returns
  to does not define it.
- The alert "Auto-reboot disarmed" begins by saying that you need do nothing if
  you forced the restart or the power failed. The guard itself has not changed.
- The host play stops and masks `cloud-init-hotplugd.socket`, and clears the
  failed state of its service, on a server that has them. The hook failed for
  Docker's network interfaces, and systemd then called the server "degraded". A
  network card that you add at the provider later needs a restart, or
  configuration by hand.
- The setup guide and the help of `scripts/new-server` say what the dry run
  checks for a server that you have already rented.

**Operator actions.** None.
