---
title: "A Gas app can run with no site, as a resident process with its own service identity"
summary: "The decision of 9 December 2026 on headless apps: one Gas, a scheduling package in Circuit, a declaration for an app with no site, residence by default and a service identity."
weight: 57
date: 2026-12-09
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

On 9 December 2026 the owner accepted all five parts of the headless-app design.

- There is one Gas, and no second template for headless apps.
- Circuit gains a `schedule` package.
- A declaration form states that an app has no site.
- An app is resident by default.
- A service identity is designed in Interlock and independently reviewed before it is built.

## Alternatives considered

A second template for headless apps would have doubled what an author must learn and the platform must maintain.

## The reason

A scheduled or background app has the same needs as a site for ownership, limits and checks, and one template keeps the checks in one place.
