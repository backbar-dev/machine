---
title: The premise cycle
summary: Test Backbar from a plain request through commissioning, live operation and handover, and publish the failures and cost.
date: 2026-12-11
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner, approved 11 December 2026
lastmod: 2026-12-11
---

## The decision

Backbar runs one premise cycle every three to four weeks. Each takes a small-organisation app from a plain request to a live demonstration, with fresh agents in the measured roles. The owner’s approved arrangement separates short-lived commissioning and fault drills from long-running demo observation. The unattended stage overlaps the next cycle.

The cycle tests minimal-input commissioning; building on Gas and Block with human input limited to business logic; outside-app integration; unattended maintenance and deploys; hands-off operation and handover; useful performance on a 1 GB server; and improvements to Backbar's development process drawn from the friction encountered.

Builders start on the cheapest available model tier, equivalent to the Haiku tier in the owner’s brief. A move to a dearer model needs one stated reason and becomes a finding against Backbar. Record the actual provider, OpenAI model where used, and service tier for every role; a tier comparison does not make two models equivalent in capability. Preparation by an existing coordinator is preparation, not a fresh-agent trial.

The owner chose about US$6 per cycle for agents and drill-server hours. Cycle 1 has a hard US$6 stop for this execution. Count preparation and coordination as well as measured roles, retries, temporary commissioning and drill servers, and an explicitly attributed incremental share of demo cost. Existing demo use is not silently assigned a zero cost. Report actual charges separately from estimates and unknown amounts; unknown cost is not zero. Before starting another chargeable step, establish that its bounded cost fits the remaining allowance. If that cannot be established, stop and report the gap. This cycle-specific allowance leaves other experiments' spend limits in place.

Each cycle uses a brief from the bank of ordinary CRUD apps, some with an API, and one named outside container. The owner may edit a brief before its checks are frozen. The stages are:

1. A fresh agent commissions a bare 1 GB server using the published Induction guide and the default stack's three accounts, with a fresh drill account set where possible. The owner performs genuine human steps only. Later stages may use a cached drill image.
2. A fresh builder receives the business brief and published documentation, runs `kitregister intake` first, and builds on Gas or Block. The same builder integrates the named outside container through the external-app path, recording containment results, the CIS section 5 block, the gateway boundary and resource cost.
3. An accepted app with immutable source and image receipts runs on the existing demo for at least three actual weeks. Ordinary development releases through the rings are part of the test. Unattended operation means no operational assistance, not no source development: manually assisted deployment or recovery is an intervention. Record actual demo capacity and monitoring gaps; do not assume it is a 1 GB host. This stage is never simulated or shortened to a passing test run. Disruptive reliability drills run on a separate temporary real disposable server using the same identified release. Their recovery evidence is separate and does not prove demo recovery or a single-server end-to-end cycle.
4. A fresh incoming volunteer agent receives only the vault share and repository, then performs the handover work. Record predecessor questions and the time to change membership, change the app and restore.
5. An eligible app joins the live demo, with a page explaining how it was built. Publish load results against the measured host capacity; any claimed 1 GB result needs a real 1 GB run and must not be inferred from the demo. The coordinator takes each snag through intake, records its upstream disposition and fix, and uses the next cycle to measure whether it improved.

Acceptance and access checks are frozen and independently reviewed before any build. Builders neither see the scorer nor mark their own work. Every attempt and rerun is recorded. Every human action and minute counts, including approvals. Report engineering questions asked of the business owner separately from business-logic questions; the engineering-leakage target is zero, as is the target for predecessor questions at handover.

An app runs live on backbar.run only after passing the containment suite and its frozen access checks. A failed app is published as a safe write-up and source, not a running service. This decision does not authorise offensive containment exercises. The owner has approved scheduled real reliability faults within the disposable cycle; disruptive faults remain on the separate temporary drill server in this arrangement. Before execution, an independent reviewer checks a bounded plan naming the target, scheduled faults, limits, stop conditions, recovery and cleanup. Routine execution within that approved scope needs no further owner permission. A plan that expands the scope or risks other workloads, accounts or real data goes back to the owner; approval of this cycle does not extend its boundary.

Each cycle's journal, scoreboard row, friction log and outcome are public, failures included. Publish safe source and evidence without credentials, private identities, real personal data or operational secrets. Explain redactions and missing evidence rather than concealing failures. The scoreboard reports human touches and minutes, engineering leakage, model tiers, actual unattended days and recoveries, alerts, handover questions, requests per second and p95 with units and scope, memory, cost and complexity-ledger change. Removals count as improvements. Distinguish measured results, estimates and unknowns; report the trial's independence limits.

Cycle 1 is room bookings with a status page. It replaces the separate infrastructure, sysadmin and app-creator proofs on the release-candidate gaps list, but does not waive their evidence or claim release-candidate acceptance. Before it starts, the intake command must exist, demo-first rings must be on, and the reported auth.backbar.run 502 must be explained. Frozen checks and their independent review, a reconciled budget and the independently reviewed operational fault plan must also be ready. Existing review, publication, release and deployment gates still apply.

## Alternatives considered

The owner chose a three-to-four-week cadence, a small combined budget and the cheapest builders. Simulated unattended time, hidden reruns and a live deployment of an app that fails its security gate cannot answer the premise and are excluded. Existing isolated proofs remain useful evidence but do not replace this end-to-end cycle.

## The reason

Backbar is meant to let changing volunteers run useful software without becoming infrastructure specialists. Repeated, public cycles make the remaining human work, failures and cost visible. Improvements are judged by the next measured result, not by the number of changes made.
