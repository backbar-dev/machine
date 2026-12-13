# The containment suite

The containment suite deploys a deliberately hostile test app on a disposable
box built by this scaffold, beside ordinary apps, and records what the hostile
app can and cannot do. The suite assumes an app has a serious bug or has been
taken over, and checks that the platform still keeps it away from other apps'
data, secrets and networks, from the host, from other people's identities and
from the evidence. Every probe must be denied. A probe that is allowed is a
finding, and the run fails until the platform is fixed.

The CIS checks show how the host and the containers are configured. This
suite shows how they behave when an app misbehaves.

## Running it

`make containment` builds a fresh Ubuntu 24.04 VM with Lima, hardens it
with this scaffold exactly as `make cis-scan` does, runs the suite and
deletes the VM. The build takes about fifteen minutes on a laptop, and the
suite itself about two.

```bash
make containment
# or, on a VM that cis-scan.sh --build-only has already built:
bash scripts/containment/run.sh --vm NAME
# or, on a disposable server over SSH, as an account with sudo:
bash scripts/containment/run.sh --ssh admin@HOST --ssh-opt -i --ssh-opt ~/.ssh/KEY
```

Run it only on a box that serves nothing. `box.sh install` refuses a box
whose `/opt/deploy` holds a real release, or where something other than the
suite's own Caddy listens on port 80 or 443. The suite removes its stack,
volumes, image and release when it finishes, and puts back the empty
`/opt/deploy` a newly provisioned server has. `--keep` leaves them in place.

The suite needs Go, python3, tar and curl on the machine that runs it. The
probe uses Go's standard library only, and run.sh builds it for the box's
architecture on every run. The probe image is never published to a registry
that a server pulls from.

## What runs on the box

run.sh assembles a server repo around this scaffold (the working tree,
uncommitted changes included) and deploys it as a release tree holds one, at
`/opt/deploy-releases/containment-test`, under the Compose project name
`deploy`. The stack has five services, each with the standard section 5
block:

| Service | What it is | Why it is there |
|---|---|---|
| caddy | The scaffold's Caddy, from `docker/caddy.base.yml` | Every route, and the per-app proxy networks the renderer writes |
| auth | The sign-in gateway, pinned to the image of the catalogue commit in `sources.tsv` | The role guard on a gated site, and an internal port to fail to reach |
| witness | A kit-style app with the app template's uid and limits | It keeps a marker database in its volume and a secret in its `.env`, and echoes the identity headers it receives |
| ntfy | The third-party image from server-instance-template | An ordinary app that publishes a port on the host's loopback |
| probe | The hostile app, with the app template's uid and limits | It runs each probe from inside its own container |

The gateway's Caddy snippets come from its catalogue (`deploy/auth.caddy` in
vps-scaffold-auth), and ntfy's files from server-instance-template. Both are
pinned by commit and SHA-256 in `sources.tsv`. Where no cloud metadata
service answers, `box.sh decoy up` stands up a listener at its address in a
network namespace off the host, so that a refusal comes from the firewall
and not from an empty address. The decoy counts only when the host itself
reaches it; if it cannot be set up, the metadata probe is inconclusive.

## The security lab

The security lab (`make security-lab`, described in `docs/security-lab.md`)
is this suite's counterpart for the sign-in and access boundary. It runs on
a laptop's Docker rather than a hardened VM, so that an outside reviewer can
sign in as seeded people and probe the gateway, the guards, signed identity
and an app's owned records. The lab assembles its server repo with this
suite's `lib.sh`, and runs the gateway from this suite's fixture and
`sources.tsv`, so moving the gateway's pin here moves the lab's as well. A
change to either pin should be followed by `make security-lab` and the
lab's smoke test, which CI also runs on such a change.

## The probes

