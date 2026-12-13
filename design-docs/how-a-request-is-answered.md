---
title: How a request is answered
summary: The path of a request from the browser through Caddy and the sign-in gateway to an app or a built site, and the rules Caddy applies on the way.
weight: 2
lastmod: 2026-12-05
---

## Caddy first

Caddy is the only program on a server that faces the internet. It obtains
and renews a certificate for every site, answers over HTTPS, and sends each
request to the one `handle` block in the site's snippet whose path matches.
That block decides what happens next. A block may serve the request without
sign-in, ask the gateway first, or answer with files that Caddy holds
itself.

Caddy reaches each app over that app's private network. No app publishes a
port of its own, so a request cannot reach an app except through Caddy and
the rules in its snippet.

## The guards

A guarded block names the app, the role its paths need and, for an app, the
app's address. The scaffold defines the guards; the gateway's repository
supplies the copy that every server carries.

| Guard | What Caddy does after the gateway admits the person |
|---|---|
| `role` | Passes the request to the app, with the person's identity and roles in three headers. |
| `role_gate` | Lets the site's own handler answer, usually Caddy serving the files of a built site. |
| `role_gate_person` | Does the same as `role_gate`, but only for a person who has signed in. The gateway never admits a request to such a page on the strength of its network address alone, and a break-glass card is sent to the gateway's no-access page. |
| `role_redir` | Redirects to the target the snippet names. |

Before Caddy asks the gateway, the guard deletes any identity header that the
browser sent, so a visitor cannot claim to be someone else by writing the
header themselves. When the gateway admits the request, Caddy copies the
gateway's values into those headers and removes the gateway's session cookie
before the request reaches the app. An app therefore trusts the identity
headers and never sees a cookie that would open other tools.

The gateway gives one of three answers: admit, send the person to sign in, or
show a page explaining that the person is signed in but holds no role here.
The [gateway's section](../gateway/how-it-works.md) explains how the gateway decides,
and [who can reach what](../gateway/who-can-reach-what.md) explains how roles
are given to people, lists and networks.

## Open paths and public sites

A path that anyone may open, such as a landing page, a privacy page or the
stylesheets, is declared with a marker that gives the reason in words. Caddy
serves it without asking the gateway, and still deletes any identity header
the browser sent. A whole site may also be public, such as a sign-in page or
a webhook receiver that checks its own token; its snippet carries the same
kind of marker with a reason. The renderer refuses an open path that has no
reason, and the reasons appear in the gateway's table of who can reach what.

A site that is public apart from a few sections guards each section in a
block of its own and leaves the catch-all block open. Each guarded section
must name both its exact path and everything below it, because the open
catch-all would otherwise answer the paths beneath a guarded page.

## A built site

The site builder publishes each site into a volume that Caddy mounts read-only.
Caddy serves the files itself, behind `role_gate` or `role_gate_person` for
the sections that need sign-in, so the builder never handles a reader's
request. The builder's own web address receives only the webhooks from
GitHub and serves a status page. The [site builder's
section](../orchestrator/_index.md) describes the build itself.

A site with the in-browser editor sends the editor's saves to the
content-editor broker. The broker runs as an app on the server, signs the
editor in through the gateway, and commits each change to the site's
repository in the editor's name. The
[content editor's section](../editor/_index.md) describes it.

## Which gateway answers

Most servers run one gateway, and every guarded site asks it. A server that
hosts two unrelated domains, each managed by its own people, can run a second
gateway for the second domain. The renderer places each site with the
gateway whose domain covers the site's host and writes that gateway's name
into the site's block, so a guard always asks the gateway of its own site.
Each gateway keeps its own sign-ins, roles, administrators and records, and
its cookie is scoped to its own domain, so neither gateway can see the
other's visitors.

## The checks on the routes

The renderer refuses a snippet whose rules it cannot state exactly: a guard
that names a role the snippet does not declare, an app with no guard for its
User role, two blocks whose paths overlap with different rules, a path given
as a pattern that the gateway's table could not list, or one of the older
guards that the gateway no longer accepts.

After every deploy, the deploy wrapper asks the local Caddy for the root of
every site. A guarded site must send the request to the gateway's sign-in
page, and must still do so when the request carries a forged identity
header. A public site must answer without a server error. A failed check
alerts and fails the deploy, as [How a change reaches a
server](how-a-change-reaches-a-server.md) describes. A separate route check,
run by hand, requests every path that each site declares and fails if a
guarded path is served without sign-in or an open path is sent to sign in.
