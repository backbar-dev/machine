---
title: Glossary
summary: The names of Backbar's components and the words used for access, each with a one-sentence definition and the retired names that it replaces.
weight: 2
lastmod: 2026-12-09
---

This page defines each term that Backbar's pages use in a fixed sense. Each entry gives
one sentence of definition, then the names it replaces, then a note where the code or an
older page still uses the old name. The access words were decided on 8 December 2026 and
are set out in Interlock's [administration pages](../gateway/proposals/admin-pages/index.md).
Where this page and Interlock's code differ, the code is the source of truth, and the
notes below say where it differs today. A line that names a retired word carries the marker
that `scripts/check-retired-terms.py` allows; the rule is in the [decision records](decisions/_index.md).

## The components

[How it fits together](how-it-fits-together.md) shows where each component sits and which
repository holds it.

### Machine

Machine is the shared scaffold in `backbar-dev/machine`, which hardens the host, runs Caddy, deploys each change, backs up the data, ships the logs and holds the checks that every server's CI runs.

Replaces: "the scaffold", which remains the name of the `scaffold/` folder in a server repository and of the repository's own commands.

### Theatre

A Theatre is the one Git repository that describes a single server completely, made from the server template, and holding that server's choices and never shared logic.

Replaces: "the server repository", which pages may still use beside the new name.

### Interlock

Interlock is the sign-in gateway in `backbar-dev/interlock`, which signs people in with an emailed code and decides on every request whether the person holds a role that opens the page.

Replaces: "the gateway" and "the sign-in gateway", which older pages and the repository's name still use.

### Circuit

Circuit is the app kit in `backbar-dev/circuit`, the shared Go code that every app uses to read Interlock's identity, declare each route's access, set the security headers and keep its data in SQLite.

Replaces: "the kit" and "the app kit", which older pages and the repository's name still use.

### Gas

Gas is the app template in `backbar-dev/gas`, which gives an author the starting shape of an app that calls Circuit, copied once and never updated in place.

Replaces: "general", an earlier proposed name, and "the app template", which pages may still use beside the new name.

### Block

Block is the static site template in `backbar-dev/block`, which gives an author the starting shape of a static site whose access is declared in one file.

Replaces: "regional", an earlier proposed name, and "the static site template", which pages may still use beside the new name.

### Label

Label is the set of brand packs in `backbar-dev/label`, which holds appearance only, so that an app or a site picks its look by name.

Replaces: "the brand packs", which pages may still use beside the new name.

### Monitor

Monitor is an app that reads and shows evidence about the platform and never decides or changes anything.

Replaces: "Observatory", an earlier name for the same component.

### Induction

Induction is the `backbar` command and everything else that a person types, and it calls the interface of the pinned component and never reimplements that component's logic.

Replaces: none recorded.

### Instance

An instance is one Backbar server, which runs its own Gas apps and Block sites and is described by one Theatre.

Replaces: none recorded. "Server" and "deployment" are still used loosely for the same thing, and the first is the better word when the host alone is meant.

### Shared service

A shared service is an app that any server may run, built in its own repository, pinned by digest, configured in the server repository, and generic enough to hold no instance's content.

Replaces: none recorded. The site builder, the content-editor broker, the forms service and the Planka fork are shared services.

## The words for access

Access is credentialing plus roles. A person is first credentialed, which means that the Theatre
admits them to sign in as staff, as a visitor or as a guest. A person then holds roles in each app,
and each role names the source it comes through and the date it ends. Being credentialed gives no role
by itself, and joining a team credentials no one.

### Team

A team is a part of one organisation whose members hold their own roles in an app and see only their own records, under the organisation's administrators.

Replaces: "workspace", which Interlock used, "tenant", which Circuit used, and "bay", an intermediate name that lasted a day. <!-- retired-term-ok -->

Note: Interlock's rename (#248) covers the wire names `Remote-Team`, `@team` and the `team` claim, the stored data and the pages, and it still signs the deprecated `tenant` claim beside `team` during the transition. <!-- retired-term-ok -->
Today the code ties a team to one app, and the plan that lets a team span every app of the organisation that opts in has not been built. Circuit still says "workspace" and "tenancy" in its own interface, and its rename is outstanding. <!-- retired-term-ok -->
A team is not a boundary against the organisation's own administrators. A separate customer gets a separate Theatre.

### Group

A group is a set of people that an administrator puts together so that roles can be given to all of them at once.

Replaces: "list". <!-- retired-term-ok -->

Note: the code, the settings and the wire names outside the team rename keep "list" for now. The word is too common in prose for the retired-term check to refuse it.

### Trusted organisation

A trusted organisation is an organisation whose email domain makes a person credentialed as staff, because their address ends with that domain.

Replaces: "domain group". <!-- retired-term-ok -->

Note: the code still uses `DomainGroup` and the settings still use the old name. <!-- retired-term-ok -->

### Visiting

Visiting is the kind of sign-in for a person who is not staff but may sign in because they hold an app role or have just accepted an invitation.

Replaces: "member", used as the name of a kind of sign-in. "Member" now means only a member of a team.

Note: the session kind in the code is still `member`. A guest, who holds no role and signs in on an app that admits the public, is a separate kind and keeps its name.

### Group suspension

A group suspension removes access from a whole group, trusted organisation, network or public app at once, needs an administrator who has just confirmed with their authenticator, and lapses after 24 hours unless the server repository makes it permanent.

Replaces: "emergency brake". <!-- retired-term-ok -->

Note: suspending one person is a different act, which takes effect at once, lasts until an administrator lifts it and also refuses the person at sign-in. It keeps the word "suspension" and has no other name.

### Temporary role

A temporary role is a role that an administrator holds in a team for a limited time, eight hours by default and twelve at most, with a reason, so that the administrator can look into the team without joining it.

Replaces: "self-grant". <!-- retired-term-ok -->

Note: the audit records a temporary role as its own kind of change, and Interlock emails the team's leads and the other administrators. An administrator may also join a team as an ordinary member or lead, and the member list marks them, which is Interlock's decision of 8 December 2026 that withdrew the refusal that an earlier draft had made.
