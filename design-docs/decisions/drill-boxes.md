---
title: "Drill boxes are disposable, hold no production authority and have a spending ledger"
summary: "The decisions of 6 and 7 December 2026 on the rules for disposable test servers, their concurrency and their monthly budget."
weight: 36
date: 2026-12-07
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

On 6 and 7 December 2026 the owner set these rules for the disposable servers on which changes are validated.

- A drill box never runs backups, pruning, log export, the deploy trigger or the dead-man's switch against production resources, and is wiped afterwards, because it holds real personal data when it is used for a rebuild drill.
- Validate every change on a drill box first, and the owner declined freezes for stabilisation in favour of periodic global reviews.
- Up to five drill boxes run at once, and the monthly budget is US$10, which a spend ledger enforces by refusing at the cap.

## Alternatives considered

A freeze while stabilising was proposed and declined. The budget was at first a figure that nothing enforced.

## The reason

Disposable boxes make validation cheap, and a ledger that refuses at the cap makes the budget a fact and not an intention.
