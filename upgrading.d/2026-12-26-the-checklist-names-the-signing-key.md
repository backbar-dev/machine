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
- The setup guide and the help of `scripts/new-server` say what the dry run
  checks for a server that you have already rented.

**Operator actions.** None.
