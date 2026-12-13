---
title: How it fits together
summary: The layers from the shared scaffold to a single tool, what runs on every server, and one diagram of the parts.
weight: 1
lastmod: 2026-12-09
---

## The layers

A server is assembled from three layers, and each layer has one home.

| Layer | Where it lives | What it holds |
|---|---|---|
| The scaffold | `vps-base-template` | The Ansible roles that harden and equip the host, the base Caddy service and its renderer, the deploy wrapper and release tree, the backup, log-export and alerting jobs, the audits, the checks that every server's CI runs, and the detailed runbooks. |
| The server repository | One repository per server, made from `server-instance-template` | The tools that server runs, the Caddy snippet of each tool with its roles, the encrypted settings, the backup definitions, the inventory's choices and the filled-in compliance pack. |
| A tool | Its own repository | The tool's code and its container image, or the pages of a static site. An app made from the app template also carries its own Caddy snippet, generated from its routes. |

The scaffold sits inside each server repository as a Git submodule called
`scaffold/`. The server repository therefore records the exact scaffold
version that the server runs, and a fix to the scaffold is made once, in the
scaffold's repository, then reaches each server when that server's pointer
moves. Nothing under `scaffold/` is edited from a server repository.

A tool reaches a server as a folder under `apps/` in the server repository:
a compose file, an example settings file and a Caddy snippet. An app's image
is built and published by the app's own repository, and the server pins it
by digest. A static site is not a container at all. The site builder, which
is itself one of the apps, builds it from its repository and Caddy serves
the result.

## What runs on every server

Every server runs Ubuntu, Docker and Caddy. Caddy is the only program that
publishes a port, and it holds the certificates for every site on the
server. Each tool runs in its own container, and most servers also run the
sign-in gateway, a small ntfy service for alerts and the deploy signal, and
the site builder when the server hosts static sites.

Several servers use the scaffold today. One of them runs no scaffold
gateway, because its own application signs its readers in and also guards its
project board. Another runs two gateways, one for each of the two domains it
serves, as the scaffold's [second-gateway design](how-a-request-is-answered.md)
allows.

## The parts in one picture

The diagram shows where each component sits. The repositories on the left
are where people make changes. The server on the right is what visitors
reach.

```mermaid
flowchart LR
  subgraph GitHub
    scaffold["Scaffold<br/>vps-base-template"]
    template["Server template<br/>server-instance-template"]
    serverrepo["Server repository<br/>apps, roles, encrypted settings"]
    gatewayrepo["Gateway<br/>vps-scaffold-auth"]
    apprepo["App made from<br/>vps-app-template + vps-app-kit"]
    siterepo["Site made from<br/>vps-static-site-template"]
    brands["Brand packs<br/>vps-site-brands"]
  end
  template -- "copied once" --> serverrepo
  scaffold -- "submodule pointer" --> serverrepo
  gatewayrepo -- "image pinned by digest" --> serverrepo
  apprepo -- "image pinned by digest" --> serverrepo
  brands --> apprepo
  brands --> siterepo
  subgraph Server
    caddy["Caddy"]
    gateway["Sign-in gateway"]
    app["App containers"]
    builder["Site builder"]
    files["Built sites"]
    editor["Content-editor broker"]
  end
  serverrepo -- "signed push, release tree" --> caddy
  visitor(("Visitor")) --> caddy
  caddy -- "may this person open this path?" --> gateway
  caddy --> app
  caddy --> files
  caddy --> editor
  siterepo -- "webhook on push" --> builder
  builder --> files
  editor -- "commit in the editor's name" --> siterepo
```

## Where a new piece belongs

Logic that must agree with what a server or an app actually runs belongs in a
component that is pinned by version, because pinning keeps a check and the
thing it checks in step. A template is copied once and is never updated in
place, so durable logic placed in a template drifts in every copy. A template
therefore holds only the starting shape and calls the pinned components.
The one softening is the server template's managed files: the manifest in
`server-files/` lists the files that `check-server-files` holds equal to the
scaffold's copy, and its `--fix` rewrites them, so those files do not drift.
Every other file in a copy is the copy's own from the day it is made.

