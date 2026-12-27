# Quarantining one app

When one app is suspected of being compromised, or of being used to attack
others, the rest of the server should keep running while that app is taken
out of service, its evidence is kept intact, and its return is deliberate.
This page sets out that quarantine, step by step, and separates the drift a
server may correct by itself from the drift it must never overwrite.

**Status: design.** The steps have not yet been run on a test server. A person
carries them out by following this page. `scripts/server/quarantine-plan.sh`
prints the exact commands for a named app and changes nothing. A command that
carries the plan out will come later, as a reviewed feature, once each step has
been run on a test server.

Companion pages: docs/11 (incident response for the whole server), docs/15
(the release tree), docs/05 (the access model), docs/07 (the gateway) and
docs/09 (recovery).

## When to quarantine one app, and when to follow docs/11

Quarantine one app when the signs point at that app alone: a critical
vulnerability in its image that is being exploited, an unhealthy or
restart-looping container with no ordinary cause, unexpected outbound traffic
from it, or a report that its data has been exposed.

Follow docs/11 §2 for the whole server instead when the host, Caddy, the
gateway or the deploy path may be involved: an AIDE or audit alert on the
host, a changed release (`vps-release verify` failing), an unknown account or
key, or any sign that the intruder has left the app's container. The gateway
is never quarantined on its own, because that would take sign-in away from
every app; the plan refuses it.

## Printing the plan

On your computer, in the server repo:

```bash
bash scaffold/scripts/server/quarantine-plan.sh <app>
```

The plan reads the app's compose file and route snippet, the generated route
tables, the names (never the values) of its settings, and the Renovate
configuration. It prints, for that app, the containers, volumes, sites, roles
and member groups involved, then the numbered steps below with every command
filled in. It refuses a gateway, a name that is not an app folder, and an app
with nothing to quarantine. It runs no container command, reads no secret
value, uses no network and writes no file; `docker/tests/test-quarantine-plan.sh`
checks each of these.

## The steps

Each step is recorded in the incident log, with the time in UTC, as it is
done (docs/11 §1).

| Step | What it does | Where |
|---|---|---|
| 0. Before anything changes | Note who, when and why; check there is disk space for the copies | The box |
| 1. Freeze deploys | Stop the deploy timer and trigger, as docs/11 §2 step 3, so that no deploy starts the app again | The box |
| 2. Freeze and preserve | Pause the app's containers, then copy their state, image digests, journal, the access log, the release in use and each volume into a new evidence directory, and ship the logs off the box | The box |
| 3. Stop | Kill the app's containers | The box |
| 4. The quarantine commit | One signed commit takes the app out of the stack, renames its route snippet and deploy hook, stops Renovate updating it, and adds the record; deploys then resume | Your computer, then the box |
| 5. Withdraw credentials | Remove the app's member-reader token from the gateway, and revoke the outside credentials the app held | Your computer and each provider |
| 6. Reversal | Return the app only through another signed commit, with new secrets and a fixed image | Your computer |

### 1. Freeze deploys

Every deploy runs `docker compose up`, which would start a stopped app again,
and every executable `apps/*/deploy.sh` runs whether or not its app is in the
stack. Deploys therefore stay frozen from the first step until the quarantine
commit is on `main`. The freeze is server-wide, because the release tree has no
per-app hold today: `vps-release hold` skips one commit, not one app.

### 2. Freeze the app and preserve the evidence

Nothing is overwritten and nothing is analysed on the box. The plan creates
`/var/lib/vps-quarantine/<app>/<UTC time>/`, readable by root alone, and puts
into it:

- `docker inspect` of each container, its image ID and the registry digests
  that image carries, and `docker diff` of its filesystem;
- the container's own log, which Docker's local log driver keeps until the
  container is removed, and the lines the log export has already saved under
  `/var/lib/log-export/containers`;
- Caddy's access log, which records every request to the app's sites with the
  signed-in person;
- the release in use and the last twenty deploys;
- a tar of each of the app's volumes.

`docker pause` comes first, so the app can do nothing further while the copies
are made, and its processes, memory and connections stay as they were. The
plan then starts the log export, so the journal up to that moment is in the
Object-Locked bucket, and writes a checksum list. The directory is copied to
your computer and analysed there; the checksums go into the incident log.

A provider snapshot of the disk is taken as well when there is any doubt about
the host (docs/11 §2 step 1).

### 3. Stop the app

The plan kills the app's containers rather than stopping them gracefully, so
the app has no time to act. Its database recovers from that as from a power
cut, and its copy was already taken. The volumes stay. A container's tmpfs
ends with it, which is why the copies come first.

A service in the app's compose file with neither an image nor a build only adds
to a container another file defines, such as Caddy's mounts. The plan never
pauses or kills that shared container; the quarantine commit removes the
additions, and the next deploy recreates it without them.

### 4. The quarantine commit

One commit, signed by the person quarantining the app, does four things.

- It comments out the app's `include:` line in `docker-compose.yml` with the
  marker `QUARANTINED (docs/22)`, so the deploy removes the app's containers
  (`compose up --remove-orphans`) and leaves its volumes.
- It renames `apps/<app>/<app>.caddy` to `<app>.caddy.quarantined` and
  re-renders `.generated/`, so the app's sites, roles, open paths and member
  groups leave Caddy and the gateway's manifest. It renames `deploy.sh` to
  `deploy.sh.quarantined` for the same reason, because `vps-deploy` runs every
  executable hook it finds.
- It adds a Renovate rule with `"enabled": false` for `apps/<app>/**`, so no
  update for the app is proposed, merged or deployed.
- It adds `apps/<app>/QUARANTINE.md`, the record described below.

