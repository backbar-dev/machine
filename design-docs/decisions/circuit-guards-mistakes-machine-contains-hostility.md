---
title: "Circuit guards against mistakes, and Machine contains a hostile author"
summary: "The decision of 10 December 2026 that Circuit's in-process checks are designed for an honest but mistaken app author, often an AI, while containment of a deliberately hostile app is Machine's job."
weight: 60
date: 2026-12-10
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-10
---

## The decision

On 10 December 2026 the owner confirmed where Backbar's protections sit. Circuit's checks inside the app (the router's team binding, ownership rules, one file per team, kitlint and the test kit) are designed for an honest author who makes mistakes, who is often an AI building the app. They make the safe way the easy way, and they refuse the mistakes that are likely to happen. A deliberately hostile author, who can write any code at all, is contained by Machine: a separate container for each app, non-root users with no capabilities, a private network and data for each app, image policy, and the gateway's signed identity.

## Alternatives considered

Circuit could try to stop a hostile author inside the process. Code running in the same process can always step around a library's checks, so that becomes an arms race that the kit cannot win, and it would make the kit harder for honest authors to use.

## The reason

Each layer is then judged against the threat it can actually meet. A Circuit gap matters when a plausible mistake gets through it, and is closed cheaply. A gap that only a deliberate bypass can exploit is not chased in Circuit, and the question becomes whether Machine contains that app. The hostile-app containment suite tests that second question.
