## 2026-12-07 — Every scheduled job keeps a record, and overdue jobs alert

Auto-apply: yes

After each run of a scheduled job, `vps-job-result` writes the job's record to
`/var/lib/vps-notify/job-results/<unit>.json`: when the run started, how it
ended and why, the last success, the next run, and whether a person is
needed. A systemd drop-in on each job's service runs it. The new hourly
`vps-job-freshness` check alerts through ntfy when a job has not succeeded
within its limit: backup and log export 3 hours, the host security-update
check 48 hours, the vulnerability scan, backup verify and CIS scan 8 days,
and the restore drill 40 days (`notify_job_freshness`). Until a job's first
record exists, the check reads the state file the job already writes. A new
timer, `vps-job-freshness.timer`, is listed in
`ansible/host-expectations.tsv` (docs/12, "Job records and freshness").

**Operator actions.** None. The host play installs the scripts, the
drop-ins and the timer. To change a limit, set `notify_job_freshness` in the
inventory.
