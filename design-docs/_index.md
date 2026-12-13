---
title: The platform
summary: Backbar and its components, which together run each department's web tools on one small, hardened server per department.
status: live
contact: The platform's owner
decided-by: The platform's owner
lastmod: 2026-12-09
---

The department's web tools run on Backbar, a platform that one person built
and looks after so that a small organisation can run small, secure and
inexpensive apps built largely with AI help. Each department, or each outside
project, has one rented server of about two gigabytes of memory, and that
server is a Backbar instance. Every server is described completely by its own
Git repository, called a Theatre, and every one of those repositories is
built on Machine, the shared scaffold. Machine hardens the operating system,
runs the reverse proxy, deploys each change, backs up the data, ships the logs
off the server and raises the alarm when something goes wrong. Around Machine
sit Interlock, the sign-in gateway, the site builder, the kits that authors
use to build new tools and sites, and a few supporting services.

These pages explain how the parts fit together. Each component also has its
own section on this site, written from its own repository, and the catalogue
below links to each one. The pages are written for someone who is
comfortable with terms such as container, reverse proxy and Git but has not
read the code.

## The components

| Component | What it does | Repository | Section |
|---|---|---|---|
| Machine, the scaffold | Holds everything that is the same on every server: the hardening of the operating system, Caddy, the deploy wrapper, backups, log export, alerts, audits and the checks that each server's CI runs. | `backbar-dev/machine` | These pages |
| The server template | Gives a new server repository its folder layout, its CI, the gateway's wiring and the compliance-pack templates, with the scaffold already attached. | `backbar-dev/theatre` | [Starting a server](starting-a-server.md) |
| Interlock, the sign-in gateway | Signs people in with an emailed code and decides, on every request, whether the person holds a role that opens the page. | `backbar-dev/interlock` | [The sign-in gateway](../gateway/_index.md) |
| The site builder | Builds each static website from its Git repository on every push and swaps the new version in whole. | `uppertoe/hugo-orchestrate` | [The site builder](../orchestrator/_index.md) |
| Circuit, the app kit | Supplies the shared Go code that every new app uses to read the gateway's identity, declare each route's access, set the security headers and keep its data in SQLite. | `backbar-dev/circuit` | [The app kit](../app-kit/_index.md) |
| Gas, the app template | Gives an author a working Go app built on the kit, with its checks passing, its Caddy snippet generated and its design docs started. | `backbar-dev/gas` | [The app template](../app-template/_index.md) |
| Block, the static site template | Gives an author a Hugo website whose access is declared in one file, with an optional in-browser editor. | `backbar-dev/block` | [The static site template](../site-template/_index.md) |
| Label, the brand packs | Hold each organisation's colours, fonts, header motif and logo, so that a site or app picks its look by name. | `backbar-dev/label` | [The brand packs](../brands/_index.md) |
| The content-editor broker | Lets editors who have no GitHub account save changes to a site, signing them in through the gateway and committing in their name. | `uppertoe/cms-auth` | [The content editor](../editor/_index.md) |
| The Planka fork | Signs people in to the Planka project boards from the gateway's identity instead of a password. | `uppertoe/kanban-gateway-signin` | [The project boards](../planka/_index.md) |
| Theatre, the server repositories | Describe one server each: its tools, their roles, its encrypted settings, its backup definitions and its filled-in compliance pack. Each server that uses the scaffold has a repository of its own. A server whose own application signs its readers in can use the scaffold without the gateway. | One per server | [The server](../server/_index.md) |

## The pages

[How it fits together](how-it-fits-together.md) sets out the layers, from the
shared scaffold to a single tool, and shows the parts in one diagram.
[How a request is answered](how-a-request-is-answered.md) follows a request
from the browser through Caddy and the gateway to an app or a built site.
[How a change reaches a server](how-a-change-reaches-a-server.md) follows a
signed push through the release tree to running containers, and explains how
scaffold updates and Renovate's updates travel.
[The host](the-host.md) covers the operating system's hardening, the memory
slices, the alerts and the audits. [Backups and logs](backups-and-logs.md)
covers the encrypted backups, the monthly restore drill and the off-server
log archive. [Building a tool](building-a-tool.md) helps an author choose
between the app kit and the static site template, and explains how a new
tool joins a server. [Starting a server](starting-a-server.md) explains how a
new server repository is made and how the scaffold's shared tooling stays the
same on every server.
[The glossary](glossary.md) defines the names of Backbar's components and the
words used for access, and lists the retired names that each one replaces. The
[decision records](decisions/_index.md) keep each platform decision with its
date, its alternatives and its reason, and say how a record is marked once a
later decision replaces it.

## Work still open

These items are recorded in the scaffold's own documents and are listed here
so that there is one list.

- The second phase of the secrets design, in which the most valuable secrets
  move from environment variables to files mounted into only the container
  that needs them, has not been built.
- The checkout layout, which the release tree replaced, is still in the
  scaffold. The provisioning and restore orchestrators no longer use it
  (2026-12-06), and it is removed once a rebuild drill has passed on the
  release tree.
- The route check requests every declared path without signing in and
  confirms that each guarded path sends a stranger to sign in. The check
  cannot yet sign in with each role to confirm that the right people are
  admitted, because it has no way to create a test session.
