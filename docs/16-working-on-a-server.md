# Working on a server

This page is for anyone, person or agent, who needs to change an app's
settings or run a one-off command on a server built from this scaffold. It
assumes the server keeps its secrets in SOPS ([13-secrets.md](13-secrets.md)).
Most servers also run in restricted mode and deploy from the release tree
([05-access-model.md](05-access-model.md),
[15-release-tree.md](15-release-tree.md)); the server's inventory says so
with `deploy_restricted_mode=true` and `deploy_release_tree=true`. Where a
step differs for a server without them, the step says so.

## An app's settings

An app's settings live encrypted in the server repo, never in a file edited
on the box:

| What | File in the server repo | Rendered on the box as |
|---|---|---|
| The app's `.env` | `secrets/apps/<app>/.env.sops` | `apps/<app>/.env` |
| The app's backup settings | `secrets/backup/services/<app>.env.sops` | `/etc/restic/services/<app>.env` |
| The root `.env` (`DOMAIN`, shared gateway values) | `secrets/.env.sops` | `.env` |
| The shared restic settings | `secrets/backup/config.env.sops` | `/etc/restic/config.env` |

Set one value with the helper, on the laptop that holds the owner's age key,
from the server repo's root:

```bash
printf '%s' "$TOKEN" | bash scripts/set-app-secret.sh <app> NTFY_TOKEN
bash scripts/set-app-secret.sh --prompt <app> API_KEY        # typed, not shown
bash scripts/set-app-secret.sh --backup <app> RESTIC_PASSWORD
bash scripts/set-app-secret.sh --root DOMAIN                 # the root .env
```

The helper reads the value from stdin, replaces the setting if it is already
there, creates the file with the recipients in `.sops.yaml` if it is not, and
never prints the value. It refuses an app name with no `apps/<app>/` folder,
because nothing would render that file. Commit the file signed and push. The next deploy
renders it, and compose recreates the app by itself because its environment
changed; no restart by hand is needed. A setting that is not secret, such as
`PUBLIC_URL`, goes in the same file.

To edit several values at once, run `sops` yourself, always with the dotenv
types, because SOPS otherwise reads a `.env.sops` file as JSON and stops with
"invalid character '#'":

```bash
sops --input-type dotenv --output-type dotenv secrets/apps/<app>/.env.sops
```

## Knowing a deploy has finished

A successful `server-push sign` confirms that the checked commit reached the
repository. Its JSON result keeps `deployment.state` as `unobserved`: it does
not contact the host or prove that a workflow delivered a notification. The
receipt reports only explicit trigger settings from the parent inventory,
because a setting introduced by this push has not yet been applied. Missing
settings stay unknown. The host's installed settings may differ from that
inventory, so confirm the deployment below before advancing another server.

A successful Deploy Ping workflow can have skipped its notification when
`NTFY_DEPLOY_URL` or `NTFY_DEPLOY_TOKEN` is absent. `bash scripts/setup.sh
deploy-trigger` makes both and says how to set them. Read its Publish ping result;
green CI alone does not prove delivery. A disabled push trigger relies on the
installed timer. An older host without the five-minute poller may wait for its
configured auto-deploy schedule and additional random delay. Apply the host
upgrade before relying on a timer introduced by that release.

With the push subscriber and its notification wired, a push to `main` normally
starts a deployment check within a minute or two. A push marked `[skip ci]`
does not send that notification. On release-tree hosts with automatic timers
enabled and `vps-deploy-poll` installed, the poll runs every five minutes with
a short random delay. It asks whether the branch has moved and starts
`auto-deploy.service` when it has. These are trigger timings, not guarantees
that a deployment will succeed. With neither a subscriber nor an automatic
timer installed and enabled, a push does not start a deployment.

