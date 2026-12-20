## 2026-12-21 — Correct the next run in the scheduled job report

Auto-apply: yes

The hourly check and `vps-job-freshness` now read the next run from
systemd. A job can finish before its timer sets the next date. The
record of that run stays intact. The schedule and alert limits stay
the same.
