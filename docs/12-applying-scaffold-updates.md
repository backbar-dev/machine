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

A scaffold bump is a Renovate pull request that moves a server to a newer
Machine release (see "How a server follows Machine"). Renovate changes only
the release tag on the shared preset in `renovate.json5`
(`…/renovate/server.json5#vYYYY.MM.DD`). The preset's post-upgrade step
then runs the command below, which runs `check-server-files.sh --fix` from
the scaffold's own checkout. That fix moves the `scaffold` submodule to
exactly the commit of the new tag, runs again from the new checkout, and
writes everything else that names the scaffold:

- the `uses: …/server-ci.yml@<commit>` line in `.github/workflows/ci.yml`;
- the same line in `.github/workflows/secret-scan.yml`;
- the shared files and `scripts/` shims the release changes;
- each `backbar.yaml` copy's rendered files and `.generated/caddy`, as the new
  release's renderers write them ("The rendered files", below).

Before it runs any code from the new release, the fix checks that the tag's
commit is on Machine's `main`, fetched from its fixed address whatever
`.gitmodules` names, that it descends from the current commit, and that
GitHub records the tag as a stable, immutable release which Machine's Release
workflow published for exactly that commit at least 3 days earlier (or at
once, for the demo server or an urgent release; see "How a server follows
Machine"). A release made or promoted by
hand is refused, and the pointer stays where it is ("When a bump is refused",
below). The server's CI fails when the scaffold is not at the commit
of the preset tag, so the pointer, the callers and the preset stay at one
release. The hosted Renovate app cannot run a post-upgrade command, so the
fleet's Renovate runner is the one that updates servers.

The post-upgrade task runs inside the fleet's Renovate runner, with the
servers pass's token, so it must run only the scaffold's own code at the
commit being moved to. A server repository's own copy of a script is not safe
there: anyone who can change that repository's `main` could change the file, or
point `.gitmodules` at another repository, and have their code run with a
token that also reaches the owner's other server repositories.

The task is therefore the command below. Before it runs any scaffold code, it
checks these things in order:

- the working folder is the top of the server repository;
- `scaffold` is a submodule of that repository, not a link or an ordinary
  folder, and is the root of its own git checkout;
- the checkout has no modified, untracked or ignored file;
- the checkout's commit is on the `main` branch of
  `backbar-dev/machine`, which the command fetches from its fixed
  address, whatever `.gitmodules` names;
- the checkout contains `scripts/server/server-file.py`, so the command runs no
  release older than that file.

`safe.bareRepository=explicit` makes Git use only an ordinary checkout. The
command needs Git 2.38 or later and stops on an older one.
`check-server-files.sh` makes the same checks of the folder and the submodule
before its first Git command, because people also run it by hand.

**The first update from a release older than v2026.12.23 is made by hand.** Such
a server's scaffold has no `scripts/server/server-file.py`, so it cannot use the
command. The steps below do not run the release check, so first confirm on
Machine's releases page that `<tag>` is a published, immutable release, and that
it is at least 3 days old unless its upgrade note says `Urgent: yes`. Then, in
the server repository, on a new branch, with the release's tag in place of
`<tag>`:

```bash
git -C scaffold fetch https://github.com/backbar-dev/machine.git main tag <tag>
git -C scaffold checkout --detach <tag>
bash scaffold/scripts/server/check-server-files.sh --fix
git status
```

`--fix` also renders the app copies and the Caddy files ("The rendered files",
below). Review what changed, commit it and open a pull request. Renovate makes
the later updates.

If any check fails, the task stops before running anything else. The bump
branch then lacks the rewritten files, the drift check fails its CI, and
the pull request is not merged. Otherwise the command runs `scaffold/scripts/server/check-server-files.sh --fix`
from that checkout. The server's `scripts/` shim is never run, and the
script runs its Python with `-I`, so a module file in the server's tree
cannot be imported in place of a standard one.

`--fix` writes server files only to ordinary paths. `server-file.py` makes
every change: the path must be a regular file, or absent, in folders that are
not links, and the new content replaces the file in one step. `--fix` names
any other path as `refused` and writes the rest, and the drift check fails
until a person puts an ordinary file there. `--fix` also stops, with exit
status 1, if a file in `scaffold/` is not as it was checked out. It checks
this at the start, before each program it runs from the scaffold and at the
end, and the message gives the command that puts the scaffold back.

<!-- scaffold-bump-command:begin -->
```
bash -c 'set -eu; g() { git -c safe.bareRepository=explicit "$@"; }; top="$(g rev-parse --show-toplevel)"; test "$top" = "$(pwd -P)"; test ! -L scaffold; entry="$(g ls-files --format="%(objectmode) %(path)" -- scaffold)"; test "$entry" = "160000 scaffold"; prefix="$(g -C scaffold rev-parse --show-prefix)"; test -z "$prefix"; dirty="$(g -C scaffold status --porcelain --ignored --untracked-files=all)"; test -z "$dirty"; g -C scaffold fetch --quiet --no-tags https://github.com/backbar-dev/machine.git main; g -C scaffold merge-base --is-ancestor HEAD FETCH_HEAD; test -f scaffold/scripts/server/server-file.py; exec bash scaffold/scripts/server/check-server-files.sh --fix'
```
<!-- scaffold-bump-command:end -->

### The rendered files

`--fix` ends with `scripts/server/render-server.py`, which runs the new
release's `render-backbar-compose.py` and then `render-caddy-routes.sh`. The
second also writes the app roles. Rendered files that change are part of the
pull request, so its diff shows them and CI renders them again to check them.
If nothing has changed, the pull request carries no rendered file.

The renderers read files that anyone who can write to the server repository
can change, so four rules hold:

- The programs that run are the scaffold's, as they were checked out. `--fix`
  writes only to the server's own ordinary files, and it stops if a file in
  `scaffold/` has changed ("What the scaffold bump runs"). Python starts with
  `-I -B`, the environment holds nothing but a search path and temporary
  folders, and the working folder is outside the server repository.
- The renderers refuse a symbolic link at any path that they read or write.
- The renderers work on a copy, and the repository changes only when both have
  succeeded. `server-file.py` then writes the results, under the same rules as
  the shared files.
- No Docker command runs. The restore guard check, which needs Docker Compose,
  is left to the server's CI.

**When a renderer refuses,** `--fix` keeps the scaffold move and the shared
files, changes no rendered file and exits 1. Renovate commits what the command
changed even when the command fails. It then opens the pull request, comments on
it with the reason, and sets the failing status `renovate/artifacts`. The
merge gate refuses a pull request with a failing status, and the server's CI
fails on the rendered files as well. Correct the fault on `main`, then tick the
rebase box in the pull request. For a release less than 2 hours old, which only
the demo server and an urgent release can meet, Renovate opens the pull request
at a later run instead.

**When an update changes the access summary** (`route-access.tsv` or an
`app-roles.tsv`, under `.generated/`), a person merges it. `--fix` writes every
file and then exits 1, so the pull request opens with the complete change and a
comment names the files to review. The merge gate holds any Renovate pull
request that changes, adds, removes or renames one of these files, whatever its
statuses say and even after a new commit. If the change is right, merge the pull
request by hand.

Any other update that changes rendered files merges by itself once CI passes,
except in these cases, when a person merges it:

- an app's rendered `docker-compose.yml` names another version of an image, and
  the app has no update test (docs/04, "An update test"). An image that Machine
  pins itself, such as the one in `.generated/caddy/app-users.yml`, does not
  wait;
- GitHub leaves out the diff of an app's rendered `docker-compose.yml` because
  it is too large, and the app has no update test;
- the update changes a rendered file of the sign-in gateway, under `apps/auth`.

`--fix` still exits 0 when it leaves other work for a person, such as a setting
in `.scaffold-server.yml`. The server's CI fails on that work and names it.

**When this takes effect.** A server renders in its update to the first release
that contains the upgrade note of 23 December 2026, "A scaffold update renders
the app copies and Caddy files". A server on a release older than v2026.12.23
cannot run Renovate's command, because its scaffold has no
`scripts/server/server-file.py`. It needs one update by hand ("What the scaffold
bump runs"), and that update renders as well.

**A server under the two-signature rule** (`deploy_two_signature: true`,
docs/15) still holds an update that changes a rendered file until a commit
carries the owner's signature. The rule counts only the scaffold's own
shared files as part of a platform update.

**What the runner needs.** `--fix` needs Python 3, and PyYAML for a server with
a copy. Renovate's own image has both in version 44. Its version 45 has no
Python, so a runner on 45 needs Python and PyYAML added before `--fix` can run.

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

2. **The shared preset.** `renovate/server.json5` holds the command in the
   Machine release rule's `postUpgradeTasks`, so a server sets nothing.

Once every server uses the new command, remove the old pattern
(`^bash scripts/check-server-files\.sh --fix$`) from the allow-list.
`check-server-files.sh` warns while a server's Renovate config still names
the old command.

The checks do not protect against the scaffold's own `main` being
compromised. Every server already runs that code as root through the host
lane, so it is trusted to the same degree everywhere.

### When a bump is refused

The refusal is in the log of the Renovate run, after
`check-server-files: refused:`. The scaffold has not moved, and the server keeps
running as it was. What to do depends on the message:

- "is less than 3 days old": wait. The message gives the time from which the
  release may be used.
- "could not be checked with GitHub": wait for the next Renovate run, which asks
  again. If the message says that GitHub keeps this record for 90 days, move to
  a newer release instead.
- "is not eligible": do not move the server to that release by hand. Move to a
  newer one, and tell whoever maintains Machine, because a release that Machine
  published in the usual way passes.
- any other message: correct what the message names, in the server repository or
  its `scaffold` checkout.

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
   file alone plans a play even with the scaffold unchanged: `--plan` says
   `auto`, the nightly apply runs it under the access guard, and `--notes-done`
   runs it at once. A change that adds access, such as a new
   `deploy_admin_public_key`, waits for a person, and `--plan` then says
   `person`. So does any apply while the commit that the last play applied is
   not known;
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
   - the server repo holds a file under `ansible/` that is not on the list in
     `scripts/check-inventory.sh`, such as one in `host_vars/` or
     `group_vars/` (docs/05, "Where the inventory lives"). Being there is
     enough, whether or not it has changed;
   - the inventory holds something no play may run with, or the released
     inventory or secret file is not the one in the commit (docs/05).
     `--notes-done` waives neither this reason nor the one above: correct the
     server repo, and deploy;
   - the inventory fails `scripts/check-inventory.sh` in another way;
   - the inventory change adds access: a new or changed
     `deploy_admin_public_key` or `deploy_user_public_key`, an entry added to
     `deploy_access_exceptions` or `deploy_allowed_signers`,
     `deploy_restricted_mode`, `deploy_verify_signature` or
     `deploy_two_signature` turned off, any change to `deploy_repo_url`,
     `deploy_branch`, `deploy_trust_github_merges`, `deploy_user`,
     `deploy_admin_user`, `baseline_host_sysctls`, `baseline_aide_rule_overrides` or
     `firewall_ufw_drop_default_lines`, `deploy_auto_update` turned off, a
     change that does not tighten a setting whose name begins with `ssh_`,
     `sshd_`, `os_`, `sftp_`, `ufw_` or `sysctl_`, or one of
     `docker_daemon_config`, `docker_apt_key_fingerprint`,
     `docker_firewall_enabled`, `deploy_github_webflow_fingerprints`,
     `deploy_stack_gate`, `deploy_release_key_source`,
     `firewall_default_*_policy`, `baseline_enable_aide`, `lock_root_password`
     or `host_apply_check_first`, a lower
     `host_apply_release_wait_days`, or
     `deploy_allow_direct_docker_for_admin` turned on, or a command added
     to `deploy_allowed_app_manage_commands`, or a new address or checksum for
     a tool that root runs, such as `host_apply_collections`
     (`scripts/server/inventory-widening.py`, from the scaffold the last play
     applied). A reduction, such as removing a key, and any other inventory
     change still apply by themselves; `sudo vps-host-apply --notes-done`
     applies an addition once a person has looked at it;
   - the new scaffold itself adds access, such as a new account, key, group
     member or sudoers rule (`scripts/host/access-widening.py`, from the
     scaffold the last play applied);
   - a file that enforces the deploy boundary changed, and the deployed
     scaffold is not an official Machine release ("Changes to the deploy
     boundary", below);

   A change to SSH, sudoers, the deploy and admin accounts, the Docker
   daemon or the firewall's SSH rule does not wait for a person. The real run is
   made under the access guard ("The access guard", below);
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
and the service waits twice the limit plus an hour and a half.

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
| **"Host play needs you"** | Settle what the alert names: an upgrade note's `Auto-apply: no` action (a decision or a prerequisite only a person can supply), an inventory that fails its check, a file under `ansible/` that has to move into the inventory, or a rolled-back scaffold. Then run the play from a laptop (below), or on the box run `sudo vps-host-apply --notes-done`, which is the break-glass override and runs under the access guard like the nightly apply. |
| **"Urgent host change is waiting"** | Read the upgrade note that the alert names. To apply the fix now, run `sudo vps-host-apply --notes-done` on the box. Otherwise the server applies it once the release is 3 days old, or as old as `host_apply_release_wait_days` says ("Changes to the deploy boundary", below). |
| **"Host apply reverted to protect access"** | Nothing is urgent: the box has already put its old configuration back, and says in the alert whether the access checks pass again. Read `sudo cat /var/lib/vps-access-guard/last.json` for the checks that failed and the newest log in `/var/lib/vps-host-apply/logs`, fix the cause in the scaffold or the inventory, and leave the box to try again, or `sudo vps-host-apply --retry`. If the alert says checks still fail after the revert, use the provider's console. |
| **"Host play failed"** or **"Host play still failing"** | Read the newest log in `/var/lib/vps-host-apply/logs` and fix the cause. Then run `sudo vps-host-apply --retry`, or leave the server to try again on its own, nightly at first and then weekly. |
| **"Host play may have cut off access"** | From a session you already have open, check the failing item at once (`sshd -t`, `systemctl status ssh docker`, `sudo -n true` as admin, `curl -I http://127.0.0.1/`). |
| You want to know what will happen | `sudo vps-host-apply --status` prints one sentence, and `--plan` prints one word (`current`, `auto`, `person`, `disabled`, `held` or `failed`); the "Host play due" alerts carry the same sentence. |
| You want the host layer left alone for a while | `sudo touch /etc/vps/host-auto-apply.hold`, and remove the file afterwards. To turn the apply off for a server, set `host_auto_apply: false` in the inventory and run one play. |
| A play from a laptop refuses to start because another play holds the lock | Wait for it. If no play is running (one failed part-way), `sudo vps-site-lock release --force`. |
| **"A deploy did not run"** | A play or another heavy job held the lock for the whole of the deploy's wait. Nothing was changed. `sudo vps-heavy-lock status` names the holder; once it has finished, run the deploy again, or wait for the next push or the daily auto-deploy. |

## The first site play

A new server runs its own first site play, from the commit on `main` that
root fetched and verified. `scripts/provision.sh` prepares the server from the
operator's computer with `ansible/prepare-first-run.yml`, starts the play in
stage 6 and shows its task names. The computer may then sleep or lose its
connection. The same `provision.sh` command follows the play again, and goes
on to the later stages once it has finished.

The preparation runs the site play's `deploy-user`, `host-apply` and
`ssh-hardening` roles over SSH, so it closes root's SSH login. The access
guard is not armed yet. `provision.sh` therefore proves on a new connection
that admin can sign in with its key and use sudo, just before the preparation
and again after it. If the preparation fails, correct the cause and run the
same command again. It repeats the preparation as admin and does not need
root's login. If admin can no longer sign in after three tries, the message says
what to check at the provider's console.

Every preparation ends by restarting sshd and checking the running service.
`sudo vps-access-guard check --sign-in` makes that check: admin can sign in with
a key, sshd refuses root because `AllowUsers` does not list root, and sshd offers
no sign-in with a password. The check never authorises a key for root. It tries
to sign in as root once, and requires the line that the running sshd writes in
the journal when it refuses. It fails when the journal cannot be read. The
server refuses to start the play until it passes, and the smoke test at the end
of `provision.sh` runs it again. The preparation also installs what sends an
alert, so a first play that fails raises one. The server's own ntfy does not
run until the first deploy. Until then an alert waits on the server, and is
sent once ntfy answers. Where `notify_fallback_url` is set, a notice with the
title alone goes there at once.

These commands run on the server as admin:

| Command | What it does |
|---|---|
| `sudo vps-host-apply --first-run` | Starts the play and returns. When the play is already running, it says so and starts nothing. |
| `sudo vps-host-apply --follow` | Shows the task names and the recap until the play ends. Stopping this command does not stop the play. It exits 0 when the play finished and 1 when it failed. |
| `sudo vps-host-apply --first-run --retry` | Starts the play again after an attempt that failed or was interrupted. |
| `sudo vps-host-apply --first-run-state` | Prints `none`, `running`, `failed`, `interrupted`, `finished` or `unknown`. |

`--follow` shows the names of the tasks and the recap, which a small Ansible
plug-in writes to a file of their own as the play runs. It reads nothing from
the play's output, which can hold secret values. A task's name is shown with its
variables filled in, so a task's name must never hold a secret, or a variable
that can hold one. The whole output is in
`/var/lib/vps-host-apply/logs`, which only root can read.

**The server refuses to start the play** when:

- the person is not the administrator, or not the deploy account on a server
  that declares the `unrestricted-deploy` exception;
- a site play has already finished on this server;
- the last attempt failed or was interrupted, and `--retry` was not given;
- the server does not verify commit signatures (`deploy_verify_signature`).
  Run the first play from a computer there ("Running the play by hand");
- the running SSH service does not pass `vps-access-guard check --sign-in`. Run
  the preparation again;
- `/etc/vps-scaffold/host-apply.env` names no inventory host;
- the records of the last attempt cannot be read. The message names the files
  to check.

**An attempt fails** when `vps-release` cannot verify the commit, when
`check-inventory.sh` refuses the inventory on `main`, when a task fails, or
when the access guard puts the old settings back. A failed attempt is never
started again by itself, and the nightly run applies nothing until the first
play has finished. To retry through `provision.sh`, correct the cause, push
any change to `main`, and add `--retry-first-run` to the same command. That
prepares the server again before it starts the play. A retry first finishes any
package step that was cut off (`dpkg --configure -a`), and waits up to ten
minutes for a package job that is still running.

**No automatic deploy runs** until the first play has finished. `auto-deploy`,
the deploy poll and `vps-deploy --auto` then do nothing, and the next one after
the play takes up the newest commit. An administrator can still run
`sudo vps-deploy`. If the server cannot tell whether the first play has
finished, automatic deploys wait and it sends one alert. It also sends one when
no site play has finished two hours after the preparation and none was started
on the server. A site play that a
person runs from a computer, in full, settles an attempt that did not finish
and clears its record. While a server has such a record, a play limited with
`--tags`, `--skip-tags` or `--start-at-task` records nothing as applied.

The play counts as finished only when it ended without an error and recorded
both the scaffold and the server commit that it applied. It runs under the
access guard and within the nightly run's memory limits, and it has no check
run, because a new server has nothing to compare with.

`restore.sh` does not use this path. It runs the first site play from the
operator's computer, with the settings that isolate a rebuilt server.

## The access guard

`vps-access-guard` (installed by the host-apply role, root only) is what lets
a change to access apply with no person at a terminal. The real run of the
nightly apply is started through `vps-access-guard protect`, and the break-glass
`--notes-done` run goes the same way. A server's first site play is
under it too ("The first site play", above). A site play run from a laptop is not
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
| `ssh-admin`, `ssh-deploy` | a fresh SSH login to the box's own public address, as each account, with a root-only probe key (`/var/lib/vps-access-guard/probe_ed25519`). sshd reads the key from a root-owned file, `/etc/ssh/vps-guard-probe/<user>` (an `AuthorizedKeysFile` line the ssh-hardening role adds), that exists only while the check runs (a stop signal removes it, and so does the next boot after a kill), with `restrict,command="/usr/bin/id -un"`, so it can run nothing else. The guard writes nothing into a home directory, and never follows a `.ssh` that is a symbolic link (it opens the directory without following links, checks the owner on the descriptor, and reads and writes through that descriptor) |
| `keys-admin`, `keys-deploy` | each account still holds a real key, not counting the probe key (the probe would otherwise hide a wiped file) |
| `sudo-admin`, `sudo-deploy` | `sudo -n true` works for admin, and the deploy account's sudo is the wrapper alone when `deploy_restricted_mode` was on before the run (unrestricted when it was off). The posture is the one recorded at the start, never the one the play has just written |
| `firewall-ssh`, `firewall-web` | the firewall's first matching rule for the SSH port, 80 and 443 is an allow |
| `firewall-closed` | the default for incoming traffic is deny, and no rule opens a database or Docker API port |
| `docker`, `caddy` | `docker.service` is active and Caddy answers on 127.0.0.1 |
| `probe-removed` | the probe key is authorised for nobody once the check is over |

A login to the box's own address arrives on the loopback interface, which
the firewall always admits, so the firewall is judged from its rules and not
from that login. A check that failed before the run is reported and not held
against it, so a box whose stack is down can still apply.

**A revert restores reachability, never authority.** Only the access checks
(`sshd-config`, `ssh-listening`, `ssh-*`, `keys-*`, `sudo-admin` and
`firewall-ssh`) can trigger one. A regression in `docker`, `caddy`,
`firewall-web`, `firewall-closed`, `sudo-deploy` or `probe-removed` sends a "Host apply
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
hold file), an upgrade note that says `Auto-apply: no`, a first play, and any
change that adds access, whether the inventory or Machine makes it. A person
also decides about a change to the deploy boundary that does not come from an
official Machine release.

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
  broader sudoers, an extra key or a group member passes them, which is why a
  change that adds access waits for a person.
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
`/run/vps-heavy.lock`. `sudo vps-heavy-lock status` names the holder. Lock files
belong to root and can be opened only by root: the `common` role lists them in
`/etc/tmpfiles.d/vps-locks.conf`.

Each job waits for the lock for a bounded time, and then does the following:

| Job | Wait | When the wait runs out |
|---|---|---|
| A deploy | 45 minutes (`deploy_heavy_lock_wait_sec`) | changes nothing, exits 75 and sends "A deploy did not run" |
| A site play | 30 minutes for a shorter job; it refuses at once while another play runs | refuses, naming the holder; `vps-host-apply` tries again in the next window, and a command run by hand ends with exit code 75 |
| The hourly backup | 25 minutes | skips that hour; `vps-job-freshness` alerts if runs keep being skipped |
| The backup verify and the restore drill | 2 hours | fails, so the usual failure alert is sent |
| The daily AIDE check and the re-baseline | 4 hours | runs without the lock |

The daily AIDE check first waits up to 30 minutes for a re-baseline that is due,
and only then for the lock, because the re-baseline needs the lock too. When a
wait runs out or breaks, the check still runs.

A command that waits says at once which job holds the lock, since when, and how
long it waits at most. A deploy says so again every 5 minutes, and a site play
prints a line for each of its six tries of 5 minutes.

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

A restart of the server waits for a running deploy, whether the patch window
or a person asked for it. `vps-deploy` holds a delay on shutdown while it has
the lock, and systemd-logind respects it for at most
`deploy_restart_delay_sec` (20 minutes). A deploy that takes longer is ended,
and is finished after the boot. `vps-app-restore` holds the same delay while it
restores an app. While a restart is waiting, no automatic deploy
starts. A restart with `--force`, or one from the provider's panel, does not
wait.

The limit is systemd-logind's own (`InhibitDelayMaxSec`), so it applies to every
program that delays a restart, not only to a deploy. While the server waits, it
may refuse a new SSH login to every account except root's.

## The conformance check

`vps-conformance` compares the server with `ansible/host-expectations.tsv`
in the deployed scaffold: every timer the server should have (from the
inventory and the files on the box) must be installed, enabled and active,
its last run must have succeeded, and it must have fired recently enough
(backups within 2 h, backup verify within 8 d, the restore drill within
35 d). A run that the job skipped by its own condition passes with a note, as
the hourly backup's does while another long job holds the lock. It also checks
that the applied scaffold is the deployed one. It runs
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

The same writer saves the selected release’s decisions for administrators in
`/var/lib/vps-deploy/decision-report.json` (mode `0600`). The file lists
each Backbar copy’s requested image digest and [decisions report](../spec/backbar-yaml/v1/REPORT.md).
A missing report appears as `null`. The host reads the two YAML files with
its installed tools. It leaves runtime observations unknown.

Match the commit and observation time in both files before comparing a
request with a running container. An update can hold one app on its earlier
image. A running container alone cannot tell you which version answered a
request. The report records
`runtime_observed: false` because it has no runtime input. An empty server
list leaves enforcement unknown. The `--print` command still prints just
the version manifest.

## Job records and freshness

After each run of a scheduled job, `vps-job-result` writes the job's record
to `/var/lib/vps-notify/job-results/<unit>.json`. The record holds when the
run started, how it ended (systemd's result, and one sentence saying why it
failed), when the job last succeeded and whether a person is needed. The
record includes the next run if systemd knows the time as the job ends.
Every timer in `ansible/host-expectations.tsv` has its service in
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

The alert names each overdue job, when it last succeeded and why its last
run failed. The check reads the next run from the current timer schedule.
The alert repeats each day while any job stays overdue. One notice goes
out when all jobs are back on time. The check skips jobs whose unit or
timer is missing. The conformance check says whether that unit or timer
should be there. To change a limit, set `notify_job_freshness` in the
inventory.

Until a job's first record exists, the check reads a state file the job
already writes as its last success: the backup success stamps, the log
export's stamp, the vulnerability scan's reports, the CIS scan's summary and
the restore drill's latest completed report. For a drill, the check uses
`latest.txt` only if its final line is `RESULT: PASS`. The first job record
replaces the estimate even if the job failed. A failed first run keeps an
overdue alert open. For a new job with no recorded success, the clock starts
when monitoring begins.

On the box, `sudo vps-job-freshness` prints every job's state. A recent
success can keep a job within its limit even if the latest run failed.
The same line shows that failure and the next run if systemd knows it.
Use `sudo cat /var/lib/vps-notify/job-results/<unit>.json` for the record.

## Changes to the deploy boundary

Some files decide what may run as root on a server: the signature gate, the
stack gate, the access guard, the sudoers and signer templates, the programs
that sudo lets the deploy account run (`vps-deploy`, `vps-app-manage` and
`vps-app-logs`), the deploy engine, `vps-host-apply` itself and the tools that
read these rules. They are listed as
`TRUST_FILES` in `vps-host-apply`. A server applies a change to one of them by
itself only when it has confirmed all of these with GitHub
(`scripts/server/machine-release.py`):

- the deployed scaffold is exactly the commit that a Machine release tag names,
  and that commit is on Machine's `main`. The server asks
  `backbar-dev/machine` itself, whatever address `.gitmodules` gives;
- the tag has a published GitHub release that is stable and immutable, and that
  the Release workflow on Machine's `main` published. When several
  release tags name the commit, one that passes every rule is enough;
- GitHub published the release at least 3 days earlier, by GitHub's clock and by
  the server's own. An `Urgent: yes` note and the preset for the demo server
  change when a server receives a release, and neither shortens this wait. Only
  `host_apply_release_wait_days` does, below.

Machine's Release workflow publishes a release only after the upgrade test has
passed ("What the upgrade test covers", below). The server confirms that by
reading GitHub's record of the workflow's run, and refuses a release that was
published in any other way. This does not guard against a harmful
change that reaches `main`: anyone who can merge there, including the fleet
bot, can change what is released and how it is tested. GitHub deletes the
record of a run after 90 days, so a server that is applying an older release
asks a person after five nights.

The server judges the change with the list and the checks that its last play
installed, so a new scaffold cannot shorten the list for its own arrival. The
real run is made under the access guard, as every unattended apply is.

**A server that always runs the latest release** sets
`host_apply_release_wait_days: 0` in `ansible/inventory.yml`. The setting is a
whole number of days from 0 to 30, and 3 when it is absent. Every other condition
above still applies, and so do the check run and the access guard. The server
uses the value that its last site play applied, so a push cannot shorten the
wait for its own changes. A shorter wait counts once it is also in the
inventory of the last play that succeeded. When the value is missing or
malformed, the server waits 3 days. A lower value needs a person once: read the change, then run
`sudo vps-host-apply --notes-done` on the server. The commit that takes the
release which brings the setting can set the value too, because that release's
upgrade note asks for the same approval. Do not set the value on an older
release, which has no rule that asks for the approval. The server still applies releases in its
nightly window, not at the moment of the deploy.

While the release is less than 3 days old, or the server's own number of days,
the server applies nothing and checks again the next night. When GitHub cannot be reached, or a server that shares its
address with others finds GitHub's limit on requests already spent, the server
asks again every 10 minutes for half an hour, and then the next night. It holds
no lock while it waits, so a deploy or a backup can run. If a deploy, a site
play, a hold or a command from a person comes during the wait, the server judges
the change again from the beginning. `sudo vps-host-apply --status` gives the
reason for a wait.

After five nights without an answer the server sends "Host play needs you". A
night on which the release was only too young does not count, unless the release
replaced another that was also too young, or this is at least the sixth night on
which the server has found the same release too young. A server that receives a
newer release every night would otherwise wait without an alert, and so would one
whose clock is days behind, for that many days. If a hold, a deploy or a site play comes before the server has the
site-play lock, or before the real play begins, the server applies nothing and judges again the next night. A
commit that is not an official release raises that alert on the first night. When
a waiting upgrade note says `Urgent: yes`, the server sends "Urgent host change
is waiting" on the first night. In each case `sudo vps-host-apply --notes-done` applies the change once a
person has reviewed it. The command approves the release that is deployed when
it is run, and no later one.

**What counts as new access.** `access-widening.py` compares the two scaffolds
and asks for a person when a change under `ansible/` does any of these:

- adds or alters a task that creates an account a person could use, joins an
  account to a group, authorises a key, opens the firewall, makes Docker listen
  on the network, or writes sudoers rules, sshd settings, polkit rules or
  trusted signers;
- adds or alters a task that gives a program in `/usr/local/sbin`, or Docker's
  socket, an owner other than root or a mode that other accounts may write, with
  a module or with `chown`, `chmod` or `install`;
- removes or alters a task that takes such access away, or that refuses a weaker
  access setting;
- adds, alters or removes a setting that decides access, such as
  `deploy_restricted_mode`, `ssh_allow_users` or `docker_firewall_enabled`.
  Shortening a list of what is allowed is not reported;
- alters a sudoers file, or the trusted signer, app command or `release.env`
  template, in any way;
- alters the rules that decide when a person is asked.

Two files are not judged by their words: `cis-host.json` and `docker-host.json` in
`ansible/cis/catalogue`. They hold the texts that Monitor shows beside each check,
and some of those texts name commands such as `useradd`. The exception holds only
while the file is ordinary JSON with the catalogue's fields, is not a link and is
not executable. `scripts/cis/test_catalogues.py` fails when a line that names the
folder or one of the two files appears anywhere but in the Monitor collector's
role and the scripts that write and check the texts. That test does not see:

- a path that is put together from variables or from pieces on several lines;
- a task or script that copies or reads a folder above, such as the whole of
  `ansible/`, and then uses what is in it;
- anything outside this repository, such as a server's own playbook.

The rule guards against an honest mistake, such as a grant that nobody noticed in
review. It is not a defence against a malicious official release. It does not
see:

- a program that has become more permissive;
- a grant reached through another variable, a loop, or an `include` whose
  condition changed;
- a script that writes keys or sudoers rules itself, beyond a line that creates
  an account or changes its groups;
- PAM, `/etc/group` edited as text, setuid bits and capabilities, and cron jobs
  and units that run as root;
- a program in `/usr/local/sbin` whose group changes, with `chgrp` or otherwise,
  unless the same task lets the group write to it;
- a program in `/usr/local/sbin` that is replaced by a link, or opened to an
  account with an ACL;
- `/etc/systemd/system` given to another account;
- firewall rules written with iptables or nftables directly, or with
  `ufw prepend`;
- Docker's socket opened with `dockerd -H` and an address that does not begin
  with `tcp://`, or with a group in `docker_daemon_config`;
- a changed `when:` on a `set_fact` task that sets a setting which decides
  access;
- a setting in a `.json` file outside `group_vars/`, `host_vars/`, `defaults/`
  and `vars/`, or in a file in `group_vars/` whose name has a dot and does not
  end in `.yml`, `.yaml` or `.json`;
- a setting in a file that Ansible Vault encrypts, in a file with an unusual
  extension that `include_vars` names, or in the shorthand of `add_host`;
- a sudoers template whose new name does not begin with `sudoers`;
- anything outside `ansible/`.

**What neither check covers.** The release conditions apply only when a file on
the `TRUST_FILES` list changes. Every other host file, including other programs
that run as root, applies as soon as it is deployed when its upgrade note says
`Auto-apply: yes` and the change adds no access that the rule above sees.

**What the upgrade test covers.** `scripts/drillbox/upgrade-test.sh` builds a
virtual Ubuntu 24.04 server with the last release. The server takes the new
commit through its own `vps-release` and `vps-host-apply`, with the check run
and the access guard. The test passes when all of these hold:

- the new commit is recorded as applied, and every access and conformance check
  that passed before is still there and still passes;
- the new commit's own release checker can read the last release from GitHub;
- the weekly CIS scan and host audit and Monitor's collector, which the same
  change switches on, are installed, with a `/run` as small as on a 1 GB server;
- the checks pass again after a restart;
- the new commit's own `vps-release` takes a later change to the inventory, its
  `vps-host-apply` plans to apply it without a person, and its stack gate accepts
  a Caddy with no app.

It does not cover:

- a server acting on the confirmation above, because the release does not exist
  yet. The test passes `--notes-done`, and `test_vps_host_apply.sh` covers the
  confirmation with a stand-in for GitHub;
- the actions that upgrade notes ask a person to take;
- the new commit's own `vps-host-apply` making an apply. `test_vps_host_apply.sh`
  covers it with a stand-in for Ansible;
- `vps-deploy`, because the test calls `vps-release` and the stack gate itself;
- a server that moves across several releases at once;
- running containers, including apps and Caddy, and backups and stored data;
- a provider's own network and image.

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
boundary. A change to any of them applies unattended only from an official
Machine release ("Changes to the deploy boundary", above), and no check run or
`Auto-apply: yes` waives that.

A note for a fix that must not wait 3 days also carries the line
`Urgent: yes`, exactly so ("How a server follows Machine"). Any other line
that starts with `Urgent:`, in any case or indented, fails CI.

Choose `no` only for an action that a person alone can take: approving new
access, a data change that cannot be undone, spending, a new required inventory
variable, a server-repo change that `check-server-files.sh --fix` does not
write, or another decision about one server. Choose `yes` when the play alone
carries the change, including one that restarts SSH or Docker and one that
alters the deploy boundary. Reviewing the change and running
`sudo vps-host-apply --notes-done` is not an action of this kind.

CI (`scripts/upgrading-notes.py`) refuses a note without the line, a changed or
removed heading, a new `no` note that asks only for a review and the apply, and
a change to the host layer or the deploy boundary without a new note. It also
refuses a change that adds access unless a new note says `Auto-apply: no`. A pull request opened by Renovate (its author is one of the Renovate
identities in the CI job), which moves pins only, is exempt from the new-note rule. The box applies the same
rule again: a host-layer change with no new note waits for a person.

## Running the play by hand

Run the play by hand after a "Host play needs you" alert, or on a server that does not apply its own host layer.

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

4. **Dry-run, then apply.** The faster way is on the server itself, once the
   change is pushed and deployed. This command runs the dry run and then the
   apply, under the access guard:
   ```bash
   sudo vps-host-apply --notes-done
   ```
   The command prints how to follow the play and then nothing more until it ends,
   about 20 minutes later on a small server. If your SSH session ends in the
   meantime, the play goes on. After a successful play the output says "the host
   layer now matches" and lists the conformance checks.

   While another heavy job runs on the server, such as the AIDE baseline that
   follows a deploy, the play first waits for up to 30 minutes, and the command
   names the job. If the job takes longer, the output says that nothing was
   applied and the exit code is 75. The command still counts for the deployed
   release: run it again, or the server applies the change in the next
   maintenance window.
   `sudo vps-host-apply --status` says at any time whether the host layer matches
   the deployed scaffold. When it already matches, `--notes-done` runs nothing.
   When the server refuses, the command ends with exit code 1 and says why. It
   refuses a scaffold that does not descend from the applied one, as after a
   move to another Machine repository or a return to an older version. Only the
   way from your computer applies such a scaffold.

   The other way is from your computer, in the server repo root, with the repo's
   own inventory and its secret variables (decrypted with your key for the run):
   ```bash
   bash scripts/site-play.sh scaffold/ansible/site-quick.yml --check
   bash scripts/site-play.sh scaffold/ansible/site-quick.yml
   ```
   A server whose inventory still lives in a gitignored `ansible/hosts` runs
   `ansible-playbook -i ansible/hosts scaffold/ansible/site-quick.yml` as
   before. On a restricted-mode server the inventory connects as `admin`.
   Expect **0 failed**.

   Almost every task is several round trips to the server, so the distance
   decides how long the second way takes. Measured with a
   server in Finland that had 2 GB of memory and little to change:

   | | Dry run | Apply |
   |---|---|---|
   | On the server | 9 minutes | 11 minutes, with the access checks |
   | From a computer in Australia | 51 minutes | 48 minutes |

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

Read the upgrade notes first. Changes to data on disk may need separate
recovery. If the update was a single commit, start with a clean branch in
the server repository. Run `git revert --no-commit <bump-commit>` at the
root. Check that the staged scaffold pointer and Renovate preset both
refer to the intended previous release.

Git can leave the newer scaffold checked out. Update the checkout before
running the previous release's tools.

```bash
git submodule update --init --checkout -- scaffold
bash scaffold/scripts/server/check-server-files.sh --fix
bash scaffold/docker/render-caddy-routes.sh
git status
```

Review and stage the generated files with the revert. Commit, sign and
deploy through the usual review process. The Compose layer rolls back
when that commit deploys.

The host needs a separate play, from your computer, because `vps-host-apply`
refuses a scaffold that does not descend from the one already applied. The
order depends on how far back you go:

- **Within `backbar-dev/machine`**, deploy the commit first and run the play
  after it.
- **Back to the old repository**, `uppertoe/vps-base-template`, run the play
  first and deploy the commit after it. The newer host layer refuses every commit
  that points there, and a push that comes too early ends in the alert "Unit
  failed: auto-deploy.service". The sites keep running on the newer release. Once
  the play has finished, `sudo vps-deploy` on the server deploys the commit.

When the update also changed the sign-in gateway, revert and deploy that commit
before either of these, as the gateway's upgrade note says.

If the previous [deploy engine](deploy-engine.md#8-shipping-the-binary)
is unavailable for download, keep a copy on the controller before the
play. A server's `/usr/local/sbin/vps-deployd.prev` can supply the copy
if the architecture, version and checksum match the reverted scaffold.
The next engine installation replaces `/usr/local/sbin/vps-deployd.prev`
on the server.

From the reverted checkout, [dry-run and apply the play](#running-the-play-by-hand)
as in step 4. For a controller copy, append
`-e 'deploy_engine_binary_src=/path/to/previous-engine'` to both commands,
using the absolute path to the copy. The play checks the same committed
checksum for either source. From releases dated 2026-12-21 onwards, the
dry run checks the engine the play would install, either the controller
copy or a fresh download, rather than the newer engine still staged on
the server. An older release's play still checks the staged engine, so a
dry run back to that release can fail even when the previous engine is
correct. In that case check the copy's checksum against the reverted
`deployd/SHA256SUMS` by hand, then run the real play, which checks the
engine before it installs it.

On a release-tree server an administrator can switch to the previous
release without a commit using `sudo vps-deploy --rollback`. The rollback
command leaves the host configuration and installed engine unchanged. Only the manual rollback above runs the previous play.

## How a server follows Machine

Every server follows Machine releases, and a server sets nothing to do so.
The scaffold tags a release, `vYYYY.MM.DD` (or `vYYYY.MM.DD.N` for a later
one the same day), at the head of `main` once CI and the upgrade test have
passed on it, when anything shipped has changed since the last release. The
upgrade test takes about 45 minutes, and a commit that `main` has moved past in
the meantime is not released. Releases therefore need a period in which nothing
is merged, and while `main` keeps moving none is published. When the upgrade test
does not pass, an ntfy alert says so, and says which side was probably at fault
if the run got far enough to tell (docs/maintainers/drill-boxes.md, "When no
release can pass"). A CI run that finishes
for an older commit releases nothing, because the head's own run releases
everything since the last tag. The release notes list the new upgrade notes,
with the `Auto-apply: no` actions first.

The shared preset waits until GitHub published a release 3 days earlier, the
same wait as third-party images, before Renovate proposes it. The wait is
measured from GitHub's publication time, never from a commit date, and a
release without a publication time is not proposed. Renovate's own
submodule lookup is off, so nothing moves the scaffold to a commit between
releases. "What the scaffold bump runs" says how the update moves the
pointer. A server's own Renovate config may not change any of this:
`check-renovate-config.py` refuses a server rule that could match the Machine
release or the scaffold, and a server setting for the submodule lookup or
clone.

The platform's demo server takes each release as soon as it is published,
and production servers follow 3 days later. The demo server extends
`renovate/server-demo.json5` in place of `server.json5`; that preset changes
only the Machine release wait, to 0 days. That server also sets
`host_apply_release_wait_days: 0`, so that its host layer does not wait either
("Changes to the deploy boundary", above). The update gate in
`check-server-files.sh --fix` reads the wait from the server's Renovate config
on `origin/main`, never from the update branch, so a production server cannot
drop its wait in the same pull request. Every other server extends
`server.json5`, as the instance template does.

When the gate refuses a release, its message says which of two things happened.
"Not eligible" means that the gate read the release and it failed the rule
named. "Could not be checked" means that GitHub could not be reached or
verified, for the reason given, and says nothing about the release. Correct the
cause, such as a Python with no certificate bundle, and run the command again.

An urgent fix ships as a release whose own upgrade note carries the line
`Urgent: yes`. The update gate accepts that release without the wait, and a
mark anywhere else, or on an earlier release, changes no wait. All other
checks still apply. The mark does not change Renovate's own wait: the preset
still holds the update for 3 days on a production server, and running the
fleet runner sooner does not shorten that. To take an urgent fix earlier, move
the scaffold by hand, or tick the update in the repository's Dependency
Dashboard, so that Renovate opens the pull request at its next run.

Once an urgent release is on the server, apps and most host files follow in the
usual window. If the release changes a file that enforces the deploy boundary,
the server's whole host layer still waits until the release is 3 days old, or as
old as the server's `host_apply_release_wait_days` says. The
server sends one alert, and `sudo vps-host-apply --notes-done` applies the fix
without the wait.

The weekly `scaffold-drift-check` continues to count commits behind `main`
for every server.

Never rerun an old Release workflow run. A rerun uses the publishing rules
from its original run, not the current ones. If a release is missing, check
the tags and existing releases first. If a
tag covers the head but the release is missing or still a draft, stop and
investigate. Otherwise rerun the push CI on the head of `main`, and the
Release workflow decides whether to publish it.

## The shared Renovate preset

The preset `renovate/server.json5` holds the Renovate rules that every server
repository shares: no Postgres major updates,
image digests grouped and merged once CI is green, the Machine release
update with its 3-day wait and the verified command that moves the scaffold
to the release, GitHub Actions updates staged (a digest update is
read by a person, a release waits 14 days), the gateway held for a reviewed
pin in a pull request of its own, `automergeType` set to `pr-comment`,
`recreateWhen`, the `ignorePaths` for the workflow copies the MANIFEST
manages (not the two callers that carry the scaffold commit, which the
scaffold update writes), the custom manager that finds the preset tag, and the
3-day wait for third-party image digests. A minor or patch version of an
image on Docker Hub, pinned to a version from 1.0, also waits 3 days from the
date Docker Hub gives it and then merges once CI passes, if the app has an
update test (docs/04, "An update test"). A version of an image without one, a
major version, a 0.x or calendar version, and any version on a registry that
gives no date wait for a person. A change that Renovate makes under `.github/`
also waits for a person, unless it only moves the pin of an action or an image,
or is a scaffold bump that brings the scaffold's own copy of the file. A bump
that adds or removes a workflow waits as well. Put the first-party image rule
after the preset and set `"minimumReleaseAge": "0 days"` so a server's
own images can move as soon as their checks pass.

Two earlier options affect upgrades.

- If `extends` still lists `renovate/image-waits.json5` alongside the server
  preset, remove the extra reference before updating the tag. Keep the
  server preset. It already supplies the third-party wait. The old file is
  gone, so moving both references to the new tag fails validation.
- A pull request with the label `staged-by-pr-age` waits for a person, also when
  a server's own `renovate.json5` adds the label.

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
it waits as long as the bump does. An unpinned reference would be read from the main branch at each run, and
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

A server needs the scaffold bump
first, because the checker that understands the preset arrives with it.

## Cadence

- The host lane applies routine and security changes the night after they
  deploy. A "Host play needs you" alert is the only one that waits for a
  person; deal with it promptly when the change is security-relevant.
- restic, SOPS, age, Caddy and nginx are pinned in Machine. Minor and patch
  versions merge there 3 days after they are published, once CI has moved
  data from the earlier versions, and reach a server in the next Machine
  release. A major version waits for a person. `pins/host-tools.yml` holds the
  first three, and `python3 scripts/host-tools.py check` compares its
  checksums with what each publisher signed. If you change a version by hand,
  change both checksums and run that check. CI judges the pins with the
  checker and keys already on `main`, so change a key or the checker in a pull
  request of its own first, which a person merges. A pull request that moves
  the pins merges by itself only if it changes nothing else but an upgrade
  note.
- Renovate proposes the pins it manages, and the scaffold's own repository
  bumps the pinned Ansible in the host-apply role's defaults. "Moving an
  Ansible collection" below covers the collections. No reminder
  issue is opened on a server repository, because an issue that a person must
  close is not an alert.
- A quiet drift channel and a passing conformance check mean you are
  current.

### Moving an Ansible collection

Machine carries the archives of the Ansible collections it uses, in
`ansible/roles/host-apply/files/collections`, so an install never waits for
Ansible Galaxy. Every install checks each archive's checksum, and stops if one is
missing or wrong. To move a collection to another version, run this in Machine:

```bash
python3 scripts/move-collection-pin.py community.general 14.2.0
```

The script downloads the archive from Galaxy, checks it against the checksum that
Galaxy publishes, prints the old and the new checksum, and replaces the file and
its pins. It says so when the version is older than the pinned one. It commits
nothing. Read the collection's changelog, and commit the change yourself. Then update the table
in that folder's README if the licences have changed. Each move adds the size of
the archive to the repository's history, so move a pin when there is a reason to.
