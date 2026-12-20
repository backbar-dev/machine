## 2026-12-21 — Check required SQLite copies before restoring PostgreSQL

Auto-apply: yes

A full restore could replace a PostgreSQL database before discovering
that the file snapshot lacked a required SQLite copy. The restore now
checks the selected file snapshot first. If a required folder has no
database copy, the restore leaves that app's databases in place.
Other apps are restored independently.

Individual dumps remain available through `--component <name>`.
