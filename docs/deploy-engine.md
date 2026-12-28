# 19 — The deploy engine

Status (2026-12-24): a new server deploys with this engine. The owner decided
on 14 December 2026 that it replaces the shell wrapper, so the example
inventory sets `deploy_engine: deployd`. An existing server keeps the engine
it has, because no update changes this setting. Existing servers move one at
a time, each with the owner's yes (§9).

`vps-deployd` is a Go program that runs one deploy and exits. It is not a
daemon, and it listens on nothing. `vps-deploy` stays the entry point, so
the units, the sudo rules, `~/deploy` and the documents that name it do not
change. With `deploy_engine: deployd`, `vps-deploy` takes the
heavy-operation lock as before (docs/12), waits for apt as before, and then
hands the run to `vps-deployd` with the same arguments.

## 1. Why a program, and why now

The shell wrapper grew to 850 lines, and its recovery rules live in the
order of its statements. A run killed half-way leaves no record of how far
it got, so the next run cannot tell a half-finished switch from a finished
one. Blue/green deploys add more steps that must survive a crash, and
those steps are where a shell script is weakest. The engine therefore
records every step in a journal before it takes the next one, and reads
that journal against the host before it starts.

The engine keeps the shell's safeguards and calls the same helpers for
them. `vps-release` still fetches, verifies the signature, exports, renders
the secrets, switches the link, holds and prunes; the engine never repeats
those steps itself. The rewind guard reads and writes the same
`/var/lib/vps-deploy/last-deployed`. The engine takes the same
`/run/vps-deploy.lock`, so the shell and the engine can never deploy at
once during the migration.

## 2. How a deploy runs

Each state is saved to the journal, with `fsync` on the file and its
directory, before the next one begins.

| State | What happens | If it fails |
|---|---|---|
| plan | `vps-release prepare` (or `previous` and `recheck` for a rollback), the hold, the `COMPOSE_*`/`DOCKER_*` and override refusals, the rewind guard, then the plan (§4) is printed and stored with a fingerprint of its inputs | nothing has changed |
| prepare | disk and inode admission (§7), then `docker compose pull --policy always` | nothing has changed |
| validate | the inputs are read again and must match the fingerprint; the pulled image IDs must match; the per-app gates run (§7); memory headroom is checked for the blue/green services together | nothing has changed |
| activate | the blue/green candidates take traffic (§5), the link is switched, the hold is updated, the hooks run, compose brings the stack up, and the deployed commit is recorded | as the shell: a failed `compose up --wait` (the health wait) is rolled back by the automatic-rollback rule (docs/15 §4), with the alert "Deploy did not become healthy" and exit 7 or 8, and no prune; any other failure exits 1 and the log says what is live |
| verify | the five layers (§6) | the shell's automatic-rollback rule (docs/15 §4) |
| commit | image prune, release prune, the rollback notice and the host-play notice | logged; the deploy is committed |

The exit codes are the shell's, and `auto-deploy` reads them the same way
from either path. Exit 0 means the deploy is live; an app held back by its
image's declaration alone exits 0 too, after its alert, as in the shell.
Exit 1 means it failed, 2 is a usage error, 3 means a held commit was
skipped or an update waits for a person (§7), and
4 means the deploy is live but a pre-deploy check held an app back, which
that check has alerted. Exit 7 means a check after the deploy failed (the
probes or the health wait) and the previous release came up again and was
recorded; the one alert also says when its probes failed too or its hold
could not be written. Exit 8 means such a check failed, the deploy is live
and was not rolled back, and the one alert says why. Exit 75 means a lock
wait ran out and nothing changed: the wrapper's heavy-operation lock, or
`vps-release`'s own lock during the plan. `auto-deploy` reads 3, 4, 7, 8
and 75 as handled, so the alert already sent is the only one. Exit 69 means
`vps-release` could not read a repository, so no new release was deployed.
The next poll tries again, and `vps-deploy-poll` alerts once for a long outage.

Two codes are the engine's own. Exit 6 means the deploy is live, its local
probes passed, and one of the engine's later checks (external, release,
smoke or negative), which the shell does not have, failed and has been
alerted; `auto-deploy` reads it as handled too. Exit 5 means a person must
look before another deploy can start: reconcile could not bring the host to
a safe state, or a blue/green service could not take its traffic back
(§3, §5). Everything else exits 1 and fails the unit, so `auto-deploy`
alerts as well. This includes a failure to save the final journal entry
or clear the current pointer. Exit 5 still takes priority when a person
must act.

A rollback also exits 1 if it cannot switch releases, start the previous
release or record the last deployed commit. If the previous release fails
to start, the record stays current for the next run to reconcile. A failed
switch or a failure to record the commit closes the record when the journal
write succeeds.

A failing hook exits 1 where the shell exits with the hook's own status, so that a hook's
3, 4, 7 or 8 is never read as handled.

`sudo vps-deployd status` prints the current or last journal record, and
`sudo vps-deployd plan` prepares the tip and prints its plan without
changing anything else; with a deploy unfinished, it only says so. A panic
exits 1 and leaves the record current for the next run.

For a read-only view, `sudo vps-deployd status --summary` prints the newest
attempt by journal sequence. It shows when the record changed, the action,
state, target commit and any apps or services held back. A running attempt
has no exit code yet. The command prints `{}` before the first attempt.
A successful `plan` also writes a journal record. Its action is `deploy`,
its state is `skipped` and its exit code is 0. That combination means plan
only. The summary then describes the plan, even if the preceding update
failed. Check the previous record for the update result.

A committed update can leave a held app on its previous image. Check the
running containers separately in the version manifest. A non-empty
`precheck_held` list records a hold even on older engines that saved exit
code 0 for that case.

## 3. The journal and reconcile

Each run is one JSON file in `/var/lib/vps-deploy/journal/` (directory
0700, files 0600, root only), and a file named `current` names the run that
has not finished. The newest 50 records are kept. A record holds the
commits, the release, the plan, the fingerprint, the image IDs, the
progress of every blue/green relay, the result of each verification layer
and the outcome. It holds no setting's value and no hash of one, because a
hash of a short secret can be guessed.

A run that finds an unfinished record reconciles before anything else. A
record with another schema or a state this engine does not know (one a newer
engine wrote) is left alone, with exit 5. Otherwise reconcile reads Caddy's
live upstreams, the candidate containers and the link, then:

- if Caddy sends a service to its candidate and the service container is
  ready, Caddy is moved back to the service container;
- if the service container is not ready, compose brings it up again while
  the candidate keeps serving, and Caddy is moved back once it is ready;
- every candidate is then removed;
- a rollback whose hold was not yet recorded has the hold recorded, whether
  it was a `--rollback` or an automatic rollback killed after its switch.

A candidate is only a container this engine started: Compose's one-off
container of project `deploy`, named `<service>-candidate` for a service
that is not shared, whose label is set on the container and not baked into
its image, and whose deploy ID names a run in the journal. Anything else
that carries the label is left alone.

