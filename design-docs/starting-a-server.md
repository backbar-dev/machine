---
title: Starting a server
summary: How a new server repository is made from the server template, how a fresh machine is brought up from it, and how the scaffold keeps the shared tooling the same on every server.
weight: 7
lastmod: 2026-12-06
---

## The server template

A new server begins as a private copy of `server-instance-template`, made
with GitHub's "Use this template" button. The copy already carries the
scaffold as a submodule, fetched over HTTPS as the release tree requires,
and everything a server repository needs before its first tool:

| Part | What it gives the new server |
|---|---|
| `docker-compose.yml` | The include list that assembles Caddy, the generated network wiring and each tool's compose file into one stack. |
| `apps/ntfy/` | The alert and deploy-signal service, included from the start. |
| `apps/auth/` | The sign-in gateway's wiring and the guard snippets, included once the gateway's settings are in place. |
| `apps/cms-auth/` | The content-editor broker, ready to include for a server that hosts editable sites. |
| `Caddyfile` | A near-empty file, because the routes live in each tool's snippet and the rendered bundle. |
| `secrets/` and `.sops.yaml` | The place for encrypted settings, and the list of keys each file is encrypted to. |
| `ansible/hosts.example` | The shape of the inventory, which holds the server's address and its choices and is never committed in plain text. |
| `.scaffold-server.yml` | The server's four choices for the shared CI, described below. |
| `renovate.json5` | Renovate's settings, including the list of first-party image namespaces. |

The template is copied once. Later improvements to the template itself do
not reach an existing server; improvements that every server needs are made
in the scaffold and travel with the pointer.

Each server also keeps a compliance pack in a `compliance/` folder, seeded
from the templates in the scaffold. The pack opens with a scope
determination, and its first tripwire is the first tool that holds
identifiable health information. That tool obliges the server to be hosted
in Australia, to require a second factor for administrators and to encrypt
its data at rest.

## Bringing a machine up

The scaffold's provisioning script takes a fresh rented machine to a
serving, hardened server in one command that can be re-run safely. It first
verifies the provider's image against Ubuntu's archive, reinstalling every
package and giving the server new SSH host keys, then runs the bootstrap
play as root once to create the deploy and admin accounts,
sets up the backup and log buckets, encrypts the repository's secrets to the
new server's key, has a person register the server's read-only deploy key,
then runs the full hardening play, installs the backup configuration,
deploys the stack, wires the alerts and the outside monitor, and finishes
with a strict smoke test. It asks for one thing: the provider's root
password on the first run. Creating the machine and pointing the DNS at it
are left to a person.

A new server deploys from the release tree from its first deploy, so the
server never holds a checkout of the repository. If the inventory names the
restricted mode, the server starts in it, and the site plays run as the
admin account from the beginning. The [host page](the-host.md) explains the
two access models.

A newer scaffold refuses to provision a server that lacks a control, rather
than leaving the control out quietly. A server without an alert channel, a
dead-man's switch or an off-server log archive stops the play with a
message, and each refusal can be overridden only by an explicit setting
that records the decision in the inventory.

## One set of tooling

Every check a server's CI runs and every operator script a server ships
lives in the scaffold. A server repository carries only thin copies that
GitHub or an operator needs to find in the repository itself.

| In the scaffold | In each server repository |
|---|---|
| The checks and operator scripts | A five-line stand-in for each, which runs the scaffold's copy |
| Reusable workflows holding the CI jobs | Short workflows that only say when to run, each calling the scaffold's workflow at the exact commit the submodule records |
| The canonical copy of every file a server must carry, and a manifest that says how closely each must match | The same files, and the server's own choices |
| The compliance-pack templates | The filled-in pack |

A check compares the server's copies with the scaffold's and fails CI on
any difference, naming the command that writes the correct copies. Because
each server's workflows call the scaffold at the submodule's commit, a
change on the scaffold's main branch reaches no server until that server's
pointer moves, and the move is reviewed in the server repository like any
other change. When Renovate moves the pointer, it runs the same command in
its branch, so the pull request arrives with the refreshed files.

The server's own choices sit in `.scaffold-server.yml`, which holds exactly
four settings: whether the server runs the gateway and so runs the gateway's
test suite in CI, which commit of the gateway that suite comes from, whether
first-party images must be traced to a passing build on their source
repository's main branch, and whether the server keeps its settings in SOPS.
A server whose own application signs its readers in, for example, sets the
first to false, because it runs no gateway.

## A new tool on the server

Adding a tool is a pull request in the server repository: a folder under
`apps/`, one line in the compose include list, the re-rendered Caddy
bundle and, for a tool with settings, its encrypted settings file. [Building
a tool](building-a-tool.md) explains what the author provides, and the
[server's own section](../server/_index.md) explains the rules for that
server.
