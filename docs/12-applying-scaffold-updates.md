# Applying scaffold updates to an existing box

The scaffold (`backbar-dev/machine`) keeps improving: hardening fixes, new
controls, security patches to the roles. This runbook is how those reach a box
that is **already provisioned**. New boxes get the latest scaffold at
provision time. On an existing box both lanes are automatic, and the host lane
stops for a person when an upgrade note asks for one.

## The two lanes

| Lane | What flows | How it applies | Speed |
|---|---|---|---|
| **Compose / Caddy** | app images, routes, the Caddy base, `run-caddy.sh`, the route renderer, the scaffold pointer | Renovate bumps the `scaffold` pointer and the image digests, CI proves the merged stack, Renovate automerges, and `auto-deploy` ships it | within minutes when the push trigger is on, otherwise at the next daily run |
| **Host / Ansible** | hardening roles, timers, scripts, the wrappers | `vps-host-apply` on the box runs `site-quick.yml` against itself from the deployed release, under the access guard, unless an upgrade note (`upgrading.d/`) in the range says `Auto-apply: no` | the next nightly window (13:10 UTC by default) after the deploy |

On a server where Renovate manages the `scaffold` submodule (every server
made from the instance template), Renovate opens the bump pull request, its
post-upgrade task runs the scaffold's `check-server-files.sh --fix` so the
shared files and workflow callers match the new commit, CI passes, and the
merge deploys. From then on `run-caddy.sh`, the compose base and the route
renderer are live, and what a role installs waits for the host lane.

## What the scaffold bump runs

A scaffold bump is a Renovate pull request that moves the `scaffold`
submodule. Three things in the server repository name the scaffold's commit or
release, and the pull request moves all three itself, so that its CI passes
without anyone running `check-server-files.sh --fix`:

- the `uses: …/server-ci.yml@<commit>` line in `.github/workflows/ci.yml`;
- the same line in `.github/workflows/secret-scan.yml`;
- the release tag on the shared preset in `renovate.json5`
  (`…/renovate/server.json5#vYYYY.MM.DD`).

The shared preset holds two custom managers that do this, and a rule that gives
the three the group name `scaffold`, so that Renovate makes one branch,
`renovate/scaffold`, and one pull request for them. A GitHub workflow's `uses:`
cannot be an expression, so the commit has to be written in the file; the
manager writes it. The commit stays pinned, as the supply chain requires. The
hosted Renovate app cannot run a post-upgrade command, which is why a bump that
relied on one never went green there. `check-server-files.sh` still insists
that the commit equal the submodule's, and it fails a server whose Renovate
config ignores a caller or lacks the manager (see "The shared Renovate preset").
The decision is recorded in
`design-docs/decisions/2026-12-09-the-scaffold-bump-carries-its-own-pins.md`.

The command below is what remains for the fleet runner: the other files a
scaffold release may change (the `scripts/` shims, for instance) are written by
it. A server on the hosted app does without it until a release changes one of
those files, and then runs `bash scripts/check-server-files.sh --fix` by hand,
which the failing check says.

The post-upgrade task runs inside the fleet's Renovate runner, with the
servers pass's token, so it must run only the scaffold's own code at the
commit being moved to. The task used to be `bash scripts/check-server-files.sh
--fix`, which runs the server repository's own copy of the shim. Anyone who
can change a server repository's `main` could have changed that file, or
pointed `.gitmodules` at another repository, and had their code run with a
token that also reaches the owner's other server repositories.

The task is now the command below. Before it runs any scaffold code, it
checks three things:

- `scaffold` is a real directory and the root of its own git checkout;
- the checkout has no modified, untracked or ignored file;
- the checkout's commit is on the `main` branch of
  `backbar-dev/machine`, which the command fetches from its fixed
  address, whatever `.gitmodules` names.

If any check fails, the task stops before running anything else. The bump
branch then lacks the rewritten files, the drift check fails its CI, and
the pull request is not merged. Otherwise the command runs `scaffold/scripts/server/check-server-files.sh --fix`
from that checkout. The server's `scripts/` shim is never run, and the
script runs its Python with `-I`, so a module file in the server's tree
cannot be imported in place of a standard one. `--fix` refuses to write
through a symbolic link.

<!-- scaffold-bump-command:begin -->
```
bash -c 'set -eu; test ! -L scaffold; prefix="$(git -C scaffold rev-parse --show-prefix)"; test -z "$prefix"; dirty="$(git -C scaffold status --porcelain --ignored --untracked-files=all)"; test -z "$dirty"; git -C scaffold fetch --quiet --no-tags https://github.com/backbar-dev/machine.git main; git -C scaffold merge-base --is-ancestor HEAD FETCH_HEAD; exec bash scaffold/scripts/server/check-server-files.sh --fix'
```
<!-- scaffold-bump-command:end -->

Two places hold the command, and they change together:

1. **The runner's allow-list.** `allowedCommands` in `uppertoe/renovate-runner`'s
   `config.js` accepts the command exactly. Add the new pattern next to the
   old one first, so that bumps keep working while servers move over:

   ```js
   const scaffoldBump = String.raw`<the command above>`;
   const exact = (c) => '^' + c.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '$';
   // While servers move over, the old pattern stays beside the new one.
   allowedCommands: serversPass
     ? [exact(scaffoldBump), '^bash scripts/check-server-files\\.sh --fix$']
     : [],
   ```

2. **Each server's `renovate.json5`.** In the scaffold submodule rule, set
   `postUpgradeTasks.commands` to the command above. In JSON5, write the
   command in double quotes, with each `"` inside it written as `\"`.

