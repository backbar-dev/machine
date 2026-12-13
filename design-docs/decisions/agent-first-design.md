---
title: "The platform is designed to be driven by agents, with humans at the security boundaries"
summary: "The decision of 6 December 2026 to automate the mechanics, to add machine-readable status and stable error codes, and to build no MCP server for now."
weight: 26
date: 2026-12-06
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

On 6 December 2026, following an outside review, the owner agreed that the platform automates the mechanics and that humans decide at security and governance boundaries. The planned additions are these.

- A shared AGENTS.md at the ecosystem level, with the list of decisions that need a human.
- The same make targets in every repository (check, test, generate, diagnose and status).
- A `status --json` for each server and each app, which extends the conformance and host-apply status.
- Stable error codes, each with a remediation line and a "needs a human" flag, in the policy, conformance and deploy checks.
- The clean-room adoption test turned into a repeatable, scored evaluation that gates a release.

No MCP server is built for now.

## Alternatives considered

An MCP server was considered and deferred, because the command line and the structured status already give an agent what it needs.

## The reason

A person who is not an operator needs an agent to run the platform, and an agent needs output that it can read without interpretation and a clear statement of where it must stop and ask.
