---
title: "The platform moves to the backbar-dev organisation with fresh history"
summary: "The decision of 9 December 2026 to recreate each platform repository in a new GitHub organisation with one scanned commit, and to cut each instance over in one signed bump."
weight: 58
date: 2026-12-09
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

On 9 December 2026 the owner approved recreating Machine, Theatre (the server template), Interlock, Circuit, Gas, Block and Label in the `backbar-dev` organisation as `machine`, `theatre`, `interlock`, `circuit`, `gas`, `block` and `label`, each with fresh history of one scanned commit and no transfer of the old history. Module paths become `github.com/backbar-dev/circuit` and the like, and images move to `ghcr.io/backbar-dev/`. Each instance crosses in one signed bump, and the old repositories are archived with a pointer in their README. Shared services may follow, and that has not been approved.

The owner approved these defaults.

- A one-time handover rule in a bridge release, which checks the repository and carries the same upgrade notes.
- Version numbers continue, and there is no mirror, so each Interlock pin is repointed at the cut-over.
- No renames beyond those above, and the template-trial repository is archived.
- The compliance documents stay, and an organisation-specific word list moves out of the platform.
- Attestations are on, each repository has its own webhook and a role appears in each repository's front matter.

The work starts only after the server-push, disk and deploy-poll, Renovate preset and framing changes have landed, and the owner wants it as unattended as possible. The one step that cannot be automated is making a published image package public.

## Alternatives considered

Transferring the existing repositories would have kept the old history, which holds real names in tests and published security audits. A mirror of the old repositories would have kept the old pins working, and the owner chose to repoint instead.

## The reason

Fresh history gives the public platform a clean start without rewriting the old repositories, and a single scanned commit lets each repository be checked once before it goes public. The change follows the earlier intention in [The platform is MIT-licensed and its generic repositories name no organisation](mit-licence-and-neutral-repositories.md).
