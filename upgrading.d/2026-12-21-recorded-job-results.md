## 2026-12-21 — Use the recorded result after the first scheduled run

Auto-apply: yes

A restore drill that timed out could leave a fresh report. The hourly
check could count that report as a success. The check now accepts only
a completed drill report ending in `RESULT: PASS`. Once a scheduled job
has written its first result, the check uses the job record. A failed
first run keeps an existing overdue alert open. The time limits stay
the same.
