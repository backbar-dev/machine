# Access Model

**Restricted mode is the default.** A new server finishes provisioning with
the deploy account limited to the root-owned wrappers, on the release tree,
with signed deploys and a dedicated admin key, and the operator changes no
setting to get there. The split-trust model below is built into the
`deploy-user` and `docker` roles. Molecule converges in this posture, so CI
continuously proves it.

A weaker posture is still possible, but only as a declared exception. Without
restricted mode the deploy account has passwordless `sudo` and is in the
`docker` group, which makes it effectively root. Without the release tree
root executes files the deploy account owns. Without signed deploys root runs
whatever commit the deploy branch points at. With a shared key one stolen
key is passwordless root. The play and the inventory preflight refuse each of
these unless the inventory declares the matching exception with a reason
(`unrestricted-deploy`, `checkout-layout`, `unsigned-deploy`,
`shared-admin-key`), as [08-security-model.md](08-security-model.md#declared-access-exceptions)
describes.

In **restricted mode** (`deploy_restricted_mode: true`):

- `deploy` keeps SSH, but its sudoers file becomes an allowlist for the
  root-owned wrappers `/usr/local/sbin/vps-deploy` (with no arguments:
  `--rollback` and `--allow-rewind` are for the admin account) and
  `vps-app-logs`, plus `vps-app-manage` only when the inventory sets
  `deploy_allowed_app_manage_commands` — and it is removed from the `docker`
  group.
- Restricted mode rests on the **release tree** (`deploy_release_tree`,
  [15-release-tree.md](15-release-tree.md)) and the **signature gate**
  (`deploy_verify_signature`), and both are on by default. In the checkout
  layout root still reads, checks and executes files the deploy account owns,
  and the 2026-11-03 review showed that account could steer those checks;
  without the gate it owns the branch pointer root follows. Switching either
  off needs the `checkout-layout` or `unsigned-deploy` exception.
- `admin` (created in both modes) is the break-glass operator: its own key,
  which the inventory must set and which must differ from the deploy key, and full sudo. It
  runs Docker as `sudo docker …`. **Ansible site plays must run as `admin`** (`ansible_user=admin`),
  since deploy can no longer become root.
- `~/deploy` still works — it delegates to `sudo vps-deploy`. Under the
  release tree root fetches and verifies the commit in its own mirror and
  exports it into a root-owned release (docs/15); in the checkout layout the
  wrapper runs git as `deploy` (repo ownership intact). Docker and the hooks
  run as root in both.
- `vps-app-manage <service> <verb>` executes only verbs listed in root-owned
  `/etc/vps-scaffold/app-manage.allow` (templated from
  `deploy_allowed_app_manage_commands`, default empty). With no verb set, the
  play installs neither the wrapper nor its sudoers line.

## Goal

Move from a single routine-and-privileged account to a split-trust model:

- `deploy`: routine deployment identity
- `admin`: break-glass operator identity

The aim is not to eliminate high-trust access. A web server still needs a
high-trust path for maintenance and incident response. The aim is to reduce how
often that level of trust is exercised.

## Target Model

### `deploy`

Intended purpose:

- normal releases
- controlled application maintenance commands
- reading application logs if explicitly permitted

Intended restrictions:

- SSH login allowed
- no unrestricted passwordless `sudo`
- not in the `docker` group
- no arbitrary `docker` or `docker compose` access

### `admin`

Intended purpose:

- break-glass host administration
- incident response
- direct Docker access when needed
- package/system repair

Intended privileges:

- separate SSH identity and key material
- `sudo` access
- either membership in `docker` or equivalent root-mediated Docker access

## Why This Model

This changes the trust distribution:

- current model:
  - routine deploy account is also the high-trust account
- target model:
  - routine deploy account is narrower
  - high-trust account exists, but is used deliberately and less often

That is a real security improvement even though `admin` remains powerful.

## Operational Consequences

The main tradeoff is flexibility versus control.

Because `deploy` is not allowed arbitrary Docker commands in restricted mode,
day-to-day operations go through approved entrypoints instead of free-form
shell access.

Commands that `deploy` can no longer type directly:

```bash
docker compose run --rm jw_django python manage.py migrate
docker compose exec jw_postgres psql ...
docker compose logs -f
```

Instead, `deploy` invokes the wrappers below, and anything else is done as
`admin`.

## Command Model

### Root-owned wrapper commands

The deploy-user role installs root-owned, audited entrypoints:

- `/usr/local/sbin/vps-deploy`
- `/usr/local/sbin/vps-app-manage` (only while verbs are set, below)
- `/usr/local/sbin/vps-app-logs`

These wrappers are the only supported way for `deploy` to trigger app-level
container operations.

Two further root-owned helpers serve the administrator rather than the deploy
account; both are installed mode `0750`, so they are run with `sudo`:

- `/usr/local/sbin/vps-git` runs git for the administrator. Under the release
  tree it reads root's mirror (`git --git-dir /var/lib/vps-deploy/repo.git`),
  so `sudo vps-git log --oneline -5` shows what is deployed. In the checkout
  layout it runs git in `/opt/deploy` as the deploy account, with optional
  locks off, so `sudo vps-git status --short` never leaves a root-owned file
  behind. Plain `sudo git` in a checkout is the one known way to break the
  next deploy: git refreshes the index and rewrites it as root, and the deploy
  account can no longer open it (seen on 2026-11-01 and again on 2026-11-02).
- `/usr/local/sbin/vps-git-heal` hands back to the deploy account anything
  under `/opt/deploy/.git` that root has taken, removes a stale root-owned lock
  file, logs the repair and announces it over ntfy. `auto-deploy` and
  `vps-deploy` run it first, so a hand-run mistake no longer stops the next
  deploy; the alert still tells the operator it happened. It does nothing once
  `/opt/deploy` is a release link, because no repository is shared.

### Deploy entrypoint

`~/deploy` is the human-facing command. In restricted mode, and under the
release tree in either mode, it runs the root-owned wrapper:

```bash
sudo /usr/local/sbin/vps-deploy
```

`vps-deploy` performs the release workflow in this order:

1. Verify. Under the release tree root fetches the server repo into its own
   mirror, verifies the tip's signature against the root-owned trust stores
   and exports the commit into `/opt/deploy-releases/<commit>` (docs/15). In
   the checkout layout it checks the deploy-owned checkout as root (clean
   tree, branch and upstream, scaffold pointer, tracked hooks, the signature
   on HEAD) and refuses to proceed if any check fails.
2. Render the SOPS secrets (`vps-secrets-render`, docs/13) into the release or
   the checkout, and install `secrets/backup/` into `/etc/restic`.
3. `docker compose pull`; under the release tree the pull happens before the
   switch, so an unreachable registry leaves the running release in place.
4. Normalise permissions: the `.env` set to `600`, everything else containers
   mount to world-readable (checkout layout; a release is exported with git's
   modes).
5. Run each tracked `apps/*/deploy.sh` hook as root.
6. Run the pre-deploy check of each app that asks for one with the
   `vps-scaffold.deploy.precheck` label and is about to be replaced
   (`vps-deploy-precheck`, docs/04 "A pre-deploy check"). When a check fails,
   every service of that app is held back: its running containers are not
   replaced, the next step leaves them out (with `--no-deps`, so that compose
   does not start or replace them as another service's dependency), and one
   alert names the app.
7. `docker compose up -d --remove-orphans --wait`, then the same with
   `--force-recreate` for only the services whose bind-mounted repo files this
   deploy changed (compose recreates image, definition and env changes itself).
8. Record the deployed commit in `/var/lib/vps-deploy/last-deployed`, then
   run the acceptance probes (`vps-deploy-probes`, below). Under the release
   tree a failed probe set rolls the deploy back when it changed no hook, and
   each service whose image changed declares that the previous version can
   read its data (docs/15 "Automatic rollback").
9. `docker image prune -af` (reclaim superseded images once the new containers
   are healthy). A failed probe is reported last, as a non-zero exit. When no
   probe failed but a pre-deploy check held an app back, the deploy exits 4.

In the checkout layout the checkout and its rendered settings have already
moved by the time a check runs. A held app's containers keep their old image
and settings, but a directory they bind-mount from the repo shows the new
files at once. Under the release tree a held container keeps the files of the
release it was created from, and `vps-release prune` keeps that release while
the container mounts it.

A hand-run `./deploy` on a default-mode server in the checkout layout does not
go through the wrapper: it pulls as the deploy account, renders the secrets
through `sudo`, still runs `docker compose up --force-recreate` for the
whole stack, and runs the same acceptance probes through `sudo`. For declared
apps and proxy overlays it checks generated files and the resolved stack
before pulling images. It skips the wrapper's other pre-deploy checks. The automatic deploy always uses the wrapper.

### Acceptance probes

`compose up --wait` reports that every container is healthy. It does not
report that each site answers through Caddy as its access rules declare, and
a deploy that leaves a gate open or an app unreachable would otherwise be
counted a success. After the final `compose up`, `vps-deploy-probes` reads
the rendered access table (`.generated/caddy/route-access.tsv`, docs/04),
resolves `{$DOMAIN}` from the stack's `.env`, and asks the local Caddy for
the root of every site, over TLS on `127.0.0.1:443` with the host name
supplied through `--resolve`, following no redirects:

- A site whose rows are all gates (`groups`, `domains`, `signed-in`,
  `guests`, `roles`) must answer `302` to the sign-in: `/_backbar/start` on
  the site's own address or, with a gateway from before the sign-in contract,
  the `/login` page of a site on this server that has no gate. The same site is asked a second time with a forged
  `Remote-Email: forged@example.invalid` header and must still send that
  redirect, so the gate is known to run before the app and to strip client
  identity.
- A site whose rows are all `public` markers must answer anything below 500; a public host whose root has no route answers 404 by design, and the probe is satisfied that Caddy routed the request and the app answered.
- A site with both kinds of row, or with a `network` row that opens it on a
  named network, may answer anything below 500 at its root (the box's own
  address is not on the named network, and the root may be a declared open
  path that answers 404).
- A 5xx, or no answer at all, fails the probe for any site. A failing probe
  is tried three times, ten seconds apart, before it counts.

A failure prints the failing hosts, sends one notification through
`vps-notify`, and makes the deploy exit non-zero, so `auto-deploy` records
the failure and the unit's `OnFailure` alert fires as well. What happens to
the deploy depends on the layout, and the alert always says which:

- Under the release tree, when the deploy changed no `apps/*/deploy.sh`
  file, and the previous version can read the data of every service whose
  image changed (docs/04, "Whether a failed deploy can go back"),
  `vps-deploy` rolls back automatically: it switches `/opt/deploy` to the
  previous release, brings it up, runs the probes against it, records it as
  the deployed commit and holds the failed commit, so `auto-deploy` does not
  bring it straight back. docs/15 "Automatic rollback" has the detail and
  the alert text. `deploy_probe_rollback: false` in the inventory keeps the
  failed deploy live instead.
- Under the release tree, when the deploy changed an image or a hook, the
  deploy stays live: a migration may have changed data the previous release
  cannot read, so the decision between `sudo vps-deploy --rollback` and a fix
  forward is the operator's, and the alert gives the reason.
- In the checkout layout the deploy stays live and the alert says that
  automatic rollback needs the release tree.

The probes test routing and gating, not the certificate chain, so a site
whose certificate is still being issued fails only when Caddy cannot
complete the handshake.

A host the box cannot answer for (DNS that still points elsewhere, so Caddy
holds no certificate for it) is listed in `deploy-probes.skip` at the root of
the server repo, one `host reason` per line, by its resolved name or its
address form:

```text
# host                reason
handbook.example.org  DNS moves to this box at the cut-over on Friday
planka.{$DOMAIN}      not yet deployed here
```

The file is read from the release, so it is committed and reviewed like any
other change, and each skipped host is printed with its reason on every
deploy. The probes can be run by hand at any time with
`sudo vps-deploy-probes /opt/deploy`.

### App maintenance entrypoint

For app-specific maintenance tasks, the wrapper exposes a narrow command
surface:

```bash
vps-app-manage myapp migrate
vps-app-manage myapp collectstatic
vps-app-manage myapp shell
```

The wrapper maps only approved verbs to fixed `docker compose` commands, read
from root-owned `/etc/vps-scaffold/app-manage.allow`. Unknown verbs are
rejected. The verbs apply to every service the compose project runs, the
database and Caddy included. While `deploy_allowed_app_manage_commands` is
empty (the default), the play removes the wrapper, the allowlist and the
sudoers line.

This preserves operational usefulness without giving `deploy` arbitrary Docker
control.

## Sudoers Model

The deploy-user role templates `/etc/sudoers.d/deploy` from
`deploy_restricted_mode`. Under the `unrestricted-deploy` exception it grants:

```text
deploy ALL=(ALL) NOPASSWD:ALL
```

In restricted mode it is the allowlist below, and nothing else. The empty
string after `vps-deploy` means the bare command only: `--rollback` and
`--allow-rewind` are for the admin account.

```text
deploy ALL=(root) NOPASSWD:/usr/local/sbin/vps-deploy ""
deploy ALL=(root) NOPASSWD:/usr/local/sbin/vps-app-logs *
```

With at least one verb in `deploy_allowed_app_manage_commands`, a third line
grants `vps-app-manage`:

```text
deploy ALL=(root) NOPASSWD:/usr/local/sbin/vps-app-manage *
```

`admin` has `admin ALL=(ALL) NOPASSWD:ALL` in both modes.

## Docker Access Model

There are three practical choices:

1. `deploy` keeps `docker` group access
   - simplest
   - weakest separation
   - this is the unrestricted posture, which needs the `unrestricted-deploy` exception

2. `deploy` loses `docker` group access, and `admin` reaches Docker through
   `sudo docker`
   - the split-trust model
   - `admin` remains break-glass operator
   - this is restricted mode

3. nobody has ad hoc Docker access
   - strongest restriction
   - worst operational ergonomics for a small VPS

For this project, option 2 is the model in use.

`admin` is not in the `docker` group by default
(`deploy_allow_direct_docker_for_admin: false`). The group gives `admin`
nothing that `sudo` does not, but it is a second root-equivalent path that
leaves no sudo record: the Docker socket is deliberately not audit-watched,
so `docker run -v /:/host` by group membership would appear nowhere. Through
`sudo docker`, every use lands in the sudo log and its `use_pty` session
record. Setting the variable to `true` restores the group on the next play,
and the docker-bench audit then lists `admin` as a trusted Docker user.

## Incident Response

This model only works if incidents remain fixable quickly.

That means `admin` must retain an effective path to:

- `docker compose exec`
- `docker compose run`
- inspect database containers
- repair application state
- restart services manually

If `admin` cannot do that, the model becomes too restrictive for a small VPS.

## App Hook Compatibility

The scaffold already supports app-specific deploy hooks:

- `apps/<service>/deploy.sh`

That pattern can remain.

The change is only who invokes the hook:

- unrestricted posture, checkout layout:
  - `deploy` runs the hook directly with its own Docker access
- restricted mode, and the release tree in either mode:
  - root-owned `vps-deploy` invokes the hook under the controlled deployment
    path, from the release, which the hook must not write into

## Idempotence

This model is fully compatible with idempotent Ansible.

The idempotent parts are:

- creating `admin`
- creating or narrowing `deploy`
- group memberships
- sudoers files
- installing wrapper scripts
- permissions and ownership
- enabling/disabling login paths

The runtime deploy commands themselves are not configuration-idempotent in the
Ansible sense, but that is already true today and is not a blocker.

## Moving an older server to restricted mode

A server built before 2026-12-08 may still be in the unrestricted posture.
To move a live host to restricted mode **without locking yourself out**:

1. Run the site play as usual (`ansible_user=deploy`). This creates `admin`
   with its key and full sudo, while the deploy account is still unchanged.
2. **Verify admin works before restricting anything:**
   `ssh admin@<host> 'sudo -n true && sudo docker ps >/dev/null && echo ADMIN-OK'`
   (set a dedicated `deploy_admin_public_key` in the inventory first; the
   preflight refuses an admin key equal to the deploy key).
3. In the inventory: remove `deploy_restricted_mode`, `deploy_release_tree`
   and `deploy_verify_signature` where they are set to false, remove the
   matching entries from `deploy_access_exceptions`, set `deploy_repo_url`
   and switch `ansible_user=admin`. The play refuses to narrow deploy's sudo
   while it is connected as the deploy account.
4. Re-run `site-quick.yml`. Deploy's sudoers becomes the wrapper allowlist and
   it leaves the docker group. In restricted mode `compose pull` runs as
   root inside `vps-deploy`, so a private image is pulled with root's
   registry login, which the deploy writes from the repo's
   `secrets/registry/` (docs/13, "Registry logins"). Put the login there
   before the switch. Once the server has deployed with it, delete
   `~deploy/.docker/config.json`: deploy cannot run docker any more, so its
   copy of the token is pure exposure.
5. Verify: `bash scripts/post-provision-smoke-test.sh <admin-alias>`. The
   smoke test detects the mode from the user it CONNECTS as, so pass an SSH
   alias/host that connects as `admin`. Run against a deploy-user alias it
   assumes the unrestricted model and hangs on the first sudo check. Then
   confirm `ssh <host> ./deploy` still deploys (via `sudo vps-deploy`).
6. To go back, declare the `unrestricted-deploy` exception with a reason, set
   `deploy_restricted_mode: false` and re-run the site play (idempotent in
   both directions).

### The access guard under the flip

On a server that applies its own host layer (docs/12), turning
`deploy_restricted_mode` on, removing a key or narrowing `ssh_allow_users` in
the inventory needs no second session and no person on the box. The nightly
apply runs under `vps-access-guard`: it snapshots SSH, sudo, PAM, the two
accounts' lines and `authorized_keys`, the firewall and `daemon.json`, arms a
revert timer, and afterwards proves access from the box itself. It signs in
to the box's own address as admin and as deploy with a root-only probe key that
can run nothing but `id -un`, runs `sudo -n true` as admin, and reads the
firewall's rules for the SSH port, 80 and 443. Only if access holds does it
disarm; otherwise it restores what the failed checks need and alerts. The
deploy sudo check compares against the posture recorded before the run, never
the setting the play has just written, so a play that widened deploy's sudo is
reported (an alert, without a revert).

A change that adds access is a decision, so a server does not apply it by
itself: a new or changed admin or deploy key, a declared access exception,
`deploy_restricted_mode`, `deploy_verify_signature` or `deploy_two_signature`
turned off, or `deploy_allow_direct_docker_for_admin` turned on. Any change to
`deploy_repo_url`, `deploy_branch` or `deploy_trust_github_merges` waits for a
person too. The nightly apply sends a
"Host play needs you" alert, and `sudo vps-host-apply --notes-done` applies it
under the guard once you have read the diff. A key rotation therefore needs
that one command; removing a key does not.

The steps above stay the way to do it from a laptop, where a second session is
still the right precaution, because a laptop play is not under the guard.

## Where the inventory lives

A server repo keeps its inventory as `ansible/inventory.yml`, tracked in
git, with every host variable under the host rather than a group (a group
variable is outranked by the scaffold's playbook `group_vars`). The file
holds no secrets: the play's secret variables (the ntfy and dead-man tokens,
the log-export AWS keys and the like) go in `secrets/host/vars.env.sops`,
one `name=value` line per variable, encrypted with SOPS to the server key,
the owner key and the recovery key (docs/13). The deploy never renders that
file; only the play decrypts it, for the length of the run. The example is
`scaffold/ansible/inventory/inventory.example.yml`.

The same inventory serves both ways of running a play:

- **On the box**, `vps-host-apply` (docs/12) runs the play as root with
  `-c local` from the deployed release, after `vps-secrets-render
  --host-vars` has written the secret variables to a root-only file under
  `/run`, which it removes when the play ends.
- **From a laptop**, `bash scripts/site-play.sh scaffold/ansible/site-quick.yml`
  decrypts the secret variables with your own key into a private temporary
  file and runs the play with `-i ansible/inventory.yml`.

`scripts/check-inventory.sh` runs in the server's CI. It fails when a host
lacks a variable the site play requires (or its explicit opt-out), when a
value is a template or lookup, and when a secret-shaped variable or value sits
in the tracked file. It also holds these rules:

- **The secret file holds only credentials and private addresses:** the
  tokens, passwords, AWS keys and URLs of the `notify_*`, `log_export_*` and
  `availability_fetch_*` settings, `log_export_s3_uri`, and
  `deploy_push_trigger_token` and `deploy_push_trigger_url`. Every other
  setting belongs in the inventory, where it is judged.
- **Only the connection settings a server needs are accepted** in the
  inventory: `ansible_host`, `ansible_user`, `ansible_port`,
  `ansible_ssh_private_key_file`, and `ansible_python_interpreter` when it is
  `/usr/bin/python3`.
- **The inventory is a plain YAML file,** without an executable bit or a
  first line that starts with `#!`. It holds only plain YAML values: text,
  numbers, dates, true or false, lists and mappings.
- **The inventory that is judged is the one that is applied.** The server
  compares the released inventory and secret file with the ones in the
  commit, and refuses to apply when they differ.

Every host setting stays in that one file, because it is the only one the
checks read. Ansible also loads `host_vars/` and `group_vars/` from beside an
inventory. The check therefore refuses anything in
`ansible/` other than `inventory.yml`, `hosts` (and a `.example` or `.bak` of
either), `audit-exceptions.yml`, `backup.yml`, Markdown notes, `.gitkeep`,
`.gitignore` and `.DS_Store`. It refuses a symbolic link too, whatever its
name.

The check exits with status 3 for settings no play may run with: such a file,
an `ansible_*` setting outside the list, a template, or an inventory that is
not plain, readable YAML. What happens next depends on how the play is run:

- **The nightly apply and `sudo vps-host-apply --notes-done`** apply nothing,
  and name the fault. The play also reads a copy of the inventory with nothing
  beside it.
- **`bash scripts/site-play.sh`** stops before the play and names the fault.
- **`provision.sh`**, for the first play, reports the fault as a failed
  preflight check when the repo carries `ansible/inventory.yml`.
- **`ansible-playbook` run directly** on a laptop checks none of this, as
  before, and nothing warns you. The server's CI and its next unattended
  apply both refuse the fault.

To keep such a setting, move it into `ansible/inventory.yml`. A playbook of
your own belongs outside `ansible/`.

A server whose inventory is still a gitignored `ansible/hosts` on
a laptop keeps working as before, but cannot apply its own host layer.

One inventory footgun when the plays run on the box itself (`-c local`, the
sane path for a slow operator link): both `deploy_user_public_key` /
`deploy_admin_public_key` must be set to LITERAL key strings — their defaults are file lookups of the connection key's
`.pub` on the controller, which is now the server, where your laptop's key
files don't exist (and `deploy_user_public_key` manages deploy's
authorized_keys, so a wrong fallback can swap deploy's key out from under
you). The tracked inventory sets both keys literally, and
`check-inventory.sh` refuses an inventory that does not.

A new server runs its own first site play, and needs none of what follows
(docs/12, "The first site play"). To run another site play on the box
**detached** (so a dropped operator link can't
kill it mid-hardening), start it as a transient **systemd** unit — not
`setsid`/`nohup &`. A non-lingering login session's user slice is torn down when
your SSH session ends, taking a backgrounded `setsid` job with it (`setsid`
escapes the controlling terminal, not the systemd user scope), and it dies
silently with no output. Run it in the system manager instead:

```bash
sudo systemd-run --unit=site-run \
  --uid=admin --gid=admin --setenv=HOME=/home/admin \
  --setenv=PYTHONUNBUFFERED=1 --property=WorkingDirectory=/home/admin/server-repo \
  ansible-playbook -i ansible/hosts -c local -l <host> \
  scaffold/ansible/site-quick.yml
```

The play runs as `admin`, because in restricted mode the deploy account can
neither run `sudo systemd-run` nor become root; under the `unrestricted-deploy`
exception `deploy` works too. The working directory must hold the inventory and the playbooks. On a
release-tree server `/opt/deploy` is a root-owned export of tracked files
only, so it holds no `ansible/hosts`: keep a clone of the server repo with
the inventory in admin's home and point `-i` at it, as above. In the checkout
layout `/opt/deploy` itself serves, when `ansible/hosts` has been placed
there.

Watch it with `journalctl -u site-run -f`; the unit survives the SSH drop, and
`systemctl show site-run -p ExecMainStatus` is the true play exit code (0 = ok).
Re-run after a failure needs `sudo systemctl reset-failed site-run` first.

## Variables

The role variables that shape the model, with their defaults
(`ansible/roles/deploy-user/defaults/main.yml`):

```yaml
deploy_restricted_mode: true            # the wrapper-only sudoers and no docker group
deploy_release_tree: true               # root deploys from its own export (docs/15)
deploy_verify_signature: true           # root deploys only signed commits (below)
deploy_repo_url: ""                     # required by the release tree: set in the inventory
deploy_admin_user: admin
deploy_admin_public_key: ""             # required: a dedicated key, not the deploy key
deploy_access_exceptions: []            # named exceptions with reasons (docs/08)
deploy_allow_direct_docker_for_admin: false  # admin uses sudo docker
deploy_allowed_app_manage_commands: {}  # verb -> command; empty installs no wrapper
```

`deploy_allowed_app_manage_commands` is a map from verb to the command the
wrapper runs, not a list of verbs, for example
`migrate: "python manage.py migrate --noinput"`; it is templated into
`/etc/vps-scaffold/app-manage.allow`. Each entry in `deploy_access_exceptions`
has a `name` and a `reason`; the names are `unrestricted-deploy`,
`unsigned-deploy`, `checkout-layout` and `shared-admin-key`
([08-security-model.md](08-security-model.md#declared-access-exceptions)).

## Access Review Cadence

**Quarterly**, review and record in the server repo (a dated markdown entry is
enough — it becomes control-matrix row 23 evidence):

- `~deploy/.ssh/authorized_keys` and `~admin/.ssh/authorized_keys` — every
  key still maps to a person who needs it
- `ADMIN_EMAILS` (and user activity) in the gateway's settings
  (`secrets/apps/auth/.env.sops` on a SOPS server, `apps/auth/.env` otherwise)
- credentials the box holds: backup S3 keys, SES/SMTP, registry tokens —
  rotate anything unexplained or older than 12 months
- dormant access: anything unused for ~45 days gets removed, not kept "just
  in case" (the Essential Eight ML2 dormancy rule, applied at our scale)

## The Repo-to-Root Trust Boundary

Be explicit about what restricted mode does NOT change: **anyone who can merge
to the server repo's default branch can execute code as root on the VPS.**

The chain: a merged commit lands in `/opt/deploy` on the next deploy; the
root-owned `vps-deploy` wrapper runs every executable `apps/*/deploy.sh` hook,
and hooks legitimately need Docker access (which is root-equivalent). With
`deploy_auto_update: true` and Renovate automerge, this happens with **no human
in the loop**.

Restricted mode confines the interactive SSH `deploy` user; it deliberately
does not confine the repo. The wrapper therefore executes only what git says
is at HEAD: it refuses a checkout off the deployed branch, any modified or
staged tracked file (including a dirty `scaffold` submodule), a compose
override file, or an untracked `apps/*/deploy.sh`. Without that, the deploy
user (which owns `/opt/deploy`) could place a hook or compose change that
never went through git and have root run it on the next deploy. GitHub
account security, branch protection, and review requirements ARE part of the
host's root boundary.
Treat them with the same seriousness as SSH keys:

- **Branch protection** on `main`: require PRs and passing CI; no force-push.
- **CODEOWNERS** on the executable surface (`apps/*/deploy.sh`, compose files,
  workflows, the `scaffold` submodule pointer) so those paths always require
  an owner's review — the instance template ships one.
- **Renovate cooldown** (`minimumReleaseAge`) applies to version bumps, which
  wait three days so a poisoned release can be pulled upstream before the
  deploy ships it. Digest bumps have no cooldown, because Renovate cannot date
  a digest (an undated update would stay pending forever, which froze the
  digest group from July 2026); a digest bump is a rebuild of the same tag,
  and CI plus the signed-deploy gate are its checks.
- **2FA + hardware keys** on any GitHub account with merge rights.

### Enforcing the boundary on the box: `deploy_verify_signature`

Branch protection lives in GitHub's plan tier (unavailable on free private
repos) and protects the repo, not the host. `deploy_verify_signature: true`
moves enforcement onto the box itself: `vps-deploy` runs
`git verify-commit HEAD` **as root**, with root-owned configuration only (an
explicit allowed-signers path and a fixed `GNUPGHOME`; the deploy user's git
config and keyring are not read, and the verifier programs, hooks path and
replace-ref handling are pinned on the command line so the deploy-owned
repository config cannot choose them), and refuses to deploy a HEAD it cannot
verify. Around that gate the wrapper also requires HEAD to equal the fetched
`origin/<branch>`, refuses a project `.env` that sets any `COMPOSE_*` variable
(the 2026-10-31 review), and makes every comparison with the checkout as root:
the working tree is compared with HEAD, the scaffold submodule's checkout with
the commit HEAD records and its own tree with that commit, the index flags are
read so a skip-worktree bit cannot hide an edited file, and each hook is
checked for being tracked, all with an isolated git configuration and a
private copy of the index that absorbs the stat refresh. The 2026-11-03
review found two ways the deploy-owned repository configuration could still
change the answer (a `core.worktree` pointing the comparison at a clean
copy, and a clean filter that ran as root during the index refresh), and two
root-side passes that followed symlinks in the deploy-owned tree. The wrapper
now passes the git and work-tree directories explicitly, requires them to be
plain directories at their expected places, reads the repository
configuration first and refuses any key that would run a program, redirect
the tree or include another file, refuses an attributes file under either git
directory, and runs its permission passes as the deploy account. It also
keeps a root-owned record of the last deployed commit and refuses a HEAD that
does not descend from it, so an older signed commit cannot be redeployed by
moving the branch; `--rollback` (release tree) and an explicit
`sudo vps-deploy --allow-rewind` by the admin account are the exceptions.
These are the belt-and-braces for the checkout layout; the release tree
removes the class, which is why restricted mode now requires it. The role
provisions two root-owned trust anchors:

- `/etc/ssh/allowed_signers` from `deploy_allowed_signers` — the
  operator's SSH signing key(s), for direct pushes to main.
- GitHub's web-flow GPG key (`deploy_trust_github_merges`, default true),
  downloaded at provision time. Only the keys whose primary fingerprints are
  on the allow-list `deploy_github_webflow_fingerprints` are imported into
  `/etc/vps-scaffold/gnupg`, and any other key found there is removed; the
  file GitHub serves also carries its 2017 key, expired in January 2024, which
  is deliberately not listed. This covers every commit GitHub's own merge
  machinery creates: web-UI merges and API merges, which is what Renovate
  automerge produces.

The release tree checks more than the tip. `vps-release` verifies **every
commit** from the last verified commit (or, failing that, the commit last
deployed) up to the new tip, so an unsigned commit beneath a signed one is
refused, naming the commit. On a server's first deploy nothing has been
verified before, so the tip is the baseline and is recorded; older history is
not judged, which lets a repo with an old unsigned commit start. When the
recorded commit and the tip no longer share history in root's mirror (a
rewritten branch whose old commits are gone), the deploy stops until a person
runs `sudo vps-release trust <reviewed commit>` to name a new baseline.

Net effect: PR merges and Renovate automerges deploy; a raw unsigned push
(stolen laptop token, a bot pushing directly), or an unsigned commit anywhere
in the commits since the last deploy, is refused and the failed deploy
pages via ntfy. Be clear about the breadth of the web-flow trust: a web-UI
edit on `main` or an API merge by ANY account or GitHub App with write access
produces a web-flow signature and deploys. On a free-plan private repo (no
branch protection) that makes every write-capable identity root-equivalent on
the host — this gate compensates for missing branch protection; it does not
replace account security or the scoping of app tokens.

Operator setup (once per machine that pushes directly to main):

```sh
ssh-keygen -t ed25519 -f ~/.ssh/git-signing -N "" -C "git-signing <email>"
git config gpg.format ssh
git config user.signingkey ~/.ssh/git-signing.pub
git config commit.gpgsign true          # per-repo, in the server repo
```

Then add `"<committer-email> <key-type> <base64-key>"` to
`deploy_allowed_signers` in the inventory and re-apply the deploy-user role.

In an INI inventory, write the list without outer quotes:
`deploy_allowed_signers=["<email> ssh-ed25519 AAAA..."]`. A value wrapped in
single quotes is read as one string, which would render one character per
line into `/etc/ssh/allowed_signers` and refuse every operator-signed deploy
(web-flow merges still verify through the GPG keyring, so the fault is easy
to miss). The deploy-user role fails the play on a string-valued
`deploy_allowed_signers` or `deploy_github_webflow_fingerprints` instead of
writing the file.
Cutover order matters: sign a commit on main FIRST (or merge any PR via
GitHub), then enable the gate — enabling it while HEAD is unsigned refuses
every deploy until a verifiable commit lands.

## What This Does Not Solve

This model improves access control, but it does not by itself solve:

- app-level secrets management
- container breakout risk inherent in privileged Docker access
- weak application authentication or authorization
- poor backup/restore procedures

It should be treated as one layer of hardening, not the whole security model.
