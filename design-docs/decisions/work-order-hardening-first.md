---
title: "Finish before starting new, with host hardening first"
summary: "The order of work that the owner approved on 6 December 2026, which put host hardening first, then the performance pack, then platform assurance."
weight: 35
date: 2026-12-06
status: superseded
supersedes: []
superseded_by: "work-order-performance-then-containment"
decided-by: The platform's owner
lastmod: 2026-12-09
---

*This record was superseded on 2026-12-09 by [The next work is a 512 MB benchmark and a hostile-app test](work-order-performance-then-containment.md). It is kept as it was written.*

## The decision

On 6 December 2026 the owner approved the order "finish before starting new", with hardening as the priority.

1. Host hardening: the CIS version 2.0.0 stack, the trim and image verification, the first host plays and the rollout, and the second rebuild drill.
2. Pull requests waiting for batch merges, which include the policy check, the stack page, round-two hardening, rotation and the server-repository changes from the simplification pass.
3. The kit performance pack: a performance guide, load shedding, query counts in tests, a poll lint, a SQLite job queue, `make perf`, a check on the embedded SQLite version and a reference benchmark of demonstration apps on 512 MB.
4. Platform assurance: the matrix, security mutation testing and an integrated-stack assessment after signed identity phase 2.

Signed identity phase 2, the setup profiles, further clean-room fixes, a newer Postgres, further CIS reviews, bring-your-own sign-in and the Backbar migration came later.

## Alternatives considered

Starting the new features first was the alternative, and the owner declined it.

## The reason

Unfinished work in flight carries a continuing cost, and hardening protects every server. The order was replaced when the work in flight landed, as [The next work is a 512 MB benchmark and a hostile-app test](work-order-performance-then-containment.md) records.