Deploys then resume, and the first one applies the commit. The plan ends the
step with a check that the app's containers are gone.

### 5. Withdraw what the gateway and outside services hold

Once the routes are out, Caddy no longer asks the gateway about the app's
sites, the gateway's admin pages no longer list its roles, and no break-glass
card opens its pages. The gateway's session cookie never reaches an app, and a
signed identity assertion is bound to one app and lasts 60 seconds, so no
person's session needs ending because of this app alone.

If the app reads members from the gateway, its `MEMBER_READER_TOKEN_<APP>` is
removed from the gateway's settings with `sops`, and the gateway is recreated.
If the app may have reached beyond its own container, "Sign out everyone" on
the gateway's admin pages ends every session, and docs/11 §5 applies to the
rest of the server.

Every outside credential the app held (an API key, a mail or storage key, a
repository token) is revoked at its provider. The plan lists the app's
settings by name, from its `.env.example` and its SOPS file, to make sure none
is missed.

### The record

Who quarantined the app, and when, is recorded in four places, none of which
the app can reach:

- the incident log, kept on your computer (docs/11 §1);
- the signed quarantine commit, which names its author and time and is
  verified before it deploys;
- the audit log of the commands run as root on the box, which the log export
  carries to the Object-Locked bucket;
- `apps/<app>/QUARANTINE.md`, which holds the time in UTC, the person, the
  reason, the incident log's reference, the evidence directory and its
  checksum list, and, once it returns, the outcome.

No secret value is ever typed on a command line on the box, because the audit
log records every command's arguments (docs/13).

### 6. Reversal

The app returns only through another signed commit, once the investigation has
found the cause and a fix is in place.

1. A fixed image is built and its digest noted. Every secret and outside
   credential listed in step 5 is replaced.
2. If the app's data may have been altered, its volume is restored from a
   backup taken before the incident window rather than reused (docs/09).
3. One signed commit restores the `include:` line, renames each `.quarantined`
   file back, pins the fixed digest, removes the Renovate rule, re-renders
   `.generated/` and adds the outcome to `QUARANTINE.md`, which stays as the
   record.
4. An app that reads members is given a new reader token on the gateway.
5. The evidence directory is kept until the incident is closed and its
   retention has passed (docs/11 §6), and is never deleted during the
   incident.

## Routine drift and security drift

A server drifts from its declared state for two quite different reasons, and
the platform must treat them differently.

**Routine drift** has an ordinary cause: a container that exited, a service
the last deploy did not recreate, a host setting that a newer scaffold
changes, a timer that missed its run. The declared state is the truth, and
putting the server back to it destroys nothing of value. The platform corrects
routine drift by itself: each deploy runs `compose up` to the release, the
nightly host apply brings the host to the deployed scaffold (docs/12), and the
conformance check reports a timer that has not run.

**Security drift** is a difference that could be the trace of an intrusion: a
file in the live release that no longer matches its manifest, a host file AIDE
reports that no package or deploy explains, a running container whose image
is not the one the release pins, a container or volume no release declares,
an account, key or sudoers entry nobody added, or a filesystem change inside a
read-only container. Correcting it would erase the evidence. The rule is that
security drift is **never overwritten automatically**: the evidence is
preserved first, as in step 2, a person is alerted by ntfy, and nothing puts
the server back until that person has looked.

| Signal | Kind | What the platform does today |
|---|---|---|
| A container has exited or is unhealthy | Routine, unless it recurs without cause | `vps-container-watch` alerts; the next deploy starts it |
| A host setting differs from the scaffold | Routine | The nightly host apply corrects it, except for the settings that wait for a person (docs/08 "Unattended updates") |
| A timer has not run | Routine | `vps-conformance` alerts weekly and after each host apply |
| A package or deploy changed files AIDE watches | Routine, because apt and signed deploys are the trusted channels | AIDE records the difference in the journal, which is exported, and alerts before it re-baselines |
| A watched host file changed outside apt or a deploy | Security | AIDE alerts every night until a person acknowledges it |
| A file in the live release differs from its manifest | Security | `vps-release verify` alerts daily |
| A sensitive configuration file was written | Security | auditd alerts in real time |

The AIDE re-baseline already follows the rule: every re-baseline is preceded
by a recorded check, so a change that slipped in beside a package update is
written to the exported journal before it is acknowledged.

Two gaps remain, and the executing feature should close both.

- **A deploy supersedes a tampered release.** A deploy exports a fresh release
  and switches to it, so a release that failed `vps-release verify` stops being
  live. The old release directory survives only until `vps-release prune`
  removes it. Proposed: a failed verify sets a root-owned latch, under which
  prune keeps the failed release and auto-deploy and the host apply wait for a
  person, with an ntfy message that says so.
- **Quarantine is not yet a state the server knows.** Today the freeze in step
  1 is the whole server's. Proposed: `vps-quarantine <app>`, root-owned on the
  box, carries out steps 0 to 3, writes a marker that `vps-deploy` honours so
  that no deploy starts that app or runs its hook, and leaves the rest of the
  server deploying as usual until the quarantine commit lands.

## What is still to be confirmed

These points are to be confirmed on the test server before the executing
feature is built, and the plan's wording follows whatever that shows.

- `docker kill` ends a paused container at once, without unpausing it first
  for a graceful stop.
- Whether the tmpfs of a paused container can be copied without running
  anything inside the container, and whether that is worth doing.
- Whether the new evidence directory under `/var/lib` raises an AIDE alert,
  and whether it should be excluded or left to alert as a record.
- Whether the server's backup still covers a volume whose app has left the
  stack. The evidence copy in step 2 does not depend on it.
