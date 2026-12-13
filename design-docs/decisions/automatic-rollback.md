---
title: "A failed deploy rolls itself back, and a change that cannot be reversed is not applied unattended"
summary: "The decision of 10 December 2026 that a deploy is rolled back when its health wait fails or when a ten-minute watch finds a fault, that only a release that has run on the server is returned to, and that a change declared incompatible waits for a person."
weight: 71
date: 2026-12-10
status: accepted
supersedes: []
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-10
---

## The decision

On 10 December 2026 the owner approved automatic rollback as part of hands-off maintenance, and the following rules are in Machine's `vps-deploy`. They extend the rollback that already followed a failed acceptance probe (the release tree guide, section 4).

- A failed health wait is handled by the same rule as a failed probe. When the new release's containers do not become healthy, `vps-deploy` switches back to the previous release, brings it up, holds the failed commit so the poll does not try it again, and sends one ntfy notice that names what was rolled back and why.
- After a deploy passes its health wait and its probes, a watch repeats the probes, and looks for containers that are restarting, unhealthy or have restarted since the deploy, at 2, 5 and 10 minutes. A fault found by the watch is rolled back and held in the same way. The watch checks that the live release is still the one it was started for, under the deploy lock, so it never acts on a newer deploy. It waits briefly for the lock and gives up quietly, and it stands down for a release that has been live more than 30 minutes. It counts only restarts that happened after the deploy.
- A rollback returns only to a release that has come up on the server. A release that was switched to and never became healthy is skipped.
- Whether a rollback is allowed has not changed. It is refused when a deploy hook changed, or when a service whose image changed does not declare `vps-scaffold.deploy.migration` as `none` or `compatible`. The deploy then stays live, the commit is held and the notice says why.
- The unattended deploy (`--auto`) does not apply a commit that changes the image of a service declaring `incompatible`. It holds the commit and sends one notice that names the service and the one command, `sudo vps-deploy`, that applies it.

Ten minutes is the length of the watch. A release that starts cleanly and then fails usually does so within a few restart cycles or at its first scheduled job, and a longer watch would only repeat the daily checks. The deploy engine `deployd` keeps its own checks and does not start the watch.

## Alternatives considered

A watch that runs for an hour was set aside, because it holds a transient unit open for no gain over the daily checks. A watch built as a separate health system was set aside in favour of the existing acceptance probes. A new upgrade-note mechanism for irreversible changes was set aside, because the migration declaration on each service already says whether the previous version can read the data. Refusing a service that declares nothing was set aside too, because it would stop every routine image update from an app that has not yet made a declaration.

## The reason

The rule for [unattended operation](unattended-operation.md) is that inaction must not leave a server worse off. A release that fails its health wait or fails soon after used to stay live until a person noticed, and the previous release was already on the disk. The limits follow what a rollback cannot undo. A migration that has already run, a changed volume or a Postgres major version cannot be reversed by switching images, so the declaration on the service decides, and a change declared incompatible is the one case where the owner asked for a person.