Once every server uses the new command, remove the old pattern
(`^bash scripts/check-server-files\.sh --fix$`) from the allow-list.
`check-server-files.sh` warns while a server's Renovate config still names
the old command.

The checks do not protect against the scaffold's own `main` being
compromised. Every server already runs that code as root through the host
lane, so it is trusted to the same degree everywhere.

## What Renovate's credentials reach

The runner (`uppertoe/renovate-runner`, `renovate.yml`) mints a GitHub App
installation token for each pass. Each token lasts an hour. Any command that
Renovate runs, including the post-upgrade task, should be taken to be able
to read that token, because the command runs in Renovate's container,
under the same user as Renovate, which holds the token.

| Credential | What it reaches | Permissions |
|---|---|---|
| Servers pass token, one per owner | that owner's server repositories in the job's matrix (for `uppertoe`, Theatre among them) | contents, pull requests, issues, workflows and commit statuses: write; checks: read |
| Fleet pass token, one per owner | every other repository the app is installed on for that owner, except the runner's own | the same as the servers pass; no command may run |
| `GHCR_READ_TOKEN`, in `RENOVATE_HOST_RULES` | every container package that the token's account can read | a classic token with `read:packages` |

The narrowest scopes that still let the pipeline work are these, and the
owner makes each change in the runner's repository:

- **The allow-list.** Allow only the verified command above, and nothing
  in the fleet pass. The fleet pass already allows nothing.
- **One token per server repository.** Give the servers job one matrix entry
  per server repository rather than one per owner, and set `repositories` to
  that repository alone. Then a post-upgrade task in one server's bump holds
  a token for that server only, and cannot reach a sibling server under the
  same owner.
- **The permissions.** Each permission the servers pass holds is needed.
  Contents and pull requests let Renovate push the branch and open the pull
  request. Workflows lets it rewrite the managed workflow callers. Issues
  lets it keep the Dependency Dashboard, which `check-update-pipeline.sh`
  reads as Renovate's heartbeat. Commit statuses lets it set its stability
  status. Checks, read only, lets it read CI results. Nothing more should be
  granted.
- **The registry token.** Replace the classic `read:packages` token with
  one from an account that can read only the private first-party packages
  the servers use. A classic token reaches every package its account can
  read, across every organisation.

## The host lane

`vps-host-apply.timer` starts `vps-host-apply.service` each night in the
maintenance window. In order, it:

1. exits quietly when the scaffold the last site play applied
   (`/var/lib/vps-site-applied`) is the one deployed (`scaffold=` in
   `/opt/deploy/.release`) and `ansible/inventory.yml` and `secrets/host/`
   are as they were at the server repo commit the last play applied
   (`/var/lib/vps-site-applied-repo`, against `commit=`). A change to either
   file alone, such as a new `deploy_admin_public_key`, plans a play even with
   the scaffold unchanged: `--plan` says `auto`, the nightly apply runs it
   under the access guard, and `--notes-done` runs it at once;
2. stops when `host_auto_apply` is false or `/etc/vps/host-auto-apply.hold`
   exists. This is checked before anything below, so a server that is on
   hold or switched off never sends a "Host play needs you" alert;
3. stops with a reason unless the server is on the release tree (docs/15),
   the repo carries `ansible/inventory.yml`, a site play has run once since
   the host-apply role was installed, and the deployed scaffold descends from
   the applied one;
4. sends one **"Host play needs you"** alert naming the reasons, and stops,
   when any of these holds:
   - an upgrade note in `upgrading.d/` that the applied scaffold lacks says
     `Auto-apply: no — <action>`;
   - the host layer (`ansible/`) changed and no new note says whether it
     may be applied unattended;
   - the inventory fails `scripts/check-inventory.sh`;
   - the inventory change adds access: a new or changed
     `deploy_admin_public_key` or `deploy_user_public_key`, an entry added to
     `deploy_access_exceptions` or `deploy_allowed_signers`,
     `deploy_restricted_mode` or `deploy_verify_signature` turned off, or
     `deploy_allow_direct_docker_for_admin` turned on, or a command added
     to `deploy_allowed_app_manage_commands`
     (`scripts/server/inventory-widening.py`, from the scaffold the last play
     applied). A reduction, such as removing a key, and any other inventory
     change still apply by themselves; `sudo vps-host-apply --notes-done`
     applies an addition once a person has looked at it;
   - a file that enforces the deploy boundary, or that sets who may sudo or
     which groups they belong to, changed (`TRUST_FILES` in `vps-host-apply`).

   A change to SSH, sudoers, the deploy and admin accounts, the Docker
   daemon or the firewall's SSH rule no longer waits for a person.
   `ansible/host-apply-needs-person.tsv` is empty, and the real run is made
   under the access guard ("The access guard", below);
5. takes the site-play lock, decrypts the play's secret variables into its
   runtime directory (each value tagged `!unsafe`, so no Jinja in a secret is
   ever evaluated), checks that `sshd -t` passes, SSH and Docker are up,
   admin's `sudo -n` works and Caddy answers on 127.0.0.1, and runs
   `site-quick.yml` with `-c local` from `/opt/deploy-releases/<commit>` as
   the transient units `vps-host-apply-check` (with `--check`) and then
   `vps-host-apply-run`, which is started by `vps-access-guard protect`. Each
   is bound to the service and limited in memory,
   swap, time and priority. The play's output goes to a root-only log in
   `/var/lib/vps-host-apply/logs` (the last twenty are kept), never to the
   journal, which leaves the host; the journal gets the play's recap and
   systemd's summary, including its memory peak;
