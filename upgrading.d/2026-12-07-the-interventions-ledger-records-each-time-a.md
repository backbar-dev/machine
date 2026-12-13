## 2026-12-07 — The interventions ledger records each time a person acts on a server

Auto-apply: yes

The notify role installs `vps-intervention`, which appends one JSON line to
`/var/lib/vps-notify/interventions.jsonl` (root, 0640) each time a person
acts in place of the automation: `vps-host-apply --notes-done` or `--retry`,
a hold placed on the host apply, a deploy or rollback run by hand, a site
play, a forced release of the site-play lock, and an unclean stop that left
no crash record (a reset from the panel or by the host, noted by the panic
guard and recorded by the new `vps-intervention-boot.service` once
systemd-pstore has run). `vps-intervention summary` prints the counts for
Monitor's collector. docs/16, "The interventions ledger", lists the kinds.
Nothing is recorded by the timers' own runs, and no alert is sent.
