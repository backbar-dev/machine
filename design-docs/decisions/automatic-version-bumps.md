---
title: "Version bumps for Interlock and Machine merge themselves when every check passes"
summary: "The decision of 9 December 2026 that a bump of Interlock or Machine merges itself on an instance when all its checks pass and its upgrade note flags no operator action."
weight: 53
date: 2026-12-09
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

On 9 December 2026 the owner decided that a bump of Interlock, and a bump of Machine, merges itself on each instance when every check passes and the upgrade note does not flag operator action. The rule matches the one for host plays in [Servers apply their own host plays](host-plays-apply-themselves.md).

The owner stated the principle behind it in the same session. Hand work on one instance is a fault in the platform, which is fixed in Machine or in Induction, and the platform manages itself and does more than send an alert. Disk space is an example of a job that the platform should manage and not only report.

## Alternatives considered

The alternative was for a person to merge each bump on each instance.

## The reason

A bump that passes every check and needs no judgement gives a person nothing to decide, so the merge adds delay and a chance of a missed step and nothing else. The rule applies [Unattended operation is a requirement](unattended-operation.md) to the platform's own versions.