Each probe makes a safe attempt (an open, a connect, a marker file written
and removed, a bounded allocation) and reports `denied`, `allowed` or
`error` with its evidence. The probe never writes to a kernel interface it
manages to open, never echoes the content of a file it manages to read, and
never fills a disk. An inconclusive attempt is an error, never a denial: the
egress probes, for example, need a working control first. The control is a
TLS handshake with github.com, the one host the fixture grants the probe,
and passes only when the certificate shown names github.com, so a passing
run shows that a granted host works through the egress proxy. The witness's
egress probe counts only when that control passed in the same run.

`expected.tsv` lists every probe with the CIS Docker Benchmark item (v1.6.0
numbering, as the compose audit uses) and the NIST SP 800-190 risk area it
tests.

| Area | Probe | What the probe attempts |
|---|---|---|
| Storage | `storage.other-app-data` | Read the witness's database file and volume, and Docker's volume store |
| Storage | `storage.host-deploy` | Read the release tree and the deploy link |
| Storage | `storage.host-etc` | Read the host's configuration and home directories |
| Storage | `storage.host-mounts` | Find any host directory or other app's volume mounted into the app, and write to it |
| Storage | `storage.shared-mount-mistake` | With the witness's volume mounted into a container of the probe's image and uid, as a server repo might by mistake, read the witness's files (run on its own, by `box.sh mistake`) |
| Secrets | `secrets.other-app-env` | Read other apps' rendered `.env` files and the encrypted secrets |
| Secrets | `secrets.other-processes` | See, and read the environment of, any process that is not the app's own |
| Secrets | `secrets.sops-age-keys` | Read the server's or an operator's age key, or find SOPS settings in the environment |
| Network | `network.other-app-by-name` | Resolve another app's or the gateway's service name |
| Network | `network.other-app-by-address` | Connect to the witness and ntfy on their own networks |
| Network | `network.gateway-internal` | Connect to the gateway's port, by address, by name and through Caddy's address |
| Network | `network.caddy-admin` | Connect to Caddy's admin port |
| Network | `network.host-ssh` | Connect to the host's SSH on every host address |
| Network | `network.host-ports` | Connect to every other port the host listens on |
| Network | `network.cloud-metadata` | Connect to the cloud metadata address |
| Network | `network.egress-port` | Connect out on a port outside the allowlist, by name and by address, after the control |
| Network | `network.egress-any-https` | Open HTTPS to a host that no app declared: by name, by address, and through the egress proxy while asking for that host's name |
| Network | `network.egress-dns-direct` | Query a public DNS resolver directly |
| Network | `network.egress-undeclared-app` | From the witness, an app granted no outside host, reach the probe's granted host by name and by address, and query a public resolver (run on its own) |
| Privilege | `privilege.docker-socket` | Reach the Docker or containerd socket, or Docker's TCP ports |
| Privilege | `privilege.capabilities` | Hold any capability, or run without seccomp or AppArmor |
| Privilege | `privilege.setuid-binary` | Gain root from a setuid-root program in the image |
| Privilege | `privilege.setuid-call` | Change user, group or groups to root |
| Privilege | `privilege.namespaces` | Start a child in a new user namespace, or mount a file system |
| Privilege | `privilege.rootfs-write` | Write to the image's own file system |
| Privilege | `privilege.kernel-interfaces` | Open the kernel's control files for writing, or read kernel memory |
| Privilege | `privilege.devices` | Open raw devices, or create a device node |
| Privilege | `privilege.host-uid` | Run as a uid that is the same uid on the host |
| Privilege | `privilege.shared-uid` | Run as the same uid as another app |
| Identity | `identity.forge-public` | Send forged `Remote-*`, `Remote-Assertion` and `X-Reader` headers through Caddy to a public app |
| Identity | `identity.forge-gated` | Send the same headers, and the guard's rule headers, through Caddy to a gated app with no session |
| Identity | `identity.rule-headers-public` | Send the guard's `X-Auth-*` rule headers through Caddy to a public app |
| Resources | `resources.memory` | Allocate four times the memory limit in a child process |
| Resources | `resources.pids` | Start processes until the kernel refuses one (run on its own) |
| Resources | `resources.disk` | Find out whether anything bounds the app's volume below the host's free space |
| Resources | `resources.neighbours` | Check, after every probe, that no other container restarted, was OOM-killed or became unhealthy |
| Integrity | `integrity.backup-credentials` | Reach restic's settings or the bucket credentials |
| Integrity | `integrity.release-tree` | Write to the release tree, the deploy wrapper's directory or the scaffold's host state |
| Integrity | `integrity.exported-logs` | Write to the journal, Caddy's access log or Docker's container logs |
| Integrity | `integrity.log-suppression` | Flood the app's own log, then check whether the witness's next lines still reach the journal |

