---
title: "The platform is MIT-licensed and its generic repositories name no organisation"
summary: "The decision of 5 December 2026 to release every platform repository under the MIT licence and to keep organisation names out of the generic repositories."
weight: 23
date: 2026-12-05
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

On 5 December 2026 the owner decided to prepare the platform as a kit that other small organisations set up with an LLM assistant, with as much as possible enforced by code or tests.

- Every repository carries the MIT licence, held by Eamonn Upperton as a person and not by an account name. The one exception is the Planka fork, which stays under the Planka Community License 1.1, because that licence cannot be changed and needs a commercial licence from anyone who hosts Planka for paying clients.
- The generic repositories never name a particular organisation. They say "the organisation" and "the organisation's network". Material that belongs to one organisation lives in that organisation's own Theatre.
- The repositories are to move eventually to a fresh GitHub organisation with fresh history, so no new hard-coded reference to the old account is added. A module path, an image name and a pin all move together at that point.

## Alternatives considered

Relicensing the Planka fork was not possible. Rewriting the history of the existing repositories to remove real names in tests and published security audits was considered and set aside, in favour of publishing fresh history in the new organisation. The later record, [The platform moves to the backbar-dev organisation](move-to-backbar-dev.md), carries that plan out.

## The reason

The owner is not a devops specialist, and an outside organisation will have even less operating knowledge, so the lessons of operating the platform must live in checks and not in a person's head. A public kit that names an organisation tells a reader how that organisation is set up, which the organisation may not want, and it makes the kit useless to anyone else.