When the interrupted run had begun to activate, reconcile first writes a
durable marker, `journal/converge`, naming it, and then closes the record. Only a later run that brings
the stack up clears the marker, so a run that fails early (the fetch at
boot, the disk check, the pull, a gate) cannot make the interruption
forgotten. A shell deploy that records its commit also clears the marker,
because the shell brings up the whole live release. `auto-deploy` and a
oneshot after `docker.service` at boot run `vps-deploy --auto` whenever a
record is unfinished or the marker is set, even when the branch has not
moved. When the repository does not answer, such a run brings the live release up
again from what is on the server, once `vps-release recheck` has passed. It asks the
registry only for an image that the server does not have. So an app
that the interruption left closed or stopped does not wait for the repository, and
the next poll deploys a new commit. `auto-deploy` acts on these two files only while `deploy_engine` is
`deployd` and `deploy-engine-off` is absent. It also runs a deploy when the
live release differs from the last deployed commit, once for each such
pair of commits, so a fault that recurs sends one alert rather than one an
hour; a deploy that records its commit clears that record. `vps-deploy-poll`, which
runs every five minutes, starts the boot oneshot as well when it finds either
file and no deploy holds the deploy lock. It does so twice at most in a day,
15 minutes apart, and does not count a start that only waited for a busy lock or could not read a
repository. When `auto-deploy` could not read a repository and could not bring
the live release up either, `vps-deploy-poll` starts it twice at most for that
commit. The commit has its starts again once the live release is up. The engine's
record and marker have no such limit, by design: while either remains,
every run of `auto-deploy` retries the deploy, and each failed retry sends
an alert, unless a repository could not be read, which `vps-deploy-poll`
alerts by itself (docs/16). If the deploy that would finish the interruption
keeps failing, the alerts continue on every tick until it succeeds or a person runs `sudo vps-deployd status` and
deals with the cause. When the tip is held, that run
brings the live release up again in its place and leaves the hold as it
is, whatever then fails; a failing candidate in a `--rollback` holds nothing
new. A run that starts the live release's containers again also starts an app that a
person had stopped, as any deploy does.

Reconcile never moves the link and never touches data. The run that
follows brings the containers to the release the link points at. When the
interrupted run had already switched the link, the run that follows plans
against the release that run started from, so the automatic-rollback rule
judges the change that was actually made. If reconcile cannot reach a safe
state, the record is marked as needing attention, one alert is sent, and
each later run stops at reconcile with exit 4 until the host is safe.

## 4. The plan

The plan compares the resolved Compose configuration of the live release
with that of the new one (`docker compose config --format json` in each
release directory), service by service. It shows the image, user, memory
and pids limits, read-only root, privileged mode, network mode, mounts,
networks, capabilities added and dropped, security options,
and the files a bind mount reads that the commit changed. It
names the settings added, removed and changed, and never shows a value. It
also lists the routes added and removed in `route-access.tsv` and the
hooks the commit changed, and gives each service its strategy with the
reason. The images are compared after the pull, in validate, and the log then
says how a service will be updated if that differs from the plan.

The plan also refuses what would let one container stand in for another or
reach into Caddy: a service name ending `-candidate`; a `container_name`,
`hostname` or network alias that ends `-candidate` or is another service's
name; any alias on a `*_proxy` network; `pid` or `ipc` set to
`service:` or `container:`; `volumes_from`; and uid 65531 (Caddy's own)
for any service but Caddy.

The fingerprint covers the new release's `.release` and `.manifest` (every
file's mode and hash, rendered secrets included), both resolved
configurations and the live link. Validate recomputes it, and the
activation checks the link again, so a release, a setting or a link that
changed after the plan is refused.

A server repo chooses a service's strategy with labels on the service.
These live in the reviewed, signed server repo; nothing is read from an
image's own labels.

| Label | Values | Default |
|---|---|---|
| `vps-scaffold.deploy.strategy` | `blue-green`, `stop-first`, `recreate` | `recreate` |
| `vps-scaffold.deploy.readiness` | the readiness path | `/readyz` |
| `vps-scaffold.deploy.drain` | seconds a replaced container is kept, 30 to 60 | 45 |
| `vps-scaffold.deploy.release-path` | a public path that answers with `X-Release` | `/healthz` |
| `vps-scaffold.deploy.port` | the port Caddy dials, when the routes do not say | from Caddy |
| `vps-scaffold.deploy.answers` | a path asked with `GET` from Caddy's container, on `vps-scaffold.deploy.port`, after `compose up`; the service is ready once it answers below 500 | not asked |

Machine writes `vps-scaffold.deploy.answers` for a `backbar.yaml` copy that
omits `site.health.command` (A2.1). Both deploy engines run `compose up --wait`.
Compose waits for any health check built into the image to pass. If the image
has no check, Compose waits for the container to be running.

After Compose succeeds, `deployd` requests the labelled path for each changed
service that is starting and has no hold. The default shell engine skips this
direct request. Before sending the request, `deployd` compares the labelled
port with the port Caddy dials for the service, as for a blue/green switch.
A mismatch fails the deploy because the check could pass while people
received 502.

If the service fails to answer below 500 within the ready time, `deployd`
treats the failure like a failed `compose up`. The alert gives the status
or says that the service did not answer.

The plan refuses a blue/green service that publishes a port or uses its
own network mode, and any value it does not recognise. It also refuses any
of these labels on the shared services: `caddy` and `caddy-init`, which
serve every app and which several apps' compose files extend (planka,
cms-auth, orchestrator), and the sign-in gateway (`auth`, `auth-*`). No
per-app step acts on them, and a change to one is the stack's own
recreate, as before.

The strategy label can ask for more care than the evidence allows, and never
for less: `blue-green` on a service whose two versions are not known to share
their data is brought up stop-first or on the safe path (§7). The shell
engine's label `vps-scaffold.deploy.migration` is ignored.

An app's `deploy.sh` hook runs only while the root `docker-compose.yml`
includes the app, by the rule the route renderer uses (an uncommented
`- apps/<name>/docker-compose.yml` line). The hook of a removed or
quarantined app is not run, and the log says so.

A hook runs as root from the release directory, with the environment the
shell wrapper gives it: `PATH` led by `/usr/local/lib/vps-scaffold/bin` when
root's `python3` that writes no bytecode is installed there,
`PYTHONDONTWRITEBYTECODE=1` and `COMPOSE_PROJECT_NAME=deploy`, so a hook
that runs Python from the release leaves no `__pycache__` behind for
`vps-release verify` to find. Nothing else is inherited from the caller. A
hook may run for 30 minutes; one that runs longer is stopped, and the
deploy fails with the link on the new release, as after any failed hook.

The plan compares the new release with the last one whose bring-up completed,
with the live one when that is another, and with the files that each running
container has mounted (docs/15, "What a deploy recreates"). An image change
since either release counts for the migration rules.

