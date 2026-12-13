---
title: "Secure deploy settings are the default, and an exception is declared"
summary: "The decision of 8 December 2026 that restricted access mode, signature checks and a distinct admin key are on by default, and that a server which departs from them says so."
weight: 48
date: 2026-12-08
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

On 8 December 2026 the owner approved building secure defaults into Machine. Restricted access mode, signature verification of deploys and a distinct admin key are on unless a server declares an exception, and the declared exception is visible in the Theatre.

## Alternatives considered

The alternative was to keep each of these as an option that a server turns on.

## The reason

An independent review of Linux identity and deployment authority, run on a disposable server with no change to production, found the deploy account well contained and found that several of the weaknesses were settings that left a boundary open unless a server turned them on. A default that a person must remember to turn on is a default that some servers never turn on.
