## 2026-12-30 — Monitor says how every scheduled job ended, and counts a day's SSH bans

Auto-apply: yes

- Where detailed publishing is on, Machine now records how the last run of each
  scheduled job ended, Ubuntu's own jobs included, as systemd reports it. The
  record keeps the answer over a restart.
- The AIDE re-baseline now leaves a job record, as Machine's other jobs do.
- Machine counts the SSH bans and the failed SSH sign-ins of the last whole UTC
  day from fail2ban's log. Only the counts leave the log.
- monitor-collector is now 0.7.1. It publishes both, names a skipped job as
  skipped and not as failed, and lists a job with two timers once. It also publishes
  on a server whose name is an ordinary word.

**Operator actions.** None.
