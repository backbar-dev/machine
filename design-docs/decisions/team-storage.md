---
title: "Each team's records live in one SQLite file, and Circuit hands an app a scoped handle"
summary: "The decision of 8 December 2026 to store each team's records in its own SQLite file and not in shared tables with row-level checks, with the 9 December rule that cross-team reads must be impossible."
weight: 51
date: 2026-12-08
status: superseded
supersedes: []
superseded_by: "teams-removed"
decided-by: The platform's owner
lastmod: 2026-12-14
---

*This record was superseded on 2026-12-14 by [Backbar has no teams, and each group that needs its own records runs its own copy of the app](teams-removed.md). It is kept as it was written.*

## The decision

On 8 December 2026 the owner decided that each team's records are kept in one SQLite file for that team, and that the records of the whole organisation stay in the app's main database, with the author marking tables in code. There is no row-level tenancy and no SQLite-authorizer arm. Circuit creates a team's file on the first signed claim, Interlock is the sole authority on which teams exist, idle teams are closed, and the container's open-file limit is raised in compose. The evidence is the examples comparison, in which row-level storage leaked all six raw-SQL wrong queries and file-per-team storage leaked none.

The owner qualified the decision at once. Separate files stop accidental queries and do not stop malicious code, so Circuit hands an app a scoped handle. On 9 December 2026 the owner agreed to go further and make cross-team reads impossible in Circuit, with a scoped store and a kitlint backstop, and to fold the case into the hostile-app containment test.

## Alternatives considered

Three arms were compared: row-level tenancy in shared tables, one SQLite file per team, and row-level tenancy with a SQLite authorizer. The first and the third were set aside.

## The reason

The comparison measured simplicity first and leakage second, and file-per-team storage was simpler and leaked nothing in the test. Row-level storage leaked every wrong query that the author could write.
