---
title: "Deploy authority is tiered by what a change can do"
summary: "The decision of 8 December 2026 that a change to a server is applied automatically, applied after a delay with a veto, or accepted only with a hardware-key signature, according to the authority it carries."
weight: 52
date: 2026-12-08
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

On 8 December 2026 the owner approved three tiers of deploy authority, and the server decides the tier from the change itself.

- **A, an image-digest change only.** The server applies it automatically.
- **B, a structural change.** A change to access, mounts, networks or app secrets is announced through ntfy and applied after 24 hours unless an administrator holds it.
- **C, a change that reaches root.** The root deploy hooks are removed. Machine is accepted only from release tags that a hardware key signed. A rare change to a Theatre that touches root needs a hardware-key signature on the tip commit.

A root-owned rule file classifies a change from its git diff on the box. The build waits for the deploy-authority fixes to land.

## Alternatives considered

The review that preceded the decision showed the boundary that mattered. Any signed tip commit, including one made through GitHub's web flow, became root on the box within the hour. The owner approved the coordinator's recommendation as written. The surviving notes do not record the lesser options that were put beside it.

## The reason

A signature proves who made a change and does not prove that the change is within that person's authority, so the server needs to separate the two. The tiers let routine image updates stay automatic, give an administrator a window to stop a structural change, and keep the few changes that reach root behind a key that an attacker cannot easily obtain.