6. after the real run, which the guard has already judged, repeats the checks
   and sends an urgent **"Host play may have cut off access"** alert if one
   that passed before fails now (Docker and Caddy as well as access); then the
   play's recorded commits are checked and `vps-conformance` runs. When the
   guard reverted the run, the apply counts the night as a failure, sends no
   second alert, and tries again as in the next step;
7. on a failure, sends one **"Host play failed"** alert with the failing
   tasks and their messages, secret values replaced. It tries again on the
   next two nights, or for up to seven nights when the failure looks
   transient (the dpkg lock, the network, or the check run alone), and then
   once a week for as long as the same scaffold is deployed. It never stops
   trying for good, because the play is idempotent and runs in check mode
   first. A failure of a kind already reported for this scaffold (the same
   phase and the same failing tasks) is written to the journal only, and one
   **"Host play still failing"** alert is sent when the nightly retries are
   spent. A failure of a new kind is alerted as before. `--retry` runs at
   once and starts the count again.

While a play holds the site-play lock, the other heavy jobs wait for it (see
"The heavy-operation lock" below), `vps-release prune` keeps the
release the play runs from, and a shutdown inhibitor refuses a scheduled
reboot where logind is available. The unattended upgrade schedules its own
reboot only when it finishes, so the reboot window cannot fall inside a
play. The lock is held for twice the play's time limit plus half an hour,
and the service waits twice the limit plus an hour.

The window, 13:10 UTC (23:10 AEST, 00:10 AEDT), falls after the hourly
backup's start, clear of the weekly backup verify, the monthly restore drill,
auto-deploy and the morning scans, and early enough that the play and its
AIDE re-baseline finish before the nightly AIDE check (14:30), the
security-update run (15:30) and the reboot window (17:00). Change it with
`host_apply_schedule` and `host_apply_window_text`. A missed window is not
caught up at boot.

What to do about each alert, and the commands on the box (as admin):

| Situation | What to do |
|---|---|
| **"Host play needs you"** | Settle what the alert names: an upgrade note's `Auto-apply: no` action (a decision or a prerequisite only a person can supply), an inventory that fails its check, or a rolled-back scaffold. Then run the play from a laptop (below), or on the box run `sudo vps-host-apply --notes-done`, which is the break-glass override and runs under the access guard like the nightly apply. |
| **"Host apply reverted to protect access"** | Nothing is urgent: the box has already put its old configuration back, and says in the alert whether the access checks pass again. Read `sudo cat /var/lib/vps-access-guard/last.json` for the checks that failed and the newest log in `/var/lib/vps-host-apply/logs`, fix the cause in the scaffold or the inventory, and leave the box to try again, or `sudo vps-host-apply --retry`. If the alert says checks still fail after the revert, use the provider's console. |
| **"Host play failed"** or **"Host play still failing"** | Read the newest log in `/var/lib/vps-host-apply/logs` and fix the cause. Then run `sudo vps-host-apply --retry`, or leave the server to try again on its own, nightly at first and then weekly. |
| **"Host play may have cut off access"** | From a session you already have open, check the failing item at once (`sshd -t`, `systemctl status ssh docker`, `sudo -n true` as admin, `curl -I http://127.0.0.1/`). |
| You want to know what will happen | `sudo vps-host-apply --status` prints one sentence, and `--plan` prints one word (`current`, `auto`, `person`, `disabled`, `held` or `failed`); the "Host play due" alerts carry the same sentence. |
| You want the host layer left alone for a while | `sudo touch /etc/vps/host-auto-apply.hold`, and remove the file afterwards. To turn the apply off for a server, set `host_auto_apply: false` in the inventory and run one play. |
| A play from a laptop refuses to start because another play holds the lock | Wait for it. If no play is running (one failed part-way), `sudo vps-site-lock release --force`. |
| **"A deploy did not run"** | A play or another heavy job held the lock for the whole of the deploy's wait. Nothing was changed. `sudo vps-heavy-lock status` names the holder; once it has finished, run the deploy again, or wait for the next push or the daily auto-deploy. |

## The access guard

`vps-access-guard` (installed by the host-apply role, root only) is what lets
a change to access apply with no person at a terminal. The real run of the
nightly apply is started through `vps-access-guard protect`, and the break-glass
`--notes-done` run goes the same way. A site play run from a laptop is not
under it, and keeps its own rule: open a second session first.

**Before the run** the guard snapshots, under `/var/lib/vps-access-guard`
(root only): `sshd_config` and its drop-ins, `sudoers` and `sudoers.d`, PAM
and `/etc/security`, `/etc/ufw` and `/etc/default/ufw`, the `authorized_keys`
of the deploy and admin accounts, `/etc/docker/daemon.json`, the lines of the
two accounts in `passwd`, `shadow`, `group` and `gshadow`, the members of
the `sudo`, `docker` and `adm` groups, and the two files that record which
scaffold the host layer applied. It runs every check below, so that a check that already
failed is not held against the change, and arms a revert timer.

**The timer** is a transient systemd timer (`vps-access-revert-<time>.timer`)
that does not belong to the play, the apply script or the SSH session, and
that runs `vps-access-guard revert --reason timer` after
`host_apply_guard_minutes` (15 by default). The play's parent renews a lease
every thirty seconds while the play lives, and the timer does nothing while
the lease is current, so a long play is not cut short; if the play, the
script or the box dies, the lease lapses and the timer restores the snapshot
within the window. Because transient timers do not survive a reboot,
`vps-access-revert-boot.service` runs before SSH, the firewall and Docker
start: if a snapshot is armed at boot, no apply is alive to finish it, so it
restores the files and lets the services start on them. A restore validates
`sshd -t` before it restarts SSH, restarts the firewall only if its files
differed, and restarts Docker only if `daemon.json` differed. If the restore
itself fails, the snapshot stays and the timer is armed again for five
minutes, with an alert.

