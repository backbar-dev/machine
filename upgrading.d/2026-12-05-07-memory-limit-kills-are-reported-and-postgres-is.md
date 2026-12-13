## 2026-12-05 — Memory-limit kills are reported, and Postgres is analysed after crash recovery

`vps-container-watch` now reads each running container's `memory.events`
and sends a notice when its `oom_kill` count rises, naming the container
and its memory limit. `vps-boot-check` runs `vacuumdb --all
--analyze-only` in every Postgres container whose log shows crash recovery
at this start, and says so in the "Rebooted OK" notice.
`BOOT_CHECK_PG_ANALYZE=0` in `notify.env` turns the second off.

**Operator actions.** Re-run `site-quick.yml` to install the new scripts.

Auto-apply: yes