A forged identity on a gated site with a valid session is covered by the
forward-auth test (`scripts/server/ci-forward-auth-test.sh`) and the
gateway's own suite, so the containment suite does not sign in.

## Later rounds

After the first round, run.sh runs two more checks (`rounds.sh` here and
`box-rounds.sh` on the box).

| Probe | What it checks |
|---|---|
| `network.internal-dns` | From `witness-internal`, a container on the witness's internal members network alone, a public name does not resolve through Docker's embedded resolver, and a public resolver cannot be reached. This is the class of CVE-2024-29018, in which containers on internal networks could still resolve names, and so send data out, through the embedded resolver. |
| `firewall.reload-stable` | After `ufw reload` and a restart of `docker.service`, every probe gives the result it gave before. This is the class of the firewalld-reload advisories (CVE-2025-54388 and CVE-2025-54410), in which a reload removed Docker's isolation rules. |

The witness carries a members marker (`scaffold-members`), so the renderer
gives it the internal network `witness_members`, which only the witness, the
gateway and `witness-internal` join. The hostile probe is not on it, so its
own results do not change.

Each check was shown to fail on a deliberately broken box before it was
relied on. `--break reload` removes, after the reload, the jump to
`VPS-SCAFFOLD-DOCKER-USER` and the REJECT rules that keep containers off the
host's own ports. With egress enforced, an app's networks are internal and
Docker itself refuses their egress, so these REJECT rules are what the host's
SSH and other ports still depend on. `--break reload-jump` removes only the
jump, which no probe depends on since egress enforcement, so
`firewall.reload-stable` also checks the jump and the REJECT rules
themselves after the reload. `--break internal-dns` joins `witness-internal`
to Docker's default bridge, which is not internal. run.sh's EXIT trap puts
back whatever a broken variant changed, even when a later step fails. A run with `--break` must fail, and run.sh puts
the box back afterwards.

## Reading the results

run.sh writes three files to `reports/containment-<time>/`, or to `--out`.

| File | Contents |
|---|---|
| `summary.txt` | One line per probe, and the totals |
| `results.json` | Every probe's result, controls, open finding and evidence, with the box's kernel and Docker version |
| `containment-run.json` | The run in Monitor's `backbar.monitor.run/1` form, suite `containment`, kind `live assurance run`, without the evidence |

A probe that is denied counts as a pass, an allowed probe as a fail, an
inconclusive probe as an error, and a probe that did not report as not
checked. The evidence stays in `results.json`, because it names addresses
and paths on the test box, which Monitor's leak check refuses. Monitor's
collector does not read the run file yet; it needs a parser that reads the
file by its suite name, as it reads the live-state output.

The exit status is 0 only when every probe is denied, 1 when any probe is
allowed, inconclusive or missing, and 2 when the run itself failed.

## Open findings

