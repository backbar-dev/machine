---
title: "Second-round hardening: image signing, locked backups, no outbound access by default"
summary: "The decisions of 6 December 2026 on image signing, S3 Object Lock for backups, outbound access and cross-server checks."
weight: 31
date: 2026-12-06
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

On 6 December 2026 the owner made four decisions.

- Image signing is keyless for public repositories and uses a signing key for private ones.
- Backups use S3 Object Lock in governance mode for 90 days, after a restore-from-old-versions script has been drilled.
- A new app has no outbound network access by default.
- Servers check one another across the estate, and a hosted heartbeat service is declined for now.

## Alternatives considered

Object Lock has a stricter compliance mode, which this decision did not adopt. A hosted heartbeat service was considered and declined for the present.

## The reason

Signing lets a server refuse an image that its owner did not build. Object Lock lets a backup survive an attacker who holds the server's credentials, and the drill makes sure that the old versions can be read before the lock is relied on. Closing outbound access by default limits what a buggy app can reach, and checks between servers remove the need for a service outside the platform.
