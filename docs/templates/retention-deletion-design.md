# Retention & deletion design — ⟨host⟩

HPP 4.2 (Health Records Act 2001 Vic): a health service provider must not
delete health information earlier than **7 years after the last service — or,
for information collected while the individual was under 18, until they turn
25 — whichever is later**. HPP 4.3 requires deletions to be logged (name,
period covered, date); HPP 4.4 requires transfer logging.

## The platform stance (one paragraph an auditor can accept)

The **application database is the record of record**; retention obligations
attach to it, not to backup copies. restic's snapshot pruning
(default keep 7 daily / 4 weekly / 6 monthly) is *copy lifecycle management* —
it discards redundant snapshots of data that still lives in the database, so
it is not a HPP 4.2 deletion. A HPP 4.2 deletion happens only at application
level, is subject to the 7-year/age-25 rule, and must produce a deletion log.
The invariant: **no snapshot prune may ever remove the only remaining copy of
undeleted health information** — which holds automatically while the live
database retains the record.

**When a snapshot family stops.** restic's keep rules count only days, weeks
and months that have snapshots, so a family that stops being produced (an
app moved to SQLite or files-only, a service retired) would otherwise keep
its last snapshots forever. `backup.sh` treats a family whose newest snapshot
is older than `STOPPED_FAMILY_DAYS` (default 14) as stopped, and forgets each
of its snapshots once it is older than `KEEP_MONTHLY` calendar months, the
newest included. A copy of a deleted record therefore leaves the repository
at most `KEEP_MONTHLY` months after the last snapshot that held it, plus up to
a week until the weekly prune, plus the bucket's noncurrent-version expiry.
State that worst case, not `KEEP_MONTHLY` alone, in any privacy policy. The
same rules reach a family that no configured service names, such as the old
tag of a renamed service or a service that has left a shared repository:
each tag in a repository is kept or forgotten under the same keep rules and
the same stopped-family expiry, so no family waits for a hand deletion. A
service whose `services/*.env` file is deleted is no longer visited at all,
so keep a retired service's file, marked `OPTIONAL=true`, until its
snapshots have aged out: the hourly run then skips it and the freshness check
ignores it, while the weekly verify still visits its repository and forgets
what has expired. Otherwise forget its repository by hand.

## Per-app retention

| App | Record types | Retention rule | Deletion mechanism | Deletion log |
|---|---|---|---|---|
| ⟨app⟩ | ⟨clinical records⟩ | 7yr/age-25 (HPP 4.2) | ⟨app admin function / none — records kept indefinitely⟩ | ⟨where the app writes HPP 4.3 logs⟩ |
| auth service | accounts, session data | operational — removed when access revoked | admin removal + key rotation | quarterly access review entries |
| host logs | auditd/auth/access | 12 months (ISM-1988) in the Object-Locked log bucket written by the `log-export` role | age-based rotation on the box; bucket lifecycle off it | n/a (not health records) |

## Decommissioning

On instance retirement: final backup verified via restore drill → records
transferred/archived per HPP 4.4 (logged) → volumes and swap wiped
⟨method — provider secure-delete / crypto-erase once at-rest encryption (B1)
lands⟩ → restic repository retained/destroyed per the same retention rule →
this record updated with dates and signatures.

**Owner:** ⟨name⟩ · **Last review:** ⟨date⟩
