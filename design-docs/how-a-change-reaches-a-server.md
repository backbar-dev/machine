---
title: How a change reaches a server
summary: The path from a signed push to running containers, how root verifies and exports each release, how Renovate keeps images and the scaffold current, and how the server applies its own host layer unless a person must act first.
weight: 3
lastmod: 2026-12-06
---

## Two lanes

A change to a server travels by one of two lanes. Both are automatic, and
the host lane stops for a person when the change asks for one.

| Lane | What travels by it | How it is applied |
|---|---|---|
| Compose and Caddy | App images, routes, encrypted settings, the Caddy base, the route renderer and the scaffold pointer itself | A push to the server repository's main branch deploys within a minute or two, through the release tree described below. |
| The host | Hardening roles, timers, host scripts and the deploy wrapper | The server runs the site play itself in a nightly window, from the release it is running, unless an upgrade note says a person must act first. |

Every upgrade note in the scaffold's `upgrading.d/`, one file per change,
carries one line that says
whether a server may apply it unattended: `Auto-apply: yes`, or
`Auto-apply: no` followed by the action a person must take, such as a new
setting the inventory must supply or a one-way migration. The scaffold's CI
refuses a note without that line, a change to the roles that adds no note, and
a note that asks a person only to review the change.

Each night at 13:10 UTC, which is late evening in eastern Australia and
clear of the backups, the security updates and the reboot window, the
server compares the scaffold its last site play applied with the scaffold it
has deployed. If they match, nothing happens. If they differ, the server
reads the upgrade notes between the two. When any note says a person must
act, the server sends one "Host play needs you" alert naming the actions,
and waits. It does the same when the change adds access, or when it alters the
files that guard the server and does not come from an official release. Such a
release must also be at least 3 days old, and until then the server waits
without an alert. A server that should always run the latest release sets that
wait to 0 days in its inventory, which a person approves once. Otherwise the
server takes the lock that every site play takes, so that
a play started from a laptop can never overlap it, and runs the play
against itself from the verified release, first as a dry run and then for
real. A failure raises one alert with the lines that failed, and the server
does not try that scaffold again until a newer one is deployed or a person
asks it to.

The inventory the play needs lives in the server repository beside
everything else: the ordinary settings in a tracked file, which CI checks
for completeness and for anything that looks like a secret, and the secret
ones encrypted with SOPS, as described under "Settings and secrets" below.
The server decrypts them only for the length of the play.

After each apply, and weekly, a conformance check compares the server with
what the deployed scaffold says it should be running: each timer that
should exist is installed, enabled and recent enough, the backups, their
verification and the restore drill have run on time, and the host layer
matches the deployed scaffold. The check is read from the deployed release,
so it is always the current version even while the host layer is behind. A
failure raises an alert, and the weekly digest carries the summary.

## From push to deploy

A server repository's CI runs on every pull request and on every push to
main. The checks come from the scaffold, so they are the same on every
server: the image pins, the rendered Caddy bundle against its sources, the
section 5 rules on every container, a smoke test that starts the stack, the
gateway's own test suite against the server's guards, a container scan,
a secret scan, and a check that the encrypted settings really are encrypted.

When a commit reaches main, a small workflow sends a ping to an unguessable
topic on the server's own ntfy. A service on the server listens on that
topic and starts the deploy. The ping carries no authority: it never says
what to deploy, only that the server should look now, so a forged or
repeated ping can cause at most a fetch that finds nothing new. A daily
timer starts the same deploy in case a ping is missed.

## The release tree

The deploy runs as root, one deploy at a time, and uses only files that root
owns. The account that people use to deploy cannot write to anything the
deploy reads.

1. Root fetches the server repository into a mirror of its own, with a
   read-only deploy key that only root can read.
2. Root takes the fetched tip as the commit to deploy and verifies its
   signature against trust stores that only root can change. A commit signed
   by an operator's registered key passes, and so does a merge made by
   GitHub itself. An unsigned commit is refused, and the refusal raises an
   alert.
3. Root refuses a commit that does not descend from the last one deployed,
   so an older signed commit cannot be brought back by moving the branch.
4. Root fetches the scaffold commit that the verified commit records, and
   exports both into a new release directory, every file root-owned.
5. Root decrypts the encrypted settings into the release, as described
   below, and installs the backup settings.
6. Root pulls the new images while the old release is still running, so an
   unreachable registry fails the deploy with nothing changed.
7. Root reads the declaration each image carries, without running the image,
   and compares it with what the server allows, as described under "What an
   image may ask for" below. An image that asks for more is held back, and
   the rest of the deploy goes ahead.
8. Root switches the link `/opt/deploy` to the new release in one rename, so
   the server never runs a half-updated tree.
9. Root runs each app's deploy hook, then runs the settings check of each app
   that asks for one and is about to be replaced, against the new image.
   Root brings up only the services whose settings or mounted files changed,
   leaving out any app whose check failed and any image held back in step 7,
   and waits for them to become healthy.
10. Root asks the local Caddy for every site and checks that each answers as
    its access rules declare.

The current release and the two before it are kept. If anything fails
before the switch, the previous release is still live and nothing has been
restarted. A release never changes after it has been exported, and a daily
check compares the live release with the record made when it was prepared.

## What an image may ask for

An app built with the platform's kit carries a declaration in its image:
the class of information it holds, the outside services and mail server it
sends information to, its card roles and card pages, the groups whose
members it reads, and the pages it opens without a sign-in. The digest
covers the declaration, so it cannot change under a pin that a person
reviewed. The server compares the declaration with what its repository
already records: the server's data class in its inventory, a lower class for
one app where the owner has set one, the hosts each app may reach, and the
card roles and card pages each app's routes grant.

