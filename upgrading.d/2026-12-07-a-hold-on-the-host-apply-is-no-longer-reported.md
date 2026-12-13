## 2026-12-07 — A hold on the host apply is no longer reported back as a need for a person

Auto-apply: yes

While `/etc/vps/host-auto-apply.hold` was in place, a deploy that moved the
scaffold sent "Host play due", and on a server deploying from a checkout
`vps-host-apply` asked for a person before it looked at the hold. The hold and
`host_auto_apply` are now checked first, so `vps-host-apply --plan` says
`held` and no "needs you" or "Host play due" alert is sent while the hold
stands. A hold that has stood for two weeks is reminded weekly by
`scaffold-drift-check` ("Host apply on hold for N days"), with the command
that lifts it, so a forgotten hold does not stop the host layer for good.
Nothing changes on a server without a hold.