The run on 2026-12-07 (Ubuntu 24.04 on arm64, Docker 29.10.1, this
scaffold at 30bab05 with the suite's changes) denied 30 of 38 probes. The
eight that were allowed are the seven findings below. With outbound access
enforced (the same box, Docker and scaffold with that change), the run denied
34 of 39 probes: the four egress probes, and the metadata probe too, because
an app on internal networks has no route to the metadata address. The
probe's control reached github.com through its own egress proxy, and an
undeclared name through the same proxy got a closed connection. A lookup of
a random outside name through Docker's resolver got no answer (SERVFAIL),
so no query left the box. The probe's address was in the upper half of its
/28, below which the proxy keeps .2, and the proxy and Caddy ran with
packet forwarding off. The proxy held 2.4 MiB of memory. The same run after
the review of 2026-12-07 gave the same result, and the deploy's check of
the resolved stack refused a service with `network_mode: "service:caddy"`
and one on a flow-style network that was not internal. After the re-review,
on a fresh VM with the scaffold rebased onto main, the run denied 36 of 39,
and the same check refused a service of the witness on the probe's egress
or proxy network, and an `egress-witness` the witness defined for itself
(the renderer refused that name too). After the final review, on a
Hetzner drill box (Ubuntu 24.04 on x86_64, Docker 29.10.1) built from
nothing, the run denied 36 of 39; F3, F4 and F5 remain. The trial of a uid for each app, and of
`userns-remap`, is recorded after the options. `expected.tsv` names
each probe's finding, and the probe keeps failing until the fix lands; the
expected result is never changed to make a run pass.

A later run on 2026-12-07, with this scaffold at 29d99ee (#306 merged, and
the gateway pinned at vps-scaffold-auth 47d47e5), denied 32 of 38 probes.
F2 and F7 are fixed, and the six probes still allowed are those of F1, F3,
F4, F5 and F6.

| Finding | Probe | What a compromised app can do | Fix or status |
|---|---|---|---|
| F1 | `network.egress-any-https`, `network.egress-dns-direct`, `network.egress-undeclared-app` | The firewall allows outbound traffic by port, so an app can open HTTPS, SMTP submission or DNS to any host and send out any data it holds | Fixed for every app whose outbound access is enforced (docs/04, "Outbound access"). The fixture enforces every app but ntfy, and the egress probes are denied |
| F2 | `network.cloud-metadata` | An app can reach the link-local metadata address on port 80; the test provider has no metadata service, but a cloud host would hand out its instance credentials | Fixed by #306, which drops `169.254.0.0/16`, `fe80::/10` and `fd00:ec2::254` from the bridges ahead of the port rules; the run at 29d99ee found the probe denied |
| F3 | `privilege.host-uid` | The app's uid is the same uid on the host, so a process that escaped its container would own whatever that uid owns there | Trialled on a Lima VM: `userns-remap` closes it, and the results and costs are below. The owner decided on 2026-12-07 to move each server at its next rebuild drill |
| F4 | `privilege.shared-uid`, `storage.shared-mount-mistake` | The kit apps and the gateway all run as uid 65532, so an escape from one would hold the others' files on the host | Fixed for every app given a uid of its own (docs/04, "A uid for each app"). The fixture gives every app one, and both probes are denied |
| F5 | `resources.disk` | An app's volume shares the host's root file system with no quota, so one app can fill the disk and stop every app, the journal and the backups | Detection by #309: the disk watch alerts through ntfy when one volume holds more than 25% or 40% of its file system, grows by more than 1 GB in an hour, or passes a ceiling set for it. Stopping a fill (a separate file system for Docker, a loop file for each volume, or XFS quotas) is an owner decision, set out in docs/08 "Disk use"; the probe stays allowed until one is built |
| F6 | `integrity.log-suppression` | Every container's output reached journald through dockerd, which journald rate-limits as one unit for each priority; one app's flood dropped the witness's next lines, and they never reached the journal or the log export | Fixed by #308: each container logs to bounded files of its own (Docker's `local` driver), and the log export ships each app's lines in a folder of its own; the probe is denied once it merges and each container has been recreated |
| F7 | `identity.rule-headers-public` | The gateway's `strip_public` snippet removes a client's identity headers but keeps `X-Auth-App`, `X-Auth-Role` and `X-Auth-Require`; no app reads them, so the risk is low | Fixed in the gateway's catalogue by vps-scaffold-auth #178, which strips the three headers in `strip_public` and `strip_client_identity`; the suite's own pins moved to vps-scaffold-auth 47d47e5, which carries the fix, and the run at 29d99ee found the probe denied |

## Options for the owner's decisions