**After the run** the guard proves access from the box's own point of view:

| Check | What it proves |
|---|---|
| `sshd-config`, `ssh-listening` | `sshd -t` accepts the configuration and something listens on the SSH port |
| `ssh-admin`, `ssh-deploy` | a fresh SSH login to the box's own public address, as each account, with a root-only probe key (`/var/lib/vps-access-guard/probe_ed25519`). sshd reads the key from a root-owned file, `/etc/ssh/vps-guard-probe/<user>` (an `AuthorizedKeysFile` line the ssh-hardening role adds), that exists only while the check runs, with `restrict,command="/usr/bin/id -un"`, so it can run nothing else. The guard writes nothing into a home directory, and never follows a `.ssh` that is a symbolic link (it opens the directory without following links, checks the owner on the descriptor, and reads and writes through that descriptor) |
| `keys-admin`, `keys-deploy` | each account still holds a real key, not counting the probe key (the probe would otherwise hide a wiped file) |
| `sudo-admin`, `sudo-deploy` | `sudo -n true` works for admin, and the deploy account's sudo is the wrapper alone when `deploy_restricted_mode` was on before the run (unrestricted when it was off). The posture is the one recorded at the start, never the one the play has just written |
| `firewall-ssh`, `firewall-web` | the firewall's first matching rule for the SSH port, 80 and 443 is an allow |
| `firewall-closed` | the default for incoming traffic is deny, and no rule opens a database or Docker API port |
| `docker`, `caddy` | `docker.service` is active and Caddy answers on 127.0.0.1 |

A login to the box's own address arrives on the loopback interface, which
the firewall always admits, so the firewall is judged from its rules and not
from that login. A check that failed before the run is reported and not held
against it, so a box whose stack is down can still apply.

**A revert restores reachability, never authority.** Only the access checks
(`sshd-config`, `ssh-listening`, `ssh-*`, `keys-*`, `sudo-admin` and
`firewall-ssh`) can trigger one. A regression in `docker`, `caddy`,
`firewall-web`, `firewall-closed` or `sudo-deploy` sends a "Host apply
finished with a failing check" alert and nothing is put back, so a key
rotation or a sudoers tightening is never undone because Caddy was down. When
an access check does fail, the guard puts back only what it needs. An SSH
failure restores the SSH and PAM files, the two accounts' `passwd` and
`shadow` lines, and the `authorized_keys` of the user whose check failed. A
`firewall-ssh` failure first re-adds the SSH allow rule and restores ufw's
files only if that is not enough. A `sudo-admin` failure restores the sudoers
files that grant admin (and only those, so a tightening of deploy's sudo made in
the same play stays; the whole tree goes back only if sudoers is then invalid)
and puts admin back in the groups it was in. Removals of other keys,
other users' grants, other group members and other firewall rules are kept,
and the `sudo`, `docker` and `adm` group lines are never restored whole. An
apply that ends without proving access, but with access intact, is
"abandoned": nothing is put back except the applied marker, so it is tried
again.

If every check that passed before passes now, or only non-access checks
regressed, the guard stops the timer, removes the snapshot (it holds password
hashes) and records `ok`. Otherwise it restores what the failed checks need
at once, restarts what changed, runs the checks again, sends an urgent
**"Host apply reverted to protect access"** alert that names the checks and
says whether access is back, and records the outcome in
`/var/lib/vps-access-guard/last.json`. The snapshot is kept as `snap/last-reverted`.
`vps-conformance` reports a failed "access guard" row while the last outcome
is `reverted` (until a later apply succeeds), and the version manifest carries
`machine.access_guard`, so Monitor sees the failure. The apply's reverted night
counts as a failed night, and it tries again.

The CloudWatch dead-man is the second witness: a box that stops reporting
while an apply is under way has an armed timer, and restores itself.

`sudo vps-access-guard check` runs the checks without arming anything, and
`sudo vps-access-guard status` says whether a snapshot is armed. To protect
a change you make by hand on the box, run it as
`sudo vps-access-guard protect -- <command>`.

What a person still decides: whether to apply at all (`host_auto_apply`, the
hold file), an upgrade note that says `Auto-apply: no`, a first play, an
inventory change that adds access, and a change to a file that enforces the
deploy boundary or sets who may sudo.

**What the guard does not see.** A note about any of these stays
`Auto-apply: no`, because a failure here would not trigger a revert:

- PAM password and console logins. The probe logs in by key, so a broken
  `pam_unix` or `pam_faillock` stack that refuses passwords, or the console,
  passes every check.
- ufw's `before.rules`, `after.rules`, the `DOCKER-USER` chain and raw
  `iptables` rules. Only the rule set `ufw status verbose` reports is read.
- sysctl, the boot configuration, the release tree and its signature gate,
  and auditd and AIDE.
- Any widening of access. The checks look for access that has been lost; a
  broader sudoers, an extra key or a group member passes them, which is why an
  inventory change that adds access and a change to the files that set sudo
  wait for a person.
- The apps, the backups, and whether the apps work after a Docker restart
  beyond Caddy answering.

A PAM password probe (a login by password to a throwaway account) and a check
of `before.rules` would let the guard see two of these. Until they exist,
change those files only from a laptop with a second session open.

The drill that proves it on a disposable box is stage 4, `txn-change`, of
`scripts/drillbox/drill-rebuild.sh`
(docs/maintainers/drill-boxes.md).

## The heavy-operation lock

