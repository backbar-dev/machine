## 2026-12-05 — AIDE exclusions may not cover binaries or system config

The baseline-hardening role now refuses to run when an entry in
`baseline_aide_exclude_paths`, including one an inventory adds, matches a
path in the new `baseline_aide_protected_paths` (binaries, libraries,
`/boot`, `/etc`, cron, dpkg's maintainer scripts and `authorized_keys`). The
scaffold's CI also checks timers and the audit rules, which changes nothing
on a server.

**Operator actions.** None unless the site play stops at "Refuse AIDE
exclusions that cover binaries or system config". If it does, remove or
narrow the exclusion it names in the inventory, then re-run the play.

Auto-apply: yes