The poll starts nothing while a deploy is already running. It judges each
commit once: a commit that fails the signature check sends one alert and is not
checked again, a commit whose deploy fails is not started again (the failed
unit alerts, or the next poll does when that alert did not go out), and a new
commit on the branch is judged afresh. A run that a restart, a power cut or a
signal ended is no verdict: the next poll takes the commit again, after a
deploy that was cut off has been finished. After three such runs of one commit
the server holds it back and sends an alert; `sudo vps-release unhold` releases
it. The daily automatic deploy tries a failed commit once more, but not one that
is held. The
scheduled auto-deploy timer still runs as before. The poll waits only ten seconds for the release lock, and a check that times out or finds the lock busy is asked again at the next poll, with no alert; only the signature check's own refusal counts. If neither the state file nor its copy in `/run` can be written, the poll stops before it starts or alerts anything. When a repository cannot be read, whether by the poll or by the deploy that it started, nothing changes and the next poll tries again. After six such polls in a row (about thirty minutes) it sends one alert for that outage, and `sudo vps-release status` shows when each repository last answered. Under the release
tree the deploy renders the secrets into the new release, switches the
`/opt/deploy` link to that release, and only then runs `docker compose up`. A
container inspected before compose has recreated it still shows the old
settings, which is not a fault. The deploy has finished when:

- on the release-tree layout, `sudo vps-release current` reports the full
  commit returned by `server-push`, not an earlier release;
- `systemctl show -p ActiveState --value auto-deploy.service` is no longer
  `activating`; and
- `sudo journalctl -u auto-deploy.service` ends with
  `vps-deploy-probes: N site(s) answered as their access rules declare.` for
  the run that applied that commit. An earlier successful run is not evidence
  that this push deployed.

If a pre-deploy check held an app back, the journal ends with a line that
names the services held back, and the app's running containers still have
the settings they had before the deploy. `sudo tail
/var/lib/vps-deploy/prechecks.jsonl` shows each check's result (docs/04, "A
pre-deploy check").

When [deployd](deploy-engine.md) runs, a successful deploy logs
`vps-deployd: deploy <id> committed`. For a deploy resumed at boot, or by
`vps-deploy-poll` after it was interrupted, read
`sudo journalctl -u vps-deploy-resume.service`. `vps-deploy-poll` starts that unit
at most twice in a day. A start that could not read a repository does not count,
and the next one follows once the repository answers. After six checks in a row
at which a repository could not be read, one alert says so, also when no start
is left. Take the ID from the
`vps-deployd: deploy <id> started` line for that attempt.

`sudo vps-deployd status` shows the current or most recent record. Match
`id` to that attempt and `new_head` to the pushed commit. If a later run
appears, an administrator can read the matching record while it remains in
`/var/lib/vps-deploy/journal/<id>.json`. The `resumed_from` field identifies
the interrupted run.

Check the record’s `state` and `exit_code`. An `exit_code` of 8 means that
attempt left the release in place. Read `outcome` and any `verification`
results before [deciding whether to roll back](15-release-tree.md#4-rollback).

A blue/green app keeps answering throughout, and its old
container is stopped about a minute after the deploy switched traffic.

Check an app's settings by length or by name, never by printing them:

```bash
sudo docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' deploy-<app>-1 \
  | sed -n 's/^NTFY_TOKEN=//p' | awk '{ print length($0) }'
```

## Pushing a change

A server accepts a commit only if it is signed with a key listed in the
server's own `deploy_allowed_signers` (`ansible/inventory.yml`, or the
untracked `ansible/hosts` on an older server), and its deploy refuses a stack
that fails the stack gate or whose `.generated` bundle is stale. The
`server-push` helper makes both of those mistakes impossible to push, and
the owner's command is the same on every server.

An agent prepares the change and runs the check, which signs nothing:

```bash
python3 scripts/server-push check
```

It stages every change, then works on a temporary export of the staged tree
and of the scaffold at the commit the tree records, so no real `.env` file is
read or altered and the checks see what the server's CI sees. It confirms
that `.generated` is current, runs `check-inventory`, `check-server-files`,
`check-template-consistency` and `check-image-pins` where the pinned scaffold
has them, refuses an app that takes the fixed subnet of an app on `main`, as a
renamed app does (docs/15, "The subnets of the networks"), resolves the stack with Docker Compose 5.0.0 or later (no Docker is needed
for that) using throwaway
`.env` files and `DOMAIN=example.org`, refuses an empty result, and runs the
deploy's stack gate on it: the Compose settings, outbound access, volume owners, and the privilege
check with the inventory's `deploy_stack_exceptions`. As the deploy does, it
refuses every finding except a service that runs as root, which is a warning
unless the inventory sets `deploy_stack_gate: enforce`. The Docker version is not checked here, because
only the server's own version matters, and its gate checks that at each deploy.
It also runs the app declaration check; an
image's declaration that cannot be read from its registry from your computer
is a warning. Only when everything passes does it record the staged tree's
hash. A stale bundle is reported with the command that fixes it; the check
never rewrites your files.

