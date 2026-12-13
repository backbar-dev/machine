---
title: "Backbar is the platform, and each server is an instance"
summary: "The decision of 9 December 2026 that the named components are the platform, that each server is an instance described by a Theatre, and that apps and sites belong to the instance."
weight: 59
date: 2026-12-09
status: accepted
supersedes: [backbar-component-names]
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

On 9 December 2026 the owner decided how the platform and the servers relate.

- Backbar is the platform, which means the named components: Machine, Theatre, Interlock, Circuit, Gas, Block, Label, Monitor and Induction.
- Each server is a Backbar instance, and each instance is one Theatre. It eventually runs only its own Gas apps and Block sites.
- Apps and sites belong to the instance and not to the platform. An app that is not yet built on Gas, such as an earlier Python version, a Planka fork or a Django app, is on the way to becoming a Gas or Block app.
- A superseded app's repository is the source for its Gas rebuild and is never proposed for archiving.
- Personal projects outside these instances are not part of the estate and are left alone.

An agent decides where a new piece belongs by asking three questions in order, and [How it fits together](../how-it-fits-together.md) sets them out.

## Alternatives considered

The alternative was to treat each app as part of the platform, which would have put an instance's content into the platform's repositories.

## The reason

A platform that held instance content could not be released to other organisations, and it would force a platform change to carry an instance's app change. The classification also tells an agent what to do with a repository that it finds.
