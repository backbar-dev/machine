---
title: "The server checks an image's declared manifest against what the Theatre allows"
summary: "The decision of 6 December 2026 that a server compares each first-party image's label with the Theatre's own declarations before it switches to the image, and holds back only the app at fault."
weight: 32
date: 2026-12-06
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

On 6 December 2026 the owner approved the second containment design. An image carries one JSON OCI label that holds its manifest. A checker, written in plain Python, compares the manifest with what the Theatre already declares, which is the inventory's data class, the egress marker, the Caddy markers, `mem_limit` and an optional `# scaffold-data:` ceiling.

- The checker refuses a widening of the data class and any card role or page that was not declared. Once signing is enforced, it also refuses an unlabelled or unsigned first-party image.
- A new outbound host only warns until egress enforcement is on.
- The check runs in the deploy wrapper between the image pull and the switch, holds back only the offending app, and sends an ntfy alert.
- The check is trustworthy only once images are signed.

## Alternatives considered

A check inside each app would have let a buggy app approve itself. A check that blocked the whole deploy would have held every app back for one app's fault.

## The reason

The server owns the policy, and an image can only claim less than the Theatre allows, so a compromised or careless build cannot widen its own access.
