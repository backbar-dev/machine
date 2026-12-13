---
title: "An experiment has a default spend cap of five US dollars"
summary: "The decision of 9 December 2026 that an experiment spends no more than US$5 in model or API cost without the owner's agreement and an estimate."
weight: 56
date: 2026-12-09
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-09
---

## The decision

On 9 December 2026, after a closed-loop test cost about US$17 and proved inconclusive, the owner asked for caution. Each experiment has a default cap of US$5 in model and API spend, and more needs the owner's agreement and an estimate. Before a comparison is committed, the real price is verified on one run, a pilot is run, and the experiment stops if the pilot cannot pass or costs more than estimated. The coordinating agent's own tokens count towards the estimate. A comparison whose outcome cannot separate its arms is never run, and evidence that costs cents is preferred: a drill box, a local run, a deterministic test or an existing transcript.

## Alternatives considered

The experiment had been run without a cap, as eight builds in one batch.

## The reason

Most of the spend was avoidable. A single pilot build would have shown that nothing could pass and that the price table understated the model's price about fourfold, before the remaining runs were paid for.
