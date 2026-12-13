---
title: "The sysadmin is a layperson, so configuration is code and nothing at run time can lock people out"
summary: "The decision of 8 December 2026 that platform configuration is held as code, that no runtime setting can break access, and that user-facing complexity is cut."
weight: 41
date: 2026-12-08
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

On 8 December 2026 the owner decided that the person who looks after a Theatre is a layperson. Configuration is held as code and reviewed. No setting that can be changed while the platform runs may break anyone's access. Complexity that a user or an administrator meets is cut where it can be.

## Alternatives considered

Administration through settings in a page was the earlier pattern, and [Structure is declared in the repository](declared-structure-administered-access.md) moves most of it into a declared file.

## The reason

A layperson cannot be expected to recover from a runtime setting that locked everyone out, and a reviewed file can be checked before it takes effect.
