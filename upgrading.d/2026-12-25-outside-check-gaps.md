## 2026-12-25 — A missing check ends a run of unanswered checks

Auto-apply: yes

Monitor can show a long run of unanswered checks when the outside checker
skipped some intervals. Machine now counts only consecutive intervals
towards that figure. Each failed check still counts as a failure. The next
fetch updates the figure from the existing history.
