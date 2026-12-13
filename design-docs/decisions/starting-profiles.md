---
title: "Three starting profiles share one architecture"
summary: "The decision of 6 December 2026 to offer personal, public and organisation profiles on the same architecture, with assurance proportionate to what an app stores."
weight: 34
date: 2026-12-06
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

On 6 December 2026 the owner approved three starting profiles, which are personal, public and organisation. They use the same architecture and map one to one onto Interlock's configurations.

- `setup.sh --profile personal` asks four questions and generates every secret into the encrypted settings, and `apps/new.sh` creates an app.
- In the personal profile an app lives in its own repository, so that a setup can grow without a migration.
- Assurance is proportionate. `audience:` and `stores:` in `app.yaml` drive the data class, the markers, the documents and whether a compliance pack is needed, and every check stays.
- Demonstration apps from outside healthcare are built by clean-room agents, first on today's path and then after the profiles exist.
- A "why this stack" page explains the choices, and the stack itself does not change.

## Alternatives considered

One profile that fits every organisation would have carried the compliance burden of the largest onto the smallest. Different architectures for different profiles would have multiplied what the platform must test.

## The reason

Outside organisations vary in how much they need to protect and in how much they can operate, and the platform has to work for all of them without a separate architecture for each.