One heavy operation runs at a time. Deploys (by hand, by push and by the
daily auto-deploy), site plays (from a laptop or `vps-host-apply`), the hourly
backup, the weekly backup verify, the monthly restore drill, the daily AIDE
check and the AIDE re-baseline all take the same lock, an flock on
`/run/vps-heavy.lock`. `sudo vps-heavy-lock status` names the holder.

Each job waits for the lock for a bounded time, and then does the following:

| Job | Wait | When the wait runs out |
|---|---|---|
| A deploy | 45 minutes (`deploy_heavy_lock_wait_sec`) | changes nothing, exits 75 and sends "A deploy did not run" |
| A site play | 30 minutes for a shorter job; it refuses at once while another play runs | refuses, naming the holder; `vps-host-apply` tries again in the next window |
| The hourly backup | 25 minutes | skips that hour; `vps-job-freshness` alerts if runs keep being skipped |
| The backup verify and the restore drill | 2 hours | fails, so the usual failure alert is sent |
| The daily AIDE check and the re-baseline | 4 hours | runs without the lock |

The unattended upgrade waits up to four hours for the lock to be free before
it starts, and does not take it. Hugo builds run inside the orchestrator's
container, not on the host, so the lock does not cover them.

A play that holds the lock and then deploys passes the lock's token to the
deploy in `VPS_HEAVY_LOCK_TOKEN` (the site play's token is in
`site_lock.stdout`, or `vps_site_lock_token` under `vps-host-apply`). The
deploy then runs at once instead of waiting for its own play. A token that
matches no current holder is ignored.

Three alerts still say when the host layer is behind:

- **"Host play due"**, sent by `vps-deploy` when a deploy moved the scaffold
  pointer, and repeated weekly by `scaffold-drift-check` while the deployed
  scaffold differs from the applied one, but only when a person is needed:
  `vps-host-apply --plan` is anything but `auto` (a note says
  `Auto-apply: no`, the inventory fails its check, the apply is off or
  waiting a week after repeated failures, or the server deploys from a
  checkout). When the server will apply the scaffold itself in the window, both write the status sentence to
  their journal instead of alerting. The alert says why a person must act.
- **"Host apply on hold for N days"**, sent weekly by `scaffold-drift-check`
  once `/etc/vps/host-auto-apply.hold` is two weeks old and the deployed
  scaffold differs from the applied one. A younger hold is the decision of
  the person who placed it, so neither check alerts about it.
- **"Scaffold N commit(s) behind upstream"**, from the same timer, when the
  pointer itself is behind the scaffold's `main`. On a Renovate-managed server
  this clears by itself once the bump merges.

## The conformance check

`vps-conformance` compares the server with `ansible/host-expectations.tsv`
in the deployed scaffold: every timer the server should have (from the
inventory and the files on the box) must be installed, enabled and active,
its last run must have succeeded, and it must have fired recently enough
(backups within 2 h, backup verify within 8 d, the restore drill within
35 d). It also checks that the applied scaffold is the deployed one. It runs
after each host apply and weekly (Monday 07:35 UTC), alerts on a failure,
and the Monday digest carries its summary. Run it by hand with
`sudo vps-conformance` (or `--json`).

A role that installs a new timer adds one line to the table; the scaffold's
CI fails while a timer named under `ansible/` is neither listed nor exempt.

## The version manifest

Each server writes what it runs to
`/var/lib/vps-deploy/version-manifest.json` (schema
`backbar.version-manifest/1`). `vps-version-manifest.path` rewrites it
whenever a deploy records its commit (`/var/lib/vps-deploy/last-deployed`,
written by both deploy paths and by a rollback) and whenever a site play
records the scaffold it applied (`/var/lib/vps-site-applied`), so a host
apply rewrites it too.

The manifest holds the live server repository commit, the commit last
deployed and when, and any commit auto-deploy holds after a rollback. It
holds the scaffold commit the live release pins, the scaffold the host layer
last applied and when, and the one word `vps-host-apply --plan` prints. It
lists every container of the stack with the image reference it started
from, the pinned digest, the image ID, the registry digests and the image's
source, revision and version labels, and it repeats the sign-in gateways'
rows under `gateways`. A value that cannot be read is `null`. The manifest
reports what the server runs, not what its repository pins. Any user name,
password or token is cut from an image's source address, and an address
that does not start with `scheme://` and holds an `@` is replaced by a
fixed placeholder. Only root and Monitor's collector can read the file,
because `/var/lib/vps-deploy` is root's alone.

Read it with `sudo cat /var/lib/vps-deploy/version-manifest.json`, or print
a fresh one without writing it with `sudo vps-version-manifest --print`.

## Job records and freshness

After each run of a scheduled job, `vps-job-result` writes the job's record
to `/var/lib/vps-notify/job-results/<unit>.json`. The record holds when the
run started, how it ended (systemd's result, and one sentence saying why it
failed), when the job last succeeded, when it runs next, and whether a person
is needed. Every timer in `ansible/host-expectations.tsv` has its service in
`notify_job_result_units`, and CI fails while one is missing. A drop-in on
each service runs the recorder, and a failure to record never fails the job.

`vps-job-freshness` runs hourly. It alerts through ntfy when a job has not
succeeded within its limit:

| Job | Limit |
|---|---|
| Backup (`backup.service`) | 3 hours |
| Each required backup service, by its success stamp | 3 hours (`BACKUP_STALE_HOURS`), or N + 2 hours for a service backed up every N hours |
| Log export (`log-export.service`) | 3 hours |
| Host security-update check (`pending-security-updates.service`) | 48 hours |
| Vulnerability scan, backup verify and CIS scan | 8 days |
| Restore drill (`restore-drill.service`) | 40 days |

