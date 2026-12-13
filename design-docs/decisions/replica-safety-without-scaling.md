---
title: "Make apps safe to run twice, and build no scaling yet"
summary: "The decision of 8 December 2026 to adopt six replica-safety rules without building scaling infrastructure, and to record Litestream for later."
weight: 46
date: 2026-12-08
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

On 8 December 2026 the owner said that scaling is not wanted yet and that futureproofing is worth doing where it makes sense. The owner approved six replica-safety changes, numbered B1 to B6.

- Circuit's migration is safe for concurrent starts, with a two-process job-queue test and a kitlint rule for SQL.
- Gas gains a section of its conventions headed "Two copies of the app at once", a two-instance test and the use of `RETURNING id`.

Deferred are Postgres support, object storage, a job claim with `SKIP LOCKED`, a fence on jobs during a team's expiry and shared rate limits. Litestream is recorded and not built, and its trigger is the first app for which an hour's data loss matters. Interlock's stance is one authoritative Interlock per organisation, then scale up first, then active-passive recovery, then more organisations.

## Alternatives considered

Litestream would cut the recovery point from about an hour to seconds, at a cost of 20 to 30 MB for each database process (against the 512 MB goal), object-storage credentials, two backup systems side by side and a Litestream stage in the restore drill. It must never replicate the guard volume, and a promotion needs fencing. rqlite and Dqlite were rejected.

## The reason

The rules are cheap to follow and expensive to retrofit, and each one prevents a data fault the first time a second copy runs. Scaling infrastructure has a continuing cost that the platform does not yet need to pay.
