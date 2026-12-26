# 15 — The release tree

Status (2026-12-08): the release tree is the default (`deploy_release_tree:
true`), and every production server runs restricted mode on it. The checkout
layout needs the `checkout-layout` exception (docs/08). Owner decisions are
recorded in §2.

## 1. The weakness this closes

In the checkout layout `/opt/deploy` is a git checkout owned by the deploy account. `vps-deploy`
runs as root and checks that checkout carefully (clean tree against a private
index copy, branch and upstream, the scaffold pointer, untracked hooks, the
signature on HEAD), then executes what is in it: compose files, Caddy
snippets, app hooks and the rendered secrets. Between the moment root checks a
file and the moment root uses it, the deploy account can still write to it. In
restricted mode the deploy account is meant to be unable to act as root, so
that window is a privilege boundary with a hole in it (the first point under
"What this does not protect against" in docs/13-secrets.md).

The cure is for root to use only files the deploy account cannot write: root
fetches the repository itself, verifies the commit itself, and exports that
commit into a tree it owns. Nothing the deploy account can touch is consulted
or executed.

## 2. Decisions (owner, 2026-11-02 and 2026-11-03)

1. Root owns git state for the release path. This lifts the 2026-10-31 rule
   that root must not own git state: that rule existed because root and the
   deploy account shared one repository, and the mixed ownership broke deploys.
   In this design the two never share a repository.
2. Releases are versioned. Each deploy exports into
   `/opt/deploy-releases/<commit>`, and `/opt/deploy` becomes a symlink that is
   switched to the new release in one rename. A deploy cannot leave a
   half-updated tree, and rollback is switching the link back.
3. Nothing is hand-placed inside a release. Files that today live untracked in
   `/opt/deploy` move to SOPS (secrets), a Docker volume (anything a container
   writes) or out of the deploy path altogether. The renderer's whole-file
   mode (docs/13 "Whole files") carries a secret that is not a dotenv file.

## 3. How a deploy runs

All steps run as root, one deploy at a time (a lock in `vps-deploy` and
another in `vps-release`), under `env -i` with no system or global git
configuration or attributes, hooks disabled, replacement objects ignored,
objects checked on fetch, and only the `https` and `ssh` transports allowed.
A failed fetch fails the deploy; it never falls back to the cached tip.

Each step that uses the network (`fetch` and `ls-remote`) has a hard limit of
its own, 300 seconds for a fetch and 25 for a question. `vps-release` ends git
and its connection at the limit, tries once more, and then exits 69. That is
no verdict on a commit, and nothing has changed. The limit covers the network
step only, so it never ends a deploy that is changing containers. Before each
try, `vps-release` removes the lock files and the partial pack that a killed
git can leave. `sudo vps-release status` shows the live commit, the held
commit, the release run at work and when each repository last answered.
`current`, `held`, `held-why` and `previous` do not wait for a release run at
work: they say that one is at work, and answer.

1. **Fetch.** `/var/lib/vps-deploy/repo.git` is a root-owned bare mirror of
   the server repo. Root fetches `origin/<deploy_branch>` into it with the
   read-only deploy key at `/etc/vps-scaffold/deploy-key` (root, 0600) and a
   pinned `known_hosts`, never the deploy account's SSH configuration.
2. **Choose the commit.** The commit to deploy is the fetched tip, never a
   name the deploy account can influence.
3. **Verify.** The signature check of today's `vps-deploy` runs against the
   mirror, with the same root-owned trust stores (`/etc/ssh/allowed_signers`,
   `/etc/vps-scaffold/gnupg`). It covers every commit from the baseline to the
   tip, not the tip alone. The baseline is the last tip `vps-release` verified
   in full (`/var/lib/vps-deploy/verified`), else the commit last deployed
   (`last-deployed`); a first run, with neither, takes the tip as the baseline
   and records it. A baseline the mirror cannot place against the tip stops
   the run until a person runs `sudo vps-release trust COMMIT`. A tip that is
   strictly older than that baseline (a force push or a reset to an earlier
   commit) is refused by `prepare` and `check-commit` in the same way, and is
   accepted only after `sudo vps-release trust COMMIT` names it. `check-commit` exits 1 only when the gate refuses a commit, and exits 2 when it could not make the check (for example, the mirror does not hold the commit yet); the deploy poll alerts on 1 and tries again on any other status. `trust` also clears the deploy poll's record of any commit it refused, so the poll looks at the branch again.
