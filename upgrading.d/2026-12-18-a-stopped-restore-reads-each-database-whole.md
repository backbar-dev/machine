## 2026-12-18 — A stopped restore reads each database whole

Auto-apply: yes

`restore.sh` and `restore-drill.sh` now read the whole answer when they
check whether a database exists. The earlier check stopped reading after
the first line, which could end the docker client early, so a database that
existed was sometimes read as missing. When a restore was stopped after the
live database had been renamed aside, that misreading could put the restored
database live in place of the database as it was, and the report did not
name the kept copy. No database was dropped in that case.

If a restore was stopped on a server before this change, check that the
live database is the one you expect, and look for a database named
`<name>_pre_restore_<time>` that no report mentioned.