The owner then writes the commit message to a file and signs and pushes:

```bash
python3 scripts/server-push sign MESSAGE_FILE
```

`sign` refuses unless the staged tree is exactly the checked tree, unless the
clone is on `main`, and unless `HEAD` is exactly `origin/main` (a commit that
is not pushed yet is refused, because the server's signers are read from
`origin/main`). It prints the diffstat and any scaffold pointer move, then
matches the fingerprints of `~/.ssh/*.pub` against the signers declared in
`ansible/inventory.yml` at `origin/main`, so the key it picks is the key the
server accepts. If no `.pub` file matches it asks `ssh-agent` for its keys.
It stops with the declared fingerprints if none matches, or lists the keys if
two different ones do. A `.pub` file that is a symbolic link is not used. A
server that still keeps its signers in the untracked `ansible/hosts` is read
from that file, and the output says so (`signers_source`).

The commit is built from the checked tree and its checked parent with `git
commit-tree -S`, never from the index, so anything staged while the key is in
use is not signed. It is verified against the declared signers, `main` is
moved to it only if the tree and parent are as checked, and it is pushed to
`main` without forcing. A key with a passphrase is asked for by `ssh-keygen`
on the terminal unless `ssh-agent` holds it.

The helper runs the same through `scripts/server-push` and through
`scaffold/scripts/server/server-push`; in the second form set `SERVER_ROOT` to
the server repo, which the shim does for you.

### The interface a wrapper may rely on

From the root of the server repository on `main`, run
`python3 scripts/server-push --json check`. The helper stages changes with
`git add -A`, checks a temporary export of the staged tree with its pinned
scaffold, and writes one JSON object to stdout.

- `server-push [--json] check` and `server-push [--json] sign MESSAGE_FILE`.
  Neither prompts. Human text goes to stderr. With `--json`, stdout carries
  one JSON object with `command`, `ok`, `exit`, `kind` and `message`, plus
  `checks` (name and result of each, with `warning` or `skipped` where they
  apply) for `check`, `tree` once a check passes, and for `sign` the `key`
  (a fingerprint), `signers_source`, `diff_stat`, `scaffold` (`from` and `to`
  when the pointer moves) and, as soon as the commit exists, `commit`.
- The exit code names the kind of failure:

| Code | Kind | Meaning |
|---|---|---|
| 0 | `ok` | The check passed, or the commit was signed and pushed |
| 2 | `usage` | The arguments were not understood |
| 10 | `not_ready` | `check` ran and one or more checks failed |
| 11 | `not_checked` | No record of a check, or the tree or `main` has moved since it |
| 12 | `repo_state` | Not the top of a repository, not on `main`, nothing to push, an unusable scaffold, or a path or link the checks cannot read safely |
| 13 | `message` | The message file is missing, empty, over 64 KiB or not a plain file |
| 14 | `no_signers` | No inventory, or it declares no signer |
| 15 | `no_key` | No key in `~/.ssh` matches a declared signer |
| 16 | `several_keys` | More than one different key matches |
| 17 | `behind` | `origin/main` could not be fetched, or has commits this clone lacks |
| 18 | `bad_signature` | The new commit did not verify; it was undone and nothing pushed |
| 19 | `push_refused` | The push failed after a good signature; the signed commit is kept |
| 20 | `commit_failed` | git could not make the signed commit |
| 21 | `unpushed` | `HEAD` has commits that are not on `origin/main` |
| 3 | `internal` | A fault in the helper itself; nothing was signed or pushed |
| 130 | `interrupted` | The person interrupted it |

Adding a kind is a compatible change; changing a code is not.

## One-off commands

In restricted mode, use the server's admin alias (for example
`myserver-admin`): the deploy account there can run only the deploy
wrapper. On a server in the default mode, the deploy account runs docker
itself, so its own alias serves and `sudo` is not needed. Either way, run the
command in the app's container directly:

```bash
ssh myserver-admin 'sudo docker exec deploy-<app>-1 <command>'
```

- Never run `docker compose` from `/opt/deploy`. Under the release tree it is
  a link to a root-owned release that the deploy wrapper manages. Compose would
  name the project after the release's commit and start a second stack. In
  either mode a compose run from there starts containers outside the
  wrapper's checks.
- Never open an app's live SQLite database as root, even to read it, because
  the app may then be unable to save until it is restarted: make a copy with
  `sudo vps-sqlite-snapshot <empty folder> <folder of the database>`, and open
  the copy.
- Running the deploy again by hand (`sudo vps-deploy`, or `./deploy` in the
  default mode) recreates every container on the box, not one app's. Ask the
  person responsible for the server before doing it.
- Never start a host play (`site-quick.yml`, `backup.yml`) while another is
  running, and check with the person responsible for the server before
  starting one at all.
- Never try a run of user names or keys against a server to find the one
  that works: fail2ban bans the address after a few failures. Ask for the
  exact alias and key.
- Keep work on the box short. The link from home is lossy, and a long parse
  on the box has wedged a server before; copy logs to the laptop and analyse
  them there.

## Secrets stay out of command lines

auditd records the arguments of every command run on the box, and the audit
log is exported off it. A password or token typed into an `ssh`, `sudo` or
`docker exec` command line is therefore copied to the log archive. Two habits
avoid that:

- A password that nobody will use (a service account that signs in with a
  token) is generated inside the container, so it never leaves it.
- A token printed by the container is captured into a variable on the laptop,
  handed to `set-app-secret.sh`, and then unset. It is never echoed.

## The interventions ledger

Each time a person acts on the server in place of the automation, the
server adds one line to `/var/lib/vps-notify/interventions.jsonl`. The
ledger is the measure of how often the platform needed a person, so the
aim is to see it grow slowly. The wrappers write it themselves:

| Kind | Written when |
|---|---|
| `host-apply-notes-done` | a person runs `sudo vps-host-apply --notes-done` |
| `host-apply-retry` | a person runs `sudo vps-host-apply --retry` |
| `host-apply-hold` | the nightly apply first finds `/etc/vps/host-auto-apply.hold` |
| `deploy-by-hand` | a person runs `vps-deploy` or `~/deploy` (auto-deploy is not recorded) |
| `rollback-by-hand` | a person runs `vps-deploy --rollback` |
| `restore-by-hand` | a person restores an app's older data with `vps-app-restore` |
| `site-play` | a person starts a site play, from a laptop or on the box |
| `site-lock-force` | a person runs `vps-site-lock release --force` |
| `unclean-boot` | the server stopped uncleanly and the kernel left no crash record, so it was reset from the provider's panel or by the host |

Each line names the time, the kind, the person (`SUDO_USER`, or `root`
where none is known), a short detail and the boot. `sudo vps-intervention
summary --since 2026-01-01` prints the counts by kind as one JSON object,
which is what Monitor's collector reads, and `sudo vps-intervention list`
prints the lines themselves. Nothing in the ledger is a secret.

## Worked example: an ntfy publisher for an app

An app that posts to an ntfy topic needs its own write-only user and token:

```bash
# The user, with a random password that never leaves the container.
ssh myserver-admin "sudo docker exec deploy-ntfy-1 sh -c 'NTFY_PASSWORD=\$(head -c 24 /dev/urandom | base64) ntfy user add <app>'"
# Write-only on the one topic the app posts to.
ssh myserver-admin 'sudo docker exec deploy-ntfy-1 ntfy access <app> <topic> wo'
# A token, straight into the app's settings.
TOKEN=$(ssh myserver-admin 'sudo docker exec deploy-ntfy-1 ntfy token add <app>' | grep -o 'tk_[A-Za-z0-9]*')
printf '%s' "$TOKEN" | bash scripts/set-app-secret.sh <app> NTFY_TOKEN
unset TOKEN
```

Commit and push the settings file, wait for the deploy to finish, and check
the token's length as above. The ntfy user lives in the ntfy volume, which the
hourly backup copies, so a restore brings it back; a rebuild from nothing does
not, so record the three commands in the app's README.
