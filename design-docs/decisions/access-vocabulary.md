---
title: "Access is described by team, group, trusted organisation, visiting, group suspension and temporary role"
summary: "The decision of 8 December 2026 on the words that Backbar's pages, wire names and records use for access, and on the principle that access is credentialing plus roles."
weight: 38
date: 2026-12-08
status: accepted
supersedes: [name-for-a-team-first-rename]
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

On 8 December 2026 the owner decided these words, which Interlock's pull request 246 recorded in its design pages and pull request 248 carried into its code.

- **Team** replaces workspace, tenant and bay, in pages, wire names and records.  <!-- retired-term-ok -->
- **Group** replaces list. 
- **Trusted organisation** replaces domain group.  <!-- retired-term-ok -->
- **Visiting** names the kind of sign-in that was called member, and "member" now means only a member of a team.
- **Group suspension** replaces emergency brake.  <!-- retired-term-ok -->
- **Temporary role** replaces self-grant.  <!-- retired-term-ok -->
- Access is credentialing plus roles. A person is credentialed first, and then holds roles in each app. Being credentialed gives no role, and joining a team credentials no one.

Wire names, setting names and code identifiers outside the team rename keep their current names for now. [The glossary](../glossary.md) defines each term and says where the code still uses an old name, and `scripts/check-retired-terms.py` refuses a change that adds one.

## Alternatives considered

The workspace-and-tenant pair was the starting point, and bay was the first replacement, which [A workspace or tenant is called a bay](name-for-a-team-first-rename.md) records.  The exact strings of the other names were agreed in discussion and put to the owner before they were wired. <!-- retired-term-ok -->

## The reason

The pages explain access in two steps. First establish who the person is, then decide what they may do. The retired words made that distinction less clear. One word for each idea in the pages, the wire names and the records lets a reader, an agent and the code agree.
