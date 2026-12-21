## 2026-12-21 — Show a failed run even after a recent success

Auto-apply: yes

When a scheduled job fails soon after a successful run, `vps-job-freshness`
now reports both results and shows the next scheduled run if known.
The time limits, exit codes and alerts stay the same.
