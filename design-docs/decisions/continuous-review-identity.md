---
title: "Continuous review runs under a separate reviewer identity"
summary: "The decision of 9 December 2026 that review of the platform's changes runs under its own identity, set up programmatically on a subscription token and not an API key."
weight: 55
date: 2026-12-09
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

On 9 December 2026 the owner decided that continuous review uses a separate reviewer identity. The identity authenticates with the Claude subscription, by an OAuth token from `claude setup-token`, and not with an API key. The identity is set up programmatically, and a GitHub App created from a manifest is the route, because a GitHub user account cannot be created through the API.

## Alternatives considered

An API key was the alternative, and the owner preferred the subscription. A review made under the author's own identity would not be independent.

## The reason

Only an independent reviewer applies the `reviewed` label, and the safety of agent-made changes rests on that rule, so the reviewer needs an identity that the author does not share.