| Component | Repository | How it is pinned or copied | What it owns |
|---|---|---|---|
| Machine | `vps-base-template` | Pinned by each server's `scaffold/` pointer | The host, the deploy, the checks that every server's CI runs, and the operator scripts. |
| Circuit | `vps-app-kit` | Pinned by each app's `go.mod` | The runtime behaviour that apps share. |
| Interlock | `vps-scaffold-auth` | Pinned by the gateway image digest in each server | Identity and access, and the signed headers that apps trust. |
| Label | `vps-site-brands` | Pinned as a module by each app and site | Appearance only. |
| Monitor | `backbar-dev/monitor` | An app, pinned by its image digest | Reading and showing evidence, and never deciding or changing anything. |
| Induction | `backbar-dev/induction` | Installed by the person who uses it | Everything a person types, in the `backbar` command. |
| Gas | `vps-app-template` | Copied once | The starting shape of an app, which calls Circuit. |
| Server template | `server-instance-template` | Copied once | The starting shape of a server repository. |
| Block | `vps-static-site-template` | Copied once | The starting shape of a static site. |
| Theatre | One repository per server | Made from the server template | That server's choices, and never logic. |

Anything a person types lives in Induction. Induction calls the interface of
the pinned component and does not reimplement its logic. The first example
is the `server-push` helper in Machine, which `backbar push` will wrap.

Backbar is the platform, which means the named parts above. Each VPS is a
Backbar instance: the four enrolled production servers and the demonstration
server at backbar.run. Each instance is a Theatre, one server repository that
runs its own Gas apps and Block sites, and those apps and sites belong to the
instance and not to the platform. Some instances still run apps that are not
built on Gas yet, such as the earlier Python versions, the Planka fork and
an existing site's Django app. They are on the way to becoming Gas or Block apps
over time, and a superseded app's repository stays live until its replacement
is built. Personal projects outside these instances are not part of the estate.
The remaining repositories fall into six categories, and each category has one
rule.

| Category | Examples | Rule |
|---|---|---|
| Shared services | `hugo-orchestrate` (the site builder), `cms-auth` (the editing broker), `submissions` (forms), `kanban-gateway-signin` (the Planka fork), `monitor-collector` | A shared service is an app that any server may run, built in its own repository, pinned by digest and configured in the server repository. It stays generic and holds no deployment's content. |
| An instance's apps | Application repositories created from Gas or native application sources | An app belongs to one instance, is built from Gas and Circuit in its own repository, and is pinned by digest in that instance's server repository. |
| An instance's sites | Static site repositories and each organisation's private brand pack | A site holds data and never logic. Each organisation’s name and marks stay in the private packs and never enter the public Label. |
| Fleet automation | `renovate-runner`, `uptime`, Machine's drillbox | Automation outside the servers may open pull requests or report, holds no production authority, and runs any check of a server from outside that server. |
| Evidence and demonstration | `examples`, `build-journal`, `monitor`, `website`, `backbar-run-server` | These show what the platform does. The private `*-history` repositories are pre-publication mirrors, scanned before anything goes public. |
| Knowledge | The charter, the design docs, `AGENTS.md` and the runbooks | Anything an agent needs in order to act correctly lives in a repository and never only in one agent's memory. The design-docs sites publish it. |

An agent deciding where a new piece goes can ask three questions in order.
If the piece must agree with what a server or an app runs, it goes in
Machine, Circuit or Interlock, whichever owns that job. If a person types it,
it goes in Induction as a call to that component. If it is a choice about one
server, it goes in that server's repository, and if it is only a starting
shape, it goes in a template.

## How the tools are kept apart

The scaffold applies the same rules to every container, drawn from section 5
of the CIS Docker benchmark. Each container runs as an unprivileged user,
loses every Linux capability it does not need, cannot gain new privileges,
has a read-only root filesystem with named places it may write, and has
limits on memory and on the number of processes. A container is never
privileged and never sees the Docker socket. The server's CI checks the
declared compose files against these rules before a change is merged, and
the on-server audit checks the running containers again.

The scaffold also generates the networks. Each app gets one private network
that only it and Caddy share, so one app cannot reach another app's
backend, and cannot present itself to another app as Caddy. An app that has
its own database talks to it over a further private network that the app
defines. The compose audit fails if two apps ever share a network that Caddy
can reach.

## The generated Caddy bundle

Caddy's configuration is assembled, not written by hand. Each app's snippet
lives in its own folder, and the scaffold's renderer combines every snippet
into one bundle, adds the same defaults to every site (an access log that
removes tokens from addresses and records who made each request, a baseline
of security headers, the static-asset cache rule and the name of the
gateway that guards the site), and writes the network wiring
beside it. The renderer also writes the tables that the gateway reads: each
app's roles and the paths each role opens, and a table of who can reach each
site. The bundle is committed like a lock file. CI fails if the committed
bundle differs from what the renderer would produce, so a route on the
server is always one that a person has reviewed.

The renderer refuses a snippet whose access rules it cannot state exactly,
such as a guard that names an undeclared role, two handles whose paths
overlap with different rules, or a public path with no recorded reason.
[How a request is answered](how-a-request-is-answered.md) describes the
guards, and the [gateway's section](../gateway/who-can-reach-what.md)
describes how roles are given to people.
