---
title: "Official Machine releases apply themselves, including changes to the deploy boundary"
summary: "The decision of 22 December 2026 that a server applies a change to the files that guard it without a person, when the change comes from an official Machine release that is at least 3 days old and has passed the upgrade test."
weight: 71
date: 2026-12-22
status: accepted
supersedes: [host-plays-apply-themselves]
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-22
---

## The decision

Each server still runs its own site play, in its maintenance window, from the verified release tree, as the owner decided on 5 December 2026. The classified upgrade notes, the hold switch, the play lock, the conformance check and the tracked inventory all stay. This record changes when a person is asked.

Until now, any change to a file that enforces the deploy boundary stopped every server until a person ran one command. Such a change now applies by itself when all of these hold, and the server checks the first two for itself.

- The deployed commit is exactly the commit of an official, stable and immutable Machine release that a workflow in Machine's repository published.
- GitHub published that release at least 3 days earlier. The exceptions for urgent releases and for the demo server do not shorten this wait.
- The release passed the upgrade test. The Release workflow publishes nothing that has not passed it. The server cannot confirm this one for itself, because GitHub gives every workflow in the repository the same name. Anyone who can write to Machine, including the fleet bot, could publish a release without the test.

A person is still needed for new access, for data changes that cannot be undone and for spending, as [Unattended operation is a requirement](unattended-operation.md) set out. The server looks for new access in the change itself, whatever the upgrade note says. That rule guards against an honest mistake, and it is not a defence against a malicious official release. A breaking change ships with a tested migration that takes a backup first. A note that says `Auto-apply: no` must name an action that a person alone can take.

When a server cannot confirm the conditions, it applies nothing, tries again on later nights and asks a person after five.

## Alternatives considered

Keeping the person in place was the baseline. Between 15 and 22 December, 22 of 53 upgrade notes asked for one, and most of the 22 asked only for a review and a command. A review that is asked for that often is not a careful one, and a server whose owner is away falls behind.

Signing releases with a key of Machine's own would let a server verify a release without asking GitHub. It needs a key that somebody must hold and rotate, so it was not taken up here.

Letting a server read the result of the upgrade test directly was also considered. The result would come from the same workflow and the same account as the release, so it would add a step without adding protection.

## The reason

The owner accepted one risk in making this decision. A compromised Machine release process, or anyone else who can write to Machine, could reach every server without a person seeing the change. The wait and the test reduce that risk but do not remove it.

The wait gives time to notice a bad release and to put a hold on each server. The upgrade test shows that a server can take the release and keep its access, and it does not show that the release is harmless. The access guard still reverts an apply that locks the administrator out.