The alert names each overdue job, when it last succeeded, why its last run
failed, and when it runs next. The alert is repeated each day while any job
stays overdue, and one notice is sent when all are back on time. A job whose
unit or timer is not on the server is skipped; the conformance check says
whether it should be there. To change a limit, set `notify_job_freshness`
in the inventory.

Until a job's first record exists, the check reads a state file the job
already writes as its last success: the backup success stamps, the log
export's stamp, the vulnerability scan's reports, the CIS scan's summary and
the restore drill's reports. A seed can count a failed run as a success, and
the first record replaces it. A job with neither is measured from when the
check began watching it, so a new server is not alerted about jobs that have
not had time to run.

On the box, `sudo vps-job-freshness` prints every job's state, and
`sudo cat /var/lib/vps-notify/job-results/<unit>.json` shows one record.

## Writing an upgrade note

Every pull request to the scaffold that changes the host layer (`ansible/`,
apart from the audit plays, their files and role tests) must add an upgrade
note. A note is a new file of its own, `upgrading.d/<YYYY-MM-DD>-<slug>.md`,
so that pull requests adding notes never touch the same lines. The slug uses
lower-case letters, digits and hyphens. The note opens with its heading,
`## <YYYY-MM-DD> — <title>`, with the same date as the file name, and
carries one classification line under the heading:

```
Auto-apply: yes
Auto-apply: no — <the operator action>
```

A server identifies a note by its heading, so a merged heading must not
change: a changed heading reads as a new note, and a server would ask about
it again. The notes are read newest first, in reverse order of file name.
`UPGRADING.md` holds only the instructions for upgrading, and CI refuses a
dated entry added to it.

A change that could cut off SSH, sudo or the firewall's SSH rule is not a
reason for `no`: the access guard snapshots those settings, proves access
afterwards and restores what it needs if it cannot. A change whose failure
the guard cannot see (PAM password logins, ufw's `before.rules`, the Docker
chains; see "What the guard does not see") is a reason for `no`, with the
action a person takes. Do not write "run the site play with a second session
open" for a change the guard does see. `ansible/host-apply-needs-person.tsv`
is empty.

The box decides this with the rules of the scaffold it **last applied**, read
from root's mirror, never with the tools and list in the scaffold it is about
to apply: a scaffold must not be able to rewrite the rule that judges it. The
incoming scaffold's notes are read only as data. A second list is built into
`vps-host-apply` itself (`TRUST_FILES`): the files that enforce the deploy
boundary (`vps-release`, the stack gate, the access guard, `vps-deploy.j2`, the signature
settings, the sudoers and allowed-signers templates, `vps-host-apply`, the
compose audit the gate runs, and the tools that read these rules). A change to
any of them waits for a person, and no check run or `Auto-apply: yes` waives
it.

Choose `no` only when a person must supply something the play cannot: a new
required inventory variable, a server-repo change that
`check-server-files.sh --fix` does not write, or a decision. Choose `yes`
when the play alone carries the change, including one that restarts SSH or
Docker. CI (`scripts/upgrading-notes.py`) refuses a note without the
line, a changed or removed heading, and a host-layer change without a new
note. A pull request opened by Renovate (its author is one of the Renovate
identities in the CI job), which moves pins only, is exempt from the new-note rule. The box applies the same
rule again: a host-layer change with no new note waits for a person.

## Running the play by hand

Run the play by hand for a first play, after a "Host play needs you" alert,
or on a server that does not apply its own host layer.

1. **See the drift**, from the alert or with `sudo vps-host-apply --status`.
   In the server repo, `git -C scaffold log --oneline <applied>..HEAD` lists
   what the host layer is missing.

2. **Read the notes.** Read the upgrade notes for that range and carry out
   every `Auto-apply: no` action. From the server repo,
   `python3 scaffold/scripts/upgrading-notes.py show --since <date> scaffold`
   prints the notes dated on or after a day, newest first.

3. **Bump the pointer, if Renovate has not.** Where you bump by hand, follow
   docs/14 "Bumping the pointer": check out the commit, run
   `bash scaffold/scripts/server/check-server-files.sh --fix` and
   `bash scaffold/docker/render-caddy-routes.sh`, review `git status`, and
   commit everything the check wrote.

4. **Dry-run, then apply**, from the server repo root, with the repo's own
   inventory and its secret variables (decrypted with your key for the run):
   ```bash
   bash scripts/site-play.sh scaffold/ansible/site-quick.yml --check
   bash scripts/site-play.sh scaffold/ansible/site-quick.yml
   ```
   A server whose inventory still lives in a gitignored `ansible/hosts` runs
   `ansible-playbook -i ansible/hosts scaffold/ansible/site-quick.yml` as
   before. On a restricted-mode server the inventory connects as `admin`.
   Expect **0 failed**. Over a slow link, `sudo vps-host-apply --notes-done`
   runs the same play on the box itself.

5. **Verify.** `sudo vps-conformance` on the box, and the audit bundle when
   the change touches controls:
   `ansible-playbook -i ansible/inventory.yml scaffold/ansible/audit-all.yml`.

## Fail-fast is a feature, not a breakage

Newer scaffold versions **refuse to provision** a box that is missing a control
rather than silently shipping without it. If `site-quick` stops with a `fail:`
message, it is telling you an operator action:

- no dead-man's switch → set `notify_heartbeat_cloudwatch: true` after
  `heartbeat-setup.py enable` (docs/03, Step 10), which sets it for you, or set `notify_deadman_url`,
  or `notify_deadman_accept_none: true`
