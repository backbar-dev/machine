## 2026-12-08 — A recorded deploy clears auto-deploy's retry record

Auto-apply: yes

`vps-deploy` now removes `/var/lib/vps-deploy/auto-retry` whenever it records
the commit it brought up. `auto-deploy` writes that record when it retries a
live release that is not the last deployed commit, so that it retries each
such pair of commits once. Until now the record could outlive its pair: if
the same pair came back later, the old record stopped the one retry. After
this change, every pair gets its one retry. A server that has never had a
retry is not affected.

**Operator actions.** None. The play installs the new `vps-deploy` without
asking a person, because no file that `host-apply-needs-person.tsv` lists
has changed.
