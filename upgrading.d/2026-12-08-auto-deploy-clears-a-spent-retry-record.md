## 2026-12-08 — auto-deploy clears a spent retry record

Auto-apply: yes

`auto-deploy` now removes `/var/lib/vps-deploy/auto-retry` whenever the live
release is the commit last deployed, whether a deploy, a rollback or a person
brought the two into line. An old record can then no longer stop the one
retry that a later pair of commits is owed. A server whose live release is
its last deployed commit, which is the usual case, sees no other change.

**Operator actions.** None. `host-apply-needs-person.tsv` does not list
`deploy-user/files/auto-deploy`, so the play applies without a person.
