## 2026-12-06 — "Host play due" is sent only when a person is needed

Auto-apply: yes

`vps-deploy` and the weekly `scaffold-drift-check` used to send "Host play
due" whenever the deployed scaffold was ahead of the applied one, which is
every Renovate scaffold bump, although the server applies most of them
itself that night. Both now ask `vps-host-apply --plan`, which makes the
same decision as the nightly apply (the upgrade notes through
`upgrading-notes.py plan`, the person-gate list, the inventory, the hold and
`host_auto_apply`). They alert only when the answer is not `auto`, and
otherwise write the status sentence to their journal. A checkout server, a
server with `host_auto_apply: false`, a held or failed apply, and a box
without `vps-host-apply` still get the alert. "Host play needs you" and
"Scaffold N commit(s) behind upstream" are unchanged.

**Operator actions.** None.