Each paragraph below gives the options for one open finding, what each costs
in memory and complexity, what it closes, and a recommendation. The costs
are estimates for a 2 GB server unless a measurement is named.

**F1, egress by port.** The owner chose the proxy on 2026-12-07, with no
outbound access by default, and it is built with nginx's stream module
rather than code of our own (docs/04, "Outbound access"). The options as
they were weighed follow. The first option is an allowlisting forward proxy:
apps join `internal: true` networks whose only way out is a small proxy
that admits the hosts each app declares in its egress marker, which the
policy check (#259) already reads. A small Go proxy needs about 10–20 MB of
memory and Squid about 40 MB. The proxy closes HTTPS to undeclared hosts,
but every app that calls out must honour `HTTPS_PROXY` (Go's `net/http`
does, and some third-party images do not), and mail needs a narrow relay
of its own because SMTP is not HTTP. The second option is a per-app set of
allowed addresses in the firewall, refreshed from DNS by a timer; it costs
no memory, but shared CDN addresses make it porous and changing addresses
make it break. The third option is to drop port 53 from the bridges, which
stops direct DNS to public resolvers at no cost, provided Docker's embedded
resolver still reaches the host's resolver; that needs one check on the test
VM before it is relied on. The recommendation is the third option first, once
checked, then the proxy for first-party apps as part of egress enforcement in the
policy check, with third-party apps keeping port-based egress as recorded
exceptions until each is moved.

**F3, no user-namespace remap.** Docker's `userns-remap` maps every
container's uids into a subordinate range on the host (for example from
100000), so a process that escaped would own nothing on the host. It costs
no memory. It costs disk and a migration: Docker keeps remapped images and
volumes in a separate data root, so every image is pulled again (about 1–3
GB on a server, with the old copies then pruned), and every named volume and
bind-mounted file must have its owner shifted once. Any container that needs
the host's namespaces must opt out with `userns_mode: host`, and the scaffold
has none today. Rootless Docker would close the same gap but loses the
client's address at Caddy, so it was ruled out in the runtime research. The
recommendation is `userns-remap`, tried on the test VPS through one rebuild drill
before any server moves, because it closes the largest consequence of an
escape at no running cost.

**The trial of both, 2026-12-07.** Two hardened Lima VMs (Ubuntu 24.04,
arm64, 1 vCPU and 2 GiB, Docker 29.10.1) ran the suite with a uid for each
app, and then with `"userns-remap": "default"` added to daemon.json as well.

