---
title: "Official Machine releases apply themselves, including changes to the deploy boundary"
summary: "The decision of 22 December 2026 that a server applies a change to the files that guard it without a person, when the change comes from an official Machine release that is at least 3 days old and has passed the upgrade test."
weight: 71
date: 2026-12-22
status: accepted
supersedes: [host-plays-apply-themselves]
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-29
---

## The decision

Each server still runs its own site play, in its maintenance window, from the verified release tree, as the owner decided on 5 December 2026. The classified upgrade notes, the hold switch, the play lock, the conformance check and the tracked inventory all stay. This record changes when a person is asked.

Until now, any change to a file that enforces the deploy boundary stopped every server until a person ran one command. Such a change now applies by itself when all of these hold, and the server checks them for itself.

- The deployed commit is exactly the commit of an official, stable and immutable Machine release that the Release workflow on Machine's `main` published.
- GitHub published that release at least 3 days earlier. A mark on an urgent release does not shorten this wait. Since 29 December, one setting for each server does, as the section below says.
- The release passed the upgrade test. The Release workflow publishes nothing that has not passed it, and the server reads GitHub's record of that workflow's run. It refuses a release that was published in any other way.

A person is still needed for new access, for data changes that cannot be undone and for spending, as [Unattended operation is a requirement](unattended-operation.md) set out. The server looks for new access in the change itself, whatever the upgrade note says. That rule guards against an honest mistake, and it is not a defence against a malicious official release. A breaking change ships with a tested migration that takes a backup first. A note that says `Auto-apply: no` must name an action that a person alone can take.

When a server cannot confirm the conditions, it applies nothing, tries again on later nights and asks a person after five.

## The wait on the demo server, 29 December 2026

The owner decided on 29 December 2026 that the platform's demo server always runs the latest release, and that the other servers take each release a few days later. Until then, the demo server also waited 3 days for a change to the files that guard it.

`host_apply_release_wait_days` in a server's inventory now sets that wait. It is 3 days unless the inventory says otherwise, and the demo server says 0. All the other conditions above stay as they are. The server uses the value that its last site play applied, and a person approves a lower value once, so a push cannot shorten its own wait. A release that turns out to be bad therefore reaches the demo server first, and the wait still protects every other server.

## Alternatives considered

Keeping the person in place was the baseline. Between 15 and 22 December, 22 of 53 upgrade notes asked for one, and most of the 22 asked only for a review and a command. A review that is asked for that often is not a careful one, and a server whose owner is away falls behind.

Signing releases with a key of Machine's own would let a server verify a release without asking GitHub. It needs a key that somebody must hold and rotate, so it was not taken up here.

An attestation of the release would name the workflow that signed it. A server would need a program to verify it, and GitHub's record of the run gives the same answer over the connection the server already uses.

## The reason

The owner accepted one risk in making this decision. A compromised Machine release process, or anyone who can merge to its `main`, could reach every server without a person seeing the change. The wait and the test reduce that risk but do not remove it.

The wait gives time to notice a bad release and to put a hold on each server. The upgrade test shows that a server can take the release and keep its access, and it does not show that the release is harmless. The access guard still reverts an apply that locks the administrator out.
