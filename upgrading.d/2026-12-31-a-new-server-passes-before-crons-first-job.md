## 2026-12-31 — A new server passes its final check before cron's first job

Auto-apply: yes

- The final check of a new server could fail with `pam-cron: cron started 0 job(s)`
  although cron was working. It missed very short jobs, and it did not allow for a
  server that had just started.
- The check now finds every job by cron's own name in the journal. In the first two
  hours after a start, it accepts that cron is running and has started no job yet. A
  credential failure still fails the check.

**Operator actions.** None.
