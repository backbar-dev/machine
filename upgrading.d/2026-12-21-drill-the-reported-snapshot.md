## 2026-12-21 — Restore the snapshot named in the drill report

Auto-apply: yes

A backup could finish during a restore drill. The drill could then
restore the newer backup and report success for the older one.
The drill now uses the same snapshot for the age, space check and
restore.