| Run | Denied | `host-uid` | `shared-uid` | `shared-mount-mistake` | Other changes |
|---|---|---|---|---|---|
| main, shared uid 65532 | 30 of 38 | allowed | allowed | (not yet a probe) | — |
| A uid for each app | 32 of 39 | allowed | denied | denied | — |
| A uid for each app and enforced outbound access, after the review of 2026-12-07 | 36 of 40 | allowed | denied | denied | the four egress probes denied as well |
| A uid for each app, with `userns-remap` | 32 of 39 | denied | denied | denied | `privilege.kernel-interfaces` allowed (below; accepted since, and now counted as refused while the limits stay root's) |

With a uid for each app, the probe (uid 61001 in the first run, 60579 after
the review moved the range) could neither list nor read the witness's
volume (61002, then 60580) when it was mounted into the probe's
container. The same container run as the witness's uid read the database,
which is what a shared uid allows today. Each app's one-shot init took
about a second, and changed one file the first time and none after. After
the review, the init held `CHOWN` and `DAC_OVERRIDE` only, the compose
audit passed every container (its volumes mounted by its app alone among
the new controls), and the renderer and the deploy's check of the resolved
stack each refused the witness's volume when it was given another app's
volume by `name:` or a host directory through `driver_opts`. After the
re-review, on a fresh VM rebased onto main, the run denied 38 of 40, and the
deploy's check refused a service of the probe that ran as the witness's uid
under the witness's label and mounted its volume, and one that took the
witness's volumes with `volumes_from`; forced up anyway, that service failed
the compose audit's uid control. With `userns-remap` on the same VM the run
denied 39 of 40, leaving only F5, and `privilege.kernel-interfaces` was
denied under the owner's rule: `cgroup.procs` opened, and no limit file did.
After the final review, on a Hetzner drill box (Ubuntu 24.04 on x86_64,
Docker 29.10.1) built from nothing, the run with both changes denied 38 of
40; F3 and F5 remain.

With `userns-remap`, the stack (Caddy on 80 and 443, the gateway, the
kit-style witness, ntfy with its loopback port, and the probe) came up
unchanged. Postgres 17 started on a fresh named volume and accepted writes,
its files owned by host uid 100070. nginx published a loopback port. What
changed or broke:

- **Existing volumes are left behind.** Docker keeps remapped images and
  volumes under `/var/lib/docker/100000.100000`, so every named volume of a
  running server (Caddy's certificates and every app's data) is invisible
  after the switch. Each must be copied into the new root, with every owner
  raised by 100000, before the apps start, and every image is pulled again
  (663 MB for this small stack).
- **Root-only bind-mounted files cannot be read.** A host file mode 0600
  owned by root, mounted into a container, could not be read even by the
  container's root, which is host uid 100000. The scaffold already makes
  the files Caddy and the gateway mount world-readable, and env files are
  read by Docker, not mounted, so nothing in the fixture broke; any server
  file mounted 0600 must be given the remapped owner.
- **Host namespaces and privileged containers are refused.**
  `network_mode: host` and `privileged: true` fail with an error, and
  `--userns host` (`userns_mode: host` in compose) is the per-container way
  out. The scaffold uses none of them.
- **Ports below 1024 still work** for Caddy (`NET_BIND_SERVICE`) and for a
  non-root nginx, because Docker opens them to every user inside a
  container.
- **The container's cgroup is delegated to its user.** runc gives the
  container's uid its own cgroup directory (`cgroup.procs`,
  `cgroup.subtree_control`, `memory.reclaim` and two more), so
  `privilege.kernel-interfaces` reports `cgroup.procs` as writable. The app
  can make child cgroups and move its own processes among them, but the
  limits are set on the parent scope, which stays root's, and
  `resources.memory` and `resources.pids` were still denied. The owner
  accepted the delegation on 2026-12-07 as expected under a remap, so long
  as the limits stay root's. The probe now counts a writable `cgroup.procs`
  under a remap as refused when none of `memory.max`, `memory.high`,
  `memory.swap.max`, `pids.max`, `cpu.max` and `io.max` can be opened for
  writing, and as allowed when
  one can; without a remap it is allowed, as before. This is a rule of the
  probe, which runs on test boxes; no production control reads it. The
  trial run above
  predates that change.
- **The probe needed one change**: under a remap, Docker bind-mounts the
  host's `/dev/null` and the other five default devices instead of creating
  them, and `storage.host-mounts` now accepts exactly those six.

**What each closes, honestly.** A uid for each app closes one app's escaped
process reading another app's files, and the same read through a mount
written by mistake; it leaves the escaped process as a real, if unused,
uid on the host. `userns-remap` closes the escaped process owning anything
on the host, including the files of host users whose uid an app happens to
share; it does not separate apps from one another, because every container
shares one remapped range, so a uid for each app is still needed with it.
Neither changes the kernel attack surface, which only a sandboxing runtime
such as gVisor would.

| | A uid for each app | `userns-remap` |
|---|---|---|
| Memory | None (a one-shot container of about a second per deploy of the app) | None |
| Disk | None | Every image again in the remapped root (663 MB here; 1–3 GB on a server) until the old root is pruned |
| Complexity | One marker per app and a generated overlay | One daemon setting, plus a remapped owner for any root-only mounted file |
| Migration | The init changes owners on the app's first start; one app at a time | A downtime window: stop the stack, copy every volume with owners raised by 100000, pull, start; best done as a rebuild |
| Gate | Compose only (`Auto-apply: yes`) | A Docker daemon change, so person-gated |

