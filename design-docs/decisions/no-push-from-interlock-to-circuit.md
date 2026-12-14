---
title: "Circuit asks Interlock before it runs a team's job, and Interlock does not push"
summary: "The decision of 8 December 2026 that Circuit pulls the answer from Interlock before each team's job, and that Interlock has no route to push to apps."
weight: 45
date: 2026-12-08
status: superseded
supersedes: []
superseded_by: "teams-removed"
decided-by: The platform's owner
lastmod: 2026-12-14
---

*This record was superseded on 2026-12-14 by [Backbar has no teams, and each group that needs its own records runs its own copy of the app](teams-removed.md). It is kept as it was written.*

## The decision

On 8 December 2026 the owner kept the design in which Circuit asks Interlock whether a team is open before it runs that team's job, and Interlock does not push to Circuit. A background job's write commits only inside a lease of 30 seconds that a fresh "open" answer granted. The owner had asked for the design to be re-examined, and the decision stood.

## Alternatives considered

A push from Interlock to each app was examined at the owner's request. Interlock has no network route to apps, because each app has its own proxy network, and a push can be missed, so the pull check would have been needed anyway.

## The reason

A pull check works with the network the platform already has, and it covers the case that a push cannot.