## 5. Blue/green

Blue/green is for first-party apps built on the kit (v0.11.1 or later,
for `/readyz`, `X-Release` and the drain on stop). It is the default (owner,
2026-12-07) for a service with no strategy label whose two versions are known
to share their data (§7), when its image carries the kit's
declaration label; every other app keeps the plain restart unless it opts
in with `vps-scaffold.deploy.strategy: blue-green`, and an app can opt out
with `recreate`. Compose stays the only
owner of the long-lived container, so the new version reaches it in two
hops, which this document calls the relay.

1. The candidate starts from the new release with `docker compose run -d
   --no-deps --name <app>-candidate`. Compose gives it the service's image,
   user, capabilities, limits, volumes and networks, but no network alias,
   no published port and no restart policy. Caddy can reach it only by its
   own name.
2. The candidate must answer `/readyz` with 200, with an `X-Release`
   header, asked with curl inside Caddy's container over the network Caddy
   will use. Without a release ID the checks through Caddy could not tell
   the versions apart, so the relay stops.
3. Caddy is switched to the candidate through its admin API: the engine
   reads the live configuration, rewrites every upstream that dials
   `<app>:<port>` to the candidate's own IP on the network it shares with
   Caddy (recorded in the journal, so no other container can answer to it as
   one could to a name), and posts the result to `/load` with the
   configuration's ETag. Caddy validates the whole configuration before it replaces the
   running one, and requests already in flight finish on the old handlers.
4. Each of the app's sites is asked through the local Caddy, and must
   answer with the candidate's `X-Release`.
5. The link is switched and the hooks run.
6. The old container is kept for the drain time, then compose recreates
   the service from the new release.
7. The new service container must be ready and report the candidate's
   release; Caddy is switched back to it, and the sites are asked again.
8. The candidate is kept for the drain time, then removed.

If the candidate fails at steps 1 to 4, Caddy is moved back to the old
container (which never stopped), the candidate is removed, the link is not
switched, nothing else changes, and the commit is held as after a
rollback. After step 6 the old version is gone, so a failure leaves Caddy
on the candidate, which is the verified new version; the deploy exits 4,
and the next run finishes the relay. A side-by-side switch never restores data.

The two versions run together for about a minute against the same data
volume, which is safe because both images carry the same data fingerprint or
the service has nowhere to write (§7). The kit's singleton-job lease keeps the two from both running
a background job.

A blue/green service is brought up stop-first, with the reason in the plan
and, for memory, in an alert, in these cases only:
- nothing shows that the two versions can use the data at the same time (§7);
- the app has a deploy hook, which runs after the switch, after a candidate
  would already have taken traffic;
- a network it is on changed its definition (compose recreates that
  network);
- there is no memory for a second copy. `MemAvailable` must cover one and a
  half times what the live container uses now (at least 32 MiB, at most its
  limit) plus a reserve of 128 MiB (`DEPLOY_MEMORY_RESERVE_MB`), less what
  the candidates admitted before it take, because they run together.

A service switched only by default that turns out not to be relayable (Caddy
does not route to it, it sends no `X-Release`, or its release path is not
reachable through Caddy) is recreated instead, with a line in the log; only
a service that opted in is refused for it, as is any candidate that started
and then failed. The engine never falls back silently.

### Caddy's admin API

Before this change Caddy's admin API listened on TCP `127.0.0.1:2019`
inside its container, and only the healthcheck used it. It now listens only
on a unix socket, `/run/caddy-admin/admin.sock`, mode 0600, on a tmpfs
inside the Caddy container, owned by Caddy's own uid (`run-caddy.sh`). No
TCP listener remains. The healthcheck asks the socket with the image's
curl. Root on the host reaches the socket through
`/proc/<caddy pid>/root/`, so no path is published to the host and no
other container can reach it. A configuration loaded through the API lasts
only until Caddy restarts; Caddy then reads its Caddyfile again, which
always routes to the service containers.

## 6. Verification

A deploy is committed only when every configured layer passes. Only the
local probes roll a deploy back; the other layers can fail for reasons
outside the release, such as a certificate still being issued, so they
alert and leave the deploy live.

The rollback rule is the shell's (docs/15 §4, owner 2026-12-07): a failed
deploy goes back to the previous release, whose images are still on the
host, and the commit is held, with one alert, when no app hook changed and
the previous version of every service whose image changed can read its data.
The shell takes that from a label, and the engine finds it out from the images
and the data (§7, "Updates that change data"). Otherwise going back could
damage data: the deploy stays live, the commit is held, and the alert names
the service and the reason.

A rollback brings the previous release up as the shell's `bring_up` does.
The pre-deploy check runs first, with the restored commit. The services on
a network whose definition now differs from the restored release's are
recreated next, because the failed deploy may have changed that network,
and compose would otherwise only reconnect their containers, which then
lose their service-name aliases (the fault of 2026-11-04). The rest of the
stack comes up after them, and the services whose mounted files differ
between the two releases are recreated last. A service a gate held back
keeps its container throughout. When any of these steps fails, the alert
says that the rollback did not come up.