| What the new image does | What happens |
|---|---|
| Was built while one of the app's hard-to-undo decisions was still provisional | The image is held back, with no setting to turn this off. |
| Declares a higher data class than the server or the app allows | The image is held back. |
| Lacks card roles or card pages that the server grants it | The image is held back. |
| Sends information to a host the server has not listed for it | A warning, until the server enforces its outbound lists; then the image is held back. |
| Carries no declaration, from one of the owner's own repositories | A warning, until the server enforces image signing; then the image is held back. |
| Carries a declaration that cannot be read | The image is held back. |
| Differs from the server in anything else | A warning. |

A held image changes nothing on the server: the app keeps the version it was
running, or stays stopped if it was not running, its deploy hook is skipped, and the rest of the deploy
goes ahead. One alert names the app and the reason. The server repository's
CI makes the same comparison on every pull request, so Renovate does not
merge a digest that the server would hold back. Without signed images, the
check catches an honest change that nobody set the server up for; once
images are signed, the signature covers the declaration as well, and the
check becomes a control.

## When a deploy goes wrong

If an app's settings check in step 9 fails, root does not replace that app's
containers, and the running version keeps serving. The rest of the deploy
goes ahead, and one alert names the app and quotes the problem the check
found. On 2026-10-31 a rate limit written in the wrong form stopped the
sign-in gateway, and every gated site with it, for about eight minutes. The
gateway now carries this check, so the same mistake leaves the running
gateway in place. The next commit that corrects the setting is deployed as
usual.

If the checks in step 10 fail and the deploy changed only routes,
configuration or settings, the wrapper switches back to the previous
release, brings it up, checks it, and holds the failed commit so that the
next automatic deploy does not bring it straight back. One alert names the
failing sites and says that the previous release is live again.

If the deploy changed an image or a deploy hook, the wrapper does not roll
back by itself. A new image or hook may already have migrated data in a way
that the previous release cannot read, so the deploy stays live, the alert
gives the reason, and the operator decides between rolling back and fixing
forward. An operator can roll back at any time with one command, which needs
no access to GitHub.

## Settings and secrets

Every app's settings live in the server repository, encrypted with SOPS to
age keys. Each server has its own key, held by root on that server alone.
The owner holds a second key for editing, and a third key for recovery is
kept offline. No private key is ever placed in a repository, in CI or on the
update bot. A setting is changed on the owner's laptop with a helper script
that never prints the value, then committed, signed and pushed. The deploy
decrypts each file into the release, readable by root alone, and compose
recreates the app whose settings changed. If any file fails to decrypt, the
deploy stops before any container is touched.

Because the settings travel in signed commits, every change to a secret has
an author, a date and a history, and a rebuilt server needs only the
repository and one of the owner's keys. One production server has not yet
adopted SOPS and still keeps its settings on the server.

## Renovate

Renovate, run by a self-hosted runner for the whole fleet, keeps the pinned
images and the scaffold pointer current. It opens a pull request for each
new image digest and each scaffold commit, and the server's CI checks each
pull request.
When every check has passed, a workflow in the server repository merges the
pull request, provided Renovate marked it for automatic merging, and the
merge deploys like any other push. A version bump waits three days before
Renovate proposes it, so that a poisoned release can be withdrawn upstream
first. A digest bump of an image has no such wait in Machine, because Renovate
cannot date every digest. GitHub Actions updates are staged, because an action runs with the
workflow's token and secrets. A new Actions release waits 14 days and then
merges by itself once every check has passed, each in a pull request of its
own. A moved Actions tag is an exceptional supply-chain signal, so we
escalate it (level 4), don't automate it: a person reads and merges that
pull request. In Machine itself, Renovate proposes a digest update of an
image a workflow runs 14 days after the last push of its tag on Docker Hub,
and a person merges it. An image that Renovate has no date for stays on the
Dependency Dashboard until a person asks for the update. An image that is
pushed more often than every 14 days never becomes due, and shows only there.

When Renovate changes a file under `.github/`, the merge gate accepts only new
pins: an action's commit and version, or an image's version and digest. The
action or image must stay the same. A scaffold bump on a server also changes
the workflows that the server copies from Machine. The gate accepts those when
each is exactly the copy at the new commit, and that commit is on Machine's
`main` and newer than the one before. Any other change by Renovate there, such
as a new runner version, waits for a person. The rule does not apply to a
person's own pull request.

The gate also leaves to a person any Renovate pull request that changes a
server's access summary, which is `route-access.tsv` or an `app-roles.tsv` under
`.generated/`. Every bot's pull requests follow the rules for Renovate's.

A first-party app reaches the servers faster. When the app's CI publishes a
new image, it asks the runner to run Renovate across the server
repositories at once, and the new digest is usually live about fifteen
minutes after the app's push. A server whose first-party image has been
waiting longer than it should raises an alert.

When Renovate moves the scaffold pointer, it also refreshes the files that
every server carries from the scaffold, as [Starting a
server](starting-a-server.md) explains, so the pull request arrives
complete.

The scaffold also publishes a dated release, such as `v2026.12.05`, each
time a commit changes something a server uses, CI passes on it, and a virtual
server on the last release has upgraded itself to it. The
release notes list the upgrade notes added since the last release, with the
actions a person must take first. Every server takes each release once
GitHub published it 3 days earlier, with no setting of its own. The demo server
takes each release as soon as it is published, so that a fault shows there
first.

## What is trusted rather than checked

Anyone who can merge to a server repository's main branch can run code as
root on that server, because the deploy runs each app's hook as root. The
signature check moves part of the guard onto the server itself, but a merge
made through GitHub's own interface carries GitHub's signature whoever made
it. The security of the GitHub accounts and tokens with write access is
therefore part of each server's security, and the scaffold's access-model
document says so plainly.