- `notify_ntfy_url` unset → set it, or `notify_alerts_accept_none: true`
- `log_export_s3_uri` unset (with export enabled) → set it, or
  `log_export_accept_none: true`
- admin key unset, or equal to the deploy key → give admin a **dedicated** key
  (docs/05), or declare the `shared-admin-key` exception
- `deploy_restricted_mode`, `deploy_release_tree` or `deploy_verify_signature`
  set to false → remove the setting (docs/15, docs/05), or declare the
  matching `unrestricted-deploy`, `checkout-layout` or `unsigned-deploy`
  exception with a reason (docs/08, "Declared access exceptions")

`scripts/check-inventory.sh`, which the server's CI runs, catches each of
these in the tracked inventory before the play does. Each opt-out is a
documented, deliberate acceptance, not a default you can drift into.

## Rollback

The submodule pointer is just a git ref. If an update misbehaves:
```bash
git revert <the bump commit>          # or: git -C scaffold checkout <old sha>
bash scaffold/scripts/server/check-server-files.sh --fix
git add -A && git commit
```
The compose layer rolls back with the revert's deploy. The host layer does
not follow by itself: `vps-host-apply` refuses a deployed scaffold that does
not descend from the applied one, so a person runs the play
(`bash scripts/site-play.sh scaffold/ansible/site-quick.yml`). The roles are
idempotent, so re-applying the previous scaffold restores the previous
posture, except where a change altered on-disk data; those notes say so.
On a release-tree server `sudo vps-deploy --rollback` as admin switches to
the previous release without a commit.

## Rings

A ring lets a server take a scaffold change only after other servers have
run it for some days. The scaffold keeps two ring branches, `ring-3` and
`ring-7`. Once a day, before the servers' Renovate run, the Rings workflow
(`.github/workflows/rings.yml`, `scripts/advance-rings.py`) moves each one
to the newest commit on `main` whose release GitHub published at least 3 or
7 days earlier. The Release workflow publishes a release only after CI has
passed on the commit, and the age is GitHub's publication time, never the
commit's own date, which whoever made the commit can set. A commit with no
release never becomes a ring head, so the rings stand still while releases
are not being cut. A ring branch only ever moves forward: the workflow
leaves a ring that is already newer than its pick, refuses one that is not
on `main`, and never forces a push.

GitHub lets a workflow's own token point a tag or branch only at a commit
whose `.github/workflows/` matches `main`'s. So the Release workflow skips a
commit when `main` has since changed a workflow, and the release of `main`'s
newer commit includes it. A ring likewise waits after a workflow change
until a release carrying that change is 3 or 7 days old, then moves on in
one step.

The repository's rulesets hold the same line on GitHub's side, whoever
pushes. `ring-3` and `ring-7` can be created and fast-forwarded but not
force-pushed or deleted. Release tags (`v*` and `deployd-v*`) can be created
but not moved or deleted, so a release's commit cannot be swapped after it
is published. `main` takes changes only through pull requests, with no
force-push or deletion. A ring push that is not a fast-forward is refused
with "push declined due to repository rule violations".

A server on a dedicated Renovate runner can follow a ring once its scaffold
and the ring both contain the release that introduced the ring preset. The
runner must already allow the [verified scaffold command](#what-the-scaffold-bump-runs).
Keep a hosted runner on the default branch and the ordinary server preset.

For a dedicated runner, set the branch under `[submodule "scaffold"]` in
`.gitmodules` to `ring-3` or `ring-7`. Extend these two presets in this
order in the server's Renovate config. Replace both example tags with the
release tag on the server's scaffold commit.

```json
{
  "extends": [
    "config:recommended",
    "github>backbar-dev/machine//renovate/server.json5#vYYYY.MM.DD",
    "github>backbar-dev/machine//renovate/server-ring.json5#vYYYY.MM.DD"
  ]
}
```

The gitlink then selects the release. The ring preset disables the separate
Machine caller and preset lookups, and the existing post-upgrade command
writes the callers, every Machine preset tag and the shared files from the
selected checkout. The server's CI checks the gitlink against the server's
base revision, the published Git ring branch and its exact remote release
tag. The target must descend from the base gitlink and be reachable from
the ring. A later advance of the ring can therefore leave an open update
eligible. A missing tag, unavailable upstream or backward move fails the
check. Check both caller SHAs and the tag on every Machine preset in the first
pull request. Existing image, action and gateway policies continue to come
from the server preset and the server's own config.

A server without an explicit branch follows `main` with the ordinary server
preset. For an urgent update ahead of a ring, remove the branch and the
ring preset together and review the update on `main`. Rejoin once the ring
contains the server's scaffold release. The weekly `scaffold-drift-check`
continues to count commits behind `main` for every server.

Image digests have a waiting period of their own, shared through the preset
`renovate/image-waits.json5`. A server adds
`"github>backbar-dev/machine//renovate/image-waits.json5"` to its
`extends`, and third-party image digests then wait 3 days. The server's own
first-party image rule comes after the preset and sets
`"minimumReleaseAge": "0 days"`, so its own images are not held.

## The shared Renovate preset

Every server repository used to carry its own copy of the same Renovate
rules, and each change to them was made by hand in every repository. The
preset `renovate/server.json5` now holds them: no Postgres major updates,
image digests grouped and merged once CI is green, the verified command that
runs after a scaffold bump, GitHub Actions updates staged (a digest update is
read by a person, a release waits 14 days), the gateway held for a reviewed
pin in a pull request of its own, `automergeType` set to `pr-comment`,
`recreateWhen`, the `ignorePaths` for the workflow copies the MANIFEST
manages (not the two callers that carry the scaffold commit, which Renovate
moves with the submodule), the two custom managers that move the scaffold commit
and the preset tag with a scaffold bump, and the 3-day wait for third-party image digests (the same settings
as `renovate/image-waits.json5`, written into the preset so that it extends
nothing).

A server extends it:

```json5
"extends": ["config:recommended", "github>backbar-dev/machine//renovate/server.json5#v2026.12.09.6"],
```

The line ends with a release tag, and the tag is the newest release the
server's scaffold contains. Renovate therefore reads the preset as it was at
that release, and a change to the preset reaches a server only when its
scaffold moves to a release that holds the change. The scaffold bump keeps the
tag in step: `check-server-files.sh --fix` writes the scaffold's tag on every
scaffold preset in the config (and on nothing else), and the check fails when
the tag is missing, is not a release tag, or differs from the scaffold's. The
tag is found from the tags the scaffold checkout holds, after one attempt to
fetch them from the repository `.gitmodules` names; with no tag readable, the
check says so and skips the comparison. A preset the scaffold does not hold
fails the check as well, rather than being skipped.

and keeps in its own `renovate.json5` only what belongs to that server: the
first-party image rule, and anything it needs beyond the shared rules. A
server's own `packageRules` (and `customManagers`) are added to the preset's,
and a rule of the server's comes after the preset's rules, so it overrides
them. Renovate replaces every other list rather than adding to it, so a server
that sets its own `ignorePaths` or `labels` loses the preset's; it repeats the
preset's entries (`check-renovate-config.py` fails a server whose `ignorePaths`
omits a managed workflow).
The first-party rule therefore names the gateway with a leading `!`
(`"!ghcr.io/backbar-dev/interlock"` in `matchPackageNames`), because
without it the first-party rule would take the gateway back into the
first-party group and automerge it. `check-renovate-config.py` reads the
presets from the scaffold's `renovate/` directory and judges the config as
Renovate assembles it, so `check-server-files.sh` holds a server that uses the
preset to the same lessons as one that does not.