The engine starts no post-deploy watch. Under the shell wrapper, a deploy
that passes its probes starts `vps-deploy-watch`, which checks again at 2, 5
and 10 minutes and rolls back by the same rule (docs/15, "The health wait,
the watch and the limits"). The engine relies on its own five layers at the
end of the deploy instead, as docs/15 records as intended. A fault that
appears only minutes after a deploy, such as a container that starts to
crash-loop, is therefore not rolled back by the engine. `vps-container-watch`
still alerts on a container that stays unhealthy or restarting, or that Docker
has restarted three times in about 15 minutes, and an administrator who decides the deploy caused it rolls back by hand with
`sudo vps-deploy --rollback`.

| Layer | What is checked | When it is skipped |
|---|---|---|
| local | `vps-deploy-probes`, as before: each site through the local Caddy, gated sites send 302 to sign-in with and without a forged identity | never |
| release | each relayed app's sites answer through the local Caddy with the new `X-Release` | no blue/green service changed |
| external | each site in `route-access.tsv` through public DNS, with the certificate verified, answers below 500 | a host not in public DNS; a host this deploy adds; `DEPLOY_VERIFY_EXTERNAL=0`; `deploy-probes.skip` |
| smoke | `/etc/vps-scaffold/deploy-smoke`, run with the deploy as JSON on stdin, exits 0; by default the gateway smoke test below | the hook is absent (`deploy_engine_smoke: none` and no hook of the administrator's own); no gateway runs; the gateway predates the smoke session |
| negative | a gated site refuses a deep path sent with forged `Remote-User`, `Remote-Email` and `Remote-Groups`; no candidate name is routable through Caddy | never |

By default (`deploy_engine_smoke: gateway`) the play installs the
gateway smoke test as the hook. The hook asks the running gateway for a
smoke session (`/app -smoke-session` inside the `auth` container, which
issues one over loopback only). A smoke session lasts two minutes, belongs
to no person and is refused by every guard. The hook then sends two
requests through the local Caddy. The gateway's `/login` page must answer
200 without a cookie, and the root of the first site gated by the gateway
alone must answer 302 to the gateway's `/denied?` page with the session's
cookie. The second request shows that the guard recognised a real session
and refused it. The session's value is handed to curl through a file
descriptor and never appears on a command line or in the log. A server
with no `auth` service, or a gateway built before the smoke session, is
skipped with a line in the log. When the stack includes the `auth` service
and it is not running, the smoke test fails.

An administrator who wants a hook of their own sets
`deploy_engine_smoke: none`, and the play then leaves the path alone. With
the setting at `gateway`, the play refuses to replace a hook it did not
install and says how to keep it. The play's own hook carries a marker line,
and the play removes that hook, whatever its version, when the engine is
switched off or the setting is `none`. A hook must be a
root-owned executable that no one else can write, in a directory no one
else can write, and the engine refuses anything else rather than run it as
root.

### While a new server waits for its DNS records

A new server may deploy before its DNS records have arrived or before Caddy has
its first certificates. Until then the external layer cannot pass, so the
engine leaves it out and records why. `vps-dns-arrival` checks both every five
minutes and reports the result (docs/03). The other layers run as usual. Once the
server has its records and certificates, the external layer runs again, also
while `vps-dns-arrival` reports a fault in a site.

### After the deploy

The engine's checks end with the deploy. The shell wrapper also checks again at
2, 5 and 10 minutes and rolls a failed release back. The engine does not,
because by then people may have saved something that a rollback would lose.
If an app fails later, a person decides what to do.

The server's health watch (`vps-container-watch`) reports such an app. It runs
every five minutes and alerts when a container has been unhealthy, restarting or
stopped after an error for ten minutes, so the alert arrives about 10 to 15 minutes
after the failure and names the container. It also reports memory-limit kills,
containers that never started, and a container that Docker has restarted three
times in about 15 minutes. Otherwise it looks only at the state at that moment.
It does not report an app without a health check that runs but does not answer.

## 7. Admission and the per-app gates

Before the pull, and again before the new containers start (when an app
may migrate its data), the engine checks Docker's root directory,
`/opt/deploy-releases` and `/var/lib/vps-deploy`. Each must have at least
1024 MB free (`DEPLOY_MIN_FREE_MB`) and 50,000 free inodes
(`DEPLOY_MIN_FREE_INODES`). A deploy that fails the check changes nothing,
and the message names the path, what is free, what is needed and how to
free space.

The stack gate runs first, in validate, after the pull and before any
candidate starts. It is one script, `vps-deploy-stack-gate`, which the shell
wrapper's `stack_gate` also runs, so the two paths cannot drift. It refuses
the deploy, with one alert, when the committed `.generated/caddy` differs
from a fresh render of its sources, when `docker compose config` cannot
resolve the release, when `render-egress.py --verify` finds the separation
between apps broken (including declared links), or when
`render-app-uids.py --verify` finds a service on another app's uid. It also refuses a release whose
configuration the release's pinned Caddy refuses (docs/15, "The Caddy
check"), and one whose new network needs a subnet that another network on the
server holds (docs/15, "The subnets of the networks"). The one host path an app may bind from outside its own
folder is Monitor's evidence, `/var/lib/backbar-monitor/public`, written
exactly, read-only, into the service `monitor` of the app `monitor`; the
compose audit allows the same mount and nothing wider. A gate
that cannot run, or is not installed, refuses the deploy too.
`scripts/tests/test_engine_gate_parity.sh` fails if either path calls those
checks itself.

An automatic deploy (`--auto`) then stops if the engine cannot find out by
itself whether an update is safe for an app's data ("Updates that change data",
below). It holds the commit, sends one alert ("Deploy needs you: the update of
S waits for you"), changes nothing and exits 3. A person applies the change
with `sudo vps-deploy`, which first takes a snapshot of the app's data, and
clears the hold.

The shell's per-app gates run next, through the same helpers: `check-app-declarations.py` from the release's
own scaffold (an image that declares more than the server allows), and
`vps-deploy-precheck` (an app's own settings check, told to `--skip` every
service a declaration held, so it never runs a held image). A held app keeps the
containers it has, gets no candidate, and its hook is not run; the rest of
the deploy goes ahead, and the run exits 4. A gate that cannot run refuses
the deploy before anything changes. An automatic rollback checks the
release it restores with the new release's checker (`--root` set to the
previous release, as the shell does): a held image there keeps the
container it has, and a restore that cannot be checked, when the deploy
was, is not made. When the files the commits differ in cannot be read, no
changed hook can be ruled out, and a failed deploy stays live and held. A release or host without a helper
deploys without that gate, as the shell does. Before the stack comes up,
`vps-container-logs save` keeps the containers' log lines, as the shell
does.

### Updates that change data

Nobody declares whether an update is safe for an app's data. The engine finds
out from the images and the data, in this order.

1. **The service keeps nothing.** It can write to no volume or folder, and
   shares no private network with a service that can. It is swapped, and a
   failed deploy can go back by itself. An `egress-*` relay counts as such.
2. **Both images carry the same data fingerprint.** This is the label
   `run.backbar.data`: `sha256:` and 64 lower-case hexadecimal digits, which
   Circuit derives from the app's schema when it builds the image. The engine
   compares the new image with the image that is really running. Equal values
   mean that the two versions can read each other's data, so the service is
   swapped, side by side where it can be, and a failed deploy can go back by
   itself. A value that the engine cannot read refuses the deploy, with an alert.
3. **The new version can be tried on a copy of the data.** It is updated on the
   safe path below, whether or not it has a fingerprint.
4. **Anything else.** An unattended deploy waits for a person.

A service on the demonstration side (`docs/07-auth.md`, "The reset") goes
through none of this, because its reset renews its data. The release has to
place it there: `.generated/caddy/demo-side.yml` lists it, Compose gives it the
label, and the release has the check that compares the two with the routes. A
service that the live release has on the standard side is still protected.

A one-shot service is one that another service waits for, and that ran to its
end without an error. It can change the data that the other service uses, and
the engine cannot try it first. An unattended deploy therefore waits for a
person unless the engine can show that the service does what it last did. The
engine compares each of these things with every earlier release that the service
may have run from:

- its definition, as Compose resolves it, and those of its volumes and networks;
- the files of the release that it mounts, by the list of modes and hashes that
  `vps-release` makes of every file, the rendered secrets included. The engine
  compares these lists, so a file that a `deploy.sh` hook overwrites afterwards
  counts as unchanged;
- the image that it last ran, and not only the tag.

Some Compose settings only point to something that can change while the
definition stays the same: `configs`, `secrets`, `build`, `label_file`, a
seccomp profile and the files of another image are examples. A mount of a
symbolic link, or of a folder with one in it, is another, because the engine
does not follow links. A one-shot service with such a setting or mount always
waits, and holds up every unattended deploy of the server. Mount a file of the
repository instead, which the engine compares, or use the environment. What the
service finds in its volumes and in folders of the server is data, which no
release changes, so the engine does not compare it.

The exceptions are the one-shot services that Machine writes itself, which only
set the owner of an app's volumes: `<app>-uid-init`, `<app>--init` and
`caddy-init`. The engine compares their whole definition with the one that
Machine writes. A service that only has such a name, or that has one setting or
mount more, is not an exception.

If a one-shot service in a Compose file written by hand only sets the owner of
a volume, give it an image of its own, pinned to a digest, and not the app's.
Its image then stays the same when the app is updated, and it does not hold the
app's update up.

The safe path has these steps. The journal records each one before it begins.

1. **Rehearsal.** The new version runs on a copy of the data, with no
   network, while the old version serves people. The engine copies each
   database in one consistent state, and never follows a link that the app
   made. The new version must pass the private
   check. The engine compares the copy with the original, and the new version
   must then start on the copy as it would for people. If memory or space is
   short the engine skips the rehearsal and says so in the log. If the running
   version has no fingerprint, an unattended deploy then waits for a person.
2. **Pause.** Caddy answers the app's visitors with a page that says the site
   is being updated (status 503). The old version stops, and its container is
   kept. The page needs nothing from the app, and keeps its own
   `Content-Security-Policy` in place of the site's. A request from a script
   gets the same status and page, whatever type of answer it asks for.
3. **Snapshot.** The engine copies the app's volumes to
   `backbar-snapshots` in Docker's root directory, reads the copy back
   against the original and flushes it to disk.
4. **Private check.** The new version brings the live data up to date, with no
   network. The engine then compares the data with the snapshot, because people
   may have saved something since the copy was made. The page stays closed for as
   long as that takes.
5. **Opening.** The new version starts on its networks, and Caddy sends people
   to it once it answers.

If any step before the opening fails, or the server restarts during it, the
engine puts the snapshot and the old version back, and holds the commit. Once
the opening is recorded, the engine never puts data back, because a person may
have saved something. If the new version then does not come up, the page stays
closed and the alert names the snapshot. A corrected release, or `sudo
vps-deploy` once the cause is fixed, goes on from the data as it is.

The old version counts as serving again only when its health check passes. If
it has no health check, it must have been running for 10 seconds. If its
container does not start, the engine makes the container again from the release
it came from.

If the old version still does not come up, its data is in place and only the
app is down. The engine sends an alert, keeps the page closed and keeps the
files of the snapshot. Other deploys, a corrected release and `--rollback` go on
as usual. If the engine cannot put the data itself back, it also sends an alert,
and the next deploy tries again before it does anything else.

The engine records the value of the last version that opened on each app's
data, or its image if it has no value. A failed deploy goes back only if the
previous release's image of every such app carries the same value, or is that
image. If the engine cannot write that record, the
deploy ends for a person, and the next deploy writes it.

At the end of every deploy, the engine opens each closed service that is
running and ready, unless its update is unfinished.

While an app waits for a person, its page says that the site is not available,
in place of the page about the update. That page gives no time to try again,
and mentions an alert only if ntfy accepted one.

An update that is cut short twice at the same commit is held until a person
runs `sudo vps-deploy`, which starts the count again.

If the new version fails a check, the end of what it printed is in
`/var/lib/vps-deploy/private-check/<service>.log`. Only root can read that
file, because an app may print personal data.

**What the comparison looks for.** Every row that was there before must still
be there with the same values, in every SQLite database the app keeps, and no
other file may have been removed. New tables, columns, rows and files are
allowed. A migration that is meant to change existing data declares so in the
image label `run.backbar.data-changes`:

```json
[{"migration":"0002_name.sql","sha256":"<64 hexadecimal digits>","targets":["orders.status"]}]
```

A declaration counts only if that migration, with that digest, is newly
recorded in the database's `kit_migrations` table during the check.
`orders.status` allows changed values in one column. `orders.*` also allows
removed rows and a removed table. A table that is gone counts as removed, even
if a new one holds the same rows, so renaming a table must be declared too. A malformed label holds the update. If the
update changes anything else, nothing is deployed, and the alert says how many
rows of which table would change. A person who intends the change accepts it for
that one commit, with the command the alert gives:

```bash
sudo vps-deploy --accept-data-changes=<commit>
```

The acceptance covers what the rehearsal of that deploy changes: which columns,
in which tables, and which tables lose rows. After the pause, more rows may
change in the same way. If the update then also changes another column or
removes rows from another table, the engine puts everything back and the alert
names that change. An acceptance cannot help if no rehearsal shows the change:
the app then needs a corrected version. If the update goes on and has changed
more rows than the rehearsal did, an alert gives both numbers for each table and
the name of the snapshot. Without a rehearsal, the acceptance covers every
change.

The comparison reads files that the app wrote. It runs as an account with no
rights, which sees two copies of one database, the system's programs, and no
other file, process or network, and may use at most 512 MB of memory. An alert gives the name of a table or column
only if the name is plain, and otherwise says "a table with an unusual name".

**Room.** The update needs twice the size of the app's data, twice the size of
its largest database and 1 GB free. A rehearsal needs the size of the data once
more. With less than the first, the update does not start and an alert says so.

**Snapshots.** A snapshot is as private as the data. Only root can read it, no
app mounts it, and it is in neither the backups nor AIDE's checks. The engine
keeps the newest two for each app, and the newest one that lacks nothing, for at
most 7 days, or for as long as the server keeps its backups if that is shorter. `vps-data-snapshot-expiry.timer`
deletes older ones daily, with any copy that an interrupted deploy left. If a
new version has opened and has not come up, the engine keeps the snapshot from
before that opening until the app serves again. If several such updates follow
each other, it keeps the one from before the first.

**An image without a fingerprint**, such as a vendor's, is updated on the safe
path with four differences.

- Its rehearsal is an ordinary start on the copy, with no network. It passes
  when the image's own health check passes, or when the app answers the path in
  `vps-scaffold.deploy.answers`. The health check runs every 2 seconds on the
  copy, whatever interval the app sets, so that the copy stops before the app
  clears out its expired rows. The command and the timeout stay the app's own,
  and the app has at least as long to get ready as its health check allows. If
  the health check allows more than 30 minutes, the update waits for a person.
- An app may expire or rewrite its own rows as it starts, and only its author
  knows which. The engine therefore stops the update only if a table that held
  rows is gone or empty, or if a database fails SQLite's integrity check. It
  writes every other change to the log.
- Step 4 is left out, because the app cannot be asked to check its data without
  serving. The engine therefore does not compare the data again after the pause,
  and cannot see a change that touches only what people saved during the
  rehearsal. The snapshot holds the data from before. A version that then fails
  to start stays closed, and is not taken back by the engine.
- Caddy need not have a route to the app, because the engine asks the health
  check and not a port. Such an app, for example ntfy on its local port, has no
  page to close. The engine stops the old version, takes the snapshot and starts
  the new version. A program that sends something to the app in that time has to
  try again itself, as `vps-notify` does.

After the new version has started on the live data, the engine asks the same
health check once more. That check runs inside the app's container, so it also
passes for a version that listens only on the container's own loopback address,
which nothing outside the container can reach. The engine does not ask a port
that the app publishes on the server, because such a port need not speak HTTP:
PostgreSQL's does not. `vps-scaffold.deploy.answers` finds the fault, because
Caddy's container asks the path. Use this label only where Caddy shares a
network with the app.

Two harmless updates still wait for a person, because the engine cannot tell
them from a loss. The first is of an app that empties a table as it starts. The
second is of an app that takes longer to get ready than to begin its first
clean-up, and has nothing in a table that is not expired.

If the copy cannot be tried, for example because the image has no health check,
needs the network to become healthy, or there is too little memory, an
unattended deploy waits for a person.

**When the safe path cannot be used.** The engine cannot take or check a
snapshot of an app that writes to a folder of the server or to a volume that
another service or a mounted disk provides, that works with another service
which keeps its own data (its own PostgreSQL, for example), that has a deploy
hook, or whose update also changes its volumes or its user. An unattended
deploy of such an app waits for a person.

**When a person deploys an update that could not be tried first**, with `sudo
vps-deploy`, the engine stops the service, takes a snapshot of its volumes and
starts the old version again. The update then goes on. The service is
unavailable while its data is copied. The engine never puts this snapshot back
by itself. If no container uses a volume, the engine copies it as it is.

If the engine cannot copy all of the app's data, it does not deploy the update,
and the old version keeps serving. This is so if there is too little space, if
the app writes to a folder of the server, if another running service uses the
same volume, or if the app keeps data in another service, such as its own
PostgreSQL. The alert gives the reason. A person who still wants the update can
deploy that one commit without a snapshot of all the data, with the command the
alert gives:

```bash
sudo vps-deploy --no-snapshot=<commit>:<service>[,<service>]...
```

If the old version does not start again after the copy, the engine goes on with
the update of a service that the command names. While a backup is running, the
engine waits up to 10 minutes for it, and then deploys nothing.

The command covers only the services that it names, and the engine still copies
each of their volumes that it can. If there is too little space, it leaves out
the largest volume first, until the rest fits. The deploy's output names what
was left out, and so does the snapshot, in `without` in its `meta.json`. For
that data the last backup is the only way back. If the engine cannot copy the
data of another service whose update waited, it deploys nothing, and a new alert
gives the command that names that service too.

**When the data moves.** The images say nothing about the data if a service
starts to use a volume or folder that it did not have, so an unattended deploy
waits for a person in each of these cases:

- the service has a new name, or takes over a volume, and an earlier release
  used that volume for another service;
- the service would start to use a volume or a folder of the server that already
  holds data;
- the service would no longer use a volume or folder in which it has data, for
  example because the volume has a new `name:` or the folder has a new path.

When a person deploys such a change, the engine first takes a snapshot, as
above, of every volume that the change concerns. It cannot copy a folder of
the server, so it refuses a change that concerns one, unless the person gives up
the snapshot with `--no-snapshot`. A failed deploy never goes back by itself after such a change.

**The sign-in gateway and Caddy** are never closed for an update, because
every app depends on them. The engine knows a gateway by its service name, by
its image's `org.backbar.gateway.build` label or by its restore guard. If the
two images carry the same fingerprint, the gateway has its usual brief restart,
and a failed deploy can go back by itself. Otherwise an unattended deploy waits
for a person.

When a person deploys such an update, the snapshot holds the gateway's data
volume and its guard volume, and nobody can sign in during the copy. To go back to it:

1. Find the snapshot. The deploy log names it, and it is a folder in
   `backbar-snapshots` in Docker's root directory. Read `without` in its
   `meta.json` first. If it names a volume, the snapshot does not hold that
   volume, and only a backup does.
2. Stop the gateway: `sudo docker stop deploy-auth-1`.
3. Move the files of the live data volume to a folder that only root can read,
   and copy the snapshot's `volumes/deploy_auth_data` into the volume with
   `cp -a`. Leave the guard volume as it is. The guard is then newer than the
   data, so the gateway signs everyone out and repeats the removals recorded
   since the snapshot (docs/gateway-restores.md).
4. Commit the gateway's previous image to the server repo, then run
   `sudo vps-deploy`.

Put the guard volume back from the snapshot only if the previous version cannot
read the present one. Removals made since the snapshot are then lost, and an
administrator must make them again.

Caddy goes ahead, and can go back, only if it is the service in Machine's own
`docker/caddy.base.yml`, unchanged, and the running Caddy has the image of a
Machine release that this server deployed before. Machine tests its Caddy images
against each other (`docker/tests/test-image-updates.sh`). Any other change of
Caddy's image waits for a person.

### Restoring an app's data

`sudo vps-app-restore` puts an older copy of one app's data back, with the
version of the app that is live now. The command alone lists the apps. With an
app's name it lists the copies of its data, which are the backups and the
snapshots above. With an app and a copy it says how old the copy is and what
will be lost, and asks the person to type the app's name.

The restore runs in the transient unit `vps-app-restore.service`, and the command
shows its output. The restore goes on when the person's connection drops, and
`sudo journalctl -u vps-app-restore` shows how it stands. When the unit is killed or stopped,
systemd ends everything in it and starts `vps-deploy-resume.service`, which puts
the present data back. A restart of the server waits for a restore that holds the
locks, as it does for a deploy (docs/12).

A backup is read first, into `/var/lib/vps-deploy/app-restore/staging`, before the
restore asks for a lock and while people still use the app. If the repository
does not answer, nothing has changed. The engine then does the following, under
the locks of a deploy:

1. It asks `vps-restore-gate` whether an earlier `restore.sh` has finished. It
   copies the chosen snapshot, while people still use the app.
2. It closes the app's page, stops the app and takes a snapshot of the present
   data.
3. It checks that no other container uses the volumes.
4. It puts the older data in place. For a backup it runs
   `/opt/backup/restore.sh --staged`, which needs no repository, so a file that the backup does not hold stays
   where it is.
5. It starts the live version's own check on that data, privately, and then
   opens the app. An image without a fingerprint has no such check.

If anything fails before the app starts to open, or the server stops, the engine
puts the present data back and opens the app with it. Once the app has started
to open, nothing goes back by itself, because a person may have saved something.
The output gives the command that restores the data from before the restore. The
chosen snapshot is copied and not moved, so it can be restored again. The
count of two does not include the snapshots from before a restore: each of them
is kept for the full time.
The way back also works when the app has no container because it did not come up.

Each `restore.sh` that the engine starts holds
`/var/lib/vps-deploy/app-restore/deploy.lock`. The engine takes that lock before it
puts the present data back, so it waits for a `restore.sh` that is still at work.
If it waits for five minutes, the app stays closed and a person is told.

The engine restores only an app whose data is all in volumes that it can copy.
It refuses the sign-in gateway, Caddy, an app that writes to a folder of the
server, one that works with another service which keeps its own data, and one
with a deploy hook. A backup can be restored only if the backup and today's plan both hold exactly the
volumes that the app writes to, and the plan names a folder with a required
SQLite database. For everything else,
[09-recovery.md](09-recovery.md#restoring-one-apps-data) gives the steps.

It also refuses a copy that the present version may not be able to read. A copy
is accepted if the same image had saved it, if it carries the same fingerprint,
or if its fingerprint opened on this server before the present one did. An image
without a fingerprint is given only copies that the same image had saved.

An interrupted restore is a record in the journal with the state `placing` in
its `safe` entry, and the next run puts the present data back. An engine older
than 0.1.21 does not know that state, and stops with exit 5.

### Where the engine is stricter than the shell

The engine keeps every refusal of the shell and adds these, so a release
the shell would deploy can be refused by the engine. Each refusal changes
nothing on the server.

- The plan's refusals (§4): a service name ending `-candidate`; a
  `container_name`, `hostname` or network alias that ends `-candidate` or
  is another service's name; an alias on a `*_proxy` network; `pid` or
  `ipc` set to `service:` or `container:`; `volumes_from`; uid 65531 for
  any service but Caddy; a deploy label on a shared service; a blue/green
  service that publishes a port or uses its own network mode; and a
  strategy, drain or readiness label the engine does not
  recognise.
- The disk and inode admission (above), before the pull and again before
  the new containers start.
- An image whose `run.backbar.data` or `run.backbar.data-changes` label is
  malformed, and an update that changes data without room for a snapshot,
  fails its private check, or changes existing data that it does not declare.
- A release, setting or link that changed after the plan, or pulled images
  that changed before validate (§4).
- A blue/green candidate that does not become ready, serves the wrong
  release or cannot take traffic: the deploy stops before the switch and
  holds the commit (§5).
- Time limits the shell does not set: 30 minutes for `vps-release prepare`,
  60 minutes for the pull, 30 minutes for each compose up and for each app
  deploy hook, and 10 minutes for the stack gate.
- A stricter rollback rule: a service new in the release that mounts a
  named volume the previous release had counts as an image change (§6), so
  a failed deploy that the shell would roll back can stay live and held.

Two differences are of timing and scope rather than refusal. The engine runs
the pre-deploy check in validate, before the link is switched and before the
hooks run; the shell runs it after the hooks, so a check that reads what a
hook has just migrated sees the earlier state under the engine. And the
engine runs only the hooks of apps the root `docker-compose.yml` includes,
and only hooks that are regular files (§4); the shell runs every executable
`apps/*/deploy.sh`.

## 8. Shipping the binary

Two ways were weighed. Building on each server with a pinned Go toolchain
puts a 250 MB compiler on every 2 GB server, runs a build on a single vCPU
beside the apps, and is an on-host build, which the platform avoids.
Building in CI and committing a checksum keeps the server small, and the
trust still comes from a reviewed, signed commit.

The engine is built in CI and its checksum is committed. The build is
reproducible: the module uses the standard library only (no third-party
code at all), the toolchain is a Go image pinned by digest, and the build
has no cgo, no paths, no VCS stamp and no build ID.
`bash deployd/build.sh` rebuilds both architectures and compares them with
the committed `deployd/SHA256SUMS`, which CI does on every pull request, so
a reviewer can check on any machine that the checksum belongs to the
source. When CI has passed on `main`, the Release workflow publishes the two
binaries as the `deployd-v<version>` release. It does this before the upgrade
test and before it makes a Machine release, so a server can always download the
engine that its Machine release names. A later run for the same version checks
the published files and replaces none of them. The deploy-user role
downloads the binary for the server's architecture and installs it only if
it matches the checksum in the scaffold commit the play runs from; the
release host is untrusted transport.

The role downloads from the address in `deploy_engine_release_urls` and tries again when the
connection fails. To avoid the download, set `deploy_engine_binary_src` to a copy on the
controller, which is checked against the same checksum.

A Renovate bump of the Go image changes the bytes, so the bump also needs a
rebuilt `SHA256SUMS`. CI fails until it has one, which is intended.

### When the engine itself is at fault

A broken engine must never block the deploy that fixes it.
- The wrapper asks `vps-deployd version` before it hands a deploy over. An
  engine that does not run sends that deploy down the shell path, with one
  alert.
- An administrator can send every deploy down the shell path by creating
  `/etc/vps-scaffold/deploy-engine-off` (root-owned) through the admin
  alias, and remove it to return to the engine.
- The play keeps the engine it replaces as `/usr/local/sbin/vps-deployd.prev`,
  and installs a new one only after it has matched the checksum and run
  `version` on the host. An engine already matching the checksum is not
  downloaded again, so a play does not depend on GitHub when nothing changed.
  A dry run checks the engine it would install against the same checksum: the
  controller copy, or a download into a scratch folder that it then removes.
- A change to `SHA256SUMS` needs a new `VERSION`, which CI checks, so new
  bytes are never published under a version a server has already installed.

The shell path first asks the engine to reconcile any deploy it left
unfinished. When that fails and the engine is switched off on purpose, the
shell goes on with a warning; otherwise it stops with exit 5. This is the
one case where a broken engine holds deploys back: a deploy it left
unfinished, which it can no longer reconcile, stops the shell path until an
administrator has checked that Caddy routes to no candidate and created
`/etc/vps-scaffold/deploy-engine-off`. The message says so.

## 9. Migration

A new server has `deploy_engine: deployd` in its inventory from the start. The
role's own default stays `shell`, so a server whose inventory does not name an
engine keeps the shell wrapper through every update.

An existing server moves when its owner says so, one server at a time:

1. Set `deploy_engine: deployd` in its inventory, run the site play, and
   deploy.
2. Check with `sudo vps-deployd status` that the deploy is committed.
3. An app changes to blue/green only when its compose file has the strategy
   label (§5).

`deploy_engine: deployd` requires `deploy_release_tree: true`; the
checkout layout keeps the shell. Setting `deploy_engine: shell` again
returns a server to the shell wrapper on the next play, and the journal
stays where it is.

## 10. Security notes (defensive)

- The engine runs only as root, through `vps-deploy`, under the
  heavy-operation lock; started directly without the lock it refuses.
- Every child runs by absolute path with a fixed environment, never through
  a shell. Names that reach the docker CLI are checked against a strict
  pattern first.
- Files are read from a release only inside the release, after resolving
  links.
- The journal and the plan carry setting names, never values or hashes of
  values. The compose configuration, which holds values, is hashed only as
  a whole, together with everything else in the fingerprint.
- The candidate has no network alias, no published port and no restart
  policy, and Caddy reaches it by IP. The negative layer checks that it
  cannot be reached by name through Caddy.
- Reconcile acts only on candidates this engine started and recorded, and
  checks after each admin-API request that the process it reached is still
  Caddy's.
- Caddy's admin API has no TCP listener. The socket is 0600 on a tmpfs in
  the Caddy container, reachable only by Caddy's uid and by root on the
  host.
- The smoke hook runs only when root owns it and no one else can write it
  or its directory.

## 11. Testing

- `deployd/` unit tests cover each state, every refusal, each relay
  failure and each verification layer against an in-memory host.
- The crash tests kill a real process with SIGKILL at every durable step
  (128 points over seven scenarios: a full blue/green deploy, a failing
  candidate, a candidate serving the wrong release, an automatic rollback,
  an app held back by a gate, and the automatic rollback and the blue/green
  deploy again with an `--auto` second run, which honours the hold), then
  run a fresh process and check that Caddy never routed to a stopped
  container, that no candidate is left and that the host ends in the
  expected state.
- The independent review's adversarial tests are kept in the suite, with a
  regression test for each finding.
- `test_vps_deploy.sh` checks that the wrapper hands over only when the
  engine is enabled, and that the shell path is unchanged otherwise.
- The tests of updates that change data (`safedata_test.go`) keep real SQLite
  files in the in-memory host, kill the engine at each of its phases, and
  check that no acknowledged save is lost and that no old data returns after
  an opening.
- `deployd/e2e/data/test-data-updates.sh` runs the real engine with Docker,
  Compose and Caddy inside one privileged container, while someone saves
  through Caddy. A migration succeeds, fails, hangs, changes existing data or
  passes its check and then does not start, and the engine is killed at each
  of ten phases. The same script updates the real sign-in gateway to a version
  that fails, and checks that sessions and removals are as they were. CI runs
  it on every pull request.
- The end-to-end run (`deployd/e2e/run.sh`) builds a rig on a Hetzner drill
  box and runs the continuity scenarios of CRM-008, HB-008 and HB-031
  (`continuity.sh`) under continuous traffic, then deletes the box. The
  traffic comes from `loadgen`: writers that post numbered records over
  HTTP/1.1 and over HTTP/2, readers, a 20-second stream that is always in
  flight, and plain GETs, each request written to a log. The test app,
  `recordsapp`, is built on the kit and keeps one row per numbered record
  and one row each time its one-shot job runs. `check-continuity.py` reads
  the log, the app's records and the journal, and checks five things:
  - no request failed outside a declared stop-first window or the time an app is closed
    for an update of its data;
  - identity, which is not applicable while the rig has no gateway;
  - every acknowledged write is stored;
  - every job ran exactly once;
  - every read matches what had been written.
- The scenarios are: 50 blue/green deploys; 10 stop-first deploys; a
  candidate that never becomes ready, where the old version must keep
  serving; a release with the same data fingerprint that fails its probe, which
  rolls back and keeps every write; and HB-031's added column and renamed
  column, each tried on a copy first, which stay live and held.
- Two negative controls must fail. The first is an engine built with
  `-tags e2e_broken`, whose drain is a nanosecond, so in-flight streams are
  cut. The second is the renamed column under a false fingerprint, which rolls
  back onto data the previous version cannot read. `run.sh --quick` runs 5
  blue/green and 2 stop-first deploys instead of 50 and 10.

## 12. Known limits

- An HTTP/1.1 client can rarely see a POST fail with EOF while a
  blue/green service is switched. Each switch loads a new Caddy
  configuration, and Caddy then closes its idle keep-alive connections. A
  POST sent on one of them at that moment gets no answer, and HTTP/1.1
  gives the client no safe way to retry it.
  - The drill run of 7 December 2026 measured it: 5 failures in 79,900
    HTTP/1.1 POSTs over ten deploys (20 reloads), and none in 78,728 over
    HTTP/2. GETs were unaffected, because clients retry them.
  - Browsers use HTTP/2 over TLS, which the drill's result above covers for
    connections that are already open. The same race exists at any Caddy
    reload, not only during a deploy.
  - An app author whose app receives POSTs from a non-browser sender over
    HTTP/1.1 (a webhook, a script, another server) should have that sender
    retry safely: with an idempotency key, or with a request the app can
    recognise as already done, as the records app's UNIQUE(client, seq)
    does.
  - The engine notes each Caddy reload in the journal's history as a
    `caddy-reload` step, and a switch Caddy refused as
    `caddy-reload-failed`, which loaded nothing. The end-to-end check excuses only an HTTP/1.1 POST
    that met EOF within seconds of one, and reports it as "FAIL 1a. known
    limit, not blocking" on every run. Switching through a dynamic upstream without a
    reload would remove the race; it is recorded in CRM-008 as a later
    project, to be built only if an app comes to depend on non-browser
    POSTs during deploys.
- Caddy 2.11.9 can end a new connection without an answer at the moment it
  loads a configuration
  ([caddy#8233](https://github.com/caddyserver/caddy/issues/8233)). An
  update of an app's data loads a configuration twice, when the app is closed
  and when it is opened.
  - On a site that receives one new browser connection a second, we estimate
    that fewer than one such update in a hundred meets a visitor whose
    connection fails, and who has to try again. Such a request never reaches
    the app.
  - The estimate comes from a test on 24 December 2026 with curl over HTTPS
    and HTTP/2: 21 of 13,613 new connections failed over 150 loads in 92
    seconds. HTTP/1.1 connections fail more often. In a further test, none
    of 341 failed requests over both versions had reached the app.
  - `deployd/e2e/data/drill.py` excuses one such connection in a run, for
    Caddy 2.11.9 only, and prints it. When a Caddy release has the fix and
    is pinned here, remove that exception and this entry. The fault is
    recorded in CRM-008.
- A deploy that stops after compose has replaced a blue/green service's
  container, with the new container not ready, leaves the candidate
  serving and exits 5. Each later run tries to bring the service up again
  from the live release; a fix that needs a new release must wait until
  that succeeds, or a person removes the candidate after restoring the
  service by hand.

- The comparison reads SQLite databases row by row, matching rows by their
  primary key, or as whole rows in a table without one. It cannot tell that a
  new column holds the wrong values. A dropped column that held values is
  named in the log and does not stop the update. A file other than a database
  is checked only for being there still, not for its contents. SQLite's virtual
  tables, such as a full-text index, are not compared.
- Equal values say that the two versions define the same tables and columns.
  They do not prove that both write the same format inside a JSON or text
  column, so every readiness check and probe still runs.
- The private check has no network. An app that needs another service before it
  answers `/readyz` fails the check, and is not updated by itself.

## 13. Open decisions

- When each existing server moves to the engine, and in which order.
- Whether a failed candidate should hold its commit (it does now, as after
  a rollback), or let the next push try again without `vps-release
  unhold`.
