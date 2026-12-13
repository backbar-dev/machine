## 2026-12-06 — The weekly digest names the drill-box and backup-off files

Auto-apply: yes

A box carrying `/etc/vps-scaffold/drill-box` or
`/etc/vps-scaffold/backup-timers-off` makes no scheduled backups, and
`vps-conformance` stops expecting the backup timers while either exists. The
weekly security digest now has a line for each of the two files that exists,
and `sudo vps-conformance` names them under its report, so a production
server carrying one is noticed within a week.

**Operator actions.** No operator action is needed. The digest changes at the next site play, and
`vps-conformance` changes at the next deploy, because it runs from the
deployed scaffold. If a production server's digest names either file, run
the site play with `vps_drill_box=false` and `backup_timers_enabled=true`.
