## 2026-11-30 — The daily AIDE check runs overnight and gives way to the apps

Auto-apply: yes

Ubuntu's packaged timer started the daily AIDE check between 12:50 and 14:50
AEDT, and on a single vCPU the scan slowed every app for most of an hour. The
check now starts at 14:30 UTC (01:30 AEDT, 00:30 AEST) with up to 30 minutes
of random delay, set by `baseline_aide_check_schedule` and
`baseline_aide_check_random_delay`. The check and the re-baseline both run at
idle CPU and disk priority, so any other process is served first. Override
the schedule per instance if the service serves a different region.

**Operator actions:** re-run `site-quick.yml`. If the play finishes after
14:30 UTC on a day whose check ran earlier under the old schedule, systemd
catches up with one check straight away; at idle priority it does not slow
the apps.