A change to the preset reaches a server through its scaffold bump, after the
change has passed this repository's pull request checks and been released, so
it follows the ring that governs the bump and never reaches every server at
once. An unpinned reference would be read from the main branch at each run, and
the check refuses it.

### Moving a server to the preset

A server moves to the preset with its next scaffold bump, in one commit, by
hand or by whoever makes the bump:

1. In `renovate.json5`, change `extends` to the line above, then run
   `bash scripts/check-server-files.sh --fix`, which writes the right tag.
2. Delete everything the preset now holds: `labels`, `automergeType`,
   `recreateWhen`, `ignorePaths`, `minimumReleaseAgeBehaviour`, the `docker`
   and `git-submodules` blocks, the `customManagers` entry for scanner
   images, and every `packageRule` except the first-party rule. Rules of the
   server's own that are not in the preset, such as a hold on one of its own
   images, stay.
3. In the first-party rule, make sure `matchPackageNames` ends with
   `"!ghcr.io/backbar-dev/interlock"`, and that the rule sets
   `"minimumReleaseAge": "0 days"`, `"groupName": "first-party image digests"`
   and `"automerge": true`, so that the server's own images are not held by the
   3-day wait. The names in the list are the server's `first_party_owners`.
4. Run `bash scripts/check-server-files.sh` (it runs the checker against the
   assembled config) and commit.

A server that already follows the pointer to `main` needs the scaffold bump
first, because the checker that understands the preset arrives with it. The
servers differ today: the Postgres hold and the gateway hold are missing from
some, and the 3-day wait for third-party digests is missing from one server. Moving
to the preset makes all five alike, so one server starts waiting 3 days for
third-party digests, and the others gain whichever shared rule they lacked.

## Following releases instead of main

The scaffold tags a release, `vYYYY.MM.DD` (or `vYYYY.MM.DD.N` for a later
one the same day), each time CI passes on a commit on `main` that changes
anything shipped. Only commits on the first-parent history of `main` can
ship. A delayed CI run skips a commit already included in a release on
`main`. The release notes list the new upgrade notes, with the
`Auto-apply: no` actions first.

Never rerun an old Release workflow. It uses the publishing rules from
its original run. If a release failed, check the tags and existing
releases first. If a tag covers the commit but the release is missing
or still a draft, stop and investigate. The workflow skips tagged
commits. If no tag covers the change, rerun the push CI on the intended
`main` commit so the current Release workflow decides whether to publish it.

Renovate's `git-submodules` manager can follow tags: it updates a submodule
to the newest tag that satisfies the versioning when the submodule's
`branch` in `.gitmodules` names a tag. A server that wants releases rather
than every commit on `main` sets, in its `.gitmodules`,

```
[submodule "scaffold"]
	path = scaffold
	url = https://github.com/backbar-dev/machine.git
	branch = v2026.12.05
```

and adds `"versioning": "loose"` to its existing `matchManagers:
["git-submodules"]` package rule, so that the four-part `.N` tags sort
correctly. Renovate then rewrites `branch` and the pointer together. Two
consequences follow: `git submodule update --remote` no longer works for
that submodule (Renovate's documentation says so), and
`scaffold-drift-check`'s "behind upstream" count still measures against
`main`, so on such a server it reports commits that are not yet released.

## Cadence

- The host lane applies routine and security changes the night after they
  deploy. A "Host play needs you" alert is the only one that waits for a
  person; deal with it promptly when the change is security-relevant.
- Renovate proposes the pins it manages, and the scaffold's own repository
  bumps the pinned Ansible in the host-apply role's defaults. No reminder
  issue is opened on a server repository, because an issue that a person must
  close is not an alert.
- A quiet drift channel and a passing conformance check mean you are
  current.
