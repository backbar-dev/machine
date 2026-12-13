## 2026-12-08 — The restore guard check names an app whose compose file it cannot read

Auto-apply: yes

`check-restore-guard.py` now prints a warning naming any app whose
configuration Docker Compose could not read, where before it passed that
app silently. The check still refuses such an app only when a file it reads
mentions `RESTORE_GUARD_DIR`. No operator action is needed.
