---
title: Building a tool
summary: How an author chooses between the app kit with its template and the static site template, and how the brand packs, the decisions checklists and the generated Caddy snippet join a new tool to a server.
weight: 6
lastmod: 2026-12-05
---

## Two starting points

The platform offers two templates for a new tool. Both are meant to be safe
to build on with an AI assistant: each carries an `AGENTS.md` that sets out
its rules in the form an assistant follows, and each has checks that fail on
the mistakes those rules forbid.

| | The app template, with the app kit | The static site template |
|---|---|---|
| Suits | A tool that stores records, takes input from people or calls outside services | Pages that people read: a handbook, a guideline collection, a department homepage |
| Built with | Go, htmx and Alpine, with SQLite for its data | Hugo with the Hextra theme, written in Markdown |
| Runs on the server as | Its own container, built by the app's CI and pinned by digest | Files built by the site builder and served by Caddy, with no container of its own |
| Access is declared in | The app's route list, where each route has one access level | `site.yaml`, where each section is public, protected, signed in or for emergency cards |
| Updates reach the server by | Renovate proposing each new image digest to the server, usually live within about fifteen minutes of a push | The site's webhook, which rebuilds the site on every push |
| Editing without code | None by default | An optional in-browser editor that saves changes in the editor's name |

The app template is a starting point that the author owns from the first
commit. The parts that must behave the same in every app come from the app
kit, a shared Go module that the app imports: reading the gateway's
identity, enforcing each route's access level inside the app as well as in
Caddy, the security headers, SQLite, outbound connections and webhooks. A
new kit release reaches every app through Renovate. The [app kit's
section](../app-kit/_index.md) and the [app template's
section](../app-template/_index.md) describe each in full.

The static site template gives each section a declared audience, and its
checks fail if any page would be shown to readers wider than its own. On a
public site, the build keeps protected pages out of the search index, the
sitemap and the navigation. The [static site template's
section](../site-template/_index.md) describes it in full.

If the tool needs to remember anything a person enters, the app template is
the right choice. If the tool is pages that a small group writes and many
people read, the static site template is the right choice. A tool built some
other way, such as an existing Python application, can still join a server
as a folder with its compose file and a hand-written Caddy snippet, provided
every container carries the scaffold's section 5 block.

## The brand packs

The brand packs give each organisation's sites and apps the same colours,
heading font, header motif, logo and icon. A site names its pack in
`site.yaml` and an app names it in `app.yaml`, and a neutral pack applies
until one is chosen. A change to a pack reaches each site and app through
Renovate at its next update. An organisation's own logo goes into a pack
only with that organisation's permission. The [brand packs'
section](../brands/_index.md) lists the packs.

## The decisions checklists

Each template carries a checklist of seven decisions in `docs/DECISIONS.md`.
The assistant goes through them with the author, one at a time, before it
writes the first page, and records each answer in `app.yaml` or
`site.yaml`. Each decision has a recommended answer, and the advice
throughout is to choose the narrower option when unsure, because opening a
page to more people later is easy but information that has been seen cannot
be taken back.

| Decision | App | Site |
|---|---|---|
| Who can reach each page, or the site as a whole | Yes | Yes |
| Whether the organisation’s network may open pages without sign-in | Yes, hard to undo | Yes, hard to undo |
| Who holds each role | Yes | Covered by the first decision |
| Who can see each record | Yes | Not applicable |
| What the tool keeps about people, or keeping patients out entirely | Yes, hard to undo | Yes, hard to undo |
| What leaves the server | Yes, hard to undo | Not applicable |
| Whether anyone needs a page without an account, through a break-glass card | Yes | Yes |
| Whether devices may keep copies of pages, and whether to show recently viewed pages | Not applicable | Yes |
| Who may edit the site | Not applicable | Yes |

The network decision is hard to undo. If guest Wi-Fi and staff computers
share a public address, a page opened to that address is also open to any
visitor using the guest Wi-Fi.

An app's data class decides what follows: an app that holds anything about a
patient cannot go into use until the server owner has recorded the
safeguards that health information needs.

## Joining a server

Neither template's author changes the server. The author finishes the tool,
and the server owner adds it in the server repository through a pull
request.

For an app, the template's `make generate` writes the app's Caddy snippet
from its route list. The snippet opens with lines that declare the app's
label and every role beyond the User role, such as an Administrator, and
then gives each route the guard that matches its access level. The server
owner copies the app's deploy folder into the server's `apps/` folder as it
is, pins the image by digest, adds its line to the compose include list,
sets its settings in the encrypted settings file, and re-renders the routes.
The snippet is never edited in the server repository; a change to an app's
access is made in the app and generated again.

For a site, the template's `make snippet` prints everything the server
owner adds: the site's entry for the site builder, the site block for
Caddy with its role lines and guards, and, if the site uses the editor, the
lines that let the content-editor broker commit to the repository. The
owner adds them, re-renders the routes, and adds the webhook on the site's
repository. Until the owner applies a new snippet, the server keeps the old
rules, so a section made more private in `site.yaml` is still served to the
wider audience until the server owner confirms the change.

In both cases the renderer turns the role lines into the gateway's table of
roles. Once the change is deployed, the gateway's admin pages list the new
tool with its roles, and the server owner gives each role to the people,
lists or domains that the author named. The [gateway's
section](../gateway/who-can-reach-what.md) describes how roles are given.