4. **Fetch the scaffold.** The scaffold commit is the gitlink recorded in the
   verified commit. Root fetches it into `/var/lib/vps-deploy/scaffold.git`
   from the repository named by that commit's `.gitmodules`. During the move,
   only `https://github.com/uppertoe/vps-base-template` and
   `https://github.com/backbar-dev/machine` are accepted (including their
   GitHub SSH and `.git` forms). `release.env` cannot add another source.
   The old and new histories have separate refs, and the selected repository
   is fetched before every ancestry check, replacing any legacy cached ref.
   The gitlink must be an ancestor of that repository's `main`; a commit from an
   unmerged branch, or from any other repository, is refused. A drill box (the
   `/etc/vps-scaffold/drill-box` marker) may take a commit from any branch of
   the pinned repository. The ancestry rule is one function
   (`scaffold_commit_ok`), written so that a signed-release-tag rule can
   replace it. The same function holds the scaffold floor: the commit must
   record, in `ansible/roles/deploy-user/files/scaffold-gate-level`, a gate
   level at least the one `vps-release` expects, under either repository, so
   that a downgrade cannot bring back an older stack gate at the next host
   apply. A commit from the old repository must also be an ancestor of its
   ceiling, the commit that was its main when Machine moved. No commit there
   carries the gate level, so the old repository admits no commit at all, and
   a server must move its scaffold to `backbar-dev/machine` before it takes
   this release.
5. **Export.** `git archive` of the verified commit, and of the recorded
   scaffold commit into `scaffold/`, unpacks into
   `/opt/deploy-releases/.<commit>.partial`. Every file is root-owned, files
   0644 and executables 0755 exactly as git records them, directories 0755.
   A file git marks as a symlink is refused if it points outside the release.
6. **Render secrets.** `vps-secrets-render --repo <release>` decrypts
   `secrets/**/*.sops` into the release, root-owned, 0600, and installs a
   backup set under `secrets/backup/` into `/etc/restic` (docs/13).
7. **Switch.** The partial directory is renamed to its final name, a new
   symlink is created beside `/opt/deploy` and renamed over it, and the switch
   is appended to `/var/lib/vps-deploy/history`. `vps-deploy` and the app
   wrappers set `COMPOSE_PROJECT_NAME=deploy`, so the project name and the
   container names do not change. Anything else that runs Compose against
   `/opt/deploy` should do the same, or the server repo's compose file should
   carry a top-level `name: deploy`: without either, a caller with no `PWD`
   names the project after the release directory.
