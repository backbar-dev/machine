---
title: "Circuit helps an app contain its own bugs"
summary: "The decision of 6 December 2026 that Circuit gives an app ownership checks that the compiler enforces, a declared set of owned tables and an access-matrix test."
weight: 27
date: 2026-12-06
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

On 6 December 2026 the owner approved the first of two containment designs, which works on the assumption that every app has a serious bug and limits what the bug can reach. In Circuit and Gas:

- an `ownership` package returns a grant from `Check`, and a store function that changes a record requires the grant, so that a missing check is a compile error;
- a visible-records helper scopes lists and exports, and an `Unrestricted(reason)` call is listed on a generated page;
- an app declares its owned tables under `records:` in `app.yaml`, and a request for someone else's record is answered with a 404;
- a `testkit` package reads a Markdown `access-matrix.md` with six fixture identities, and an `ownership_mutate` build tag runs weekly and on release;
- kitlint only warns.

The 404 page has the heading "This page could not be found" and the body "If you followed a link, the record it pointed to may have been removed. You can return to the home page." Each app adopts the checks later, with the owner's agreement, and some adoptions need a change to the kit first.

## Alternatives considered

A check that only warned about a missing ownership test was rejected, because a warning can be missed. The alternative of leaving ownership to each author was the position before the decision.

## The reason

The platform is for authors who are not developers and who write with AI help, so the platform has to limit the damage that a buggy app can do. Making a missing check a compile error moves the safety from the author's care to the toolchain.
