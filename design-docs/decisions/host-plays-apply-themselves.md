---
title: "Servers apply their own host plays when no operator action is needed"
summary: "The decision of 5 December 2026 that each server runs its own host play from the verified release tree whenever every upgrade note since the last applied version needs no operator action."
weight: 22
date: 2026-12-05
status: superseded
supersedes: [host-plays-tracked-not-applied]
superseded_by: "2026-12-22-official-releases-apply-themselves"
decided-by: The platform's owner
lastmod: 2026-12-22
---

*This record was superseded on 2026-12-22 by [Official Machine releases apply themselves, including changes to the deploy boundary](2026-12-22-official-releases-apply-themselves.md). It is kept as it was written.*

## The decision

On 5 December 2026 the owner decided that each server runs its own site play, locally and from the verified release tree, in a maintenance window, whenever every upgrade-notes entry since the last applied Machine version is classified as needing no operator action. Three things go with it.

- Machine's CI refuses a change to a role or a play that has no classified upgrade note.
- Machine publishes tagged releases, so that an organisation outside the platform pins a release and not a commit.
- Each server runs an on-box conformance check from the deployed release, which reports expected units that are missing and backup, verification and drill results that have gone stale.

A hold switch and a play lock stay in place. Because the box must be able to run the play, each server's inventory lives in its Theatre, with non-secret variables tracked and secret variables encrypted.

## Alternatives considered

Three options were put to the owner.

- Option A, a one-command play that the operator runs, would have kept the person in the loop and left the drift in place.
- Option B, which the owner chose, has each server apply its own plays.
- Option C, a central runner that holds every server's admin key, would have concentrated authority in one place that an attacker would want.

The earlier decision to track due plays and not apply them, [Host plays are tracked and announced](host-plays-tracked-not-applied.md), was the baseline, and this record replaces it.

## The reason

Host drift was the main way a server fell behind, and it depended on someone acting on an alert. A classified upgrade note, enforced by CI, lets a server apply every change that needs no judgement and leaves the rest to a person. The decision is the first application of [Unattended operation is a requirement](unattended-operation.md).
