---
title: "Research adopted into the platform as test-only models and a mutation pilot first"
summary: "The decision of 8 December 2026 to start an independent reference model of Interlock's decision function and a pilot of new security mutations, as pull requests held for review."
weight: 47
date: 2026-12-08
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

On 8 December 2026 the owner approved two parts of a research adoption programme, to start at once on the cheaper model tier, as pull requests held for review.

- R01 is an independent reference model of Interlock's decision function, which is test-only, and a structure-aware differential test. The model is written from the documents and the invariants and not from the body of the function, and an adversarial pass by a stronger model follows.
- R03 is a pilot of ten invariants against three new plausible mutations each, which are classified as invalid, equivalent, detected, surviving or newly detected against the existing security mutation catalogue. R03 owns the new catalogue entries, and R01 adds none.

The measure of success for R03 is gaps closed for each dollar of agent cost, and negative results are kept. The other six items of the programme were not started, and which of them fold into other work was left undecided.

## Alternatives considered

Starting all eight items at once was the alternative. The programme cites preprints that could not be verified, so agents read the sources themselves.

## The reason

The aim was to strengthen the security guarantees in tests without adding any runtime complexity. The first run of R01 found that removing a role in one app could open another app to outsiders, which led to [Structure is declared in the repository](declared-structure-administered-access.md) declaring who counts as staff.
