---
title: "Backbar has no teams, and each group that needs its own records runs its own copy of the app"
summary: "The decision of 14 December 2026 to remove teams from Interlock, Circuit and Machine, so that an app has one database and a campus or group is kept apart by a separate copy of the app."
weight: 52
date: 2026-12-14
status: accepted
supersedes: [team-model, team-storage, administrators-may-join-teams, no-push-from-interlock-to-circuit]
superseded_by: ""
decided-by: The platform's owner
lastmod: 2026-12-14
---

## The decision

On 14 December 2026 the owner removed teams from Backbar. An app has one database. An organisation with several campuses runs one copy of the app for each campus, and each copy has its own address, its own volume and its own role guard. Interlock signs no team claim and the roles manifest has no team line. Circuit keeps no records for each team, and Machine refuses the `scaffold-team` marker and no longer checks the team setting. Interlock, Circuit and Machine each remove their part in their own change, and Machine's goes first.

The public demonstration has no private records for each visit. All visitors share one set of fictional data, the demonstration server resets each demonstration app's data to its seeded state every 12 hours, and text a visitor submits is checked against a small word list before it is saved.

## Alternatives considered

Choosing the team by the address a request arrived on was assessed. It removes the signed team claim but makes the `Host` header decide isolation, and a team for each demonstration visit would need a wildcard certificate that the stock Caddy image cannot obtain. Keeping teams for the demonstration alone was also weighed, and the owner judged that the demonstrations do not need them.

## The reason

The owner valued teams for one thing, a separate database for each team, and a separate copy of the app gives that with no team code anywhere. Two copies of a small app measured 15 to 20 MiB of memory each. The faults found in two candidate apps while they were built sat in how an app learns its team, and the signed team claim was the one place an app depended on Interlock rather than on ordinary protocols.
