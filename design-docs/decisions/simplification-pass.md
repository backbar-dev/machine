---
title: "Cut complexity and attack surface before release, without losing a feature"
summary: "The decisions of 6 December 2026 to simplify the platform, and the nine named changes (A to I) that follow."
weight: 33
date: 2026-12-06
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

On 6 December 2026 the owner approved a pass to cut complexity and attack surface across the platform without losing a feature. Audits of Machine, the templates and Interlock produced a set of small changes, which are built as reviewed pull requests and merged only when the owner names the merge. The owner also approved nine larger changes, in an order of the coordinator's choosing.

- A, the site builder's git credential is replaced by a new one.
- B, checkout mode is retired once a rebuild drill has passed on the release tree.
- C, restricted access mode is applied to every server.
- D, the content-editor broker's scope is narrowed.
- E, volume ownership is made consistent.
- F, the canonical setup copies are settled in one place.
- G, the static site's build script becomes a versioned tool.
- H, Interlock's one-time-code library is replaced and an at-rest key becomes required.
- I, the recovery secrets file is dropped.

The pass found that the backup role was not part of the quick host play, so a fix had reached only one server, and the owner approved running the backup play on every server.

A rebuild drill box must never run backups, pruning, log export, the deploy trigger or the dead-man's switch against production resources, and must be wiped afterwards because it holds real personal data.

## Alternatives considered

The owner wanted all nine changes and left their order to the coordinator.

## The reason

The owner wants the attack surface of the platform reduced before it is released for use by other organisations, and a feature that is rarely used and costs a permanent surface is cheaper to rebuild later than to defend now.