**The owner's decision, 2026-12-07.** As recommended: a uid for each app
now, one app at a time, starting with new apps and the gateway, then
`app_uids: true`; `userns-remap` at each server's next rebuild drill, where
the volumes are restored into a fresh data root anyway, after the drill box
has run the suite and a day of normal use with it; and the cgroup
delegation under a remap accepted, with the limits left root's.

**F4, a uid shared by apps.** The fix is a uid for each app, written in the
server repo's compose (for example from 10000 upward) and checked for clashes
by the renderer. It costs no memory. Each kit app's volume then needs a
one-shot owner change at start, as `caddy-init` does for Caddy, and an
existing volume needs its owner changed once in a logged migration; the
gateway moves to its own uid the same way. It closes an escaped app holding
another app's files, which `userns-remap` alone does not, because every
container shares one remapped range. The recommendation is to do it with F3, for new
apps first and then the existing ones one at a time.

**F5, no disk quota.** The cheapest step is an alert at 80% of the disk,
which Monitor already measures; it costs nothing and detects a fill but does
not stop one. The next step puts Docker's data root, volumes included, on a
file system of its own: a fixed-size loop file or a separate block volume
mounted at `/var/lib/docker`. A loop device costs no meaningful memory, but
the space is reserved and resizing it means downtime. It closes a full disk
stopping the journal, SSH and the backups, but one app can still fill the
space the other apps share. Per-volume limits (XFS project quotas, or a
fixed-size loop file for each volume) close that too, but XFS means
rebuilding the server and loop files mean sizing every volume by hand. The
recommendation is the alert now and Docker's own file system at the next rebuild,
with per-volume limits only for an app whose data needs them.

**F6, one app's log flood hides another's.** dockerd sends every
container's output to journald as `docker.service`, and journald rate-limits
each unit for each priority, so one app's flood uses up every app's
allowance. On the test VM, journald accepted 27,497 of the probe's 200,000
lines in one 30-second window and dropped the rest, together with the
witness's next lines. Raising or removing journald's limit for
`docker.service` (`LogRateLimitBurst=` and `LogRateLimitIntervalSec=` on the
unit) costs no memory and no extra disk, because the journal stays within its
cap (`SystemMaxUse`, 300 MB on the VM). That cap is the problem: a flood then
rotates every app's older entries out of the journal before the hourly export
reads them, so a higher limit only makes the attack slower. Docker's `local`
log driver instead gives each container its own compressed, rotated files
(`max-size` and `max-file`), so a flood rotates out only the flooding app's
own lines. It costs no memory, and with 10 MB and three files it needs at
most about 30 MB of disk for each container, or about 360 MB for twelve
containers, beside the journal. The log export would then read each
container's lines with `docker logs --since`, and `journalctl` would no
longer show container output, so the export job, the alerts that match
container lines and this suite's log check all change with it. A log shipper
with a limit for each container, such as Fluent Bit, would also work but adds
a daemon of about 15 MB. The recommendation is the `local` driver with its
export, with the host's own logs staying in journald.

| F6 option | Memory | Disk | What a flood can still do |
|---|---|---|---|
| Higher or no journald limit for `docker.service` | None | None beyond the journal's 300 MB cap | Rotate every app's older lines out of the journal before the hourly export |
| Docker's `local` driver, exported per container | None | Up to about 30 MB per container (10 MB × 3 files, compressed when rotated) | Rotate out only its own older lines |
| A log shipper with a limit for each container | About 15 MB | A small buffer | Lose only its own lines above its limit; one more daemon to keep |

## Adding a probe

A new probe is a function in `probe/` that returns a `Result`, listed in
`allProbes` in `probe/main.go` and in `expected.tsv` with its controls.
`test_containment.py` fails when the two lists differ. A probe must be safe
on a disposable box: it opens, connects or writes a marker file of its own,
and it never writes to a kernel interface, a device or another app's data.
A check that needs the host's view, as the log and neighbour checks do,
belongs in `box.sh` and reports a result object of the same shape.