8. **Run.** Images are pulled before the switch, so an unreachable registry
   fails the deploy with the running release in place. The stack gate then
   checks the release, and its last check asks the release's own pinned Caddy
   whether it accepts the configuration that the release would load ("The
   Caddy check", below). Each pulled image's
   declaration is then compared with what the server allows, and an image
   that asks for more is held back while the rest deploys (docs/04, "What an
   app may declare"). App hooks and `docker
   compose up --wait` then run, as today, from `/opt/deploy`. The first
   switch from a checkout recreates every container once, so none keeps a
   mount opened in the old checkout; later deploys recreate only the services
   whose settings or mounted files changed ("What a deploy recreates",
   below). Before `compose up`, the
   pre-deploy check of each app that asks for one runs against the new image
   and the release's settings. When an app's check fails, its running
   containers are not replaced and the rest of the release comes up without
   them (docs/04, "A pre-deploy check"). Once the containers are
   healthy, the acceptance probes ask the local Caddy for every site in the
   release's access table (docs/05, "Acceptance probes"). A failed probe
   makes the deploy exit non-zero; when the deploy changed no app hook, and
   each service whose image changed declares that the previous version can
   read its data, it is also rolled back (§4, "Automatic rollback");
   otherwise the release stays live, held, and the alert says why.
   App hooks run as root from the release and must not write inside it; a
   release never changes after its export.
9. **Keep three.** The current release and the two most recently deployed
   before it are kept for rollback; older ones are removed.

If any step before the switch fails, `/opt/deploy` still points at the
previous release and nothing has been restarted.

### The Caddy check

A configuration that Caddy refuses stops Caddy, and every site on the server
stops with it. The stack gate therefore runs
`check-caddy-adapt.sh --compose-config` before anything changes. It is the
check that server CI runs, from root's own copy in
`/usr/local/lib/vps-scaffold`, and it uses the image, the memory limit and the
settings of the release's `caddy` service. `run-caddy.sh` assembles the
configuration inside a container that has no network, no Docker socket
and a read-only filesystem. Its one capability is `NET_BIND_SERVICE`, as for
the live service, because some official Caddy images do not start without it.
The container mounts the `Caddyfile`,
the rendered bundle and the read-only files that an app adds to Caddy from its
own folder.

| What happens | What the deploy does |
|---|---|
| Caddy accepts the configuration | The deploy goes on. |
| Caddy refuses it, or the `Caddyfile` or the bundle is missing | The deploy is refused with the alert "Deploy refused: Caddy configuration". The sites and `/opt/deploy` are unchanged. |
| Caddy refuses it, and a person ran `vps-deploy --rollback` | The rollback goes on, because that release has already run, with the alert "Stack gate: Caddy may refuse this rollback". |
| The pull fails | The deploy has already stopped, before the check. |
| The image is missing, Docker fails, or the check runs short of memory, files or its two minutes | The deploy goes on, with the alert "Stack gate: the Caddy configuration was not checked". |
| The `Caddyfile`, the bundle or `run-caddy.sh` is a link, or `run-caddy.sh` starts Caddy in a way the check does not know | The same as the row above. |
| Caddy refuses it, and a route imports or reads a file that is on a volume or outside the release | The deploy goes on. The same alert is sent once, and not again until a check succeeds. |

An automatic rollback is not checked, because it returns to a release that has
already run.

The settings can be secrets, so the check passes them to the container through a
pipe and never writes them to a file or a command line. When Caddy refuses, the
check asks again with a made-up value for every setting and prints that second
answer, if it is the same. If it is not, the alert says only what kind of error
it is and gives the line number where Caddy names one.

Only Caddy's own answer refuses a deploy. A fault in the check says nothing
about the configuration, and refusing on it could stop the deploy that repairs
the server. The health wait and the automatic rollback still follow. The check
does not bind a port, obtain a certificate or read Caddy's volumes, so it
cannot find a fault that appears only there. An import with a wildcard that
matches nothing is only a warning to Caddy, so a volume's files that Caddy did
not need for its answer are not mentioned. A setting with a dot in its name
cannot be checked when a route reads it, and renaming the setting ends the
alert.

### The subnets of the networks

The proxy network of an app declared in `backbar.yaml` has a fixed subnet, and
so has the network that an enforced app shares with its egress proxy
([docs/04](04-server-repo.md)). Docker does not give one subnet to two
networks. Compose creates the networks of a new release before it stops the
containers of the old one, and it never removes the network of an app that has
left the release. After its other checks, the stack gate therefore compares each
network that the release adds with the networks on the server.

| What holds the subnet | What the deploy does |
|---|---|
| Nothing | The deploy goes on. |
| The network of an app that has left the release. No container has it, and the release that a rollback returns to does not define it | The gate removes that network, and the deploy goes on. |
| Any other network, such as that of an app that this release renames | The deploy is refused with the alert "Deploy refused: a subnet is in use". The alert names both apps, the subnet and the line to change. The sites and `/opt/deploy` are unchanged. |

`server-push check` finds a renamed app before the push, by comparing the
change with `main`. An app that is renamed therefore needs a subnet of its own:

1. In `apps/<new name>/docker-compose.yml`, change the line
   `# scaffold-proxy-subnet: 10.232.N.0/24` to a number that no app uses. The
   refusal names one.
2. For an app declared in `backbar.yaml`, run
   `python3 scaffold/scripts/server/render-backbar-compose.py <new name>`.
3. Run `bash scaffold/docker/render-caddy-routes.sh`, and push the result.

For an egress proxy's network, give the app another /28 in
`.generated/caddy/egress-subnets.tsv` and do step 3. The renderer keeps the
subnet that this file gives an app.

A rollback brings the old name back with its old network. A rollback that a
person runs is refused as a deploy is, because Docker would refuse the network.

### What a deploy recreates

A deploy after a stopped one recreates everything that changed since the last
completed deploy. Compose sees a change of image, settings or environment by
itself. For the files that a container mounts from the release, both engines
use two answers, and recreate a service that either one names:

- **The commits.** The new commit is compared with two others: the live release,
  and `last-deployed`, the last commit whose bring-up completed. They differ
  after a deploy that stopped after its switch, because `/opt/deploy` is then on
  that deploy's own release. A container may have the files of either, so a
  path that changed since either one counts. `vps-release prune` keeps the
  `last-deployed` release.
- **The running containers.** `vps-deploy-stale-mounts` reads from the kernel
  which release each running container's mounts came from, and compares those
  files with the new release's. This needs no record, so it also holds after a
  deploy that stopped part-way through, a rollback or a restart.

An unattended deploy compares images with the same two commits when it decides
whether an update may change an app's data. With the shell engine, it waits for
a person when a service that declares an incompatible migration has a different
image in either one.

When `vps-deploy-stale-mounts` is missing, fails, runs for more than five minutes
or cannot tell which release a mount came from, the deploy goes on with what it
did find and with the commits. One alert says so, and no further alert is sent
until a check succeeds.

`auto-deploy` asks the second question once a day and after each deploy. When
a container's files differ from the live release's, it brings that release up
again. It does so also while the newest commit is held, and the
hold stays. It acts once on each difference, because an app held back on purpose
keeps its older files.

A failed hook leaves the link on the new release. The hook may already have
changed data that the earlier release cannot read, and `auto-deploy` tries the
live release once more from there.

A server in the checkout layout compares commits only, and there every commit
since `last-deployed` counts.

### The two-signature rule

When `deploy_two_signature` is true, `vps-release prepare` and `check-commit`
apply the rule of `spec/backbar-yaml/v1/README.md` (A7.1) after the signature
check and before anything is exported. The deploy engine and the shell wrapper
both call `vps-release prepare`, so the rule lives in `vps-release` and in
the classifier `/usr/local/lib/vps-scaffold/vps-change-class`, which the
deploy-user role installs as root's own copy.

- The classifier compares the tree of the commit last accepted
  (`/var/lib/vps-deploy/accepted`, else the last deployed commit) with the tree
  of the tip. A change is routine when it only changes digests in existing
  `backbar-decisions.yaml` files, and a platform update when it only moves the
  scaffold pin with the values `check-server-files.sh` keeps in step with it.
  Every other change is widening.
- A routine change may carry its own render. A changed
  `apps/<copy>/docker-compose.yml` stays routine when the same copy's decisions
  file changes by digests only, nothing else differs, and the file is exactly
  what `render-backbar-compose.py` at the accepted commit's scaffold pin makes of
  the tip's two files. The renderer is read from root's mirror of the scaffold,
  never from the tip, and the committed compose file never feeds its own render.
  The same renderer must also reproduce the accepted commit's own folder byte for
  byte, so a renderer change after a pin move, or a hand edit signed in earlier,
  is carried forward only under the administrator's signature.
  A hand edit, a render by another renderer, a render beside a scaffold move, or
  a render for a copy whose decisions file did not change is widening.
- A widening change is deployed only when the newest commit in the range that
  carries an SSH signature from `/etc/ssh/allowed_signers` leaves only routine
  or platform-update differences to the tip. GitHub's web-flow key never
  counts, and an empty `allowed_signers` accepts nothing.
- A change that waits exits 3 from `prepare` and sends one ntfy alert for the
  commit. The running release stays.
- With the switch off, `prepare` logs one line that says what the rule would
  have decided.

## 4. Rollback

`sudo vps-deploy --rollback`, run by the admin account (the deploy account's
sudoers allows the bare `vps-deploy` only), switches `/opt/deploy` to the release deployed
before the current one (from the switch history) and runs step 8. It does
not fetch, so it works with GitHub unreachable, but it verifies the kept
release's signature again in case a signer has been removed since. The
commit rolled back from is then held: auto-deploy skips it until a new
commit reaches the branch, so the rollback is not undone within minutes. A
rollback is announced over ntfy, and any ordinary deploy clears the hold. The hold is re-checked under the deploy lock, so a
rollback that finishes while auto-deploy is waiting is not undone. A second
`--rollback` returns to the release just rolled back from; to go further
back, deploy an earlier commit through git instead. A rollback recreates
the services whose settings differ between the two releases, so a rollback
that changes an app's settings carries the same risk as a deploy that does:
check before running it
on an app whose key change is irreversible (an app's `DATA_ENCRYPTION_KEY`, for example).

### Automatic rollback (owner decision, 2026-11-06)

A deploy whose acceptance probes fail is rolled back by `vps-deploy` itself,
in the same run, when all of the following hold: the server deploys from the
release tree, the run was neither a rollback nor a redeploy of the commit already live,
`deploy_probe_rollback` is true (the default, written to
`/etc/vps-scaffold/release.env` as `PROBE_ROLLBACK=1`), the images in
`docker compose config --images` and the `apps/*/deploy.sh` files are the same
in both releases, there is an earlier release, and that release still verifies
against the root-owned trust stores. The wrapper then does what
`--rollback` does: it switches `/opt/deploy` to the previous release, holds
the failed commit, brings the previous release up from its own directory
(its images are still on the host, because the image prune runs after the
probes), records it in `/var/lib/vps-deploy/last-deployed` and runs the
probes against it. The rewind guard is not consulted for the switch back,
and the next forward deploy of a fixed commit passes it, because a fix
descends from the commit that is live again. One alert is sent, titled
`Deploy probes failed: rolled back to <commit>`, naming the failing hosts,
saying that the previous release is live again and whether its probes
passed, and ending with the way to resume: automatic deploys skip the
failed commit until a new commit reaches the branch, and
`sudo vps-release unhold` lets them deploy the same commit again once the
cause has been fixed outside the repo. The deploy still exits non-zero, so
`auto-deploy` records the failure as before.

A new image may migrate its data as it starts, and a changed hook may migrate
it directly, and the previous release may not read the result. Whether it
can is what the deploy engine finds out from the images and the data
(docs/deploy-engine.md, "Updates that change data"). The shell engine reads it
from the server repo, on each service, in `vps-scaffold.deploy.migration`
(docs/04):
- `none` or `compatible`: the previous version reads the data, so a deploy
  whose only image changes are of such services is rolled back like any
  other, and the previous image (still on the host) serves again;
- `incompatible`, or no declaration at all: going back could damage data,
  which is worse than a failing release that holds and alerts. The deploy
  stays live, the commit is held so automatic deploys do not apply it again,
  and the alert names the service and the reason. For a missing declaration
  it also says how to declare one.

A changed hook stays live and held in the same way. Hooks that merely ran do
not count: they run on every deploy and are idempotent. The operator decides
between `sudo vps-deploy --rollback` and a fix forward. The same
alert-only path, each with its reason in the alert, applies when
`deploy_probe_rollback` is false, when there is no earlier release, when the
earlier release no longer verifies, and when the run was itself a rollback or
redeployed the commit already live.
The checkout layout has no earlier release to switch to and always stays
live; its alert says that automatic rollback needs the release tree.

Should the previous release fail to come up after the switch back, the
alert is titled `Deploy probes failed and the rollback did not come up`,
names the release that `/opt/deploy` now points at, and asks for
`sudo docker ps -a`; the failed commit is held as above.

### The health wait, the watch and the limits (owner decision, 2026-12-10)

The rule above applies to three failures, not one, and each sends one alert
and holds the failed commit.

- **The health wait.** When `compose up --wait` fails twice (the second try
  follows after 30 seconds), `vps-deploy` applies the rule at once. The alert
  is titled `Deploy did not become healthy: rolled back to <commit>` and lists
  the containers that are not running. When the rule forbids a rollback, the
  title is `Deploy did not become healthy and was not rolled back` and the
  reason follows. The exit status is 7 after a rollback that came up, and 8 when the
  deploy failed and was not rolled back; `auto-deploy` reads both as already
  announced and does not alert a second time.
- **The post-deploy watch.** A deploy that passes its probes starts
  `vps-deploy-watch` as the transient unit `vps-deploy-watch.service`. At 2, 5
  and 10 minutes it runs `vps-deploy --watch=<commit>`, which takes the deploy
  lock and does nothing unless `<commit>` is still the live release and the
  last one brought up, so a newer deploy is never rolled back by the watch of
  an older one. A check runs the acceptance probes again and looks for
  containers that are restarting, unhealthy or have been restarted since the
  deploy (`vps-deploy` records each container's restart count when the deploy
  ends, so an earlier restart of a container the deploy did not touch does not
  count). A check waits at most two minutes for the lock, gives up quietly
  when it cannot get it, and stands down when the release has been live for
  more than 30 minutes. A fault is handled by the rule
  above, with the title `Deploy failed after going live: rolled back to
  <commit>`, and the watch then stops. A newer deploy stops the previous
  watch and starts its own. The watch belongs to the shell wrapper: a deploy
  made by `deploy_engine: deployd` has its own layered checks and starts no
  watch.
- **Only releases that have run.** `vps-release switch` enters the commit in
  `last-deployed`, which both deploy engines write only once a release has
  come up, in `/var/lib/vps-deploy/ran` just before the link moves away from
  it. `previous` returns the latest earlier release in that record, so neither
  a rollback nor `--rollback` returns to a release that was switched to and
  never became healthy. A server that predates the record has every release
  already in its history entered the first time it is written.
- **Changes that cannot be reversed.** Switching images cannot undo a
  migration an app has already run, a volume the new release changed, or a
  Postgres major version. With the shell engine, the service's declaration
  decides: `none` and
  `compatible` allow a rollback, and `incompatible` or no declaration does
  not (the deploy stays live and the alert says why). A service that declares
  `incompatible` goes further: `vps-deploy --auto` does not apply a commit that
  changes its image. It holds the commit, sends `Deploy needs you: <service>
  declares an incompatible migration` and stops with nothing changed. A person
  applies the commit with `sudo vps-deploy`, which clears the hold. A Postgres
  service, or any other whose upgrade cannot be reversed, is declared
  `incompatible` for this reason.
- **Images.** A rollback does not pull. `vps-disk-reclaim` keeps every image
  that a kept release names, and the deploy's own prune runs after the probes.

A server with `deploy_engine: deployd` runs the same steps through
`vps-deployd`, which records each one in a journal and adds the plan,
blue/green relays and layered verification
([deploy-engine.md](deploy-engine.md)). The automatic-rollback rule above
is the same in both for the probes and the health wait, with the same
alerts and exit codes; the engine starts no post-deploy watch
([After the deploy](deploy-engine.md#after-the-deploy)).

## 5. What changes for people

- Server repos must merge pull requests by squash. `vps-release` verifies the
  signature of every commit from the last verified commit to the new tip, and
  an ordinary merge commit brings the pull request's own commits into that
  range, so a merge commit that carries an unsigned commit is refused even
  though GitHub signs the merge itself. A squash merge is one commit signed
  by GitHub. The Renovate automerge workflow already squashes in all five
  server repos (`merge_method=squash`); only a person merging by hand needs
  to choose "Squash and merge", and each repo's settings should allow no
  other method.
- `~/deploy` (both modes) runs `sudo vps-deploy`. In default mode the deploy
  account keeps its broad sudo, so this changes nothing about who can deploy.
- The deploy account no longer has a checkout to pull into. The old checkout
  is renamed to `/opt/deploy-legacy` at the first switch and removed by hand
  once the server has deployed cleanly from releases. Until then it still
  holds the old plaintext `.env` files.
- Root's Docker configuration holds only the registry logins in the repo's
  `secrets/registry/`, which the renderer writes at every deploy, and nothing
  else (a credential helper, proxy or plugin directory would otherwise choose
  what root's `docker` runs). See docs/13, "Registry logins".
- `sudo vps-git <args>` reads the root mirror (`git --git-dir
  /var/lib/vps-deploy/repo.git`), so `sudo vps-git log --oneline -5` still
  works; the helper is root-owned, mode `0750`, so it needs `sudo`.
  `vps-git-heal` does nothing once `/opt/deploy` is a link, because no
  repository is shared.
- `auto-deploy` compares the mirror's fetched tip with the commit
  `/opt/deploy` points at, rather than a checkout's `HEAD` with `@{u}`.
- `scaffold-drift-check` reads the scaffold commit from the current release's
  `.release` file (commit, scaffold commit, time) and compares it with
  upstream through root's scaffold mirror (`vps-release scaffold-behind`).
- `vps-host-apply` (docs/12) applies the host layer only on the release
  tree, running `site-quick.yml` from `/opt/deploy-releases/<commit>` with
  the inventory tracked in that release, so root executes only files from a
  verified export. `vps-conformance` likewise runs from the deployed
  release's scaffold.
- AIDE excludes `/opt/deploy-releases` and `/opt/deploy` on a release-tree
  server, so a deploy no longer forces a whole-host re-baseline. In their
  place `vps-release verify` runs daily (`vps-release-verify.timer`) and
  compares the live release, rendered secrets included, with the manifest
  written when the release was prepared; a difference fails the unit and
  alerts over ntfy. The check covers every file and link, and every special
  entry such as a pipe, a socket or a device. An empty folder is not a difference,
  because Docker makes one for a missing bind mount. A release never changes after its export, which is what
  makes the manifest a complete description of it. The Python that Machine
  runs from a release therefore writes no bytecode there. A release that a
  deploy before 25 December 2026 left with bytecode in it is cleaned before it
  is used again: a rollback (`recheck`), a restore (`verify DIR`) and a deploy
  of a release that is kept but not live remove each `.pyc` file whose source the manifest
  lists, and name it on the screen and in the system log. They never load such
  a file, and they refuse every other difference. The daily check removes
  nothing. Root's mirrors under
  `/var/lib/vps-deploy` are excluded from AIDE, as `.git` was.

## 6. Migration on an existing server

A server still in the checkout layout moves by removing `deploy_release_tree: false` and its exception from the inventory, then running a site play:

1. The role checks the running stack (step 3 below) before anything else, then
   copies the deploy key to `/etc/vps-scaffold/deploy-key`, pins GitHub's host
   key and installs `vps-release`. In restricted mode it takes the repo URL
   only from `deploy_repo_url` in the inventory, never from the deploy
   account's checkout, and requires signed deploys.
2. The first deploy exports the current tip, renders the secrets and switches.
   Because `/opt/deploy` is a directory, not yet a link, this first switch
   renames it to `/opt/deploy-legacy`, then creates the link. Volumes, image
   cache and container state are unaffected; containers are recreated by the
   deploy as usual.
3. Before that first deploy, every untracked file the running stack reads
   from `/opt/deploy` must have a new home (§2.3). The play, and `vps-release`
   again at the first switch, refuse while a running container binds a path
   under `/opt/deploy` that git does not track or that the container writes
   to. The first switch also refuses while an env file in the checkout has no
   rendered counterpart in the release.
4. `/opt/deploy-legacy` is removed by hand once the server has deployed
   cleanly from releases.
5. The change is one-way: the play refuses `deploy_release_tree: false` once
   `/opt/deploy` is a release link.

## 7. Things this does not change

- The deploy key stays read-only, and root's copy is the only one in use.
- CI, Renovate, auto-merge and the ntfy deploy trigger are unchanged.
- The secrets design (docs/13) is unchanged, apart from rendering into a
  release instead of a checkout.

## 8. Testing

`ansible/roles/deploy-user/files/test_vps_release.sh` runs `vps-release`
end to end in a throwaway Ubuntu container against the public
Theatre repository: fetch, export with the scaffold, ownership and
modes, the first switch from a checkout, previous, prune, switching back and
the symlink rule. The scaffold's CI runs it on every pull request (the
"Deploy Wrapper" job, beside `test_vps_deploy.sh`); it needs network access
and can be run by hand the same way:

```bash
cd ansible/roles/deploy-user/files
docker run --rm -v "$PWD":/t:ro ubuntu:24.04 bash /t/test_vps_release.sh
```

## 9. Open items

- Git LFS is not supported: a release would contain LFS pointer files.
- `transfer.fsckObjects` refuses malformed objects on fetch. A server repo
  whose old history carries fsck warnings needs `fetch.fsck.<msg-id>=ignore`
  for that warning, not the check turned off.

- `provision.sh` and `restore.sh` build every server straight onto the
  release tree (2026-12-06), and refuse an inventory that turns
  the release tree off, or has no SSH `deploy_repo_url`. Neither script
  needs the checkout layout any more; the layout itself stays until a drill
  has passed on this path, and its removal is a separate change. The order
  comes from the 2026-12-06 rebuild drill. Bootstrap runs as root and may
  run with the release tree on: the deploy account does not exist before
  it, so bootstrap alone goes on without the deploy key. The re-key commit
  is signed and on the deployed branch before the first deploy, because the
  box deploys nothing else. Bootstrap makes the read-only deploy key at
  `deploy_release_key_source`, and the orchestrator registers it on GitHub
  before the first site play, because the play copies it to
  `/etc/vps-scaffold/deploy-key`, and any later site play
  refuses to run without one of the two. Provisioning starts the stack
  with `sudo vps-deploy`. A rebuild first prepares the release and creates
  stopped containers with `sudo vps-deploy --prepare-restore`. The rebuild
  restores the data before running `sudo vps-deploy` to start the stack.
  In either case the box never holds a checkout. The plays and checks
  connect as the inventory's `ansible_user`, so a server can use restricted
  mode from its first boot.
- A drill box receives its re-keyed secrets from a signed drill branch
  (owner decision, 2026-12-06). `restore.sh --drill` commits the re-key and
  the drill settings (`deploy_branch`, `vps_drill_box`, the backup timers
  off, container egress blocked, the dead-man URL blank and the CloudWatch
  heartbeat off) to
  `drill/<date>`, pushes only that branch, and the box deploys it through
  this release tree. `main` never names a drill box's key, so production
  keeps decrypting its own secrets, and the drill runs the same code a real
  rebuild runs. docs/09 describes both modes.
